"""Last scan, kept on disk so the window can show this computer instantly, then verify it.

``compare`` tells what changed between the cached and the fresh scan: a Windows update,
a new BIOS, a driver update, a memory upgrade, a device added or gone.
"""
from __future__ import annotations

import json
from pathlib import Path

from .baseline import data_dir
from .models import Report

CACHE_VERSION = 1

# Device details worth reporting when they change. Values that move on their own
# (current CPU clock, Wi-Fi link speed, battery charge) are left out.
TRACKED_METRICS = ("Capacity", "Type", "Rated speed", "Running at", "Size", "Interface", "Firmware",
                   "Video memory", "Resolution", "Cores / threads", "Base speed", "Max speed", "Driver date",
                   "Design capacity", "Slots used", "Max supported")
SYSTEM_FIELDS = (("os_name", "Operating system"), ("os_version", "Version"), ("firmware", "BIOS/firmware"),
                 ("manufacturer", "Manufacturer"), ("model", "Model"), ("cpu", "Processor"), ("ram_gb", "Memory"))


def cache_path() -> Path:
    return data_dir() / "last-scan.json"


def save(report: Report, path: Path | None = None) -> None:
    path = path or cache_path()
    data = report.to_dict()
    data["cache_version"] = CACHE_VERSION
    data["log"] = []
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def load(path: Path | None = None) -> Report | None:
    path = path or cache_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("cache_version") != CACHE_VERSION:
            return None
        return Report.from_dict(data)
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def compare(old: Report, new: Report) -> dict[str, str]:
    """Fill ``new.system_changes`` and each device's ``changes``.
    Returns {device_id: 'same' | 'changed' | 'new'} for the devices in ``new``."""
    new.system_changes = []
    for key, label in SYSTEM_FIELDS:
        a, b = getattr(old.system, key), getattr(new.system, key)
        if a and b and a != b:
            if key == "ram_gb":
                a, b = f"{a:g} GB", f"{b:g} GB"
            new.system_changes.append(f"{label}: {a} -> {b}")

    before = {d.id: d for d in old.devices}
    states: dict[str, str] = {}
    for d in new.devices:
        d.changes = []
        o = before.get(d.id)
        if o is None:
            if d.present:
                d.changes.append("Detected for the first time since the last check")
                states[d.id] = "new"
            else:
                states[d.id] = "same"
            continue
        if o.driver_version and d.driver_version and o.driver_version != d.driver_version:
            d.changes.append(f"Driver: {o.driver_version} -> {d.driver_version}")
        if o.name != d.name:
            d.changes.append(f"Name: {o.name} -> {d.name}")
        for key in TRACKED_METRICS:
            a, b = o.metrics.get(key), d.metrics.get(key)
            if a and b and a != b:
                d.changes.append(f"{key}: {a} -> {b}")
        if o.present and not d.present:
            d.changes.append("No longer detected")
        states[d.id] = "changed" if d.changes else "same"
    return states


def removed(old: Report, new: Report) -> list[str]:
    """Names of devices in the cached scan that are not in the new one at all."""
    ids = {d.id for d in new.devices}
    return [d.name for d in old.devices if d.id not in ids and d.present]
