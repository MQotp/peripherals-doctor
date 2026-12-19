"""OS-independent helpers for naming and classifying hardware."""
from __future__ import annotations

import re

from ..models import Category

# SMBIOS chassis types (DMTF DSP0134, table "System Enclosure or Chassis Types").
_CHASSIS = {
    3: "Desktop", 4: "Desktop", 5: "Desktop", 6: "Desktop", 7: "Desktop", 13: "Desktop",
    15: "Desktop", 16: "Desktop", 24: "Desktop", 34: "Desktop", 35: "Desktop", 36: "Desktop",
    8: "Laptop", 9: "Laptop", 10: "Laptop", 14: "Laptop",
    11: "Handheld", 30: "Tablet", 31: "Convertible", 32: "Convertible",
    17: "Server", 23: "Server", 28: "Server",
}

_VM_MARKERS = ("virtualbox", "vmware", "kvm", "qemu", "virtual machine", "hyper-v", "parallels", "xen", "bochs")


def chassis_name(types: list[int] | int | None, model: str = "", manufacturer: str = "") -> str:
    text = f"{manufacturer} {model}".lower()
    if any(m in text for m in _VM_MARKERS):
        return "Virtual machine"
    if isinstance(types, int):
        types = [types]
    for t in types or []:
        if t in _CHASSIS:
            return _CHASSIS[t]
    return "Unknown"


# USB vendor ids that (almost) only ship fingerprint readers over USB.
FINGERPRINT_USB_VENDORS = {
    "27c6",  # Goodix
    "138a",  # Validity / Synaptics
    "06cb",  # Synaptics (USB parts are fingerprint readers; touchpads use I2C/PS2)
    "10a5",  # FPC
    "1c7a",  # LighTuning / EgisTec
    "2808",  # Focal-systems
    "298d",  # Next Biometrics
    "147e",  # UPEK
    "08ff",  # AuthenTec
}
_FP_WORDS = re.compile(r"finger|fprint|biometric|\bfpc\b|goodix|egistec|validity|\bfp\s?sensor", re.I)


def looks_like_fingerprint(name: str, usb_vendor: str = "", usb_product: str = "") -> bool:
    if _FP_WORDS.search(name or ""):
        return True
    v = (usb_vendor or "").lower()
    if v in FINGERPRINT_USB_VENDORS:
        return True
    # Elan (04f3) makes touchscreens too; its fingerprint parts use product ids 0cXX.
    return v == "04f3" and (usb_product or "").lower().startswith("0c")


def category_from_name(name: str) -> Category | None:
    """Best-effort category for generic HID/USB devices, from their name."""
    n = (name or "").lower()
    if looks_like_fingerprint(n):
        return Category.FINGERPRINT
    if re.search(r"touch ?pad|trackpad|precision|clickpad|mouse|pointing", n):
        return Category.POINTING
    if re.search(r"touch ?screen|digitizer|stylus|\bpen\b|wacom", n):
        return Category.TOUCH
    if "keyboard" in n:
        return Category.KEYBOARD
    if re.search(r"camera|webcam|\buvc\b|video capture", n):
        return Category.CAMERA
    if "bluetooth" in n:
        return Category.BLUETOOTH
    if re.search(r"audio|speaker|microphone|headset|realtek.*hd|sound", n):
        return Category.AUDIO
    if re.search(r"sensor|accelerometer|gyro|ambient light|orientation", n):
        return Category.SENSOR
    if re.search(r"card reader|sd host|sdxc|sdhc|memory stick|rts5\d", n):
        return Category.CARD_READER
    if re.search(r"smart ?card", n):
        return Category.SMART_CARD
    if re.search(r"wi-?fi|wireless|wlan|ethernet|network|802\.11", n):
        return Category.NETWORK
    if re.search(r"\bcom\d|serial|uart|ch34\d|cp210|ftdi|arduino|st-?link", n):
        return Category.PORTS
    return None


def pct(part: float, whole: float) -> int | None:
    if not whole or whole <= 0 or part is None or part < 0:
        return None
    return round(100.0 * part / whole)
