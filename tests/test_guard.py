"""The check in front of every endpoint: who is asking, from where, and about whose records."""
import ast
import hashlib
import inspect
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi import routing
from starlette.requests import Request

from medvault import app as medapp, config, db, ollama_client, uploads
from medvault.auth import home, sessions
from medvault.measure import store as measure_store
from medvault.profiles import access, guard, store as profile_store
from medvault.profiles.access import Viewer
from medvault.tags import store as tag_store
from medvault.views import store as views_store
from people import ADDRESS, add_login, api_client, login_client, share

NOT_FOUND = {"detail": "Not found", "error": "Not found"}
SIGN_IN = {"detail": "Sign in first"}
ROOT = Path(__file__).resolve().parent.parent


def refused(r):
    return r.status_code == 404 and r.json() == NOT_FOUND


class Person:
    """A login with one profile and a few records in it (rows only)."""

    def __init__(self, name):
        self.login = add_login(name)
        self.pid = profile_store.create_profile(name, self.login)
        self.study, self.series = f"{name}-study", f"{name}-series"
        db.upsert_study(self.study, profile_id=self.pid, description=name)
        db.upsert_series(self.series, self.study, "nowhere", modality="MR", description=name)
        self.tag = tag_store.create_tag(study_uid=self.study, series_uid=self.series, title=name)
        self.measurement = measure_store.create(study_uid=self.study, series_uid=self.series,
                                                kind="ruler", label=name)
        self.view = views_store.create_view(study_uid=self.study, series_uid=self.series, name=name)
        self.chat = db.new_chat(self.pid)

    def browser(self, profile=None):
        return login_client(self.login, profile)


@pytest.fixture
def people(mv, monkeypatch):
    monkeypatch.setattr(config, "LOGIN", True)
    monkeypatch.setattr(config, "PUBLIC_URL", ADDRESS)
    return Person("anna"), Person("bob")


# ---- whose records ---------------------------------------------------------------------------------

def test_mixed_people_in_one_request_is_refused(people):
    anna, bob = people
    share(bob.pid, anna.login)      # she may open both, just not in one request
    c = anna.browser()
    assert c.get(f"/api/tags/{anna.tag}").status_code == 200
    assert c.get(f"/api/tags/{bob.tag}").status_code == 200
    assert refused(c.get(f"/api/tags/{anna.tag}/locate", params={"series": bob.series}))
    assert refused(c.post("/api/tags/order", json={"ids": [anna.tag, bob.tag]}, headers={"X-Profile": str(anna.pid)}))
    assert db.one("SELECT position FROM tags WHERE id=?", (bob.tag,))["position"] == 0


def test_the_header_must_name_the_records_person(people):
    anna, bob = people
    share(bob.pid, anna.login)
    assert anna.browser(anna.pid).get(f"/api/tags/{anna.tag}").status_code == 200
    assert refused(anna.browser(bob.pid).get(f"/api/tags/{anna.tag}"))
    for malformed in ("abc", "", "0", "-1", f"{anna.pid}.0"):
        assert refused(anna.browser(malformed).get(f"/api/tags/{anna.tag}")), malformed


def test_a_record_names_its_person_by_itself(people):
    """Pictures and PDFs are plain addresses in the page, which can't send a header."""
    anna, bob = people
    assert [t["id"] for t in anna.browser().get("/api/tags", params={"study_uid": anna.study}).json()] == [anna.tag]
    assert anna.browser().get("/api/tags").status_code == 400


@pytest.mark.parametrize("context", [lambda p: {"series_uid": p.series}, lambda p: {"measurement_id": p.measurement},
                                     lambda p: {"measurement_id": str(p.measurement)}])
def test_what_is_on_screen_must_be_theirs_too(people, monkeypatch, context):
    anna, bob = people
    monkeypatch.setattr(ollama_client, "tool_model", lambda names=None: "fake")
    monkeypatch.setattr(ollama_client, "chat_tools", lambda *a, **k: {"role": "assistant", "content": "Fine."})
    ask = lambda p: anna.browser(anna.pid).post("/api/assistant/chat", json={"message": "hi", "context": context(p)})
    assert ask(anna).status_code == 200
    assert refused(ask(bob))


@pytest.mark.parametrize("content_type", [None, "application/json", "application/vnd.x+json", "text/plain",
                                          "multipart/form-data", "image/png"])
def test_ids_are_checked_whatever_the_body_is_called(people, content_type):
    anna, bob = people
    headers = {} if content_type is None else {"content-type": content_type}
    r = anna.browser(anna.pid).post("/api/analyze", content=json.dumps({"study_uid": bob.study}), headers=headers)
    assert refused(r)
    assert db.rows("SELECT * FROM jobs") == []


def test_ids_in_the_body_of_any_method_are_checked(people):
    anna, bob = people
    assert refused(anna.browser().request("DELETE", f"/api/tags/{anna.tag}", json={"series_uid": bob.series}))
    assert tag_store.get_tag(anna.tag)


