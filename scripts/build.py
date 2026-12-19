"""Build a standalone executable for the current OS with PyInstaller.

    pip install -e ".[dev]"
    python scripts/build.py            # a folder build in dist/PeripheralsDoctor/ (starts fast)
    python scripts/build.py --onefile  # one self-extracting file (slower to start: it unpacks every launch)

The folder build is what the Windows installer (installer/windows.iss) packages.

PyInstaller cannot cross-compile: build the Windows .exe on Windows (or let the
GitHub release workflow build all three).
"""
import argparse
import os
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src" / "peripherals_doctor" / "assets"
UNUSED_QT = ("QtWebEngineCore", "QtWebEngineWidgets", "QtWebEngineQuick", "Qt3DCore", "Qt3DRender", "QtQuick",
             "QtQuick3D", "QtQml", "QtCharts", "QtDataVisualization", "QtPdf", "QtSql",
             "QtBluetooth", "QtLocation", "QtPositioning", "QtSensors", "QtSerialPort", "QtWebSockets")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--onefile", action="store_true", help="one self-extracting file (slower start)")
    ap.add_argument("--folder", action="store_true", help=argparse.SUPPRESS)  # old flag, now the default
    args = ap.parse_args()
    system = platform.system()
    onefile = args.onefile and system != "Darwin"  # macOS gets a proper .app bundle
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
        "--onefile" if onefile else "--onedir",
        "--name", "PeripheralsDoctor",
        "--paths", str(ROOT / "src"),
        "--collect-submodules", "peripherals_doctor",
        "--add-data", f"{ASSETS}{os.pathsep}peripherals_doctor/assets",
        "--icon", str(ASSETS / ("icon.ico" if system == "Windows" else "icon.png")),
        *[f"--exclude-module=PySide6.{m}" for m in UNUSED_QT],
        # The app tests cameras with Qt Multimedia; OpenCV/numpy are only for the optional CLI camera test.
        "--exclude-module=cv2", "--exclude-module=numpy",
        "--osx-bundle-identifier", "io.github.mqotp.peripheralsdoctor",
        str(ROOT / "scripts" / "entry.py"),
    ]
    print(" ".join(cmd), flush=True)
    code = subprocess.call(cmd, cwd=ROOT)
    if code == 0:
        if onefile:
            name = "PeripheralsDoctor.exe" if system == "Windows" else "PeripheralsDoctor"
        else:
            name = "PeripheralsDoctor.app" if system == "Darwin" else "PeripheralsDoctor/PeripheralsDoctor" + (
                ".exe" if system == "Windows" else "")
        out = ROOT / "dist" / name
        if system == "Darwin" and not onefile:
            _mac_plist(out)
        print(f"\nBuilt for {system}: {out}")
    return code


def _mac_plist(app: Path) -> None:
    """macOS refuses camera access to an app that doesn't say why it wants it."""
    import plistlib
    plist = app / "Contents" / "Info.plist"
    data = plistlib.loads(plist.read_bytes())
    data["NSCameraUsageDescription"] = ("Only when you click Camera: switches the camera on for a few seconds to "
                                        "check it gives a picture. Nothing is saved or sent.")
    data["LSMinimumSystemVersion"] = "11.0"
    data["NSHighResolutionCapable"] = True
    plist.write_bytes(plistlib.dumps(data))


if __name__ == "__main__":
    sys.exit(main())
