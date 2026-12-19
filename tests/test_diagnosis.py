from peripherals_doctor.diagnosis import diagnose
from peripherals_doctor.models import Category, Device, Health


def make(cat=Category.CAMERA, **kw):
    return Device(id="x", name="Thing", category=cat, location="USB hub 1, port 5", internal=True, **kw)


def test_recovered_device_is_reported_as_fixed_by_restart():
    d = make()
    d.health_before = Health.FAILED
    diagnose(d, repaired=True, targeted=True)
    assert d.verdict == "Fixed by restart"


def test_code_43_after_restart_is_a_likely_hardware_fault_with_location():
    d = make()
    d.add("status", Health.FAILED, "Windows stopped this device (Code 43)", "hardware")
    diagnose(d, repaired=True, targeted=True)
    assert d.verdict == "Likely hardware fault"
    assert "even after a restart" in d.cause
    assert "USB hub 1, port 5" in d.recommendation


def test_missing_built_in_device_points_to_bios_or_failure():
    d = make(present=False)
    d.add("baseline", Health.MISSING, "Seen before, not now", "missing")
    diagnose(d, repaired=False, targeted=False)
    assert d.verdict == "Not detected"
    assert "BIOS" in d.recommendation


def test_driver_problem_says_hardware_is_probably_fine():
    d = make()
    d.add("status", Health.FAILED, "No driver installed (Code 28)", "driver")
    diagnose(d, repaired=True, targeted=True)
    assert d.verdict == "Driver or software problem"
    assert "probably fine" in d.recommendation


def test_worn_battery_is_below_efficiency_not_broken():
    d = make(Category.BATTERY)
    d.add("battery", Health.WARNING, "Battery holds 61% of its original capacity", "wear")
    diagnose(d, repaired=False, targeted=False)
    assert d.verdict == "Working below full efficiency"


def test_sensor_that_never_reacts_after_restart_is_flagged_as_hardware():
    d = make(Category.FINGERPRINT)
    d.add("functional", Health.FAILED, "No reaction to a finger within 15 s", "no-response")
    diagnose(d, repaired=True, targeted=True)
    assert d.verdict == "Not responding - likely hardware"


def test_healthy_device_gets_no_verdict():
    d = make()
    diagnose(d, repaired=True, targeted=False)
    assert d.verdict == ""
