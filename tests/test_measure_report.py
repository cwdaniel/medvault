"""Measurements, saved views and captures in reports and the PDF; the study-delete cascade; the
report_items migration."""
import io
import sqlite3

import numpy as np
from pypdf import PdfReader

from medvault import config, db
from medvault.compare import report_pdf
from medvault.measure import store as measure_store
from medvault.tags import store as tag_store
from medvault.views import store as views_store
from test_tags_api import client, pair  # noqa: F401  (the compare fixture)
from test_views import CAM, png_bytes, upload

DELETED = ("This measurement was deleted.", "This view was deleted.", "This picture was deleted.")


def _flat(pdf):
    return " ".join(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages).split())


def _images(pdf):
    return sum(len(p.images) for p in PdfReader(io.BytesIO(pdf)).pages)


def _diameters(c):
    r = c.post("/api/measurements", json={
        "series_uid": "UR", "kind": "diameters", "image_index": 20, "label": "Cyst size",
        "pixel_points": [[14, 20], [22, 20], [18, 20 - 8 / 3], [18, 20 + 8 / 3]]})
    assert r.status_code == 200, r.text
    return r.json()


def _setup(c):
    m = _diameters(c)
    v = c.post("/api/views", json={"series_uid": "UR", "name": "Front view", "camera": CAM}).json()
    cap = upload(c, png_bytes(), view_id=v["id"]).json()
    rid = c.post("/api/reports", json={"title": "Appt"}).json()["id"]
    ids = []
    for body in ({"kind": "measurement", "measurement_id": m["id"]},
                 {"kind": "view", "view_id": v["id"], "capture_id": cap["id"]},
                 {"kind": "capture", "capture_id": cap["id"], "note": "for the doctor"}):
        r = c.post(f"/api/reports/{rid}/items", json=body)
        assert r.status_code == 200, (body, r.text)
        ids.append(r.json()["id"])
    return m, v, cap, rid, ids


def test_report_items_new_kinds(pair):
    c, _ = pair
    m, v, cap, rid, ids = _setup(c)
    items = c.get(f"/api/reports/{rid}").json()["items"]
    assert [(i["id"], i["kind"]) for i in items] == list(zip(ids, ["measurement", "view",
                                                                   "capture"]))
    a, b, d = items
    assert a["measurement"]["text"] == "12 × 8 mm" and a["measurement_id"] == m["id"]
    assert a["chain"][0]["id"] == m["id"] and a["chain_text"] == ""
    assert b["view"]["name"] == "Front view" and b["capture"]["id"] == cap["id"]
    assert d["capture"]["url"] == f"/api/captures/{cap['id']}.png" and d["note"] == "for the doctor"
    assert not any("deleted_text" in i for i in items)
    # live: the numbers and names come from the current rows
    c.put(f"/api/measurements/{m['id']}", json={"label": "Renamed"})
    c.put(f"/api/views/{v['id']}", json={"name": "Side view"})
    a, b, _ = c.get(f"/api/reports/{rid}").json()["items"]
    assert a["measurement"]["label"] == "Renamed" and b["view"]["name"] == "Side view"
    # listed once; reorder still works
    again = c.post(f"/api/reports/{rid}/items", json={"kind": "measurement",
                                                      "measurement_id": m["id"]}).json()
    assert again == {"id": ids[0], "already": True}
    assert c.post(f"/api/reports/{rid}/order", json={"item_ids": ids[::-1]}).json() == {"ok": True}
    assert [i["id"] for i in c.get(f"/api/reports/{rid}").json()["items"]] == ids[::-1]
    # re-capture: a measurement item takes a picture later
    cap2 = upload(c, png_bytes(16, 16)).json()
    assert c.put(f"/api/reports/{rid}/items/{ids[0]}", json={"capture_id": cap2["id"]}
                 ).status_code == 200
    # validation
    tag = tag_store.create_tag(study_uid="SR", series_uid="UR", title="x")
    bad = [({"kind": "measurement"}, 400), ({"kind": "measurement", "measurement_id": 999}, 404),
           ({"kind": "view", "view_id": 999}, 404), ({"kind": "capture", "capture_id": 999}, 404),
           ({"kind": "capture"}, 400), ({"kind": "view", "view_id": "x"}, 400),
           ({"kind": "tag", "tag_id": tag, "capture_id": cap["id"]}, 400),
           ({"kind": "capture", "capture_id": cap["id"], "view_id": v["id"]}, 400),
           ({"kind": "measurement", "measurement_id": m["id"], "capture_id": 999}, 404)]
    for body, status in bad:
        assert c.post(f"/api/reports/{rid}/items", json=body).status_code == status, body
    assert c.put(f"/api/reports/{rid}/items/{ids[1]}", json={"view_id": None}).status_code == 400
    assert c.put(f"/api/reports/{rid}/items/{ids[1]}", json={"measurement_id": m["id"]}
                 ).status_code == 400


