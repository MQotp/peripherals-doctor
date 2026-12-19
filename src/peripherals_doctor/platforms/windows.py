"""Windows backend: PnP manager via PowerShell, Windows Biometric Framework via ctypes."""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import tempfile
import threading
from pathlib import Path

from ..models import Category, Device, Health, RepairResult, SystemInfo
from . import probes
from .assess import assess_battery, assess_storage
from .base import Backend, RunContext, run
from .classify import category_from_name, chassis_name, looks_like_fingerprint, pct

# PnP class -> category. Classes not listed here are ignored.
CLASS_MAP: dict[str, Category] = {
    "Biometric": Category.FINGERPRINT,
    "Camera": Category.CAMERA,
    "Image": Category.CAMERA,
    "MEDIA": Category.AUDIO,
    "AudioEndpoint": Category.AUDIO,
    "Bluetooth": Category.BLUETOOTH,
    "Net": Category.NETWORK,
    "Keyboard": Category.KEYBOARD,
    "Mouse": Category.POINTING,
    "HIDClass": Category.OTHER,  # refined by name
    "USB": Category.USB,
    "USBDevice": Category.OTHER,  # refined by name
    "Sensor": Category.SENSOR,
    "SensorCollection": Category.SENSOR,
    "SmartCardReader": Category.SMART_CARD,
    "SDHost": Category.CARD_READER,
    "MTD": Category.CARD_READER,
    "Ports": Category.PORTS,
    "Printer": Category.PRINTER,
    "Display": Category.DISPLAY,
    "Monitor": Category.DISPLAY,
    "Battery": Category.BATTERY,
}
# Classes where a device that vanished from the machine is worth reporting.
PHANTOM_CLASSES = ["Biometric", "Camera", "Image", "Bluetooth", "MEDIA", "Keyboard", "Mouse", "SDHost", "Sensor"]

# Windows services behind each category, in start order.
SERVICES: dict[Category, list[str]] = {
    Category.FINGERPRINT: ["WbioSrvc"],
    Category.CAMERA: ["FrameServer"],
    Category.BLUETOOTH: ["bthserv", "BthAvctpSvc"],
    Category.AUDIO: ["AudioEndpointBuilder", "Audiosrv"],
    Category.SMART_CARD: ["SCardSvr"],
    Category.SENSOR: ["SensorService"],
    Category.PRINTER: ["Spooler"],
}
ALLOWED_SERVICES = {s for names in SERVICES.values() for s in names}

INTERNAL_CONTAINER = "00000000-0000-0000-ffff-ffffffffffff"

# Software/logical enumerators: only interesting when they report a problem.
_LOGICAL_PREFIXES = ("SWD\\", "ROOT\\", "BTHENUM\\", "BTHLEDEVICE\\", "BTHLE\\", "HTREE\\", "UMB\\",
                     "ACPI_HAL\\", "STORAGE\\", "MMDEVAPI\\")
_VIRTUAL_NET = re.compile(r"wan miniport|virtual|vpn|loopback|kernel debug|tap-|hyper-v|wi-fi direct|teredo|isatap", re.I)
# Software devices Windows creates and removes by itself: a missing one is not a missing part.
_SOFTWARE_PHANTOM = re.compile(r"microsoft streaming|\bproxy\b|remote desktop|terminal server|virtual|"
                               r"microsoft kernel|hid keyboard device|hid-compliant mouse|vmware|hyper-v", re.I)
_USB_ENUM_FAIL = re.compile(r"descriptor request failed|port reset failed|set address failed|device failed enumeration", re.I)

# (severity, kind, message) per Device Manager problem code.
PROBLEM_CODES: dict[int, tuple[Health, str, str]] = {
    1: (Health.FAILED, "driver", "Not configured correctly (Code 1)"),
    3: (Health.FAILED, "driver", "Driver may be corrupted (Code 3)"),
    10: (Health.FAILED, "", "Device cannot start (Code 10)"),
    12: (Health.FAILED, "driver", "Not enough free resources (Code 12)"),
    14: (Health.WARNING, "driver", "Needs a restart of Windows to work (Code 14)"),
    18: (Health.FAILED, "driver", "Drivers need to be reinstalled (Code 18)"),
    19: (Health.FAILED, "driver", "Configuration in the registry is damaged (Code 19)"),
    21: (Health.WARNING, "", "Windows is removing this device (Code 21)"),
    22: (Health.DISABLED, "disabled", "Disabled in Device Manager (Code 22)"),
    24: (Health.FAILED, "", "Not present, not working, or missing drivers (Code 24)"),
    28: (Health.FAILED, "driver", "No driver installed (Code 28)"),
    29: (Health.DISABLED, "disabled", "Disabled in BIOS/UEFI firmware (Code 29)"),
    31: (Health.FAILED, "driver", "Driver failed to load (Code 31)"),
    32: (Health.FAILED, "driver", "Driver service is disabled (Code 32)"),
    37: (Health.FAILED, "driver", "Driver failed to initialise (Code 37)"),
    38: (Health.WARNING, "driver", "Old driver instance still in memory (Code 38)"),
    39: (Health.FAILED, "driver", "Driver is corrupted or missing (Code 39)"),
    40: (Health.FAILED, "driver", "Driver registry entry is invalid (Code 40)"),
    41: (Health.FAILED, "", "Driver loaded but cannot find the hardware (Code 41)"),
    43: (Health.FAILED, "hardware", "Windows stopped this device because it reported a failure (Code 43)"),
    45: (Health.MISSING, "missing", "Not connected (Code 45)"),
    47: (Health.WARNING, "", "Prepared for safe removal (Code 47)"),
    48: (Health.FAILED, "driver", "Driver is blocked (Code 48)"),
    52: (Health.FAILED, "driver", "Driver signature cannot be verified (Code 52)"),
}


# ------------------------------------------------------------------ PowerShell
_PS = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
_PREAMBLE = "$ErrorActionPreference='SilentlyContinue';$ProgressPreference='SilentlyContinue';" \
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8;\n"


def ps_quote(value: str) -> str:
    """Quote a value as a PowerShell single-quoted literal. PowerShell also treats
    the typographic quotes U+2018..U+201B as single quotes, so double those too."""
    out = []
    for ch in str(value):
        if ch in "\r\n\x00":
            raise ValueError("control character in PowerShell literal")
        if ch in "'\u2018\u2019\u201a\u201b":
            out.append(ch)
        out.append(ch)
    return "'" + "".join(out) + "'"


