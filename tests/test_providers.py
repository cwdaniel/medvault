"""Who the doctors in the records are: from their hospital, or from the public list of providers (made up here)."""
import pytest
import requests

from medvault import db
from medvault.records import ccda, context, providers, public, store
from people import api_client


def listing(npi, first, last, credential="MD", middle="", city="SPRINGFIELD", specialty="Family Medicine"):
    return {"number": npi, "basic": {"first_name": first, "last_name": last, "middle_name": middle, "credential": credential, "status": "A"},
            "taxonomies": [{"desc": specialty, "primary": True, "license": "35.1", "state": "OH"}],
            "addresses": [{"address_purpose": "MAILING", "address_1": "PO BOX 1"},
                          {"address_purpose": "LOCATION", "address_1": "1 MAIN ST", "city": city, "state": "OH", "postal_code": "455010000", "telephone_number": "937-555-0100"}]}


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
        for i, who in enumerate(("Ann Lee, MD", "Dr. Ann M. Lee", "John Smith, DO", "Mary Jones, MD", "North Hospital Lab")):
            store.add(c, 1, {"kind": "visit", "date": f"2026-01-0{5 - i}", "title": f"Visit {i}", "doctor": who, "place": "North Health", "body": "", "data": {}})
    with api_client() as c:
        c.asked = asked
        c.all = lambda: {p["key"]: p for p in c.get("/api/records/providers").json()}
        yield c


@pytest.mark.parametrize("said, key, letters", [
    ("Dr. Ann M. Lee, MD", "ann lee", {"MD"}), ("LEE, ANN M", "ann lee", set()), ("Ann Lee, M.D., PhD", "ann lee", {"MD", "PHD"}),
    ("Ann Lee PA-C", "ann lee", {"PA", "PAC", "C"}), ("Maria de la Cruz, APRN-CNP", "maria de la cruz", {"APRN", "CNP"}), ("Anh Do", "anh do", set()),
    ("The North Hospital Lab", None, None), ("Provider, Historical", None, None), ("Lee", None, None), ("", None, None)])
def test_a_name_is_taken_apart(said, key, letters):
    who = providers.person(said)
    assert (who and who["key"], who and who["letters"]) == (key, letters)