def test_report_deleted_texts(pair):
    c, _ = pair
    m, v, cap, rid, ids = _setup(c)
    c.delete(f"/api/measurements/{m['id']}")
    c.delete(f"/api/views/{v['id']}")
    c.delete(f"/api/captures/{cap['id']}")
    items = c.get(f"/api/reports/{rid}").json()["items"]
    assert [i["deleted_text"] for i in items] == list(DELETED)
    assert items[0]["measurement"] is None and items[1]["view"] is None
    assert items[2]["capture"] is None
    text = _flat(report_pdf.build_pdf(rid))
    for t in DELETED:
        assert t in text
    assert "Deleted measurement" in text and "Deleted view" in text and "Deleted picture" in text


def test_pdf_measurement_block(pair):
    c, _ = pair
    m = _diameters(c)
    n = c.post(f"/api/measurements/{m['id']}/same-spot", json={"target_series_uid": "UE"}).json()
    rid = c.post("/api/reports", json={"title": "Appt"}).json()["id"]
    c.post(f"/api/reports/{rid}/items", json={"kind": "measurement", "measurement_id": m["id"]})
    c.post(f"/api/reports/{rid}/items", json={"kind": "measurement", "measurement_id": n["id"]})
    pdf = report_pdf.build_pdf(rid)
    text = _flat(pdf)
    assert "Cyst size" in text and "12 × 8 mm" in text and "± 1.5 mm" in text
    assert ("Over time: 2024-02-06: 12 × 8 mm ± 1.5 mm (approx.) → 2026-01-30: 12 × 8 mm "
            "± 1.5 mm") in text
    assert "(approx.)" in text  # the mapped one
    assert _images(pdf) >= 2  # each drawn on its slice (no capture)
    # the cover lists both dates; no compare caveat for measurement-only reports
    assert "2024-02-06" in text and "2026-01-30" in text
    assert report_pdf.CAVEAT.split(".")[0] not in text
    # a 3D-only measurement (through the slices) prints its numbers without a picture
    r = c.post("/api/measurements", json={"series_uid": "UR", "kind": "ruler",
                                          "points_ras": [[-20, -20, 10], [-20, -20, 40]]}).json()
    rid2 = c.post("/api/reports", json={"title": "3D"}).json()["id"]
    c.post(f"/api/reports/{rid2}/items", json={"kind": "measurement", "measurement_id": r["id"]})
    pdf2 = report_pdf.build_pdf(rid2)
    assert "30 mm" in _flat(pdf2) and _images(pdf2) == 0
    # with a capture, the capture is the picture
    cap = upload(c, png_bytes(), measurement_id=r["id"]).json()
    items = c.get(f"/api/reports/{rid2}").json()["items"]
    c.put(f"/api/reports/{rid2}/items/{items[0]['id']}", json={"capture_id": cap["id"]})
    assert _images(report_pdf.build_pdf(rid2)) == 1


