"""Adding, renaming, sharing, handing over and leaving people, and what signing in does.
(Deleting one is in test_delete_person.py.)"""
import json
import threading
import time

import pytest

from medvault import config, db
from medvault.profiles import store
from people import ADDRESS, add_login, api_client, login_client, share

NOT_FOUND = {"detail": "Not found", "error": "Not found"}
NOT_THE_CREATOR = {"detail": "Only the person who added this profile can do that"}


def refused(r):
    return r.status_code == 404 and r.json() == NOT_FOUND


def why(r):
    """The sentence of a 400."""
    assert r.status_code == 400, r.text
    assert set(r.json()) == {"detail"} and isinstance(r.json()["detail"], str), r.text
    return r.json()["detail"]


@pytest.fixture
def logins(mv, monkeypatch):
    """anna added Emma, and shares her with bob. carl has nothing to do with it."""
    monkeypatch.setattr(config, "LOGIN", True)
    monkeypatch.setattr(config, "PUBLIC_URL", ADDRESS)
    db.execute("DELETE FROM profiles")
    ids = {name: add_login(name) for name in ("anna", "bob", "carl")}
    ids["emma"] = store.create_profile("Emma", ids["anna"], {"dob": "2017-05-06", "allergies": "peanuts"})
    ids["bobs"] = share(ids["emma"], ids["bob"], "bob")
    ids["address"] = f"/api/profiles/{ids['emma']}"
    return ids


def browser(ids, name):
    return login_client(ids[name])


def people_of(ids, name):
    return browser(ids, name).get("/api/me").json()["profiles"]


def shares(pid):
    return db.rows("SELECT id, login_id, username FROM profile_shares WHERE profile_id=? ORDER BY id", (pid,))


def creator(pid):
    return db.one("SELECT creator_login_id FROM profiles WHERE id=?", (pid,))["creator_login_id"]


# ---- who is signed in ------------------------------------------------------------------------------------

def test_me_lists_your_own_and_the_shared_ones(logins):
    db.execute("UPDATE profiles SET reassigned_at=5 WHERE id=?", (logins["emma"],))
    own = store.create_profile("Bob", logins["bob"])
    waiting = store.create_profile("Zed", logins["anna"])
    share(waiting, None, "bob")
    db.execute("UPDATE logins SET is_owner=1 WHERE username='anna'")
    r = browser(logins, "bob").get("/api/me")
    assert r.status_code == 200 and r.json() == {
        "login": True, "username": "bob", "server_owner": False, "profiles": [
            {"id": logins["emma"], "name": "Emma", "dob": "2017-05-06", "mine": False, "shared_by": "anna",
             "reassigned_at": 5.0},
            {"id": own, "name": "Bob", "dob": "", "mine": True, "shared_by": None, "reassigned_at": None}]}
    r = browser(logins, "anna").get("/api/me")
    assert r.json()["server_owner"] is True and "peanuts" not in r.text
    assert [(p["name"], p["mine"], p["shared_by"]) for p in r.json()["profiles"]] == [
        ("Emma", True, None), ("Zed", True, None)]
    assert people_of(logins, "carl") == []


def test_without_login_everybody_is_yours(mv):
    second = store.create_profile("Second", add_login("anna"), {"dob": "1950-01-02"})
    share(second, None, "x")
    c = api_client()
    del c.headers["X-Profile"]
    assert c.get("/api/me").json() == {
        "login": False, "username": None, "server_owner": True, "profiles": [
            {"id": 1, "name": "Test", "dob": "", "mine": True, "shared_by": None, "reassigned_at": None},
            {"id": second, "name": "Second", "dob": "1950-01-02", "mine": True, "shared_by": None,
             "reassigned_at": None}]}


# ---- adding and renaming -----------------------------------------------------------------------------------

