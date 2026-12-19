"""Dialogs: choosing driver updates, and confirming a restart."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout,
)

from ..models import Device
from .theme import color


def split_title(title: str) -> tuple[str, str]:
    """Windows Update titles look like 'Intel - Other hardware - <model> - 10.1.2'.
    Returns (provider, version) for a compact display."""
    parts = [p.strip() for p in title.split(" - ") if p.strip()]
    if len(parts) >= 3:
        return parts[0], parts[-1]
    return "", title


def fit_to_screen(dialog: QDialog, width: int, height: int, share: float = 0.8) -> None:
    screen = dialog.screen() or QGuiApplication.primaryScreen()
    avail = screen.availableGeometry() if screen else None
    if avail is None:
        dialog.resize(width, height)
        return
    dialog.resize(min(width, int(avail.width() * share)), min(height, int(avail.height() * share)))


class UpdatesDialog(QDialog):
    """Lets the user pick which driver/firmware updates to install."""

    def __init__(self, updates: list[tuple[Device, dict[str, str]]], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Install driver updates")
        self.setModal(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        head = QLabel(f"<b style='font-size:15px'>{len(updates)} update(s) available</b><br>"
                      f"<span style='color:{color('muted')}'>Choose what to install. Firmware (BIOS) updates are "
                      "left unticked - install them only when the charger is plugged in.</span>")
        head.setWordWrap(True)
        lay.addWidget(head)

        self.all_box = QCheckBox("Select all")
        lay.addWidget(self.all_box)

        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setHeaderLabels(["Device", "Update", "Released", "Notes"])
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setMinimumSize(640, 380)
        for dev, u in updates:
            provider, version = split_title(u.get("title", ""))
            notes = []
            firmware = u.get("kind") == "firmware"
            if firmware:
                notes.append("Firmware")
            if u.get("reboot"):
                notes.append("Needs restart")
            it = QTreeWidgetItem([dev.name, f"{provider} {version}".strip(), u.get("date", ""), ", ".join(notes)])
            it.setData(0, Qt.ItemDataRole.UserRole, u.get("id", ""))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(0, Qt.CheckState.Unchecked if firmware else Qt.CheckState.Checked)
            tip = f"{dev.name}\n{u.get('title', '')}\nSource: {u.get('source', '')}"
            for c in range(4):
                it.setToolTip(c, tip)
            if notes:
                it.setForeground(3, Qt.GlobalColor.darkYellow)
            self.tree.addTopLevelItem(it)
        lay.addWidget(self.tree, 1)

        self.note = QLabel()
        self.note.setWordWrap(True)
        lay.addWidget(self.note)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton("Install", objectName="primary")
        self.ok.clicked.connect(self.accept)
        self.ok.setDefault(True)
        buttons.addWidget(cancel)
        buttons.addWidget(self.ok)
        lay.addLayout(buttons)

        self.tree.itemChanged.connect(lambda *_: self._refresh())
        self.all_box.clicked.connect(self._toggle_all)
        self._refresh()
        fit_to_screen(self, 980, 560)

    def _items(self) -> list[QTreeWidgetItem]:
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def _toggle_all(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.tree.blockSignals(True)
        for it in self._items():
            it.setCheckState(0, state)
        self.tree.blockSignals(False)
        self._refresh()

    def _refresh(self) -> None:
        chosen = [it for it in self._items() if it.checkState(0) == Qt.CheckState.Checked]
        self.all_box.blockSignals(True)
        self.all_box.setChecked(len(chosen) == self.tree.topLevelItemCount())
        self.all_box.blockSignals(False)
        self.ok.setText(f"Install {len(chosen)} update(s)" if chosen else "Install")
        self.ok.setEnabled(bool(chosen))
        restart = any("restart" in it.text(3).lower() for it in chosen)
        firmware = any("firmware" in it.text(3).lower() for it in chosen)
        parts = ["Administrator permission is needed. A device may disconnect for a moment."]
        if restart:
            parts.append("<b>Some of these need a restart</b> - you will be asked before the computer restarts, "
                         "and Peripherals Doctor will carry on after it.")
        if firmware:
            parts.append(f"<span style='color:{color('warn_fg')}'><b>Firmware selected:</b> keep the charger "
                         "plugged in and do not turn the computer off while it installs.</span>")
        self.note.setText(" ".join(parts))

    def selected_ids(self) -> list[str]:
        return [it.data(0, Qt.ItemDataRole.UserRole) for it in self._items()
                if it.checkState(0) == Qt.CheckState.Checked]


class RestartDialog(QDialog):
    """Explains why a restart is needed and that the app resumes afterwards."""

    def __init__(self, reasons: list[str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Restart needed")
        self.setModal(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        items = "".join(f"<li>{escape(r)}</li>" for r in reasons[:8])
        more = f"<li>…and {len(reasons) - 8} more</li>" if len(reasons) > 8 else ""
        msg = QLabel(
            "<b style='font-size:15px'>Restart the computer to finish</b>"
            f"<ul>{items}{more}</ul>"
            "<p>Peripherals Doctor has added itself to <b>Startup apps</b>: after the restart - now or whenever "
            "you restart later - it opens, checks these devices again and removes itself from Startup.</p>"
            f"<p style='color:{color('warn_fg')}'><b>Save your work first</b> - open programs will be closed.</p>")
        msg.setWordWrap(True)
        msg.setTextFormat(Qt.TextFormat.RichText)
        msg.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(msg, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        later = QPushButton("Restart later")
        later.clicked.connect(self.reject)
        now = QPushButton("Restart now", objectName="primary")
        now.clicked.connect(self.accept)
        buttons.addWidget(later)
        buttons.addWidget(now)
        lay.addLayout(buttons)
        fit_to_screen(self, 560, 360)


class PropertiesDialog(QDialog):
    """Everything known about one device, in tabs, like Device Manager's Properties."""

    def __init__(self, device: Device, verify_state: str = "", parent=None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QTabWidget, QTableWidget, QTableWidgetItem, QTextBrowser

        from .theme import status_color
        self.device = device
        self.setWindowTitle(f"{device.name} - Properties")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        head = QLabel(f"<b style='font-size:15px'>{escape(device.name)}</b><br>"
                      f"<span style='color:{color('muted')}'>{escape(device.category.label)} · "
                      f"{escape(device.where)}</span>")
        head.setWordWrap(True)
        lay.addWidget(head)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        def table(rows: list[tuple[str, str]]) -> QTableWidget:
            t = QTableWidget(len(rows), 2)
            t.setHorizontalHeaderLabels(["Property", "Value"])
            t.verticalHeader().hide()
            t.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            t.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            t.setWordWrap(True)
            for r, (k, v) in enumerate(rows):
                t.setItem(r, 0, QTableWidgetItem(k))
                t.setItem(r, 1, QTableWidgetItem(v))
            t.resizeRowsToContents()
            return t

        d = device
        side = {True: "Built-in", False: "External", None: "Unknown"}[d.internal]
        general = [("Status", d.verdict or d.health.label), ("Category", d.category.label), ("Location", d.location),
                   ("Built-in or external", side), ("Connected", "Yes" if d.present else "No"),
                   ("Bus", d.bus), ("Manufacturer", d.vendor),
                   ("Checked against the last scan", {"pending": "Verifying…", "same": "Unchanged", "changed":
                                                      "Changed", "new": "New"}.get(verify_state, ""))]
        tabs.addTab(table([(k, v) for k, v in general if v]), "General")

        driver = [("Driver / service", d.driver), ("Driver version", d.driver_version),
                  ("Driver date", d.metrics.get("Driver date", "")), ("Services", ", ".join(d.services))]
        driver += [(f"Update: {u.get('title', '')}", f"{u.get('date', '')} · {u.get('source', '')}")
                   for u in d.updates]
        tabs.addTab(table([(k, v) for k, v in driver if v] or [("Driver", "No driver information")]), "Driver")

        details = [(k, v) for k, v in d.metrics.items() if k != "Driver date"]
        tabs.addTab(table(details or [("Details", "No extra details for this device")]), "Details")

        diag = QTextBrowser()
        e = escape
        parts = [f"<p><b style='color:{status_color(d.health)}'>{e(d.verdict or d.health.label)}</b></p>"]
        if d.cause:
            parts.append(f"<p><b>Why:</b> {e(d.cause)}</p>")
        if d.recommendation:
            parts.append(f"<p><b>What to do:</b> {e(d.recommendation)}</p>")
        if d.findings:
            parts.append("<p><b>Findings</b></p><ul>" + "".join(
                f"<li>{e(f.severity.label)} — {e(f.message)}</li>" for f in d.findings) + "</ul>")
        if d.changes:
            parts.append("<p><b>Changed since the last check</b></p><ul>"
                         + "".join(f"<li>{e(c)}</li>" for c in d.changes) + "</ul>")
        if d.repair_actions:
            parts.append("<p><b>Repair history</b></p><ul>"
                         + "".join(f"<li>{e(a)}</li>" for a in d.repair_actions) + "</ul>")
        diag.setHtml("".join(parts))
        tabs.addTab(diag, "Diagnosis")

        hwids = d.extra.get("hwids") or []
        ids = [("Device ID", d.id), ("Parent", d.parent_id), ("Class", d.platform_class)]
        ids += [(f"Hardware ID {i + 1}", h) for i, h in enumerate(hwids)]
        tabs.addTab(table([(k, v) for k, v in ids if v]), "Hardware IDs")

        buttons = QHBoxLayout()
        copy = QPushButton("Copy device ID")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(d.id))
        buttons.addWidget(copy)
        if can_open_in_device_manager(d):
            devmgr = QPushButton("Open in Device Manager")
            devmgr.clicked.connect(lambda: open_in_device_manager(d))
            buttons.addWidget(devmgr)
        buttons.addStretch(1)
        close = QPushButton("Close", objectName="primary")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        lay.addLayout(buttons)
        fit_to_screen(self, 720, 560)


