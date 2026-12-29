import io

import pytest
from pypdf import PdfReader

from conftest import phantom, write_series
from medvault import app as medapp
from medvault.compare import prepare, report_pdf, store
from people import api_client


def _text(pdf):
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)


def _flat(pdf):
    return " ".join(_text(pdf).split())


@pytest.fixture
def ready(mv):
    v = phantom(shape=(40, 40, 40), spacing=(1.5, 1.5, 1.5))
    for tag, date in (("R", "20260130"), ("E", "20240206")):
        write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                     study_desc="MRI BRAIN", series_desc="T1 MPRAGE 3D", volume=v,
                     spacing=(1.5, 1.5, 1.5))
    sid = store.create_set("brain", "UR", ["UE"], "same", "T1 MPRAGE 3D")
    prepare.prepare_set(sid)
    return sid


def _item(rid, sid, **kw):
    f = dict(set_id=sid, earlier_series_uids=["UE"], plane="axial", image_index=20,
             mode="side", alpha=0.5, aligned=1, normalized=1)
    f.update(kw)
    return store.add_item(rid, **f)


def test_pdf_contains_cover_and_items(ready):
    rid = store.create_report(1, "Follow-up <MRI> & review")
    store.update_report(rid, appointment="Ask about the left side")
    _item(rid, ready, ai_text="The AI sees nothing new.", note="Bring to Dr Lee")
    pdf = report_pdf.build_pdf(rid)
    assert pdf.startswith(b"%PDF")
    t = _flat(pdf)
    assert "Follow-up <MRI> & review" in t
    assert "2026-01-30" in t and "2024-02-06" in t
    assert "not a medical report" in t
    assert "The AI sees nothing new." in t
    assert "My note: Bring to Dr Lee" in t
    assert "Ask about the left side" in t
    assert "These scans were made on different machines" in t
    assert "T1 MPRAGE 3D" in t and "position 21" in t


def test_pdf_overlay_and_diff_modes(ready):
    rid = store.create_report(1, "Modes")
    _item(rid, ready, mode="overlay", alpha=0.4)
    _item(rid, ready, mode="diff")
    t = _flat(report_pdf.build_pdf(rid))
    assert "older brighter" in t and "newer brighter" in t


def test_empty_report(mv):
    rid = store.create_report(1, "Empty")
    assert "No comparisons have been added" in _flat(report_pdf.build_pdf(rid))


def test_pdf_survives_missing_set(ready):
    rid = store.create_report(1, "Gone")
    _item(rid, ready)
    store.delete_set(ready)
    assert "no longer available" in _flat(report_pdf.build_pdf(rid))


def test_item_order_respected(ready):
    rid = store.create_report(1, "Order")
    a = _item(rid, ready, note="first")
    b = _item(rid, ready, note="second")
    assert _text(report_pdf.build_pdf(rid)).index("first") < _text(report_pdf.build_pdf(rid)).index("second")
    store.reorder_items(rid, [b, a])
    t = _text(report_pdf.build_pdf(rid))
    assert t.index("second") < t.index("first")


def test_report_endpoints(ready):
    c = api_client()
    rid = c.post("/api/reports", json={"title": "My/Report: x"}).json()["id"]
    assert c.get("/api/reports").json()[0]["id"] == rid
    assert c.put(f"/api/reports/{rid}", json={"appointment": "hi"}).status_code == 200
    r = c.post(f"/api/reports/{rid}/items", json=dict(
        set_id=ready, earlier_series_uids=["UE"], plane="axial", image_index=3, mode="side"))
    iid = r.json()["id"]
    assert c.put(f"/api/reports/{rid}/items/{iid}", json={"note": "n"}).status_code == 200
    assert c.post(f"/api/reports/{rid}/order", json={"item_ids": [iid]}).status_code == 200
    got = c.get(f"/api/reports/{rid}").json()
    assert got["appointment"] == "hi" and got["items"][0]["note"] == "n"
    p = c.get(f"/api/reports/{rid}/pdf")
    assert p.headers["content-type"] == "application/pdf"
    cd = p.headers["content-disposition"]
    assert cd.startswith('attachment; filename="MedVault comparison - ') and "/" not in cd[22:]
    assert c.get("/api/reports/999/pdf").status_code == 404
    assert c.put(f"/api/reports/{rid}/items/{iid}", json={"bogus": 1}).status_code == 400
    assert c.delete(f"/api/reports/{rid}/items/{iid}").status_code == 200
    assert c.delete(f"/api/reports/{rid}").status_code == 200
    assert c.get(f"/api/reports/{rid}").status_code == 404


