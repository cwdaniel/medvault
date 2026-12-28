"""Health records: a portal's summary, documents the AI reads (its answers made up), and what is typed in."""
import io
import json
import zipfile

import pytest

from helpers import phantom, write_series
from medvault import analysis, db, jobs, ollama_client, uploads
from medvault.assistant import tools
from medvault.profiles import store as profile_store
from medvault.records import ccda, reader, store
from people import api_client

LAB = '''<component><observation><id root="1"/><code code="4548-4" codeSystem="2.16.840.1.113883.6.1" displayName="Hemoglobin A1c in Blood">
 <originalText><reference value="#a1c"/></originalText></code><effectiveTime value="{day}083000-0500"/>
 <value xsi:type="PQ" value="{value}" unit="%"/>{flag}
 <referenceRange><observationRange><value xsi:type="IVL_PQ"><low value="4.0" unit="%"/><high value="5.6" unit="%"/></value></observationRange></referenceRange>
</observation></component>'''


def summary(day="20260105", value="5.9", name="Emma", birth="20150301", medicine="ibuprofen 200 mg tablet", visit=True, extra=""):
    encounter = f'''<componentOf><encompassingEncounter><id root="1.2" extension="77"/><code displayName="Office Visit"/>
      <effectiveTime><low value="{day}"/></effectiveTime>
      <responsibleParty><assignedEntity><assignedPerson><name><given>Ann</given><family>Lee</family><suffix>MD</suffix></name></assignedPerson></assignedEntity></responsibleParty>
      <location><healthCareFacility><location><name>North Clinic</name></location></healthCareFacility></location></encompassingEncounter></componentOf>'''
    return f'''<?xml version="1.0"?><ClinicalDocument xmlns="urn:hl7-org:v3" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
    <title>Summary of Care</title><effectiveTime value="{day}120000-0500"/>
    <recordTarget><patientRole><patient><name><given>{name}</given><family>Test</family></name><birthTime value="{birth}"/></patient></patientRole></recordTarget>
    <custodian><assignedCustodian><representedCustodianOrganization><name>North Health</name></representedCustodianOrganization></assignedCustodian></custodian>
    {encounter if visit else ""}<component><structuredBody>
    <component><section><code code="30954-2"/><title>Results</title><text><table><tbody><tr><td ID="a1c">HEMOGLOBIN A1C</td><td>{value}</td></tr></tbody></table></text>
     <entry><organizer><code displayName="Diabetes panel"/>{LAB.format(day=day, value=value, flag='<interpretationCode code="H"/>')}</organizer></entry>
     <entry><organizer><code displayName="XR KNEE LEFT"/><effectiveTime value="{day}"/><component><observation><code displayName="Impression"/>
      <value xsi:type="ST">No fracture is seen. The joint space is kept, and there is no fluid in the joint. The growth plates look normal for the age of the patient.</value></observation></component></organizer></entry></section></component>
    <component><section><code code="10160-0"/><title>Medications</title><text/><entry><substanceAdministration><statusCode code="active"/><effectiveTime xsi:type="IVL_TS"><low value="20260101"/></effectiveTime>
     <consumable><manufacturedProduct><manufacturedMaterial><code displayName="{medicine}"/></manufacturedMaterial></manufacturedProduct></consumable></substanceAdministration></entry></section></component>
    <component><section><code code="48765-2"/><title>Allergies</title><text/><entry><act><entryRelationship><observation><participant><participantRole><playingEntity><code displayName="Penicillin"/></playingEntity></participantRole></participant>
     <entryRelationship><observation><templateId root="2.16.840.1.113883.10.20.22.4.9"/><value xsi:type="CD" displayName="Hives"/></observation></entryRelationship></observation></entryRelationship></act></entry></section></component>
    <component><section><code code="11506-3"/><title>Progress Notes</title><text><paragraph>Headaches for two months.</paragraph><list><item>Keep a diary</item></list></text></section></component>
    {extra}</structuredBody></component></ClinicalDocument>'''.encode()


def zipped(**members):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, content in members.items():
            z.writestr(name.replace("__", "."), content)
    return out.getvalue()


@pytest.fixture
def web(mv, monkeypatch):
    monkeypatch.setattr(reader._q, "put", lambda item: reader.read_file(*item))      # at once, not in the background
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: pytest.fail("no AI for this"))
    profile_store.set_info(1, {"dob": "2015-03-01"})
    with api_client() as c:
        c.add = lambda content, name="x", **q: c.post("/api/records/files", params={"name": name, **q}, content=content)
        c.all = lambda kind=None: [r for r in c.get("/api/records").json()["records"] if kind in (None, r["kind"])]
        yield c


