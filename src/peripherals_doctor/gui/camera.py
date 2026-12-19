"""Camera picture test, only when the user asks for it.

Before the camera is touched the user sees what will happen and clicks "Turn on the
camera". The camera then runs for a few seconds with a live preview, so the user sees
exactly what the app sees, and is switched off again. Nothing is saved or sent.

Permissions:
- macOS asks the user (Qt's QCameraPermission). After the test the app gives the
  permission back with ``tccutil reset Camera <bundle id>``, so it never keeps camera
  access it is not using.
- Windows: desktop apps follow "Let desktop apps access your camera" (and, on newer
  Windows 11 builds, a per-app prompt that Windows shows itself). The app never changes
  that setting; if it is off, the user is told where to turn it on.
- Linux has no camera permission system for normal apps.
"""
from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import dataclass

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)

TEST_SECONDS = 3.0
MAC_BUNDLE_ID = "io.github.mqotp.peripheralsdoctor"


@dataclass
class CameraResult:
    camera: str
    outcome: str  # "ok" | "black" | "no-picture" | "denied" | "blocked" | "error" | "none"
    brightness: float = 0.0
    frames: int = 0
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome == "ok"


def frame_stats(img: QImage) -> tuple[float, float]:
    """Mean and spread of brightness on a 32x24 thumbnail (fast, no numpy)."""
    small = img.scaled(32, 24, Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.FastTransformation).convertToFormat(QImage.Format.Format_Grayscale8)
    vals = [small.pixelColor(x, y).value() for y in range(small.height()) for x in range(small.width())]
    if not vals:
        return 0.0, 0.0
    mean = sum(vals) / len(vals)
    spread = (sum((v - mean) ** 2 for v in vals) / len(vals)) ** 0.5
    return mean, spread


def judge(frames: int, mean: float, spread: float) -> str:
    if frames == 0:
        return "no-picture"
    if mean < 4 and spread < 3:
        return "black"
    return "ok"


def windows_camera_blocked() -> bool:
    """True when Windows privacy settings stop desktop apps from using the camera."""
    if sys.platform != "win32":
        return False
    import winreg
    base = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub in (base, base + r"\NonPackaged"):
            try:
                with winreg.OpenKey(hive, sub) as k:
                    if str(winreg.QueryValueEx(k, "Value")[0]).lower() == "deny":
                        return True
            except OSError:
                continue
    return False


