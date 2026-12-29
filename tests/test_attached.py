"""What a hospital has with a report besides its text: PDFs, pictures, and what was measured (the hospital and the AI made up)."""
import base64
import io
from datetime import date, timedelta

import pytest
from PIL import Image
from reportlab.pdfgen import canvas

from medvault import db, ollama_client
from medvault.mychart import sync
from medvault.records import attached, reader, store
from test_mychart import BASE, bundle, lab, web  # noqa: F401  (web is a fixture)


def day(ago):
    return (date.today() - timedelta(days=ago)).isoformat()


def pdf(*pages):
    out = io.BytesIO()
    c = canvas.Canvas(out)
    for text in pages:
        c.drawString(72, 700, text)
        c.showPage()
    c.save()
    return out.getvalue()


def picture(color="red", format="PNG", **how):
    out = io.BytesIO()
    Image.new("RGB", (40, 30), color).save(out, format, **how)
    return out.getvalue()


EKG = "Sinus rhythm with a rate of 71. No change since the last tracing was taken."


@pytest.fixture
def north(web, monkeypatch):  # noqa: F811
    """A hospital with these reports, documents, pictures and files; read(): the AI's turn, which copies out a picture's words."""
    h = web.north
    h.reports, h.docs, h.media, h.files, h.single = [], [], [], {}, {}
    usual = h.page

    def page(path, params):
        if path == "DiagnosticReport":
            return h.answer(bundle(*h.reports))
        if path == "DocumentReference" and not {"type", "category"} & set(params):
            return h.answer(bundle(*h.docs))
        if path == "Media":
            return h.answer(bundle(*h.media))
        if path in h.single:
            return h.answer(h.single[path])
        if path in h.files:
            return h.answer(h.files[path], kind="application/octet-stream")
        return usual(path, params)
    monkeypatch.setattr(h, "page", page)
    waiting = []
    monkeypatch.setattr(reader, "enqueue", waiting.append)
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: "HR 72 PR 140")

    def read():
        while waiting:
            reader.read_file(waiting.pop(), db.new_job("records", "x", profile_id=1))
    h.waiting, h.read = waiting, read
    h.fetch = lambda: web.post(f"/api/mychart/{web.link()['id']}/fetch", json={})
    h.found = lambda title: next(iter(web.get(f"/api/records/{r['id']}").json() | {"attached": r["attached"]} for r in web.all() if r["title"] == title), None)
    return h


def report(id, title, ago=2, **more):
    return {"resourceType": "DiagnosticReport", "id": id, "status": "final", "code": {"text": title}, "effectiveDateTime": day(ago), **more}


def form(url, kind="application/pdf", **more):
    return {"contentType": kind, "url": url, **more}


def test_a_report_that_is_only_a_pdf_comes_in_with_its_words(web, north):  # noqa: F811
    north.reports = [report("k1", "EKG 12 LEAD", presentedForm=[form("Binary/k1", title="Tracing")])]
    north.files["Binary/k1"] = pdf(EKG)
    web.connect()
    assert web.link()["message"].endswith("new records and 1 new file") and web.link()["status"] == "done"
    r = north.found("EKG 12 LEAD")
    f, = r["files"]
    assert (r["kind"], r["body"], r["attached"], f["name"], f["kind"], f["status"]) == ("test", EKG, 1, "Tracing", "pdf", "done") and not north.waiting
    got = web.get(f"/api/records/files/{f['id']}")
    assert got.content == north.files["Binary/k1"] and got.headers["content-type"] == "application/pdf"
    assert web.get("/api/records").json()["files"] == []            # the list of what somebody added

    north.asked.clear()
    north.fetch()
    assert web.link()["message"] == "Nothing new" and len(north.found("EKG 12 LEAD")["files"]) == 1
    north.files["Binary/k1"] = pdf(EKG + " Corrected.")             # still being written
    north.fetch()
    new, = north.found("EKG 12 LEAD")["files"]
    assert new["id"] != f["id"] and [p.name for p in store.folder().iterdir()] == [f"{new['id']}.pdf"]

    web.delete(f"/api/records/{r['id']}")
    assert list(store.folder().iterdir()) == [] and not db.rows("SELECT 1 FROM record_files")
    north.fetch()
    assert north.found("EKG 12 LEAD") is None and not db.rows("SELECT 1 FROM record_files")