def test_only_the_last_of_two_equal_keys_counts_as_in_the_handler(people):
    anna, bob = people
    body = '{"study_uid": "%s", "study_uid": "%s", "steps": ["summary"]}'
    c = anna.browser()
    assert refused(c.post("/api/analyze", content=body % (anna.study, bob.study),
                          headers={"content-type": "application/json"}))
    r = c.post("/api/analyze", content=body % (bob.study, anna.study), headers={"content-type": "application/json"})
    assert r.status_code == 200
    assert db.one("SELECT study_uid FROM jobs")["study_uid"] == anna.study


def test_a_badly_formed_body_says_nothing_about_the_id(people):
    anna, bob = people
    for tag in (bob.tag, 999_999):
        r = anna.browser(anna.pid).put(f"/api/tags/{tag}", content=b"{", headers={"content-type": "application/json"})
        assert r.status_code == 422 and "bob" not in r.text
        for body in (b"[]", b"7", b'"x"', b"null"):
            r = anna.browser(anna.pid).put(f"/api/tags/{tag}", content=body,
                                           headers={"content-type": "application/json"})
            assert refused(r), body


def test_a_study_id_that_looks_like_a_number(people):
    """The database takes the number 1.2 for the text "1.2", so the check has to as well."""
    anna, bob = people
    db.upsert_study("1.2", profile_id=bob.pid)
    db.upsert_study("12", profile_id=bob.pid)
    db.upsert_study("1", profile_id=bob.pid)
    c = anna.browser(anna.pid)
    for uid in (1.2, 12, True, "1.2", " 1.2 ", "1.2\n"):
        assert refused(c.post("/api/analyze", json={"study_uid": uid})), uid
    assert db.rows("SELECT * FROM jobs") == []


@pytest.mark.parametrize("value", ["7", " 7 ", "+7", "07", "7.0", "7e0", 7.0, 7.5, [7], {"a": {"b": [7]}}, {"7": 0},
                                   "\u0667"])
def test_a_number_spelled_differently(people, value):
    anna, bob = people
    db.execute("UPDATE measurements SET id=7 WHERE id=?", (bob.measurement,))
    r = anna.browser(anna.pid).post("/api/assistant/chat", json={"message": "", "context": {"measurement_id": value}})
    assert refused(r)


def test_true_is_the_number_one(people):
    anna, bob = people
    db.execute("UPDATE measurements SET id=id+50")
    db.execute("UPDATE measurements SET id=1 WHERE label='bob'")
    ask = lambda v: anna.browser(anna.pid).post("/api/assistant/chat",
                                                json={"message": "", "context": {"measurement_id": v}})
    assert refused(ask(True))
    db.execute("UPDATE measurements SET id=99 WHERE id=1")
    db.execute("UPDATE measurements SET id=1 WHERE label='anna'")
    assert ask(True).status_code == 400     # hers: the handler answers ("Type a message first")


@pytest.mark.parametrize("value", [10 ** 30, -1, 0, "9" * 30, "\ud800"])
def test_an_id_the_database_cannot_hold_is_not_found(people, value):
    anna, _ = people
    field = "study_uid" if value == "\ud800" else "measurement_id"
    r = anna.browser(anna.pid).post("/api/assistant/chat", content=json.dumps({"message": "", "context": {field: value}}),
                                    headers={"content-type": "application/json"})
    assert refused(r)


@pytest.mark.parametrize("value", [None, "", "  ", [], {}, "abc", float("nan"), float("inf")])
def test_what_cannot_be_an_id_is_left_to_the_handler(people, value):
    anna, _ = people
    r = anna.browser(anna.pid).post("/api/assistant/chat", content=json.dumps(
        {"message": "", "context": {"measurement_id": value}}), headers={"content-type": "application/json"})
    assert r.status_code == 400 and r.json() == {"detail": "Type a message first"}


def test_an_address_without_a_real_id_in_it_is_not_found(people):
    """An address with a place for a record always names one: a blank there isn't left to the endpoint."""
    anna, _ = people
    plain = {"i": "0", "label_map": "body", "plane": "axial", "path": "a sign-in page"}
    asked = 0
    for route, original in _routes():
        if not isinstance(original, routing.APIRoute) or not {p.name for p in route.dependant.path_params} - set(plain):
            continue
        for blank in ("%20", "%E3%80%80", "%09"):
            path = re.sub(r"{(\w+)}", lambda m: plain.get(m[1], blank), route.path)
            for method in route.methods:
                r = anna.browser(anna.pid).request(method, path, json=None if method == "GET" else {})
                assert refused(r), (method, path, r.status_code, r.text)
                asked += 1
    assert asked > 150


