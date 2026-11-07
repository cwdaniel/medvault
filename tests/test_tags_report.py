"""Tags in reports and the PDF: tag items, 'add all open questions', the tag block (snapshot,
mapped other-date snapshot, deleted tag), snapshot drawing and the nearby structure."""
import io
import os

import numpy as np
import pytest
import SimpleITK as sitk
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader

from conftest import phantom, write_series
from medvault import app as medapp, jobs, volume3d
from medvault.compare import prepare, report_pdf
from medvault.tags import render as tag_render, store as tag_store

FOOTER = "Prepared by the patient with MedVault (AI-assisted, not a medical report)"


def _flat(pdf):
    return " ".join(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages).split())


def _images(pdf):
    return sum(len(p.images) for p in PdfReader(io.BytesIO(pdf)).pages)


@pytest.fixture
def client(mv, monkeypatch):
    monkeypatch.setattr(jobs, "enqueue_compare", lambda sid: (prepare.prepare_set(sid), 1)[1])
    return TestClient(medapp.app)


def _pair(mv, client, earlier_scanner=None):
    v = phantom(shape=(40, 40, 40), spacing=(1.5, 1.5, 1.5))
    for tag, date, org in (("R", "20260130", (0, 0, 0)), ("E", "20240206", (3, -2, 2))):
        kw = earlier_scanner if tag == "E" and earlier_scanner else {}
        write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                     study_desc="MRI BRAIN", series_desc="T1 MPRAGE 3D", volume=v,
                     spacing=(1.5, 1.5, 1.5), origin=org, **kw)
    r = client.post("/api/compare/sets", json={"reference_series_uid": "UR",
                                               "earlier_series_uids": ["UE"]})
    assert r.status_code == 200, r.text
    return client


@pytest.fixture
def pair(mv, client):
    return _pair(mv, client)


@pytest.fixture
def pair_ge(mv, client):
    """Same pair, but the earlier scan is from another scanner."""
    return _pair(mv, client, dict(manufacturer="GE", model="Signa"))


