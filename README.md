# Peripherals Doctor

**A small helper that fixes the laptop parts that "just stop working" (the fingerprint reader, Wi-Fi, Bluetooth, sound, camera) without a reboot, and tells you what is really broken when a restart is not enough.**

I built it for my own laptop. The fingerprint reader kept dying after sleep while Device Manager said "This device is working properly", and the network card dropped every so often. Each time the only cure was a reboot. Now it is one click, and most of the time it doesn't happen at all.

![Peripherals Doctor](docs/images/app.png)

## Why you might want it

| The everyday problem | What Peripherals Doctor does |
| --- | --- |
| Fingerprint / Windows Hello stops reacting, usually after sleep | **Fingerprint** button: restarts the reader and its service, then asks you to touch it to prove it works. No reboot. |
| Wi-Fi "connected, no internet", or the connection keeps dropping | **Internet / Wi-Fi** button: restarts the adapter, waits for the connection, and if it's still down refreshes the IP address and DNS. A full network reset is one more click. |
| It keeps happening after every sleep | Finds the devices **Windows is allowed to switch off to save power** (the most common cause) and stops it in one click. You can undo it per device. |
| You only notice when you need it | Runs quietly in the tray. **After the laptop wakes up** it checks the fingerprint reader and internet, and offers to fix them, or fixes them for you if you allow it. |
| "Is it the driver or is the part dead?" | Tests every peripheral, restarts only what fails, tests again, then gives a plain verdict: driver problem, switched off, worn out, or **likely hardware fault and where it sits** (e.g. *Built-in, USB hub 1, port 9*). |
| Old drivers | Finds driver updates for each device from Windows Update and installs the ones you choose. |

Everything runs on your computer. Nothing is uploaded, there is no account, and it is free and open source.

## Download

Everything is on this repository's [Releases page](../../releases/latest) and nowhere else. It is free, with no account and no store.

| System | File | |
| --- | --- | --- |
| Windows 10/11 | `PeripheralsDoctor-Setup-<version>.exe` | installer, no admin needed |
| Windows (portable) | `PeripheralsDoctor-<version>-windows-portable.zip` | unzip and run `PeripheralsDoctor.exe` |
| macOS | `PeripheralsDoctor-<version>-macos-<arm64/x86_64>.dmg` | drag to Applications |
| Linux | `PeripheralsDoctor-<version>-linux-x86_64.tar.gz` | extract and run `PeripheralsDoctor/PeripheralsDoctor` |

### Opening it the first time

This is a free volunteer project, so the apps are **not signed with a paid certificate**. Your system will warn you once. That is expected, and it is why every file comes with a way to check it (next section).

- **Windows** shows a blue "Windows protected your PC" screen. Click **More info**, then **Run anyway**.
- **macOS** says the app "can't be opened" or "Apple could not verify" it. Click **Done** (not Move to Trash). Open **System Settings → Privacy & Security**, scroll down, click **Open Anyway** next to Peripherals Doctor, and confirm with your password. You only do this once.
  Or, in Terminal: `xattr -dr com.apple.quarantine "/Applications/PeripheralsDoctor.app"`
- **Linux** needs nothing special. If double-click doesn't run it: `chmod +x PeripheralsDoctor/PeripheralsDoctor`.

### Check that the file is genuine

Each release is built by GitHub Actions straight from the tagged source code. Nobody uploads files by hand, and releases can't be changed after publishing.

```bash
# 1. Proof of where it was built (needs the GitHub CLI: https://cli.github.com)
gh attestation verify PeripheralsDoctor-Setup-0.5.0.exe -R MQotp/peripherals-doctor

# 2. Checksum: compare with SHA256SUMS.txt from the same release
certutil -hashfile PeripheralsDoctor-Setup-0.5.0.exe SHA256     # Windows
shasum -a 256 PeripheralsDoctor-0.5.0-macos-arm64.dmg           # macOS
sha256sum PeripheralsDoctor-0.5.0-linux-x86_64.tar.gz           # Linux
```

The app sends nothing over the internet. It only asks Windows Update, `softwareupdate` or `fwupd` for driver updates when you allow it, and it tells you before every step that needs admin rights. See [SECURITY.md](SECURITY.md).

## What it does

