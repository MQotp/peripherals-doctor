"""Turns raw findings into a plain-language verdict: what is wrong, where, and what to do."""
from __future__ import annotations

from .models import POWER_SENSITIVE, Category, Device, Health

POWER_TIP = ("Windows is allowed to switch this device off to save power, which is the most common reason it "
             "stops working after sleep. Use 'Stop Windows switching it off' to prevent that.")

# The most telling kind wins.
KIND_PRIORITY = [
    "hardware", "missing", "driver", "switch", "disabled",
    "no-response", "wear", "link", "unstable", "service", "reboot", "update",
]


def _primary_kind(device: Device) -> str:
    kinds = device.kinds()
    for k in KIND_PRIORITY:
        if k in kinds:
            return k
    return ""


def _messages(device: Device, *kinds: str) -> str:
    msgs = [f.message for f in device.findings if not kinds or f.kind in kinds]
    return "; ".join(dict.fromkeys(msgs))


def diagnose(device: Device, repaired: bool, targeted: bool) -> None:
    """Fill ``verdict``, ``cause`` and ``recommendation`` on ``device``.

    repaired: a repair pass ran in this session.
    targeted: this device was one of the ones restarted.
    """
    device.verdict = device.cause = device.recommendation = ""
    _diagnose(device, repaired, targeted)
    if device.updates:
        titles = "; ".join(u.get("title", "") for u in device.updates)
        note = f"A newer driver is available ({titles}) - install it with 'Install driver updates'."
        if not device.verdict:
            device.verdict = "Driver update available"
            device.cause = f"The system offers a newer driver for this device: {titles}."
            device.recommendation = note
        elif "update" not in device.recommendation.lower():
            device.recommendation = f"{device.recommendation} {note}".strip()
    if device.extra.get("power_saving") and device.category in POWER_SENSITIVE and device.present:
        device.recommendation = f"{device.recommendation} {POWER_TIP}".strip()


def _diagnose(device: Device, repaired: bool, targeted: bool) -> None:
    health = device.core_health
    before = device.health_before or health
    kind = _primary_kind(device)
    where = device.where

    # ---- fixed
    if repaired and targeted and before.is_problem and not health.is_problem:
        device.verdict = "Fixed by restart"
        device.cause = "The device or its driver had stopped responding and recovered after a restart."
        device.recommendation = "If this keeps happening, install the latest driver from your laptop maker."
        return

    if not health.is_problem:
        if kind == "unstable" and "unstable" in {f.kind for f in device.findings if f.severity.is_problem}:
            device.verdict = "Working, but unstable"
            device.cause = _messages(device, "unstable")
            device.recommendation = "Keep an eye on it; update its driver if the errors continue."
        return

    # ---- still a problem
    if kind == "hardware":
        device.verdict = "Likely hardware fault"
        if device.category == Category.STORAGE:
            device.cause = _messages(device, "hardware")
            device.recommendation = "Back up your data now and plan to replace this drive."
        elif device.category == Category.BATTERY:
            device.cause = _messages(device, "hardware")
            device.recommendation = "Have the battery checked or replaced."
        else:
            device.cause = (
                f"{_messages(device, 'hardware')}. The part does not answer its driver"
                + (" even after a restart" if repaired and targeted else "")
                + ". This usually means the part itself, its internal cable or the port is damaged."
            )
            device.recommendation = (
                "Shut the machine down completely (not restart), unplug the charger for 30 s and try again. "
                + ("If it is external, try another port/cable. " if device.internal is False else "")
                + f"If it still fails, the part likely needs repair or replacement ({where})."
            )
    elif kind == "missing":
        device.verdict = "Not detected"
        device.cause = (
            "This built-in device was detected on this machine before but is not detected now. "
            "It may be disabled in BIOS/UEFI, disconnected inside the laptop, or dead."
        )
        device.recommendation = (
            "Check BIOS/UEFI settings, privacy/airplane switches and Fn keys. If it is enabled there "
            "and still missing after a full shutdown, a hardware failure is likely."
        )
    elif kind == "driver":
        device.verdict = "Driver or software problem"
        device.cause = _messages(device, "driver")
        device.recommendation = (
            "Install the driver for this exact model from the manufacturer's support page, then run the "
            "check again. The hardware itself is probably fine."
        )
    elif kind == "switch":
        device.verdict = "Turned off by a switch"
        device.cause = _messages(device, "switch")
        device.recommendation = "Turn it on with the hardware switch, Fn key or airplane mode toggle."
    elif kind == "disabled":
        device.verdict = "Disabled"
        device.cause = _messages(device, "disabled")
        device.recommendation = "Enable it again if you need it (it was turned off on purpose or by a setting)."
    elif kind == "no-response":
        device.verdict = "Not responding" + (" - likely hardware" if repaired and targeted else "")
        device.cause = (
            f"{_messages(device, 'no-response')}. The system sees the device, but it does not react when used"
            + (", even after restarting it and its service." if repaired and targeted else ".")
        )
        device.recommendation = (
            "Shut down completely and try again, and update the driver/firmware. If it still does not react, "
            f"the sensor or its connection is likely damaged ({where})."
            if repaired and targeted
            else "Run Repair to restart it and test again."
        )
    elif kind == "wear":
        device.verdict = "Working below full efficiency"
        device.cause = _messages(device, "wear")
        device.recommendation = (
            "Batteries wear out with use. Plan a replacement when it holds under about 70% of its design capacity."
            if device.category == Category.BATTERY
            else "This part is wearing out; plan a replacement."
        )
    elif kind == "link":
        device.verdict = "Running below its speed"
        device.cause = _messages(device, "link")
        device.recommendation = (
            "Check the memory settings in BIOS/UEFI (XMP/EXPO profile). The processor may only support this "
            "speed, and mixed modules run at the slowest one's speed - matching modules avoid this."
            if device.category == Category.MEMORY
            else "Try another port or cable; a damaged cable or port often causes this.")
    elif kind == "unstable":
        device.verdict = "Unstable" if not (repaired and targeted) else "Still unstable after restart"
        device.cause = _messages(device, "unstable")
        device.recommendation = "Update its driver. If the errors keep coming, check the cable/port or the part."
    elif kind == "reboot":
        device.verdict = "Driver updated - restart to finish"
        device.cause = "A new driver was installed and Windows needs a restart to start using it."
        device.recommendation = "Restart the computer when convenient, then scan again."
    elif kind == "update":
        return  # handled by diagnose()
    elif kind == "service":
        device.verdict = "Service stopped"
        device.cause = _messages(device, "service")
        device.recommendation = "Run Repair to start the service again."
    else:
        device.verdict = "Still not working" if repaired and targeted else "Needs attention"
        device.cause = _messages(device) or "The system reports a problem with this device."
        device.recommendation = (
            "A restart did not help. Update the driver; if it persists after a full shutdown, the part may be faulty."
            if repaired and targeted
            else "Run Repair to restart it."
        )

    if health == Health.FAILED and not repaired and kind not in ("missing", "disabled", "switch"):
        device.recommendation += " Run Repair first - many devices recover with a restart."
