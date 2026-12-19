"""Remembers which built-in devices this machine has, so a device that silently
disappears (dead, unplugged inside, disabled in BIOS) can be reported as missing.

Only non-identifying data is stored: device id, name and category.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .models import Category, Device, Health

BASELINE_VERSION = 1


def data_dir() -> Path:
    override = os.environ.get("PERIPHERALS_DOCTOR_HOME")  # tests and portable use
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "PeripheralsDoctor"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "PeripheralsDoctor"
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "peripherals-doctor"


class Baseline:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or data_dir() / "baseline.json"
        self.devices: dict[str, dict[str, str]] = {}
        self._load()

    @classmethod
    def temporary(cls) -> Baseline:
        """A throw-away baseline (demo mode must not touch the real one)."""
        import tempfile
        return cls(Path(tempfile.mkdtemp(prefix="pdoctor-demo-")) / "baseline.json")

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if raw.get("version") == BASELINE_VERSION and isinstance(raw.get("devices"), dict):
                self.devices = {
                    str(k): {"name": str(v.get("name", "")), "category": str(v.get("category", "other"))}
                    for k, v in raw["devices"].items()
                    if isinstance(v, dict)
                }
        except (OSError, ValueError, AttributeError):
            self.devices = {}

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"version": BASELINE_VERSION, "devices": self.devices}, indent=1),
                encoding="utf-8",
            )
            tmp.replace(self.path)
        except OSError:
            pass  # a baseline is a convenience, never a reason to fail a scan

    def reset(self) -> None:
        self.devices = {}
        self.save()

    def missing_devices(self, present: list[Device]) -> list[Device]:
        """Built-in devices seen before that are not present now."""
        ids = {d.id for d in present}
        # A replacement with the same name and category (re-enumerated id) is not "missing".
        names = {(d.name.lower(), d.category.value) for d in present}
        out = []
        for dev_id, info in self.devices.items():
            if dev_id in ids or (info["name"].lower(), info["category"]) in names:
                continue
            try:
                cat = Category(info["category"])
            except ValueError:
                cat = Category.OTHER
            d = Device(id=dev_id, name=info["name"] or dev_id, category=cat, present=False, internal=True,
                       restartable=False, location="Previously detected on this machine")
            d.add("baseline", Health.MISSING, "Seen in an earlier scan, not detected now", "missing")
            out.append(d)
        return out

    def remember(self, devices: list[Device]) -> None:
        for d in devices:
            if d.present and d.internal is True and d.category not in (Category.OTHER, Category.USB):
                self.devices[d.id] = {"name": d.name, "category": d.category.value}
        self.save()