def test_every_value_of_a_repeated_name_is_checked(people):
    anna, bob = people
    c = anna.browser()
    for both in ([bob.study, anna.study], [anna.study, bob.study]):
        assert refused(c.get("/api/views", params={"study_uid": both}))


@pytest.mark.parametrize("login", [True, False])
def test_a_person_who_does_not_exist_is_not_found(people, monkeypatch, login):
    anna, _ = people
    monkeypatch.setattr(config, "LOGIN", login)
    for path in ("/api/studies", "/api/tags", f"/api/tags/{anna.tag}"):
        assert refused(anna.browser(987).get(path)), path
    assert anna.browser(anna.pid).get("/api/studies").status_code == 200


def test_two_different_headers_name_nobody(people):
    anna, bob = people
    c = anna.browser()
    both = [("X-Profile", str(anna.pid)), ("X-Profile", str(bob.pid))]
    assert c.get("/api/studies", headers=both).status_code == 400
    assert refused(c.get(f"/api/tags/{anna.tag}", headers=both))


def test_a_record_nobody_can_be_told_to_own_is_not_found(people, monkeypatch):
    """Its study is gone, or belongs to no one: not even with login off."""
    anna, _ = people
    orphan = db.execute("INSERT INTO tags (study_uid, series_uid, title) VALUES ('gone', 'gone', 'x')")
    db.execute("INSERT INTO studies (study_uid) VALUES ('nobodys')")
    db.execute("INSERT INTO studies (study_uid, profile_id) VALUES ('lost', 987)")
    for login in (True, False):
        monkeypatch.setattr(config, "LOGIN", login)
        for path in (f"/api/tags/{orphan}", "/api/studies/nobodys", "/api/studies/lost"):
            assert refused(anna.browser().get(path)), path


def test_a_share_taken_away_counts_from_the_next_request(people):
    anna, bob = people
    c = anna.browser(bob.pid)
    waiting = share(bob.pid, None, "anna")
    assert refused(c.get("/api/studies"))       # not signed in with that name yet, as far as we know
    db.execute("UPDATE profile_shares SET login_id=? WHERE id=?", (anna.login, waiting))
    assert c.get("/api/studies").status_code == 200 and c.get(f"/api/tags/{bob.tag}").status_code == 200
    db.execute("DELETE FROM profile_shares WHERE id=?", (waiting,))
    assert refused(c.get("/api/studies")) and refused(c.get(f"/api/tags/{bob.tag}"))


def test_routes_for_several_people_check_each_of_them(people, monkeypatch):
    """Moving a study and answering an import name two people on purpose."""
    anna, bob = people
    monkeypatch.setattr(guard, "MULTI_PROFILE", {("GET", "/api/tags/{tag_id}")})
    c = anna.browser(anna.pid)
    both = lambda: c.get(f"/api/tags/{anna.tag}", params={"study_uid": bob.study})
    assert refused(both())
    assert refused(anna.browser(bob.pid).get(f"/api/tags/{anna.tag}"))
    share(bob.pid, anna.login)
    assert both().status_code == 200
    assert anna.browser(bob.pid).get(f"/api/tags/{anna.tag}").status_code == 200


# ---- what access.py says -------------------------------------------------------------------------------

def test_who_may_do_what(people):
    anna, bob = people
    a, b, pc = Viewer(anna.login), Viewer(bob.login), Viewer(None, everyone=True)
    share(anna.pid, bob.login)
    assert access.can_open(a, anna.pid) and access.can_open(b, anna.pid) and access.can_open(pc, anna.pid)
    assert not access.can_open(a, bob.pid) and not access.can_open(pc, 987)
    assert access.is_creator(a, anna.pid) and not access.is_creator(b, anna.pid)
    assert access.is_creator(pc, anna.pid) and not access.is_creator(pc, 987)
    owner = add_login("owner", owner=True)
    assert access.is_server_owner(Viewer(owner)) and access.is_server_owner(pc)
    assert not access.is_server_owner(a) and not access.can_open(Viewer(owner), anna.pid)
    # a profile nobody has yet isn't everybody's
    db.execute("UPDATE profiles SET creator_login_id=NULL WHERE id=?", (bob.pid,))
    assert not access.can_open(Viewer(None), bob.pid) and not access.is_creator(Viewer(None), bob.pid)


# ---- from where ------------------------------------------------------------------------------------------

LOCAL_HOSTS = ["localhost", "localhost:8765", "LOCALHOST:3000", "127.0.0.1", "127.0.0.1:8765", "[::1]", "[::1]:8765"]
OTHER_HOSTS = ["evil.example", "evil.example:8765", "127.0.0.1.evil.example", "localhost.evil.example",
               "evil.example@localhost", "localhost@evil.example", "user:pw@127.0.0.1", "", "localhost:8765:1",
               "localhost/evil.example", "0.0.0.0", "127.0.0.2", "192.168.1.5:8765", "::1"]