def test_an_old_file_is_fetched_once(web, north):  # noqa: F811
    north.reports = [report("k1", "EKG", 400, presentedForm=[form("Binary/k1")])]
    north.files["Binary/k1"] = pdf(EKG)
    web.connect()
    north.asked.clear()
    north.fetch()
    assert "Binary/k1" not in north.asked and north.found("EKG")["body"] == EKG


def test_pictures_go_with_their_report(web, north):  # noqa: F811
    north.reports = [report("u1", "US THYROID", conclusion="A small nodule.", media=[{"link": {"reference": f"{BASE}/Media/m1"}}], basedOn=[{"reference": "ServiceRequest/s1"}])]
    north.single["Media/m1"] = {"resourceType": "Media", "id": "m1", "status": "completed", "content": form("Binary/m1", "image/png", title="Left lobe")}
    north.media = [{"resourceType": "Media", "id": "m2", "status": "completed", "basedOn": [{"reference": "ServiceRequest/s1"}], "content": {
                        "contentType": "image/tiff", "data": base64.b64encode(picture("blue", "TIFF")).decode()}},
                   {"resourceType": "Media", "id": "m3", "status": "completed", "createdDateTime": day(3), "modality": {"text": "EKG strip"}, "content": form("Binary/m3", "image/jpeg")}]
    north.files |= {"Binary/m1": picture(), "Binary/m3": picture("green", "JPEG")}
    web.connect()
    r = north.found("US THYROID")
    assert r["body"] == "A small nodule." and [(f["name"], f["kind"], f["status"]) for f in r["files"]] == [("Left lobe", "png", "done"), ("US THYROID", "png", "done")]
    alone = north.found("EKG strip")
    assert (alone["date"], alone["body"], alone["files"][0]["status"]) == (day(3), "", "waiting") and len(north.waiting) == 1       # only this one has no words
    north.read()
    alone = north.found("EKG strip")
    assert (alone["files"][0]["text"], alone["files"][0]["status"], alone["body"]) == ("HR 72 PR 140", "done", "") and not any(x["by_ai"] for x in web.all())
    assert "HR 72" in web.get(f"/api/records/{alone['id']}").json()["files"][0]["text"]


def test_what_a_report_measured_is_in_its_text(web, north):  # noqa: F811
    inside = lab("q1", "PR interval", {"valueQuantity": {"value": 140, "unit": "ms"}}, referenceRange=[{"low": {"value": 120}, "high": {"value": 200}}])
    north.reports = [report("k1", "EKG", contained=[inside], result=[{"reference": "#q1"}, {"reference": "Observation/q2"}, {"reference": "Observation/o1"}, {"reference": "Observation/gone"}])]
    north.single["Observation/q2"] = lab("q2", "Heart rate", {"valueQuantity": {"value": 71, "unit": "/min"}})
    web.connect()
    assert north.found("EKG")["body"] == "## Measurements\n- PR interval: 140 ms (normal 120 - 200)\n- Heart rate: 71 /min"


