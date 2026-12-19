# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/) and the project uses [Semantic Versioning](https://semver.org/).

## 0.5.0 - 2026-12-18

### Added
- One-click fixes for the fingerprint reader, internet/Wi-Fi, Bluetooth, sound and camera. The internet fix restarts the adapter only if you are offline, and if that is not enough it refreshes the IP address and DNS. *Reset network settings* (Winsock and TCP/IP) is available under *More*.
- Power-saving guard: finds the fingerprint, network and Bluetooth devices that Windows may switch off to save power (the usual reason they are dead after sleep), and turns that off, or back on, in one click.
- Background helper in the tray. After the computer wakes up it checks the fingerprint reader and the internet and offers to fix them (or fixes them, if you allow it). It can start when you sign in, either from the installer or from Options.
- History of every fix and change (Options > History).
- Single instance: opening the app again brings the running copy to the front. `--quit` closes the running copy; the installer and `build-windows.bat` use it, and *Options > Quit* does the same.
- Click a number (Working, Warnings, Not working, Driver updates) to show only those devices; click it again to show all. Click a column title to sort (again to reverse, a third time for the normal order).
- The app logo next to its name.
- The camera is tested only when you ask: *Camera* explains what will happen, switches it on for 3 seconds with a live preview, switches it off and records the result. On macOS the permission is requested and then handed back. If the picture fails, *Restart the camera and test again* is one click.
- The one-click buttons, the tray menu and the fingerprint touch-test option follow the hardware: a laptop without a fingerprint reader never sees them.

### Fixed
- Software devices that Windows adds and removes by itself (Microsoft Streaming proxies, Remote Desktop keyboard and similar) are no longer reported as "Not detected".
- The version number in the Windows zip name was empty.

### Changed
- Scans never switch the camera on any more (the CLI keeps an opt-in `--camera-test`). The camera test uses Qt Multimedia instead of OpenCV, so the app is smaller.
- Daily-use settings are kept in `settings.json`. Set `PERIPHERALS_DOCTOR_HOME` to keep the app's data in another folder.

## 0.4.0 - 2026-12-18

### Added
- Right-click any device to scan or repair just that device (or a whole category), install its driver update, copy its ID, or open it in Windows Device Manager.
- Properties window per device, with tabs: General, Driver, Details, Diagnosis and Hardware IDs. Double-click a device to open it.
- Windows installer (Inno Setup), installing per user without admin rights. Uninstall also removes the leftover Startup entry.
- Release workflow publishes `SHA256SUMS.txt` and a build-provenance attestation for every file, through a draft-then-publish flow. The macOS app gets a free ad-hoc signature inside a `.dmg`.
- README: how to open the unsigned app the first time on Windows and macOS, and how to verify a download.

### Changed
- The app is now built as a folder instead of one self-extracting `.exe`, so it starts in about a second instead of several (no 100 MB unpack and antivirus scan on every launch). `--onefile` is still available.

## [0.3.0] - 2026-12-18

### Added
- Full hardware inventory: processor (cores, speed, cache), each memory module (size, type, rated vs. actual speed, slot, slots used), graphics (video memory, resolution, refresh rate), monitors, network adapters (link speed, state), drives (interface, type, RPM, firmware). Memory running below its rated speed is flagged.
- Starts instantly from the last scan (cached on disk) and verifies it in the background: every device shows "Verifying…", then a check mark, or "Changed"/"New" with what changed (Windows update, BIOS update, driver update, RAM upgrade, device added or gone).
- Restart handling: anything that needs a restart shows a warning; the app adds itself to Startup apps (current user only), carries on after the restart, reports the result and removes itself from Startup.
- New driver update dialog: fits the screen, scrolls, lets you pick updates, leaves firmware (BIOS) unticked and marks updates that need a restart.
- Chipset/system drivers offered by Windows Update are grouped under "Chipset & system".

## [0.2.1] - 2026-12-18

### Added
- Theme choice in Options > Theme: Light, Dark or Follow system (remembered; `--theme` on the command line). "Follow system" switches live when Windows/macOS changes mode.

### Fixed
- Unreadable white-on-white text when Windows is in dark mode: every colour now comes from the active theme.
- Linux sysfs tests are skipped on Windows (the fake tree needs ':' in names and symlinks).

## [0.2.0] - 2026-12-18

### Added
- Driver update check: Windows Update (matched to each device by hardware ID), fwupd/LVFS firmware on Linux, Software Update on macOS.
- "Install driver updates" button and `--install-updates`: one admin prompt, never accepts a licence on your behalf, tells you when a restart is needed.
- Standalone executable: single `PeripheralsDoctor.exe` on Windows (`build-windows.bat`), app icon, GitHub release builds for all three OSes.
- The window scans automatically when it opens (`--no-autoscan` to turn off).
- "Driver date" shown for each Windows device.

## [0.1.0] - 2026-12-18

### Added
- Desktop app (PySide6) and command line for Windows, Linux and macOS.
- Detects the OS, manufacturer, model and chassis type (laptop, desktop, tablet, VM).
- Finds peripherals: fingerprint, camera, audio, Bluetooth, Wi-Fi/Ethernet, keyboard, touchpad/mouse, touchscreen/pen, USB hubs and ports, sensors, card readers, serial ports, printers, battery and drives.
- Health checks beyond "the OS says OK": fingerprint touch test (Windows Hello), optional camera picture test, stopped services, driver errors in the system log, USB link speed, battery wear, drive SMART/wear.
- Restarts only what failed, without a reboot, with one admin prompt per repair; optional deep reset of the USB hub/port.
- Diagnosis after the restart: fixed, driver problem, switched off, not detected, worn, or likely hardware fault - with the location in the machine.
- Remembers built-in devices so one that disappears is reported as missing.
- HTML and JSON reports; demo mode with simulated hardware.