def can_open_in_device_manager(d: Device) -> bool:
    import sys
    return sys.platform == "win32" and d.present and "\\" in d.id and not d.id.startswith(("disk:", "cpu:", "ram:"))


def open_in_device_manager(d: Device) -> None:
    """Opens Windows' own Properties window for this exact device (the id comes from Windows itself)."""
    import subprocess
    if can_open_in_device_manager(d) and "\n" not in d.id and '"' not in d.id:
        subprocess.Popen(["rundll32.exe", "devmgr.dll,DeviceProperties_RunDLL", "/DeviceID", d.id])


class HistoryDialog(QDialog):
    """Everything the app has fixed or changed on this computer, newest first."""

    def __init__(self, history, parent=None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QTableWidget, QTableWidgetItem

        from ..models import Health
        from .theme import status_color
        self.history = history
        self.setWindowTitle("History - Peripherals Doctor")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        entries = list(reversed(history.entries()))
        fixes = sum(1 for e in entries if e.get("action") == "Restart" and e.get("ok"))
        wakes = sum(1 for e in entries if e.get("action") == "After sleep")
        head = QLabel(f"<b style='font-size:15px'>What Peripherals Doctor did on this computer</b><br>"
                      f"<span style='color:{color('muted')}'>{len(entries)} event(s) · {fixes} device(s) fixed by a "
                      f"restart · {wakes} problem(s) found after sleep</span>")
        lay.addWidget(head)
        t = QTableWidget(len(entries), 4)
        t.setHorizontalHeaderLabels(["When", "What", "Device", "Result"])
        t.verticalHeader().hide()
        t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        hh = t.horizontalHeader()
        for i in range(3):
            hh.setSectionResizeMode(i, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for r, e in enumerate(entries):
            when = str(e.get("time", ""))[:16].replace("T", " ")
            res = QTableWidgetItem(str(e.get("result", "")))
            res.setForeground(QColor(status_color(Health.OK if e.get("ok") else Health.WARNING)))
            res.setToolTip(str(e.get("result", "")))
            for c, item in enumerate((QTableWidgetItem(when), QTableWidgetItem(str(e.get("action", ""))),
                                      QTableWidgetItem(str(e.get("device", ""))), res)):
                t.setItem(r, c, item)
        if not entries:
            t.setRowCount(1)
            t.setItem(0, 3, QTableWidgetItem("Nothing yet. Fixes and changes will be listed here."))
        lay.addWidget(t, 1)
        row = QHBoxLayout()
        clear = QPushButton("Clear history")
        clear.clicked.connect(self._clear)
        clear.setEnabled(bool(entries))
        row.addWidget(clear)
        row.addStretch(1)
        close = QPushButton("Close", objectName="primary")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        fit_to_screen(self, 860, 520)

    def _clear(self) -> None:
        if QMessageBox.question(self, "Clear history", "Delete the whole history?") == \
                QMessageBox.StandardButton.Yes:
            self.history.clear()
            self.accept()