def test_alignment_warning_and_unavailable_hides_ai(ready):
    store.update_member(ready, "UE", user_quality="off")
    rid = store.create_report(1, "Warn")
    _item(rid, ready, ai_text="SECRET AI WORDS", note="keep me")
    assert "Alignment may be off for this pair." in _flat(report_pdf.build_pdf(rid))
    store.delete_set(ready)
    t = _flat(report_pdf.build_pdf(rid))
    assert "SECRET AI WORDS" not in t and "My note: keep me" in t


def _stack_set(mv, ref_desc, old_desc, kind):
    for tag, date, desc, n, sz in (("R", "20260130", ref_desc, 24, 4), ("E", "20240206", old_desc, 19, 5)):
        write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                     study_desc="MRI BRAIN", series_desc=desc,
                     volume=phantom(shape=(n, 48, 48), spacing=(sz, 1.5, 1.5)),
                     spacing=(sz, 1.5, 1.5))
    sid = store.create_set("brain", "UR", ["UE"], kind, ref_desc)
    prepare.prepare_set(sid)
    assert store.get_set(sid)["members"][0]["status"] == "ready"
    return sid


def test_related_set_captions_each_series(mv):
    sid = _stack_set(mv, "SWI_TRA", "AX GRE", "related")
    rid = store.create_report(1, "Related")
    _item(rid, sid, image_index=10)
    t = _flat(report_pdf.build_pdf(rid))
    assert "2024-02-06 · AX GRE · Siemens Aera 1.5T (older)" in t
    assert "2026-01-30 · SWI_TRA · Siemens Aera 1.5T (newer)" in t
    assert "Related technique, not identical — compare structures, not brightness" in t
    assert "Processing: Aligned · Brightness-matched" in t
    assert "Older slice is" in t and "mm from this position" in t  # always shown for 2D stacks


def test_manual_set_kind_line_and_raw_processing(mv):
    sid = _stack_set(mv, "mystery one", "mystery two", "manual")
    rid = store.create_report(1, "Manual")
    _item(rid, sid, image_index=10, aligned=0, normalized=0, mode="overlay")
    t = _flat(report_pdf.build_pdf(rid))
    assert "mystery two" in t and "mystery one" in t
    assert "Paired by the patient — not checked to be the same sequence" in t
    assert "Processing: Not aligned (as acquired, centred) · Brightness not matched (raw)" in t
    assert "unless noted otherwise" in t


def test_pdf_overlay_uses_saved_flags(ready, monkeypatch):
    calls = []
    real = report_pdf.render.overlay_png

    def spy(*a, **k):
        calls.append(a)
        return real(*a, **k)
    monkeypatch.setattr(report_pdf.render, "overlay_png", spy)
    rid = store.create_report(1, "Overlay raw")
    _item(rid, ready, mode="overlay", alpha=0.3, aligned=0, normalized=0)
    report_pdf.build_pdf(rid)
    assert calls and calls[0][7:9] == (False, False)  # aligned, normalized


def test_pdf_ai_bold_rendered_and_escaped():
    assert report_pdf.ai_markup("**Same** size <b>x</b> & **new\nline**") == \
        "<b>Same</b> size &lt;b&gt;x&lt;/b&gt; &amp; <b>new<br/>line</b>"
    assert report_pdf.ai_markup("a ** b ** c") == "a ** b ** c"  # not bold: spaces inside


def test_pdf_ai_bold_in_document(ready):
    rid = store.create_report(1, "Bold")
    _item(rid, ready, ai_text="**Overall:** no clear change", note="**not bold** in notes")
    t = _flat(report_pdf.build_pdf(rid))
    assert "Overall: no clear change" in t and "**Overall" not in t
    assert "**not bold** in notes" in t


def test_pdf_not_ready_and_failed_wording(ready):
    rid = store.create_report(1, "States")
    _item(rid, ready, ai_text="HIDDEN")
    store.update_member(ready, "UE", status="preparing")
    assert "This comparison is still being prepared." in _flat(report_pdf.build_pdf(rid))
    store.update_member(ready, "UE", status="error", message="boom")
    t = _flat(report_pdf.build_pdf(rid))
    assert "This comparison couldn't be prepared." in t and "HIDDEN" not in t
