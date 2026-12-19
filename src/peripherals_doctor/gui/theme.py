"""Light / dark themes for the window, and "follow the operating system".

Every colour the UI uses comes from here, so a theme switch never leaves white text
on a white background (or the reverse).
"""
from __future__ import annotations

import sys
from string import Template

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from ..models import Health

MODES = ("system", "light", "dark")
MODE_LABELS = {"system": "Follow system", "light": "Light", "dark": "Dark"}

THEMES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#f5f6f8", "surface": "#ffffff", "border": "#e5e7eb", "control_border": "#d1d5db",
        "text": "#111827", "muted": "#6b7280", "subtle_text": "#4b5563", "heading": "#374151",
        "header": "#f3f4f6", "hover": "#f3f4f6", "selection": "#dbeafe", "selection_text": "#111827",
        "disabled": "#9ca3af", "disabled_bg": "#f9fafb",
        "chip_bg": "#e8eefc", "chip_fg": "#1e40af", "warn_bg": "#fff4e5", "warn_fg": "#92400e",
        "primary": "#2563eb", "primary_hover": "#1d4ed8", "primary_disabled": "#93c5fd",
        "scroll": "#cbd5e1", "scroll_hover": "#94a3b8", "tooltip_bg": "#111827", "tooltip_fg": "#ffffff",
        "menu_hover": "#eff6ff", "banner": "#6d28d9", "track": "#e5e7eb", "accent": "#2563eb", "total": "#334155",
    },
    "dark": {
        "bg": "#111318", "surface": "#1a1d24", "border": "#2a2f3a", "control_border": "#3a4150",
        "text": "#e5e7eb", "muted": "#9ca3af", "subtle_text": "#b4bcc8", "heading": "#cbd5e1",
        "header": "#20242c", "hover": "#252a33", "selection": "#1e3a8a", "selection_text": "#f8fafc",
        "disabled": "#6b7280", "disabled_bg": "#161920",
        "chip_bg": "#1e2a4a", "chip_fg": "#93c5fd", "warn_bg": "#3a2a12", "warn_fg": "#fcd34d",
        "primary": "#3b82f6", "primary_hover": "#2563eb", "primary_disabled": "#1e3a8a",
        "scroll": "#3a4150", "scroll_hover": "#4b5563", "tooltip_bg": "#e5e7eb", "tooltip_fg": "#111827",
        "menu_hover": "#252a33", "banner": "#7c3aed", "track": "#2a2f3a", "accent": "#60a5fa", "total": "#cbd5e1",
    },
}

STATUS: dict[str, dict[Health, str]] = {
    "light": {Health.OK: "#1a7f4b", Health.UNKNOWN: "#6b7280", Health.DISABLED: "#6b7280",
              Health.WARNING: "#b7791f", Health.DEGRADED: "#c2570c", Health.MISSING: "#b42318",
              Health.FAILED: "#b42318"},
    "dark": {Health.OK: "#4ade80", Health.UNKNOWN: "#9ca3af", Health.DISABLED: "#9ca3af",
             Health.WARNING: "#fbbf24", Health.DEGRADED: "#fb923c", Health.MISSING: "#f87171",
             Health.FAILED: "#f87171"},
}

