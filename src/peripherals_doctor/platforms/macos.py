"""macOS backend: system_profiler for detection. macOS does not let apps restart
hardware, so "repair" restarts the system daemons that own the device instead
(Bluetooth, camera, audio) or toggles Wi-Fi."""
from __future__ import annotations

import json
import os
import platform
import re

from ..models import Category, Device, Health, RepairResult, SystemInfo
from . import probes
from .assess import assess_battery, assess_storage
from .base import Backend, RunContext, run
from .classify import category_from_name, looks_like_fingerprint

DATA_TYPES = ["SPMemoryDataType", "SPDisplaysDataType",
              "SPHardwareDataType", "SPSoftwareDataType", "SPUSBDataType", "SPUSBHostDataType",
              "SPBluetoothDataType", "SPCameraDataType", "SPAudioDataType", "SPPowerDataType",
              "SPStorageDataType", "SPNVMeDataType", "SPAirPortDataType"]

# Fixed commands only - nothing from device names ever reaches a shell.
DAEMON_RESTART: dict[Category, str] = {
    Category.BLUETOOTH: "pkill -x bluetoothd",
    Category.CAMERA: "killall VDCAssistant AppleCameraAssistant 2>/dev/null; true",
    Category.AUDIO: "killall coreaudiod",
}


def _yes(v) -> bool:
    return str(v).strip().lower() in ("yes", "true", "1", "attrib_yes", "spusb_yes")


def _hex4(value) -> str:
    return re.sub(r"[^0-9a-f]", "", str(value or "").lower())[-4:]


def _walk(items, depth=0):
    for it in items or []:
        if isinstance(it, dict):
            yield it, depth
            yield from _walk(it.get("_items"), depth + 1)