def test_providers_are_looked_up_and_picked(web):
    assert {k: p["records"] for k, p in web.all().items()} == {"ann lee": 2, "john smith": 1, "mary jones": 1}
    assert web.post("/api/records/providers/look-up", json={"states": ["OH"]}).json() == {"found": 1, "choose": 1, "missing": 1, "failed": 0}
    assert {"first_name": "Mary", "last_name": "Jones", "state": "OH"} in web.asked and all("Health" not in str(x) for x in web.asked)
    ann = web.all()["ann lee"]
    assert (ann["npi"], ann["source"], ann["specialty"], ann["address"], ann["phone"]) == (
        "1000000001", "name", "Family Medicine", "1 Main St, Springfield, OH 45501", "937-555-0100")
    assert [x["npi"] for x in web.all()["john smith"]["choose"]] == ["1000000002", "1000000003"]
    assert web.put("/api/records/providers", json={"key": "john smith", "npi": "1000000003"}).status_code == 200
    john = web.all()["john smith"]
    assert (john["npi"], john["source"], john["address"], john.get("choose")) == ("1000000003", "picked", "1 Main St, Dayton, OH 45501", None)
    assert web.put("/api/records/providers", json={"key": "ann lee", "npi": ""}).status_code == 200 and not web.all()["ann lee"]["npi"]
    assert web.put("/api/records/providers", json={"key": "ann lee", "npi": "9999999999"}).status_code == 404
    assert "Family Medicine; phone 937-555-0100" in context.overview(1)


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
      <id root="2.16.840.1.113883.4.6" extension="1000000001"/><addr><streetAddressLine>1 Main St</streetAddressLine><city>Springfield</city><state>OH</state>
      <postalCode>45501-1234</postalCode></addr><telecom use="WP" value="tel:+1-937-555-0100"/><assignedPerson><name><given>Ann</given><family>Lee</family></name>
      </assignedPerson></assignedEntity></performer></serviceEvent></documentationOf></ClinicalDocument>''')
    assert doc["providers"] == {"Ann Lee": {"npi": "1000000001", "address": "1 Main St, Springfield, OH 45501", "phone": "+1-937-555-0100"}}


def test_what_is_public_is_added_up_and_kept(web, monkeypatch):
    def rows(site, dataset, **where):
        assert "1000000001" in where.values() or where == {"facility_id": "36"}
        return {"all": [{"payment_type": t, "amgpo_name": n, "total_amount": a} for t, n, a in (
                    ("General", "Acme", "10.50"), ("General", "Acme", "20"), ("General", "Bolt", "5"), ("Associated Research", "Acme", "1000"))],
                "new": [{"total_amount_of_payment_usdollars": "20", "nature_of_payment_or_transfer_of_value": "Food and Beverage",
                         "name_of_drug_or_biological_or_device_or_medical_supply_1": "WONDERDRUG"}],
                public.AT_HOSPITALS: [{"facility_type": "Hospital", "facility_affiliations_certification_number": "36", "ind_pac_id": "9"}],
                public.HOSPITALS: [{"facility_name": "NORTH HOSPITAL", "hospital_overall_rating": "4"}]}.get(dataset, [])
    monkeypatch.setattr(public, "_kept", {})
    monkeypatch.setattr(public, "_rows", rows)
    monkeypatch.setattr(public, "_files", lambda: {"Payments grouped by covered recipient and reporting entities for all years": "all",
                                                   "2024 General Payment Data": "old", "2025 General Payment Data": "new", "2025 Ownership Payment Data": "own"})
    monkeypatch.setattr(public, "_get", lambda url, **k: [])          # the others: nothing, or an answer that makes no sense
    assert web.post("/api/records/providers/public", json={"key": "ann lee"}).status_code == 400        # not known who that is yet
    web.put("/api/records/providers", json={"key": "ann lee", "npi": "1000000001"})
    assert web.post("/api/records/providers/public", json={"key": "ann lee"}).status_code == 200
    x = web.all()["ann lee"]["public"]
    assert x["payments"] == {"years": "2024 to 2025", "general": {"total": 35.5, "from": [{"name": "Acme", "n": 30.5}, {"name": "Bolt", "n": 5.0}]},
                             "research": {"total": 1000.0, "from": [{"name": "Acme", "n": 1000.0}]}}
    assert (x["last_payments"]["about"], x["hospitals"][0]["name"], x["hospitals"][0]["stars"]) == ([{"name": "Wonderdrug", "n": 1}], "North Hospital", 4)
    assert "ClinicalTrials.gov" in x["silent"] and "trials" not in x
    assert "most from Acme $30" in public.text(x) or "most from Acme $31" in public.text(x)
    web.put("/api/records/providers", json={"key": "ann lee", "npi": "1000000004"})        # somebody else after all
    assert "public" not in web.all()["ann lee"]


def test_one_provider_is_looked_up_by_another_name(web):
    one = lambda **k: web.post("/api/records/providers/look-up", json={"states": ["OH"], "key": "mary jones", **k})
    assert one().json() == {"found": 0, "choose": 0, "missing": 1, "failed": 0}
    assert one(name="Jones").status_code == 400
    assert one(name="John Smith").json()["choose"] == 1 and one(name="Ann Lee, MD").json()["found"] == 1
    mary = web.all()["mary jones"]
    assert (mary["name"], mary["npi"], mary["source"]) == ("Mary Jones, MD", "1000000001", "name") and "npi" not in web.all()["ann lee"]
    assert one(name="John Smith").json()["choose"] == 1       # the wrong one: looked up again


def test_everybody_at_a_visit_has_it_among_theirs(web):
    with db.conn() as c:
        store.add(c, 1, {"kind": "visit", "date": "2026-02-01", "title": "Both", "doctor": "Mary Jones, MD", "place": "", "body": "", "data": {"with": ["Ann Lee, MD", "Zoe New, RN"]}})
        store.add(c, 1, {"kind": "note", "date": "2026-02-01", "title": "Progress note", "doctor": "Ann Lee, MD", "place": "", "body": "x", "data": {}})
    title = {r["id"]: r["title"] for r in web.get("/api/records").json()["records"]}
    all_ = web.all()
    assert sorted(title[i] for i in all_["ann lee"]["ids"]) == ["Both", "Progress note", "Visit 0", "Visit 1"]
    assert [title[i] for i in all_["zoe new"]["ids"]] == ["Both"] and all_["mary jones"]["visits"] == 2


def test_school_and_year_come_from_medicares_file(web, monkeypatch, tmp_path):
    import gzip, io, urllib3
    head = "NPI,Provider Last Name,Med_sch,Grd_yr,Telehlth,Facility Name\n"
    body = gzip.compress((head + '1000000001,LEE,"OHIO STATE UNIVERSITY",2019,Y,"NORTH, LLC"\n1000000001,LEE,OHIO STATE UNIVERSITY,2019,Y,SOUTH\n1000000002,SMITH,OTHER,,,\n').encode())

    class Whole:
        raw = urllib3.HTTPResponse(io.BytesIO(body), headers={"content-encoding": "gzip"}, preload_content=False)
        raise_for_status = __enter__ = lambda self: self
        __exit__ = lambda self, *a: None
    asked = []
    monkeypatch.setattr(public.config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(public, "_get", lambda url, **k: {"distribution": [{"downloadURL": "file"}]})
    monkeypatch.setattr(public.requests, "get", lambda url, **k: asked.append(url) or Whole())
    assert public.training({"npi": "1000000001"}, None) == {"year": 2019, "school": "Ohio State University", "video": True, "groups": ["North, Llc", "South"]}
    assert public.training({"npi": "1000000002"}, None) == {"year": 0, "school": "", "video": False, "groups": []}
    assert public.training({"npi": "1000000009"}, None) is None and asked == ["file"]
