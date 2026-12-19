"""Linux backend: sysfs/procfs for detection, kernel log for hardware errors,
driver rebind / USB re-authorisation for restarts (one pkexec prompt per repair)."""
from __future__ import annotations

import json
import os
import platform
import re
import shlex
import shutil
from pathlib import Path

from ..models import Category, Device, Health, RepairResult, SystemInfo
from . import probes
from .assess import assess_battery, assess_storage
from .base import Backend, RunContext, run
from .classify import category_from_name, chassis_name, looks_like_fingerprint, pct

SERVICES: dict[Category, list[str]] = {
    Category.FINGERPRINT: ["fprintd"],
    Category.BLUETOOTH: ["bluetooth"],
    Category.PRINTER: ["cups"],
}
ALLOWED_SERVICES = {s for v in SERVICES.values() for s in v}

PCI_CLASSES: dict[str, Category] = {
    "0x0200": Category.NETWORK, "0x0280": Category.NETWORK,
    "0x0401": Category.AUDIO, "0x0403": Category.AUDIO,
    "0x0300": Category.DISPLAY, "0x0302": Category.DISPLAY, "0x0380": Category.DISPLAY,
    "0x0c03": Category.USB, "0x0805": Category.CARD_READER, "0x0d11": Category.BLUETOOTH,
}
# Input devices that are ACPI buttons / virtual helpers, not peripherals.
_INPUT_SKIP = re.compile(
    r"power button|sleep button|lid switch|video bus|pc speaker|hotkeys|wmi|hid events|"
    r"5 button array|headphone|mic|hdmi|dp,pcm|front|rear|line out|virtual|ydotool|uinput|"
    r"intel hid|acpi|thinkpad extra buttons|speaker|tablet mode switch", re.I)

# Kernel log patterns that point at failing hardware.
_K_ENUM_FAIL = re.compile(r"usb (\d+-[\d.]+): (?:device descriptor read/\w+, error (-?\d+)|"
                          r"device not accepting address \d+, error (-?\d+)|unable to enumerate USB device)")
_K_OVERCURRENT = re.compile(r"usb usb(\d+)-port(\d+): over-current condition")
_K_RESET = re.compile(r"usb (\d+-[\d.]+): reset \S+ USB device")
_K_IOERR = re.compile(r"(?:I/O error, dev (\w+?)(?:n\d+)?(?:p?\d+)?,|Buffer I/O error on dev (\w+?)\d*,)")


def _read(path: Path, default: str = "") -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return default


def _int(text: str, default: int | None = None) -> int | None:
    try:
        return int(text)
    except (TypeError, ValueError):
        return default


def _driver(path: Path) -> str:
    link = path / "driver"
    try:
        return os.path.basename(os.readlink(link)) if link.is_symlink() else ""
    except OSError:
        return ""


_FWUPD_ID = re.compile(r"^[0-9a-f]{40}$")


def apply_fwupd_updates(devices: list[Device], data: dict) -> list[Device]:
    """Attach fwupd (LVFS) firmware updates to devices by USB vendor/product id or name."""
    extra: list[Device] = []
    for fw in data.get("Devices") or []:
        dev_id = str(fw.get("DeviceId") or "")
        releases = fw.get("Releases") or []
        if not _FWUPD_ID.match(dev_id) or not releases:
            continue
        rel = releases[0]
        name = str(fw.get("Name") or "Device")
        info = {"id": dev_id, "title": f"{name} firmware {rel.get('Version', '')}".strip(),
                "date": "", "provider": str(fw.get("Vendor") or ""), "source": "fwupd / LVFS"}
        ids = [str(v).lower() for v in (fw.get("VendorIds") or [fw.get("VendorId") or ""])]
        vids = {v.split("0x", 1)[1][-4:] for v in ids if v.startswith("usb:0x")}
        instance = " ".join(str(i).lower() for i in fw.get("InstanceIds") or [])
        target = None
        for d in devices:
            vid, pid = d.extra.get("vid", ""), d.extra.get("pid", "")
            if vid and vid in vids and (not instance or f"pid_{pid}" in instance):
                target = d
                break
        if target is None:
            target = next((d for d in devices if d.name.lower() == name.lower()), None)
        if target is None:
            target = Device(id=f"fwupd:{dev_id}", name=name, category=category_from_name(name) or Category.OTHER,
                            vendor=info["provider"], location="Reported by fwupd", restartable=False)
            extra.append(target)
        target.add_update(info)
    return extra