def test_every_kind_of_document_comes_in(web, north):  # noqa: F811
    north.docs = [{"resourceType": "DocumentReference", "id": "x1", "status": "current", "type": {"text": "Outside lab"}, "date": f"{day(5)}T15:00:00Z",
                   "category": [{"coding": [{"code": "laboratory"}]}], "content": [{"attachment": form("Binary/x1")}]},
                  {"resourceType": "DocumentReference", "id": "x2", "status": "current", "type": {"text": "Letter"}, "date": f"{day(5)}T15:00:00Z", "content": [
                      {"attachment": form("Binary/x2", "text/rtf")}]},
                  {"resourceType": "DocumentReference", "id": "x3", "status": "current", "type": {"text": "Summary"}, "content": [{"attachment": form("Binary/x3", "application/xml")}]}]
    north.files |= {"Binary/x1": pdf(""), "Binary/x2": rb"{\rtf1 Dear}"}
    web.connect()
    lab_, letter = north.found("Outside lab"), north.found("Letter")
    assert (lab_["kind"], lab_["files"][0]["status"], letter["kind"], letter["files"][0]["kind"]) == ("test", "waiting", "note", "rtf")
    got = web.get(f"/api/records/files/{letter['files'][0]['id']}")
    assert got.headers["content-disposition"].startswith("attachment") and got.headers["content-type"] == "application/octet-stream"
    assert web.post(f"/api/records/files/{letter['files'][0]['id']}/read").status_code == 409
    assert north.found("Summary") is None and north.found("Progress Notes")["files"] == []     # its RTF says the same as its page
    contact = north.found("What the hospital has about you")
    assert contact["data"]["what"] == "Contact details" and "Emma Test" in contact["body"]


def test_files_the_app_may_not_read_are_named(web, north):  # noqa: F811
    north.reports = [report(f"k{i}", f"EKG {i}", conclusion="Fine.", presentedForm=[form(f"Binary/k{i}")]) for i in range(8)]
    north.refuse = {f"Binary/k{i}" for i in range(8)}
    web.connect()
    assert web.link()["message"].endswith("MyChart didn't share: 8 of 8 files") and web.link()["status"] == "done"
    assert sum(a.startswith("Binary/k") for a in north.asked) == 5 and north.found("EKG 7")["body"] == "Fine."


@pytest.mark.parametrize("records,left", [("false", 1), ("true", 0)])
def test_disconnecting_takes_the_files_along(web, north, records, left):  # noqa: F811
    north.reports = [report("k1", "EKG", presentedForm=[form("Binary/k1")])]
    north.files["Binary/k1"] = pdf(EKG)
    web.connect()
    web.delete(f"/api/mychart/{web.link()['id']}", params={"records": records})
    assert len(db.rows("SELECT 1 FROM record_files")) == len(list(store.folder().iterdir())) == left


def test_what_was_fetched_before_is_read_once_more(web, north):  # noqa: F811
    north.reports = [report("k1", "EKG", 400, conclusion="Fine.")]
    web.connect()
    north.reports[0]["contained"] = [lab("q1", "Heart rate", {"valueQuantity": {"value": 71, "unit": "/min"}})]
    north.fetch()
    assert north.found("EKG")["body"] == "Fine."
    db.execute("UPDATE mychart_links SET reads=0")
    north.fetch()
    assert "Heart rate: 71" in north.found("EKG")["body"] and db.one("SELECT reads FROM mychart_links")["reads"] == sync.READS


def test_what_a_file_is():
    fax = io.BytesIO()
    Image.new("RGB", (40, 30)).save(fax, "TIFF", save_all=True, append_images=[Image.new("RGB", (40, 30))])
    assert attached.as_shown(fax.getvalue())[0] == "pdf" and attached.as_shown(picture("red", "BMP"))[0] == "png"
    assert attached.as_shown(b"\0" * 128 + b"DICM")[0] == "dcm" and attached.as_shown(b"abc", "video/mp4")[0] == "mp4" and attached.as_shown(b"<svg/>", "image/svg+xml")[0] == "bin"
    assert attached.words("pdf", pdf(EKG)) == (EKG, True) and attached.words("pdf", pdf(EKG, "")) == (EKG, False)
    assert attached.words("pdf", b"%PDF-broken") == ("", True) and attached.words("png", b"") == ("", False)