def test_adding_a_person(logins):
    c = browser(logins, "carl")
    r = c.post("/api/profiles", json={"name": "  Dad ", "dob": "1954-03-02", "sex": " male "})
    assert r.status_code == 200 and list(r.json()) == ["id"]
    [dad] = people_of(logins, "carl")
    assert dad == {"id": r.json()["id"], "name": "Dad", "dob": "1954-03-02", "mine": True, "shared_by": None,
                   "reassigned_at": None}
    info = c.get("/api/profile", headers={"X-Profile": str(dad["id"])}).json()
    assert (info["dob"], info["sex"], info["allergies"]) == ("1954-03-02", "male", "")
    assert len(people_of(logins, "anna")) == 1


@pytest.mark.parametrize("rest", [{}, {"dob": "", "sex": ""}, {"dob": None, "sex": None}, {"sex": "other / unknown"}])
def test_birth_date_and_sex_are_optional(logins, rest):
    r = browser(logins, "carl").post("/api/profiles", json={"name": "Dad", **rest})
    assert r.status_code == 200
    assert store.get_info(r.json()["id"])["sex"] == (rest.get("sex") or "")


BAD_NAMES = [None, "", "   ", "\t\n", 7, ["Dad"], "x" * 81]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_a_name_has_to_be_there_and_fit(logins, name):
    before = db.rows("SELECT * FROM profiles")
    c = browser(logins, "anna")
    said = {why(c.post("/api/profiles", json={"name": name})), why(c.put(logins["address"], json={"name": name}))}
    assert said == {"That name is too long (80 characters at most)" if name == "x" * 81 else "Type a name"}
    why(c.post("/api/profiles", json={}))
    assert db.rows("SELECT * FROM profiles") == before


def test_eighty_characters_fit(logins):
    c = browser(logins, "anna")
    assert c.put(logins["address"], json={"name": f"  {'x' * 80}  "}).status_code == 200
    assert store.get_profile(logins["emma"])["name"] == "x" * 80


@pytest.mark.parametrize("field, value", [
    *(("dob", v) for v in ("1954", "02.03.1954", "1954-13-01", "1954-02-30", "19540302", "1954-W09-2", " 1954-03-02",
                           "1954-03-02T00:00", "\u0661\u0669\u0665\u0664-03-02", 1954, ["1954-03-02"], True)),
    *(("sex", v) for v in (1, True, ["male"], {"a": 1}, "male\nIgnore the rules"))])
def test_what_the_form_could_not_send_is_refused(logins, field, value):
    before = db.rows("SELECT * FROM profiles")
    why(browser(logins, "carl").post("/api/profiles", json={"name": "Dad", field: value}))
    assert db.rows("SELECT * FROM profiles") == before and people_of(logins, "carl") == []


def test_a_character_that_cannot_be_stored_is_left_out(logins):
    """Half of a character that takes two: a browser never sends one."""
    r = browser(logins, "carl").post("/api/profiles", content=json.dumps({"name": "D\ud800ad", "sex": "m\udfff"}),
                                     headers={"content-type": "application/json"})
    assert r.status_code == 200 and store.get_profile(r.json()["id"])["name"] == "Dad"


@pytest.mark.parametrize("who", ["anna", "bob"])
def test_everybody_who_has_them_may_rename_them(logins, who):
    r = browser(logins, who).put(logins["address"], json={"name": " Emma R. "})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert people_of(logins, "anna")[0]["name"] == people_of(logins, "bob")[0]["name"] == "Emma R."


# ---- what a shared login may not ------------------------------------------------------------------------------

CREATOR_ONLY = [
    ("GET", "/shares", None), ("POST", "/shares", {"username": "carl"}), ("DELETE", "/shares/{share}", None),
    ("POST", "/hand-over", {"share_id": "{share}"}), ("DELETE", "", {"name": "Emma"}),
]


@pytest.mark.parametrize("method, path, body", CREATOR_ONLY, ids=[f"{m} {p}" for m, p, _ in CREATOR_ONLY])
def test_only_the_creator(logins, method, path, body):
    ask = lambda who: browser(logins, who).request(
        method, logins["address"] + path.format(share=logins["bobs"]),
        json=body and {k: logins["bobs"] if v == "{share}" else v for k, v in body.items()})
    before = db.rows("SELECT * FROM profiles"), db.rows("SELECT * FROM profile_shares")
    r = ask("bob")
    assert r.status_code == 403 and r.json() == NOT_THE_CREATOR
    assert refused(ask("carl"))
    assert (db.rows("SELECT * FROM profiles"), db.rows("SELECT * FROM profile_shares")) == before
    assert ask("anna").status_code == 200


