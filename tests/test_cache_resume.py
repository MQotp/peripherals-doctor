import os
import sys
from pathlib import Path

import pytest

from peripherals_doctor import cache, resume
from peripherals_doctor.baseline import Baseline
from peripherals_doctor.engine import Doctor
from peripherals_doctor.models import Category
from peripherals_doctor.platforms import Options, RunContext
from peripherals_doctor.platforms.demo import DemoBackend


def scan():
    return Doctor(DemoBackend(0), Baseline.temporary()).run(RunContext(Options(touch_test=False)))


def test_cached_scan_round_trips(tmp_path: Path):
    r = scan()
    cache.save(r, tmp_path / "c.json")
    back = cache.load(tmp_path / "c.json")
    assert [d.id for d in back.devices] == [d.id for d in r.devices]
    assert back.system.model == r.system.model and back.devices[0].health == r.devices[0].health


def test_unchanged_computer_verifies_as_same():
    old, new = scan(), scan()
    states = cache.compare(old, new)
    assert set(states.values()) == {"same"} and new.system_changes == []


def test_windows_update_ram_upgrade_and_driver_update_are_detected():
    old, new = scan(), scan()
    old.system.os_version = "10.0.26100"
    new.system.os_version = "10.0.26200"
    ram = next(d for d in new.devices if d.category == Category.MEMORY)
    next(d for d in old.devices if d.id == ram.id).metrics["Capacity"] = "4 GB"
    bt = next(d for d in new.devices if d.category == Category.BLUETOOTH)
    next(d for d in old.devices if d.id == bt.id).driver_version = "22.0"
    bt.driver_version = "23.90"
    states = cache.compare(old, new)
    assert new.system_changes == ["Version: 10.0.26100 -> 10.0.26200"]
    assert states[ram.id] == "changed" and "Capacity: 4 GB -> 8 GB" in ram.changes
    assert states[bt.id] == "changed" and bt.changes == ["Driver: 22.0 -> 23.90"]


def test_new_and_removed_devices():
    old, new = scan(), scan()
    gone = old.devices.pop(0)
    assert cache.compare(old, new)[gone.id] == "new"
    assert cache.removed(new, old) == [gone.name]


def test_corrupt_cache_is_ignored(tmp_path: Path):
    (tmp_path / "c.json").write_text("{broken")
    assert cache.load(tmp_path / "c.json") is None


def test_resume_state_and_startup_entry(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(resume, "data_dir", lambda: tmp_path)
    resume.save_state(["dev1"], ["Bluetooth: restart to finish"])
    assert resume.load_state()["device_ids"] == ["dev1"]
    resume.clear_state()
    assert resume.load_state() is None
    if sys.platform.startswith("linux"):
        monkeypatch.setattr(resume, "_DESKTOP", tmp_path / "autostart" / "pd.desktop")
        assert resume.register_startup() and resume.is_registered()
        assert "--resume" in (tmp_path / "autostart" / "pd.desktop").read_text()
        resume.unregister_startup()
        assert not resume.is_registered()


@pytest.mark.skipif(os.environ.get("QT_QPA_PLATFORM") != "offscreen" and sys.platform.startswith("linux")
                    and not os.environ.get("DISPLAY"), reason="needs a display or offscreen Qt")
def test_update_dialog_leaves_firmware_unticked():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from peripherals_doctor.gui.dialogs import UpdatesDialog, split_title
    from peripherals_doctor.models import Device
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    a = Device(id="a", name="Bluetooth", category=Category.BLUETOOTH)
    b = Device(id="b", name="ThinkPad firmware", category=Category.SYSTEM)
    dlg = UpdatesDialog([(a, {"id": "u1", "title": "Intel - Bluetooth - 23.9", "reboot": "yes"}),
                         (b, {"id": "u2", "title": "Lenovo - Firmware - 1.65", "kind": "firmware"})])
    assert dlg.selected_ids() == ["u1"]
    assert "restart" in dlg.note.text().lower()
    dlg._toggle_all(True)
    assert dlg.selected_ids() == ["u1", "u2"] and "firmware" in dlg.note.text().lower()
    assert split_title("Intel - Other hardware - Chipset - A154") == ("Intel", "A154")
    assert app is not None
