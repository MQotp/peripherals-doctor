from pathlib import Path

from peripherals_doctor.baseline import Baseline
from peripherals_doctor.diagnosis import diagnose
from peripherals_doctor.engine import Doctor
from peripherals_doctor.models import Category, Device, Health
from peripherals_doctor.platforms import Options, RunContext
from peripherals_doctor.platforms.demo import DemoBackend
from peripherals_doctor.platforms.linux import apply_fwupd_updates
from peripherals_doctor.platforms.macos import parse_softwareupdate
from peripherals_doctor.platforms.windows import apply_driver_updates

GUID = "6f1c2d3e-1111-4222-8333-444455556666"


def bt_device():
    return Device(id="USB\\VID_8087&PID_0033\\1", name="Intel Wireless Bluetooth", category=Category.BLUETOOTH,
                  extra={"hwids": ["USB\\VID_8087&PID_0033&REV_0000", "USB\\VID_8087&PID_0033"]})


def test_windows_update_offer_is_matched_to_the_device_by_hardware_id():
    bt = bt_device()
    extra = apply_driver_updates([bt], [{"id": GUID, "title": "Intel - Bluetooth - 23.90", "date": "2026-10-02",
                                         "hwid": "usb\\vid_8087&pid_0033"}])
    assert extra == []
    assert bt.updates[0]["id"] == GUID and "update" in bt.kinds()


def test_unmatched_offer_becomes_its_own_entry_and_bad_ids_are_ignored():
    extra = apply_driver_updates([bt_device()], [
        {"id": GUID, "title": "Realtek - Camera - 10.0", "model": "Realtek USB Camera", "hwid": "USB\\VID_0BDA"},
        {"id": "not-a-guid; Stop-Computer", "title": "evil"},
    ])
    assert [d.name for d in extra] == ["Realtek USB Camera"]
    assert extra[0].category == Category.CAMERA


def test_fwupd_firmware_update_attaches_to_the_usb_reader():
    fp = Device(id="/sys/devices/x/1-9", name="Goodix MOC", category=Category.FINGERPRINT,
                extra={"vid": "27c6", "pid": "538c"})
    data = {"Devices": [{"DeviceId": "a" * 40, "Name": "Fingerprint Sensor", "VendorIds": ["USB:0x27C6"],
                         "Releases": [{"Version": "10.01.3273"}]}]}
    assert apply_fwupd_updates([fp], data) == []
    assert fp.updates[0]["title"] == "Fingerprint Sensor firmware 10.01.3273"


def test_mac_software_update_list_is_parsed():
    text = ("Software Update found the following new or updated software:\n"
            "* Label: macOS Sequoia 15.2-24C101\n"
            "\tTitle: macOS Sequoia 15.2, Version: 15.2, Size: 3G, Recommended: YES, Action: restart,\n")
    (d,) = parse_softwareupdate(text)
    assert d.name == "macOS Sequoia 15.2" and d.updates[0]["id"] == "macOS Sequoia 15.2-24C101"


def test_an_available_update_alone_is_not_a_reason_to_restart(tmp_path: Path):
    d = bt_device()
    d.add_update({"id": GUID, "title": "Intel BT"})
    assert d.core_health == Health.OK and d.health == Health.WARNING
    assert not Doctor(DemoBackend(0), Baseline(tmp_path / "b.json")).needs_restart(d, RunContext(Options()))
    diagnose(d, repaired=False, targeted=False)
    assert d.verdict == "Driver update available"


def test_fixed_device_with_an_update_says_fixed_and_mentions_the_update():
    d = bt_device()
    d.health_before = Health.FAILED
    d.add_update({"id": GUID, "title": "Intel BT"})
    diagnose(d, repaired=True, targeted=True)
    assert d.verdict == "Fixed by restart" and "Intel BT" in d.recommendation


def test_installing_updates_records_the_restart_needed(tmp_path: Path):
    doctor = Doctor(DemoBackend(0), Baseline(tmp_path / "b.json"))
    ctx = RunContext(Options(touch_test=False))
    report = doctor.run(ctx)
    assert len(report.updates) == 1
    doctor.install_updates(report, [u["id"] for _, u in report.updates], ctx)
    bt = next(d for d in report.devices if d.category == Category.BLUETOOTH)
    assert report.updates == [] and bt.verdict == "Driver updated - restart to finish"


def test_update_check_can_be_turned_off(tmp_path: Path):
    report = Doctor(DemoBackend(0), Baseline(tmp_path / "b.json")).run(
        RunContext(Options(touch_test=False, check_updates=False)))
    assert report.updates == []