def _host_status(host, path="/api/studies", **headers):
    c = api_client(1)
    del c.headers["X-Profile"]
    return c.get(path, headers={"Host": host, "X-Profile": "1", **headers}).status_code


def test_without_login_only_this_pc_is_answered(mv):
    assert not config.LOGIN
    assert {h: _host_status(h) for h in LOCAL_HOSTS} == dict.fromkeys(LOCAL_HOSTS, 200)
    assert {h: _host_status(h) for h in OTHER_HOSTS} == dict.fromkeys(OTHER_HOSTS, 421)
    assert _host_status("evil.example", "/api/status") == 421
    assert _host_status("evil.example", "/api/health") == 200     # Docker's check; says nothing


def test_a_request_without_a_host_is_refused(mv):
    """TestClient always sends one, so this one is made by hand; two of them name nobody either."""
    async def ask(headers):
        sent = []
        scope = {"type": "http", "method": "GET", "path": "/api/studies", "raw_path": b"/api/studies",
                 "query_string": b"", "scheme": "http", "server": ("127.0.0.1", 8765), "root_path": "",
                 "http_version": "1.0", "client": ("127.0.0.1", 1), "headers": headers}

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)
        await medapp.app(scope, receive, send)
        return sent[0]["status"]

    import anyio
    me = (b"x-profile", b"1")
    assert anyio.run(ask, [me]) == 421
    assert anyio.run(ask, [me, (b"host", b"127.0.0.1")]) == 200
    assert anyio.run(ask, [me, (b"host", b"127.0.0.1"), (b"host", b"evil.example")]) == 421


ELSEWHERE = ["https://evil.example", "null", "", "http://127.0.0.1.evil.example:8765", "http://evil.example@127.0.0.1:8765",
             "http://localhost.evil.example", "file://", "http://127.0.0.1:8765/x", "127.0.0.1:8765"]


def test_other_websites_cannot_change_anything(people):
    anna, _ = people
    c = anna.browser()
    change = lambda **headers: c.put(f"/api/tags/{anna.tag}", json={"title": "x"}, headers=headers).status_code
    for origin in ELSEWHERE:
        assert change(Origin=origin) == 403, origin
    assert change(**{"Sec-Fetch-Site": "cross-site"}) == 403
    assert change(**{"Sec-Fetch-Site": "cross-site", "Origin": ADDRESS}) == 403
    assert tag_store.get_tag(anna.tag)["title"] == "anna"
    assert c.delete(f"/api/tags/{anna.tag}", headers={"Origin": "null"}).status_code == 403
    assert c.post("/api/reports", json={"title": "x"}, headers={"Origin": "https://evil.example",
                                                                "X-Profile": str(anna.pid)}).status_code == 403
    assert change(Origin=ADDRESS) == 200 and change() == 200
    assert change(**{"Sec-Fetch-Site": "same-origin", "Origin": ADDRESS}) == 200
    assert c.get(f"/api/tags/{anna.tag}", headers={"Origin": "https://evil.example"}).status_code == 200


def test_the_origin_must_be_the_public_address(people, monkeypatch):
    anna, _ = people
    monkeypatch.setattr(config, "PUBLIC_URL", "https://medvault.example")
    change = lambda origin: anna.browser().put(f"/api/tags/{anna.tag}", json={"title": "x"},
                                               headers={"Origin": origin}).status_code
    assert change("https://medvault.example") == change("https://MedVault.example:443") == 200
    for origin in ("http://medvault.example", "https://medvault.example:8443", ADDRESS, "https://evil.example"):
        assert change(origin) == 403, origin
    monkeypatch.setattr(config, "PUBLIC_URL", "nonsense")   # never started like this, but never open either
    assert change("nonsense") == change("null") == 403


def test_without_login_any_local_page_may_change_things(mv):
    """`npm run dev` serves the page from another port."""
    c = api_client(1)
    change = lambda origin: c.put("/api/profile", json={"allergies": "x"}, headers={"Origin": origin}).status_code
    for origin in ("http://localhost:3000", "http://127.0.0.1:8765", "http://[::1]:3000", "https://localhost"):
        assert change(origin) == 200, origin
    for origin in ELSEWHERE:
        assert change(origin) == 403, origin


def test_signed_out_comes_before_where_from(people):
    c = api_client(1)
    assert c.delete("/api/tags/1", headers={"Origin": "https://evil.example"}).status_code == 401


# ---- sessions ------------------------------------------------------------------------------------------------

def _session(where="1=1"):
    return db.one(f"SELECT * FROM sessions WHERE {where}")


def _age(**columns):
    db.execute(f"UPDATE sessions SET {', '.join(f'{k}=?' for k in columns)}",
               [time.time() - s for s in columns.values()])