class LinuxBackend(Backend):
    name = "linux"
    supports_repair = True

    def __init__(self, sys_root: str = "/sys", proc_root: str = "/proc",
                 kernel_log: str | None = None) -> None:
        self.sys = Path(sys_root)
        self.proc = Path(proc_root)
        self._kernel_log = kernel_log  # tests inject text here

    # ------------------------------------------------------------- system
    def system_info(self) -> SystemInfo:
        dmi = self.sys / "class" / "dmi" / "id"
        vendor, model = _read(dmi / "sys_vendor"), _read(dmi / "product_name")
        version = _read(dmi / "product_version")
        if version and version.lower() not in ("none", "not specified", "to be filled by o.e.m.") \
                and version not in model:
            model = f"{model} ({version})" if model else version
        os_name, os_ver = "Linux", platform.release()
        for line in _read(Path("/etc/os-release")).splitlines():
            if line.startswith("PRETTY_NAME="):
                os_name = line.split("=", 1)[1].strip('"')
        cpu = ""
        for line in _read(self.proc / "cpuinfo").splitlines():
            if line.lower().startswith(("model name", "hardware", "cpu model")):
                cpu = line.split(":", 1)[1].strip()
                break
        mem_kb = 0
        for line in _read(self.proc / "meminfo").splitlines():
            if line.startswith("MemTotal:"):
                mem_kb = _int(line.split()[1], 0) or 0
        info = SystemInfo(
            os_name=os_name, os_version=f"kernel {os_ver}", arch=platform.machine(),
            hostname=platform.node(), manufacturer=vendor, model=model,
            chassis=chassis_name(_int(_read(dmi / "chassis_type")), model, vendor),
            cpu=cpu, ram_gb=round(mem_kb / 2**20, 1), firmware=_read(dmi / "bios_version"),
            is_admin=os.geteuid() == 0 if hasattr(os, "geteuid") else False,
            backend=self.name, can_repair=True,
        )
        if not info.is_admin:
            if shutil.which("pkexec"):
                info.notes.append("Repairs will ask for your password (pkexec).")
            else:
                info.can_repair = False
                info.notes.append("Run as root to repair devices (pkexec not found).")
            info.notes.append("Some health data (drive SMART, kernel log) is more complete as root.")
        return info

    # ------------------------------------------------------------- scan
    def scan(self, ctx: RunContext) -> list[Device]:
        devices = self._usb_devices() + self._pci_devices() + self._input_devices()
        self._attach_rfkill(devices)
        self._apply_kernel_log(devices, ctx)
        self._check_services(devices)
        devices += self._batteries() + self._disks()
        devices += self._processor() + self._memory() + self._monitors()
        self._attach_net(devices)
        return devices

    # ------------------------------------------------------------- inventory
    def _processor(self) -> list[Device]:
        info = _read(self.proc / "cpuinfo")
        names = re.findall(r"^model name\s*:\s*(.+)$", info, re.M)
        if not names:
            return []
        cores = re.search(r"^cpu cores\s*:\s*(\d+)$", info, re.M)
        d = Device(id="cpu:0", name=names[0].strip(), category=Category.PROCESSOR, internal=True,
                   restartable=False, location="Processor socket", bus="cpu")
        d.metrics["Cores / threads"] = f"{cores.group(1) if cores else '?'} / {len(names)}"
        mx = _int(_read(self.sys / "devices" / "system" / "cpu" / "cpu0" / "cpufreq" / "cpuinfo_max_freq"))
        cur = _int(_read(self.sys / "devices" / "system" / "cpu" / "cpu0" / "cpufreq" / "scaling_cur_freq"))
        if mx:
            d.metrics["Max speed"] = f"{mx / 1e6:.2f} GHz"
        if cur:
            d.metrics["Current speed"] = f"{cur / 1e6:.2f} GHz"
        return [d]

    def _memory(self) -> list[Device]:
        code, out, _ = (run(["dmidecode", "-t", "17"], timeout=15) if shutil.which("dmidecode")
                        and hasattr(os, "geteuid") and os.geteuid() == 0 else (1, "", ""))
        mods = []
        if code == 0:
            for i, block in enumerate(out.split("Memory Device")[1:]):
                f = dict(re.findall(r"^\s*([^:\n]+):\s*(.+)$", block, re.M))
                size = f.get("Size", "")
                if not size or "No Module" in size:
                    continue
                kind, rated = f.get("Type", ""), f.get("Speed", "").split()[0] if f.get("Speed") else ""
                running = (f.get("Configured Memory Speed") or f.get("Configured Clock Speed") or "").split()[0:1]
                d = Device(id=f"ram:{i}", name=f"{size} {kind}-{rated} memory".replace("- ", " ").strip(),
                           category=Category.MEMORY, internal=True, restartable=False,
                           location=f.get("Locator", f"Slot {i + 1}"), bus="memory")
                d.metrics.update({"Capacity": size, "Type": kind})
                if rated.isdigit():
                    d.metrics["Rated speed"] = f"{rated} MT/s"
                if running and running[0].isdigit():
                    d.metrics["Running at"] = f"{running[0]} MT/s"
                    if rated.isdigit() and int(running[0]) < int(rated):
                        d.add("link", Health.WARNING, f"Running at {running[0]} MT/s, below its rated {rated} MT/s",
                              "link")
                if f.get("Part Number", "").strip():
                    d.metrics["Part number"] = f["Part Number"].strip()
                mods.append(d)
        if mods:
            return mods
        total = 0
        for line in _read(self.proc / "meminfo").splitlines():
            if line.startswith("MemTotal:"):
                total = _int(line.split()[1], 0) or 0
        if not total:
            return []
        d = Device(id="ram:total", name=f"System memory ({total / 2**20:.1f} GB)", category=Category.MEMORY,
                   internal=True, restartable=False, location="Memory slots", bus="memory")
        d.metrics["Module details"] = "run as root (dmidecode) to see each module and its speed"
        return [d]

    def _monitors(self) -> list[Device]:
        out = []
        drm = self.sys / "class" / "drm"
        if not drm.is_dir():
            return out
        for conn in sorted(drm.iterdir()):
            if "-" not in conn.name or _read(conn / "status") != "connected":
                continue
            port = conn.name.split("-", 1)[1]
            internal = port.startswith(("eDP", "LVDS", "DSI"))
            d = Device(id=f"monitor:{conn.name}", name=("Built-in display" if internal else "External display")
                       + f" ({port})", category=Category.DISPLAY, internal=internal, restartable=False,
                       location=f"Display port {port}", bus="drm")
            modes = _read(conn / "modes").splitlines()
            if modes:
                d.metrics["Resolution"] = modes[0].replace("x", " x ")
            out.append(d)
        return out

    def _attach_net(self, devices: list[Device]) -> None:
        root = self.sys / "class" / "net"
        if not root.is_dir():
            return
        for iface in root.iterdir():
            if not (iface / "device").exists():
                continue
            owner = self._owner_of(devices, str((iface / "device").resolve()))
            if owner is None:
                continue
            owner.metrics["Adapter name"] = iface.name
            state = _read(iface / "operstate")
            if state:
                owner.metrics["Connection"] = state
            speed = _int(_read(iface / "speed"))
            if speed and speed > 0:
                owner.metrics["Link speed"] = f"{speed / 1000:g} Gbps" if speed >= 1000 else f"{speed} Mbps"

    def _usb_devices(self) -> list[Device]:
        out = []
        root = self.sys / "bus" / "usb" / "devices"
        if not root.is_dir():
            return out
        for entry in sorted(root.iterdir()):
            name = entry.name
            if ":" in name or not (entry / "idVendor").exists():
                continue
            real = entry.resolve()
            vid, pid = _read(entry / "idVendor").lower(), _read(entry / "idProduct").lower()
            product = _read(entry / "product") or f"USB device {vid}:{pid}"
            maker = _read(entry / "manufacturer")
            dev_class = _read(entry / "bDeviceClass")
            busnum = _read(entry / "busnum")
            ifaces = []
            for itf in sorted(entry.glob(f"{name}:*")):
                ifaces.append((_read(itf / "bInterfaceClass").lower(), _read(itf / "bInterfaceSubClass").lower(),
                               _read(itf / "bInterfaceProtocol").lower(), _driver(itf)))
            classes = {i[0] for i in ifaces}
            is_root = name.startswith("usb")
            cat: Category | None
            if is_root:
                cat, product = Category.USB, f"USB root hub (bus {busnum})"
            elif dev_class == "09" or "09" in classes:
                cat = Category.USB
            elif looks_like_fingerprint(product, vid, pid):
                cat = Category.FINGERPRINT
            elif "0e" in classes:
                cat = Category.CAMERA
            elif "e0" in classes:
                cat = Category.BLUETOOTH
            elif "01" in classes:
                cat = Category.AUDIO
            elif "03" in classes:
                protos = {i[2] for i in ifaces if i[0] == "03"}
                cat = category_from_name(product) or (
                    Category.KEYBOARD if "01" in protos else Category.POINTING if "02" in protos else Category.OTHER)
            elif "08" in classes:
                cat = Category.STORAGE
            elif "0b" in classes:
                cat = Category.SMART_CARD
            elif "07" in classes:
                cat = Category.PRINTER
            elif classes & {"02", "0a"} or any(i[3] in ("ftdi_sio", "ch341", "cp210x", "pl2303", "cdc_acm")
                                                 for i in ifaces):
                cat = Category.PORTS
            else:
                cat = category_from_name(product) or Category.OTHER
            removable = _read(entry / "removable")
            d = Device(
                id=str(real), name=product, category=cat, platform_class=f"usb:{dev_class or '00'}",
                vendor=maker, driver=",".join(sorted({i[3] for i in ifaces if i[3]})), bus="usb",
                location=f"USB bus {busnum}" + ("" if is_root else f", port {_read(entry / 'devpath')}"),
                internal={"fixed": True, "removable": False}.get(removable),
                parent_id=str(real.parent) if not is_root else "",
                restartable=not is_root and cat not in (Category.STORAGE, Category.USB),
                services=list(SERVICES.get(cat, [])),
                extra={"kind": "usb", "sysname": name, "vid": vid, "pid": pid},
            )
            if _read(entry / "authorized", "1") == "0":
                d.add("status", Health.DISABLED, "Turned off (USB authorisation disabled)", "disabled")
            elif ifaces and not any(i[3] for i in ifaces) and cat not in (Category.FINGERPRINT, Category.OTHER) \
                    and not is_root:
                d.add("status", Health.WARNING, "No driver is bound to this device", "driver")
            version, speed = _read(entry / "version"), _read(entry / "speed")
            try:
                if float(version) >= 3.0 and speed in ("480", "12", "1.5") and cat != Category.USB:
                    d.add("link", Health.WARNING,
                          f"USB {version} device is running at USB 2 speed ({speed} Mbit/s)", "link")
            except ValueError:
                pass
            if speed:
                d.metrics["Link speed"] = f"{speed} Mbit/s"
            if cat == Category.OTHER and not d.findings:
                continue
            out.append(d)
        return out

    def _pci_names(self) -> dict[str, str]:
        code, text, _ = run(["lspci", "-mm"], timeout=10)
        names = {}
        if code == 0:
            for line in text.splitlines():
                parts = shlex.split(line)
                if len(parts) >= 4:
                    names[parts[0]] = f"{parts[2]} {parts[3]}"
        return names

    def _pci_devices(self) -> list[Device]:
        out = []
        root = self.sys / "bus" / "pci" / "devices"
        if not root.is_dir():
            return out
        names = self._pci_names()
        for entry in sorted(root.iterdir()):
            cls = _read(entry / "class")[:6]
            cat = PCI_CLASSES.get(cls)
            if cat is None:
                continue
            slot = entry.name
            short = slot[5:] if slot.startswith("0000:") else slot
            drv = _driver(entry)
            d = Device(
                id=str(entry.resolve()), name=names.get(short) or f"PCI device {_read(entry / 'vendor')[2:]}:"
                f"{_read(entry / 'device')[2:]}", category=cat, platform_class=f"pci:{cls}",
                driver=drv, bus="pci", location=f"PCI {short}", internal=True,
                restartable=cat != Category.USB, services=list(SERVICES.get(cat, [])),
                extra={"kind": "pci", "sysname": slot},
            )
            if not drv:
                d.add("status", Health.WARNING, "No driver is loaded for this device", "driver")
            out.append(d)
        return out

    def _input_devices(self) -> list[Device]:
        out = []
        text = _read(self.proc / "bus" / "input" / "devices")
        for block in text.split("\n\n"):
            name = re.search(r'^N: Name="(.*)"$', block, re.M)
            sysfs = re.search(r"^S: Sysfs=(\S+)$", block, re.M)
            handlers = re.search(r"^H: Handlers=(.*)$", block, re.M)
            if not name or not sysfs:
                continue
            n, path = name.group(1), sysfs.group(1)
            if "/usb" in path or _INPUT_SKIP.search(n):
                continue
            h = handlers.group(1) if handlers else ""
            cat = category_from_name(n)
            if cat is None:
                cat = Category.KEYBOARD if "kbd" in h and "AT " in n else (
                    Category.POINTING if "mouse" in h else None)
            if cat not in (Category.KEYBOARD, Category.POINTING, Category.TOUCH, Category.SENSOR):
                continue
            full = self.sys / path.lstrip("/")
            bus = "i2c" if "/i2c" in path else "serio" if "/serio" in path else "platform"
            parent = self._driver_owner(full)
            out.append(Device(
                id="input:" + path, name=n, category=cat, platform_class="input", bus=bus,
                location={"i2c": "Internal I2C bus", "serio": "Internal PS/2 bus"}.get(bus, "Internal"),
                internal=True, parent_id=str(parent) if parent else "",
                driver=_driver(parent) if parent else "",
                # Rebinding the built-in keyboard driver could leave the user without a keyboard.
                restartable=bool(parent) and cat != Category.KEYBOARD,
                extra={"kind": "driver", "owner": str(parent) if parent else ""},
            ))
        return out

    def _driver_owner(self, path: Path) -> Path | None:
        """Nearest ancestor of a sysfs path that has a driver bound (what we can rebind)."""
        p = path
        stop = self.sys / "devices"
        for _ in range(12):
            if p == stop or p == p.parent:
                return None
            if (p / "driver").is_symlink():
                return p
            p = p.parent
        return None

    def _owner_of(self, devices: list[Device], path: str) -> Device | None:
        best, best_len = None, -1
        for d in devices:
            if d.id.startswith("/") and (path == d.id or path.startswith(d.id + "/")) and len(d.id) > best_len:
                best, best_len = d, len(d.id)
        return best

    def _attach_rfkill(self, devices: list[Device]) -> None:
        root = self.sys / "class" / "rfkill"
        if not root.is_dir():
            return
        for rk in root.iterdir():
            kind = _read(rk / "type")
            if kind not in ("bluetooth", "wlan"):
                continue
            owner = self._owner_of(devices, str(rk.resolve()))
            if owner is None:
                continue
            if _read(rk / "hard") == "1":
                owner.add("status", Health.DISABLED, "Blocked by a hardware switch or Fn key", "switch")
            elif _read(rk / "soft") == "1":
                owner.add("status", Health.DISABLED, "Turned off in software (airplane mode or settings)", "switch")

    def kernel_log(self) -> str:
        if self._kernel_log is not None:
            return self._kernel_log
        for cmd in (["journalctl", "-k", "-b", "--no-pager", "-q", "-o", "cat", "-p", "warning"],
                    ["dmesg", "--level=err,warn", "-t"]):
            code, out, _ = run(cmd, timeout=20)
            if code == 0 and out.strip():
                return out
        return ""

    def _apply_kernel_log(self, devices: list[Device], ctx: RunContext) -> None:
        text = self.kernel_log()
        if not text:
            return
        by_sysname = {d.extra.get("sysname"): d for d in devices if d.extra.get("kind") == "usb"}
        failing: dict[str, str] = {}
        resets: dict[str, int] = {}
        for line in text.splitlines():
            m = _K_ENUM_FAIL.search(line)
            if m:
                err = m.group(2) or m.group(3) or ""
                failing[m.group(1)] = err
                continue
            m = _K_OVERCURRENT.search(line)
            if m:
                bus, port = m.group(1), m.group(2)
                d = Device(id=f"usb-port:{bus}-{port}", name=f"USB port {port} (bus {bus})",
                           category=Category.USB, bus="usb", location=f"USB bus {bus}, port {port}",
                           restartable=False)
                d.add("log", Health.FAILED, "The port cut power because of an over-current: a short circuit in "
                      "the device, its cable or the port", "hardware")
                if d.id not in {x.id for x in devices}:
                    devices.append(d)
                continue
            m = _K_RESET.search(line)
            if m:
                resets[m.group(1)] = resets.get(m.group(1), 0) + 1
                continue
            m = _K_IOERR.search(line)
            if m:
                dev = m.group(1) or m.group(2)
                for d in devices:
                    if d.category == Category.STORAGE and d.extra.get("block") == dev:
                        d.add("log", Health.WARNING, "Kernel reported read/write (I/O) errors", "hardware")
        for port, err in failing.items():
            existing = by_sysname.get(port)
            if existing is not None:
                existing.add("log", Health.WARNING,
                             f"Kernel had trouble talking to this device (error {err or 'enumeration'})", "unstable")
                continue
            bus, _, path = port.partition("-")
            d = Device(id=f"usb-port:{port}", name="Unrecognised USB device", category=Category.USB,
                       bus="usb", location=f"USB bus {bus}, port {path}", restartable=False)
            d.add("log", Health.FAILED,
                  f"A device on this port fails to identify itself (error {err or '?'}) - typical of a damaged "
                  "device, cable or port", "hardware")
            devices.append(d)
        for port, n in resets.items():
            d = by_sysname.get(port)
            if d is not None and n >= 5:
                d.add("log", Health.WARNING, f"Reset {n} times since boot", "unstable")

    def _check_services(self, devices: list[Device]) -> None:
        if not shutil.which("systemctl"):
            return
        wanted = sorted({s for d in devices for s in d.services})
        for svc in wanted:
            _, enabled, _ = run(["systemctl", "is-enabled", svc], timeout=10)
            _, active, _ = run(["systemctl", "is-active", svc], timeout=10)
            if enabled.strip() == "enabled" and active.strip() not in ("active", "activating"):
                for d in devices:
                    if svc in d.services:
                        d.add("service", Health.WARNING, f"Service '{svc}' is not running", "service")

    def _batteries(self) -> list[Device]:
        out = []
        root = self.sys / "class" / "power_supply"
        if not root.is_dir():
            return out
        for ps in sorted(root.iterdir()):
            if _read(ps / "type") != "Battery" or _read(ps / "scope") == "Device":
                continue  # skip mouse/keyboard batteries
            full = _int(_read(ps / "energy_full")) or _int(_read(ps / "charge_full"))
            design = _int(_read(ps / "energy_full_design")) or _int(_read(ps / "charge_full_design"))
            name = " ".join(x for x in (_read(ps / "manufacturer"), _read(ps / "model_name")) if x) or ps.name
            d = Device(id=f"battery:{ps.name}", name=f"Battery {ps.name}" + (f" ({name})" if name != ps.name else ""),
                       category=Category.BATTERY, bus="acpi", location="Internal battery", internal=True,
                       restartable=False)
            cap = _read(ps / "capacity")
            if cap:
                d.metrics["Charge"] = f"{cap}%"
            status = _read(ps / "status")
            if status:
                d.metrics["State"] = status
            assess_battery(d, pct(full or 0, design or 0), _int(_read(ps / "cycle_count")),
                           condition="" if _read(ps / "health") in ("", "Good", "Unknown") else _read(ps / "health"))
            out.append(d)
        return out

    def _disks(self) -> list[Device]:
        out = []
        root = self.sys / "block"
        if not root.is_dir():
            return out
        smart = bool(shutil.which("smartctl")) and hasattr(os, "geteuid") and os.geteuid() == 0
        for blk in sorted(root.iterdir()):
            if re.match(r"(loop|ram|zram|dm-|md|sr|fd|nbd)", blk.name):
                continue
            model = _read(blk / "device" / "model") or blk.name
            size = (_int(_read(blk / "size"), 0) or 0) * 512
            if size == 0:
                continue
            removable = _read(blk / "removable") == "1" or "/usb" in str(blk.resolve())
            d = Device(id=f"disk:{blk.name}", name=model if model == blk.name else f"{model} ({blk.name})",
                       category=Category.STORAGE,
                       bus="nvme" if blk.name.startswith("nvme") else "usb" if "/usb" in str(blk.resolve()) else "sata",
                       location=f"/dev/{blk.name}", internal=not removable, restartable=False,
                       extra={"block": blk.name})
            d.metrics["Size"] = f"{size / 1e9:.0f} GB"
            d.metrics["Type"] = "HDD" if _read(blk / "queue" / "rotational") == "1" else "SSD"
            if smart:
                self._smart(d, blk.name)
            else:
                d.metrics["SMART"] = "run as root with smartctl installed to read"
            out.append(d)
        return out

    def _smart(self, d: Device, name: str) -> None:
        code, text, _ = run(["smartctl", "-H", "-A", "-j", f"/dev/{name}"], timeout=30)
        try:
            j = json.loads(text)
        except ValueError:
            return
        passed = (j.get("smart_status") or {}).get("passed")
        nv = j.get("nvme_smart_health_information_log") or {}
        temp = (j.get("temperature") or {}).get("current")
        assess_storage(d, healthy=passed if passed is not None else None,
                       status_text="" if passed is None else ("PASSED" if passed else "FAILED"),
                       wear_pct=nv.get("percentage_used"), media_errors=nv.get("media_errors") or None,
                       temperature_c=temp)

    # ------------------------------------------------------------- functional
    def functional_checks(self, devices: list[Device], ctx: RunContext) -> None:
        fps = [d for d in devices if d.present and d.category == Category.FINGERPRINT]
        if fps:
            self._check_fprintd(fps)
        cams = [d for d in devices if d.present and d.category == Category.CAMERA]
        if cams and ctx.options.camera_test:
            probes.check_cameras(cams, ctx)

    def _check_fprintd(self, fps: list[Device]) -> None:
        code, out, err = run(["busctl", "--system", "call", "net.reactivated.Fprint",
                              "/net/reactivated/Fprint/Manager", "net.reactivated.Fprint.Manager",
                              "GetDevices"], timeout=15)
        for d in fps:
            d.metrics["Touch test"] = "not available on Linux (use fprintd-verify)"
        if code != 0:
            for d in fps:
                d.add("functional", Health.WARNING,
                      "fprintd is not installed or not running - Linux cannot use this reader", "driver")
            return
        m = re.match(r"ao (\d+)", out.strip())
        if m and int(m.group(1)) == 0:
            for d in fps:
                d.add("functional", Health.WARNING,
                      "fprintd does not see this reader (unsupported by libfprint, or the reader is not answering)",
                      "driver")
        else:
            for d in fps:
                d.metrics["fprintd"] = "Reader available"

    # ------------------------------------------------------------- updates
    @property
    def supports_updates(self) -> bool:  # type: ignore[override]
        return bool(shutil.which("fwupdmgr"))

    def check_driver_updates(self, devices: list[Device], ctx: RunContext) -> list[Device]:
        if not shutil.which("fwupdmgr"):
            ctx.log("fwupd is not installed - skipping the firmware update check. "
                    "(Linux drivers themselves are updated with the kernel / package manager.)")
            return []
        ctx.log("Asking fwupd (LVFS) for firmware updates...")
        code, out, err = run(["fwupdmgr", "get-updates", "--json", "--no-unreported-check"], timeout=180)
        try:
            data = json.loads(out) if out.strip() else {}
        except ValueError:
            data = {}
        if code not in (0, 2) and not data:  # 2 = nothing to do
            ctx.log(f"fwupd check failed: {(err or out).strip()[:200]}")
            return []
        return apply_fwupd_updates(devices, data)

    def install_updates(self, update_ids: list[str], ctx: RunContext) -> list[RepairResult]:
        results = []
        for uid in update_ids:
            if not _FWUPD_ID.match(uid):
                results.append(RepairResult(uid, False, "", "Not a fwupd device id"))
                continue
            ctx.log(f"Installing firmware update for {uid[:8]}... (fwupd may ask for your password)")
            code, out, err = run(["fwupdmgr", "update", uid, "-y", "--no-reboot-check"], timeout=1800)
            reboot = "restart" in (out + err).lower() or "reboot" in (out + err).lower()
            results.append(RepairResult(uid, code == 0, "fwupd", "" if code == 0 else (err or out).strip()[:200],
                                        reboot))
        return results

    # ------------------------------------------------------------- repair
    def _safe_sys(self, path: str) -> str | None:
        """Only act on real paths under /sys/devices, never on anything else."""
        real = os.path.realpath(path)
        base = os.path.realpath(str(self.sys / "devices"))
        if not real.startswith(base + os.sep) or real.count(os.sep) - base.count(os.sep) < 2:
            return None
        if any(c in real for c in "\n\r\x00"):
            return None
        return real

    def _restart_cmd(self, d: Device) -> str | None:
        kind = d.extra.get("kind")
        if kind == "usb":
            p = self._safe_sys(d.id)
            if not p:
                return None
            q = shlex.quote(p + "/authorized")
            return f"echo 0 > {q} && sleep 1 && echo 1 > {q}"
        owner = d.extra.get("owner") if kind == "driver" else d.id if kind == "pci" else None
        if not owner:
            return None
        p = self._safe_sys(owner)
        drv = os.path.realpath(os.path.join(p, "driver")) if p else ""
        if not p or not drv.startswith(os.path.realpath(str(self.sys / "bus")) + os.sep):
            return None
        dev, unbind, bind = shlex.quote(os.path.basename(p)), shlex.quote(drv + "/unbind"), shlex.quote(drv + "/bind")
        return f"echo {dev} > {unbind} && sleep 1 && echo {dev} > {bind}"

    def _execute(self, steps: list[tuple[str, str]], services: list[str], ctx: RunContext) -> list[RepairResult]:
        lines = ["#!/bin/sh"]
        for s in reversed(services):
            lines.append(f"systemctl stop {shlex.quote(s)} 2>/dev/null")
        for i, (_, cmd) in enumerate(steps):
            lines.append(f"if ( {cmd} ) 2>/dev/null; then echo 'R|{i}|ok'; else echo 'R|{i}|fail'; fi")
        for s in services:
            lines.append(f"systemctl start {shlex.quote(s)} 2>/dev/null")
        lines.append("command -v udevadm >/dev/null && udevadm settle -t 10")
        script = "\n".join(lines) + "\n"
        if os.geteuid() == 0:
            cmd = ["sh", "-c", script]
        elif shutil.which("pkexec"):
            ctx.log("Asking for your password (pkexec)...")
            cmd = ["pkexec", "sh", "-c", script]
        else:
            return [RepairResult(i, False, "", "Root rights are needed (pkexec not found)") for i, _ in steps]
        code, out, err = run(cmd, timeout=180)
        if code in (126, 127) and "R|" not in out:
            return [RepairResult(i, False, "", "Root permission was declined") for i, _ in steps]
        res: dict[int, bool] = {}
        for line in out.splitlines():
            parts = line.strip().split("|")
            if len(parts) == 3 and parts[0] == "R" and parts[1].isdigit():
                res[int(parts[1])] = parts[2] == "ok"
        return [RepairResult(dev_id, res.get(i, False), "sysfs rebind", "" if res.get(i) else "command failed")
                for i, (dev_id, _) in enumerate(steps)]

    def repair(self, devices: list[Device], ctx: RunContext) -> list[RepairResult]:
        steps, results, services = [], [], []
        for d in devices:
            services += [s for s in d.services if s in ALLOWED_SERVICES and s not in services]
            cmd = self._restart_cmd(d)
            if cmd:
                steps.append((d.id, cmd))
            elif not d.services:
                results.append(RepairResult(d.id, False, "", "No safe way to restart this device"))
            else:
                results.append(RepairResult(d.id, True, "service restart", ""))
        if steps or services:
            results += self._execute(steps, services, ctx)
        return results

    def deep_reset(self, devices: list[Device], ctx: RunContext) -> list[RepairResult]:
        steps, results = [], []
        for d in devices:
            if d.extra.get("kind") != "usb":
                results.append(RepairResult(d.id, False, "", "Deep reset is only available for USB devices"))
                continue
            p = self._safe_sys(d.id)
            parent = Path(p).parent if p else None
            sysname = d.extra.get("sysname", "")
            port_no = sysname.rsplit(".", 1)[-1].rsplit("-", 1)[-1]
            disable = None
            if parent is not None:
                for cand in parent.glob(f"*:1.0/*-port{port_no}/disable"):
                    disable = self._safe_sys(str(cand.parent))
            if disable:  # power-cycle just this port
                q = shlex.quote(disable + "/disable")
                steps.append((d.id, f"echo 1 > {q} && sleep 2 && echo 0 > {q}"))
            elif parent is not None and (parent / "authorized").exists() and self._safe_sys(str(parent)):
                q = shlex.quote(str(parent) + "/authorized")
                steps.append((d.id, f"echo 0 > {q} && sleep 2 && echo 1 > {q}"))
            else:
                results.append(RepairResult(d.id, False, "", "No hub/port to reset"))
        if steps:
            results += self._execute(steps, [], ctx)
        return results

    # ---------------------------------------------------------- daily helpers
    @property
    def supports_network_reset(self) -> bool:  # type: ignore[override]
        return shutil.which("nmcli") is not None

    def reset_network(self, full: bool, ctx: RunContext) -> list[RepairResult]:
        import time
        if not shutil.which("nmcli"):
            return [RepairResult("network", False, "", "NetworkManager (nmcli) is not installed")]
        c1, _, e1 = run(["nmcli", "networking", "off"])
        time.sleep(2)
        c2, _, e2 = run(["nmcli", "networking", "on"])
        out = [RepairResult("Restart networking", c1 == 0 and c2 == 0, "nmcli networking off/on",
                            (e1 or e2).strip()[:200])]
        if shutil.which("resolvectl"):
            c, _, e = run(["resolvectl", "flush-caches"])
            out.append(RepairResult("Clear the DNS cache", c == 0, "resolvectl flush-caches", e.strip()[:200]))
        return out
