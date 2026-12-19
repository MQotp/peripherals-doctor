from pathlib import Path

from peripherals_doctor.baseline import Baseline
from peripherals_doctor.engine import Doctor
from peripherals_doctor.models import Category, Device, Health
from peripherals_doctor.platforms import Options, RunContext
from peripherals_doctor.platforms.demo import DemoBackend


def doctor(tmp_path: Path) -> Doctor:
    return Doctor(DemoBackend(delay=0), Baseline(tmp_path / "b.json"))


def by_cat(report, cat):
    return next(d for d in report.devices if d.category == cat)


def test_scan_only_finds_problems_but_changes_nothing(tmp_path):
    prompts = []
    ctx = RunContext(Options(touch_timeout=3), prompt=lambda m, s: prompts.append(m))
    report = doctor(tmp_path).run(ctx, repair=False)
    fp = by_cat(report, Category.FINGERPRINT)
    assert fp.health == Health.FAILED
    assert fp.repair_actions == []
    assert prompts == ["Touch the fingerprint sensor now"]


def test_repair_fixes_stuck_sensor_and_diagnoses_dead_camera(tmp_path):
    report = doctor(tmp_path).run(RunContext(Options(touch_timeout=3)), repair=True)
    fp = by_cat(report, Category.FINGERPRINT)
    cam = by_cat(report, Category.CAMERA)
    assert fp.verdict == "Fixed by restart" and fp.health == Health.OK
    assert cam.verdict == "Likely hardware fault"
    assert any("Restart" in a for a in cam.repair_actions)


def test_battery_and_storage_are_never_restarted(tmp_path):
    d = doctor(tmp_path)
    ctx = RunContext(Options(force_categories={Category.BATTERY}))
    bat = Device(id="b", name="Battery", category=Category.BATTERY, restartable=True)
    bat.add("battery", Health.DEGRADED, "worn", "wear")
    assert not d.needs_restart(bat, ctx)


def test_network_is_only_restarted_when_disruptive_actions_are_allowed(tmp_path):
    d = doctor(tmp_path)
    wifi = Device(id="w", name="Wi-Fi", category=Category.NETWORK)
    wifi.add("status", Health.FAILED, "Code 10")
    assert not d.needs_restart(wifi, RunContext(Options()))
    assert d.needs_restart(wifi, RunContext(Options(include_disruptive=True)))


def test_disabled_devices_are_left_alone(tmp_path):
    d = doctor(tmp_path)
    cam = Device(id="c", name="Cam", category=Category.CAMERA)
    cam.add("status", Health.DISABLED, "Disabled (Code 22)", "disabled")
    assert not d.needs_restart(cam, RunContext(Options()))


def test_built_in_device_that_disappears_is_reported_missing(tmp_path):
    base = Baseline(tmp_path / "b.json")
    base.remember([Device(id="old-fp", name="Old Fingerprint", category=Category.FINGERPRINT, internal=True)])
    report = Doctor(DemoBackend(delay=0), Baseline(tmp_path / "b.json")).run(
        RunContext(Options(touch_test=False)), repair=False)
    missing = next(d for d in report.devices if d.id == "old-fp")
    assert missing.health == Health.MISSING and missing.verdict == "Not detected"


def test_external_devices_are_not_remembered_in_the_baseline(tmp_path):
    base = Baseline(tmp_path / "b.json")
    base.remember([Device(id="usb-mouse", name="Mouse", category=Category.POINTING, internal=False)])
    assert base.devices == {}


def test_single_device_scan_and_forced_repair(tmp_path):
    d = doctor(tmp_path)
    ctx = RunContext(Options(touch_test=False))
    report = d.run(ctx)
    kb = by_cat(report, Category.KEYBOARD)  # built-in keyboard: never restarted
    tp = by_cat(report, Category.POINTING)
    others_before = {x.id: x for x in report.devices if x.id not in (tp.id, kb.id)}
    d.check_devices(report, [tp.id, kb.id], ctx, repair=True)
    tp2 = next(x for x in report.devices if x.id == tp.id)
    kb2 = next(x for x in report.devices if x.id == kb.id)
    assert any(a.startswith("Restart") for a in tp2.repair_actions)  # healthy but restarted on request
    assert not any(a.startswith("Restart") for a in kb2.repair_actions)
    assert all(x is others_before[x.id] for x in report.devices if x.id in others_before)