def test_only_a_fingerprint_of_the_cookie_is_stored(people):
    anna, _ = people
    cookies = {sessions.create(anna.login, "refresh", "id") for _ in range(5)}
    assert len(cookies) == 5 and all(len(c) >= 43 for c in cookies)
    stored = json.dumps(db.rows("SELECT * FROM sessions"))
    for cookie in cookies:
        assert cookie not in stored
        row = sessions.find(cookie, background=False)
        assert row["login_id"] == anna.login and row["id_hash"] == hashlib.sha256(cookie.encode()).hexdigest()
        assert row["refresh_token"] == "refresh" and row["id_token"] == "id"
    # the stored value doesn't work as a cookie
    assert sessions.find(row["id_hash"], background=False) is None
    for nothing in (None, "", "made-up", "\udcff"):
        assert sessions.find(nothing, background=False) is None


def test_ending_a_session_signs_out(people):
    anna, _ = people
    c, other = anna.browser(anna.pid), anna.browser(anna.pid)
    assert c.get("/api/studies").status_code == 200
    sessions.end(c.cookies[sessions.COOKIE])
    r = c.get("/api/studies")
    assert r.status_code == 401 and r.json() == SIGN_IN
    assert other.get("/api/studies").status_code == 200


@pytest.mark.parametrize("ages, status", [
    ({"last_used_at": 119 * 60}, 200), ({"last_used_at": 121 * 60}, 401),
    ({"created_at": 11.9 * 3600}, 200), ({"created_at": 12.1 * 3600}, 401),
])
def test_sessions_run_out(people, ages, status):
    anna, _ = people
    c = anna.browser(anna.pid)
    _age(**ages)
    assert c.get("/api/studies").status_code == status
    assert bool(_session()) == (status == 200)       # one that has run out is deleted when met


def test_polling_does_not_keep_a_session_alive(people):
    anna, _ = people
    c = anna.browser(anna.pid)
    _age(last_used_at=100 * 60)
    before = _session()["last_used_at"]
    assert c.get("/api/jobs", headers={"X-Background": "1"}).status_code == 200
    assert _session()["last_used_at"] == before
    assert c.get("/api/jobs").status_code == 200
    assert _session()["last_used_at"] > time.time() - 60
    _age(last_used_at=121 * 60)
    assert c.get("/api/jobs", headers={"X-Background": "1"}).status_code == 401


def test_use_is_noted_at_most_once_a_minute(people):
    anna, _ = people
    c = anna.browser(anna.pid)
    _age(last_used_at=50)
    before = _session()["last_used_at"]
    assert c.get("/api/studies").status_code == 200 and _session()["last_used_at"] == before
    _age(last_used_at=70)
    assert c.get("/api/studies").status_code == 200 and _session()["last_used_at"] > time.time() - 60


def test_a_busy_database_does_not_hold_up_a_request(people):
    """Somebody else is storing a big import: noting the session's use can wait for later."""
    anna, _ = people
    c = anna.browser(anna.pid)
    _age(last_used_at=70)
    with db.conn() as busy:
        busy.execute("BEGIN IMMEDIATE")
        started = time.time()
        assert c.get("/api/studies").status_code == 200
        assert time.time() - started < 5
    assert _session()["last_used_at"] < time.time() - 60


def test_the_check_uses_one_connection_and_not_the_servers_own_thread(people, monkeypatch):
    anna, _ = people
    c = anna.browser()
    opened, server = [], []
    real, find = db.sqlite3.connect, guard._json
    monkeypatch.setattr(db.sqlite3, "connect", lambda *a, **k: opened.append(threading.get_ident()) or real(*a, **k))

    async def json_(request):
        server.append(threading.get_ident())
        return await find(request)
    monkeypatch.setattr(guard, "_json", json_)
    # a handler that uses the database once itself
    monkeypatch.setattr(uploads, "_batch", lambda bid: uploads.incoming())
    db.execute("INSERT INTO upload_batches (id, profile_id) VALUES ('b', ?)", (anna.pid,))
    opened.clear()
    r = c.post("/api/uploads/b/import", json={"series_uid": anna.series, "study_uid": anna.study})
    assert r.status_code == 400 and r.json() == {"detail": "Nothing was uploaded"}
    assert len(opened) == 1 and server and opened[0] != server[0]


