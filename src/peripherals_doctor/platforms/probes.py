"""Optional active probes that work the same on every OS.

The camera probe needs OpenCV (``pip install peripherals-doctor[camera]``). It opens
each camera for a moment, reads one frame and checks it is not black. Frames are
never stored or sent anywhere.
"""
from __future__ import annotations

import sys

from ..models import Device, Health
from .base import RunContext


def _open(index: int):
    import cv2  # type: ignore[import-not-found]
    backend = {"win32": cv2.CAP_DSHOW, "darwin": cv2.CAP_AVFOUNDATION}.get(sys.platform, cv2.CAP_ANY)
    cap = cv2.VideoCapture(index, backend)
    return cap if cap.isOpened() else None


def grab_frame_stats(index: int) -> tuple[str, float]:
    """('ok'|'black'|'none', mean brightness)."""
    cap = _open(index)
    if cap is None:
        return "none", 0.0
    try:
        frame = None
        for _ in range(8):  # auto-exposure needs a few frames
            ok, f = cap.read()
            if ok and f is not None:
                frame = f
        if frame is None:
            return "none", 0.0
        mean, std = float(frame.mean()), float(frame.std())
        return ("black" if mean < 4 and std < 3 else "ok"), mean
    finally:
        cap.release()


def check_cameras(cameras: list[Device], ctx: RunContext) -> None:
    try:
        import cv2  # noqa: F401  # type: ignore[import-not-found]
    except ImportError:
        for d in cameras:
            d.metrics["Picture test"] = "skipped (install the 'camera' extra)"
        return
    ctx.log("Testing cameras (the camera light may blink)...")
    results = [grab_frame_stats(i) for i in range(max(len(cameras), 1) + 1)]
    states = [r[0] for r in results]
    for d in cameras:
        if "ok" in states:
            d.metrics["Picture test"] = "Passed"
        elif "black" in states:
            d.metrics["Picture test"] = "Black image"
            d.add("functional", Health.WARNING,
                  "Camera gives a black picture - privacy shutter closed, lens covered, or sensor fault", "switch")
        else:
            d.metrics["Picture test"] = "No picture"
            d.add("functional", Health.FAILED,
                  "Camera could not deliver a picture (it may also be in use by another app)", "no-response")


def internet_status(timeout: float = 3.0) -> dict[str, bool]:
    """Can this computer resolve names and reach the internet? Nothing is sent but a TCP handshake."""
    import socket
    from concurrent.futures import ThreadPoolExecutor
    from concurrent.futures import TimeoutError as FutureTimeout

    def dns() -> bool:
        socket.getaddrinfo("www.msftconnecttest.com", 443)
        return True

    def tcp() -> bool:
        for host in ("1.1.1.1", "8.8.8.8", "9.9.9.9"):
            try:
                socket.create_connection((host, 443), timeout).close()
                return True
            except OSError:
                continue
        return False

    out = {"dns": False, "internet": False}
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        f_dns, f_tcp = pool.submit(dns), pool.submit(tcp)
        for key, fut, limit in (("dns", f_dns, timeout + 1), ("internet", f_tcp, timeout * 3 + 1)):
            try:
                out[key] = bool(fut.result(timeout=limit))
            except (OSError, FutureTimeout):
                out[key] = False
    finally:
        pool.shutdown(wait=False)
    return out
