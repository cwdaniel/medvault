"""What the 2D viewer's measuring tools need from the API: brightness inside an outline,
where a measurement is shown (locate), the dates it can be re-measured on (targets) and its
picture for report cards (snapshot.png)."""
import numpy as np
import pytest

from conftest import write_series
from medvault.measure import compute
from test_measure import _cr, _mr
from test_tags_api import client, pair  # noqa: F401  (the compare fixture)

SQUARE = [[4, 4], [7, 4], [7, 7], [4, 7]]  # pixel centres 4..7 inside: a 4 x 4 block


def _ct(mv):
    vol = np.full((3, 16, 16), 1024 + 40, np.float32)
    vol[:, 4:8, 4:8] = 1024 + 100
    vol[:, 0, 0], vol[:, 15, 15] = 0, 65535
    write_series(mv, study_uid="SC", series_uid="UC", study_date="20250101", study_desc="CT",
                 series_desc="x", volume=vol, spacing=(2, 1, 1), modality="CT",
                 extra={"RescaleSlope": "1", "RescaleIntercept": "-1024"})


def test_brightness_on_ct_area(mv, client):
    _ct(mv)
    r = client.post("/api/measurements", json={"series_uid": "UC", "kind": "area",
                                               "image_index": 1, "pixel_points": SQUARE,
                                               "brightness": True})
    assert r.status_code == 200, r.text
    m = r.json()
    b = m["values"]["brightness"]
    assert b["units"] == "HU" and b["mean"] == pytest.approx(100.0) and b["pixels"] == 16
    assert m["values"]["area_mm2"] == pytest.approx(9.0)
    assert m["brightness_text"] == "mean 100 HU, SD 0 HU, range 100 to 100 HU"
    assert m["text"] == "9 mm²"
    # a plain area has no brightness
    a = client.post("/api/measurements", json={"series_uid": "UC", "kind": "area",
                                               "image_index": 1, "pixel_points": SQUARE}).json()
    assert "brightness" not in a["values"] and a["brightness_text"] == ""


def test_brightness_mr_units_and_refusals(mv, client):
    _mr(mv)
    m = client.post("/api/measurements", json={"series_uid": "UA", "kind": "area",
                                               "image_index": 10,
                                               "pixel_points": [[10, 10], [30, 10], [30, 30]],
                                               "brightness": True}).json()
    assert m["values"]["brightness"]["units"] == compute.MR_UNITS
    assert m["brightness_text"].endswith("— relative brightness (no units on MRI)")
    bad = [dict(kind="ruler", pixel_points=[[1, 1], [5, 5]], brightness=True),
           dict(kind="area", pixel_points=SQUARE, brightness="yes")]
    for b in bad:
        r = client.post("/api/measurements", json={"series_uid": "UA", "image_index": 10, **b})
        assert r.status_code == 400, b


def test_locate_and_snapshot(mv, client):
    _mr(mv)
    m = client.post("/api/measurements", json={"series_uid": "UA", "kind": "ruler",
                                               "image_index": 12,
                                               "pixel_points": [[10, 20], [20, 20]]}).json()
    assert client.get(f"/api/measurements/{m['id']}/locate").json() == {"image_index": 12}
    r = client.get(f"/api/measurements/{m['id']}/snapshot.png?size=256")
    assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert client.get(f"/api/measurements/{m['id']}/snapshot.png?size=x").status_code == 400
    assert client.get("/api/measurements/999/locate").status_code == 404
    assert client.get("/api/measurements/999/snapshot.png").status_code == 404
    # an X-ray measurement: located by its image, no other dates
    _cr(mv, {"PixelSpacing": None, "ImagerPixelSpacing": [0.15, 0.15]})
    x = client.post("/api/measurements", json={"series_uid": "UX", "kind": "ruler",
                                               "image_index": 0,
                                               "pixel_points": [[0, 0], [30, 40]]}).json()
    assert client.get(f"/api/measurements/{x['id']}/locate").json() == {"image_index": 0}
    assert client.get(f"/api/measurements/{x['id']}/targets").json() == []


