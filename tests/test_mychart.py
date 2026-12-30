"""Connecting to MyChart, with a made-up hospital that checks what Epic says it checks."""
import base64
import hashlib
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
import requests

from medvault import config, db
from medvault.mychart import epic, fhir, sync
from medvault.profiles import store as profile_store
from medvault.records import store
from people import api_client

BASE = "https://north.example/fhirproxy/api/FHIR/R4"
OAUTH = "https://north.example/fhirproxy/oauth2"
LAB, CSN = "http://loinc.org", "urn:oid:1.2.840.698084.8"


def bundle(*resources, next=None):
    return {"resourceType": "Bundle", "entry": [{"resource": r} for r in resources] + [{"resource": {"resourceType": "OperationOutcome"}}],
            "link": [{"relation": "next", "url": next}] if next else []}


def lab(id, name, value, day="2026-01-05T14:30:00Z", loinc="4548-4", **more):
    return {"resourceType": "Observation", "id": id, "status": "final", "effectiveDateTime": day,
            "code": {"text": name, "coding": [{"system": LAB, "code": loinc}]}, **(value if isinstance(value, dict) else {"valueString": value}), **more}


class Hospital:
    """Answers requests.get and requests.post the way Epic's documentation describes."""

    def __init__(self):
        self.codes, self.tokens, self.keys, self.asked, self.registers, self.down = {}, set(), {}, [], True, False
        self.refuse, self.notes = set(), {"n1": "<html><style>p{}</style><p>Headaches &amp; nausea.</p><ul><li>Keep a diary</li></ul></html>"}
        self.knows, self.returns = {"medvault-at-epic"}, epic.return_url()
        self.patient = {"resourceType": "Patient", "id": "P1", "birthDate": "2015-03-01", "name": [{"use": "official", "text": "Emma Test"}]}
        self.medicines = [("ibuprofen 200 mg tablet", "active", "2026-01-01"), ("amoxicillin 250 mg", "completed", "2025-02-01")]

    def answer(self, body, status=200, kind="application/fhir+json"):
        r = requests.Response()
        r.status_code, r._content = status, body if isinstance(body, bytes) else json.dumps(body).encode()
        r.headers["Content-Type"] = kind
        return r

    def token(self):
        t = f"token-{len(self.tokens)}"
        self.tokens.add(t)
        return self.answer({"access_token": t, "token_type": "Bearer", "expires_in": 3600, "patient": "P1"})

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
        if self.down:
            raise requests.ConnectionError()
        if url.startswith((f"{OAUTH}/authorize?", "https://fhir.epic.com/authorize?")):
            asked = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
            if asked["client_id"] not in self.knows:
                return self.answer(b"<title>OAuth2 Error</title>", kind="text/html")
            r = self.answer(b"", 302)
            r.headers["Location"] = f"https://north.example/login?ticket=1{'' if asked['redirect_uri'] == self.returns else '&error=4'}"
            return r
        if url == f"{epic.SANDBOX['base']}/.well-known/smart-configuration":
            return self.answer({"authorization_endpoint": "https://fhir.epic.com/authorize", "token_endpoint": "https://fhir.epic.com/token"})
        if url == epic.HOSPITALS:
            return self.answer({"entry": [{"resource": {"id": "h1", "name": "North Health", "address": f"{BASE}/"}},
                                          {"resource": {"id": "h2", "name": "South Clinic", "address": "https://south.example/api/FHIR/R4"}}]})
        if url == f"{BASE}/.well-known/smart-configuration":
            return self.answer({"authorization_endpoint": f"{OAUTH}/authorize", "token_endpoint": f"{OAUTH}/token"})
        if url.startswith("https://south.example/"):
            raise requests.ConnectionError()
        assert url.startswith(BASE + "/"), url       # the token never goes anywhere else
        if headers["Authorization"].removeprefix("Bearer ") not in self.tokens:
            return self.answer({}, 401)
        path = url[len(BASE) + 1:]
        self.asked.append(path)
        if path.split("?")[0] in self.refuse:
            return self.answer({}, 403)
        return self.page(path, params or {})

    def page(self, path, params):
        assert params.get("patient", "P1") == "P1"
        if path == "Patient/P1":
            return self.answer(self.patient)
        if path.startswith("Binary/"):
            return self.answer(self.notes[path[7:]].encode(), kind="text/html")
        if path == "Observation" and params["category"] == "laboratory":
            return self.answer(bundle(lab("o1", "Hemoglobin A1c", {"valueQuantity": {"value": 5.90, "unit": "%"}},
                                          referenceRange=[{"low": {"value": 4.0}, "high": {"value": 5.6}}],
                                          interpretation=[{"coding": [{"code": "H"}]}]),
                                      # a link that names the server differently, as behind a hospital's proxy
                                      next="https://inside.north.example/x/api/FHIR/R4/Observation?page=2"))
        if path == "Observation?page=2":
            return self.answer(bundle(lab("o2", "Impression", "No fracture is seen. " * 10), lab("o3", "Strep test", "Negative", loinc="6557-3"),
                                      lab("o4", "Potassium", {}, loinc="2823-3")))
        if path == "Observation" and params["category"] == "vital-signs":
            return self.answer(bundle({"resourceType": "Observation", "id": "v1", "status": "final", "effectiveDateTime": "2026-01-05", "code": {"text": "BP"},
                                       "component": [{"code": {"text": "Systolic"}, "valueQuantity": {"value": 110, "unit": "mm[Hg]"}},
                                                     {"code": {"text": "Diastolic"}, "valueQuantity": {"value": 70, "unit": "mm[Hg]"}}]}))
        if path == "Encounter":
            return self.answer(bundle(
                {"resourceType": "Encounter", "id": "e1", "status": "finished", "type": [{"text": "Office Visit"}], "identifier": [{"system": CSN, "value": "77"}],
                 "period": {"start": "2026-01-06T01:30:00Z"}, "participant": [{"individual": {"display": "Kim Ray", "reference": "RelatedPerson/r1"}},
                     {"individual": {"display": "Ann Lee, MD", "reference": "Practitioner/dr1"}}, {"individual": {"display": "Bob Ray, RN"}}],
                 "location": [{"location": {"display": "North Clinic"}}], "reasonCode": [{"text": "Headache"}]},
                {"resourceType": "Encounter", "id": "e2", "status": "cancelled", "type": [{"text": "Office Visit"}]}))
        if path == "DocumentReference" and "type" in params:
            return self.answer(bundle({"resourceType": "DocumentReference", "id": "s1", "content": [{"attachment": {"contentType": "application/xml", "url": "Binary/sum"}}]}) if self.notes.get("sum") else {}, 200 if self.notes.get("sum") else 403)
        if path == "DocumentReference" and params.get("category") == "summary-document":
            return self.answer({}, 403)
        if path == "DocumentReference":
            return self.answer(bundle(*({"resourceType": "DocumentReference", "id": id, "status": "current", "type": {"text": "Progress Notes"}, "date": "2025-01-05T15:00:00Z",
                                         "context": {"encounter": [{"reference": f"{BASE}/Encounter/e1"}]},
                                         "author": [{"display": "Ann Lee, MD"}], "content": [
                                             {"attachment": {"contentType": "text/rtf", "url": "Binary/rtf"}},
                                             {"attachment": {"contentType": "text/html", "url": f"Binary/{id}"}}]} for id in self.notes)))
        if path == "DiagnosticReport":
            return self.answer(bundle(
                {"resourceType": "DiagnosticReport", "id": "d1", "status": "final", "code": {"text": "Diabetes panel"}, "result": [{"reference": "Observation/o1"}]},
                {"resourceType": "DiagnosticReport", "id": "d2", "status": "final", "code": {"text": "XR KNEE LEFT"}, "effectiveDateTime": "2026-01-05",
                 "result": [{"reference": f"{BASE}/Observation/o2"}]}))
        if path == "MedicationRequest":
            return self.answer(bundle(*({"resourceType": "MedicationRequest", "id": f"m{i}", "status": status, "medicationReference": {"display": name}, "authoredOn": day,
                                         "dosageInstruction": [{"text": "1 tablet as needed"}]} for i, (name, status, day) in enumerate(self.medicines))))
        if path == "AllergyIntolerance":
            return self.answer(bundle({"resourceType": "AllergyIntolerance", "id": "a1", "code": {"text": "Penicillin"}, "clinicalStatus": {"coding": [{"code": "active"}]},
                                       "reaction": [{"manifestation": [{"text": "Hives"}], "severity": "moderate"}]}))
        if path == "Condition" and params["category"] == "problem-list-item":
            return self.answer(bundle({"resourceType": "Condition", "id": "c1", "code": {"text": "Asthma"}, "onsetDateTime": "2020-05-01", "clinicalStatus": {"coding": [{"code": "active"}]}}))
        if path == "Immunization":
            return self.answer(bundle({"resourceType": "Immunization", "id": "i1", "status": "completed", "vaccineCode": {"text": "Influenza"}, "occurrenceDateTime": "2025-10-01"}))
        if path == "Procedure":
            return self.answer(bundle({"resourceType": "Procedure", "id": "p1", "status": "completed", "code": {"text": "Tonsillectomy"}, "performedPeriod": {"start": "2021-04-02"}}))
        if path == "CareTeam":
            return self.answer(bundle({"resourceType": "CareTeam", "id": "t1", "status": "active", "participant": [
                {"role": [{"text": "Primary Care Provider"}], "member": {"display": "Bo Ray, DO", "reference": "Practitioner/dr2"}}]}))
        if path in ("Practitioner/dr1", "Practitioner/dr2"):
            return self.answer({"resourceType": "Practitioner", "id": path[-3:], "identifier": [{"system": "http://hl7.org/fhir/sid/us-npi", "value": f"100000000{path[-1]}"}]})
        if path == "PractitionerRole?practitioner=dr1":
            return self.answer(bundle({"resourceType": "PractitionerRole", "id": "r1", "specialty": [{"text": "Neurology"}], "location": [{"reference": "Location/l1"}]}))
        if path == "PractitionerRole?practitioner=dr2":
            return self.answer(bundle())
        if path == "Location/l1":
            return self.answer({"resourceType": "Location", "id": "l1", "telecom": [{"system": "phone", "value": "937-555-0100"}],
                                "address": {"line": ["1 Main St"], "city": "Springfield", "state": "OH", "postalCode": "45501"}})
        if path == "Coverage":
            return self.answer(bundle({"resourceType": "Coverage", "id": "k1", "status": "active", "subscriberId": "X12", "payor": [{"display": "Good Health Plan"}],
                                       "period": {"start": "2025-01-01", "end": "2025-12-31"}, "class": [{"type": {"text": "Group"}, "value": "77"}]}))
        return self.answer({}, 404)

    def post(self, url, data=None, json=None, headers=None, timeout=None):
        if self.down:
            raise requests.ConnectionError()
        if url == f"{OAUTH}/register":
            used = headers["Authorization"].removeprefix("Bearer ")
            assert used in self.tokens and json["software_id"] == "medvault-at-epic"
            if not self.registers:
                return self.answer({}, 404)
            self.tokens.discard(used)       # it works once
            own = f"own-{len(self.keys)}"
            self.keys[own] = jwt.PyJWK(json["jwks"]["keys"][0], algorithm="RS384").key
            return self.answer({"client_id": own}, 201)
        assert url == f"{OAUTH}/token"
        if data["grant_type"] == "authorization_code":
            challenge = base64.urlsafe_b64encode(hashlib.sha256(data["code_verifier"].encode()).digest()).decode().rstrip("=")
            asked = self.codes.pop(data["code"], None)
            good = asked and asked["code_challenge"] == challenge and asked["redirect_uri"] == data["redirect_uri"] and data["client_id"] == "medvault-at-epic"
            return self.token() if good else self.answer({"error": "invalid_grant"}, 400)
        if data["client_id"] not in self.keys:
            return self.answer({"error": "invalid_client"}, 400)
        said = jwt.decode(data["assertion"], self.keys[data["client_id"]], algorithms=["RS384"], audience=url)
        assert said["iss"] == said["sub"] == data["client_id"] and said["jti"] and said["exp"] - said["iat"] <= 300
        return self.token()

    def sign_in(self, url):
        """Somebody types their password on the hospital's page and presses Allow. What the browser comes back with."""
        assert url.startswith(f"{OAUTH}/authorize?")
        asked = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert asked["aud"] == BASE and asked["client_id"] == "medvault-at-epic" and asked["redirect_uri"] == epic.return_url()
        self.codes["c1"] = asked
        return {"state": asked["state"], "code": "c1"}


