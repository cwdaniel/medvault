"""Settings that let MedVault run inside a container: Ollama URL candidates, health route."""
import requests
from fastapi.testclient import TestClient

from medvault import app as medapp, config, ollama_client


class _Resp:
    status_code = 200

    def json(self):
        return {"models": []}

    def raise_for_status(self):
        pass


def test_list_env_parsing():
    assert config._list_env("A, ,B") == ["A", "B"]
    assert config._list_env("") == []
    assert config._list_env(" http://x:1/ ") == ["http://x:1/"]


def test_ollama_urls_strip_trailing_slash(monkeypatch):
    monkeypatch.setenv("OLLAMA_URL", "http://a:1/,http://b:2")
    assert config._ollama_urls() == ["http://a:1", "http://b:2"]
    monkeypatch.delenv("OLLAMA_URL")
    assert config._ollama_urls() == ["http://127.0.0.1:11434"]


def test_base_url_single_no_network(monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_URLS", ["http://only:11434"])
    ollama_client._reset_cache()

    def boom(*a, **k):
        raise AssertionError("no network call expected")

    monkeypatch.setattr(requests, "get", boom)
    assert ollama_client.base_url() == "http://only:11434"


def test_base_url_picks_first_reachable_and_caches(monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_URLS", ["http://ollama:11434", "http://host:11434"])
    ollama_client._reset_cache()
    calls = []

    def get(url, timeout=None):
        calls.append(url)
        if url.startswith("http://ollama"):
            raise requests.ConnectionError("no such host")
        return _Resp()

    monkeypatch.setattr(requests, "get", get)
    assert ollama_client.base_url() == "http://host:11434"
    n = len(calls)
    assert ollama_client.base_url() == "http://host:11434"
    assert len(calls) == n          # cached: no new probe within 30 s


def test_base_url_none_reachable_returns_first(monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_URLS", ["http://a:1", "http://b:2"])
    ollama_client._reset_cache()

    def get(url, timeout=None):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "get", get)
    assert ollama_client.base_url() == "http://a:1"


def test_status_message_names_all_candidates(monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_URLS", ["http://a:1", "http://b:2"])
    ollama_client._reset_cache()

    def get(url, timeout=None):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "get", get)
    msg = ollama_client.status()["message"]
    assert "http://a:1" in msg and "http://b:2" in msg


def test_health(mv):
    r = TestClient(medapp.app).get("/api/health")
    assert r.status_code == 200 and r.json() == {"ok": True}
