"""Interface every operating-system backend implements."""
from __future__ import annotations

import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from collections.abc import Callable

from ..models import Category, Device, RepairResult, SystemInfo


@dataclass
class Options:
    touch_test: bool = True  # ask the user to touch the fingerprint sensor
    touch_timeout: int = 15
    camera_test: bool = False  # CLI only, opt-in: grab a frame from cameras (needs opencv). The app asks first.
    include_disruptive: bool = False  # allow restarting network / display adapters
    deep_reset: bool = False  # if a device still fails, restart the hub/controller above it
    force_categories: set[Category] = field(default_factory=set)
    log_hours: int = 24  # how far back to read system logs
    check_updates: bool = True  # ask Windows Update / fwupd for newer drivers and firmware


class RunContext:
    """Lets a backend talk to whoever is driving the run (GUI or CLI)."""

    def __init__(
        self,
        options: Options | None = None,
        log: Callable[[str], None] | None = None,
        prompt: Callable[[str, int], None] | None = None,
        prompt_done: Callable[[], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self.options = options or Options()
        self._log = log or (lambda m: None)
        self._prompt = prompt or (lambda m, s: None)
        self._prompt_done = prompt_done or (lambda: None)
        self._cancelled = cancelled or (lambda: False)
        self.lines: list[str] = []

    def log(self, message: str) -> None:
        self.lines.append(message)
        self._log(message)

    def prompt(self, message: str, seconds: int) -> None:
        """Ask the user to do something physical (e.g. touch a sensor) within ``seconds``."""
        self.log(f"[action] {message}")
        self._prompt(message, seconds)

    def prompt_done(self) -> None:
        self._prompt_done()

    @property
    def cancelled(self) -> bool:
        return self._cancelled()


class Backend(ABC):
    name = "base"
    supports_repair = False

    @abstractmethod
    def system_info(self) -> SystemInfo: ...

    @abstractmethod
    def scan(self, ctx: RunContext) -> list[Device]:
        """Enumerate devices and attach status/log/battery/storage findings."""

    def functional_checks(self, devices: list[Device], ctx: RunContext) -> None:  # noqa: B027
        """Active tests (touch the sensor, grab a camera frame...). Optional."""

    def repair(self, devices: list[Device], ctx: RunContext) -> list[RepairResult]:
        """Restart ``devices`` (and their services). Implementations batch the
        privileged work so the user sees a single elevation prompt."""
        return [RepairResult(d.id, False, "", "Repair is not supported on this platform") for d in devices]

    def deep_reset(self, devices: list[Device], ctx: RunContext) -> list[RepairResult]:
        """Restart the parent hub/controller of devices that are still failing."""
        return []

    supports_updates = False

    def check_driver_updates(self, devices: list[Device], ctx: RunContext) -> list[Device]:
        """Attach available driver/firmware updates to ``devices`` (``Device.add_update``).
        Returns extra entries for updates that match no listed device."""
        return []

    def install_updates(self, update_ids: list[str], ctx: RunContext) -> list[RepairResult]:
        """Install the given updates. ``RepairResult.device_id`` carries the update id."""
        return [RepairResult(u, False, "", "Installing updates is not supported on this platform")
                for u in update_ids]


    # ------------------------------------------------------------------ daily helpers
    supports_power_saving = False

    def set_power_saving(self, ids: list[str], allow: bool, ctx: RunContext) -> list[RepairResult]:
        """Turn the OS's "allow the computer to turn off this device to save power" on or off."""
        return [RepairResult(i, False, "", "Not supported on this platform") for i in ids]

    supports_network_reset = False

    def reset_network(self, full: bool, ctx: RunContext) -> list[RepairResult]:
        """Refresh the IP address and DNS (``full``: also reset the network stack; needs a restart).
        ``RepairResult.device_id`` names the step."""
        return []

    def quick_health(self, categories: set[Category], ctx: RunContext) -> dict[Category, bool | None]:
        """Fast, silent check used after the computer wakes up: does the category still work?
        ``None`` means "can't tell". Must not prompt the user or need admin rights."""
        return {}


# --------------------------------------------------------------------- helpers
def run(cmd: list[str], timeout: int = 60, input_text: str | None = None) -> tuple[int, str, str]:
    """Run a command without flashing a console window on Windows."""
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        p = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **kwargs,
        )
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", f"{cmd[0]}: not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"{cmd[0]}: timed out after {timeout}s"
    except OSError as exc:
        return 126, "", str(exc)