def _mk(c, **kw):
    body = dict(study_uid="SR", series_uid="UR", title="Bright spot", image_index=20,
                point_px=[18, 22], outline_px=[[14, 18], [22, 18], [22, 26], [14, 26]],
                question="Is this normal?", note="Seen on the new scan", color="#ff0000")
    body.update(kw)
    r = c.post("/api/tags", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _tag_item(c, rid, tag_id):
    r = c.post(f"/api/reports/{rid}/items", json={"kind": "tag", "tag_id": tag_id})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _report(c, tag_ids, title="Appt"):
    rid = c.post("/api/reports", json={"title": title}).json()["id"]
    for t in tag_ids:
        _tag_item(c, rid, t)
    return rid


def test_tag_item_roundtrip(pair):
    c = pair
    t = _mk(c)
    rid = c.post("/api/reports", json={"title": "Appt"}).json()["id"]
    iid = _tag_item(c, rid, t["id"])
    items = c.get(f"/api/reports/{rid}").json()["items"]
    assert [(i["id"], i["kind"], i["tag_id"]) for i in items] == [(iid, "tag", t["id"])]
    assert c.put(f"/api/reports/{rid}/items/{iid}", json={"note": "bring"}).status_code == 200
    # validation: unknown tag, missing tag_id, bad kind, tag_id on a compare item
    assert c.post(f"/api/reports/{rid}/items", json={"kind": "tag", "tag_id": 999}).status_code == 404
    assert c.post(f"/api/reports/{rid}/items", json={"kind": "tag"}).status_code == 400
    assert c.post(f"/api/reports/{rid}/items", json={"kind": "bogus"}).status_code == 400
    assert c.post(f"/api/reports/{rid}/items", json={
        "set_id": 1, "earlier_series_uids": ["UE"], "tag_id": t["id"]}).status_code == 400
    # compare items still default to kind 'compare'
    sid = c.get("/api/compare/sets").json()[0]["id"]
    cid = c.post(f"/api/reports/{rid}/items", json={
        "set_id": sid, "earlier_series_uids": ["UE"], "plane": "axial",
        "image_index": 20}).json()["id"]
    got = {i["id"]: i for i in c.get(f"/api/reports/{rid}").json()["items"]}
    assert got[cid]["kind"] == "compare" and got[cid]["tag_id"] is None


def test_add_open_questions(pair):
    c = pair
    a = _mk(c, title="A")
    b = _mk(c, title="B", question="Second?")
    _mk(c, title="No question", question="")
    done = _mk(c, title="Answered", question="Done?")
    c.put(f"/api/tags/{done['id']}", json={"status": "answered"})
    other = _mk(c, study_uid="SE", series_uid="UE", title="Other study", image_index=10,
                point_px=[25, 12], outline_px=None, question="Old one?")
    rid = c.post("/api/reports", json={"title": "Appt"}).json()["id"]
    _tag_item(c, rid, a["id"])
    r = c.post(f"/api/reports/{rid}/tags", json={"study_uid": "SR"})
    assert r.status_code == 200 and r.json()["added"] == 1   # only B: A is already in
    ids = [i["tag_id"] for i in c.get(f"/api/reports/{rid}").json()["items"]]
    assert ids == [a["id"], b["id"]]
    assert c.post(f"/api/reports/{rid}/tags", json={"study_uid": "SR"}).json()["added"] == 0
    assert c.post(f"/api/reports/{rid}/tags", json={}).json()["added"] == 1   # every study
    assert other["id"] in [i["tag_id"] for i in c.get(f"/api/reports/{rid}").json()["items"]]
    assert c.post("/api/reports/999/tags", json={}).status_code == 404


def test_pdf_tag_block(pair):
    c = pair
    t = _mk(c, title="Spot <b>&", note="Note & more")
    c.put(f"/api/tags/{t['id']}", json={"status": "answered", "answer": "Benign cyst"})
    rid = _report(c, [t["id"]])
    pdf = report_pdf.build_pdf(rid)
    txt = _flat(pdf)
    assert pdf.startswith(b"%PDF") and FOOTER in txt
    assert "Spot <b>&" in txt and "Note & more" in txt
    assert "Question for my doctor: Is this normal?" in txt
    assert "Status: Answered" in txt and "Doctor's answer: Benign cyst" in txt
    assert "2026-01-30" in txt and "T1 MPRAGE 3D" in txt and "Siemens Aera" in txt
    assert _images(pdf) >= 1
    # live-linked: a later edit shows
    c.put(f"/api/tags/{t['id']}", json={"question": "Changed question"})
    assert "Question for my doctor: Changed question" in _flat(report_pdf.build_pdf(rid))


def test_pdf_deleted_tag(pair):
    c = pair
    t = _mk(c)
    rid = _report(c, [t["id"]])
    assert c.delete(f"/api/tags/{t['id']}").json() == {"ok": True}
    txt = _flat(report_pdf.build_pdf(rid))
    assert "This tag was deleted." in txt and FOOTER in txt


def test_pdf_mapped_snapshot_caption(pair):
    c = pair
    t = _mk(c)
    rid = _report(c, [t["id"]])
    pdf = report_pdf.build_pdf(rid)
    assert "Same spot on 2024-02-06 — position approximate (alignment looks good)" in _flat(pdf)
    assert _images(pdf) >= 2
    sid = c.get("/api/compare/sets").json()[0]["id"]
    c.post(f"/api/compare/sets/{sid}/members/UE/quality", json={"flag": "off"})
    txt = _flat(report_pdf.build_pdf(rid))
    assert "position approximate" not in txt and "Bright spot" in txt


def test_snapshot_draws_outline(pair):
    c = pair
    t = _mk(c)   # square outline (14,18) (22,18) (22,26) (14,26) on a 40 px image, #ff0000
    png = tag_render.tag_snapshot(tag_store.get_tag(t["id"]), max_size=160)
    im = np.asarray(Image.open(io.BytesIO(png)).convert("RGB"))
    assert im.shape[0] == im.shape[1] == 160
    s = 160 / 40

    def at(x, y):
        return tuple(int(v) for v in im[int((y + 0.5) * s), int((x + 0.5) * s)])

    for x, y in ((18, 18), (22, 22), (18, 26), (14, 22)):   # edge midpoints
        assert at(x, y) == (255, 0, 0), (x, y, at(x, y))
    assert tuple(int(v) for v in im[int((18 + 0.5) * s) - 3, int((18 + 0.5) * s)]) != (255, 0, 0)
    assert at(5, 5) != (255, 0, 0)
    # the mapped copy on the earlier date is drawn in the tag colour too
    png2 = tag_render.tag_snapshot(tag_store.get_tag(t["id"]), "UE", max_size=160)
    im2 = np.asarray(Image.open(io.BytesIO(png2)).convert("RGB"))
    assert (im2 == [255, 0, 0]).all(axis=2).sum() > 50
    with pytest.raises(ValueError):
        tag_render.tag_snapshot(tag_store.get_tag(t["id"]), "nope")


def test_nearby_structure(pair):
    c = pair
    t = _mk(c)
    tag = tag_store.get_tag(t["id"])
    assert tag_render.nearby_structure(tag) is None          # no label map yet
    ref = sitk.ReadImage(str(volume3d.ensure_volume("UR")))
    arr = np.zeros(sitk.GetArrayFromImage(ref).shape, np.uint8)
    idx = ref.TransformPhysicalPointToIndex([float(v) for v in tag["point_lps"]])
    arr[idx[2] - 2:idx[2] + 3, idx[1] - 2:idx[1] + 3, idx[0] - 2:idx[0] + 3] = 3
    lab = sitk.GetImageFromArray(arr)
    lab.CopyInformation(ref)
    sitk.WriteImage(lab, str(volume3d.labels_path("UR")))
    volume3d.labels_json_path("UR").write_text('{"3": "brain_stem"}', encoding="utf-8")
    assert tag_render.nearby_structure(tag) == "brain stem"
    assert "Inside: brain stem" in _flat(report_pdf.build_pdf(_report(c, [t["id"]])))
    assert tag_render.nearby_structure({**tag, "point_lps": [500.0, 500.0, 500.0]}) is None
    assert tag_render.nearby_structure({**tag, "point_lps": None}) is None


def test_sample_pdf(pair_ge):
    """Always builds a two-block report; saves it when MEDVAULT_SAMPLE_PDF names a path."""
    c = pair_ge
    t1 = _mk(c, title="Bright spot near the ventricle")
    t2 = _mk(c, title="Removed tag", image_index=12, point_px=[10, 10], outline_px=None)
    c.put(f"/api/tags/{t1['id']}", json={"status": "asked"})
    rid = _report(c, [t1["id"], t2["id"]], "Neurology appointment")
    c.put(f"/api/reports/{rid}", json={"appointment": "Go through the new bright spot."})
    c.delete(f"/api/tags/{t2['id']}")
    pdf = report_pdf.build_pdf(rid)
    assert pdf.startswith(b"%PDF")
    if os.environ.get("MEDVAULT_SAMPLE_PDF"):
        with open(os.environ["MEDVAULT_SAMPLE_PDF"], "wb") as f:
            f.write(pdf)


def test_cover_lists_mapped_studies(pair):
    c = pair
    rid = _report(c, [_mk(c)["id"]])
    t = _flat(report_pdf.build_pdf(rid))
    cover = t[t.index("Studies compared"):t.index("Bright spot")]
    assert "2026-01-30" in cover and "2024-02-06" in cover
    # when the mapped snapshot isn't rendered its study isn't listed
    sid = c.get("/api/compare/sets").json()[0]["id"]
    c.post(f"/api/compare/sets/{sid}/members/UE/quality", json={"flag": "off"})
    t = _flat(report_pdf.build_pdf(rid))
    assert "2024-02-06" not in t[t.index("Studies compared"):t.index("Bright spot")]


def test_caveat_only_when_it_applies(pair):
    c = pair
    rid = _report(c, [_mk(c)["id"]])
    assert "made on different machines" not in _flat(report_pdf.build_pdf(rid))   # tag-only, one scanner
    sid = c.get("/api/compare/sets").json()[0]["id"]
    c.post(
        f"/api/reports/{rid}/items",
        json={"set_id": sid, "earlier_series_uids": ["UE"], "plane": "axial", "image_index": 20})
    assert "made on different machines" in _flat(report_pdf.build_pdf(rid))      # has a compare item


def test_caveat_for_mapped_snapshot_from_other_scanner(pair_ge):
    c = pair_ge
    rid = _report(c, [_mk(c)["id"]])
    t = _flat(report_pdf.build_pdf(rid))
    assert "made on different machines" in t and "GE Signa" in t


def test_put_item_validates_kind_and_tag(pair):
    c = pair
    t = _mk(c)
    rid = c.post("/api/reports", json={"title": "Appt"}).json()["id"]
    iid = _tag_item(c, rid, t["id"])
    url = f"/api/reports/{rid}/items/{iid}"
    assert c.put(url, json={"kind": "bogus"}).status_code == 400
    assert c.put(url, json={"tag_id": "x"}).status_code == 400
    assert c.put(url, json={"tag_id": 999}).status_code == 404
    assert c.put(url, json={"tag_id": None}).status_code == 400
    assert c.put(url, json={"tag_id": t["id"]}).status_code == 200
    sid = c.get("/api/compare/sets").json()[0]["id"]
    cid = c.post(f"/api/reports/{rid}/items", json={
        "set_id": sid, "earlier_series_uids": ["UE"]}).json()["id"]
    assert c.put(f"/api/reports/{rid}/items/{cid}", json={"tag_id": t["id"]}).status_code == 400
    assert c.put(f"/api/reports/{rid}/items/{cid}", json={"note": "ok"}).status_code == 200


def test_deleted_tag_heading(pair):
    c = pair
    t = _mk(c, title="Secret title")
    rid = _report(c, [t["id"]])
    c.delete(f"/api/tags/{t['id']}")
    assert "Deleted tag This tag was deleted." in _flat(report_pdf.build_pdf(rid))


def test_snapshot_route(pair):
    c = pair
    t = _mk(c)
    r = c.get(f"/api/tags/{t['id']}/snapshot.png?size=160")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    im = np.asarray(Image.open(io.BytesIO(r.content)).convert("RGB"))
    assert im.shape[:2] == (160, 160) and (im == [255, 0, 0]).all(axis=2).sum() > 50
    # the same spot on the other date, and what that date is
    r2 = c.get(f"/api/tags/{t['id']}/snapshot.png?mapped=1&size=160")
    assert r2.status_code == 200 and r2.content != r.content
    info = c.get(f"/api/tags/{t['id']}/mapped").json()["mapped"]
    assert info["series_uid"] == "UE" and info["date"] == "2024-02-06" and info["study_uid"] == "SE"
    # quality off -> no mapped snapshot
    sid = c.get("/api/compare/sets").json()[0]["id"]
    c.post(f"/api/compare/sets/{sid}/members/UE/quality", json={"flag": "off"})
    assert c.get(f"/api/tags/{t['id']}/snapshot.png?mapped=1").status_code == 404
    assert c.get(f"/api/tags/{t['id']}/mapped").json() == {"mapped": None, "uncovered": None}
    assert c.get("/api/tags/999999/snapshot.png").status_code == 404


def test_tags3d_route(pair):
    c = pair
    t = _mk(c)
    own = c.get("/api/series/UR/tags3d").json()
    assert [x["tag"]["id"] for x in own] == [t["id"]] and own[0]["mapped"] is False
    assert own[0]["point_lps"] == t["point_lps"] and len(own[0]["outline_lps"]) == 4
    other = c.get("/api/series/UE/tags3d").json()
    assert len(other) == 1 and other[0]["mapped"] is True and other[0]["from_date"] == "2026-01-30"
    assert np.linalg.norm(np.subtract(other[0]["point_lps"], t["point_lps"])) > 1
    assert c.get("/api/series/nope/tags3d").status_code == 404


def _push_past_earlier_stack(monkeypatch, mm=6.0):
    """Make every mapping onto UE land `mm` beyond the earlier stack's last slice (inside the
    10 mm "chip" range), as when the earlier scan covers less of the head."""
    from medvault.tags import images, mapping
    real = mapping.map_tag
    geoms = images.geoms("UE")
    last, first = geoms[-1], geoms[0]
    n = np.asarray(last["normal"], float)
    if np.dot(np.subtract(last["origin"], first["origin"]), n) < 0:
        n = -n
    centre = (np.asarray(last["origin"]) + 20 * last["spacing"][1] * np.asarray(last["row"])
              + 20 * last["spacing"][0] * np.asarray(last["col"]))

    def fake(tag, uid, sets=None):
        m = real(tag, uid, sets)
        if m and uid == "UE":
            m = {**m, "point_lps": (centre + mm * n).tolist(), "outline_lps": None}
        return m
    monkeypatch.setattr(mapping, "map_tag", fake)


def test_mapped_outside_other_scan(pair, monkeypatch):
    """I1: a mapped spot past the end of the earlier scan is "not covered", never the nearest
    edge slice with a ring on it."""
    c = pair
    t = _mk(c)
    rid = _report(c, [t["id"]])
    _push_past_earlier_stack(monkeypatch)
    # the 2D viewer still offers its "tag n mm away" chip on the edge image ...
    from medvault.tags import render as r_
    tag = tag_store.get_tag(t["id"])
    from medvault.tags import mapping
    m = mapping.map_tag(tag, "UE")
    geo = {**tag, "point_lps": m["point_lps"], "outline_lps": None}
    assert r_.pick_image(geo, "UE")[1]["mode"] == "chip"
    # ... but no "same spot" picture is made from it
    assert r_.pick_image(geo, "UE", require_on_image=True) is None
    info = c.get(f"/api/tags/{t['id']}/mapped").json()
    assert info["mapped"] is None
    assert info["uncovered"]["series_uid"] == "UE" and info["uncovered"]["date"] == "2024-02-06"
    assert c.get(f"/api/tags/{t['id']}/snapshot.png?mapped=1").status_code == 404
    with pytest.raises(ValueError):
        tag_render.tag_snapshot(tag, "UE")
    txt = _flat(report_pdf.build_pdf(rid))
    assert "Same spot on" not in txt and "position approximate" not in txt
    assert "The 2024-02-06 scan does not reach this spot." in txt
    assert "Bright spot" in txt


def test_pdf_mapped_snapshot_failure_keeps_own(pair, monkeypatch):
    """M8: an error rendering the other date's picture leaves the tag's own picture in place."""
    c = pair
    t = _mk(c)
    rid = _report(c, [t["id"]])
    real = tag_render.tag_snapshot

    def boom(tag, series_uid=None, mapped=None, max_size=1024):
        if series_uid and series_uid != tag["series_uid"]:
            raise RuntimeError("corrupt earlier DICOM")
        return real(tag, series_uid, mapped, max_size)
    monkeypatch.setattr(tag_render, "tag_snapshot", boom)
    pdf = report_pdf.build_pdf(rid)
    txt = _flat(pdf)
    assert "no longer available" not in txt and "Same spot on" not in txt
    assert _images(pdf) >= 1


def test_snapshot_query_errors(pair):
    """Task 5 minor 8: bad query values answer {"error"}, not FastAPI's 422."""
    c = pair
    t = _mk(c)
    for q in ("mapped=maybe", "size=abc"):
        r = c.get(f"/api/tags/{t['id']}/snapshot.png?{q}")
        assert r.status_code == 400 and "error" in r.json(), (q, r.text)
    r = c.get(f"/api/tags/{t['id']}/snapshot.png?size=10")
    assert r.status_code == 200 and Image.open(io.BytesIO(r.content)).size[0] == 64


def test_tag_item_added_once(pair):
    """M7: adding the same tag to a report twice keeps one item."""
    c = pair
    t = _mk(c)
    rid = c.post("/api/reports", json={"title": "Appt"}).json()["id"]
    a = c.post(f"/api/reports/{rid}/items", json={"kind": "tag", "tag_id": t["id"]}).json()
    b = c.post(f"/api/reports/{rid}/items", json={"kind": "tag", "tag_id": t["id"]}).json()
    assert b["id"] == a["id"] and b.get("already") is True
    assert len(c.get(f"/api/reports/{rid}").json()["items"]) == 1