@pytest.fixture
def web(mv, monkeypatch):
    north = Hospital()
    monkeypatch.setattr(epic, "requests", SimpleNamespace(get=north.get, post=north.post, RequestException=requests.RequestException))
    monkeypatch.setattr(epic, "_list", {"at": 0.0, "hospitals": []})
    monkeypatch.setattr(sync, "_tokens", {})
    monkeypatch.setattr(sync._q, "put", sync.fetch)         # at once, not in the background
    monkeypatch.setattr(config, "EPIC_CLIENT_ID", "medvault-at-epic")
    monkeypatch.setattr(config, "EPIC_SANDBOX_CLIENT_ID", "")
    profile_store.set_info(1, {"dob": "2015-03-01"})
    with api_client() as c:
        c.north = north
        c.start = lambda: north.sign_in(c.post("/api/mychart/connect", json={"hospital": "h1", "zone": "America/New_York"}).json()["url"])
        c.connect = lambda: c.post("/api/mychart/finish", json=c.start()).json()
        c.link = lambda: c.get("/api/mychart").json()["links"][0]
        c.all = lambda kind=None: [r for r in c.get("/api/records").json()["records"] if kind in (None, r["kind"])]
        yield c


def test_connecting_brings_everything_in(web):
    assert [h["name"] for h in web.get("/api/mychart/hospitals", params={"q": "nor"}).json()["hospitals"]] == ["North Health"]
    assert web.connect() == {"person": 1, "hospital": "North Health", "question": None}
    link = web.link()
    assert link["status"] == "done" and link["message"] == "14 new records" and link["lasting"] and link["synced_at"]
    got = {(r["kind"], r["title"]): r for r in web.all()}
    visit = got["visit", "Office Visit"]        # half past eight in the evening of the 5th, where the patient is
    assert (visit["date"], visit["doctor"], visit["place"], visit["data"]) == ("2026-01-05", "Ann Lee, MD", "North Clinic", {"about": ["Headache"], "with": ["Bob Ray, RN"], "visit": "e1"})
    a1c = got["lab", "Hemoglobin A1c"]["data"]
    assert (a1c["value"], a1c["unit"], a1c["range"], a1c["flag"], a1c["panel"], a1c["loinc"]) == ("5.9", "%", "4.0 - 5.6", "high", "Diabetes panel", "4548-4")
    assert got["lab", "Strep test"]["data"]["value"] == "Negative" and ("lab", "Potassium") not in got
    assert got["test", "XR KNEE LEFT"]["body"].startswith("No fracture") and ("test", "Impression") not in got
    assert got["note", "Progress Notes"]["body"] == "Headaches & nausea.\n- Keep a diary"
    assert got["vital", "BP"]["data"]["value"] == "110/70" and got["vital", "BP"]["data"]["unit"] == "mmHg"
    assert got["medication", "ibuprofen 200 mg tablet"]["data"]["state"] == "current" and got["medication", "amoxicillin 250 mg"]["data"]["state"] == "past"
    assert got["allergy", "Penicillin"]["data"]["reaction"] == "Hives" and got["condition", "Asthma"]["date"] == "2020-05-01"
    assert ("vaccine", "Influenza") in got and got["procedure", "Tonsillectomy"]["date"] == "2021-04-02"
    assert not any(r["by_ai"] for r in got.values())
    # the hospital says which visit the note is from, though its date is another; the rest is by the day
    assert (got["note", "Progress Notes"]["visit_id"], got["note", "Progress Notes"]["visit_by"]) == (visit["id"], "hospital")
    assert {(got[k]["visit_id"], got[k]["visit_by"]) for k in (("test", "XR KNEE LEFT"), ("vital", "BP"))} == {(visit["id"], "day")}
    assert got["procedure", "Tonsillectomy"]["visit_id"] is visit["visit_id"] is None


