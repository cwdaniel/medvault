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
