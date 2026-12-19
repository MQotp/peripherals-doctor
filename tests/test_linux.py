import os
import sys
from pathlib import Path

import pytest

from peripherals_doctor.models import Category, Health
from peripherals_doctor.platforms import Options, RunContext
from peripherals_doctor.platforms.linux import LinuxBackend


# These tests build a fake Linux /sys tree: its names contain ':' and it needs symlinks,
# neither of which Windows allows. CI runs them on Linux and macOS.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="fake sysfs tree needs a POSIX filesystem")


def w(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def usb(sysroot: Path, name: str, vid: str, pid: str, product: str, ifaces, *, version="2.00", speed="480",
        removable="fixed", authorized="1"):
    dev = sysroot / "devices" / "pci0000:00" / "0000:00:14.0" / "usb1" / name
    for f, v in {"idVendor": vid, "idProduct": pid, "product": product, "bDeviceClass": "00", "busnum": "1",
                 "devpath": name.split("-", 1)[1], "version": f" {version}", "speed": speed,
                 "removable": removable, "authorized": authorized}.items():
        w(dev / f, v)
    drivers = sysroot / "bus" / "usb" / "drivers"
    for n, (cls, sub, proto, drv) in enumerate(ifaces):
        itf = dev / f"{name}:1.{n}"
        w(itf / "bInterfaceClass", cls)
        w(itf / "bInterfaceSubClass", sub)
        w(itf / "bInterfaceProtocol", proto)
        if drv:
            (drivers / drv).mkdir(parents=True, exist_ok=True)
            os.symlink(drivers / drv, itf / "driver")
    link_dir = sysroot / "bus" / "usb" / "devices"
    link_dir.mkdir(parents=True, exist_ok=True)
    os.symlink(dev, link_dir / name)
    return dev


def build(tmp_path: Path, kernel_log: str = "") -> LinuxBackend:
    sysroot, proc = tmp_path / "sys", tmp_path / "proc"
    usb(sysroot, "1-5", "0bda", "5634", "Integrated_Webcam_HD", [("0e", "01", "00", "uvcvideo")])
    usb(sysroot, "1-9", "27c6", "538c", "Goodix USB2.0 MISC", [("ff", "00", "00", "")])
    usb(sysroot, "1-2", "0781", "5583", "Ultra Fit", [("08", "06", "50", "usb-storage")],
        version="3.20", speed="480", removable="removable")
    usb(sysroot, "1-3", "046d", "c52b", "USB Receiver", [("03", "01", "02", "usbhid")],
        removable="removable", authorized="0")
    bat = sysroot / "class" / "power_supply" / "BAT0"
    for f, v in {"type": "Battery", "energy_full": "30000000", "energy_full_design": "60000000",
                 "cycle_count": "900", "capacity": "80"}.items():
        w(bat / f, v)
    w(proc / "bus" / "input" / "devices", "")
    return LinuxBackend(str(sysroot), str(proc), kernel_log=kernel_log)


def scan(backend):
    return backend.scan(RunContext(Options()))


def test_usb_devices_are_classified_and_located(tmp_path):
    devs = {d.name: d for d in scan(build(tmp_path))}
    cam = devs["Integrated_Webcam_HD"]
    assert cam.category == Category.CAMERA and cam.internal is True and cam.location == "USB bus 1, port 5"
    fp = devs["Goodix USB2.0 MISC"]
    assert fp.category == Category.FINGERPRINT and fp.health == Health.OK  # libfprint needs no kernel driver


def test_usb3_device_at_usb2_speed_is_flagged(tmp_path):
    stick = {d.name: d for d in scan(build(tmp_path))}["Ultra Fit"]
    assert "link" in stick.kinds() and stick.internal is False


def test_deauthorised_usb_device_is_disabled(tmp_path):
    rx = {d.name: d for d in scan(build(tmp_path))}["USB Receiver"]
    assert rx.health == Health.DISABLED


def test_worn_battery(tmp_path):
    bat = next(d for d in scan(build(tmp_path)) if d.category == Category.BATTERY)
    assert bat.metrics["Capacity vs. new"] == "50%" and "wear" in bat.kinds()


def test_kernel_log_reveals_a_port_whose_device_cannot_enumerate(tmp_path):
    log = ("usb 1-7: device descriptor read/64, error -71\n"
           "usb usb1-port4: over-current condition\n")
    devs = scan(build(tmp_path, kernel_log=log))
    dead = next(d for d in devs if d.id == "usb-port:1-7")
    assert dead.health == Health.FAILED and "hardware" in dead.kinds() and dead.location == "USB bus 1, port 7"
    oc = next(d for d in devs if d.id == "usb-port:1-4")
    assert "over-current" in oc.findings[0].message


def test_restart_commands_only_touch_sysfs_and_are_quoted(tmp_path):
    backend = build(tmp_path)
    cam = next(d for d in scan(backend) if d.category == Category.CAMERA)
    cmd = backend._restart_cmd(cam)
    assert cmd.startswith("echo 0 > ") and "/authorized" in cmd
    cam.id = "/etc/passwd"
    assert backend._restart_cmd(cam) is None