def test_records_from_before_learn_which_visit_they_belong_to(web):
    web.connect()
    db.execute("UPDATE records SET data=json_remove(data, '$.visit')")
    note, = web.all("note")
    assert note["visit_id"] is None and note["body"]
    web.north.asked.clear()
    web.post(f"/api/mychart/{web.link()['id']}/fetch", json={})
    again, = web.all("note")
    assert again["visit_by"] == "hospital" and again["body"] == note["body"] and "Binary/n1" not in web.north.asked


def test_the_page_never_gets_what_opens_the_records(web):
    web.connect()
    row = db.one("SELECT * FROM mychart_links")
    assert "PRIVATE KEY" in row["private_key"] and row["state"] is None and row["verifier"] is None
    text = web.get("/api/mychart").text
    assert "PRIVATE" not in text and row["client_id"] not in text and "token" not in text


def test_a_day_later_it_looks_again(web):
    web.connect()
    assert sync.due() == []
    first = web.link()["id"]
    assert sync.due(time.time() + sync.DAY + 60) == [first]
    web.north.tokens.clear()                    # an hour later it has run out
    web.north.asked.clear()
    web.north.notes["n2"] = "<p>Better now.</p>"
    web.north.medicines = [("ibuprofen 200 mg tablet", "completed", "2026-01-01"), ("cetirizine 10 mg", "active", "2026-02-01")]
    assert web.post(f"/api/mychart/{first}/fetch", json={}).json() == {"ok": True}
    assert web.link()["message"] == "2 new records and 1 updated record"        # the ibuprofen has ended
    assert "Binary/n2" in web.north.asked and "Binary/n1" not in web.north.asked       # an old note isn't fetched twice
    assert {r["title"]: r["data"]["state"] for r in web.all("medication")} == {
        "ibuprofen 200 mg tablet": "past", "cetirizine 10 mg": "current", "amoxicillin 250 mg": "past"}