def test_a_portals_zip_becomes_records(web):
    r = web.add(zipped(IHE_XDM__XML=summary(), METADATA__XML="<a/>", logo__png=b"\x89PNG\r\n\x1a\nxx", INDEX__HTM="<html>"), "me.zip")
    assert r.json() == {"records": 5, "reading": 0, "known": 0}
    lab, = web.all("lab")
    assert (lab["title"], lab["date"], lab["by_ai"]) == ("HEMOGLOBIN A1C", "2026-01-05", False)
    assert {k: lab["data"][k] for k in ("value", "unit", "range", "flag", "panel", "num", "low", "high")} == {
        "value": "5.9", "unit": "%", "range": "4.0 - 5.6", "flag": "high", "panel": "Diabetes panel", "num": 5.9, "low": 4.0, "high": 5.6}
    visit, = web.all("visit")
    assert (visit["title"], visit["doctor"], visit["place"]) == ("Office Visit", "Ann Lee, MD", "North Clinic")
    assert visit["body"] == "## Progress Notes\nHeadaches for two months.\n- Keep a diary"
    assert web.all("test")[0]["title"] == "XR KNEE LEFT" and "No fracture" in web.all("test")[0]["body"]
    assert web.all("allergy")[0]["data"] == {"reaction": "Hives"}
    assert {(x["field"], x["text"]) for x in web.get("/api/records").json()["not_in_info"]} == {
        ("medications", "ibuprofen 200 mg tablet"), ("allergies", "Penicillin (Hives)")}
    assert "HEMOGLOBIN A1C | 5.9" in web.get(f"/api/records/files/{lab['file_id']}").text


def test_the_next_summary_adds_what_is_new(web):
    web.add(summary())
    assert web.add(summary()).json()["known"] == 1
    web.add(summary("20260601", "5.4", medicine="naproxen 250 mg tablet", visit=False))
    test, = web.get("/api/records").json()["tests"]
    assert len(test["points"]) == 2 and [r["data"]["value"] for r in web.all("lab")] == ["5.4", "5.9"]
    assert {r["title"]: r["data"]["state"] for r in web.all("medication")} == {
        "naproxen 250 mg tablet": "current", "ibuprofen 200 mg tablet": "past"}      # not on the newer list
    assert len(web.all("allergy")) == 1


def test_what_was_changed_by_hand_stays(web):
    web.add(summary())
    allergy, = web.all("allergy")
    web.put(f"/api/records/{allergy['id']}", json={"body": "Not since 2020"})
    web.add(summary("20260601"))
    assert web.get(f"/api/records/{allergy['id']}").json()["body"] == "Not since 2020"


def test_somebody_elses_summary_asks_first(web):
    r = web.add(summary(name="Dad", birth="19550101"))
    assert r.status_code == 409 and "Dad Test, born 1955-01-01" in r.json()["detail"] and web.all() == []
    assert web.add(summary(name="Dad", birth="19550101"), anyway=True).json()["records"] == 5


PAGE = "North Lab\nCollected 2026-02-03\nLDL Cholesterol 131 mg/dL <100 H\nGlucose 88 mg/dL 70-99\n"
ANSWER = {"items": [{"kind": "letter", "title": "Lab report", "date": "2026-02-03", "doctor": "", "place": "North Lab", "summary": "LDL is high."}],
          "results": [{"name": "LDL Cholesterol", "value": "131", "unit": "mg/dL", "range": "<100", "flag": "high", "date": "2026-02-03", "panel": ""},
                      {"name": "Glucose", "value": "88", "unit": "mg/dL", "range": "70-99", "flag": "", "date": "2026-02-03", "panel": ""},
                      {"name": "Triglycerides", "value": "150", "unit": "mg/dL", "range": "", "flag": "", "date": "soon", "panel": ""}]}


def test_the_ai_reads_a_document_and_somebody_checks_it(web, monkeypatch):
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: json.dumps(ANSWER))
    assert web.add(PAGE.encode(), "lab.txt").json()["reading"] == 1
    f, = web.get("/api/records").json()["files"]
    assert (f["status"], f["records"], f["unchecked"]) == ("done", 3, 3)       # triglycerides aren't in the text
    assert {r["title"]: r["data"]["flag"] for r in web.all("lab")} == {"LDL Cholesterol": "high", "Glucose": "normal"}
    assert web.get(f"/api/records/files/{f['id']}").text == PAGE
    web.post(f"/api/records/files/{f['id']}/checked")
    assert not any(r["by_ai"] for r in web.all())
    web.delete(f"/api/records/files/{f['id']}")
    assert web.all() == [] and list(store.folder().iterdir()) == []