def _encode(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def run_ps(script: str, timeout: int = 120) -> tuple[int, str, str]:
    return run(_PS + ["-EncodedCommand", _encode(_PREAMBLE + script)], timeout=timeout)


def run_ps_json(script: str, timeout: int = 120):
    code, out, err = run_ps(script, timeout)
    out = out.strip()
    if not out:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


# ------------------------------------------------------------------ parsing (pure, unit-tested)
def human_location(location_info: str, instance_id: str) -> tuple[str, str]:
    """Return (bus, readable location) from DEVPKEY_Device_LocationInfo + instance id."""
    iid = instance_id.upper()
    bus = iid.split("\\", 1)[0].lower() if "\\" in iid else ""
    bus = {"hid": "hid", "usb": "usb", "pci": "pci", "acpi": "acpi", "bth": "bluetooth",
           "bthenum": "bluetooth", "intelaudio": "pci", "hdaudio": "pci"}.get(bus, bus)
    loc = (location_info or "").strip()
    m = re.match(r"Port_#0*(\d+)\.Hub_#0*(\d+)", loc, re.I)
    if m:
        return "usb", f"USB hub {int(m.group(2))}, port {int(m.group(1))}"
    m = re.match(r"PCI bus (\d+), device (\d+), function (\d+)", loc, re.I)
    if m:
        return "pci", f"PCI {int(m.group(1)):02x}:{int(m.group(2)):02x}.{m.group(3)}"
    if "I2C" in iid or "i2c" in loc.lower():
        bus = "i2c"
    return bus, loc


def categorize(cls: str, name: str, instance_id: str) -> Category | None:
    base = CLASS_MAP.get(cls)
    if base is None:
        return None
    if cls == "Biometric" and "face" in name.lower():
        return Category.CAMERA
    if cls == "Image" and re.search(r"scan", name, re.I):
        return Category.PRINTER
    if base in (Category.OTHER, Category.USB):
        m = re.search(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", instance_id, re.I)
        vid, pid = (m.group(1), m.group(2)) if m else ("", "")
        if looks_like_fingerprint(name, vid, pid):
            return Category.FINGERPRINT
        if base == Category.OTHER:
            return category_from_name(name) or Category.OTHER
    return base


def parse_devices(items: list[dict]) -> list[Device]:
    """Turn the PnP JSON into Device objects with status findings."""
    out: list[Device] = []
    present_names: set[tuple[str, str]] = set()
    phantoms: list[Device] = []
    for it in items:
        iid = str(it.get("id") or "")
        cls = str(it.get("cls") or "")
        name = str(it.get("name") or it.get("busdesc") or iid)
        cat = categorize(cls, name, iid)
        if cat is None or not iid:
            continue
        code = int(it.get("code") or 0)
        status = str(it.get("status") or "")
        present = bool(it.get("present", True))
        upper = iid.upper()
        logical = upper.startswith(_LOGICAL_PREFIXES)
        has_problem = status in ("Error", "Degraded") or code not in (0, 45)

        if cat == Category.NETWORK and (_VIRTUAL_NET.search(name) or logical):
            continue
        if present and logical and not has_problem:
            continue
        if present and cat == Category.OTHER and not has_problem:
            continue  # vendor-defined HID collections etc.

        bus, location = human_location(str(it.get("location") or ""), iid)
        container = str(it.get("container") or "").strip("{}").lower()
        d = Device(
            id=iid, name=name, category=cat, platform_class=cls,
            vendor=str(it.get("mfr") or it.get("provider") or ""),
            driver=str(it.get("service") or ""), driver_version=str(it.get("drvver") or ""),
            bus=bus, location=location,
            internal=(container == INTERNAL_CONTAINER) if container else None,
            parent_id=str(it.get("parent") or ""),
            status_raw=status, problem_code=code or None, present=present,
            services=list(SERVICES.get(cat, [])),
            extra={"hwids": [str(h).upper() for h in as_list(it.get("hwids")) if h]},
        )
        if it.get("drvdate"):
            d.metrics["Driver date"] = str(it["drvdate"])
        if cls == "AudioEndpoint" or cat in (Category.BATTERY,):
            d.restartable = False  # endpoints are logical; restart their MEDIA parent instead
        if cat == Category.KEYBOARD and d.internal:
            d.restartable = False  # never risk the built-in keyboard

        if not present:
            if cls in PHANTOM_CLASSES and d.internal and not logical and not _SOFTWARE_PHANTOM.search(name):
                d.restartable = False
                d.location = location or "Previously installed"
                d.add("status", Health.WARNING,
                      "Was installed on this machine but is not detected anymore", "missing")
                phantoms.append(d)
            continue

        present_names.add((name.lower(), cat.value))
        if _USB_ENUM_FAIL.search(name):
            d.add("status", Health.FAILED,
                  "A USB device failed to identify itself to Windows - typical of a damaged device, cable or port",
                  "hardware")
        elif code in PROBLEM_CODES:
            sev, kind, msg = PROBLEM_CODES[code]
            d.add("status", sev, msg, kind)
        elif code:
            d.add("status", Health.FAILED, f"Device Manager reports problem code {code}")
        elif status == "Error":
            d.add("status", Health.FAILED, "Device Manager reports an error")
        elif status == "Degraded":
            d.add("status", Health.DEGRADED, "Device Manager reports the device is degraded")
        out.append(d)

    # Same device re-enumerated under a new id is not missing.
    out.extend(p for p in phantoms if (p.name.lower(), p.category.value) not in present_names)
    return out


def apply_events(devices: list[Device], events: list[dict], hours: int) -> None:
    counts: dict[str, int] = {}
    by_upper = {d.id.upper(): d for d in devices if d.present}
    for ev in events:
        msg = str(ev.get("msg") or "").upper()
        for uid in by_upper:
            if uid and uid in msg:
                counts[uid] = counts.get(uid, 0) + 1
    for uid, n in counts.items():
        d = by_upper[uid]
        d.add("log", Health.WARNING,
              f"{n} driver/start-up error(s) in the Windows event log in the last {hours} h", "unstable")


def apply_services(devices: list[Device], services: list[dict]) -> None:
    stopped = {s["name"]: s for s in services
               if s.get("start") in ("Automatic", "2") and s.get("status") not in ("Running", "4")}
    for d in devices:
        for name in d.services:
            if name in stopped and d.present:
                d.add("service", Health.WARNING, f"Windows service '{name}' is not running", "service")


def battery_devices(items: list[dict], existing: list[Device]) -> list[Device]:
    """Attach battery health to the PnP battery devices (or create entries)."""
    pnp = [d for d in existing if d.category == Category.BATTERY and d.present]
    new: list[Device] = []
    for i, b in enumerate(items):
        if i < len(pnp):
            d = pnp[i]
        else:
            d = Device(id=f"battery:{i}", name=str(b.get("name") or "Battery"), category=Category.BATTERY,
                       internal=True, restartable=False, bus="acpi", location="Internal battery")
            new.append(d)
        d.restartable = False
        design, full = int(b.get("design") or 0), int(b.get("full") or 0)
        charge = int(b.get("charge") if b.get("charge") is not None else -1)
        if charge >= 0:
            d.metrics["Charge"] = f"{charge}%"
        if design > 0 and full > 0:
            d.metrics["Design capacity"] = f"{design:,} mWh"
            d.metrics["Full charge capacity"] = f"{full:,} mWh"
        elif not design:
            d.metrics["Capacity vs. new"] = "needs administrator rights to read"
        assess_battery(d, pct(full, design) if design and full else None, int(b.get("cycles") or 0) or None)
    return new


def storage_devices(items: list[dict]) -> list[Device]:
    out = []
    for s in items:
        name = str(s.get("name") or "Disk")
        bus = str(s.get("bus") or "")
        d = Device(id=f"disk:{s.get('uid') or s.get('id')}", name=name, category=Category.STORAGE,
                   bus=bus.lower(), location=f"{bus} drive" if bus else "", restartable=False,
                   internal=bus.upper() not in ("USB", "SD", "MMC", "1394"))
        size = int(s.get("size") or 0)
        if size:
            d.metrics["Size"] = f"{size / 1e9:.0f} GB"
        if s.get("media"):
            d.metrics["Type"] = str(s["media"])
        if bus:
            d.metrics["Interface"] = bus
        rpm = int(s.get("rpm") or 0)
        if 0 < rpm < 100000:
            d.metrics["Spindle speed"] = f"{rpm:,} RPM"
        if s.get("fw"):
            d.metrics["Firmware"] = str(s["fw"])
        health = str(s.get("health") or "")
        errs = sum(max(int(s.get(k) or 0), 0) for k in ("rerr", "werr"))
        wear = int(s.get("wear") if s.get("wear") is not None else -1)
        temp = int(s.get("temp") if s.get("temp") is not None else -1)
        assess_storage(d, healthy=False if health == "Unhealthy" else None,
                       status_text=health, wear_pct=wear if wear >= 0 else None,
                       media_errors=errs or None, temperature_c=temp if temp > 0 else None)
        if health == "Warning":
            d.add("storage", Health.DEGRADED, "Windows reports this drive's health as 'Warning'", "hardware")
        out.append(d)
    return out


MEMORY_TYPES = {20: "DDR", 21: "DDR2", 24: "DDR3", 26: "DDR4", 27: "LPDDR", 28: "LPDDR2", 29: "LPDDR3",
                30: "LPDDR4", 34: "DDR5", 35: "LPDDR5"}


def _gb(n: int) -> str:
    gb = n / 2**30
    return f"{gb:.0f} GB" if gb >= 1 else f"{n / 2**20:.0f} MB"


def apply_inventory(devices: list[Device], data: dict) -> list[Device]:
    """Processor, memory modules, graphics, monitors and network link details. Returns new
    entries (CPU, RAM) and adds metrics to existing display/network devices."""
    out: list[Device] = []
    for c in as_list(data.get("cpus")):
        d = Device(id=f"cpu:{c.get('id') or len(out)}", name=str(c.get("name") or "Processor"),
                   category=Category.PROCESSOR, internal=True, restartable=False,
                   location=str(c.get("socket") or "Processor socket"), bus="cpu")
        if c.get("cores"):
            d.metrics["Cores / threads"] = f"{c['cores']} / {c.get('threads') or c['cores']}"
        if c.get("max"):
            d.metrics["Base speed"] = f"{int(c['max']) / 1000:.2f} GHz"
        if c.get("cur"):
            d.metrics["Current speed"] = f"{int(c['cur']) / 1000:.2f} GHz"
        if c.get("l3"):
            d.metrics["L3 cache"] = f"{int(c['l3']) / 1024:.0f} MB" if int(c["l3"]) >= 1024 else f"{c['l3']} KB"
        out.append(d)

    mods = [m for m in as_list(data.get("mem")) if int(m.get("cap") or 0) > 0]
    arr = as_list(data.get("memarr"))
    slots = sum(int(a.get("slots") or 0) for a in arr)
    max_kb = sum(int(a.get("max") or 0) for a in arr)
    for i, m in enumerate(mods):
        cap, rated, running = int(m["cap"]), int(m.get("speed") or 0), int(m.get("cfg") or 0)
        kind = MEMORY_TYPES.get(int(m.get("type") or 0), "")
        label = " ".join(x for x in (_gb(cap), f"{kind}-{rated}" if kind and rated else kind) if x)
        maker = str(m.get("mfr") or "")
        name = f"{label} memory" + (f" ({maker})" if maker and maker.lower() not in ("unknown", "undefined") else "")
        slot = " / ".join(x for x in (str(m.get("slot") or ""), str(m.get("bank") or "")) if x)
        d = Device(id=f"ram:{m.get('tag') or i}", name=name, category=Category.MEMORY, internal=True,
                   restartable=False, location=slot or f"Memory slot {i + 1}", bus="memory")
        d.metrics["Capacity"] = _gb(cap)
        if kind:
            d.metrics["Type"] = kind
        if rated:
            d.metrics["Rated speed"] = f"{rated} MT/s"
        if running:
            d.metrics["Running at"] = f"{running} MT/s"
        if m.get("part"):
            d.metrics["Part number"] = str(m["part"])
        if slots:
            d.metrics["Slots used"] = f"{len(mods)} of {slots}"
        if max_kb:
            d.metrics["Max supported"] = _gb(max_kb * 1024)
        if rated and running and running < rated:
            d.add("link", Health.WARNING, f"Running at {running} MT/s, below its rated {rated} MT/s (limited by the "
                  "processor, the BIOS, or mixed modules)", "link")
        out.append(d)

    by_upper = {d.id.upper(): d for d in devices}
    for g in as_list(data.get("gpus")):
        d = by_upper.get(str(g.get("pnp") or "").upper())
        if d is None:
            continue
        ram = int(g.get("ram") or 0)
        if ram > 0:
            d.metrics["Video memory"] = (">= 4 GB" if ram >= 4 * 2**30 - 2**20 else _gb(ram))
        if g.get("w") and g.get("h"):
            d.metrics["Resolution"] = f"{g['w']} x {g['h']}" + (f" @ {g['hz']} Hz" if g.get("hz") else "")
        if g.get("drv"):
            d.driver_version = d.driver_version or str(g["drv"])
    for mon in as_list(data.get("mons")):
        inst = str(mon.get("inst") or "").upper()
        inst = inst[:-2] if inst.endswith("_0") else inst
        d = by_upper.get(inst)
        if d is None:
            continue
        if mon.get("name"):
            d.name = str(mon["name"])
        if mon.get("year"):
            d.metrics["Made in"] = str(mon["year"])
    for n in as_list(data.get("nics")):
        d = by_upper.get(str(n.get("pnp") or "").upper())
        if d is None:
            continue
        status = str(n.get("status") or "")
        if status:
            d.metrics["Connection"] = status
        if n.get("speed") and status == "Up":
            d.metrics["Link speed"] = str(n["speed"])
        if n.get("name"):
            d.metrics["Adapter name"] = str(n["name"])
    return out


_WMI_SUFFIX = re.compile(r"_\d+$")


def apply_power(devices: list[Device], items: list[dict]) -> None:
    """Record whether Windows may switch each device (and the USB hub it hangs off) off to save power.

    That checkbox ("Allow the computer to turn off this device to save power") is the classic
    reason a fingerprint reader, Wi-Fi or Bluetooth is dead after the laptop wakes up."""
    flags: dict[str, bool] = {}
    for it in items:
        inst = _WMI_SUFFIX.sub("", str(it.get("inst") or "")).upper()
        if inst:
            flags[inst] = flags.get(inst, False) or bool(it.get("on"))
    for d in devices:
        own = flags.get(d.id.upper())
        if own is None:
            continue
        ids = [d.id] if own else []
        parent = (d.parent_id or "").upper()
        if d.category == Category.FINGERPRINT and parent.startswith("USB\\") and flags.get(parent):
            ids.append(d.parent_id)
        d.extra["power_ids"] = ids
        d.extra["power_saving"] = bool(ids)
        d.metrics["Power saving"] = ("Windows may switch it off to save power" if ids
                                     else "Off - Windows keeps it powered")


# ------------------------------------------------------------------ scripts
_SCAN = r"""
$classes=@(__CLASSES__); $phantom=@(__PHANTOM__)
$keys=@('DEVPKEY_Device_LocationInfo','DEVPKEY_Device_Parent','DEVPKEY_Device_ContainerId','DEVPKEY_Device_DriverVersion','DEVPKEY_Device_DriverProvider','DEVPKEY_Device_Service','DEVPKEY_Device_BusReportedDeviceDesc','DEVPKEY_Device_HardwareIds','DEVPKEY_Device_DriverDate')
function Is-Present($d){ if ($null -ne $d.Present) { [bool]$d.Present } else { [string]$d.Status -ne 'Unknown' } }
$devs=@(Get-PnpDevice | Where-Object { $pr=Is-Present $_; ($pr -and $classes -contains $_.Class) -or (-not $pr -and $phantom -contains $_.Class) })
$props=@{}
if ($devs.Count) { foreach ($p in @($devs | Get-PnpDeviceProperty -KeyName $keys)) { if (-not $props.ContainsKey($p.InstanceId)) { $props[$p.InstanceId]=@{} }; $props[$p.InstanceId][$p.KeyName]=$p.Data } }
$devices=@(foreach($d in $devs){ $p=$props[$d.InstanceId]; if(-not $p){$p=@{}}
 [pscustomobject]@{ id=$d.InstanceId; name=$d.FriendlyName; cls=[string]$d.Class; status=[string]$d.Status; code=[int]$d.ConfigManagerErrorCode; present=(Is-Present $d); mfr=[string]$d.Manufacturer;
  location=[string]$p['DEVPKEY_Device_LocationInfo']; parent=[string]$p['DEVPKEY_Device_Parent']; container=[string]$p['DEVPKEY_Device_ContainerId'];
  drvver=[string]$p['DEVPKEY_Device_DriverVersion']; provider=[string]$p['DEVPKEY_Device_DriverProvider']; service=[string]$p['DEVPKEY_Device_Service']; busdesc=[string]$p['DEVPKEY_Device_BusReportedDeviceDesc'];
  hwids=@($p['DEVPKEY_Device_HardwareIds'] | ForEach-Object { [string]$_ }); drvdate=$(if ($p['DEVPKEY_Device_DriverDate']) { ([datetime]$p['DEVPKEY_Device_DriverDate']).ToString('yyyy-MM-dd') } else { '' }) } })
$since=(Get-Date).AddHours(-__HOURS__)
$events=@(Get-WinEvent -FilterHashtable @{LogName='System';ProviderName='Microsoft-Windows-Kernel-PnP';Id=219,411;StartTime=$since} -MaxEvents 500 | ForEach-Object { [pscustomobject]@{ id=$_.Id; msg=$_.Message } })
$services=@(Get-Service -Name @(__SERVICES__) | ForEach-Object { [pscustomobject]@{ name=$_.Name; status=[string]$_.Status; start=[string]$_.StartType } })
$st=@(Get-CimInstance -Namespace root/wmi -ClassName BatteryStaticData); $fc=@(Get-CimInstance -Namespace root/wmi -ClassName BatteryFullChargedCapacity)
$cc=@(Get-CimInstance -Namespace root/wmi -ClassName BatteryCycleCount); $wb=@(Get-CimInstance Win32_Battery)
$batteries=@(for($i=0;$i -lt [Math]::Max($fc.Count,$wb.Count);$i++){ [pscustomobject]@{
  name=$(if($wb.Count -gt $i){[string]$wb[$i].Name}else{'Battery'}); design=$(if($st.Count -gt $i){[long]$st[$i].DesignedCapacity}else{0});
  full=$(if($fc.Count -gt $i){[long]$fc[$i].FullChargedCapacity}else{0}); cycles=$(if($cc.Count -gt $i){[long]$cc[$i].CycleCount}else{0});
  charge=$(if($wb.Count -gt $i){[int]$wb[$i].EstimatedChargeRemaining}else{-1}) } })
$disks=@(foreach($d in @(Get-PhysicalDisk)){ $r=$d | Get-StorageReliabilityCounter; [pscustomobject]@{
  id=[string]$d.DeviceId; uid=[string]$d.UniqueId; name=[string]$d.FriendlyName; media=[string]$d.MediaType; bus=[string]$d.BusType; health=[string]$d.HealthStatus; size=[long]$d.Size;
  rpm=[long]$d.SpindleSpeed; fw=[string]$d.FirmwareVersion;
  wear=$(if($r -and $null -ne $r.Wear){[int]$r.Wear}else{-1}); temp=$(if($r -and $null -ne $r.Temperature){[int]$r.Temperature}else{-1});
  rerr=$(if($r -and $null -ne $r.ReadErrorsUncorrected){[long]$r.ReadErrorsUncorrected}else{0}); werr=$(if($r -and $null -ne $r.WriteErrorsUncorrected){[long]$r.WriteErrorsUncorrected}else{0}) } })
$cpus=@(Get-CimInstance Win32_Processor | ForEach-Object { [pscustomobject]@{ id=[string]$_.DeviceID; name=([string]$_.Name).Trim(); cores=[int]$_.NumberOfCores; threads=[int]$_.NumberOfLogicalProcessors; max=[int]$_.MaxClockSpeed; cur=[int]$_.CurrentClockSpeed; l2=[int]$_.L2CacheSize; l3=[int]$_.L3CacheSize; socket=[string]$_.SocketDesignation } })
$mem=@(Get-CimInstance Win32_PhysicalMemory | ForEach-Object { [pscustomobject]@{ cap=[long]$_.Capacity; speed=[int]$_.Speed; cfg=[int]$_.ConfiguredClockSpeed; mfr=([string]$_.Manufacturer).Trim(); part=([string]$_.PartNumber).Trim(); slot=[string]$_.DeviceLocator; bank=[string]$_.BankLabel; type=[int]$_.SMBIOSMemoryType; tag=[string]$_.Tag } })
$memarr=@(Get-CimInstance Win32_PhysicalMemoryArray | ForEach-Object { [pscustomobject]@{ slots=[int]$_.MemoryDevices; max=[long]$_.MaxCapacityEx } })
$gpus=@(Get-CimInstance Win32_VideoController | ForEach-Object { [pscustomobject]@{ pnp=[string]$_.PNPDeviceID; name=[string]$_.Name; ram=[long]$_.AdapterRAM; drv=[string]$_.DriverVersion; w=[int]$_.CurrentHorizontalResolution; h=[int]$_.CurrentVerticalResolution; hz=[int]$_.CurrentRefreshRate } })
$mons=@(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorID | ForEach-Object { [pscustomobject]@{ inst=[string]$_.InstanceName; name=(($_.UserFriendlyName | Where-Object { $_ -ne 0 } | ForEach-Object { [char]$_ }) -join ''); mfr=(($_.ManufacturerName | Where-Object { $_ -ne 0 } | ForEach-Object { [char]$_ }) -join ''); year=[int]$_.YearOfManufacture } })
$pwr=@(Get-CimInstance -Namespace root/wmi -ClassName MSPower_DeviceEnable | ForEach-Object { [pscustomobject]@{ inst=[string]$_.InstanceName; on=[bool]$_.Enable } })
$nics=@(Get-NetAdapter -Physical | ForEach-Object { [pscustomobject]@{ pnp=[string]$_.PnPDeviceID; name=[string]$_.Name; speed=[string]$_.LinkSpeed; status=[string]$_.Status; media=[string]$_.MediaType } })
ConvertTo-Json -InputObject ([pscustomobject]@{ devices=$devices; events=$events; services=$services; batteries=$batteries; disks=$disks; cpus=$cpus; mem=$mem; memarr=$memarr; gpus=$gpus; mons=$mons; nics=$nics; pwr=$pwr }) -Depth 4 -Compress
"""

_SYSINFO = r"""
$cs=Get-CimInstance Win32_ComputerSystem; $os=Get-CimInstance Win32_OperatingSystem
$en=Get-CimInstance Win32_SystemEnclosure | Select-Object -First 1; $cpu=Get-CimInstance Win32_Processor | Select-Object -First 1; $bios=Get-CimInstance Win32_BIOS
ConvertTo-Json -Compress -InputObject ([pscustomobject]@{ os=[string]$os.Caption; ver=[string]$os.Version; arch=[string]$os.OSArchitecture;
 mfr=[string]$cs.Manufacturer; model=[string]$cs.Model; pcsys=[int]$cs.PCSystemType; chassis=@($en.ChassisTypes | ForEach-Object {[int]$_});
 cpu=[string]$cpu.Name; ram=[long]$cs.TotalPhysicalMemory; bios=[string]$bios.SMBIOSBIOSVersion })
"""

# Runs elevated. Writes one JSON result list to __OUT__.
_REPAIR = r"""
$ErrorActionPreference='Continue'
$results=New-Object System.Collections.Generic.List[object]
function R($step,$ok,$method,$msg,$reboot){ $results.Add([pscustomobject]@{step=$step;ok=$ok;method=$method;message=[string]$msg;reboot=$reboot}) }
function Restart-Dev([int]$step,[string]$id){
  $null = & pnputil.exe /restart-device $id 2>&1; $c=$LASTEXITCODE
  if ($c -eq 0) { R $step $true 'pnputil /restart-device' '' $false; return }
  if ($c -eq 3010) { R $step $true 'pnputil /restart-device' 'a reboot is required to finish' $true; return }
  try { Disable-PnpDevice -InstanceId $id -Confirm:$false -ErrorAction Stop; Start-Sleep -Seconds 2
        Enable-PnpDevice -InstanceId $id -Confirm:$false -ErrorAction Stop; R $step $true 'disable + enable' '' $false }
  catch { R $step $false 'disable + enable' $_.Exception.Message ($c -eq 3010) }
}
function Stop-Svc([string]$n){ try { Stop-Service -Name $n -Force -ErrorAction Stop } catch {} }
function Start-Svc([string]$n){ try { $s=Get-Service -Name $n -ErrorAction Stop; if ($s.StartType -ne 'Disabled') { Start-Service -Name $n -ErrorAction Stop } } catch {} }
__STEPS__
& pnputil.exe /scan-devices | Out-Null
ConvertTo-Json -InputObject @($results) -Depth 3 | Set-Content -LiteralPath __OUT__ -Encoding UTF8
"""

# Runs elevated: switch "allow the computer to turn off this device" for each id.
_POWER = r"""
$ErrorActionPreference='Continue'
$results=New-Object System.Collections.Generic.List[object]
function R($step,$ok,$msg){ $results.Add([pscustomobject]@{step=$step;ok=$ok;method='power management';message=[string]$msg;reboot=$false}) }
$ids=@(__IDS__); $all=@(Get-CimInstance -Namespace root/wmi -ClassName MSPower_DeviceEnable)
for($i=0;$i -lt $ids.Count;$i++){ $id=$ids[$i]
  $objs=@($all | Where-Object { $_.InstanceName.StartsWith($id + '_', [StringComparison]::OrdinalIgnoreCase) })
  if (-not $objs.Count) { R $i $false 'This device has no power-saving switch'; continue }
  try { foreach($o in $objs){ Set-CimInstance -InputObject $o -Property @{Enable=__VALUE__} -ErrorAction Stop }; R $i $true '' }
  catch { R $i $false $_.Exception.Message } }
ConvertTo-Json -InputObject @($results) -Depth 3 | Set-Content -LiteralPath __OUT__ -Encoding UTF8
"""

# Runs elevated: refresh the IP address and DNS; optionally reset Winsock and TCP/IP (needs a restart).
_NETFIX = r"""
$ErrorActionPreference='Continue'
$results=New-Object System.Collections.Generic.List[object]
function Step($name,$exe,$argv,$reboot){ $out = & $exe @argv 2>&1 | Out-String; $c=$LASTEXITCODE
  $results.Add([pscustomobject]@{step=$name;ok=($c -eq 0);method=(($exe,$argv) -join ' ');message=$(if($c -ne 0){$out.Trim()}else{''});reboot=($reboot -and $c -eq 0)}) }
Step 'Clear the DNS cache' 'ipconfig.exe' @('/flushdns') $false
Step 'Release the IP address' 'ipconfig.exe' @('/release') $false
Step 'Get a new IP address' 'ipconfig.exe' @('/renew') $false
if (__FULL__) {
  Step 'Reset Winsock' 'netsh.exe' @('winsock','reset') $true
  Step 'Reset TCP/IP' 'netsh.exe' @('int','ip','reset') $true
}
ConvertTo-Json -InputObject @($results) -Depth 3 | Set-Content -LiteralPath __OUT__ -Encoding UTF8
"""

_ELEVATE = r"""
$enc=(Get-Content -LiteralPath __ENC__ -Raw).Trim()
try { $p=Start-Process -FilePath 'powershell.exe' -Verb RunAs -WindowStyle Hidden -Wait -PassThru `
        -ArgumentList '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-EncodedCommand',$enc
      exit $p.ExitCode }
catch { Write-Output 'ELEVATION_DECLINED'; exit 5 }
"""


# ------------------------------------------------------------------ driver updates (Windows Update Agent)
_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

_WU_SEARCH = r"""
try {
  $s=New-Object -ComObject Microsoft.Update.Session; $s.ClientApplicationID='Peripherals Doctor'
  $r=$s.CreateUpdateSearcher().Search("IsInstalled=0 and Type='Driver' and IsHidden=0")
  $u=@(foreach($x in $r.Updates){ [pscustomobject]@{ id=[string]$x.Identity.UpdateID; title=[string]$x.Title;
    hwid=[string]$x.DriverHardwareID; model=[string]$x.DriverModel; provider=[string]$x.DriverProvider; cls=[string]$x.DriverClass;
    date=$(if($x.DriverVerDate){([datetime]$x.DriverVerDate).ToString('yyyy-MM-dd')}else{''}); eula=[bool]$x.EulaAccepted;
    reboot=[int]$x.InstallationBehavior.RebootBehavior;
    size=[long]$x.MaxDownloadSize } })
  ConvertTo-Json -Compress -InputObject ([pscustomobject]@{ ok=$true; updates=$u })
} catch { ConvertTo-Json -Compress -InputObject ([pscustomobject]@{ ok=$false; error=$_.Exception.Message }) }
"""

# Runs elevated. Never accepts a licence on the user's behalf: such updates are skipped.
_WU_INSTALL = r"""
$results=New-Object System.Collections.Generic.List[object]
function R($id,$ok,$msg,$reboot){ $results.Add([pscustomobject]@{id=$id;ok=$ok;message=[string]$msg;reboot=$reboot}) }
$ids=@(__IDS__)
try {
  $s=New-Object -ComObject Microsoft.Update.Session; $s.ClientApplicationID='Peripherals Doctor'
  $r=$s.CreateUpdateSearcher().Search("IsInstalled=0 and Type='Driver'")
  $coll=New-Object -ComObject Microsoft.Update.UpdateColl
  foreach($u in $r.Updates){ $id=[string]$u.Identity.UpdateID
    if($ids -contains $id){ if(-not $u.EulaAccepted){ R $id $false 'This update has a licence to accept - install it from Windows Update' $false } else { [void]$coll.Add($u) } } }
  if($coll.Count -gt 0){
    $d=$s.CreateUpdateDownloader(); $d.Updates=$coll; [void]$d.Download()
    $i=$s.CreateUpdateInstaller(); $i.Updates=$coll; $ir=$i.Install()
    for($k=0;$k -lt $coll.Count;$k++){ $res=$ir.GetUpdateResult($k)
      R ([string]$coll.Item($k).Identity.UpdateID) ($res.ResultCode -eq 2 -or $res.ResultCode -eq 3) ("result code " + $res.ResultCode) ([bool]$res.RebootRequired) } }
  foreach($id in $ids){ if(-not ($results | Where-Object { $_.id -eq $id })){ R $id $false 'No longer offered by Windows Update' $false } }
} catch { foreach($id in $ids){ R $id $false $_.Exception.Message $false } }
ConvertTo-Json -InputObject @($results) -Depth 3 | Set-Content -LiteralPath __OUT__ -Encoding UTF8
"""


def apply_driver_updates(devices: list[Device], updates: list[dict]) -> list[Device]:
    """Attach Windows Update driver offers to devices by hardware ID. Returns entries for
    offers that match none of the listed devices (e.g. chipset or firmware drivers)."""
    by_hwid: dict[str, Device] = {}
    for d in devices:
        for h in d.extra.get("hwids", []):
            by_hwid.setdefault(h, d)
    unmatched: dict[str, Device] = {}
    for u in updates:
        uid = str(u.get("id") or "")
        if not _GUID.match(uid):
            continue
        cls_name = str(u.get("cls") or "")
        info = {"id": uid, "title": str(u.get("title") or u.get("model") or "Driver update"),
                "date": str(u.get("date") or ""), "provider": str(u.get("provider") or ""),
                "source": "Windows Update", "kind": "firmware" if cls_name.lower() == "firmware" else "driver",
                "reboot": "yes" if int(u.get("reboot") or 0) else ""}
        hwid = str(u.get("hwid") or "").upper()
        target = by_hwid.get(hwid) or next(
            (d for h, d in by_hwid.items() if hwid and (h.startswith(hwid) or hwid.startswith(h))), None)
        if target is None:
            name = str(u.get("model") or u.get("title") or "Device")
            target = unmatched.get(name)
            if target is None:
                cls = str(u.get("cls") or "")
                cat = category_from_name(f"{name} {cls}") or (
                    Category.SYSTEM if cls.lower() in ("system", "other hardware", "firmware", "") else Category.OTHER)
                target = Device(id=f"wu:{uid}", name=name, category=cat,
                                vendor=info["provider"], location="Offered by Windows Update", restartable=False,
                                platform_class=cls)
                unmatched[name] = target
        target.add_update(info)
    return list(unmatched.values())



def is_admin() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ------------------------------------------------------------------ fingerprint (Windows Biometric Framework)
WINBIO_TYPE_FINGERPRINT = 0x00000008
WINBIO_POOL_SYSTEM = 1
_SCHEMA_SIZE = 2588  # sizeof(WINBIO_UNIT_SCHEMA)


def winbio_units() -> tuple[int, list[dict]]:
    """(hresult, [{unit, instance_id, description}]) for fingerprint units Windows Hello can use."""
    import ctypes
    winbio = ctypes.WinDLL("winbio.dll")
    fn = winbio.WinBioEnumBiometricUnits
    fn.argtypes = [ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_size_t)]
    fn.restype = ctypes.c_long
    arr, count = ctypes.c_void_p(), ctypes.c_size_t()
    hr = fn(WINBIO_TYPE_FINGERPRINT, ctypes.byref(arr), ctypes.byref(count))
    units = []
    if hr == 0 and arr.value:
        for i in range(count.value):
            base = arr.value + i * _SCHEMA_SIZE
            units.append({
                "unit": ctypes.c_ulong.from_address(base).value,
                "instance_id": ctypes.wstring_at(base + 20),
                "description": ctypes.wstring_at(base + 532),
            })
        winbio.WinBioFree(arr)
    return hr & 0xFFFFFFFF, units


def winbio_wait_for_touch(timeout_s: int) -> tuple[str, int]:
    """Block until a finger touches a sensor. Returns (state, hresult):
    state is 'ok', 'timeout' or 'error'."""
    import ctypes
    winbio = ctypes.WinDLL("winbio.dll")
    winbio.WinBioOpenSession.argtypes = [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
                                         ctypes.c_size_t, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    winbio.WinBioOpenSession.restype = ctypes.c_long
    winbio.WinBioLocateSensor.argtypes = [ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    winbio.WinBioLocateSensor.restype = ctypes.c_long
    session = ctypes.c_ulong()
    hr = winbio.WinBioOpenSession(WINBIO_TYPE_FINGERPRINT, WINBIO_POOL_SYSTEM, 0, None, 0,
                                  ctypes.c_void_p(1), ctypes.byref(session))  # WINBIO_DB_DEFAULT
    if hr != 0:
        return "error", hr & 0xFFFFFFFF
    result: dict[str, int] = {}

    def locate() -> None:
        unit = ctypes.c_ulong()
        result["hr"] = winbio.WinBioLocateSensor(session, ctypes.byref(unit))

    t = threading.Thread(target=locate, daemon=True)
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        winbio.WinBioCancel(session)
        t.join(5)
        if not t.is_alive():
            winbio.WinBioCloseSession(session)
        return "timeout", 0x800705B4
    winbio.WinBioCloseSession(session)
    hr = result.get("hr", -1)
    return ("ok" if hr == 0 else "error"), hr & 0xFFFFFFFF


# ------------------------------------------------------------------ backend
class WindowsBackend(Backend):
    name = "windows"
    supports_repair = True

    def __init__(self) -> None:
        self._sysinfo: SystemInfo | None = None

    def system_info(self) -> SystemInfo:
        if self._sysinfo:
            return self._sysinfo
        import platform
        raw = run_ps_json(_SYSINFO) or {}
        chassis = chassis_name(raw.get("chassis") or [], str(raw.get("model", "")), str(raw.get("mfr", "")))
        if chassis == "Unknown" and raw.get("pcsys") == 2:
            chassis = "Laptop"
        info = SystemInfo(
            os_name=str(raw.get("os") or f"Windows {platform.release()}"),
            os_version=str(raw.get("ver") or platform.version()),
            arch=str(raw.get("arch") or platform.machine()),
            hostname=platform.node(),
            manufacturer=str(raw.get("mfr") or "").strip(),
            model=str(raw.get("model") or "").strip(),
            chassis=chassis,
            cpu=str(raw.get("cpu") or platform.processor()).strip(),
            ram_gb=round(int(raw.get("ram") or 0) / 2**30, 1),
            firmware=str(raw.get("bios") or ""),
            is_admin=is_admin(),
            backend=self.name,
            can_repair=True,
        )
        if not info.is_admin:
            info.notes.append("Repairs will ask for administrator permission (UAC).")
        self._sysinfo = info
        return info

    def scan(self, ctx: RunContext) -> list[Device]:
        classes = ",".join(ps_quote(c) for c in CLASS_MAP)
        phantom = ",".join(ps_quote(c) for c in PHANTOM_CLASSES)
        services = ",".join(ps_quote(s) for s in sorted(ALLOWED_SERVICES))
        script = (_SCAN.replace("__CLASSES__", classes).replace("__PHANTOM__", phantom)
                  .replace("__SERVICES__", services).replace("__HOURS__", str(int(ctx.options.log_hours))))
        data = run_ps_json(script, timeout=240) or {}
        if not data:
            ctx.log("Could not read the device list from Windows (PowerShell returned nothing).")
        devices = parse_devices(as_list(data.get("devices")))
        apply_events(devices, as_list(data.get("events")), ctx.options.log_hours)
        apply_services(devices, as_list(data.get("services")))
        devices.extend(battery_devices(as_list(data.get("batteries")), devices))
        devices.extend(storage_devices(as_list(data.get("disks"))))
        devices.extend(apply_inventory(devices, data))
        apply_power(devices, as_list(data.get("pwr")))
        return devices

    # ---------------------------------------------------------- functional
    def functional_checks(self, devices: list[Device], ctx: RunContext) -> None:
        fps = [d for d in devices if d.present and d.category == Category.FINGERPRINT]
        if fps:
            self._check_fingerprint(fps, ctx)
        cams = [d for d in devices if d.present and d.category == Category.CAMERA
                and d.platform_class in ("Camera", "Image") and not re.search(r"\bIR\b|infrared", d.name, re.I)]
        if cams and ctx.options.camera_test:
            probes.check_cameras(cams, ctx)

    def _check_fingerprint(self, fps: list[Device], ctx: RunContext) -> None:
        try:
            hr, units = winbio_units()
        except OSError:
            for d in fps:
                d.metrics["Touch test"] = "Windows Biometric Framework not available"
            return
        if hr != 0:
            for d in fps:
                d.add("functional", Health.FAILED,
                      f"The Windows Biometric service could not list sensors (0x{hr:08X})", "service")
            return
        unit_ids = {u["instance_id"].upper() for u in units}
        for d in fps:
            if d.id.upper() in unit_ids:
                d.metrics["Windows Hello"] = "Sensor available"
            elif not units:
                d.add("functional", Health.FAILED,
                      "Windows Hello cannot see any fingerprint sensor", "no-response")
        if not units or not ctx.options.touch_test:
            return
        ctx.prompt("Touch the fingerprint sensor now", ctx.options.touch_timeout)
        try:
            state, code = winbio_wait_for_touch(ctx.options.touch_timeout)
        finally:
            ctx.prompt_done()
        for d in fps:
            if state == "ok":
                d.metrics["Touch test"] = "Passed"
            elif state == "timeout":
                d.metrics["Touch test"] = "No reaction"
                d.add("functional", Health.FAILED,
                      f"No reaction to a finger within {ctx.options.touch_timeout} s", "no-response")
            else:
                d.metrics["Touch test"] = f"Error 0x{code:08X}"
                d.add("functional", Health.FAILED, f"Sensor returned error 0x{code:08X}", "no-response")
        ctx.log(f"Fingerprint touch test: {state}")

    # ---------------------------------------------------------- repair
    def repair(self, devices: list[Device], ctx: RunContext) -> list[RepairResult]:
        services = []
        for d in devices:
            services += [s for s in d.services if s in ALLOWED_SERVICES and s not in services]
        return self._run_elevated([d.id for d in devices], services, ctx)

    def deep_reset(self, devices: list[Device], ctx: RunContext) -> list[RepairResult]:
        ids, mapping = [], {}
        for d in devices:
            parent = d.parent_id
            # Only USB hubs: restarting a PCI controller could drop more than intended.
            if parent and parent.upper().startswith("USB\\"):
                mapping[parent] = d.id
                if parent not in ids:
                    ids.append(parent)
            else:
                ctx.log(f"No safe parent to reset for {d.name}")
        if not ids:
            return []
        services = []
        for d in devices:
            services += [s for s in d.services if s in ALLOWED_SERVICES and s not in services]
        results = self._run_elevated(ids, services, ctx)
        return [RepairResult(mapping.get(r.device_id, r.device_id), r.ok, f"parent hub: {r.method}",
                             r.message, r.needs_reboot) for r in results]

    def _run_elevated(self, ids: list[str], services: list[str], ctx: RunContext) -> list[RepairResult]:
        results: list[RepairResult] = []
        for i in range(0, len(ids), 10):  # keep each elevated command line well under 32k chars
            results += self._run_batch(ids[i:i + 10], services, ctx)
        return results

    def _run_batch(self, ids: list[str], services: list[str], ctx: RunContext) -> list[RepairResult]:
        steps = [f"Stop-Svc {ps_quote(s)}" for s in reversed(services)]
        steps += [f"Restart-Dev {i} {ps_quote(dev_id)}" for i, dev_id in enumerate(ids)]
        steps += [f"Start-Svc {ps_quote(s)}" for s in services]
        raw, error = self._run_elevated_script(_REPAIR.replace("__STEPS__", "\n".join(steps)), ctx)
        if error:
            return [RepairResult(i, False, "", error) for i in ids]
        out: list[RepairResult] = []
        for r in as_list(raw):
            step = int(r.get("step", -1))
            if 0 <= step < len(ids):
                out.append(RepairResult(ids[step], bool(r.get("ok")), str(r.get("method") or ""),
                                        str(r.get("message") or ""), bool(r.get("reboot"))))
        return out

    def _run_elevated_script(self, script: str, ctx: RunContext, timeout: int = 300):
        """Run ``script`` (which writes JSON to ``__OUT__``) with admin rights.
        Returns (parsed JSON, error message)."""
        tmp = Path(tempfile.mkdtemp(prefix="pdoctor-"))
        out_file = tmp / "result.json"
        script = script.replace("__OUT__", ps_quote(str(out_file)))
        try:
            if is_admin():
                run_ps(script, timeout=timeout)
            else:
                # The elevated copy gets the script on its command line (-EncodedCommand), so no
                # file that another program could swap is ever executed with admin rights.
                enc_file = tmp / "cmd.b64"
                enc_file.write_text(_encode(_PREAMBLE + script), encoding="ascii")
                ctx.log("Asking for administrator permission...")
                _, out, _ = run_ps(_ELEVATE.replace("__ENC__", ps_quote(str(enc_file))), timeout=timeout + 60)
                if "ELEVATION_DECLINED" in out:
                    return None, "Administrator permission was declined"
            try:
                return json.loads(out_file.read_text(encoding="utf-8-sig")), ""
            except (OSError, ValueError):
                return None, "The helper did not report back"
        finally:
            for f in tmp.glob("*"):
                try:
                    f.unlink()
                except OSError:
                    pass
            try:
                tmp.rmdir()
            except OSError:
                pass

    # ---------------------------------------------------------- driver updates
    supports_updates = True

    def check_driver_updates(self, devices: list[Device], ctx: RunContext) -> list[Device]:
        ctx.log("Checking Windows Update for driver updates (this can take a minute)...")
        data = run_ps_json(_WU_SEARCH, timeout=300) or {}
        if not data.get("ok"):
            ctx.log(f"Windows Update could not be reached: {data.get('error') or 'no answer'}")
            return []
        return apply_driver_updates(devices, as_list(data.get("updates")))

    def install_updates(self, update_ids: list[str], ctx: RunContext) -> list[RepairResult]:
        ids = [u for u in update_ids if _GUID.match(u)]
        if not ids:
            return []
        ctx.log(f"Installing {len(ids)} driver update(s) - this can take several minutes...")
        raw, error = self._run_elevated_script(
            _WU_INSTALL.replace("__IDS__", ",".join(ps_quote(i) for i in ids)), ctx, timeout=3600)
        if error:
            return [RepairResult(i, False, "", error) for i in ids]
        return [RepairResult(str(r.get("id")), bool(r.get("ok")), "Windows Update", str(r.get("message") or ""),
                             bool(r.get("reboot"))) for r in as_list(raw)]

    # ---------------------------------------------------------- daily helpers
    supports_power_saving = True
    supports_network_reset = True

    def set_power_saving(self, ids: list[str], allow: bool, ctx: RunContext) -> list[RepairResult]:
        ids = [i for i in ids if i]
        if not ids:
            return []
        script = (_POWER.replace("__IDS__", ",".join(ps_quote(i) for i in ids))
                  .replace("__VALUE__", "$true" if allow else "$false"))
        raw, error = self._run_elevated_script(script, ctx)
        if error:
            return [RepairResult(i, False, "", error) for i in ids]
        out = []
        for r in as_list(raw):
            step = int(r.get("step", -1))
            if 0 <= step < len(ids):
                out.append(RepairResult(ids[step], bool(r.get("ok")), "power management", str(r.get("message") or "")))
        return out

    def reset_network(self, full: bool, ctx: RunContext) -> list[RepairResult]:
        raw, error = self._run_elevated_script(_NETFIX.replace("__FULL__", "$true" if full else "$false"), ctx)
        if error:
            return [RepairResult("network", False, "", error)]
        return [RepairResult(str(r.get("step")), bool(r.get("ok")), str(r.get("method") or ""),
                             str(r.get("message") or ""), bool(r.get("reboot"))) for r in as_list(raw)]

    def quick_health(self, categories: set[Category], ctx: RunContext) -> dict[Category, bool | None]:
        out: dict[Category, bool | None] = {}
        if Category.FINGERPRINT in categories:
            try:
                hr, units = winbio_units()
                out[Category.FINGERPRINT] = hr == 0 and bool(units)
            except OSError:
                out[Category.FINGERPRINT] = None
        if Category.NETWORK in categories:
            out[Category.NETWORK] = probes.internet_status()["internet"]
        return out


def relaunch_as_admin(args: list[str]) -> bool:
    """Restart this program elevated. Returns True if the elevated copy was started."""
    import ctypes
    if getattr(sys, "frozen", False):
        exe, params = sys.executable, args
    else:
        exe = sys.executable.replace("python.exe", "pythonw.exe") if "--cli" not in args else sys.executable
        params = ["-m", "peripherals_doctor", *args]
    import subprocess
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, subprocess.list2cmdline(params),
                                             os.getcwd(), 1)
    return rc > 32
