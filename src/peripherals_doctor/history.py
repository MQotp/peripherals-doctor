"""What the app has done on this computer, newest last (history.jsonl in the data folder).

Only actions and their outcomes are kept - device names, never personal data - so the
user can see "the fingerprint reader was fixed 6 times this month, always after sleep"."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .baseline import data_dir

MAX_ENTRIES = 500


class History:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or data_dir() / "history.jsonl"

    @classmethod
    def temporary(cls) -> History:
        import tempfile
        return cls(Path(tempfile.mkdtemp(prefix="pdoctor-hist-")) / "history.jsonl")

    def add(self, action: str, device: str, result: str, ok: bool = True) -> None:
        entry = {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "action": action, "device": device, "result": result, "ok": ok}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lines = self.path.read_text(encoding="utf-8").splitlines() if self.path.exists() else []
            lines = lines[-(MAX_ENTRIES - 1):] + [json.dumps(entry, ensure_ascii=False)]
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    def entries(self) -> list[dict]:
        out = []
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and "action" in e:
                    out.append(e)
        except OSError:
            pass
        return out

    def clear(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass


class NullHistory(History):
    def __init__(self) -> None:
        super().__init__(Path("unused"))

    def add(self, action: str, device: str, result: str, ok: bool = True) -> None:
        pass

    def entries(self) -> list[dict]:
        return []