@pytest.mark.parametrize("answer", ["{", "[]"])
def test_an_answer_that_cannot_be_used_says_so(web, monkeypatch, answer):
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: answer)
    web.add(PAGE.encode(), "lab.txt")
    f, = web.get("/api/records").json()["files"]
    assert f["status"] == "error" and "page 1" in f["message"] and web.all() == []
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: json.dumps(ANSWER))
    web.post(f"/api/records/files/{f['id']}/read")
    assert len(web.all()) == 3


def test_pdf_pages_are_read_and_pictures_of_paper_looked_at(web, monkeypatch):
    from reportlab.pdfgen import canvas
    out = io.BytesIO()
    c = canvas.Canvas(out)
    c.drawString(50, 700, "LDL Cholesterol 131 mg/dL, collected on 2026-02-03, reference <100")
    c.showPage()
    c.rect(50, 50, 100, 100, fill=1)       # a page without any text
    c.showPage()
    c.save()
    asked = []
    monkeypatch.setattr(ollama_client, "chat", lambda prompt, images=None, **k: asked.append((prompt, images)) or (
        "Glucose 88 mg/dL" if images else json.dumps(ANSWER)))
    web.add(out.getvalue(), "lab.pdf")
    assert [bool(images) for _, images in asked] == [True, False]
    assert "LDL Cholesterol 131" in asked[1][0] and "Glucose 88" in asked[1][0]
    assert {r["title"] for r in web.all("lab")} == {"LDL Cholesterol", "Glucose"}


def test_hospitals_that_count_blood_differently_are_one_test():
    def result(id, title, loinc):
        return {"id": id, "kind": "lab", "date": f"2026-0{id}-01", "title": title, "data": {"loinc": loinc}}
    tests = store.series([result(1, "WBC", "6690-2"), result(2, "Leukocytes", "26464-8"), result(3, "RDW-SD", "21000-5"), result(4, "RDW", "788-0")])
    assert [(t["name"], [p["id"] for p in t["points"]]) for t in tests] == [("Leukocytes", [1, 2]), ("RDW", [4]), ("RDW-SD", [3])]


def test_a_zip_with_scans_is_imported(web, mv, monkeypatch, tmp_path):
    write_series(mv, study_uid="1.2.9", series_uid="1.2.9.1", study_date="20260101", study_desc="MRI", series_desc="T1",
                 volume=phantom(shape=(4, 24, 24), spacing=(2, 2, 2)), spacing=(2, 2, 2))
    images = [p for p in tmp_path.rglob("*") if p.is_file() and p.read_bytes()[128:132] == b"DICM"]
    queued = []
    monkeypatch.setattr(jobs, "enqueue_import", lambda pid, path, *a, **k: queued.append((pid, path)) or 5)
    r = web.add(zipped(**{f"../{n}__dcm": p.read_bytes() for n, p in enumerate(images)}), "scans.zip")
    assert r.json()["scans"] == 5
    (pid, folder), = queued
    assert pid == 1 and folder.parent == uploads.incoming() and len(list(folder.glob("*.dcm"))) == len(images) > 0


@pytest.mark.parametrize("content, name", [(b"PK\x03\x04broken", "a.zip"), (zipped(a__exe=b"MZ"), "a.zip"), (b"\0\1\2", "a.docx"),
                                           (b"<html></html>", "a.xml"), (b"<!DOCTYPE x [<!ENTITY a 'b'>]><ClinicalDocument/>", "a.xml")])
def test_other_files_are_refused(web, content, name):
    assert web.add(content, name).status_code == 400
    assert web.get("/api/records").json()["files"] == [] and not list(store.folder().glob("*"))


def test_typed_in(web):
    r = web.post("/api/records", json={"kind": "lab", "title": "Iron", "date": "2026-03-01",
                                       "data": {"value": "30", "unit": "ug/dL", "range": "50 - 170"}}).json()
    assert r["data"]["flag"] == "low"
    r = web.put(f"/api/records/{r['id']}", json={"data": {"value": "60", "flag": ""}, "profile_id": 9}).json()
    assert (r["data"]["flag"], r["data"]["unit"], r["profile_id"]) == ("normal", "ug/dL", 1)
    for bad in ({"title": "x"}, {"kind": "visit"}, {"kind": "visit", "title": "x", "date": "1/2/26"},
                {"kind": "visit", "title": ["x"]}, {"kind": "lab", "title": "x", "data": {"value": 3}}):
        assert web.post("/api/records", json=bad).status_code == 400, bad
    assert web.delete(f"/api/records/{r['id']}").json() == {"ok": True} and web.all() == []


