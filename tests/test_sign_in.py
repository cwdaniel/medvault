"""Signing in and out with Keycloak, with Keycloak's answers made up."""
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from fastapi.testclient import TestClient

from medvault import config, db
from medvault.app import app
from medvault.auth import keycloak, sessions

HOME = "http://127.0.0.1:8765"


class Answer(SimpleNamespace):
    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def json(self):
        return self.body


@pytest.fixture
def web(mv, monkeypatch):
    monkeypatch.setattr(config, "LOGIN", True)
    monkeypatch.setattr(config, "PUBLIC_URL", HOME)
    monkeypatch.setattr(config, "KEYCLOAK_URL", "http://keycloak:8080/auth")
    monkeypatch.setattr(config, "CLIENT_SECRET", "s3cret")
    kc = SimpleNamespace(sent=[], token=Answer(status_code=200, body={"access_token": "a", "refresh_token": "r"}),
                         page=Answer(status_code=200, content=b"<form>", headers={"Content-Type": "text/html", "Server": "x"},
                                     raw=SimpleNamespace(headers=SimpleNamespace(getlist=lambda n: ["A=1; Path=/auth", "B=2"]))))

    def post(url, **k):
        kc.sent.append((url, k))
        return kc.token if url.endswith("/token") else Answer(status_code=204, body=None)
    monkeypatch.setattr(keycloak.requests, "post", post)
    monkeypatch.setattr(keycloak.requests, "get", lambda url, **k: Answer(
        status_code=200, body={"sub": "sub-anna", "preferred_username": "anna"}))
    monkeypatch.setattr(keycloak.requests, "request", lambda method, url, **k: kc.sent.append((url, k)) or kc.page)
    with TestClient(app, base_url=HOME, follow_redirects=False) as c:
        c.kc = kc
        yield c


def start(web, then="/"):
    r = web.get("/login", params={"next": then})
    return {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}


def test_signing_in_and_out(web):
    assert web.get("/").headers["location"] == f"{HOME}/login"
    assert web.get("/api/me").status_code == 401
    asked = start(web, "/?s=1")
    assert asked["redirect_uri"] == f"{HOME}/auth/medvault/callback" and asked["code_challenge_method"] == "S256"
    r = web.get("/auth/medvault/callback", params={"code": "c", "state": asked["state"]})
    assert r.headers["location"] == f"{HOME}/?s=1"
    cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith(sessions.COOKIE))
    assert "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert web.get("/api/me").status_code == 200 and web.get("/").status_code != 303
    assert db.one("SELECT username, is_owner FROM logins") == {"username": "anna", "is_owner": 1}
    kept = web.cookies[sessions.COOKIE]
    assert web.post("/api/sign-out").status_code == 200
    assert web.kc.sent[-1][0].endswith("/logout") and web.kc.sent[-1][1]["data"]["refresh_token"] == "r"
    assert web.get("/api/me", headers={"cookie": f"{sessions.COOKIE}={kept}"}).status_code == 401


def test_a_sign_in_nobody_here_started_is_refused(web):
    assert web.get("/auth/medvault/callback", params={"code": "c", "state": "x"}).status_code == 400
    start(web)
    for params in ({"code": "c", "state": "x"}, {"code": "c"}, {"state": "x"}):
        assert web.get("/auth/medvault/callback", params=params).status_code == 400
    assert not web.kc.sent and not db.rows("SELECT * FROM sessions")


@pytest.mark.parametrize("token,status", [(Answer(status_code=400, body={}), 400), (Answer(status_code=502, body={}), 503)])
def test_keycloak_says_no_or_nothing(web, token, status):
    web.kc.token = token
    asked = start(web)
    assert web.get("/auth/medvault/callback", params={"code": "c", "state": asked["state"]}).status_code == status
    assert not db.rows("SELECT * FROM sessions")


@pytest.mark.parametrize("then", ["https://evil.example", "//evil.example", "/\\evil.example", "/a\r\nb", ""])
def test_after_signing_in_it_stays_on_this_site(web, then):
    asked = start(web, then)
    r = web.get("/auth/medvault/callback", params={"code": "c", "state": asked["state"]})
    assert r.headers["location"] == f"{HOME}/"


def test_sign_in_pages_are_passed_on(web):
    web.cookies.set(sessions.COOKIE, "mine")
    web.cookies.set("AUTH_SESSION_ID", "theirs")
    r = web.post("/auth/realms/medvault/login-actions/authenticate?execution=1", content=b"username=anna",
                 headers={"X-Forwarded-Host": "evil.example"})
    url, sent = web.kc.sent[-1]
    assert r.status_code == 200 and r.content == b"<form>" and "server" not in r.headers
    assert r.headers.get_list("set-cookie") == ["A=1; Path=/auth", "B=2"]
    assert url == "http://keycloak:8080/auth/realms/medvault/login-actions/authenticate?execution=1"
    assert sent["data"] == b"username=anna" and sent["headers"]["Cookie"] == "AUTH_SESSION_ID=theirs"
    assert sent["headers"]["X-Forwarded-Host"] == "127.0.0.1"
    assert web.post("/auth/realms/medvault/login-actions/authenticate", content=b"x" * 100_001).status_code == 413


@pytest.mark.parametrize("path", ["admin/", "realms/master/protocol/openid-connect/auth", "realms/medvault/account", "metrics",
                                  "realms/medvault/protocol/openid-connect/token", "resources/%2e%2e/admin/",
                                  "resources//x", "realms/medvault/login-actions/%2e%2e/%2e%2e/master"])
def test_nothing_else_of_keycloak_is(web, path):
    assert web.get(f"/auth/{path}").status_code == 404 and not web.kc.sent


def test_without_login_there_are_no_such_pages(web, monkeypatch):
    monkeypatch.setattr(config, "LOGIN", False)
    assert web.get("/login").headers["location"] == "/"
    assert web.get("/auth/resources/x.css").status_code == web.get("/auth/medvault/callback").status_code == 404
