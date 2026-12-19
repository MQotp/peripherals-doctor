# ADR-0003: Driver updates come from the OS update service, matched by hardware ID

## Status
Accepted - 2026-12-18

## Context
Users want to know which peripherals have a newer driver. Vendor websites differ per manufacturer and cannot be queried reliably; "driver updater" databases are untrustworthy.

## Decision
Ask the update service the OS already trusts:
- **Windows**: the Windows Update Agent COM API (`Microsoft.Update.Session`), query `IsInstalled=0 and Type='Driver'`. Each offer's `DriverHardwareID` is matched against the device's `DEVPKEY_Device_HardwareIds`. Installation runs elevated through the same agent and skips updates whose licence has not been accepted. The app never accepts terms for the user.
- **Linux**: `fwupdmgr get-updates --json` (LVFS), matched by USB vendor/product id or name.
- **macOS**: `softwareupdate -l` (drivers ship inside macOS updates); listing only.

Offers that match no listed device are still shown, as their own entries.

## Consequences
- Results match what Windows Update would install, including on WSUS-managed machines (where policy may hide drivers).
- The check needs network access and can take a minute, so it can be turned off (`--no-updates`, Options menu).
- An available update is a warning for the report, never a reason to restart a device.
