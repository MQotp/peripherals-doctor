# ADR-0002: The app runs unprivileged and elevates once per repair

## Status
Accepted - 2026-12-18

## Context
Restarting devices needs administrator/root rights. Running the whole GUI as admin is a larger attack surface (and on Linux/Wayland often does not work), but asking for permission once per device is annoying.

## Decision
Scanning runs as the normal user. A repair collects every action (stop services, restart devices, start services) into one script and runs it with a single elevation: UAC via `Start-Process -Verb RunAs` on Windows, `pkexec` on Linux, `osascript ... with administrator privileges` on macOS. The script reports one result per step, which the engine maps back to devices.

## Consequences
- One prompt per repair (two if a deep reset is also needed).
- Privileged input is limited to OS device IDs and an allow-listed set of service names; see SECURITY.md.
- Some read-only data (battery design capacity on Windows, SMART on Linux) is only complete when the app itself is run as admin; the UI says so.
