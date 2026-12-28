"""Who the doctors in the records are: from their hospital, or from the public list of providers (made up here)."""
import pytest
import requests

from medvault import db
from medvault.records import ccda, context, providers, store
from people import api_client


def listing(npi, first, last, credential="MD", middle="", city="CINCINNATI", specialty="Family Medicine"):
    return {"number": npi, "basic": {"first_name": first, "last_name": last, "middle_name": middle, "credential": credential, "status": "A"},
            "taxonomies": [{"desc": specialty, "primary": True, "license": "35.1", "state": "OH"}],
            "addresses": [{"address_purpose": "MAILING", "address_1": "PO BOX 1"},
                          {"address_purpose": "LOCATION", "address_1": "1 MAIN ST", "city": city, "state": "OH", "postal_code": "452190000", "telephone_number": "513-555-0100"}]}


ANN, JOHNS = listing("1000000001", "ANN", "LEE", "M.D."), [listing("1000000002", "JOHN", "SMITH"), listing("1000000003", "JOHN", "SMITH", city="DAYTON")]
NURSE = listing("1000000004", "ANN", "LEE", "APRN, CNP")


@pytest.fixture
def web(mv, monkeypatch):
    asked = []

    def get(url, params, timeout):
        assert url == providers.REGISTRY
        asked.append({k: v for k, v in params.items() if k not in ("version", "enumeration_type", "limit", "use_first_name_alias")})
        some = [x for x in (ANN, NURSE, *JOHNS) if params.get("number") in (None, x["number"])
                and params.get("last_name", x["basic"]["last_name"]).upper() == x["basic"]["last_name"]
                and params.get("first_name", x["basic"]["first_name"]).upper() == x["basic"]["first_name"]]
        r = requests.Response()
        r.status_code, r._content = 200, requests.compat.json.dumps({"results": some}).encode()
        return r
    monkeypatch.setattr(providers.requests, "get", get)
    with db.conn() as c:
        for i, who in enumerate(("Ann Lee, MD", "Dr. Ann M. Lee", "John Smith, DO", "Mary Jones, MD", "Christ Hospital Lab")):
            store.add(c, 1, {"kind": "visit", "date": f"2026-01-0{5 - i}", "title": f"Visit {i}", "doctor": who, "place": "North Health", "body": "", "data": {}})
    with api_client() as c:
        c.asked = asked
        c.all = lambda: {p["key"]: p for p in c.get("/api/records/providers").json()}
        yield c


@pytest.mark.parametrize("said, key, letters", [
    ("Dr. Ann M. Lee, MD", "ann lee", {"MD"}), ("LEE, ANN M", "ann lee", set()), ("Ann Lee, M.D., PhD", "ann lee", {"MD", "PHD"}),
    ("Ann Lee PA-C", "ann lee", {"PA", "PAC", "C"}), ("Maria de la Cruz, APRN-CNP", "maria de la cruz", {"APRN", "CNP"}), ("Anh Do", "anh do", set()),
    ("The Christ Hospital Lab", None, None), ("Provider, Historical", None, None), ("Lee", None, None), ("", None, None)])
def test_a_name_is_taken_apart(said, key, letters):
    who = providers.person(said)
    assert (who and who["key"], who and who["letters"]) == (key, letters)


