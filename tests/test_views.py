"""Saved views (CRUD, validation, opening on another date) and captures (PNG upload, limits)."""
import io

import numpy as np
import pytest
from PIL import Image

from medvault import config
from medvault.views import api as views_api, store as views_store
from test_tags_api import SHIFT, client, pair  # noqa: F401  (the compare fixture)

CAM = {"position_lps": [29.0, -150.0, 29.0], "target_lps": [29.0, 29.0, 29.0],
       "up_lps": [0.0, 0.0, 2.0], "fov_deg": 45}


def png_bytes(w=32, h=24, color=(200, 30, 30)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def upload(c, data, ctype="image/png", **query):
    """POST the PNG as the raw body, ids in the query string."""
    query.setdefault("series_uid", "UR")
    return c.post("/api/captures", content=data, headers={"content-type": ctype},
                  params={k: str(v) for k, v in query.items()})


def leftovers():
    d = config.DATA_DIR / "captures"
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


def test_views_crud_and_mapped(pair):
    c, sid = pair
    r = c.post("/api/views", json={"series_uid": "UR", "name": "  Left cyst  ", "camera": CAM,
                                   "layout": {"viewports": 2}, "state": {"cuts": []}})
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["name"] == "Left cyst" and v["study_uid"] == "SR"
    assert v["camera"]["up_lps"] == pytest.approx([0, 0, 1]) and v["camera"]["fov_deg"] == 45
    assert v["layout"] == {"viewports": 2} and v["state"] == {"cuts": []}
    assert [x["id"] for x in c.get("/api/views", params={"study_uid": "SR"}).json()] == [v["id"]]
    assert c.get("/api/views", params={"study_uid": "SE"}).json() == []
    r = c.put(f"/api/views/{v['id']}", json={"name": "Cyst", "layout": {"viewports": 4}})
    assert r.json()["name"] == "Cyst" and r.json()["layout"] == {"viewports": 4}
    assert r.json()["camera"] == v["camera"]

    bad = [dict(name=""), dict(name="x" * 121), dict(camera={**CAM, "fov_deg": 0}),
           dict(camera={**CAM, "up_lps": [0, 0, 0]}),
           dict(camera={**CAM, "target_lps": CAM["position_lps"]}),
           dict(camera={**CAM, "position_lps": [1, 2]}), dict(camera={**CAM, "zoom": 2}),
           dict(state=[1, 2]), dict(state={"x": "y" * 70000})]
    for b in bad:
        body = {"series_uid": "UR", "name": "n", "camera": CAM, **b}
        r = c.post("/api/views", json=body)
        assert r.status_code == 400 and "error" in r.json(), b
    assert c.post("/api/views", json={"series_uid": "nope", "name": "n",
                                      "camera": CAM}).status_code == 404
    assert c.put(f"/api/views/{v['id']}", json={"series_uid": "UE"}).status_code == 400

    # on the other date: points mapped, up mapped as a direction, flagged approximate
    m = c.get(f"/api/views/{v['id']}/mapped", params={"series": "UE"}).json()
    assert m["approximate"] is True and m["series_uid"] == "UE" and m["set_id"] == sid
    assert m["quality_state"] == "ok"
    assert np.allclose(m["camera"]["position_lps"], np.add(CAM["position_lps"], SHIFT), atol=1)
    assert np.allclose(m["camera"]["target_lps"], np.add(CAM["target_lps"], SHIFT), atol=1)
    assert np.allclose(m["camera"]["up_lps"], [0, 0, 1], atol=0.02)
    assert np.linalg.norm(m["camera"]["up_lps"]) == pytest.approx(1.0)
    own = c.get(f"/api/views/{v['id']}/mapped", params={"series": "UR"}).json()
    assert own["approximate"] is False and own["camera"] == v["camera"]
    c.post(f"/api/compare/sets/{sid}/members/UE/quality", json={"flag": "off"})
    assert c.get(f"/api/views/{v['id']}/mapped", params={"series": "UE"}).status_code == 404
    assert c.get(f"/api/views/{v['id']}/mapped").status_code == 400

    assert c.delete(f"/api/views/{v['id']}").json() == {"ok": True}
    assert c.get(f"/api/views/{v['id']}").status_code == 404
    assert c.delete(f"/api/views/{v['id']}").status_code == 404


def test_capture_upload_and_delete(pair):
    c, _ = pair
    v = c.post("/api/views", json={"series_uid": "UR", "name": "n", "camera": CAM}).json()
    data = png_bytes(40, 30)
    r = upload(c, data, view_id=v["id"])
    assert r.status_code == 200, r.text
    cap = r.json()
    assert (cap["width"], cap["height"]) == (40, 30) and cap["view_id"] == v["id"]
    assert cap["study_uid"] == "SR" and cap["path"] == f"captures/{cap['id']}.png"
    path = config.DATA_DIR / "captures" / f"{cap['id']}.png"
    assert path.read_bytes() == data
    g = c.get(cap["url"])
    assert g.status_code == 200 and g.headers["content-type"] == "image/png" and g.content == data
    assert c.get("/api/captures", params={"study_uid": "SR"}).json()[0]["id"] == cap["id"]
    assert upload(c, data, view_id=999).status_code == 404
    assert upload(c, data, measurement_id="x").status_code == 400
    assert upload(c, data, series_uid="nope").status_code == 404
    assert c.delete(f"/api/captures/{cap['id']}").json() == {"ok": True}
    assert not path.exists()
    assert c.get(cap["url"]).status_code == 404
    assert c.delete(f"/api/captures/{cap['id']}").status_code == 404


def test_capture_upload_rejects_non_png(pair):
    c, _ = pair
    buf = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buf, "JPEG")
    sig = b"\x89PNG\r\n\x1a\n"
    for data in (buf.getvalue(), b"GIF89a" + bytes(40), sig + bytes(4), b"",
                 sig + bytes(4) + b"IHDX" + bytes(40)):
        r = upload(c, data)
        assert r.status_code == 400 and r.json()["error"] == "That file is not a PNG picture"
    # the body must be the PNG itself (no multipart forms)
    assert upload(c, png_bytes(), ctype="multipart/form-data; boundary=x").status_code == 415
    assert c.post("/api/captures", files={"file": ("a.png", png_bytes(), "image/png")},
                  params={"series_uid": "UR"}).status_code == 415
    assert upload(c, png_bytes(), study_uid="SE").status_code == 400  # series not in that study
    assert upload(c, png_bytes(), approximate="maybe").status_code == 400
    assert views_store.list_captures(1) == []
    assert leftovers() == []  # no temporary file left behind