def give_back_permission() -> str:
    """macOS: forget the camera permission we were given, so the app does not keep it."""
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return ""
    try:
        code = subprocess.call(["tccutil", "reset", "Camera", MAC_BUNDLE_ID],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return "Camera permission given back to macOS." if code == 0 else ""


def privacy_settings_url() -> str:
    return {"win32": "ms-settings:privacy-webcam",
            "darwin": "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera"}.get(sys.platform, "")


class CameraTestDialog(QDialog):
    """Asks first, runs the camera for a few seconds with a preview, switches it off, reports."""

    finished_test = Signal(object)  # CameraResult
    restart_requested = Signal()

    @staticmethod
    def check_available() -> None:
        """Raises ImportError if Qt Multimedia can't load (e.g. a Linux system without libva)."""
        from PySide6 import QtMultimedia  # noqa: F401

    def __init__(self, parent=None, can_restart: bool = False) -> None:
        super().__init__(parent)
        from PySide6.QtMultimedia import QMediaDevices
        self.setWindowTitle("Camera test - Peripherals Doctor")
        self.setMinimumWidth(520)
        self.cameras = list(QMediaDevices.videoInputs())
        self.can_restart = can_restart
        self.result: CameraResult | None = None
        self._camera = self._session = self._sink = None
        self._frames, self._mean, self._spread, self._error = 0, 0.0, 0.0, ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        self.title = QLabel("<b style='font-size:15px'>Test the camera</b>")
        lay.addWidget(self.title)
        self.text = QLabel()
        self.text.setWordWrap(True)
        lay.addWidget(self.text)
        self.picker = QComboBox()
        for c in self.cameras:
            self.picker.addItem(c.description())
        self.picker.setVisible(len(self.cameras) > 1)
        lay.addWidget(self.picker)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setFixedHeight(270)
        self.preview.setStyleSheet("background:#000; border-radius:8px; color:#aaa")
        self.preview.hide()
        lay.addWidget(self.preview)
        row = QHBoxLayout()
        self.settings_btn = QPushButton("Open camera privacy settings")
        self.settings_btn.clicked.connect(lambda: QDesktopServices.openUrl(privacy_settings_url()))
        self.settings_btn.hide()
        row.addWidget(self.settings_btn)
        self.restart_btn = QPushButton("Restart the camera and test again")
        self.restart_btn.clicked.connect(self._restart)
        self.restart_btn.hide()
        row.addWidget(self.restart_btn)
        row.addStretch(1)
        self.close_btn = QPushButton("Not now")
        self.close_btn.clicked.connect(self.reject)
        row.addWidget(self.close_btn)
        self.go_btn = QPushButton("Turn on the camera", objectName="primary")
        self.go_btn.clicked.connect(self.start)
        row.addWidget(self.go_btn)
        lay.addLayout(row)

        if not self.cameras:
            self._show_result(CameraResult("", "none", message=(
                "No camera is visible to the system right now. It may be switched off with a key or a "
                "privacy shutter, disabled, or not connected.")))
        else:
            self.text.setText(
                f"To check that the camera really gives a picture, the app will switch it on for "
                f"{TEST_SECONDS:.0f} seconds and show you what it sees. Its light will come on. Nothing is "
                "recorded, saved or sent, and the camera is switched off again straight after."
                + ("<br><br>macOS will ask you to allow camera access. The app gives that permission back "
                   "when the test is done." if sys.platform == "darwin" else ""))

    # ------------------------------------------------------------------ run
    def start(self) -> None:
        from PySide6.QtCore import QCameraPermission
        self.go_btn.setEnabled(False)
        if windows_camera_blocked():
            self._show_result(CameraResult(self._name(), "blocked", message=(
                "Windows privacy settings don't let desktop apps use the camera, so it can't be tested. "
                "Turn on \"Let desktop apps access your camera\" if you want to test it, then try again.")))
            return
        app = QApplication.instance()
        perm = QCameraPermission()
        status = app.checkPermission(perm)
        if status == Qt.PermissionStatus.Undetermined:
            app.requestPermission(perm, self, self._permission_answer)
            return
        self._permission_answer(perm if status == Qt.PermissionStatus.Granted else None, status)

    def _permission_answer(self, perm=None, status=None) -> None:
        if status is None:
            status = QApplication.instance().checkPermission(perm) if perm is not None else None
        if status == Qt.PermissionStatus.Denied:
            self._show_result(CameraResult(self._name(), "denied", message=(
                "Camera access was not allowed, so the camera was not switched on. You can allow it in the "
                "system's privacy settings and test again.")))
            return
        self._run()

    def _name(self) -> str:
        if not self.cameras:
            return ""
        return self.cameras[max(self.picker.currentIndex(), 0)].description()

    def _run(self) -> None:
        from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QVideoSink
        dev = self.cameras[max(self.picker.currentIndex(), 0)]
        self.picker.setEnabled(False)
        self.preview.setText("Starting the camera…")
        self.preview.show()
        self.text.setText(f"<b>{dev.description()}</b> is on. It switches off by itself in "
                          f"{TEST_SECONDS:.0f} seconds.")
        self._camera = QCamera(dev)
        self._session = QMediaCaptureSession()
        self._sink = QVideoSink()
        self._session.setCamera(self._camera)
        self._session.setVideoSink(self._sink)
        self._sink.videoFrameChanged.connect(self._frame)
        self._camera.errorOccurred.connect(self._camera_error)
        self._started = time.monotonic()
        self._camera.start()
        QTimer.singleShot(int(TEST_SECONDS * 1000) + 1500, self._stop)  # +1.5 s for the camera to wake up

    def _frame(self, frame) -> None:
        img = frame.toImage()
        if img.isNull():
            return
        self._frames += 1
        if self._frames % 3 == 1 or self._frames < 3:
            self._mean, self._spread = frame_stats(img)
        self.preview.setPixmap(QPixmap.fromImage(img).scaled(
            self.preview.width(), self.preview.height(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def _camera_error(self, _err, text: str) -> None:
        self._error = text or "The camera reported an error"
        self._stop()

    def _stop(self) -> None:
        if self._camera is None:
            return
        try:
            self._sink.videoFrameChanged.disconnect(self._frame)
        except (RuntimeError, TypeError):
            pass
        self._camera.stop()
        self._session.setCamera(None)
        self._camera.deleteLater()
        self._camera = None
        self.preview.clear()
        self.preview.setText("Camera off")
        name = self._name()
        outcome = "error" if self._error and not self._frames else judge(self._frames, self._mean, self._spread)
        msg = {
            "ok": "The camera works: it gave a clear picture.",
            "black": "The camera switched on but the picture is completely black. Check the privacy shutter or "
                     "camera key; if it is open, the sensor or its cable may be faulty.",
            "no-picture": "The camera did not send a picture. Something else may be using it, or its driver "
                          "is stuck.",
            "error": f"The camera could not be started: {self._error}",
        }[outcome]
        note = give_back_permission()
        self._show_result(CameraResult(name, outcome, self._mean, self._frames,
                                       msg + " It is switched off again. Nothing was saved." + (
                                           f" {note}" if note else "")))

    def _show_result(self, result: CameraResult) -> None:
        self.result = result
        icon = "✓" if result.ok else "!"
        self.title.setText(f"<b style='font-size:15px'>{icon} "
                           f"{'Camera works' if result.ok else 'Camera problem'}</b>")
        self.text.setText(result.message)
        self.go_btn.setText("Test again")
        self.go_btn.setEnabled(bool(self.cameras) and result.outcome not in ("blocked",))
        self.go_btn.setVisible(bool(self.cameras))
        self.go_btn.clicked.disconnect()
        self.go_btn.clicked.connect(self._again)
        self.close_btn.setText("Close")
        self.picker.setEnabled(True)
        self.settings_btn.setVisible(result.outcome in ("blocked", "denied") and bool(privacy_settings_url()))
        self.restart_btn.setVisible(self.can_restart and result.outcome in ("black", "no-picture", "error", "none"))
        if result.outcome != "none" or not self.cameras:
            self.finished_test.emit(result)

    def _again(self) -> None:
        self._frames, self._mean, self._spread, self._error = 0, 0.0, 0.0, ""
        self.go_btn.clicked.disconnect()
        self.go_btn.clicked.connect(self.start)
        self.start()

    def _restart(self) -> None:
        self.restart_requested.emit()
        self.accept()

    def reject(self) -> None:
        self._stop()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._stop()
        super().closeEvent(event)