def test_what_somebody_changed_or_deleted_here_stays_that_way(web):
    web.connect()
    note, asthma = web.all("note")[0]["id"], web.all("condition")[0]["id"]
    web.delete(f"/api/records/{note}")
    web.put(f"/api/records/{asthma}", json={"title": "Asthma, mild"})
    web.post(f"/api/mychart/{web.link()['id']}/fetch", json={})
    assert not web.all("note") and [r["title"] for r in web.all("condition")] == ["Asthma, mild"]
    assert web.link()["message"] == "Nothing new"


def test_somebody_elses_mychart_is_only_read_after_a_yes(web):
    web.north.patient |= {"birthDate": "1980-02-02", "name": [{"family": "Test", "given": ["Carl"]}]}
    assert web.connect()["question"].startswith("These records are about Carl Test, born 1980-02-02. Add them")
    assert web.link()["status"] == "asking" and not web.all() and web.north.asked == ["Patient/P1"]
    web.post(f"/api/mychart/{web.link()['id']}/fetch", json={})
    assert web.link()["status"] == "done" and len(web.all()) == 14


def test_a_hospital_that_only_lets_it_look_once(web):
    web.north.registers = False
    web.connect()
    link = web.link()
    assert link["status"] == "done" and not link["lasting"] and len(web.all()) == 14 and sync.due(time.time() * 2) == []


