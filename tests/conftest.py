import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _private_data_dir(tmp_path_factory, monkeypatch):
    """Every test gets its own settings/history/cache folder: never the real one."""
    monkeypatch.setenv("PERIPHERALS_DOCTOR_HOME", str(tmp_path_factory.mktemp("pdhome")))