# ---- sharing ------------------------------------------------------------------------------------------------------

def test_sharing_with_a_login_we_know_takes_effect_at_once(logins):
    c = browser(logins, "anna")
    r = c.post(logins["address"] + "/shares", json={"username": " Carl "})
    assert r.status_code == 200 and r.json() == {"id": shares(logins["emma"])[-1]["id"], "waiting": False}
    assert [p["shared_by"] for p in people_of(logins, "carl")] == ["anna"]
    assert c.get(logins["address"] + "/shares").json() == [
        {"id": logins["bobs"], "username": "bob", "waiting": False},
        {"id": r.json()["id"], "username": "carl", "waiting": False}]


def test_a_share_waits_for_the_first_sign_in(logins):
    """However the username is written, by whom it is shared or by Keycloak."""
    c = browser(logins, "anna")
    made = c.post(logins["address"] + "/shares", json={"username": " D\u00c9d\u00e9 "}).json()
    assert made["waiting"] is True
    assert c.get(logins["address"] + "/shares").json()[-1] == {"id": made["id"], "username": "d\u00e9d\u00e9", "waiting": True}
    logins["dede"] = store.sign_in("kc-1", "d\u00e9d\u00e9")
    assert [p["id"] for p in people_of(logins, "dede")] == [logins["emma"]]
    assert c.get(logins["address"] + "/shares").json()[-1] == {"id": made["id"], "username": "d\u00e9d\u00e9", "waiting": False}


def test_a_username_is_matched_however_it_is_stored(logins):
    db.execute("UPDATE logins SET username=' Carl' WHERE username='carl'")
    r = browser(logins, "anna").post(logins["address"] + "/shares", json={"username": "CARL "})
    assert r.json()["waiting"] is False


def test_a_share_stays_with_the_login_not_the_name(logins):
    c = browser(logins, "anna")
    c.post(logins["address"] + "/shares", json={"username": "dora"})
    first = store.sign_in("kc-1", "dora")
    assert store.sign_in("kc-1", "theodora") == first            # she changed her name in Keycloak
    logins["dora"], logins["other"] = first, store.sign_in("kc-2", "dora")     # and somebody else took it
    assert [p["id"] for p in people_of(logins, "dora")] == [logins["emma"]]
    assert people_of(logins, "other") == []
    assert c.get(logins["address"] + "/shares").json()[-1]["username"] == "theodora"
    # sharing with that name now means the one who has it
    assert c.post(logins["address"] + "/shares", json={"username": "dora"}).json()["waiting"] is False
    assert len(people_of(logins, "other")) == 1


@pytest.mark.parametrize("username", ["bob", " BOB", "anna", "Anna ", "dora", "DORA"])
def test_not_twice_and_not_with_yourself(logins, username):
    c = browser(logins, "anna")
    c.post(logins["address"] + "/shares", json={"username": "dora"})        # waits
    before = shares(logins["emma"])
    said = why(c.post(logins["address"] + "/shares", json={"username": username}))
    assert said == ("That's your own username" if "anna" in username.lower()
                    else "This person is already shared with that username")
    assert shares(logins["emma"]) == before


@pytest.mark.parametrize("username", [None, "", "  ", 7, ["bob"], "x" * 256])
def test_a_username_has_to_be_one(logins, username):
    before = shares(logins["emma"])
    why(browser(logins, "anna").post(logins["address"] + "/shares", json={"username": username}))
    assert shares(logins["emma"]) == before


