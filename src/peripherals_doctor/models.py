"""Data model shared by the engine, the platform backends, the GUI and the report."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Health(str, Enum):
    """Health of a device, ordered from best to worst (see ``rank``)."""

    OK = "ok"
    UNKNOWN = "unknown"
    DISABLED = "disabled"
    WARNING = "warning"
    DEGRADED = "degraded"
    MISSING = "missing"
    FAILED = "failed"

    @property
    def rank(self) -> int:
        return _HEALTH_RANK[self]

    @property
    def label(self) -> str:
        return _HEALTH_LABEL[self]

    @property
    def is_problem(self) -> bool:
        return self.rank >= Health.WARNING.rank


_HEALTH_RANK = {
    Health.OK: 0,
    Health.UNKNOWN: 1,
    Health.DISABLED: 2,
    Health.WARNING: 3,
    Health.DEGRADED: 4,
    Health.MISSING: 5,
    Health.FAILED: 6,
}
_HEALTH_LABEL = {
    Health.OK: "Working",
    Health.UNKNOWN: "Unknown",
    Health.DISABLED: "Disabled",
    Health.WARNING: "Warning",
    Health.DEGRADED: "Degraded",
    Health.MISSING: "Missing",
    Health.FAILED: "Not working",
}


def worst(healths: list[Health], default: Health = Health.OK) -> Health:
    return max(healths, key=lambda h: h.rank) if healths else default


class Category(str, Enum):
    FINGERPRINT = "fingerprint"
    CAMERA = "camera"
    AUDIO = "audio"
    BLUETOOTH = "bluetooth"
    NETWORK = "network"
    KEYBOARD = "keyboard"
    POINTING = "pointing"
    TOUCH = "touch"
    USB = "usb"
    STORAGE = "storage"
    BATTERY = "battery"
    DISPLAY = "display"
    SENSOR = "sensor"
    CARD_READER = "card_reader"
    SMART_CARD = "smart_card"
    PORTS = "ports"
    PRINTER = "printer"
    PROCESSOR = "processor"
    MEMORY = "memory"
    SYSTEM = "system"
    OTHER = "other"

    @property
    def label(self) -> str:
        return _CATEGORY_LABEL[self]


_CATEGORY_LABEL = {
    Category.FINGERPRINT: "Fingerprint reader",
    Category.CAMERA: "Camera",
    Category.AUDIO: "Audio",
    Category.BLUETOOTH: "Bluetooth",
    Category.NETWORK: "Network / Wi-Fi",
    Category.KEYBOARD: "Keyboard",
    Category.POINTING: "Touchpad / Mouse",
    Category.TOUCH: "Touchscreen / Pen",
    Category.USB: "USB controllers & hubs",
    Category.STORAGE: "Storage",
    Category.BATTERY: "Battery & power",
    Category.DISPLAY: "Display",
    Category.SENSOR: "Sensors",
    Category.CARD_READER: "Card reader",
    Category.SMART_CARD: "Smart card reader",
    Category.PORTS: "Serial / COM ports",
    Category.PRINTER: "Printers & scanners",
    Category.PROCESSOR: "Processor",
    Category.MEMORY: "Memory (RAM)",
    Category.SYSTEM: "Chipset & system",
    Category.OTHER: "Other",
}

# Categories whose restart interrupts the user (network drops, screen blinks).
DISRUPTIVE_CATEGORIES = {Category.NETWORK, Category.DISPLAY}
# Categories that are only observed, never restarted.
READ_ONLY_CATEGORIES = {Category.STORAGE, Category.BATTERY, Category.PROCESSOR, Category.MEMORY, Category.SYSTEM}


@dataclass
class Finding:
    """One observation about a device. ``source`` says which check produced it."""

    source: str  # status | functional | log | baseline | battery | storage | link | service
    severity: Health
    message: str
    # What the observation points to; drives the final diagnosis:
    # hardware | driver | disabled | switch | missing | wear | link | unstable | service | no-response
    kind: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"source": self.source, "severity": self.severity.value, "message": self.message, "kind": self.kind}


@dataclass
class Device:
    id: str
    name: str
    category: Category
    platform_class: str = ""
    vendor: str = ""
    driver: str = ""
    driver_version: str = ""
    bus: str = ""  # usb, pci, i2c, acpi, bluetooth, virtual...
    location: str = ""  # human readable: "USB bus 1, port 3", "PCI 00:14.3"
    internal: bool | None = None  # built into the machine?
    parent_id: str = ""
    status_raw: str = ""
    problem_code: int | None = None
    present: bool = True
    restartable: bool = True
    services: list[str] = field(default_factory=list)
    metrics: dict[str, str] = field(default_factory=dict)
    # Driver/firmware updates offered for this device: {id, title, version, date, source}
    updates: list[dict[str, str]] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)  # backend private data
    findings: list[Finding] = field(default_factory=list)

    # What changed since the last cached scan (filled in by the GUI's verify step).
    changes: list[str] = field(default_factory=list)

    # Filled in by the engine during/after a repair.
    health_before: Health | None = None
    repair_actions: list[str] = field(default_factory=list)
    verdict: str = ""
    cause: str = ""
    recommendation: str = ""

    @property
    def health(self) -> Health:
        if not self.present and not self.findings:
            return Health.MISSING
        return worst([f.severity for f in self.findings])

    @property
    def where(self) -> str:
        side = {True: "Built-in", False: "External", None: ""}[self.internal]
        parts = [p for p in (side, self.location) if p]
        return " - ".join(parts) or "Unknown location"

    def add(self, source: str, severity: Health, message: str, kind: str = "") -> None:
        if not any(f.source == source and f.message == message for f in self.findings):
            self.findings.append(Finding(source, severity, message, kind))

    def kinds(self) -> set[str]:
        return {f.kind for f in self.findings if f.kind}

    @property
    def core_health(self) -> Health:
        """Health ignoring "an update is available" - i.e. does the device work."""
        if not self.present and not self.findings:
            return Health.MISSING
        return worst([f.severity for f in self.findings if f.kind != "update"])

    def add_update(self, update: dict[str, str]) -> None:
        if any(u.get("id") == update.get("id") for u in self.updates):
            return
        self.updates.append(update)
        label = update.get("title") or "Driver update"
        when = f" ({update['date']})" if update.get("date") else ""
        self.add("update", Health.WARNING, f"Update available: {label}{when}", "update")

    def clear_findings(self, keep_sources: tuple[str, ...] = ()) -> None:
        self.findings = [f for f in self.findings if f.source in keep_sources]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Device:
        """Rebuild a device from ``to_dict`` output (used by the cache)."""
        try:
            cat = Category(d.get("category", "other"))
        except ValueError:
            cat = Category.OTHER
        dev = cls(id=str(d.get("id", "")), name=str(d.get("name", "")), category=cat)
        for key in ("platform_class", "vendor", "driver", "driver_version", "bus", "location", "parent_id",
                    "status_raw", "verdict", "cause", "recommendation"):
            setattr(dev, key, str(d.get(key) or ""))
        dev.internal = d.get("internal")
        dev.problem_code = d.get("problem_code")
        dev.present = bool(d.get("present", True))
        dev.restartable = bool(d.get("restartable", True))
        dev.services = [str(x) for x in d.get("services") or []]
        dev.metrics = {str(k): str(v) for k, v in (d.get("metrics") or {}).items()}
        dev.updates = [dict(u) for u in d.get("updates") or [] if isinstance(u, dict)]
        dev.repair_actions = [str(x) for x in d.get("repair_actions") or []]
        for f in d.get("findings") or []:
            try:
                dev.findings.append(Finding(str(f["source"]), Health(f["severity"]), str(f["message"]),
                                            str(f.get("kind", ""))))
            except (KeyError, ValueError):
                continue
        if d.get("health_before"):
            try:
                dev.health_before = Health(d["health_before"])
            except ValueError:
                pass
        return dev

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["category"] = self.category.value
        d["category_label"] = self.category.label
        d["health"] = self.health.value
        d["health_label"] = self.health.label
        d["health_before"] = self.health_before.value if self.health_before else None
        d["where"] = self.where
        d["findings"] = [f.to_dict() for f in self.findings]
        d.pop("extra", None)
        return d


@dataclass
class SystemInfo:
    os_name: str = ""
    os_version: str = ""
    arch: str = ""
    hostname: str = ""
    manufacturer: str = ""
    model: str = ""
    chassis: str = "Unknown"  # Laptop, Desktop, Tablet, Convertible, Virtual machine, Server
    cpu: str = ""
    ram_gb: float = 0.0
    firmware: str = ""
    is_admin: bool = False
    backend: str = ""
    can_repair: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def is_portable(self) -> bool:
        return self.chassis in {"Laptop", "Tablet", "Convertible"}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SystemInfo:
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**known)


@dataclass
class RepairResult:
    device_id: str
    ok: bool
    method: str = ""
    message: str = ""
    needs_reboot: bool = False


# Devices that people most often find dead after the laptop wakes up.
POWER_SENSITIVE = {Category.FINGERPRINT, Category.NETWORK, Category.BLUETOOTH}


@dataclass
class Report:
    system: SystemInfo
    devices: list[Device]
    started_at: str = ""
    finished_at: str = ""
    repaired: bool = False
    log: list[str] = field(default_factory=list)
    system_changes: list[str] = field(default_factory=list)
    notice: str = ""  # outcome of the last one-click action, shown to the user (not saved)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Report:
        return cls(system=SystemInfo.from_dict(d.get("system") or {}),
                   devices=[Device.from_dict(x) for x in d.get("devices") or [] if isinstance(x, dict)],
                   started_at=str(d.get("started_at") or ""), finished_at=str(d.get("finished_at") or ""),
                   repaired=bool(d.get("repaired")), log=[str(x) for x in d.get("log") or []])

    @property
    def problems(self) -> list[Device]:
        return sorted(
            (d for d in self.devices if d.health.is_problem or d.verdict),
            key=lambda d: (-d.health.rank, d.category.value, d.name),
        )

    @property
    def power_risks(self) -> list[Device]:
        """Devices that commonly stop working after sleep and that Windows is allowed to switch off."""
        return [d for d in self.devices
                if d.present and d.extra.get("power_saving") and d.category in POWER_SENSITIVE]

    @property
    def updates(self) -> list[tuple[Device, dict[str, str]]]:
        return [(d, u) for d in self.devices for u in d.updates]

    def counts(self) -> dict[str, int]:
        out = {h.value: 0 for h in Health}
        for d in self.devices:
            out[d.health.value] += 1
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": "peripherals-doctor",
            "system": self.system.to_dict(),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "repaired": self.repaired,
            "counts": self.counts(),
            "devices": [d.to_dict() for d in self.devices],
            "log": self.log,
            "system_changes": self.system_changes,
        }
