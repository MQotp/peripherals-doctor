"""Small per-user settings file (settings.json in the app's data folder)."""
from __future__ import annotations

import json
from typing import Any

from .baseline import data_dir

DEFAULTS: dict[str, Any] = {
    "theme": "system",
    "tray": True,                # closing the window keeps the helper running in the tray
    "watch_wake": True,          # after sleep, check the fingerprint reader and the connection
    "auto_fix_after_wake": False,  # fix without asking (may show an admin prompt)
    "start_with_os": False,      # start minimised to the tray when you sign in
    "tray_hint_shown": False,
}


def path():
    return data_dir() / "settings.json"


def load() -> dict[str, Any]:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    return {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS and type(v) is type(DEFAULTS[k])}}


def get(key: str) -> Any:
    return load()[key]


def set(key: str, value: Any) -> None:  # noqa: A001 (module-level API: settings.set)
    data = load()
    data[key] = value
    try:
        path().parent.mkdir(parents=True, exist_ok=True)
        tmp = path().with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(path())
    except OSError:
        pass
