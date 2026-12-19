# ADR-0001: Python + PySide6 for a cross-platform desktop app

## Status
Accepted - 2026-12-18

## Context
The tool must run on any laptop (Windows, Linux, macOS), show a desktop window, and talk to very different OS hardware APIs (PnP manager and Windows Biometric Framework, sysfs, system_profiler).

## Decision
Python 3.10+ with PySide6 (Qt) for the UI. Each OS gets a backend behind one interface (`platforms/base.py`). Windows APIs are reached through PowerShell (PnP cmdlets, CIM) and `ctypes` (winbio.dll); Linux through sysfs/procfs; macOS through `system_profiler -json`.

## Alternatives considered
- **PowerShell + WPF**: deepest Windows access, but Windows-only.
- **C#/.NET (Avalonia)**: cross-platform UI, but every OS integration would need native interop and the original script logic is closer to Python.
- **Electron**: heavy, and still needs native helpers for each OS.

## Consequences
- One codebase, tests run on all three OSes in CI with faked hardware.
- Distribution uses PyInstaller for single-folder executables per OS.
- PowerShell start-up costs ~1 s per call, so the scan is batched into one PowerShell invocation.
