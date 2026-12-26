import pytest
from fastapi.testclient import TestClient

from medvault import app as medapp


@pytest.fixture
def client_without_web(mv, tmp_path, monkeypatch):
    empty = tmp_path / "no_web"
    empty.mkdir()
    monkeypatch.setattr(medapp, "WEB_OUT", empty)
    return TestClient(medapp.app)


def test_page_when_dashboard_not_built(client_without_web):
    r = client_without_web.get("/")
    assert r.status_code == 503 and r.headers["content-type"].startswith("text/html")
    assert "The dashboard isn't built yet. Install Node.js, then run build_ui.bat." in r.text


def test_classic_is_gone(client_without_web):
    assert client_without_web.get("/classic").status_code == 404