def test_permission_that_has_run_out(web):
    web.connect()
    web.north.keys.clear()
    web.north.tokens.clear()
    web.post(f"/api/mychart/{web.link()['id']}/fetch", json={})
    assert web.link()["status"] == "signed out" and "Connect again" in web.link()["message"] and len(web.all()) == 14
    assert sync.due(time.time() * 2) == [] and web.post(f"/api/mychart/{web.link()['id']}/fetch", json={}).status_code == 409
    web.connect()               # the same connection, with a new key
    assert len(web.get("/api/mychart").json()["links"]) == 1 and web.link()["status"] == "done"


def test_what_isnt_shared_is_named_and_the_rest_comes(web):
    web.north.refuse = {"DocumentReference", "Condition"}
    web.connect()
    assert web.link()["message"] == "12 new records. MyChart didn't share: doctors' notes, conditions" and web.link()["status"] == "done"


def test_a_server_that_is_down_is_asked_again_tomorrow(web):
    web.connect()
    web.north.down = True
    web.post(f"/api/mychart/{web.link()['id']}/fetch", json={})
    assert web.link()["status"] == "error" and sync.due(time.time() + sync.DAY + 60) == [web.link()["id"]]
    assert web.post("/api/mychart/connect", json={"hospital": "h1"}).status_code == 502