_STYLE = Template("""
* { color: $text; }
QMainWindow, QWidget#root { background: $bg; }
QLabel { background: transparent; }
QLabel#title { font-size: 20px; font-weight: 700; color: $text; }
QLabel#subtitle { color: $subtle_text; }
QLabel#chip { background: $chip_bg; color: $chip_fg; border-radius: 10px; padding: 2px 10px; font-size: 12px; }
QLabel#chipWarn { background: $warn_bg; color: $warn_fg; border-radius: 10px; padding: 2px 10px; font-size: 12px; }
QFrame#tile { background: $surface; border: 1px solid $border; border-radius: 10px; }
QFrame#tile:hover { border: 1px solid $accent; }
QFrame#tile[active="true"] { border: 2px solid $accent; }
QLabel#filterBar { color: $subtle_text; padding: 0 4px; }
QLabel#tileNum { font-size: 24px; font-weight: 700; }
QLabel#tileLbl { color: $muted; font-size: 12px; }
QPushButton, QToolButton { padding: 7px 16px; border-radius: 8px; border: 1px solid $control_border;
                           background: $surface; color: $text; }
QPushButton:hover, QToolButton:hover { background: $hover; }
QPushButton:disabled, QToolButton:disabled { color: $disabled; background: $disabled_bg; }
QPushButton#primary { background: $primary; color: white; border: 1px solid $primary; font-weight: 600; }
QPushButton#primary:hover { background: $primary_hover; }
QPushButton#primary:disabled { background: $primary_disabled; border-color: $primary_disabled; color: white; }
QToolButton { padding-right: 22px; }
QToolButton::menu-indicator { subcontrol-position: right center; right: 6px; }
QTreeWidget, QTextBrowser, QPlainTextEdit { background: $surface; color: $text; border: 1px solid $border;
                                            border-radius: 10px; selection-background-color: $selection;
                                            selection-color: $selection_text; }
QTreeWidget { outline: 0; }
QTreeWidget::item { padding: 4px 2px; }
QTreeWidget::item:selected { background: $selection; color: $selection_text; }
QHeaderView::section { background: $header; color: $heading; border: none; border-bottom: 1px solid $border;
                       padding: 6px 8px; font-weight: 600; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle { background: $scroll; border-radius: 4px; min-height: 24px; min-width: 24px; }
QScrollBar::handle:hover { background: $scroll_hover; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QMenu { background: $surface; color: $text; border: 1px solid $border; padding: 4px; }
QMenu::item { padding: 6px 24px 6px 24px; border-radius: 6px; }
QMenu::item:selected { background: $menu_hover; color: $text; }
QMenu::separator { height: 1px; background: $border; margin: 4px 8px; }
QMessageBox, QFileDialog, QDialog { background: $surface; }
QToolTip { background: $tooltip_bg; color: $tooltip_fg; border: none; padding: 4px 8px; }
QSplitter::handle { background: transparent; }
QFrame#banner { background: $banner; border-radius: 10px; }
QFrame#quickbar { background: $surface; border: 1px solid $border; border-radius: 10px; }
QLabel#quickLbl { color: $subtle_text; font-weight: 600; }
QPushButton#quick { padding: 6px 14px; border-radius: 16px; }
QFrame#notice { background: $warn_bg; border-radius: 10px; }
QFrame#noticeOk { background: $chip_bg; border-radius: 10px; }
QLabel#noticeText { color: $warn_fg; }
QLabel#noticeOkText { color: $chip_fg; }
QToolButton#closeX { border: none; background: transparent; padding: 2px 6px; font-size: 14px; }
QLabel#bannerText { color: white; font-size: 16px; font-weight: 600; }
QProgressBar { border: none; background: $track; border-radius: 3px; max-height: 6px; }
QProgressBar::chunk { background: $primary; border-radius: 3px; }
""")

_current = "light"


def current() -> str:
    """The effective theme in use: 'light' or 'dark'."""
    return _current


def color(token: str) -> str:
    return THEMES[_current][token]


def status_color(h: Health) -> str:
    return STATUS[_current][h]


def system_is_dark(app: QApplication | None = None) -> bool:
    app = app or QApplication.instance()
    try:
        scheme = app.styleHints().colorScheme()  # Qt 6.5+
        if scheme == Qt.ColorScheme.Dark:
            return True
        if scheme == Qt.ColorScheme.Light:
            return False
    except AttributeError:
        pass
    if sys.platform == "win32":  # older Qt: read the Windows setting directly
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
                return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
        except OSError:
            return False
    return False


def resolve(mode: str, app: QApplication | None = None) -> str:
    if mode == "system":
        return "dark" if system_is_dark(app) else "light"
    return mode if mode in THEMES else "light"


def palette(name: str) -> QPalette:
    t = THEMES[name]
    p = QPalette()
    roles = {
        QPalette.ColorRole.Window: t["bg"], QPalette.ColorRole.WindowText: t["text"],
        QPalette.ColorRole.Base: t["surface"], QPalette.ColorRole.AlternateBase: t["header"],
        QPalette.ColorRole.Text: t["text"], QPalette.ColorRole.Button: t["surface"],
        QPalette.ColorRole.ButtonText: t["text"], QPalette.ColorRole.BrightText: "#ffffff",
        QPalette.ColorRole.Highlight: t["primary"], QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.ToolTipBase: t["tooltip_bg"], QPalette.ColorRole.ToolTipText: t["tooltip_fg"],
        QPalette.ColorRole.PlaceholderText: t["disabled"], QPalette.ColorRole.Link: t["accent"],
        QPalette.ColorRole.Light: t["surface"], QPalette.ColorRole.Midlight: t["hover"],
        QPalette.ColorRole.Mid: t["control_border"], QPalette.ColorRole.Dark: t["disabled"],
        QPalette.ColorRole.Shadow: "#000000",
    }
    for role, value in roles.items():
        p.setColor(role, QColor(value))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, role, QColor(t["disabled"]))
    return p


def apply(app: QApplication, mode: str) -> str:
    """Apply ``mode`` ('system', 'light' or 'dark'). Returns the effective theme."""
    global _current
    _current = resolve(mode, app)
    app.setStyle("Fusion")
    app.setPalette(palette(_current))
    app.setStyleSheet(_STYLE.substitute(THEMES[_current]))
    return _current


def html_css() -> str:
    """Default stylesheet for rich-text panes."""
    return (f"body, p, li, td {{ color: {color('text')}; }} h2 {{ color: {color('text')}; }} "
            f"h4 {{ color: {color('heading')}; margin-top: 14px; }}")


# ---------------------------------------------------------------- saved preference
def load_mode() -> str:
    from .. import settings
    mode = settings.get("theme")
    return mode if mode in MODES else "system"


def save_mode(mode: str) -> None:
    from .. import settings
    settings.set("theme", mode)