def test_targets_lists_linked_dates(pair):
    c, sid = pair
    m = c.post("/api/measurements", json={
        "series_uid": "UR", "kind": "ruler", "image_index": 20,
        "pixel_points": [[14, 20], [22, 20]]}).json()
    t = c.get(f"/api/measurements/{m['id']}/targets").json()
    assert [(x["series_uid"], x["date"], x["measurement_id"]) for x in t] == \
        [("UE", "2024-02-06", None)]
    n = c.post(f"/api/measurements/{m['id']}/same-spot", json={"target_series_uid": "UE"}).json()
    t = c.get(f"/api/measurements/{m['id']}/targets").json()
    assert t[0]["measurement_id"] == n["id"]
    # flagged off: no longer offered
    c.post(f"/api/compare/sets/{sid}/members/UE/quality", json={"flag": "off"})
    assert c.get(f"/api/measurements/{m['id']}/targets").json() == []


# ---- adjusting the points (PUT with geometry) ---------------------------------------------

def test_put_moves_points_and_recomputes(mv, client):
    _mr(mv)
    m = client.post("/api/measurements", json={"series_uid": "UA", "kind": "ruler",
                                               "image_index": 10, "label": "spot",
                                               "pixel_points": [[10, 20], [20, 20]]}).json()
    r = client.put(f"/api/measurements/{m['id']}", json={"image_index": 12,
                                                         "pixel_points": [[10, 20], [30, 20]]})
    assert r.status_code == 200, r.text
    n = r.json()
    assert n["values"]["length_mm"] == pytest.approx(20.0) and n["text"] == "20 mm"
    assert n["label"] == "spot" and n["kind"] == "ruler" and n["approximate"] is False
    assert client.get(f"/api/measurements/{m['id']}/locate").json() == {"image_index": 12}
    bad = [{"image_index": 12, "pixel_points": [[1, 1], [2, 2], [3, 3]]},   # wrong count
           {"image_index": 12, "pixel_points": [[1, 1], [999, 2]]},          # off the image
           {"image_index": 999, "pixel_points": [[1, 1], [2, 2]]},
           {"pixel_points": [[1, 1], [2, 2]]},                               # no image
           {"kind": "angle"}]
    for b in bad:
        assert client.put(f"/api/measurements/{m['id']}", json=b).status_code == 400, b
    assert client.get(f"/api/measurements/{m['id']}").json()["text"] == "20 mm"


def test_put_keeps_brightness_and_xray_image(mv, client):
    _ct(mv)
    a = client.post("/api/measurements", json={"series_uid": "UC", "kind": "area",
                                               "image_index": 1, "pixel_points": SQUARE,
                                               "brightness": True}).json()
    n = client.put(f"/api/measurements/{a['id']}", json={
        "image_index": 1, "pixel_points": [[0, 8], [3, 8], [3, 11], [0, 11]]}).json()
    assert n["values"]["brightness"]["mean"] == pytest.approx(40.0)  # moved off the bright block
    _cr(mv, {"PixelSpacing": None, "ImagerPixelSpacing": [0.15, 0.15]})
    x = client.post("/api/measurements", json={"series_uid": "UX", "kind": "ruler",
                                               "image_index": 0,
                                               "pixel_points": [[0, 0], [30, 40]]}).json()
    y = client.put(f"/api/measurements/{x['id']}", json={"image_index": 0,
                                                         "pixel_points": [[0, 0], [36, 48]]}).json()
    assert y["values"]["length_mm"] == pytest.approx(9.0) and y["points_lps"] is None
    assert y["sop_instance_uid"] == x["sop_instance_uid"] and y["frame"] == x["frame"]
    assert y["note"] == x["note"]
    # brightness can't be asked for on a volume
    r = client.post("/api/measurements", json={"series_uid": "UC", "kind": "volume_outlines",
                                               "brightness": True, "outlines": []})
    assert r.status_code == 400


def test_adjusting_a_mapped_measurement_shows_in_the_chain(pair):
    c, _ = pair
    m = c.post("/api/measurements", json={"series_uid": "UR", "kind": "ruler", "image_index": 20,
                                          "pixel_points": [[14, 20], [22, 20]]}).json()
    n = c.post(f"/api/measurements/{m['id']}/same-spot", json={"target_series_uid": "UE"}).json()
    assert n["approximate"] is True
    i = c.get(f"/api/measurements/{n['id']}/locate").json()["image_index"]
    a = c.put(f"/api/measurements/{n['id']}", json={"image_index": i,
                                                    "pixel_points": [[14, 20], [26, 20]]}).json()
    assert a["approximate"] is False and a["source_measurement_id"] == m["id"]
    assert a["text"] == "18 mm"  # 12 px x 1.5 mm
    ch = c.get(f"/api/measurements/{m['id']}/chain").json()
    assert [e["text"] for e in ch] == ["18 mm", "12 mm"]
    assert [e["approximate"] for e in ch] == [False, False]