def test_a_sign_in_works_once_and_only_as_started(web):
    back = web.start()
    assert web.post("/api/mychart/finish", json={**back, "state": "x"}).status_code == 404
    assert web.post("/api/mychart/finish", json=back).status_code == 200
    assert web.post("/api/mychart/finish", json=back).status_code == 404
    back = web.start()
    assert web.post("/api/mychart/finish", json={**back, "code": "wrong"}).status_code == 502
    assert len(web.get("/api/mychart").json()["links"]) == 1       # the first one; nothing is left of the other
    assert db.one("SELECT COUNT(*) n FROM mychart_links")["n"] == 1


@pytest.mark.parametrize("records,left", [("false", 14), ("true", 0)])
def test_disconnecting(web, records, left):
    web.connect()
    key = db.one("SELECT private_key FROM mychart_links")["private_key"]
    web.delete(f"/api/mychart/{web.link()['id']}?records={records}")
    assert web.get("/api/mychart").json()["links"] == [] and len(web.all()) == left
    assert key.split("\n")[3].encode() not in config.DB_PATH.read_bytes()


def test_a_visit_is_the_same_one_as_in_a_downloaded_summary(web):
    web.connect()
    from test_records import summary
    file = summary().replace(b'<id root="1.2" extension="77"/>', b'<id root="1.2.840.698084.8" extension="77"/>')
    web.post("/api/records/files", params={"name": "x.xml"}, content=file)
    assert len(web.all("visit")) == 1


def test_where_the_browser_returns_to(web, monkeypatch):
    got = web.get("/api/mychart").json()
    assert got["paste"] and got["return_url"].startswith("https://localhost:") and got["return_url"].endswith("/mychart/callback")
    monkeypatch.setattr(config, "PUBLIC_URL", "https://medvault.example")
    got = web.get("/api/mychart").json()
    assert not got["paste"] and got["return_url"] == "https://medvault.example/mychart/callback"
    r = web.get("/mychart/callback", params={"code": "a b", "state": "s"}, follow_redirects=False)
    assert r.headers["location"] == "https://medvault.example/#mychart?code=a+b&state=s&error="


def test_without_a_number_from_epic(web, monkeypatch):
    monkeypatch.setattr(config, "EPIC_CLIENT_ID", "")
    assert not web.get("/api/mychart").json()["ready"] and web.get("/api/mychart/hospitals").json()["hospitals"] == []
    monkeypatch.setattr(config, "EPIC_SANDBOX_CLIENT_ID", "x")
    assert [h["id"] for h in web.get("/api/mychart/hospitals").json()["hospitals"]] == ["sandbox"]