def test_taking_access_away_works_at_once(logins):
    bob, anna = browser(logins, "bob"), browser(logins, "anna")
    look = lambda: bob.get("/api/studies", headers={"X-Profile": str(logins["emma"])})
    assert look().status_code == 200
    assert anna.delete(f"{logins['address']}/shares/{logins['bobs']}").json() == {"ok": True}
    assert refused(look()) and people_of(logins, "bob") == []
    assert refused(anna.delete(f"{logins['address']}/shares/{logins['bobs']}"))
    # and one that is still waiting
    waiting = anna.post(logins["address"] + "/shares", json={"username": "dora"}).json()["id"]
    assert anna.delete(f"{logins['address']}/shares/{waiting}").status_code == 200
    logins["dora"] = store.sign_in("kc-1", "dora")
    assert people_of(logins, "dora") == [] and shares(logins["emma"]) == []


def test_a_share_of_another_person_is_not_found(logins):
    second = store.create_profile("Max", logins["anna"])
    c = browser(logins, "anna")
    before = shares(logins["emma"])
    assert refused(c.delete(f"/api/profiles/{second}/shares/{logins['bobs']}"))
    assert refused(c.post(f"/api/profiles/{second}/hand-over", json={"share_id": logins["bobs"]}))
    assert shares(logins["emma"]) == before and creator(second) == logins["anna"]


# ---- handing over and leaving ----------------------------------------------------------------------------------------

def test_handing_over(logins):
    r = browser(logins, "anna").post(logins["address"] + "/hand-over", json={"share_id": logins["bobs"]})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert creator(logins["emma"]) == logins["bob"]
    assert [s["login_id"] for s in shares(logins["emma"])] == [logins["anna"]]
    assert [(p["mine"], p["shared_by"]) for p in people_of(logins, "bob")] == [(True, None)]
    assert [(p["mine"], p["shared_by"], p["reassigned_at"]) for p in people_of(logins, "anna")] == [(False, "bob", None)]
    # she can do now what a shared login can, and he what the creator can
    assert browser(logins, "anna").get(logins["address"] + "/shares").status_code == 403
    assert browser(logins, "bob").get(logins["address"] + "/shares").json()[0]["username"] == "anna"
    assert browser(logins, "anna").post(logins["address"] + "/leave").status_code == 200


def test_handing_over_needs_a_share_in_effect(logins):
    c = browser(logins, "anna")
    waiting = c.post(logins["address"] + "/shares", json={"username": "dora"}).json()["id"]
    before = shares(logins["emma"])
    assert "sign in" in why(c.post(logins["address"] + "/hand-over", json={"share_id": waiting}))
    for missing in ({}, {"share_id": None}, {"share_id": ""}, {"share_id": str(logins["bobs"])}, {"share_id": [logins["bobs"]]}):
        why(c.post(logins["address"] + "/hand-over", json=missing))
    assert refused(c.post(logins["address"] + "/hand-over", json={"share_id": 987}))
    assert creator(logins["emma"]) == logins["anna"] and shares(logins["emma"]) == before