# ---- bodies that are files ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("content_type", ["application/octet-stream", "application/json", None])
def test_uploads_are_never_read_into_memory(people, monkeypatch, content_type):
    anna, bob = people
    c = anna.browser(anna.pid)
    bid = c.post("/api/uploads").json()["id"]
    assert db.one("SELECT profile_id FROM upload_batches WHERE id=?", (bid,))["profile_id"] == anna.pid

    async def whole(self):
        raise AssertionError("read a file into memory")
    headers = {} if content_type is None else {"content-type": content_type}
    body = json.dumps({"series_uid": bob.series}).encode()
    with monkeypatch.context() as mp:
        mp.setattr(Request, "body", whole)
        r = c.put(f"/api/uploads/{bid}/files", params={"path": "IM1"}, content=body, headers=headers)
        picture = c.post("/api/captures", params={"series_uid": anna.series}, content=b"x", headers=headers)
    assert r.status_code == 200 and (uploads.incoming() / bid / "IM1").read_bytes() == body
    assert picture.status_code == 415       # answered by the handler
    for call in (lambda b: b.put(f"/api/uploads/{bid}/files", params={"path": "IM2"}, content=body),
                 lambda b: b.post(f"/api/uploads/{bid}/import", json={}), lambda b: b.delete(f"/api/uploads/{bid}")):
        assert refused(call(bob.browser(bob.pid))) and refused(call(anna.browser(bob.pid)))
    assert [p.name for p in (uploads.incoming() / bid).iterdir()] == ["IM1"]


# ---- nothing gets round it -------------------------------------------------------------------------------------------

def _routes():
    contexts = getattr(routing, "iter_route_contexts", None)
    if contexts:
        return [(r, r.original_route) for r in contexts(medapp.app.routes)]
    return [(r, r) for r in medapp.app.routes]


def test_every_route_is_behind_the_check():
    for route, original in _routes():
        if isinstance(original, routing.APIRoute):
            assert route.dependant.dependencies[0].call is guard.check, route.path   # first, so before the others
            assert original.path == route.path      # the check goes by the address in the route
        else:
            assert (original.path, type(original.app)) == ("", medapp.Page)     # there once the dashboard is built


def test_the_api_is_not_listed(mv):
    for path in ("/openapi.json", "/docs", "/redoc"):
        assert api_client().get(path).status_code == 404


def test_the_page_never_serves_anything_under_api(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    (tmp_path / "api").mkdir()
    (tmp_path / "api" / "secret.json").write_text("{}")
    (tmp_path / "app.js").write_text("1")
    app = FastAPI()
    app.mount("/", medapp.Page(directory=tmp_path))
    c = TestClient(app)
    assert c.get("/app.js").status_code == 200
    for path in ("/api/secret.json", "/API/secret.json", "//api/secret.json", "/x/../api/secret.json",
                 "/x/%2e%2e/api/secret.json", "/api%2fsecret.json", "/api%5csecret.json", "/./api/secret.json"):
        assert c.get(path).status_code == 404, path


# Names the routers read that end like an id, but don't come from a request as one of our records.
NOT_RECORDS = {
    "sop_instance_uid",       # which image a mark was drawn on: stored with it, read from the scan's files
    "source_measurement_id",  # stored with a copy on another date, set by the server
    "report_id",              # an item's: ignored, the report is the one in the address
    "build_id",               # which version of the 3D surfaces the browser has
}
# The same for one router only: a new one that takes a person's number from a request has to say so.
NOT_RECORDS_IN = {"medvault.app": {"profile_id"}, "medvault.compare.api": {"profile_id", "dicom_uid"},
                  "medvault.visits": {"profile_id", "record_id"}, "medvault.mychart.api": {"profile_id"}}   # read from a row
# Parts of an address or a query that aren't ids.
PLAIN = {
    "i", "x", "y", "v", "label_map", "plane", "aligned", "normalized", "markers", "mapped", "wc", "ww", "size",
    "preset", "status", "limit", "name", "anyway", "q", "records", "error",
    "path",        # a folder on the server (/api/folders), a name inside an uploaded one, or a sign-in page
    "next", "code", "state",     # of a sign-in
    "url",         # of a hospital's website, in the open person's own list
}


def _checked_at(path):
    """The names the check looks at in a query or body sent to this address."""
    return set(guard.FIELDS) | set(guard.ROUTE_FIELDS.get(path, ()))


def _id_like(name):
    return name.endswith(("_id", "_ids", "_uid", "_uids")) or name in ("ids", "series", "earlier")


def test_the_check_knows_every_part_of_an_address_and_query():
    for route, original in _routes():
        if isinstance(original, routing.APIRoute):
            path = {p.name for p in route.dependant.path_params}
            query = {p.alias for p in route.dependant.query_params}
            body = {p.alias for p in route.dependant.body_params if _id_like(p.alias)}
            assert path <= set(guard.PATH) | {"uid"} | PLAIN, route.path
            assert query <= _checked_at(route.path) | PLAIN, route.path
            assert body <= _checked_at(route.path), route.path
            assert not route.dependant.header_params and not route.dependant.cookie_params, route.path


def _ids_read(source):
    """Every id-like name this code reads something by, with its line: x["name"], x.get("name"),
    "name" in x, a list of names, a model's field. The keys of the answers it builds don't count."""
    nodes = list(ast.walk(ast.parse(source)))
    written = {id(k) for n in nodes if isinstance(n, ast.Dict) for k in n.keys}
    written |= {id(n.slice) for n in nodes if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store)}
    names = {(n.value, n.lineno) for n in nodes if isinstance(n, ast.Constant) and id(n) not in written}
    names |= {(n.target.id, n.lineno) for n in nodes if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}
    return {(n, line) for n, line in names if isinstance(n, str) and _id_like(n)}