def test_capture_size_limit(pair, monkeypatch):
    c, _ = pair
    assert views_api.MAX_CAPTURE_BYTES == 20 * 1024 * 1024
    # keep the scratch small: the same check with a 4 kB limit
    monkeypatch.setattr(views_api, "MAX_CAPTURE_BYTES", 4096)
    small = png_bytes()
    exact = small + bytes(4096 - len(small))
    assert upload(c, exact).status_code == 200
    r = upload(c, exact + bytes(1))  # declared too big: refused before reading
    assert r.status_code == 413 and "too big" in r.json()["error"]

    def chunks():  # no Content-Length: counted while streaming
        yield exact
        yield bytes(10)
    r = c.post("/api/captures", content=chunks(), headers={"content-type": "image/png"},
               params={"series_uid": "UR"})
    assert r.status_code == 413
    assert len(views_store.list_captures(1)) == 1
    assert leftovers() == [f"{views_store.list_captures(1)[0]['id']}.png"]


def test_capture_approximate_flag(pair):
    c, _ = pair
    v = c.post("/api/views", json={"series_uid": "UR", "name": "n", "camera": CAM}).json()
    own = upload(c, png_bytes(), view_id=v["id"]).json()
    mapped = upload(c, png_bytes(), series_uid="UE", view_id=v["id"]).json()
    told = upload(c, png_bytes(), approximate=1).json()
    assert (own["approximate"], mapped["approximate"], told["approximate"]) == (False, True, True)
    # stored: still approximate after the view (and its study) is gone
    c.delete("/api/studies/SR")
    assert c.get(f"/api/captures/{mapped['id']}").json()["approximate"] is True
    g = c.get(mapped["url"])
    assert g.status_code == 200 and g.headers["x-content-type-options"] == "nosniff"


def test_view_targets(pair):
    c, sid = pair
    v = c.post("/api/views", json={"series_uid": "UR", "name": "n", "camera": CAM}).json()
    t = c.get(f"/api/views/{v['id']}/targets").json()
    assert t == [{"series_uid": "UE", "study_uid": "SE", "date": "2024-02-06",
                  "description": t[0]["description"]}]
    c.post(f"/api/compare/sets/{sid}/members/UE/quality", json={"flag": "off"})
    assert c.get(f"/api/views/{v['id']}/targets").json() == []
    assert c.get("/api/views/999/targets").status_code == 404
