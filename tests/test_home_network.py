"""Other devices at home, when MedVault runs without Keycloak (start.bat)."""
import pytest
from fastapi.testclient import TestClient

from medvault import app as medapp, config
from medvault.auth import home

HERE, PHONE = "127.0.0.1", "192.168.1.31"
AT_HOME = "http://192.168.1.20:8765"


@pytest.fixture
def lan(mv, monkeypatch):
    monkeypatch.setattr(config, "HOST", "0.0.0.0")
    monkeypatch.setattr(home.asyncio, "sleep", _no_wait)
    home._secret.cache_clear()
    yield lambda ip=PHONE, url=AT_HOME: TestClient(medapp.app, base_url=url, client=(ip, 5000), headers={"X-Profile": "1"},
                                                   follow_redirects=False)
    home._secret.cache_clear()


async def _no_wait(_):
    pass


def test_a_phone_needs_the_password_once(lan):
    phone = lan()
    assert phone.get("/").headers["location"] == "/login"
    assert phone.get("/api/studies").status_code == phone.get("/api/me").status_code == 401
    assert "Password for this home" in phone.get("/login", params={"next": "/#records"}).text
    for wrong in ("", "nope", home.password()[:-1]):
        r = phone.post("/login", data={"password": wrong})
        assert r.status_code == 403 and "isn't the password" in r.text and not phone.cookies
    r = phone.post("/login", params={"next": "/#records"}, data={"password": f" {home.password()} "})
    assert (r.status_code, r.headers["location"]) == (303, "/#records") and "HttpOnly" in r.headers["set-cookie"]
    assert phone.get("/api/studies").status_code == phone.get("/api/me").status_code == 200
    assert phone.get("/").status_code != 303 and phone.get("/login").headers["location"] == "/"
    assert lan().get("/api/studies").status_code == 401       # another device


def test_this_pc_needs_none_but_a_website_does(lan):
    assert lan(HERE, "http://127.0.0.1:8765").get("/api/studies").status_code == 200
    assert lan(HERE, "http://evil.example:8765").get("/api/studies").status_code == 401     # its name points at 127.0.0.1
    assert lan(PHONE, "http://localhost:8765").get("/api/studies").status_code == 401       # says so, but isn't


def test_only_devices_at_home_are_answered(lan):
    away = lan("8.8.8.8")
    away.cookies.set(home.COOKIE, home._cookie())
    assert away.get("/api/studies").status_code == away.get("/login").status_code == 403
    assert away.post("/login", data={"password": home.password()}).status_code == 403


def test_another_website_can_change_nothing(lan):
    phone = lan()
    phone.post("/login", data={"password": home.password()})
    change = lambda origin: phone.put("/api/profile", json={"allergies": "x"}, headers={"Origin": origin}).status_code
    assert change(AT_HOME) == 200
    for origin in ("https://evil.example", "null", "http://127.0.0.1:8765"):
        assert change(origin) == 403, origin


def test_another_password_signs_every_device_out(lan, monkeypatch):
    phone = lan()
    assert home.password() == home.password() and len(home.password()) == 11
    phone.post("/login", data={"password": home.password()})
    monkeypatch.setattr(config, "HOME_PASSWORD", "our own one")
    assert phone.get("/api/studies").status_code == 401
    phone.post("/login", data={"password": "our own one"})
    assert phone.get("/api/studies").status_code == 200


@pytest.mark.parametrize("then", ["https://evil.example", "//evil.example", "/\\evil.example"])
def test_after_the_password_it_stays_on_this_site(lan, then):
    assert lan().post("/login", params={"next": then}, data={"password": home.password()}).headers["location"] == "/"


def test_otherwise_there_is_no_such_page(mv):
    c = TestClient(medapp.app, base_url="http://127.0.0.1:8765", follow_redirects=False)
    assert c.post("/login", data={"password": "x"}).status_code == 404 and c.get("/login").headers["location"] == "/"