def parse_profile(data: dict) -> list[Device]:
    """Pure function: system_profiler JSON -> devices (unit-tested with fixtures)."""
    out: list[Device] = []

    # USB (pre-macOS 15 and 15+ layouts)
    for key in ("SPUSBDataType", "SPUSBHostDataType"):
        for it, depth in _walk(data.get(key)):
            if depth == 0:
                continue  # bus entries
            name = str(it.get("_name") or it.get("USBDeviceKeyProductName") or "USB device")
            vid = _hex4(it.get("vendor_id") or it.get("USBDeviceKeyVendorID"))
            pid = _hex4(it.get("product_id") or it.get("USBDeviceKeyProductID"))
            builtin = any(_yes(v) for k, v in it.items() if "built" in k.lower())
            if "hub" in name.lower():
                cat = Category.USB
            elif looks_like_fingerprint(name, vid, pid):
                cat = Category.FINGERPRINT
            else:
                cat = category_from_name(name) or Category.OTHER
            loc = str(it.get("location_id") or it.get("USBKeyLocationID") or "")
            out.append(Device(
                id=f"usb:{loc or name}:{vid}:{pid}", name=name, category=cat, bus="usb",
                vendor=str(it.get("manufacturer") or it.get("USBDeviceKeyVendorName") or ""),
                location=f"USB location {loc}" if loc else "USB", internal=builtin or None,
                restartable=False,
            ))

    # Bluetooth controller
    for bt in data.get("SPBluetoothDataType") or []:
        ctrl = bt.get("controller_properties") or {}
        if not ctrl:
            continue
        d = Device(id="bluetooth:controller", name=str(ctrl.get("controller_chipset") or "Bluetooth controller"),
                   category=Category.BLUETOOTH, bus="internal", location="Built-in", internal=True)
        state = str(ctrl.get("controller_state") or "")
        if state and "on" not in state.lower():
            d.add("status", Health.DISABLED, "Bluetooth is turned off", "switch")
        out.append(d)

    # Cameras
    for cam in data.get("SPCameraDataType") or []:
        name = str(cam.get("_name") or "Camera")
        out.append(Device(id=f"camera:{cam.get('spcamera_unique-id') or name}", name=name,
                          category=Category.CAMERA, bus="internal" if "facetime" in name.lower() else "usb",
                          internal=True if "facetime" in name.lower() else None,
                          location="Built-in" if "facetime" in name.lower() else ""))

    # Audio devices
    for grp in data.get("SPAudioDataType") or []:
        for it in grp.get("_items") or []:
            name = str(it.get("_name") or "Audio device")
            transport = str(it.get("coreaudio_device_transport") or "")
            out.append(Device(id=f"audio:{name}", name=name, category=Category.AUDIO,
                              internal="builtin" in transport,
                              location=transport.replace("coreaudio_device_type_", "")))

    # Wi-Fi
    for grp in data.get("SPAirPortDataType") or []:
        for itf in grp.get("spairport_airport_interfaces") or []:
            iface = str(itf.get("_name") or "")
            if not re.fullmatch(r"en\d+", iface):
                continue
            d = Device(id=f"wifi:{iface}", name=f"Wi-Fi ({iface})", category=Category.NETWORK, internal=True,
                       location="Built-in", extra={"iface": iface})
            if "off" in str(itf.get("spairport_status_information") or "").lower():
                d.add("status", Health.DISABLED, "Wi-Fi is turned off", "switch")
            out.append(d)

    # Battery
    for p in data.get("SPPowerDataType") or []:
        if p.get("_name") != "spbattery_information":
            continue
        hi = p.get("sppower_battery_health_info") or {}
        d = Device(id="battery:internal", name="Battery", category=Category.BATTERY, internal=True,
                   restartable=False, location="Internal battery")
        cap = str(hi.get("sppower_battery_health_maximum_capacity") or "").rstrip("%")
        charge = (p.get("sppower_battery_charge_info") or {}).get("sppower_battery_state_of_charge")
        if charge is not None:
            d.metrics["Charge"] = f"{charge}%"
        assess_battery(d, int(cap) if cap.isdigit() else None,
                       int(hi.get("sppower_battery_cycle_count") or 0) or None,
                       condition=str(hi.get("sppower_battery_health") or ""))
        out.append(d)

    # Storage
    seen = set()
    for vol in data.get("SPStorageDataType") or []:
        drv = vol.get("physical_drive") or {}
        name = str(drv.get("device_name") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        smart = str(drv.get("smart_status") or "")
        d = Device(id=f"disk:{name}", name=name, category=Category.STORAGE, restartable=False,
                   internal=_yes(drv.get("is_internal_disk")), location=str(drv.get("protocol") or ""))
        d.metrics["Type"] = str(drv.get("medium_type") or "").upper()
        assess_storage(d, healthy=None if not smart or smart.lower() in ("verified", "not supported")
                       else False, status_text=smart)
        out.append(d)

    # Processor and memory
    hw = (data.get("SPHardwareDataType") or [{}])[0]
    chip = str(hw.get("chip_type") or hw.get("cpu_type") or "")
    if chip:
        cpu = Device(id="cpu:0", name=chip, category=Category.PROCESSOR, internal=True, restartable=False,
                     location="Logic board")
        cores = str(hw.get("number_processors") or "")
        if cores:
            cpu.metrics["Cores"] = cores.replace("proc ", "")
        if hw.get("current_processor_speed"):
            cpu.metrics["Speed"] = str(hw["current_processor_speed"])
        out.append(cpu)
    dimms = [it for grp in data.get("SPMemoryDataType") or [] for it in grp.get("_items") or []]
    for i, m in enumerate(dimms):
        size = str(m.get("dimm_size") or "")
        if not size or "empty" in size.lower():
            continue
        ram = Device(id=f"ram:{i}", name=f"{size} {m.get('dimm_type', '')} memory".strip(), category=Category.MEMORY,
                     internal=True, restartable=False, location=str(m.get("_name") or f"Slot {i + 1}"))
        ram.metrics.update({k: str(v) for k, v in (("Capacity", size), ("Type", m.get("dimm_type")),
                                                  ("Speed", m.get("dimm_speed"))) if v})
        out.append(ram)
    if not dimms and hw.get("physical_memory"):
        out.append(Device(id="ram:total", name=f"{hw['physical_memory']} unified memory", category=Category.MEMORY,
                          internal=True, restartable=False, location="Logic board",
                          metrics={"Capacity": str(hw["physical_memory"])}))
    # Graphics and displays
    for gpu in data.get("SPDisplaysDataType") or []:
        g = Device(id=f"gpu:{gpu.get('sppci_model', 'gpu')}", name=str(gpu.get("sppci_model") or "Graphics"),
                   category=Category.DISPLAY, internal=True, restartable=False, location="Graphics")
        if gpu.get("sppci_cores"):
            g.metrics["GPU cores"] = str(gpu["sppci_cores"])
        if gpu.get("spdisplays_vram"):
            g.metrics["Video memory"] = str(gpu["spdisplays_vram"])
        out.append(g)
        for mon in gpu.get("spdisplays_ndrvs") or []:
            internal = "internal" in str(mon.get("spdisplays_connection_type", "")).lower()
            md = Device(id=f"monitor:{mon.get('_name')}", name=str(mon.get("_name") or "Display"),
                        category=Category.DISPLAY, internal=internal, restartable=False,
                        location="Built-in" if internal else "External")
            res = mon.get("_spdisplays_resolution") or mon.get("_spdisplays_pixels")
            if res:
                md.metrics["Resolution"] = str(res)
            out.append(md)

    for d in out:
        if d.category not in DAEMON_RESTART and d.category != Category.NETWORK:
            d.restartable = False
    return [d for d in out if d.category != Category.OTHER or d.findings]


def parse_softwareupdate(text: str) -> list[Device]:
    """`softwareupdate -l` output -> one entry per pending update (drivers ship inside these)."""
    out = []
    for m in re.finditer(r"^\* Label: (.+)$\n\s*Title: ([^,]+)", text, re.M):
        label, title = m.group(1).strip(), m.group(2).strip()
        d = Device(id=f"swu:{label}", name=title, category=Category.OTHER, location="Software Update",
                   restartable=False)
        d.add_update({"id": label, "title": title, "date": "", "provider": "Apple", "source": "Software Update"})
        out.append(d)
    return out


class MacBackend(Backend):
    name = "macos"
    supports_repair = True

    def __init__(self) -> None:
        self._data: dict | None = None

    def _profile(self, refresh: bool = False) -> dict:
        if self._data is None or refresh:
            code, out, _ = run(["system_profiler", "-json", "-detailLevel", "mini", *DATA_TYPES], timeout=180)
            try:
                self._data = json.loads(out) if code == 0 else {}
            except ValueError:
                self._data = {}
        return self._data

    def system_info(self) -> SystemInfo:
        data = self._profile()
        hw = (data.get("SPHardwareDataType") or [{}])[0]
        sw = (data.get("SPSoftwareDataType") or [{}])[0]
        name = str(hw.get("machine_name") or "Mac")
        chassis = "Laptop" if "book" in name.lower() else "Desktop"
        info = SystemInfo(
            os_name="macOS", os_version=str(sw.get("os_version") or platform.mac_ver()[0]),
            arch=platform.machine(), hostname=platform.node(), manufacturer="Apple",
            model=f"{name} ({hw.get('machine_model', '')})".replace(" ()", ""), chassis=chassis,
            cpu=str(hw.get("chip_type") or hw.get("cpu_type") or ""),
            ram_gb=float(re.sub(r"[^\d.]", "", str(hw.get("physical_memory") or "0")) or 0),
            firmware=str(hw.get("boot_rom_version") or ""), is_admin=os.geteuid() == 0,
            backend=self.name, can_repair=True,
        )
        info.notes.append("macOS does not allow apps to restart hardware directly; repairs restart the "
                          "system service that drives the device (Bluetooth, camera, audio) or toggle Wi-Fi.")
        return info

    def scan(self, ctx: RunContext) -> list[Device]:
        return parse_profile(self._profile(refresh=True))

    def check_driver_updates(self, devices: list[Device], ctx: RunContext) -> list[Device]:
        ctx.log("Checking Software Update (Mac drivers ship with macOS updates)...")
        code, out, err = run(["softwareupdate", "-l"], timeout=300)
        return parse_softwareupdate(out + "\n" + err)

    def functional_checks(self, devices: list[Device], ctx: RunContext) -> None:
        cams = [d for d in devices if d.category == Category.CAMERA]
        if cams and ctx.options.camera_test:
            probes.check_cameras(cams, ctx)

    def repair(self, devices: list[Device], ctx: RunContext) -> list[RepairResult]:
        cmds, results = [], []
        for d in devices:
            if d.category == Category.NETWORK and re.fullmatch(r"en\d+", d.extra.get("iface", "")):
                i = d.extra["iface"]
                cmds.append((d.id, f"networksetup -setairportpower {i} off; sleep 2; "
                                   f"networksetup -setairportpower {i} on"))
            elif d.category in DAEMON_RESTART:
                cmds.append((d.id, DAEMON_RESTART[d.category]))
            else:
                results.append(RepairResult(d.id, False, "", "macOS does not allow restarting this device"))
        if not cmds:
            return results
        script = "; ".join(dict.fromkeys(c for _, c in cmds)) + "; sleep 3"
        osa = f"do shell script {json.dumps(script)} with administrator privileges"
        ctx.log("Asking for administrator permission...")
        code, _, err = run(["osascript", "-e", osa], timeout=120)
        ok = code == 0
        msg = "" if ok else ("Administrator permission was declined" if "-128" in err else err.strip()[:200])
        return results + [RepairResult(i, ok, "service restart", msg) for i, _ in cmds]


    # ---------------------------------------------------------- daily helpers
    supports_network_reset = True

    def reset_network(self, full: bool, ctx: RunContext) -> list[RepairResult]:
        import time
        out: list[RepairResult] = []
        _, ports, _ = run(["networksetup", "-listallhardwareports"])
        m = re.search(r"Hardware Port: (?:Wi-Fi|AirPort)\s*\nDevice: (\S+)", ports)
        if m:
            dev = m.group(1)
            c1, _, e1 = run(["networksetup", "-setairportpower", dev, "off"])
            time.sleep(2)
            c2, _, e2 = run(["networksetup", "-setairportpower", dev, "on"])
            out.append(RepairResult("Turn Wi-Fi off and on", c1 == 0 and c2 == 0, "networksetup",
                                    (e1 or e2).strip()[:200]))
        osa = 'do shell script "dscacheutil -flushcache; killall -HUP mDNSResponder" with administrator privileges'
        c, _, e = run(["osascript", "-e", osa], timeout=120)
        out.append(RepairResult("Clear the DNS cache", c == 0, "dscacheutil + mDNSResponder",
                                "" if c == 0 else ("Administrator permission was declined" if "-128" in e
                                                   else e.strip()[:200])))
        return out
