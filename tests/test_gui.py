import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")
QtCore = pytest.importorskip("PySide6.QtCore")

from peripherals_doctor.baseline import Baseline  # noqa: E402
from peripherals_doctor.gui.app import MainWindow, Worker  # noqa: E402
from peripherals_doctor.platforms import Options  # noqa: E402


def test_window_shows_demo_repair_results():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    opts = Options(touch_test=False)
    w = MainWindow(opts, demo=True)
    w._thread.wait(5000)
    worker = Worker(opts, repair=True, demo=True, baseline=Baseline.temporary())
    worker.finished.connect(w._finished)
    worker.run()
    app.processEvents()
    assert w.t_bad.num.text() == "1"  # the dead camera
    names = [w.tree.topLevelItem(i).text(0) for i in range(w.tree.topLevelItemCount())]
    assert any(n.startswith("Camera") for n in names)
    assert w.export_btn.isEnabled()
    w.close()


def test_theme_switch_keeps_text_readable_and_is_remembered(tmp_path, monkeypatch):
    from PySide6.QtGui import QPalette

    from peripherals_doctor.gui import theme

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setenv("PERIPHERALS_DOCTOR_HOME", str(tmp_path))
    for mode in ("light", "dark"):
        theme.apply(app, mode)
        pal = app.palette()
        text, base = pal.color(QPalette.ColorRole.Text), pal.color(QPalette.ColorRole.Base)
        assert abs(text.lightness() - base.lightness()) > 150, mode  # strong contrast either way
    assert theme.resolve("system") in ("light", "dark")
    theme.save_mode("dark")
    assert theme.load_mode() == "dark"
    (tmp_path / "settings.json").write_text("not json")
    assert theme.load_mode() == "system"


def test_window_shows_cached_scan_as_verifying_then_marks_changes(tmp_path):
    from peripherals_doctor import cache

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    opts = Options(touch_test=False)
    first = Worker(opts, repair=False, demo=True, baseline=Baseline.temporary())
    holder = []
    first.finished.connect(holder.append)
    first.run()
    old = holder[0]
    old.system.os_version = "10.0.22000"
    cache.save(old, tmp_path / "scan.json")

    w = MainWindow(opts, demo=True, cache_path=tmp_path / "scan.json")
    w._thread.wait(5000)
    assert w.verifying and "verifying" in w.subtitle.text()
    assert w.tree.topLevelItem(0).child(0).text(3) == "Verifying…"

    second = Worker(opts, repair=False, demo=True, baseline=Baseline.temporary())
    second.finished.connect(w._finished)
    second.run()
    app.processEvents()
    assert not w.verifying and w.report.system_changes
    assert "✓" in {w.tree.topLevelItem(i).child(0).text(3) for i in range(w.tree.topLevelItemCount())}
    w.close()


def test_single_device_actions_and_properties():
    from peripherals_doctor.gui.dialogs import PropertiesDialog
    from peripherals_doctor.models import Category

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    opts = Options(touch_test=False)
    w = MainWindow(opts, demo=True)
    w._thread.wait(5000)
    first = Worker(opts, repair=False, demo=True, baseline=Baseline.temporary())
    first.finished.connect(w._finished)
    first.run()
    cam = next(d for d in w.report.devices if d.category == Category.CAMERA)
    job = Worker(opts, repair=True, demo=True, baseline=Baseline.temporary(), subset=(w.report, [cam.id]))
    job.finished.connect(w._finished)
    job.run()
    app.processEvents()
    cam2 = next(d for d in w.report.devices if d.id == cam.id)
    assert any(a.startswith("Restart") for a in cam2.repair_actions)
    dlg = PropertiesDialog(cam2, "same")
    tabs = dlg.findChild(QtWidgets.QTabWidget)
    assert [tabs.tabText(i) for i in range(tabs.count())] == ["General", "Driver", "Details", "Diagnosis",
                                                              "Hardware IDs"]
    w.close()


def _demo_window():
    from peripherals_doctor.baseline import Baseline
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    opts = Options(touch_test=False)
    w = MainWindow(opts, demo=True)
    w._thread.wait(5000)
    job = Worker(opts, repair=False, demo=True, baseline=Baseline.temporary())
    job.finished.connect(w._finished)
    job.run()
    app.processEvents()
    return app, w


def _devices_shown(w):
    out = []
    for i in range(w.tree.topLevelItemCount()):
        top = w.tree.topLevelItem(i)
        out += [w._device(top.child(j).data(0, QtCore.Qt.ItemDataRole.UserRole)) for j in range(top.childCount())]
    return out


def test_clicking_a_tile_filters_and_clicking_again_shows_all():
    from peripherals_doctor.models import Health
    _, w = _demo_window()
    total = len(_devices_shown(w))
    w.t_ok.clicked.emit()
    shown = _devices_shown(w)
    assert shown and all(d.health == Health.OK for d in shown)
    assert w.filter_bar.isVisibleTo(w) and "Working" in w.filter_bar.text()
    w.t_bad.clicked.emit()
    assert all(d.health in (Health.FAILED, Health.MISSING) for d in _devices_shown(w))
    w.t_bad.clicked.emit()  # same tile again: back to everything
    assert len(_devices_shown(w)) == total and not w.filter_bar.isVisibleTo(w)
    w.close()


def test_clicking_a_column_sorts_and_third_click_restores():
    _, w = _demo_window()
    default = [w.tree.topLevelItem(i).text(0) for i in range(w.tree.topLevelItemCount())]
    w.sort_by(0)
    names = [w.tree.topLevelItem(i).text(0).lower() for i in range(w.tree.topLevelItemCount())]
    assert names == sorted(names)
    w.sort_by(0)
    assert [w.tree.topLevelItem(i).text(0).lower() for i in range(w.tree.topLevelItemCount())] == sorted(
        names, reverse=True)
    w.sort_by(0)
    assert [w.tree.topLevelItem(i).text(0) for i in range(w.tree.topLevelItemCount())] == default
    w.sort_by(1)  # status: worst first
    ranks = [w.tree.topLevelItem(i).data(1, QtCore.Qt.ItemDataRole.UserRole + 1)
             for i in range(w.tree.topLevelItemCount())]
    assert ranks == sorted(ranks)
    w.close()


def test_quick_buttons_follow_the_hardware():
    from peripherals_doctor.models import Category
    _, w = _demo_window()
    assert w.quick_btns[Category.FINGERPRINT].isVisibleTo(w)
    w.report.devices = [d for d in w.report.devices if d.category != Category.FINGERPRINT]
    w._display(w.report)
    assert not w.quick_btns[Category.FINGERPRINT].isVisibleTo(w)
    assert not w._opt_actions["touch_test"].isVisible()
    w.close()


def test_camera_dialog_without_a_camera_never_starts_one():
    from peripherals_doctor.gui.camera import CameraTestDialog, judge
    assert judge(0, 0, 0) == "no-picture" and judge(10, 1, 1) == "black" and judge(10, 90, 40) == "ok"
    try:
        CameraTestDialog.check_available()
    except (ImportError, OSError) as exc:  # the app shows a message instead of the dialog
        pytest.skip(f"Qt Multimedia can't load here: {exc}")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dlg = CameraTestDialog()
    got = []
    dlg.finished_test.connect(got.append)
    if not dlg.cameras:  # CI machines have none
        assert dlg.result.outcome == "none" and not dlg.go_btn.isEnabled()
    assert judge(0, 0, 0) == "no-picture" and judge(10, 1, 1) == "black" and judge(10, 90, 40) == "ok"
    dlg.close()
    app.processEvents()