def test_the_scan_sees_every_way_to_read_an_id():
    found = _ids_read('b.get("a_id"); b["b_ids"]; "c_uid" in b; f(b, "d_uids")\n'
                      'b["ids"]; b.get("series"); b.pop("earlier")\n'
                      '{"out_id": 1, "ids": 2}; o["out_id"] = o["series"] = 1\n'
                      'class M(BaseModel):\n    e_id: int\n    ids: list[int]')
    assert found == {("a_id", 1), ("b_ids", 1), ("c_uid", 1), ("d_uids", 1), ("ids", 2), ("series", 2),
                     ("earlier", 2), ("e_id", 5), ("ids", 6)}


def test_the_check_knows_every_id_a_router_reads():
    """In every module that has an endpoint, whatever it is called. A name that is checked at one address
    only (guard.ROUTE_FIELDS) may be read by the function for that address and nowhere else."""
    routers = {}
    for route, original in _routes():
        if isinstance(original, routing.APIRoute):
            endpoint = inspect.unwrap(original.endpoint)
            lines, first = inspect.getsourcelines(endpoint)
            routers.setdefault(endpoint.__module__, []).append(
                (range(first, first + len(lines)), guard.ROUTE_FIELDS.get(route.path, ())))
    assert {"medvault.app", "medvault.uploads", "medvault.volume3d_api", "medvault.tags.api"} <= set(routers)
    for module, endpoints in routers.items():
        unknown = {f"{name} (line {line})" for name, line in _ids_read(inspect.getsource(sys.modules[module]))
                   if name not in set(guard.FIELDS) | NOT_RECORDS | NOT_RECORDS_IN.get(module, set())
                   and not any(line in lines and name in names for lines, names in endpoints)}
        assert not unknown, (f"{module} reads {unknown}: add it to guard.FIELDS (or ROUTE_FIELDS for this address), "
                             "or to NOT_RECORDS if it isn't a record")


def test_the_check_knows_every_id_the_assistant_reads_from_the_screen():
    screen = re.compile(r'\bctx(?:\.get\(|\[)"(\w+)"')
    for path in (ROOT / "medvault" / "assistant").glob("*.py"):
        names = set(filter(_id_like, screen.findall(path.read_text(encoding="utf-8"))))
        # profile_id is put there by run_turn, over whatever the browser sent
        assert names <= set(guard.FIELDS) | {"profile_id"}, path


# ---- settings ----------------------------------------------------------------------------------------------------------------

GOOD = {"LOGIN": True, "KEYCLOAK_URL": "http://keycloak:8080/auth", "CLIENT_SECRET": "s3cret-value",
        "PUBLIC_URL": "https://medvault.example", "SESSION_IDLE_MIN": 120, "SESSION_MAX_HOURS": 12}


def _problem(monkeypatch, docker=None, **settings):
    for name, value in settings.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.delenv("MEDVAULT_LOGIN", raising=False)
    monkeypatch.delenv("MEDVAULT_CLIENT_SECRET_FILE", raising=False)
    monkeypatch.delenv("MEDVAULT_IN_DOCKER", raising=False)
    if docker is not None:
        monkeypatch.setenv("MEDVAULT_IN_DOCKER", docker)
    try:
        config.check_login_settings()
    except config.SettingsError as e:
        assert "s3cret-value" not in str(e)
        return str(e)
    return None


@pytest.mark.parametrize("wrong, setting", [
    ({"KEYCLOAK_URL": ""}, "MEDVAULT_KEYCLOAK_URL"), ({"KEYCLOAK_URL": "keycloak:8080"}, "MEDVAULT_KEYCLOAK_URL"),
    ({"CLIENT_SECRET": ""}, "MEDVAULT_CLIENT_SECRET"),
    ({"PUBLIC_URL": "http://medvault.example"}, "MEDVAULT_PUBLIC_URL"),
    ({"PUBLIC_URL": "http://localhost.evil.example"}, "MEDVAULT_PUBLIC_URL"),
    ({"PUBLIC_URL": "medvault.example"}, "MEDVAULT_PUBLIC_URL"), ({"PUBLIC_URL": ""}, "MEDVAULT_PUBLIC_URL"),
    ({"PUBLIC_URL": "https://medvault.example/app"}, "MEDVAULT_PUBLIC_URL"),
    ({"PUBLIC_URL": "https://me:pw@medvault.example"}, "MEDVAULT_PUBLIC_URL"),
    ({"SESSION_IDLE_MIN": 0}, "MEDVAULT_SESSION_IDLE_MIN"),
    ({"SESSION_MAX_HOURS": 0}, "MEDVAULT_SESSION_MAX_HOURS"), ({"SESSION_MAX_HOURS": 25}, "MEDVAULT_SESSION_MAX_HOURS"),
])
def test_wrong_login_settings_stop_it(monkeypatch, wrong, setting):
    assert setting in _problem(monkeypatch, **{**GOOD, **wrong})


