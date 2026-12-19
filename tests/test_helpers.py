"""The everyday helpers: one-click fixes, power saving, after-sleep check, history, settings."""
from peripherals_doctor import settings
from peripherals_doctor.baseline import Baseline
from peripherals_doctor.diagnosis import POWER_TIP
from peripherals_doctor.engine import Doctor
from peripherals_doctor.history import History
from peripherals_doctor.models import Category, Device
from peripherals_doctor.platforms import Options, RunContext
from peripherals_doctor.platforms.demo import DemoBackend
from peripherals_doctor.platforms.windows import apply_power


def make(tmp_path):
    hist = History(tmp_path / "h.jsonl")
    return Doctor(DemoBackend(delay=0), Baseline(tmp_path / "b.json"), hist), hist


def ctx():
    return RunContext(Options(touch_timeout=1))


def cat(report, c):
    return next(d for d in report.devices if d.category == c)


def test_scan_flags_devices_windows_may_switch_off_and_explains_why(tmp_path):
    doc, _ = make(tmp_path)
    report = doc.run(ctx())
    risky = {d.category for d in report.power_risks}
    assert risky == {Category.FINGERPRINT, Category.NETWORK, Category.BLUETOOTH}
    assert POWER_TIP in cat(report, Category.NETWORK).recommendation


def test_stop_windows_switching_off_then_undo(tmp_path):
    doc, hist = make(tmp_path)
    report = doc.run(ctx())
    ids = [d.id for d in report.power_risks]
    doc.set_power_saving(report, ids, allow=False, ctx=ctx())
    assert report.power_risks == []
    fp = cat(report, Category.FINGERPRINT)
    assert fp.metrics["Power saving"].startswith("Off")
    assert POWER_TIP not in fp.recommendation
    assert "keep 3 device(s) powered" in report.notice
    assert sum(e["action"] == "Power saving" for e in hist.entries()) == 3
    # survives a rescan (the backend now reports it off)
    report2 = doc.run(ctx())
    assert report2.power_risks == []
    doc.set_power_saving(report2, [fp.id], allow=True, ctx=ctx())
    assert [d.category for d in report2.power_risks] == [Category.FINGERPRINT]


def test_quick_fix_fingerprint_restarts_and_tests_it(tmp_path):
    doc, hist = make(tmp_path)
    report = doc.run(ctx())
    assert cat(report, Category.FINGERPRINT).core_health.is_problem
    doc.quick_fix(report, Category.FINGERPRINT, ctx())
    fp = cat(report, Category.FINGERPRINT)
    assert not fp.core_health.is_problem
    assert report.notice.startswith("Done: Goodix")
    assert any(e["action"] == "Restart" and e["ok"] for e in hist.entries())


def test_quick_fix_internet_falls_back_to_refreshing_ip_and_dns(tmp_path):
    doc, hist = make(tmp_path)
    report = doc.run(ctx())
    doc.quick_fix(report, Category.NETWORK, ctx())
    assert report.notice == "Your internet connection works again."
    assert any(e["action"] == "Refresh IP and DNS" for e in hist.entries())
    # second click: already online, so nothing is restarted
    report.notice = ""
    doc.quick_fix(report, Category.NETWORK, ctx())
    assert "nothing was restarted" in report.notice


def test_full_network_reset_asks_for_a_restart(tmp_path):
    doc, _ = make(tmp_path)
    report = doc.run(ctx())
    doc.quick_fix(report, Category.NETWORK, ctx(), full_network_reset=True)
    assert "Restart the computer" in report.notice
    assert "reboot" in cat(report, Category.NETWORK).kinds()


def test_quick_fix_for_missing_kind_says_so(tmp_path):
    doc, _ = make(tmp_path)
    report = doc.run(ctx())
    doc.quick_fix(report, Category.PRINTER, ctx())
    assert report.notice == "No printers & scanners found on this computer."


