import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import phantom, write_series  # noqa: E402,F401  (re-exported for tests)


@pytest.fixture
def mv(tmp_path, monkeypatch):
    from medvault import config, db, imaging
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path / "library")
    monkeypatch.setattr(config, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "medvault.db")
    imaging._index_cache.clear()
    imaging._load_file.cache_clear()
    db.init()
    yield tmp_path
    imaging._index_cache.clear()
    imaging._load_file.cache_clear()
