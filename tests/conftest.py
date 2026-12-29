import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import phantom, write_series  # noqa: E402,F401  (re-exported for tests)


@pytest.fixture
def mv(tmp_path, monkeypatch):
    from medvault import config, db, imaging
    from medvault.profiles import store
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path / "library")
    monkeypatch.setattr(config, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "medvault.db")
    imaging._index_cache.clear()
    imaging._load_file.cache_clear()
    db.init()
    store.create_profile("Test", None)   # the first, so id 1
    yield tmp_path
    imaging._index_cache.clear()
    imaging._load_file.cache_clear()


@pytest.fixture(autouse=True)
def _nobody_watches_in_the_background(monkeypatch):
    """A test that starts MedVault doesn't leave a thread behind that looks at the results of the tests after it."""
    from medvault.records import watch
    monkeypatch.setattr(watch, "start", lambda: None)


@pytest.fixture(autouse=True)
def _gpu_always_has_room(request, monkeypatch):
    """Tests never wait on this PC's real GPU or ask its real Ollama for model sizes
    (test_resources exercises the waiting itself)."""
    from medvault import config, gpu
    monkeypatch.setattr(config, "GPU_NEED_MB", 0)
    if request.module.__name__ != "test_resources":
        monkeypatch.setattr(gpu, "room_for_model", lambda model, progress=None: None)