def test_wake_check_reports_only_what_worked_before_and_broke(tmp_path):
    doc, _ = make(tmp_path)
    report = doc.run(ctx())
    doc.quick_fix(report, Category.FINGERPRINT, ctx())  # fingerprint now fine; demo is offline
    assert doc.wake_check(report, ctx()) == [Category.NETWORK]
    doc.quick_fix(report, Category.NETWORK, ctx())
    assert doc.wake_check(report, ctx()) == []
    assert doc.wake_check(None, ctx()) == []


def test_apply_power_reads_wmi_instances_including_the_usb_hub():
    fp = Device(id="USB\\VID_27C6&PID_538C\\5&1", name="FP", category=Category.FINGERPRINT,
                parent_id="USB\\ROOT_HUB30\\4&2")
    wifi = Device(id="PCI\\VEN_8086&DEV_7E40\\3&9", name="Wi-Fi", category=Category.NETWORK)
    kb = Device(id="ACPI\\PNP0303\\1", name="KB", category=Category.KEYBOARD)
    apply_power([fp, wifi, kb], [
        {"inst": "usb\\vid_27c6&pid_538c\\5&1_0", "on": True},
        {"inst": "USB\\ROOT_HUB30\\4&2_0", "on": True},
        {"inst": "PCI\\VEN_8086&DEV_7E40\\3&9_0", "on": False},
    ])
    assert fp.extra["power_ids"] == [fp.id, "USB\\ROOT_HUB30\\4&2"]
    assert fp.extra["power_saving"] is True
    assert wifi.extra["power_saving"] is False and wifi.metrics["Power saving"].startswith("Off")
    assert "power_saving" not in kb.extra


def test_history_is_capped_and_survives_garbage(tmp_path, monkeypatch):
    import peripherals_doctor.history as h
    monkeypatch.setattr(h, "MAX_ENTRIES", 5)
    hist = History(tmp_path / "h.jsonl")
    for i in range(8):
        hist.add("Restart", f"dev{i}", "ok")
    with hist.path.open("a", encoding="utf-8") as f:
        f.write("not json\n")
    names = [e["device"] for e in hist.entries()]
    assert names == ["dev3", "dev4", "dev5", "dev6", "dev7"]
    hist.clear()
    assert hist.entries() == []


def test_settings_defaults_types_and_roundtrip():
    assert settings.get("tray") is True and settings.get("start_with_os") is False
    settings.set("watch_wake", False)
    assert settings.get("watch_wake") is False
    settings.path().write_text('{"tray": "yes", "unknown": 1}', encoding="utf-8")
    assert settings.get("tray") is True  # wrong type falls back to the default
    settings.path().write_text("[]", encoding="utf-8")
    assert settings.load()["theme"] == "system"


def test_single_instance_forwards_to_the_running_copy():
    """The second copy runs in its own process, as it does for real."""
    import subprocess
    import sys
    from pathlib import Path

    from PySide6.QtCore import QCoreApplication, QElapsedTimer

    from peripherals_doctor.gui.single_instance import SingleInstance
    app = QCoreApplication.instance() or QCoreApplication([])
    first = SingleInstance("pytest")
    got = []
    assert first.acquire()
    first.message_received.connect(got.append)
    src = str(Path(__file__).resolve().parents[1] / "src")
    code = ("import sys; sys.path.insert(0, sys.argv[1]);"
            "from PySide6.QtCore import QCoreApplication; app = QCoreApplication([]);"
            "from peripherals_doctor.gui.single_instance import SingleInstance;"
            "sys.exit(0 if not SingleInstance('pytest').acquire({'action': 'show'}) else 3)")
    proc = subprocess.Popen([sys.executable, "-c", code, src])
    t = QElapsedTimer()
    t.start()
    while (proc.poll() is None or not got) and t.elapsed() < 10000:
        app.processEvents()
    assert proc.wait(5) == 0  # it found the running copy and stepped aside
    assert got == [{"action": "show"}]
    first.release()
    third = SingleInstance("pytest")
    assert third.acquire()
    third.release()