1. **Detects the machine**: OS, manufacturer, model, chassis (laptop / desktop / tablet / convertible / VM), CPU, RAM and firmware.
2. **Finds the peripherals**: fingerprint reader, camera, audio, Bluetooth, Wi-Fi/Ethernet, keyboard, touchpad/mouse, touchscreen/pen, USB controllers/hubs/ports, sensors, card readers, serial ports (Arduino, ST-Link…), printers, battery and drives. It tells built-in and external devices apart.
3. **Checks health beyond "the OS says OK"**:
   | Check | What it catches |
   |---|---|
   | Device status / problem codes | Driver errors, Code 43 "device reported a failure", disabled devices |
   | **Fingerprint touch test** (Windows Hello) | A sensor Windows lists as OK that does not react to a finger |
   | Camera picture test (only when you click *Camera* and agree) | No picture, or a black picture (shutter closed / dead sensor) |
   | Services behind devices | Biometric, Bluetooth, audio and camera services that have stopped |
   | System log (last 24 h) | Driver start-up failures, USB devices that keep resetting |
   | USB enumeration errors, over-current | A device on a port that cannot identify itself, or a port that cut power because of a short circuit |
   | USB link speed | USB 3 devices stuck at USB 2 speed (bad cable/port) |
   | Battery | Capacity compared with new, charge cycles, the OS's own battery condition |
   | Drives | SMART health, wear (% of rated life), uncorrectable errors, temperature |
   | Remembered built-in devices | A built-in device that was there before and has disappeared (dead, unplugged inside, or disabled in BIOS) |
4. **Checks for driver updates**: asks Windows Update which peripherals have a newer driver and matches each offer to the exact device by hardware ID. On Linux it asks fwupd/LVFS for firmware updates (fingerprint readers, touchpads, docks, NVMe…), and on macOS Software Update. *Install driver updates* installs them after you confirm, with one admin prompt.
5. **Repairs without a reboot**: it stops the related service, restarts the device and starts the service again, all with **one** administrator prompt. If a device still fails, the optional *deep reset* power-cycles the USB port or hub it is on.
6. **Knows the whole machine**: processor, every memory module with its rated and actual speed, graphics and monitors, network adapters and their link speed, and drives (interface, SSD/HDD, RPM). It opens instantly with the last scan, verifies it in the background, and marks anything that changed since (Windows or BIOS updated, new driver, RAM upgrade, device added or gone).
7. **Handles restarts**: when an update or repair needs a restart it warns you first, adds itself to Startup apps, carries on after the restart, then removes itself from Startup.
8. **Tests again and explains**:
   - **Fixed by restart**: it was stuck and is working now.
   - **Driver or software problem**: the hardware is probably fine.
   - **Turned off by a switch / Disabled**: airplane mode, Fn key, privacy shutter, BIOS.
   - **Working below full efficiency**: worn battery or drive.
   - **Running below its speed**: cable or port issue.
   - **Not detected**: a built-in part that has vanished.
   - **Driver update available / Driver updated, restart to finish**.
   - **Likely hardware fault**: the part, its internal cable or its port is probably damaged, and the report says where (e.g. *Built-in, USB hub 1, port 5*).
9. **Works on one device at a time**: right-click any device (or a whole category) to scan it, repair it, or install its driver update on its own. **Properties** (or double-click) shows everything known about it: status, driver, details, diagnosis and hardware IDs. On Windows you can jump to the same device in Device Manager.
10. **Shows only what your computer has**: no fingerprint button on a laptop without a reader, no Windows-only options on Linux or macOS. Click a number (Working, Warnings…) to filter the list, and a column title to sort it.
11. **One-click fixes** for the fingerprint reader, internet/Wi-Fi, Bluetooth, sound and camera, plus *Reset network settings* (Winsock + TCP/IP, needs a restart).
12. **Prevents the after-sleep problem**: shows which fingerprint, network and Bluetooth devices Windows may switch off to save power, and turns that off (or back on) for you.
13. **Background helper**: lives in the tray, checks the fingerprint reader and internet after the computer wakes up, can start when you sign in, and keeps a **History** of everything it fixed. Only one copy ever runs: opening it again brings the running window to the front.
14. **Exports a report** (HTML or JSON) you can send to a repair shop.

Light, dark, or follow the system (Options > Theme):

![Dark theme](docs/images/app-dark.png)

| Touch test | Report |
|---|---|
| ![touch](docs/images/touch-test.png) | ![report](docs/images/report.png) |

## Platform support

| | Windows 10/11 | Linux | macOS |
|---|---|---|---|
| Detect & classify peripherals | ✅ PnP manager | ✅ sysfs / procfs | ✅ system_profiler |
| Built-in vs external | ✅ container ID | ✅ USB `removable` | ✅ partial |
| Fingerprint test | ✅ touch test via Windows Hello | ✅ fprintd availability (no touch test) | ➖ |
| Camera picture test (asks first, live preview, then switches off) | ✅ | ✅ | ✅ asks macOS for permission and gives it back after the test |
| System log analysis | ✅ Kernel-PnP events | ✅ kernel log (USB errors, over-current, I/O errors) | ➖ |
| Battery & drive health | ✅ (complete when run as admin) | ✅ (SMART needs root + smartctl) | ✅ |
| Restart devices | ✅ `pnputil /restart-device` (falls back to disable/enable) | ✅ USB re-authorise, driver unbind/bind | ⚠️ restarts the owning system service (Bluetooth, camera, audio) or toggles Wi-Fi. macOS does not let apps restart hardware |
| Deep reset | ✅ parent USB hub | ✅ USB port power-cycle / hub | ➖ |
| Driver updates | ✅ Windows Update, per device, install from the app | ✅ fwupd / LVFS firmware | ✅ list from Software Update |

