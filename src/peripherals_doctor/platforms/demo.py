"""A simulated laptop, so the app can be tried (and tested) without touching real hardware.

Run with ``peripherals-doctor --demo``. The fingerprint reader is stuck and recovers
after a restart, the camera has a dead sensor, and the battery is worn.
"""
from __future__ import annotations

import time

from ..models import Category, Device, Health, RepairResult, SystemInfo
from .assess import assess_battery, assess_storage
from .base import Backend, RunContext


class DemoBackend(Backend):
    name = "demo"
    supports_repair = True

    def __init__(self, delay: float = 0.4) -> None:
        self.delay = delay
        self.restarted: set[str] = set()
        self.installed: set[str] = set()
        self.power_off: set[str] = set()  # ids whose power saving the user turned off
        self.online = False  # the simulated Wi-Fi is "connected but no internet" until fixed

    def system_info(self) -> SystemInfo:
        return SystemInfo(os_name="Windows 11 Pro", os_version="10.0.26100", arch="AMD64", hostname="demo",
                          manufacturer="Contoso", model="AeroBook 14 (simulated)", chassis="Laptop",
                          cpu="Intel Core Ultra 7 155H", ram_gb=16, firmware="1.12.0", is_admin=False,
                          backend=self.name, can_repair=True, notes=["Demo mode: no real hardware is touched."])

    def scan(self, ctx: RunContext) -> list[Device]:
        time.sleep(self.delay)

        def dev(i, name, cat, loc, internal=True, **kw):
            return Device(id=i, name=name, category=cat, location=loc, internal=internal,
                          extra={"demo": True}, **kw)

        fp = dev("USB\\VID_27C6&PID_538C\\1", "Goodix MOC Fingerprint Sensor", Category.FINGERPRINT,
                 "USB hub 1, port 9", driver="WUDFRd", bus="usb", services=["WbioSrvc"])
        cam = dev("USB\\VID_0BDA&PID_5634\\2", "Integrated Webcam", Category.CAMERA, "USB hub 1, port 5",
                  bus="usb", services=["FrameServer"])
        bt = dev("USB\\VID_8087&PID_0033\\3", "Intel(R) Wireless Bluetooth(R)", Category.BLUETOOTH,
                 "USB hub 1, port 10", bus="usb")
        wifi = dev("PCI\\VEN_8086&DEV_7E40\\4", "Intel(R) Wi-Fi 6E AX211 160MHz", Category.NETWORK,
                   "PCI 00:14.3", bus="pci")
        audio = dev("INTELAUDIO\\FUNC_01\\5", "Realtek(R) Audio", Category.AUDIO, "PCI 00:1f.3", bus="pci")
        tp = dev("HID\\ELAN0670\\6", "HID-compliant touch pad", Category.POINTING, "Internal I2C bus", bus="i2c")
        kb = dev("ACPI\\PNP0303\\7", "Standard PS/2 Keyboard", Category.KEYBOARD, "Internal", bus="acpi",
                 restartable=False)
        mouse = dev("HID\\VID_046D&PID_C52B\\8", "Logitech USB Receiver", Category.POINTING,
                    "USB hub 2, port 1", internal=False, bus="usb")
        bat = dev("battery:0", "Primary battery", Category.BATTERY, "Internal battery", restartable=False)
        disk = dev("disk:0", "Samsung PM9A1 NVMe 512GB", Category.STORAGE, "NVMe drive", restartable=False)

        cpu = dev("cpu:0", "Intel(R) Core(TM) Ultra 7 155H", Category.PROCESSOR, "Processor socket",
                  restartable=False, metrics={"Cores / threads": "16 / 22", "Base speed": "1.40 GHz",
                                              "Current speed": "3.10 GHz", "L3 cache": "24 MB"})
        ram1 = dev("ram:0", "8 GB DDR5-5600 memory (Samsung)", Category.MEMORY, "DIMM A / BANK 0", restartable=False,
                   metrics={"Capacity": "8 GB", "Type": "DDR5", "Rated speed": "5600 MT/s",
                            "Running at": "5600 MT/s", "Slots used": "2 of 2"})
        ram2 = dev("ram:1", "8 GB DDR5-5600 memory (Micron)", Category.MEMORY, "DIMM B / BANK 1", restartable=False,
                   metrics={"Capacity": "8 GB", "Type": "DDR5", "Rated speed": "5600 MT/s",
                            "Running at": "4800 MT/s", "Slots used": "2 of 2"})
        ram2.add("link", Health.WARNING, "Running at 4800 MT/s, below its rated 5600 MT/s (limited by the processor, "
                 "the BIOS, or mixed modules)", "link")
        gpu = dev("PCI\\VEN_8086&DEV_7D55\\9", "Intel(R) Arc(TM) Graphics", Category.DISPLAY, "PCI 00:02.0",
                  bus="pci", metrics={"Resolution": "2880 x 1800 @ 120 Hz", "Video memory": "128 MB"})
        mon = dev("DISPLAY\\SDC4174\\10", "Built-in OLED panel", Category.DISPLAY, "Internal",
                  metrics={"Made in": "2025"})
        wifi.metrics.update({"Connection": "Up", "Link speed": "1.2 Gbps", "Adapter name": "Wi-Fi"})
        disk.metrics.update({"Interface": "NVMe", "Type": "SSD", "Size": "512 GB"})
        for d in (fp, wifi, bt):
            on = d.id not in self.power_off
            d.extra["power_ids"] = [d.id] if on else []
            d.extra["power_saving"] = on
            d.metrics["Power saving"] = "Windows may switch it off to save power" if on else \
                "Off - Windows keeps it powered"

        if fp.id not in self.restarted:
            fp.add("log", Health.WARNING, "3 driver/start-up error(s) in the Windows event log in the last 24 h",
                   "unstable")
        cam.add("status", Health.FAILED,
                "Windows stopped this device because it reported a failure (Code 43)", "hardware")
        bat.metrics["Charge"] = "64%"
        assess_battery(bat, 61, 812)
        assess_storage(disk, status_text="Healthy", wear_pct=12, temperature_c=41)
        return [fp, cam, bt, wifi, audio, tp, kb, mouse, bat, disk, cpu, ram1, ram2, gpu, mon]

    def functional_checks(self, devices: list[Device], ctx: RunContext) -> None:
        for d in devices:
            if d.category == Category.FINGERPRINT and ctx.options.touch_test:
                ctx.prompt("Touch the fingerprint sensor now", ctx.options.touch_timeout)
                time.sleep(min(self.delay * 4, 2))
                ctx.prompt_done()
                if d.id in self.restarted:
                    d.metrics["Touch test"] = "Passed"
                else:
                    d.metrics["Touch test"] = "No reaction"
                    d.add("functional", Health.FAILED,
                          f"No reaction to a finger within {ctx.options.touch_timeout} s", "no-response")

    def repair(self, devices: list[Device], ctx: RunContext) -> list[RepairResult]:
        time.sleep(self.delay)
        self.restarted.update(d.id for d in devices)
        return [RepairResult(d.id, True, "pnputil /restart-device") for d in devices]

    supports_updates = True

    def check_driver_updates(self, devices: list[Device], ctx: RunContext) -> list[Device]:
        time.sleep(self.delay)
        bt = next((d for d in devices if d.category == Category.BLUETOOTH), None)
        if bt is not None and "bt" not in self.installed:
            bt.add_update({"id": "6f1c2d3e-0000-4000-8000-000000000001",
                           "title": "Intel - Bluetooth - 23.90.0.4", "date": "2026-10-02",
                           "provider": "Intel", "source": "Windows Update"})
        return []

    def install_updates(self, update_ids: list[str], ctx: RunContext) -> list[RepairResult]:
        time.sleep(self.delay)
        self.installed.add("bt")
        return [RepairResult(u, True, "Windows Update", "", True) for u in update_ids]

    def deep_reset(self, devices: list[Device], ctx: RunContext) -> list[RepairResult]:
        time.sleep(self.delay)
        return [RepairResult(d.id, True, "parent hub: pnputil /restart-device") for d in devices]

    supports_power_saving = True
    supports_network_reset = True

    def set_power_saving(self, ids: list[str], allow: bool, ctx: RunContext) -> list[RepairResult]:
        time.sleep(self.delay)
        (self.power_off.difference_update if allow else self.power_off.update)(ids)
        return [RepairResult(i, True, "power management") for i in ids]

    def reset_network(self, full: bool, ctx: RunContext) -> list[RepairResult]:
        time.sleep(self.delay)
        self.online = True
        steps = ["Clear the DNS cache", "Release the IP address", "Get a new IP address"]
        if full:
            steps += ["Reset Winsock", "Reset TCP/IP"]
        return [RepairResult(s, True, "simulated", "", s.startswith("Reset")) for s in steps]

    def quick_health(self, categories: set[Category], ctx: RunContext) -> dict[Category, bool | None]:
        return {Category.FINGERPRINT: "USB\\VID_27C6&PID_538C\\1" in self.restarted,
                Category.NETWORK: self.online}
