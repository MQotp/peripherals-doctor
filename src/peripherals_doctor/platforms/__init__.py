"""Pick the backend for the running operating system."""
from __future__ import annotations

import sys

from .base import Backend, Options, RunContext

__all__ = ["Backend", "Options", "RunContext", "get_backend"]


def get_backend(demo: bool = False) -> Backend:
    if demo:
        from .demo import DemoBackend
        return DemoBackend()
    if sys.platform == "win32":
        from .windows import WindowsBackend
        return WindowsBackend()
    if sys.platform == "darwin":
        from .macos import MacBackend
        return MacBackend()
    if sys.platform.startswith("linux"):
        from .linux import LinuxBackend
        return LinuxBackend()
    raise RuntimeError(f"Unsupported operating system: {sys.platform}")