def test_providers_are_looked_up_and_picked(web):
    assert {k: p["records"] for k, p in web.all().items()} == {"ann lee": 2, "john smith": 1, "mary jones": 1}
    assert web.post("/api/records/providers/look-up", json={"states": ["OH"]}).json() == {"found": 1, "choose": 1, "missing": 1, "failed": 0}
    assert {"first_name": "Mary", "last_name": "Jones", "state": "OH"} in web.asked and all("Health" not in str(x) for x in web.asked)
    ann = web.all()["ann lee"]
    assert (ann["npi"], ann["source"], ann["specialty"], ann["address"], ann["phone"]) == (
        "1000000001", "name", "Family Medicine", "1 Main St, Cincinnati, OH 45219", "513-555-0100")
    assert [x["npi"] for x in web.all()["john smith"]["choose"]] == ["1000000002", "1000000003"]
    assert web.put("/api/records/providers", json={"key": "john smith", "npi": "1000000003"}).status_code == 200
    john = web.all()["john smith"]
    assert (john["npi"], john["source"], john["address"], john.get("choose")) == ("1000000003", "picked", "1 Main St, Dayton, OH 45219", None)
    assert web.put("/api/records/providers", json={"key": "ann lee", "npi": ""}).status_code == 200 and not web.all()["ann lee"]["npi"]
    assert web.put("/api/records/providers", json={"key": "ann lee", "npi": "9999999999"}).status_code == 404
    assert "Family Medicine; phone 513-555-0100" in context.overview(1)


def test_what_the_hospital_says_beats_a_guess_but_not_a_person(web):
    web.post("/api/records/providers/look-up", json={"states": ["OH"]})
    web.put("/api/records/providers", json={"key": "john smith", "npi": "1000000003"})
    with db.conn() as c:
        providers.keep(c, 1, "Ann Lee, MD", "1000000004", role="Primary Care Provider")
        providers.keep(c, 1, "John Smith, DO", "1000000002", phone="1")
    ann, john = web.all()["ann lee"], web.all()["john smith"]
    assert (ann["npi"], ann["source"], ann["role"], ann.get("specialty")) == ("1000000004", "hospital", "Primary Care Provider", None)
    assert (john["npi"], john["source"]) == ("1000000003", "picked")
    web.post("/api/records/providers/look-up", json={"states": []})      # by its number: no state is needed
    assert (web.all()["ann lee"]["specialty"], web.all()["ann lee"]["source"]) == ("Family Medicine", "hospital")


def test_several_states_are_searched_together(web, monkeypatch):
    ky = listing("1000000005", "MARY", "JONES")
    here = {"OH": [ANN, JOHNS[1]], "KY": [ANN, JOHNS[0], ky]}         # Ann works in both, and each state has a John
    monkeypatch.setattr(providers, "_ask", lambda first_name, last_name, state, use_first_name_alias: [
        x for x in here[state] if (x["basic"]["first_name"], x["basic"]["last_name"]) == (first_name.upper(), last_name.upper())])
    assert web.post("/api/records/providers/look-up", json={"states": ["OH", "KY"]}).json() == {"found": 2, "choose": 1, "missing": 0, "failed": 0}
    assert (web.all()["ann lee"]["npi"], web.all()["mary jones"]["npi"]) == ("1000000001", "1000000005")
    assert {x["npi"] for x in web.all()["john smith"]["choose"]} == {"1000000002", "1000000003"}


def test_a_registry_that_is_down_changes_nothing(web, monkeypatch):
    def down(*a, **k):
        raise requests.ConnectionError()
    monkeypatch.setattr(providers.requests, "get", down)
    assert web.post("/api/records/providers/look-up", json={"states": ["OH"]}).status_code == 502
    assert not any(p.get("npi") for p in web.all().values())


def test_a_downloaded_summary_says_who_they_are():
    doc = ccda.read(b'''<ClinicalDocument xmlns="urn:hl7-org:v3"><documentationOf><serviceEvent><performer><assignedEntity>
      <id root="2.16.840.1.113883.4.6" extension="1000000001"/><addr><streetAddressLine>1 Main St</streetAddressLine><city>Cincinnati</city><state>OH</state>
      <postalCode>45219-1234</postalCode></addr><telecom use="WP" value="tel:+1-513-555-0100"/><assignedPerson><name><given>Ann</given><family>Lee</family></name>
      </assignedPerson></assignedEntity></performer></serviceEvent></documentationOf></ClinicalDocument>''')
    assert doc["providers"] == {"Ann Lee": {"npi": "1000000001", "address": "1 Main St, Cincinnati, OH 45219", "phone": "+1-513-555-0100"}}