def test_pdf_view_and_capture_blocks(pair):
    c, _ = pair
    m, v, cap, rid, ids = _setup(c)
    pdf = report_pdf.build_pdf(rid)
    text = _flat(pdf)
    assert "Front view" in text and "for the doctor" in text
    assert _images(pdf) >= 2  # the slice + the capture (one image, used by two items)
    assert "(approx.)" not in text
    # a picture of the view opened on the other date is captioned approximate
    other = upload(c, png_bytes(), series_uid="UE", view_id=v["id"]).json()
    c.put(f"/api/reports/{rid}/items/{ids[1]}", json={"capture_id": other["id"]})
    text = _flat(report_pdf.build_pdf(rid))
    assert "Front view (approx.)" in text and "2024-02-06" in text


def test_study_delete_cascades_measure_views_captures(pair):
    c, _ = pair
    m, v, cap, rid, ids = _setup(c)
    g = c.post("/api/measurements", json={"series_uid": "UR", "kind": "volume_grow",
                                          "points_ras": [[-29, -29, 29]], "tolerance": 50}).json()
    assert measure_store.mask_path(g["id"]).exists()
    keep_m = c.post("/api/measurements", json={"series_uid": "UE", "kind": "ruler",
                                               "image_index": 5,
                                               "pixel_points": [[1, 1], [9, 1]]}).json()
    keep_v = c.post("/api/views", json={"series_uid": "UE", "name": "old",
                                        "camera": CAM}).json()
    keep_c = upload(c, png_bytes(), series_uid="UE").json()
    files = [config.DATA_DIR / "captures" / f"{cap['id']}.png", measure_store.mask_path(g["id"])]
    assert all(f.exists() for f in files)
    assert c.delete("/api/studies/SR").json() == {"ok": True}
    assert measure_store.list_for_study("SR") == []
    # the tables themselves: lists join studies, so they are empty once the study is gone anyway
    assert db.rows("SELECT id FROM saved_views WHERE study_uid='SR'") == []
    assert db.rows("SELECT id FROM captures WHERE study_uid='SR'") == []
    assert not any(f.exists() for f in files)
    assert [x["id"] for x in measure_store.list_for_profile(1)] == [keep_m["id"]]
    assert [x["id"] for x in views_store.list_views(1)] == [keep_v["id"]]
    assert [x["id"] for x in views_store.list_captures(1)] == [keep_c["id"]]
    assert (config.DATA_DIR / "captures" / f"{keep_c['id']}.png").exists()
    items = c.get(f"/api/reports/{rid}").json()["items"]
    assert [i["deleted_text"] for i in items] == list(DELETED)