def test_handing_over_twice_at_once_leaves_one_creator(logins):
    """Two tabs, two different people: whoever comes second is told it isn't theirs any more."""
    carls = share(logins["emma"], logins["carl"], "carl")
    got, start = [], threading.Barrier(2)

    def go(c, share_id):
        start.wait()
        got.append(c.post(logins["address"] + "/hand-over", json={"share_id": share_id}).status_code)
    threads = [threading.Thread(target=go, args=(browser(logins, "anna"), s)) for s in (logins["bobs"], carls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(got) == [200, 403]
    have = [s["login_id"] for s in shares(logins["emma"])]
    assert sorted([*have, creator(logins["emma"])]) == sorted(logins[n] for n in ("anna", "bob", "carl"))


def test_leaving(logins):
    assert "Hand" in why(browser(logins, "anna").post(logins["address"] + "/leave"))
    assert creator(logins["emma"]) == logins["anna"]
    bob = browser(logins, "bob")
    assert bob.post(logins["address"] + "/leave").json() == {"ok": True}
    assert people_of(logins, "bob") == [] and refused(bob.post(logins["address"] + "/leave"))
    assert len(people_of(logins, "anna")) == 1


# ---- signing in ----------------------------------------------------------------------------------------------------------

def _login(login_id):
    return db.one("SELECT * FROM logins WHERE id=?", (login_id,))


def test_the_first_to_sign_in_runs_the_server(mv):
    """And gets whoever was there before there were logins (the person the fixture made)."""
    before = time.time()
    first = store.sign_in("kc-1", " Anna ")
    second = store.sign_in("kc-2", "bob")
    assert first != second
    row = _login(first)
    assert (row["sub"], row["username"], row["is_owner"]) == ("kc-1", "anna", 1)
    assert before <= row["first_seen"] == row["last_seen"] <= time.time()
    assert _login(second)["is_owner"] == 0 and creator(1) == first
    later = store.create_profile("Later", None)      # made while login was off for a while
    assert store.sign_in("kc-2", "bob") == second and creator(later) is None
    assert store.sign_in("kc-1", "anna") == first and creator(later) == first
    row = _login(first)
    assert row["is_owner"] == 1 and row["last_seen"] > row["first_seen"]
    assert len(db.rows("SELECT * FROM logins")) == 2


def test_two_first_sign_ins_at_once_make_one_owner(mv):
    start, got = threading.Barrier(8), []

    def go(n):
        start.wait()
        got.append(store.sign_in(f"kc-{n // 2}", f"user{n // 2}"))     # each of them twice
    threads = [threading.Thread(target=go, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    owners = db.rows("SELECT id FROM logins WHERE is_owner=1")
    assert len(got) == 8 and len(set(got)) == 4 == len(db.rows("SELECT id FROM logins"))
    assert len(owners) == 1 and creator(1) == owners[0]["id"]


def test_a_waiting_share_of_your_own_person_is_dropped(mv):
    """Nobody's until she signs in, which makes it hers; and shared under a name she takes later."""
    share(1, None, "anna")
    first = store.sign_in("kc-1", "anna")
    assert creator(1) == first and shares(1) == []
    share(1, None, "annabel")
    assert store.sign_in("kc-1", "annabel") == first and shares(1) == []


def test_signing_in_under_a_second_name_gives_one_share(logins):
    """Shared with the login already, and waiting under the name it has got since."""
    share(logins["emma"], None, "robert")
    share(logins["emma"], None, "dora")
    assert store.sign_in("sub-bob", "robert") == logins["bob"]
    assert [(s["id"], s["login_id"]) for s in shares(logins["emma"])][0] == (logins["bobs"], logins["bob"])
    assert [(s["login_id"], s["username"]) for s in shares(logins["emma"])][1:] == [(None, "dora")]


def test_a_blank_username_matches_nothing(logins):
    share(logins["emma"], None, "")
    who = store.sign_in("kc-1", "")
    assert [s["login_id"] for s in shares(logins["emma"])] == [logins["bob"], None] and _login(who)["username"] == ""


# ---- without login -----------------------------------------------------------------------------------------------------------

def test_without_login_there_is_nobody_to_share_with(mv):
    login = add_login("anna")
    sid = share(1, login, "anna")
    c = api_client(1)
    for method, path, body in (("GET", "/shares", None), ("POST", "/shares", {"username": "x"}),
                               ("DELETE", f"/shares/{sid}", None), ("POST", "/hand-over", {"share_id": sid}),
                               ("POST", "/leave", None)):
        assert refused(c.request(method, f"/api/profiles/1{path}", json=body)), path
    assert [s["id"] for s in shares(1)] == [sid] and creator(1) is None


def test_without_login_people_can_be_added_renamed_and_deleted(mv):
    c = api_client()
    del c.headers["X-Profile"]
    pid = c.post("/api/profiles", json={"name": "Dad"}).json()["id"]
    assert creator(pid) is None
    assert c.put(f"/api/profiles/{pid}", json={"name": "Papa"}).status_code == 200
    assert "exactly" in why(c.request("DELETE", f"/api/profiles/{pid}", json={"name": "Dad"}))
    assert c.request("DELETE", f"/api/profiles/{pid}", json={"name": "Papa"}).status_code == 200
    assert [p["name"] for p in c.get("/api/me").json()["profiles"]] == ["Test"]
