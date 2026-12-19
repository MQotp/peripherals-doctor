"""Shared thresholds, so every OS judges batteries and drives the same way."""
from __future__ import annotations

from ..models import Device, Health

BATTERY_WARN_PCT = 70  # holds less than 70% of design capacity -> warning
BATTERY_BAD_PCT = 50  # less than 50% -> degraded
DRIVE_WEAR_WARN = 70  # % of rated endurance used
DRIVE_WEAR_BAD = 90
DRIVE_HOT_C = 70


def assess_battery(d: Device, capacity_pct: int | None, cycles: int | None = None,
                   condition: str = "") -> None:
    if capacity_pct is not None:
        d.metrics["Capacity vs. new"] = f"{capacity_pct}%"
        if capacity_pct < BATTERY_BAD_PCT:
            d.add("battery", Health.DEGRADED,
                  f"Battery holds only {capacity_pct}% of its original capacity", "wear")
        elif capacity_pct < BATTERY_WARN_PCT:
            d.add("battery", Health.WARNING,
                  f"Battery holds {capacity_pct}% of its original capacity", "wear")
    if cycles is not None and cycles > 0:
        d.metrics["Charge cycles"] = str(cycles)
    c = (condition or "").lower()
    if c:
        d.metrics["Condition"] = condition
        if any(w in c for w in ("service", "replace", "poor", "fail", "check")):
            d.add("battery", Health.DEGRADED, f"The system reports battery condition: {condition}", "wear")


def assess_storage(d: Device, healthy: bool | None = None, status_text: str = "",
                   wear_pct: int | None = None, media_errors: int | None = None,
                   temperature_c: int | None = None) -> None:
    if status_text:
        d.metrics["Health status"] = status_text
    if healthy is False:
        d.add("storage", Health.FAILED, f"The drive reports it is failing ({status_text or 'SMART'})", "hardware")
    if wear_pct is not None:
        d.metrics["Endurance used"] = f"{wear_pct}%"
        if wear_pct >= DRIVE_WEAR_BAD:
            d.add("storage", Health.DEGRADED, f"Drive has used {wear_pct}% of its rated life", "wear")
        elif wear_pct >= DRIVE_WEAR_WARN:
            d.add("storage", Health.WARNING, f"Drive has used {wear_pct}% of its rated life", "wear")
    if media_errors:
        d.metrics["Uncorrectable errors"] = str(media_errors)
        d.add("storage", Health.WARNING, f"{media_errors} uncorrectable read/write errors recorded", "hardware")
    if temperature_c is not None and temperature_c > 0:
        d.metrics["Temperature"] = f"{temperature_c} C"
        if temperature_c >= DRIVE_HOT_C:
            d.add("storage", Health.WARNING, f"Drive is running hot ({temperature_c} C)", "unstable")
