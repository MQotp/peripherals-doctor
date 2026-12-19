"""PySide6 desktop window."""
from __future__ import annotations

import copy
import sys
import threading
import time
import traceback
from datetime import datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QMainWindow, QMenu,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSplitter, QSystemTrayIcon, QTextBrowser, QToolButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .. import __version__
from ..baseline import Baseline
from ..engine import Doctor
from ..models import (
    DISRUPTIVE_CATEGORIES, READ_ONLY_CATEGORIES, Category, Device, Health, Report, SystemInfo,
)
from ..platforms import Options, RunContext, get_backend
from .. import cache, resume, settings
from ..history import History
from ..report import save
from . import theme
from .dialogs import (
    HistoryDialog, PropertiesDialog, RestartDialog, UpdatesDialog, can_open_in_device_manager,
    open_in_device_manager,
)
from .theme import color, status_color

# One-click fixes for the things people most often find broken, in the order shown.
QUICK_FIXES = [(Category.FINGERPRINT, "Fingerprint"), (Category.NETWORK, "Internet / Wi-Fi"),
               (Category.BLUETOOTH, "Bluetooth"), (Category.AUDIO, "Sound"), (Category.CAMERA, "Camera")]
WAKE_GAP = 90  # seconds the clock may jump between two ticks before we assume the computer slept
OS_NAME = {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "your desktop")


def dot(color: str, size: int = 12) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return QIcon(pm)


def app_icon() -> QIcon:
    """The app icon: bundled PNG if present, otherwise drawn (so a frozen build never lacks one)."""
    png = Path(__file__).resolve().parent.parent / "assets" / "icon.png"
    if png.exists():
        return QIcon(str(png))
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#2563eb"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(2, 2, 60, 60, 14, 14)
    p.setBrush(QColor("white"))
    p.drawRect(27, 14, 10, 36)
    p.drawRect(14, 27, 36, 10)
    p.end()
    return QIcon(pm)


class Worker(QObject):
    """Runs the doctor off the UI thread."""

    log = Signal(str)
    prompt = Signal(str, int)
    prompt_done = Signal()
    system = Signal(object)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, options: Options, repair: bool, system_only: bool = False, demo: bool = False,
                 baseline: Baseline | None = None, install: tuple[Report, list[str]] | None = None,
                 subset: tuple[Report, list[str]] | None = None, job=None, history: History | None = None) -> None:
        super().__init__()
        self.options, self.repair, self.system_only = options, repair, system_only
        self.demo, self.baseline, self.install, self.subset = demo, baseline, install, subset
        self.job, self.history = job, history

    def run(self) -> None:
        try:
            backend = MainWindow.backend_for(self.demo)
            self.system.emit(backend.system_info())
            if self.system_only:
                self.finished.emit(None)
                return
            ctx = RunContext(self.options, log=self.log.emit, prompt=self.prompt.emit,
                             prompt_done=self.prompt_done.emit)
            doctor = Doctor(backend, self.baseline or Baseline(), self.history)
            if self.job is not None:
                self.finished.emit(self.job(doctor, ctx))
                return
            if self.subset:
                report, ids = self.subset
                self.finished.emit(doctor.check_devices(report, ids, ctx, repair=self.repair))
                return
            if self.install:
                report, ids = self.install
                doctor.install_updates(report, ids, ctx)
                self.finished.emit(report)
                return
            self.finished.emit(doctor.run(ctx, repair=self.repair))
        except Exception:
            self.failed.emit(traceback.format_exc())