@pytest.mark.parametrize("text, limits", [("4.0 - 5.6 %", (4.0, 5.6)), ("70-99", (70, 99)), ("<200", (None, 200)), (">=60", (60, None)),
                                          ("≤ 1,200", (None, 1200)), ("M 13-18; F 12-16", (None, None)), ("-2.0 to 2.0", (-2, 2)), ("Negative", (None, None)), (None, (None, None))])
def test_limits(text, limits):
    assert store.limits(text) == limits


def test_the_assistant_looks_things_up(web):
    web.add(summary())
    web.add(summary("20260601", "5.4", visit=False))
    ctx = {"profile_id": 1}
    out = tools.run("lab_results", {"name": "a1c"}, ctx)["text"]
    assert out.index("2026-01-05 HEMOGLOBIN A1C: 5.9 % (high, normal 4.0 - 5.6)") < out.index("2026-06-01")
    found = tools.run("search_records", {"words": "diary lee"}, ctx)["text"]
    visit, = web.all("visit")
    assert f"[record {visit['id']}]" in found and "Office Visit" in found
    assert "Keep a diary" in tools.run("read_record", {"id": visit["id"]}, ctx)["text"]
    assert "5.4 %" in analysis.records_context(1) and "Penicillin; North Health; Hives" in analysis.records_context(1)
    other = profile_store.create_profile("Dad", None)
    for name, args in (("lab_results", {}), ("search_records", {}), ("read_record", {"id": visit["id"]})):
        said = tools.run(name, args, {"profile_id": other})
        assert "A1C" not in str(said) and "Lee" not in str(said) and "diary" not in str(said)


def test_an_allergy_is_never_called_by_its_reaction():
    """Real files point at the wrong words, and say "normal" next to a number that isn't."""
    doc = summary().replace(b'<code displayName="Penicillin"/>', b'<code displayName="Penicillin"><originalText><reference value="#a1c"/></originalText></code>')
    assert [r["title"] for r in ccda.read(doc)["records"] if r["kind"] == "allergy"] == ["Penicillin"]
    assert store.measured({"value": "12.3", "range": "4.3 - 10.8", "flag": "normal"})["flag"] == "high"
    assert store.measured({"value": "5", "range": "4.3 - 10.8", "flag": "abnormal"})["flag"] == "abnormal"


@pytest.mark.parametrize("says, state", [("Active", "current"), ("Resolved", "past")])
def test_a_condition_is_past_when_the_doctor_says_so(says, state):
    problem = f'''<component><section><code code="11450-4"/><title>Problems</title><text/><entry><act><statusCode code="completed"/><entryRelationship>
      <observation><effectiveTime><low value="2019"/></effectiveTime><value xsi:type="CD" displayName="Asthma"/><entryRelationship><observation>
      <templateId root="2.16.840.1.113883.10.20.22.4.6"/><value xsi:type="CD" displayName="{says}"/></observation></entryRelationship></observation></entryRelationship></act></entry></section></component>'''
    found = [r for r in ccda.read(summary(extra=problem))["records"] if r["kind"] == "condition"]
    assert [(r["title"], r["date"], r["data"]["state"]) for r in found] == [("Asthma", "2019", state)]


def test_notes_of_many_visits_are_one_record_each():
    note = '''<component><section><code code="34109-9"/><title>Notes</title><text><content ID="n1">Ear is better.</content></text>
      <entry><act><templateId root="2.16.840.1.113883.10.20.22.4.202"/><code displayName="Telephone Encounter"/><text><reference value="#n1"/></text>
      <effectiveTime value="20251111"/></act></entry></section></component>'''
    notes = [r for r in ccda.read(summary(visit=False, extra=note))["records"] if r["kind"] == "note"]
    assert [(r["title"], r["date"], r["body"]) for r in notes] == [("Telephone Encounter", "2025-11-11", "Ear is better.")]


def test_reading_goes_on_after_a_restart(web, monkeypatch):
    fid = store.add_file(1, "a.txt", "txt", "s", b"hello", status="reading")
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: '{"items": [], "results": []}')
    monkeypatch.setattr(reader.threading, "Thread", lambda **k: type("T", (), {"start": lambda self: None})())
    reader.start()
    assert db.one("SELECT status FROM record_files WHERE id=?", (fid,))["status"] == "done"
    assert [(r["kind"], r["body"]) for r in web.all()] == [("document", "hello")]      # nothing found: kept as it is