def test_right_login_settings(monkeypatch):
    assert _problem(monkeypatch, **GOOD) is None
    assert _problem(monkeypatch, **{**GOOD, "HOST": "0.0.0.0"}) is None
    for local in ("http://127.0.0.1:8765", "http://localhost:8765", "http://localhost", "https://127.0.0.1"):
        assert _problem(monkeypatch, **{**GOOD, "PUBLIC_URL": local}) is None, local


def test_without_login_other_devices_need_a_password(monkeypatch):
    for host in ("127.0.0.1", "localhost", "::1"):
        assert _problem(monkeypatch, LOGIN=False, HOST=host) is None, host
        assert not config.home_network()
    for host in ("0.0.0.0", "", "::", "192.168.1.5", "my-pc", "127.0.0.1.evil.example"):     # other devices: with a password
        for own, fine in (("", True), ("short", False), ("long enough", True)):
            assert (_problem(monkeypatch, LOGIN=False, HOST=host, HOME_PASSWORD=own) is None) == fine, (host, own)
            assert config.home_network() and home.on()
        assert _problem(monkeypatch, docker="1", LOGIN=False, HOST=host) is None and not home.on()
    assert "MEDVAULT_IN_DOCKER=1" in (ROOT / "Dockerfile").read_text(encoding="utf-8")


SHOW = ("import json; from medvault import config as c; "
        "print(json.dumps([c.LOGIN, c.PUBLIC_URL, c.KEYCLOAK_URL, c.CLIENT_SECRET, c.SESSION_IDLE_MIN, "
        "c.SESSION_MAX_HOURS])); c.check_login_settings()")


def _start(tmp_path, code=None, **env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("MEDVAULT_")}
    args = [sys.executable, "-c", code] if code else [sys.executable, str(ROOT / "run.py")]
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=120, env={
        **clean, "PYTHONDONTWRITEBYTECODE": "1", "MEDVAULT_DATA": str(tmp_path / "data"),
        "MEDVAULT_OPEN_BROWSER": "0", **env})


def test_settings_come_from_the_environment(tmp_path):
    def shown(**env):
        r = _start(tmp_path, SHOW, **env)
        return json.loads(r.stdout), r.stderr
    values, err = shown(MEDVAULT_PORT="8799")
    assert values == [False, "http://127.0.0.1:8799", "", "", 120, 12] and not err
    secret = tmp_path / "client_secret"
    secret.write_text("from-the-file\n")
    on = {"MEDVAULT_LOGIN": "1", "MEDVAULT_KEYCLOAK_URL": "http://keycloak:8080/auth/",
          "MEDVAULT_PUBLIC_URL": "https://medvault.example/"}
    values, err = shown(**on, MEDVAULT_CLIENT_SECRET_FILE=str(secret), MEDVAULT_SESSION_IDLE_MIN="30",
                        MEDVAULT_SESSION_MAX_HOURS="24")
    assert values == [True, "https://medvault.example", "http://keycloak:8080/auth", "from-the-file", 30, 24] and not err
    _, err = shown(**on, MEDVAULT_CLIENT_SECRET_FILE=str(tmp_path / "missing"))
    assert "MEDVAULT_CLIENT_SECRET_FILE" in err and "SettingsError" in err
    _, err = shown(**on, MEDVAULT_CLIENT_SECRET="x", MEDVAULT_SESSION_MAX_HOURS="a day")
    assert "MEDVAULT_SESSION_MAX_HOURS" in err and "SettingsError" in err
    for neither in ("yes", "", "true", "2"):
        values, err = shown(MEDVAULT_LOGIN=neither)
        assert values[0] is True and "SettingsError" in err and "MEDVAULT_LOGIN" in err, neither


@pytest.mark.parametrize("env, setting", [
    ({"MEDVAULT_LOGIN": "1"}, "MEDVAULT_KEYCLOAK_URL"), ({"MEDVAULT_LOGIN": "on"}, "MEDVAULT_LOGIN"),
    ({"MEDVAULT_HOST": "0.0.0.0", "MEDVAULT_HOME_PASSWORD": "short"}, "MEDVAULT_HOME_PASSWORD"),
])
def test_medvault_does_not_start_with_wrong_settings(tmp_path, env, setting):
    r = _start(tmp_path, **env)
    assert r.returncode == 1 and setting in r.stdout, r.stdout + r.stderr
    assert "Traceback" not in r.stderr and "running at" not in r.stdout
    assert not (tmp_path / "data").exists()       # stopped before touching anything