class Tile(QFrame):
    """A number with a label. Clicking it filters the device list (clicking again shows all)."""

    clicked = Signal()

    def __init__(self, label: str, color_fn) -> None:
        super().__init__()
        self.color_fn = color_fn
        self.setObjectName("tile")
        self.setProperty("active", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"Show only: {label}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        self.num = QLabel("–")
        self.num.setObjectName("tileNum")
        self.recolor()
        lbl = QLabel(label)
        lbl.setObjectName("tileLbl")
        lay.addWidget(self.num)
        lay.addWidget(lbl)

    def recolor(self) -> None:
        self.num.setStyleSheet(f"color:{self.color_fn()}")

    def set(self, value: int | str) -> None:
        self.num.setText(str(value))

    def set_active(self, on: bool) -> None:
        self.setProperty("active", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


# Sort keys per column (Device, Status, Where, Check).
SORT_ROLE = Qt.ItemDataRole.UserRole + 1
CHECK_ORDER = {"pending": 0, "changed": 1, "new": 2, "same": 3, "": 4}


class SortItem(QTreeWidgetItem):
    def __lt__(self, other) -> bool:
        col = self.treeWidget().sortColumn() if self.treeWidget() else 0
        a, b = self.data(col, SORT_ROLE), other.data(col, SORT_ROLE)
        if a is None or b is None:
            return self.text(col).lower() < other.text(col).lower()
        return (a, self.text(0).lower()) < (b, other.text(0).lower())


# What each tile shows when clicked.
FILTERS = {
    "all": ("Devices checked", lambda d: True),
    "ok": ("Working", lambda d: d.health == Health.OK),
    "warn": ("Warnings", lambda d: d.health in (Health.WARNING, Health.DEGRADED)),
    "bad": ("Not working / missing", lambda d: d.health in (Health.FAILED, Health.MISSING)),
    "upd": ("Driver updates", lambda d: bool(d.updates)),
}


class MainWindow(QMainWindow):
    _backends: dict = {}
    wake_result = Signal(list)

    @classmethod
    def backend_for(cls, demo: bool):
        """One backend per mode for the whole session (it caches system info and demo state)."""
        if demo not in cls._backends:
            cls._backends[demo] = get_backend(demo)
        return cls._backends[demo]

    def __init__(self, options: Options | None = None, demo: bool = False, autoscan: bool = False,
                 theme_mode: str = "system", cache_path: Path | None = None,
                 resume_state: dict | None = None) -> None:
        super().__init__()
        self.theme_mode = theme_mode
        if cache_path is None and demo:  # demo data must never replace the real cached scan
            import tempfile
            cache_path = Path(tempfile.mkdtemp(prefix="pdoctor-demo-")) / "scan.json"
        self.cache_path = cache_path
        self.cached: Report | None = None  # last scan, shown at start and compared with the fresh one
        self.verify: dict[str, str] = {}  # device id -> pending | same | changed | new
        self.verifying = False
        self._sys_text = ""
        self.resume_state = resume_state
        self._restart_asked: set[str] = set()
        self.demo = demo
        self.autoscan = autoscan
        self.baseline = Baseline.temporary() if demo else Baseline()
        self.history = History.temporary() if demo else History()
        self._quitting = False
        self._quick_queue: list[Category] = []
        self._pending_wake: list[Category] = []
        self._power_notice_dismissed = False
        self.tray: QSystemTrayIcon | None = None
        self.setWindowTitle(f"Peripherals Doctor {__version__}")
        self.setWindowIcon(app_icon())
        self.resize(1280, 800)
        self.options = options or Options()
        self.report: Report | None = None
        self._thread: QThread | None = None
        self._countdown = 0

        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(20, 16, 20, 14)
        outer.setSpacing(12)

        # header
        head = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(QSize(44, 44)))
        logo.setFixedSize(52, 52)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.addWidget(logo, 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        title = QLabel("Peripherals Doctor", objectName="title")
        self.subtitle = QLabel("Detecting this computer…", objectName="subtitle")
        titles.addWidget(title)
        titles.addWidget(self.subtitle)
        head.addLayout(titles, 1)
        self.chip = QLabel("", objectName="chip")
        self.chip.hide()
        head.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(head)

        # actions
        actions = QHBoxLayout()
        self.scan_btn = QPushButton("Scan")
        self.scan_btn.setToolTip("Detect every peripheral and test it. Changes nothing.")
        self.repair_btn = QPushButton("Scan and repair", objectName="primary")
        self.repair_btn.setToolTip("Restart every device that fails, then test it again.")
        self.update_btn = QPushButton("Install driver updates")
        self.update_btn.setToolTip("Download and install the driver updates found by the scan.")
        self.update_btn.clicked.connect(self.install_updates)
        self.update_btn.hide()
        self.export_btn = QToolButton(text="Export report")
        self.export_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        em = QMenu(self)
        em.addAction("HTML report…", lambda: self.export("html"))
        em.addAction("JSON data…", lambda: self.export("json"))
        self.export_btn.setMenu(em)
        self.export_btn.setEnabled(False)
        self.opts_btn = QToolButton(text="Options")
        self.opts_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        om = QMenu(self)
        self._opt_actions = {}
        for key, label in (("touch_test", "Fingerprint touch test"),
                           ("check_updates", "Check for driver updates"),
                           ("deep_reset", "Deep reset (USB hub/port) if a restart is not enough"),
                           ("include_disruptive", "Also restart network and display adapters")):
            a = QAction(label, self, checkable=True, checked=getattr(self.options, key))
            a.toggled.connect(lambda v, k=key: setattr(self.options, k, v))
            om.addAction(a)
            self._opt_actions[key] = a
        om.addSeparator()
        tm = om.addMenu("Theme")
        self._theme_group = QActionGroup(self)
        for mode in theme.MODES:
            a = QAction(theme.MODE_LABELS[mode], self, checkable=True, checked=mode == self.theme_mode)
            a.triggered.connect(lambda _=False, m=mode: self.set_theme(m))
            self._theme_group.addAction(a)
            tm.addAction(a)
        om.addSeparator()
        hm = om.addMenu("Background helper")
        self.act_tray = QAction("Keep running in the tray when the window is closed", self, checkable=True,
                                checked=settings.get("tray"))
        self.act_tray.toggled.connect(lambda v: settings.set("tray", v))
        self.act_watch = QAction("Check the fingerprint reader and internet after sleep", self, checkable=True,
                                 checked=settings.get("watch_wake"))
        self.act_watch.toggled.connect(lambda v: settings.set("watch_wake", v))
        self.act_autofix = QAction("Fix them automatically (may ask for admin rights)", self, checkable=True,
                                   checked=settings.get("auto_fix_after_wake"))
        self.act_autofix.toggled.connect(lambda v: settings.set("auto_fix_after_wake", v))
        self.act_startup = QAction(f"Start with {OS_NAME} (in the tray)", self, checkable=True,
                                   checked=not demo and "--tray" in (resume.startup_args() or []))
        self.act_startup.toggled.connect(self.set_start_with_os)
        for a in (self.act_tray, self.act_watch, self.act_autofix, self.act_startup):
            hm.addAction(a)
        om.addAction("History…", self.show_history)
        om.addSeparator()
        om.addAction("Forget remembered built-in devices", self.reset_baseline)
        om.addSeparator()
        om.addAction("Quit Peripherals Doctor", self.quit_app)
        self.opts_btn.setMenu(om)
        self.scan_btn.clicked.connect(lambda: self.start(repair=False))
        self.repair_btn.clicked.connect(lambda: self.start(repair=True))
        for w in (self.scan_btn, self.repair_btn, self.update_btn, self.export_btn, self.opts_btn):
            actions.addWidget(w)
        actions.addStretch(1)
        self.status = QLabel("Ready.", objectName="subtitle")
        actions.addWidget(self.status)
        outer.addLayout(actions)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        outer.addWidget(self.progress)

        # one-click fixes
        self.quick_bar = QFrame(objectName="quickbar")
        ql = QHBoxLayout(self.quick_bar)
        ql.setContentsMargins(14, 8, 14, 8)
        ql.setSpacing(8)
        ql.addWidget(QLabel("Something not working? Fix it in one click:", objectName="quickLbl"))
        self.quick_btns: dict[Category, QPushButton] = {}
        for cat, label in QUICK_FIXES:
            b = QPushButton(label, objectName="quick")
            b.setToolTip(f"Restart and test every {cat.label.lower()} on this computer"
                         + (", then refresh the IP address and DNS if there is still no internet"
                            if cat == Category.NETWORK else ""))
            b.clicked.connect(lambda _=False, c=cat: self.open_camera_test() if c == Category.CAMERA
                              else self.run_quick(c))
            b.hide()  # shown once we know this computer has one
            ql.addWidget(b)
            self.quick_btns[cat] = b
        more = QToolButton(text="More", objectName="quickMore")
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        mm = QMenu(self)
        self.act_netreset = mm.addAction("Reset network settings (needs a restart)…",
                                         lambda: self.run_quick(Category.NETWORK, full=True))
        self.act_power_all = mm.addAction("Stop Windows switching devices off after sleep…", self.prevent_power_all)
        backend = MainWindow.backend_for(demo)
        self.act_netreset.setVisible(backend.supports_network_reset)
        self.act_power_all.setVisible(backend.supports_power_saving)
        more.setMenu(mm)
        self.quick_more = more
        ql.addWidget(more)
        ql.addStretch(1)
        outer.addWidget(self.quick_bar)

        self.notice = QFrame(objectName="notice")
        nl = QHBoxLayout(self.notice)
        nl.setContentsMargins(16, 10, 10, 10)
        self.notice_text = QLabel("", objectName="noticeText")
        self.notice_text.setWordWrap(True)
        nl.addWidget(self.notice_text, 1)
        self.notice_btn = QPushButton("", objectName="primary")
        self.notice_btn.clicked.connect(self._notice_action)
        nl.addWidget(self.notice_btn)
        close_x = QToolButton(text="✕", objectName="closeX")
        close_x.clicked.connect(self._dismiss_notice)
        nl.addWidget(close_x)
        self.notice.hide()
        self._notice_cb = None
        outer.addWidget(self.notice)

        # touch banner
        self.banner = QFrame(objectName="banner")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(18, 12, 18, 12)
        self.banner_text = QLabel("", objectName="bannerText")
        bl.addWidget(self.banner_text)
        self.banner.hide()
        outer.addWidget(self.banner)
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self._tick)

        # tiles
        tiles = QHBoxLayout()
        self.t_total = Tile("Devices checked", lambda: color("total"))
        self.t_ok = Tile("Working", lambda: status_color(Health.OK))
        self.t_warn = Tile("Warnings", lambda: status_color(Health.WARNING))
        self.t_bad = Tile("Not working / missing", lambda: status_color(Health.FAILED))
        self.t_upd = Tile("Driver updates", lambda: color("accent"))
        self.tiles = {"all": self.t_total, "ok": self.t_ok, "warn": self.t_warn, "bad": self.t_bad,
                      "upd": self.t_upd}
        for key, t in self.tiles.items():
            tiles.addWidget(t)
            t.clicked.connect(lambda k=key: self.set_filter(k))
        outer.addLayout(tiles)
        self.filter_key = "all"
        self.sort_col: int | None = None
        self.sort_order = Qt.SortOrder.AscendingOrder
        self.filter_bar = QLabel("", objectName="filterBar")
        self.filter_bar.setTextFormat(Qt.TextFormat.RichText)
        self.filter_bar.linkActivated.connect(lambda _l: self.set_filter("all"))
        self.filter_bar.hide()
        outer.addWidget(self.filter_bar)

        # tree + details
        split = QSplitter(Qt.Orientation.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Device", "Status", "Where", "Check"])
        self.tree.setIconSize(QSize(12, 12))
        self.tree.setUniformRowHeights(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr = self.tree.header()
        hdr.setMinimumSectionSize(60)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.resizeSection(1, 190)
        hdr.resizeSection(2, 175)
        hdr.setSectionsClickable(True)
        hdr.setSortIndicatorShown(False)
        hdr.sectionClicked.connect(self.sort_by)
        for i, tip in enumerate(("Sort by name", "Sort by status (worst first)", "Sort by where it is",
                                 "Sort by verification")):
            self.tree.headerItem().setToolTip(i, tip + " - click again to reverse")
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tree.currentItemChanged.connect(self._show_item)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        self.tree.itemDoubleClicked.connect(lambda it, _c: self._open_properties(it))
        self.details = QTextBrowser()
        self.details.setOpenExternalLinks(False)
        self.details.document().setDefaultStyleSheet(theme.html_css())
        split.addWidget(self.tree)
        split.addWidget(self.details)
        split.setSizes([780, 460])
        outer.addWidget(split, 1)

        # log
        log_row = QHBoxLayout()
        self.log_toggle = QToolButton(text="Show log", checkable=True)
        self.log_toggle.toggled.connect(lambda v: (self.log.setVisible(v),
                                                   self.log_toggle.setText("Hide log" if v else "Show log")))
        log_row.addWidget(self.log_toggle)
        log_row.addStretch(1)
        outer.addLayout(log_row)
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumHeight(140)
        self.log.setFont(QFont("Consolas" if sys.platform == "win32" else "Monospace", 9))
        self.log.hide()
        outer.addWidget(self.log)

        self._welcome()
        try:  # Qt 6.5+: follow the OS when it switches between light and dark
            QApplication.instance().styleHints().colorSchemeChanged.connect(self._system_theme_changed)
        except AttributeError:
            pass
        cached = cache.load(self.cache_path)
        if cached is not None:
            self._show_cached(cached)
        if self.resume_state:
            n = len(self.resume_state.get("device_ids") or [])
            self.status.setText(f"Resumed after the restart - checking {n} device(s) again…")
        self._launch(Worker(self.options, False, system_only=True, demo=demo))
        self._setup_tray()
        self.wake_result.connect(self._on_wake_result)
        self._last_tick = time.time()
        self.wake_timer = QTimer(self, interval=15000)
        self.wake_timer.timeout.connect(self._wake_tick)
        self.wake_timer.start()

    # ---------------------------------------------------------------- run
    def _launch(self, worker: Worker) -> None:
        self._thread = QThread(self)
        worker.moveToThread(self._thread)
        self._worker = worker
        self._thread.started.connect(worker.run)
        worker.log.connect(self._log)
        worker.prompt.connect(self._prompt)
        worker.prompt_done.connect(self._prompt_done)
        worker.system.connect(self._system)
        worker.finished.connect(self._finished)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._thread.quit)
        worker.failed.connect(self._thread.quit)
        self._thread.start()

    def start(self, repair: bool, quiet: bool = False) -> None:
        """quiet: a background check (no touch test or camera, no update lookup) e.g. after sign-in."""
        if self._thread and self._thread.isRunning():
            return
        opts = self.options
        if quiet:
            opts = copy.copy(self.options)
            opts.touch_test = opts.camera_test = opts.check_updates = False
        if repair and self.options.include_disruptive:
            if QMessageBox.question(self, "Restart network and display?",
                                    "Network and display adapters may be restarted: your connection can drop "
                                    "and the screen can blink for a few seconds. Continue?") \
                    != QMessageBox.StandardButton.Yes:
                return
        self._busy(True, "Repairing…" if repair else "Scanning…")
        self.log.appendPlainText(f"--- {datetime.now():%H:%M:%S} {'scan and repair' if repair else 'scan'}")
        self._launch(Worker(opts, repair, demo=self.demo, baseline=self.baseline, history=self.history))

    def _busy(self, busy: bool, text: str = "") -> None:
        for w in (self.scan_btn, self.repair_btn, self.opts_btn, self.update_btn, self.quick_more,
                  *self.quick_btns.values()):
            w.setEnabled(not busy)
        self.export_btn.setEnabled(not busy and self.report is not None)
        self.progress.setVisible(busy)
        if text:
            self.status.setText(text)

    def _log(self, msg: str) -> None:
        self.log.appendPlainText(msg)
        self.status.setText(msg.removeprefix("[action] ")[:90])

    def _prompt(self, msg: str, seconds: int) -> None:
        self._countdown = seconds
        self._prompt_msg = msg
        self.banner_text.setText(f"👆  {msg} — {seconds} s")
        self.banner.show()
        self.timer.start()
        self.raise_()
        self.activateWindow()

    def _tick(self) -> None:
        self._countdown = max(0, self._countdown - 1)
        self.banner_text.setText(f"👆  {self._prompt_msg} — {self._countdown} s")
        if self._countdown == 0:
            self.timer.stop()

    def _prompt_done(self) -> None:
        self.timer.stop()
        self.banner.hide()

    def _system(self, info: SystemInfo) -> None:
        parts = [f"{info.manufacturer} {info.model}".strip(), info.chassis,
                 f"{info.os_name} {info.os_version}".strip(), info.cpu,
                 f"{info.ram_gb:g} GB RAM" if info.ram_gb else ""]
        self._sys_text = "  ·  ".join(p for p in parts if p and p != "Unknown")
        self._update_subtitle()
        if info.is_admin:
            self.chip.setObjectName("chip")
            self.chip.setText("Administrator")
        elif not info.can_repair:
            self.chip.setObjectName("chipWarn")
            self.chip.setText("Repair unavailable")
            self.repair_btn.setEnabled(False)
        else:
            self.chip.setObjectName("chip")
            self.chip.setText("Will ask for admin rights to repair")
        self.chip.style().unpolish(self.chip)  # re-apply the stylesheet for the new objectName
        self.chip.style().polish(self.chip)
        self.chip.show()
        for n in info.notes:
            self.log.appendPlainText(f"note: {n}")

    def _update_subtitle(self, suffix: str | None = None) -> None:
        if suffix is None:
            if self.verifying:
                suffix = "⟳ verifying…"
            elif self.report and self.report.system_changes:
                suffix = "Changed since last check"
            elif self.cached is not None and self.report is not None and not self.verifying and self.verify:
                suffix = "✓ verified"
            else:
                suffix = ""
        self.subtitle.setText(self._sys_text + (f"   ·   {suffix}" if suffix else ""))
        if self.report and self.report.system_changes:
            self.subtitle.setToolTip("\n".join(self.report.system_changes))

    def _show_cached(self, cached: Report) -> None:
        """Show the last scan straight away; every device is marked 'verifying' until the new scan ends."""
        self.cached = cached
        self.verifying = True
        self.verify = {d.id: "pending" for d in cached.devices}
        s = cached.system
        parts = [f"{s.manufacturer} {s.model}".strip(), s.chassis, f"{s.os_name} {s.os_version}".strip(), s.cpu,
                 f"{s.ram_gb:g} GB RAM" if s.ram_gb else ""]
        self._sys_text = "  ·  ".join(p for p in parts if p and p != "Unknown")
        self._display(cached)
        when = (cached.finished_at or "")[:16].replace("T", " ")
        self.status.setText(f"Showing the last check ({when}) - verifying…")
        self._update_subtitle()

    def _finished(self, report: Report | None) -> None:
        self._busy(False)
        if report is None:
            if self.autoscan:
                quiet = self.autoscan == "quiet"
                self.autoscan = False
                QTimer.singleShot(300, lambda: self.start(repair=False, quiet=quiet))
            return
        fresh_scan = report is not self.report
        if fresh_scan and self.cached is not None:
            self.verify = cache.compare(self.cached, report)
            self._removed = cache.removed(self.cached, report)
        elif fresh_scan:
            self.verify = {}
            self._removed = []
        self.verifying = False
        cache.save(report, self.cache_path)
        self.cached = report
        self._display(report)
        self._update_subtitle()
        bad = len(report.problems)
        self.status.setText(f"{bad} item(s) need attention." if bad else "Everything is working.")
        if report.notice:
            ok = any(w in report.notice for w in ("works", "Done", "working"))
            self._show_notice(report.notice, ok=ok)
            if self.tray is not None and not self.isVisible():
                self.tray.showMessage("Peripherals Doctor", report.notice,
                                      QSystemTrayIcon.MessageIcon.Information, 8000)
            report.notice = ""
        else:
            self._offer_power_fix(report)
        if getattr(self, "_camera_retest", False):
            self._camera_retest = False
            QTimer.singleShot(400, self.open_camera_test)
            return
        if self._quick_queue:
            nxt = self._quick_queue.pop(0)
            QTimer.singleShot(500, lambda: self.run_quick(nxt, quiet=True))
            return
        QTimer.singleShot(200, lambda: self._after_run(report))

    def _display(self, report: Report) -> None:
        self.report = report
        self.export_btn.setEnabled(True)
        c = report.counts()
        self.t_total.set(len(report.devices))
        self.t_ok.set(c["ok"])
        self.t_warn.set(c["warning"] + c["degraded"])
        self.t_bad.set(c["failed"] + c["missing"])
        n_upd = len(report.updates)
        self.t_upd.set(n_upd if self.options.check_updates or n_upd else "–")
        backend = MainWindow.backend_for(self.demo)
        self.update_btn.setVisible(bool(n_upd) and backend.supports_updates)
        self.update_btn.setText(f"Install driver updates ({n_upd})")
        present = {d.category for d in report.devices if d.present or d.health.is_problem}
        for cat, b in self.quick_btns.items():
            b.setVisible(cat in present)
        self._present = present
        self._update_tray_menu()
        touch = self._opt_actions.get("touch_test")
        if touch is not None:  # most laptops have no fingerprint reader
            touch.setVisible(Category.FINGERPRINT in present)
        current = self.tree.currentItem()
        dev_id = current.data(0, Qt.ItemDataRole.UserRole) if current else None
        self._fill_tree(report)
        self._select(dev_id)
        if not dev_id:
            self._show_summary(report)

    def _after_run(self, report: Report) -> None:
        """Resume bookkeeping, then offer a restart if something needs one."""
        if self.resume_state and not self.verifying:
            ids = self.resume_state.get("device_ids") or []
            by_id = {d.id: d for d in report.devices}
            done = [i for i in ids if i in by_id and "reboot" not in by_id[i].kinds()]
            resume.clear_state()
            self.resume_state = None
            QMessageBox.information(self, "Back after the restart",
                                    f"Checked again after the restart: {len(done)} of {len(ids)} device(s) "
                                    "finished their update or restart correctly. Details are in the list.")
        pending = [(d, f) for d in report.devices for f in d.findings if f.kind == "reboot"]
        new = [(d, f) for d, f in pending if d.id not in self._restart_asked]
        if not new:
            return
        self._restart_asked.update(d.id for d, _ in pending)
        reasons = [f"{d.name}: {f.message}" for d, f in pending]
        if not self.demo:
            resume.save_state(sorted({d.id for d, _ in pending}), reasons)
            if "--tray" not in (resume.startup_args() or []) and not resume.register_startup():
                self.log.appendPlainText("Could not add Peripherals Doctor to Startup apps.")
        dlg = RestartDialog(reasons, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            if self.demo:
                QMessageBox.information(self, "Demo", "Demo mode: the computer is not restarted.")
                return
            ok, msg = resume.restart_computer()
            if ok:
                self.status.setText("Restarting in 15 seconds…")
            else:
                QMessageBox.warning(self, "Restart", f"Windows did not accept the restart request: {msg}\n"
                                    "Restart from the Start menu - Peripherals Doctor will still carry on afterwards.")

    def _failed(self, tb: str) -> None:
        self._busy(False, "Something went wrong.")
        self._prompt_done()
        self.log.appendPlainText(tb)
        self.log_toggle.setChecked(True)
        QMessageBox.critical(self, "Peripherals Doctor", "The scan failed. Details are in the log.")

    # ---------------------------------------------------------------- views
    def _fill_tree(self, report: Report) -> None:
        self.tree.clear()
        label, match = FILTERS[self.filter_key]
        shown = 0
        for order, cat in enumerate(Category):
            devs = [d for d in report.devices if d.category == cat and match(d)]
            if not devs:
                continue
            shown += len(devs)
            worst = max((d.health for d in devs), key=lambda h: h.rank)
            top = SortItem([f"{cat.label}  ({len(devs)})", worst.label if worst.is_problem else "", ""])
            top.setIcon(0, dot(status_color(worst)))
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            states = {self.verify.get(d.id, "") for d in devs}
            check = "pending" if "pending" in states else "changed" if states & {"changed", "new"} else \
                "same" if states == {"same"} else ""
            for col, key in ((0, cat.label.lower()), (1, -worst.rank), (2, ""), (3, CHECK_ORDER[check])):
                top.setData(col, SORT_ROLE, key)
            top.setData(0, Qt.ItemDataRole.UserRole + 2, order)
            self.tree.addTopLevelItem(top)
            for d in sorted(devs, key=lambda x: (-x.health.rank, x.name.lower())):
                it = SortItem([d.name, d.verdict or d.health.label, d.where])
                it.setIcon(0, dot(status_color(d.health), 10))
                it.setForeground(1, QColor(status_color(d.health)))
                it.setData(0, Qt.ItemDataRole.UserRole, d.id)
                it.setToolTip(0, d.name)
                state = self.verify.get(d.id, "")
                for col, key in ((0, d.name.lower()), (1, -d.health.rank), (2, d.where.lower()),
                                 (3, CHECK_ORDER.get(state, 4))):
                    it.setData(col, SORT_ROLE, key)
                mark = {"pending": "Verifying…", "same": "✓", "changed": "Changed", "new": "New"}.get(state, "")
                it.setText(3, mark)
                if state == "pending":
                    it.setForeground(3, QColor(color("muted")))
                elif state == "same":
                    it.setForeground(3, QColor(status_color(Health.OK)))
                elif state:
                    it.setForeground(3, QColor(color("accent")))
                    it.setToolTip(3, "\n".join(d.changes))
                top.addChild(it)
            top.setText(3, {"pending": "Verifying…", "changed": "Changed", "same": "✓"}.get(check, ""))
            top.setForeground(3, QColor(color("muted") if check == "pending" else color("accent")
                                        if check == "changed" else status_color(Health.OK)))
            top.setExpanded(self.filter_key != "all" or worst.is_problem
                            or any(d.verdict or d.changes for d in devs))
        if self.sort_col is not None:
            self.tree.sortItems(self.sort_col, self.sort_order)
        if self.filter_key == "all":
            self.filter_bar.hide()
        else:
            self.filter_bar.setText(f"Showing only <b>{escape(label)}</b> ({shown}) · "
                                    f"<a href='all' style='color:{color('accent')}'>Show all devices</a>")
            self.filter_bar.show()
        for key, tile in self.tiles.items():
            tile.set_active(key == self.filter_key and key != "all")

    def set_filter(self, key: str) -> None:
        self.filter_key = "all" if key == self.filter_key else key
        if self.report is not None:
            self._fill_tree(self.report)
            self._show_summary(self.report)

    def sort_by(self, col: int) -> None:
        if self.sort_col == col:
            if self.sort_order == Qt.SortOrder.DescendingOrder:  # third click: back to the normal order
                self.sort_col = None
                self.tree.header().setSortIndicatorShown(False)
                if self.report is not None:
                    self._fill_tree(self.report)
                return
            self.sort_order = Qt.SortOrder.DescendingOrder
        else:
            self.sort_col, self.sort_order = col, Qt.SortOrder.AscendingOrder
        self.tree.header().setSortIndicatorShown(True)
        self.tree.header().setSortIndicator(col, self.sort_order)
        self.tree.sortItems(col, self.sort_order)

    def _device(self, dev_id: str) -> Device | None:
        if not self.report:
            return None
        return next((d for d in self.report.devices if d.id == dev_id), None)

    def _show_item(self, item: QTreeWidgetItem | None, _prev=None) -> None:
        if item is None:
            return
        dev_id = item.data(0, Qt.ItemDataRole.UserRole)
        d = self._device(dev_id) if dev_id else None
        if d is None:
            if self.report:
                self._show_summary(self.report)
            return
        e = escape
        hcolor = status_color(d.health)
        state = self.verify.get(d.id, "")
        check = {"pending": (color("muted"), "⟳ Verifying against this computer…"),
                 "same": (status_color(Health.OK), "✓ Verified - unchanged since the last check"),
                 "changed": (color("accent"), "✓ Verified - changed since the last check"),
                 "new": (color("accent"), "✓ Verified - new since the last check")}.get(state)
        html = [f"<h2 style='margin:0'>{e(d.name)}</h2>",
                f"<p style='color:{color('muted')};margin-top:2px'>{e(d.category.label)} · {e(d.where)}</p>"]
        if check:
            html.append(f"<p style='color:{check[0]};margin:2px 0'>{e(check[1])}</p>")
        html.append(f"<p><b style='color:{hcolor}'>{e(d.verdict or d.health.label)}</b></p>")
        if d.changes:
            html.append("<h4>Changed since the last check</h4><ul>" + "".join(f"<li>{e(c)}</li>" for c in d.changes)
                        + "</ul>")
        if d.cause:
            html.append(f"<p><b>Why:</b> {e(d.cause)}</p>")
        if d.recommendation:
            html.append(f"<p><b>What to do:</b> {e(d.recommendation)}</p>")
        if d.findings:
            html.append("<h4>Findings</h4><ul>" + "".join(
                f"<li><span style='color:{status_color(f.severity)}'>{e(f.severity.label)}</span> — {e(f.message)}</li>"
                for f in d.findings) + "</ul>")
        if d.updates:
            html.append("<h4>Updates available</h4><ul>" + "".join(
                f"<li>{e(u.get('title', ''))}" + (f" ({e(u['date'])})" if u.get("date") else "")
                + f" <span style='color:{color('muted')}'>- {e(u.get('source', ''))}</span></li>" for u in d.updates)
                + "</ul>")
        if d.repair_actions:
            html.append("<h4>Repair steps</h4><ul>" + "".join(f"<li>{e(a)}</li>" for a in d.repair_actions)
                        + "</ul>")
        rows = list(d.metrics.items()) + [(k, v) for k, v in (
            ("Driver", d.driver), ("Driver version", d.driver_version), ("Vendor", d.vendor),
            ("Bus", d.bus), ("Class", d.platform_class), ("Device ID", d.id)) if v]
        if rows:
            muted = color("muted")
            html.append("<h4>Details</h4><table cellpadding='3'>" + "".join(
                f"<tr><td style='color:{muted}'>{e(k)}</td><td>{e(str(v))}</td></tr>" for k, v in rows) + "</table>")
        self.details.setHtml("".join(html))

    def _show_summary(self, report: Report) -> None:
        e = escape
        probs = report.problems
        head = []
        if self.verifying:
            head.append(f"<p style='color:{color('muted')}'>⟳ Showing the last check - verifying this computer…</p>")
        if report.system_changes:
            head.append("<h4>This computer changed since the last check</h4><ul>"
                        + "".join(f"<li>{e(c)}</li>" for c in report.system_changes) + "</ul>")
        gone = getattr(self, "_removed", [])
        if gone and not self.verifying:
            head.append("<h4>No longer present</h4><ul>" + "".join(f"<li>{e(n)}</li>" for n in gone) + "</ul>")
        if not probs and not report.updates:
            ok = status_color(Health.OK)
            self.details.setHtml("".join(head) + f"<h2 style='color:{ok}'>Everything is working</h2>"
                                 "<p>All detected peripherals passed their checks.</p>")
            return
            self.details.setHtml(f"<h2 style='color:{status_color(Health.OK)}'>Everything is working</h2>"
                                 "<p>All detected peripherals passed their checks.</p>")
            return
        html = head + ["<h2 style='margin-top:0'>What needs attention</h2>"]
        for d in probs:
            html.append(f"<p><b style='color:{status_color(d.health)}'>{e(d.verdict or d.health.label)}</b> — "
                        f"{e(d.name)}<br><span style='color:{color('muted')}'>{e(d.where)}</span></p>")
        if report.updates:
            html.append(f"<p><i>{len(report.updates)} driver update(s) available - click "
                        "<b>Install driver updates</b>.</i></p>")
        if not report.repaired and not self.verifying:
            html.append("<p><i>Click <b>Scan and repair</b> to restart failing devices and test them again.</i></p>")
        self.details.setHtml("".join(html))

    def _welcome(self) -> None:
        self.details.setHtml(
            "<h2 style='margin-top:0'>Check your peripherals</h2>"
            "<p><b>Scan</b> finds the peripherals this computer actually has and tests them - Wi-Fi, Bluetooth, "
            "audio, camera, touchpad, USB ports, battery, drives, and the fingerprint reader if there is one - and "
            "checks for newer drivers. Nothing is changed.</p>"
            "<p><b>Scan and repair</b> also restarts anything that is stuck — without rebooting — and tests it "
            "again. If it still fails, you get a diagnosis: driver problem, switched off, or a likely hardware "
            "fault, and where it is.</p>"
            "<p><b>Right-click</b> any device to scan or repair just that one, install its driver update, or "
            "open its <b>Properties</b>.</p>"
            "<p>Click a number above (Working, Warnings…) to show only those devices, and a column title to "
            "sort.</p>"
            f"<p style='color:{color('muted')}'>If there is a fingerprint reader you may be asked to touch it. "
            "The camera is never switched on unless you click <b>Camera</b> and agree. Nothing is recorded or "
            "sent anywhere.</p>")

    def set_theme(self, mode: str, save: bool = True) -> None:
        self.theme_mode = mode
        if save:
            theme.save_mode(mode)
        theme.apply(QApplication.instance(), mode)
        self.refresh_theme()

    def refresh_theme(self) -> None:
        """Re-draw everything that carries its own colours."""
        self.details.document().setDefaultStyleSheet(theme.html_css())
        for t in (self.t_total, self.t_ok, self.t_warn, self.t_bad, self.t_upd):
            t.recolor()
        self.chip.style().unpolish(self.chip)
        self.chip.style().polish(self.chip)
        if self.report:
            current = self.tree.currentItem()
            dev_id = current.data(0, Qt.ItemDataRole.UserRole) if current else None
            self._fill_tree(self.report)
            self._select(dev_id)
            if not dev_id:
                self._show_summary(self.report)
        else:
            self._welcome()

    def _select(self, dev_id: str | None) -> None:
        if not dev_id:
            return
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                if top.child(j).data(0, Qt.ItemDataRole.UserRole) == dev_id:
                    self.tree.setCurrentItem(top.child(j))
                    return

    def _system_theme_changed(self, *_args) -> None:
        if self.theme_mode == "system":
            self.set_theme("system", save=False)

    # ---------------------------------------------------------------- per-device actions
    def _item_ids(self, item: QTreeWidgetItem) -> list[str]:
        dev_id = item.data(0, Qt.ItemDataRole.UserRole)
        if dev_id:
            return [dev_id]
        return [item.child(i).data(0, Qt.ItemDataRole.UserRole) for i in range(item.childCount())]

    def _context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if item is None or not self.report or self.verifying and not self.report.devices:
            return
        ids = [i for i in self._item_ids(item) if i]
        devices = [d for d in (self._device(i) for i in ids) if d is not None]
        if not devices:
            return
        busy = bool(self._thread and self._thread.isRunning())
        single = devices[0] if len(devices) == 1 and item.data(0, Qt.ItemDataRole.UserRole) else None
        what = "this device" if single else f"all {len(devices)} in {devices[0].category.label}"
        menu = QMenu(self)
        a_scan = menu.addAction(f"Scan {what}")
        a_repair = menu.addAction(f"Repair {what}")
        can_repair = any(d.present and d.restartable and d.category not in READ_ONLY_CATEGORIES for d in devices)
        a_repair.setEnabled(can_repair and not busy)
        if not can_repair:
            a_repair.setText(f"Repair {what} (checked only, never restarted)")
        a_scan.setEnabled(not busy)
        a_update = None
        ups = [u["id"] for d in devices for u in d.updates]
        if ups and MainWindow.backend_for(self.demo).supports_updates:
            a_update = menu.addAction(f"Install driver update ({len(ups)})")
            a_update.setEnabled(not busy)
        a_power = a_power_back = None
        risky = [d for d in devices if d.present and d.extra.get("power_saving")]
        backend = MainWindow.backend_for(self.demo)
        if risky and backend.supports_power_saving:
            a_power = menu.addAction("Stop Windows switching it off to save power" if single else
                                     f"Stop Windows switching these off to save power ({len(risky)})")
            a_power.setEnabled(not busy)
        elif single and single.extra.get("power_saving") is False and backend.supports_power_saving:
            a_power_back = menu.addAction("Let Windows switch it off to save power again")
            a_power_back.setEnabled(not busy)
        a_cam = None
        if any(d.category == Category.CAMERA and d.present for d in devices):
            a_cam = menu.addAction("Test the camera (turns it on for 3 seconds)…")
            a_cam.setEnabled(not busy)
        menu.addSeparator()
        a_props = menu.addAction("Properties…") if single else None
        a_devmgr = None
        if single and can_open_in_device_manager(single):
            a_devmgr = menu.addAction("Open in Device Manager")
        a_copy = menu.addAction("Copy device ID") if single else None
        chosen = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == a_scan:
            self.run_subset(ids, repair=False)
        elif chosen == a_repair:
            self.run_subset(ids, repair=True)
        elif chosen == a_update:
            self._install_ids(ups)
        elif chosen == a_cam:
            self.open_camera_test()
        elif chosen == a_power:
            self.prevent_power([d.id for d in risky])
        elif chosen == a_power_back and single:
            self.prevent_power([single.id], allow=True)
        elif chosen == a_props and single:
            self._open_properties(item)
        elif chosen == a_devmgr and single:
            open_in_device_manager(single)
        elif chosen == a_copy and single:
            QApplication.clipboard().setText(single.id)
            self.status.setText("Device ID copied.")

    def _open_properties(self, item: QTreeWidgetItem) -> None:
        dev_id = item.data(0, Qt.ItemDataRole.UserRole)
        d = self._device(dev_id) if dev_id else None
        if d is not None:
            PropertiesDialog(d, self.verify.get(d.id, ""), self).exec()

    def run_subset(self, ids: list[str], repair: bool) -> None:
        if not self.report or (self._thread and self._thread.isRunning()):
            return
        devs = [d for d in (self._device(i) for i in ids) if d is not None]
        if repair and any(d.category in DISRUPTIVE_CATEGORIES for d in devs):
            if QMessageBox.question(self, "Restart this adapter?",
                                    "Restarting a network or display adapter drops the connection or blinks the "
                                    "screen for a few seconds. Continue?") != QMessageBox.StandardButton.Yes:
                return
        names = devs[0].name if len(devs) == 1 else f"{len(devs)} devices"
        self._busy(True, f"{'Repairing' if repair else 'Scanning'} {names}…")
        self.log.appendPlainText(f"--- {datetime.now():%H:%M:%S} {'repair' if repair else 'scan'}: {names}")
        self._launch(Worker(self.options, repair, demo=self.demo, baseline=self.baseline,
                            subset=(self.report, ids), history=self.history))

    def _install_ids(self, ids: list[str]) -> None:
        if not self.report or (self._thread and self._thread.isRunning()):
            return
        chosen = [(d, u) for d, u in self.report.updates if u.get("id") in ids]
        dlg = UpdatesDialog(chosen, self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selected_ids():
            return
        self._busy(True, "Installing driver updates…")
        self._launch(Worker(self.options, False, demo=self.demo, baseline=self.baseline,
                            install=(self.report, dlg.selected_ids()), history=self.history))

    # ---------------------------------------------------------------- one-click fixes
    def run_quick(self, cat: Category, full: bool = False, quiet: bool = False) -> None:
        """Fix everything of one kind. quiet: started by the after-sleep check, so no touch test."""
        if self._thread and self._thread.isRunning():
            if cat not in self._quick_queue:
                self._quick_queue.append(cat)
            return
        report = self.report or self.cached
        if report is None:
            self.status.setText("Wait for the first check to finish, then try again.")
            return
        label = dict(QUICK_FIXES).get(cat, cat.label)
        if full and QMessageBox.question(
                self, "Reset network settings?",
                "This clears the DNS cache, gets a new IP address and resets Winsock and TCP/IP to their defaults. "
                "VPN and proxy settings made by other apps may need setting up again, and the computer must be "
                "restarted to finish. Continue?") != QMessageBox.StandardButton.Yes:
            return
        opts = self.options
        if quiet:
            opts = copy.copy(self.options)
            opts.touch_test = opts.camera_test = False
        self._dismiss_notice()
        self._busy(True, f"Fixing {label.lower()}…")
        self.log.appendPlainText(f"--- {datetime.now():%H:%M:%S} quick fix: {label}"
                                 + (" (full reset)" if full else ""))
        self._launch(Worker(opts, True, demo=self.demo, baseline=self.baseline, history=self.history,
                            job=lambda doc, ctx: doc.quick_fix(report, cat, ctx, full_network_reset=full)))

    def open_camera_test(self) -> None:
        """Ask, switch the camera on for a few seconds with a preview, switch it off, record the result."""
        try:
            from .camera import CameraTestDialog
            CameraTestDialog.check_available()
        except (ImportError, OSError) as exc:
            QMessageBox.information(self, "Camera test", "The camera test can't run on this computer because a "
                                    f"system library is missing:\n\n{exc}")
            return
        if self._thread and self._thread.isRunning():
            self.status.setText("Wait for the current check to finish, then test the camera.")
            return
        has_camera = any(d.category == Category.CAMERA and d.present for d in (self.report.devices
                                                                                 if self.report else []))
        dlg = CameraTestDialog(self, can_restart=has_camera)
        dlg.finished_test.connect(self._camera_result)
        dlg.restart_requested.connect(self._restart_camera_then_test)
        dlg.exec()

    def _camera_result(self, result) -> None:
        from ..diagnosis import diagnose
        self.history.add("Camera test", result.camera or "Camera", result.message.split(".")[0], ok=result.ok)
        self.log.appendPlainText(f"--- {datetime.now():%H:%M:%S} camera test: {result.outcome} "
                                 f"({result.frames} frames)")
        if not self.report or result.outcome in ("blocked", "denied"):
            return
        cams = [d for d in self.report.devices if d.category == Category.CAMERA and d.present]
        name = (result.camera or "").lower()
        hits = [d for d in cams if name and (name in d.name.lower() or d.name.lower() in name)] or \
            (cams if len(cams) == 1 else [])
        for d in hits:
            d.findings = [f for f in d.findings if f.source != "picture"]
            d.metrics["Picture test"] = {"ok": "Gives a clear picture", "black": "Picture is completely black",
                                         "no-picture": "No picture", "error": "Could not start",
                                         "none": "Not visible to the system"}.get(result.outcome, result.outcome)
            if result.outcome == "black":
                d.add("picture", Health.FAILED, "The camera switches on but the picture is completely black",
                      "no-response")
            elif result.outcome in ("no-picture", "error"):
                d.add("picture", Health.FAILED, "The camera does not send a picture", "driver")
            diagnose(d, repaired=False, targeted=False)
        if hits:
            self._display(self.report)

    def _restart_camera_then_test(self) -> None:
        self._camera_retest = True
        self.run_quick(Category.CAMERA, quiet=True)

    def prevent_power(self, ids: list[str], allow: bool = False) -> None:
        if not self.report or (self._thread and self._thread.isRunning()) or not ids:
            return
        self._dismiss_notice()
        self._busy(True, "Changing power settings…")
        report = self.report
        self._launch(Worker(self.options, False, demo=self.demo, baseline=self.baseline, history=self.history,
                            job=lambda doc, ctx: (doc.set_power_saving(report, ids, allow, ctx), report)[1]))

    def prevent_power_all(self) -> None:
        risky = self.report.power_risks if self.report else []
        if not risky:
            QMessageBox.information(self, "Power saving",
                                    "None of your fingerprint, Wi-Fi or Bluetooth devices can be switched off by "
                                    "Windows to save power. Nothing to change.")
            return
        self.prevent_power([d.id for d in risky])

    def _offer_power_fix(self, report: Report) -> None:
        risky = report.power_risks
        if not risky or self._power_notice_dismissed or not MainWindow.backend_for(self.demo).supports_power_saving:
            return
        friendly = {Category.FINGERPRINT: "fingerprint reader", Category.NETWORK: "network adapter",
                    Category.BLUETOOTH: "Bluetooth"}
        kinds = list(dict.fromkeys(friendly.get(d.category, d.category.label.lower()) for d in risky))
        names = kinds[0] if len(kinds) == 1 else ", ".join(kinds[:-1]) + " and " + kinds[-1]
        self._show_notice(f"Windows is allowed to switch off your {names} to save power - the most common "
                          "reason they stop working after sleep.", ok=False, action="Stop Windows switching them off",
                          callback=lambda: self.prevent_power([d.id for d in risky]))

    def _show_notice(self, text: str, ok: bool, action: str = "", callback=None) -> None:
        self.notice.setObjectName("noticeOk" if ok else "notice")
        self.notice_text.setObjectName("noticeOkText" if ok else "noticeText")
        for w in (self.notice, self.notice_text):
            w.style().unpolish(w)
            w.style().polish(w)
        self.notice_text.setText(text)
        self._notice_cb = callback
        self.notice_btn.setText(action)
        self.notice_btn.setVisible(bool(action and callback))
        self.notice.show()

    def _notice_action(self) -> None:
        cb = self._notice_cb
        self._dismiss_notice()
        if cb is not None:
            cb()

    def _dismiss_notice(self) -> None:
        if self.notice.isVisible() and self._notice_cb is not None and "switch off" in self.notice_text.text():
            self._power_notice_dismissed = True
        self.notice.hide()
        self._notice_cb = None

    # ---------------------------------------------------------------- tray + after sleep
    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray.setToolTip("Peripherals Doctor")
        m = QMenu(self)
        m.addAction("Open Peripherals Doctor", self.show_window)
        m.addSeparator()
        self._tray_fixes = {}
        for cat, label in QUICK_FIXES:
            a = m.addAction(f"Fix {label.lower()}" if cat != Category.CAMERA else "Test the camera…",
                            lambda c=cat: (self.show_window(), self.open_camera_test() if c == Category.CAMERA
                                           else self.run_quick(c)))
            a.setVisible(False)
            self._tray_fixes[cat] = a
        m.addSeparator()
        m.addAction(self.act_watch)
        m.addAction(self.act_startup)
        m.addSeparator()
        m.addAction("Quit", self.quit_app)
        self._tray_menu = m
        self.tray.setContextMenu(m)
        self.tray.activated.connect(self._tray_activated)
        self.tray.messageClicked.connect(self._message_clicked)
        self.tray.show()

    def _update_tray_menu(self) -> None:
        for cat, a in getattr(self, "_tray_fixes", {}).items():
            a.setVisible(cat in getattr(self, "_present", set()))

    def _tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            if self.isVisible() and not self.isMinimized():
                self.hide()
            else:
                self.show_window()

    def show_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def handle_message(self, msg: dict) -> None:
        """Another launch of the app asked us to come to the front."""
        if msg.get("action") == "show":
            self.show_window()
        elif msg.get("action") == "quit":
            self.quit_app()

    def quit_app(self) -> None:
        self._quitting = True
        self.close()
        QApplication.instance().quit()

    def set_start_with_os(self, on: bool) -> None:
        settings.set("start_with_os", on)
        if self.demo:
            return
        if on:
            if not resume.register_startup(["--tray"]):
                QMessageBox.warning(self, "Start with " + OS_NAME, "Could not add Peripherals Doctor to Startup apps.")
        elif resume.load_state() is None:
            resume.unregister_startup()

    def show_history(self) -> None:
        HistoryDialog(self.history, self).exec()

    def _wake_tick(self) -> None:
        now = time.time()
        gap, self._last_tick = now - self._last_tick, now
        if gap > self.wake_timer.interval() / 1000 + WAKE_GAP and settings.get("watch_wake"):
            self.log.appendPlainText(f"--- {datetime.now():%H:%M:%S} the computer woke up; checking in 20 s")
            QTimer.singleShot(20000, self.check_after_wake)

    def check_after_wake(self) -> None:
        report = self.report or self.cached
        if report is None or (self._thread and self._thread.isRunning()):
            return
        backend = MainWindow.backend_for(self.demo)

        def work() -> None:
            try:
                cats = Doctor(backend, self.baseline).wake_check(report, RunContext(self.options))
            except Exception:  # noqa: BLE001 - a failed background check must never crash the app
                cats = []
            self.wake_result.emit(cats)
        threading.Thread(target=work, daemon=True, name="wake-check").start()

    def _on_wake_result(self, cats: list) -> None:
        if not cats:
            self.log.appendPlainText("After sleep: the fingerprint reader and internet are working.")
            return
        friendly = {Category.FINGERPRINT: "fingerprint reader", Category.NETWORK: "internet connection"}
        labels = [friendly.get(c, c.label.lower()) for c in cats]
        what = " and ".join(labels)
        self.history.add("After sleep", what, "Stopped working after the computer woke up", ok=False)
        if settings.get("auto_fix_after_wake"):
            self._quick_queue = list(cats[1:])
            self.run_quick(cats[0], quiet=True)
            return
        self._pending_wake = list(cats)
        text = f"Your {what} stopped working after sleep."
        self._show_notice(text, ok=False, action="Fix now", callback=self._fix_pending_wake)
        if self.tray is not None:
            self.tray.showMessage("Peripherals Doctor", text + " Click here to fix it.",
                                  QSystemTrayIcon.MessageIcon.Warning, 15000)

    def _message_clicked(self) -> None:
        self.show_window()
        if self._pending_wake:
            self._dismiss_notice()
            self._fix_pending_wake()

    def _fix_pending_wake(self) -> None:
        cats, self._pending_wake = self._pending_wake, []
        if cats:
            self._quick_queue = list(cats[1:])
            self.run_quick(cats[0])

    def install_updates(self) -> None:
        if not self.report or not self.report.updates or (self._thread and self._thread.isRunning()):
            return
        dlg = UpdatesDialog(self.report.updates, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        ids = dlg.selected_ids()
        if not ids:
            return
        self._busy(True, "Installing driver updates…")
        self._launch(Worker(self.options, False, demo=self.demo, baseline=self.baseline, install=(self.report, ids)))

    # ---------------------------------------------------------------- misc
    def export(self, kind: str) -> None:
        if not self.report:
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        default = str(Path.home() / f"peripherals-report-{stamp}.{kind}")
        flt = "HTML report (*.html)" if kind == "html" else "JSON (*.json)"
        path, _ = QFileDialog.getSaveFileName(self, "Save report", default, flt)
        if path:
            save(self.report, path)
            self.status.setText(f"Saved {Path(path).name}")

    def reset_baseline(self) -> None:
        self.baseline.reset()
        self.status.setText("Forgot the remembered built-in devices.")

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if not self._quitting and self.tray is not None and settings.get("tray"):
            event.ignore()
            self.hide()
            if not settings.get("tray_hint_shown"):
                settings.set("tray_hint_shown", True)
                self.tray.showMessage("Peripherals Doctor is still running",
                                      "It keeps an eye on your fingerprint reader and internet after sleep. "
                                      "Right-click the tray icon to quit.",
                                      QSystemTrayIcon.MessageIcon.Information, 8000)
            return
        self.wake_timer.stop()
        if self.tray is not None:
            self.tray.hide()
        if self._thread and self._thread.isRunning():
            self._thread.quit()
            self._thread.wait(2000)
        super().closeEvent(event)


def run_gui(args=None) -> int:
    from ..cli import options_from
    from .single_instance import SingleInstance
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Peripherals Doctor")
    demo = bool(getattr(args, "demo", False))
    instance = SingleInstance("demo" if demo else "")
    if getattr(args, "quit", False):
        instance.acquire({"action": "quit"})  # ask a running copy to close (used by the installer)
        instance.release()
        return 0
    if not instance.acquire({"action": "show"}):
        return 0  # the copy that is already running comes to the front instead
    app.setQuitOnLastWindowClosed(False)  # the tray keeps the helper alive; quit_app() ends it
    mode = getattr(args, "theme", None) or theme.load_mode()
    theme.apply(app, mode)
    opts = options_from(args) if args is not None else Options()
    app.setWindowIcon(app_icon())
    state = None
    if not demo:
        state = resume.load_state()
        if (state is not None or getattr(args, "resume", False)) and "--tray" not in (resume.startup_args() or []):
            resume.unregister_startup()  # run once after the restart, never again
    hidden = bool(getattr(args, "tray", False)) and state is None and QSystemTrayIcon.isSystemTrayAvailable()
    autoscan = (not getattr(args, "no_autoscan", False)) or state is not None
    win = MainWindow(opts, demo=demo, autoscan=("quiet" if hidden else autoscan),
                     theme_mode=mode, cache_path=(cache.cache_path().with_name("demo-scan.json") if demo else None),
                     resume_state=state)
    instance.message_received.connect(win.handle_message)
    if demo:
        win.setWindowTitle(win.windowTitle() + " - DEMO (simulated hardware)")
    if not hidden:
        win.show()
    if win.tray is None:
        app.setQuitOnLastWindowClosed(True)
    code = app.exec()
    instance.release()
    return code