def test_migration_adds_report_item_cols(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path / "library")
    monkeypatch.setattr(config, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "medvault.db")
    con = sqlite3.connect(tmp_path / "medvault.db")
    con.execute("CREATE TABLE report_items (id INTEGER PRIMARY KEY AUTOINCREMENT, report_id "
                "INTEGER, set_id INTEGER, earlier_series_uids TEXT, plane TEXT, image_index "
                "INTEGER, mode TEXT, alpha REAL, aligned INTEGER, normalized INTEGER, wc REAL, "
                "ww REAL, ai_text TEXT, note TEXT, position INTEGER)")
    con.execute("INSERT INTO report_items (report_id, set_id, position) VALUES (1, 2, 0)")
    con.commit()
    con.close()
    db.init()
    db.init()  # idempotent
    cols = {r["name"] for r in db.rows("PRAGMA table_info(report_items)")}
    assert {"kind", "tag_id", "measurement_id", "view_id", "capture_id"} <= cols
    row = db.one("SELECT * FROM report_items")
    assert row["kind"] == "compare" and row["capture_id"] is None and row["set_id"] == 2
    tables = {r["name"] for r in db.rows("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"saved_views", "captures", "measurements"} <= tables
    for t, want in (("saved_views", {"camera_json", "layout_json", "state_json", "series_uid"}),
                    ("captures", {"view_id", "measurement_id", "path", "width", "height"})):
        assert want <= {r["name"] for r in db.rows(f"PRAGMA table_info({t})")}



def test_migration_adds_approximate_cols(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "medvault.db")
    con = sqlite3.connect(tmp_path / "medvault.db")
    con.execute("CREATE TABLE measurements (id INTEGER PRIMARY KEY AUTOINCREMENT, study_uid TEXT, "
                "series_uid TEXT, kind TEXT, source_measurement_id INTEGER)")
    con.execute("INSERT INTO measurements (kind) VALUES ('ruler')")
    con.execute("INSERT INTO measurements (kind, source_measurement_id) VALUES ('ruler', 1)")
    con.execute("CREATE TABLE captures (id INTEGER PRIMARY KEY AUTOINCREMENT, study_uid TEXT, "
                "series_uid TEXT, view_id INTEGER, measurement_id INTEGER, path TEXT, "
                "width INTEGER, height INTEGER, created_at REAL)")
    con.execute("INSERT INTO captures (series_uid) VALUES ('U')")
    con.commit()
    con.close()
    db.init()
    db.init()
    assert [r["approximate"] for r in db.rows("SELECT * FROM measurements ORDER BY id")] == [0, 1]
    assert db.one("SELECT approximate FROM captures")["approximate"] == 0


def test_pdf_capture_approx_survives_view_deletion(pair):
    c, _ = pair
    v = c.post("/api/views", json={"series_uid": "UR", "name": "Front view", "camera": CAM}).json()
    cap = upload(c, png_bytes(), series_uid="UE", view_id=v["id"]).json()
    rid = c.post("/api/reports", json={"title": "Appt"}).json()["id"]
    c.post(f"/api/reports/{rid}/items", json={"kind": "capture", "capture_id": cap["id"]})
    assert "(approx.)" in _flat(report_pdf.build_pdf(rid))
    c.delete(f"/api/views/{v['id']}")
    assert "Picture (approx.)" in _flat(report_pdf.build_pdf(rid))


# ---- final review fixes ------------------------------------------------------------------------

PLACE = [[14, 20], [22, 20], [18, 20 - 8 / 3], [18, 20 + 8 / 3]]


def test_chain_marks_unadjusted_mapped_entries(pair):
    c, _ = pair
    m = _diameters(c)
    n = c.post(f"/api/measurements/{m['id']}/same-spot", json={"target_series_uid": "UE"}).json()
    rid = c.post("/api/reports", json={"title": "Appt"}).json()["id"]
    c.post(f"/api/reports/{rid}/items", json={"kind": "measurement", "measurement_id": m["id"]})
    item = c.get(f"/api/reports/{rid}").json()["items"][0]
    # the mapped one is on the earlier date
    assert item["chain_text"] == ("2024-02-06: 12 × 8 mm ± 1.5 mm (approx.) → "
                                  "2026-01-30: 12 × 8 mm ± 1.5 mm")
    assert item["chain"][0]["precision_text"].startswith("± ")
    # the patient adjusts the mapped one's handles: no longer approximate, no marker
    r = c.put(f"/api/measurements/{n['id']}", json={"image_index": 20, "pixel_points": PLACE})
    assert r.status_code == 200 and r.json()["approximate"] is False
    item = c.get(f"/api/reports/{rid}").json()["items"][0]
    assert "(approx.)" not in item["chain_text"]
    assert "(approx.)" not in _flat(report_pdf.build_pdf(rid)).split("Over time:")[1]


def test_place_on_slice_keeps_approximate(pair):
    c, _ = pair
    m = _diameters(c)
    n = c.post(f"/api/measurements/{m['id']}/same-spot", json={"target_series_uid": "UE"}).json()
    # a picture taken in Fly while it was still mapped, then added to a report
    cap = upload(c, png_bytes(), series_uid="UE", measurement_id=n["id"]).json()
    assert cap["approximate"] is True
    rid = c.post("/api/reports", json={"title": "Appt"}).json()["id"]
    c.post(f"/api/reports/{rid}/items", json={"kind": "measurement", "measurement_id": n["id"],
                                              "capture_id": cap["id"]})
    # "Place on this slice": projected, not adjusted
    r = c.put(f"/api/measurements/{n['id']}", json={"image_index": 20, "pixel_points": PLACE,
                                                    "keep_approximate": True})
    assert r.status_code == 200, r.text
    assert r.json()["approximate"] is True and r.json()["sop_instance_uid"]
    assert c.put(f"/api/measurements/{n['id']}", json={"keep_approximate": "yes",
                                                        "image_index": 20,
                                                        "pixel_points": PLACE}).status_code == 400
    assert c.put(f"/api/measurements/{n['id']}", json={"keep_approximate": True}
                 ).status_code == 400
    # an exact row stays exact with the flag
    r = c.put(f"/api/measurements/{m['id']}", json={"image_index": 20, "pixel_points": PLACE,
                                                    "keep_approximate": True})
    assert r.json()["approximate"] is False
    # a real handle adjustment clears it ...
    r = c.put(f"/api/measurements/{n['id']}", json={"image_index": 20, "pixel_points": PLACE})
    assert r.json()["approximate"] is False
    # ... but the picture taken while mapped is still captioned approximate
    text = _flat(report_pdf.build_pdf(rid))
    # (the headline and the chain are exact now; only the picture's caption says it)
    assert text.count("(approx.)") == 1 and _images(report_pdf.build_pdf(rid)) == 1


def test_report_item_picture_must_belong(pair):
    c, _ = pair
    m, v, cap, rid, ids = _setup(c)
    other = _diameters(c)
    foreign = upload(c, png_bytes(), measurement_id=other["id"]).json()
    r = c.post(f"/api/reports/{rid}/items", json={"kind": "measurement",
                                                  "measurement_id": other["id"],
                                                  "capture_id": cap["id"]})  # the view's
    assert r.status_code == 400 and "different measurement" in r.json()["error"]
    assert c.put(f"/api/reports/{rid}/items/{ids[0]}", json={"capture_id": foreign["id"]}
                 ).status_code == 400
    assert c.put(f"/api/reports/{rid}/items/{ids[1]}", json={"capture_id": foreign["id"]}
                 ).status_code == 400
    # its own picture, or an unlinked one of the same series, is fine
    own = upload(c, png_bytes(), measurement_id=m["id"]).json()
    assert c.put(f"/api/reports/{rid}/items/{ids[0]}", json={"capture_id": own["id"]}
                 ).status_code == 200
    loose_other = upload(c, png_bytes(), series_uid="UE").json()
    assert c.put(f"/api/reports/{rid}/items/{ids[0]}", json={"capture_id": loose_other["id"]}
                 ).status_code == 400


def test_replaced_and_removed_pictures_are_deleted(pair):
    c, _ = pair
    m, v, cap, rid, ids = _setup(c)
    f = lambda x: config.DATA_DIR / "captures" / f"{x['id']}.png"  # noqa: E731
    a = upload(c, png_bytes(), measurement_id=m["id"]).json()
    b = upload(c, png_bytes(), measurement_id=m["id"]).json()
    c.put(f"/api/reports/{rid}/items/{ids[0]}", json={"capture_id": a["id"]})
    c.put(f"/api/reports/{rid}/items/{ids[0]}", json={"capture_id": b["id"]})  # re-capture
    assert not f(a).exists() and views_store.get_capture(a["id"]) is None and f(b).exists()
    c.delete(f"/api/reports/{rid}/items/{ids[0]}")
    assert not f(b).exists()
    # cap is shown by the view item and the capture item: kept until neither shows it
    c.delete(f"/api/reports/{rid}/items/{ids[1]}")
    assert f(cap).exists()
    c.delete(f"/api/reports/{rid}")
    assert not f(cap).exists()


def test_outline_points_capped(pair):
    c, _ = pair
    ring = [[-20 + 5 * np.cos(t), -20 + 5 * np.sin(t), 0] for t in np.linspace(0, 6.2, 1500)]
    outs = [[[x, y, 10 + 1.5 * k] for x, y, _ in ring] for k in range(14)]
    r = c.post("/api/measurements", json={"series_uid": "UR", "kind": "volume_outlines",
                                          "outlines_ras": outs, "plane_normal_ras": [0, 0, 1]})
    assert r.status_code == 400 and "too many points" in r.json()["error"]