def test_the_last_page_opened_with_http_goes_on_to_medvault(web):
    """What changing https to http in the browser's address bar comes down to."""
    r = web.get("/mychart/callback?code=abc&state=xyz", headers={"Host": "localhost:8765"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"{config.PUBLIC_URL}/#mychart?code=abc&state=xyz")


ID, ID2 = "d45049c3-3441-40ef-ab4d-b9cd86a17225", "11111111-2222-4333-8444-555555555555"


def test_the_setup_saves_the_ids_and_sees_when_epic_knows_them(web, monkeypatch):
    monkeypatch.setattr(config, "EPIC_CLIENT_ID", "")
    assert web.get("/api/mychart/setup").json() == {w: {"id": "", "fixed": False, "known": None} for w in ("sandbox", "production")}
    assert web.put("/api/mychart/setup", json={"sandbox": f" {ID.upper()} "}).status_code == 200
    assert web.get("/api/mychart/setup").json()["sandbox"] == {"id": ID, "fixed": False, "known": "no"}
    web.north.knows, web.north.returns = {ID, ID2}, "https://typo.example"
    assert web.get("/api/mychart/setup").json()["sandbox"]["known"] == "address"
    web.north.returns = epic.return_url()
    assert web.get("/api/mychart/setup").json()["sandbox"]["known"] == "yes"
    got = web.get("/api/mychart").json()
    assert got["trying"] and not got["ready"]
    web.put("/api/mychart/setup", json={"production": ID2})
    production = web.get("/api/mychart/setup").json()["production"]       # the other hospital isn't there
    assert (production["known"], production["yes"], production["asked"]) == ("yes", 1, 1) and web.get("/api/mychart").json()["ready"]
    web.north.down = True
    assert web.get("/api/mychart/setup").json()["sandbox"]["known"] == "unsure"


def test_the_setup_refuses_what_isnt_an_id(web):
    for body in ({"sandbox": "hello"}, {"sandbox": 5}, {"production": ID}):       # the last one is in the settings file
        assert web.put("/api/mychart/setup", json=body).status_code == 400
    assert web.put("/api/mychart/setup", json={"sandbox": ID}).status_code == 200
    assert web.get("/api/mychart/setup").json()["production"]["fixed"]


def test_a_hospital_that_isnt_ready_yet_is_watched_until_it_is(web):
    web.north.knows = set()
    for _ in range(2):      # picking it twice is waiting for it once
        assert web.post("/api/mychart/connect", json={"hospital": "h1"}).json() == {"waiting": True}
    link, = web.get("/api/mychart").json()["links"]
    assert (link["hospital"], link["status"]) == ("North Health", "waiting")
    assert sync.waiting() == [] and sync.waiting(time.time() + sync.LOOK_S + 1) == [link["id"]] and sync.due() == []
    look = lambda: web.post(f"/api/mychart/{link['id']}/fetch", json={}).status_code == 200 and web.get("/api/mychart").json()["links"][0]
    assert look()["message"] == sync.NOT_YET
    db.execute("UPDATE mychart_links SET created_at=created_at-3*86400")
    assert "Ready for Production" in look()["message"] and epic.return_url() in look()["message"]
    web.north.down = True
    assert look()["status"] == "waiting"
    web.north.down, web.north.knows = False, {"medvault-at-epic"}
    assert look()["status"] == "ready"
    assert "url" in web.post("/api/mychart/connect", json={"hospital": link["base"]}).json()      # the button next to it
    web.connect()
    assert [x["status"] for x in web.get("/api/mychart").json()["links"]] == ["done"]


def test_a_wrong_return_address_is_said(web):
    web.north.knows, web.north.returns = {"medvault-at-epic"}, "https://typo.example"
    assert epic.return_url() in web.post("/api/mychart/connect", json={"hospital": "h1"}).json()["detail"]


def test_a_link_out_of_the_hospital_is_not_followed():
    server = epic.Server({"base": BASE, "patient": "P1", "client_id": ""}, {"access_token": "t"})
    assert server._at("https://elsewhere.example/api/FHIR/R4/Binary/1") == f"{BASE}/Binary/1"
    with pytest.raises(epic.Refused):
        server._at("https://elsewhere.example/steal")


def test_days_and_text():
    r = fhir.Reader(None, "North", "America/New_York")
    assert [r.day(x) for x in ("2026-01-06T01:30:00Z", "2026-01-06", "2026-01", "", None, "soon")] == ["2026-01-05", "2026-01-06", "2026-01", "", "", ""]
    assert fhir.zone("Nowhere/Land").key == "UTC"
    assert fhir.plain(b"<table><tr><td>A</td><td>1</td></tr><tr><td>B</td><td>2</td></tr></table><script>x</script>") == "A | 1\nB | 2"
    assert store.key_of({"kind": "note", "title": "x", "date": "", "id": "n1", "data": {}, "doctor": ""}) == "note|n1"


def test_providers_and_everything_else_come_along(web):
    web.connect()
    ann, bo = (next(p for p in web.get("/api/records/providers").json() if p["key"] == k) for k in ("ann lee", "bo ray"))
    assert (ann["npi"], ann["source"], ann["specialty"], ann["address"], ann["phone"]) == (
        "1000000001", "hospital", "Neurology", "1 Main St, Springfield, OH 45501", "937-555-0100")
    assert (bo["npi"], bo["role"], bo["records"]) == ("1000000002", "Primary Care Provider", 0)
    plan = next(r for r in web.get("/api/records").json()["records"] if r["kind"] == "other")
    assert (plan["title"], plan["date"], plan["data"]["what"]) == ("Good Health Plan", "2025-01-01", "Insurance")
    assert plan["body"] == "Status: active\nSubscriber id: X12\nPayor: Good Health Plan\nPeriod: 2025-01-01 to 2025-12-31\nClass: type: Group, value: 77"


def test_a_refusal_costs_only_what_was_refused(web, monkeypatch, caplog):
    h, usual = web.north, web.north.page
    plans = []

    def page(path, params):
        if path == "Location/l1":
            return h.answer({"resourceType": "OperationOutcome", "issue": [{"details": {"text": "The resource was not found."}, "diagnostics": "P1"}]}, 404)
        if path == "CarePlan":
            plans.append(params["category"])
            return h.answer(bundle({"resourceType": "CarePlan", "id": "c9", "status": "active", "title": "Headache plan"}))
        return usual(path, params)
    monkeypatch.setattr(h, "page", page)
    caplog.set_level("INFO")
    web.connect()
    ann = next(p for p in web.get("/api/records/providers").json() if p["key"] == "ann lee")
    assert (ann["npi"], ann["specialty"], ann.get("address")) == ("1000000001", "Neurology", None)
    assert "a provider's office: The hospital's server said no (404) The resource was not found." in caplog.text and "P1" not in caplog.text
    assert len(plans) == 3 and [r["title"] for r in web.get("/api/records").json()["records"] if r["title"] == "Headache plan"] == ["Headache plan"]


def test_anything_can_be_asked_for(web):
    web.connect()
    at = f"/api/mychart/{web.link()['id']}/fhir"
    assert [x["id"] for x in web.get(f"{at}/Coverage").json()] == ["k1"]
    assert web.get(f"{at}/Patient").json()["birthDate"] == "2015-03-01"
    assert web.get(f"{at}/Location/l1").json()["id"] == "l1"
    assert web.get(f"{at}/Binary/n1").headers["content-disposition"] == "attachment"
    assert web.get(f"{at}/Goal").status_code == 502         # this hospital says no
    assert web.get(f"{at}/Location/../../secret").status_code in (400, 404) and web.get(f"{at}/https://else.example/x").status_code == 400


def test_a_new_id_starts_the_wait_over(web):
    link = sync.wait_for(1, {"name": "North Health", "base": BASE})
    db.execute("UPDATE mychart_links SET status='ready', created_at=1 WHERE id=?", (link,))
    config.EPIC_CLIENT_ID = ""          # the fixture puts it back
    assert web.put("/api/mychart/setup", json={"production": "d45049c3-3441-40ef-ab4d-b9cd86a17225"}).json() == {"ok": True}
    x = db.one("SELECT status, created_at FROM mychart_links WHERE id=?", (link,))
    assert x["status"] == "waiting" and x["created_at"] > 1


def test_the_summary_brings_the_visits_to_come(web, monkeypatch):
    from test_upcoming_visits import day, of
    web.connect()
    assert "didn't share" not in web.link()["message"]           # most hospitals won't: nothing to tell about
    monkeypatch.setitem(web.north.notes, "sum", "")
    real = web.north.get
    text = of(day(0), (day(20), "90", "Follow-up"))
    web.north.notes["sum"] = text.decode()
    monkeypatch.setattr(epic.requests, "get", real)
    web.post(f"/api/mychart/{web.link()['id']}/fetch", json={})
    v, = [r for r in web.all("visit") if r["date"] > day(0)]
    assert (v["title"], v["date"], v["data"]["time"]) == ("Follow-up", day(20), "14:30")
    assert len(web.all("lab")) == 2                              # the rest of the summary isn't taken a second time


def test_what_another_hospital_has_too_stays_as_it_is(web):
    web.connect()
    first = db.one("SELECT * FROM mychart_links")
    second = db.insert_for_profile("mychart_links", {**{k: v for k, v in first.items() if k != "id"}, "hospital": "South Clinic"})
    assert web.link()["message"] == "14 new records"
    db.execute("UPDATE records SET body='' WHERE kind='note'")
    for link in (second, first["id"], second):
        sync.fetch(link)
    shot, = web.all("vaccine")
    assert shot["place"] == "North Health" and web.all("note")[0]["body"]        # only what was missing came from the other one
    assert {x["id"]: x["message"] for x in web.get("/api/mychart").json()["links"]} == {first["id"]: "Nothing new", second: "Nothing new"}


def test_what_has_changed_is_counted(web):
    web.connect()
    sync.fetch(web.link()["id"])
    assert web.link()["message"] == "Nothing new"
    web.north.medicines[0] = ("ibuprofen 200 mg tablet", "completed", "2026-01-01")
    sync.fetch(web.link()["id"])
    assert web.link()["message"] == "1 updated record"