## Install & run

Requires Python 3.10+.

From source:

```bash
git clone https://github.com/MQotp/peripherals-doctor && cd peripherals-doctor
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e .
peripherals-doctor
```

Prebuilt apps for Windows, Linux and macOS are on the [Releases page](#download).

**Try it without touching any hardware:** `peripherals-doctor --demo` simulates a laptop with a stuck fingerprint reader, a dead webcam and a worn battery.

### Build the executable

PyInstaller builds for the OS it runs on, so build the Windows `.exe` on Windows:

```bat
build-windows.bat
```

It creates a private build environment, runs the tests and produces the app folder `dist\PeripheralsDoctor\`. If [Inno Setup 6](https://jrsoftware.org/isinfo.php) is installed it also makes `dist\PeripheralsDoctor-Setup-<version>.exe`; otherwise a portable zip. On Linux/macOS run `python scripts/build.py`.

The app is a folder, not one big `.exe`, on purpose. A single-file build unpacks about 100 MB to a temp folder on **every** launch, and antivirus scans it each time, which took several seconds. The folder build starts at once. (`python scripts/build.py --onefile` still makes the single file if you want it.)

Pushing a tag such as `v0.5.0` makes GitHub build all three, attach them with checksums and attestations, and publish the release.

### Command line

```bash
peripherals-doctor-cli --cli                        # scan only, changes nothing
peripherals-doctor-cli --repair --report out.html   # restart what fails, save a report
peripherals-doctor-cli --repair --deep              # also power-cycle the USB port/hub if needed
peripherals-doctor-cli --repair --force fingerprint # always restart the fingerprint reader
peripherals-doctor-cli --repair --include-disruptive  # allow restarting Wi-Fi / display adapters
peripherals-doctor-cli --cli --install-updates      # install every driver update found
peripherals-doctor-cli --cli --no-updates           # skip the (slower) driver update check
```

Exit codes: `0` all good, `3` warnings, `4` something is not working, `1` the tool itself failed.

## Safety and privacy

- **Scanning changes nothing.** Only *Scan and repair* restarts devices, and only the ones that failed a check.
- It never restarts drives, batteries, USB host controllers or the built-in keyboard. Network and display adapters are only restarted if you allow it, because your connection or screen will blink.
- Driver updates are only installed when you confirm, and updates that come with a licence are left for you to accept in Windows Update.
- Everything runs locally; nothing is sent anywhere (the update check talks only to Windows Update / LVFS / Apple, as the OS itself does). The camera is only switched on when you click *Camera* and agree; you see a live preview the whole time, it switches off after 3 seconds, and nothing is saved. On macOS the app hands the camera permission back to the system afterwards (`tccutil reset Camera`). On Windows it never changes your camera privacy settings. Exported reports leave out the computer name.
- The internet check only opens a connection to public DNS servers (1.1.1.1, 8.8.8.8, 9.9.9.9) and looks up `www.msftconnecttest.com`, the same address Windows uses for its own check. Nothing is sent.
- The after-sleep check never restarts anything or asks for admin rights unless you clicked *Fix now* or turned on *Fix them automatically*.
- The History stays on your computer (`%LOCALAPPDATA%\PeripheralsDoctor\history.jsonl` on Windows) and can be cleared from the History window.
- Device names (which any USB gadget can choose) never reach a privileged command. See [SECURITY.md](SECURITY.md).

## Limits

Software can't measure a burned component directly. "Likely hardware fault" means the device still fails after a restart in a way that usually points to hardware: Code 43, failed USB enumeration, over-current, no reaction to touch, or a built-in device that disappeared. A full shutdown, a driver update or a BIOS setting can still fix some of these, and the recommendation says so.

## How it works

```
src/peripherals_doctor/
  engine.py        scan -> functional tests -> restart failing devices -> rescan & retest -> diagnose
  diagnosis.py     findings -> verdict / cause / recommendation
  baseline.py      remembers built-in devices to catch ones that disappear
  report.py        HTML / JSON export
  platforms/
    windows.py     PowerShell (PnP, CIM, event log) + Windows Biometric Framework (ctypes)
    linux.py       sysfs, /proc, kernel log, fprintd, smartctl; pkexec for repairs
    macos.py       system_profiler; osascript for repairs
    demo.py        simulated laptop for trying the app and for tests
  gui/app.py       PySide6 window
```

Design decisions are recorded in [docs/adr](docs/adr). The original single-file PowerShell script that started the project is in [`legacy/`](legacy).

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). Run `pytest` and `ruff check .`; the tests fake the hardware, so they pass on any OS.

## License

MIT
