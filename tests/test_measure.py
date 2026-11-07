"""Measurement maths, X-ray scale rules, brightness, storage and API."""
import numpy as np
import pytest
from fastapi.testclient import TestClient
from pydicom.dataset import Dataset

from conftest import phantom, write_series
from medvault import app as medapp, imaging
from medvault.measure import compute, spacing, store


@pytest.fixture
def client(mv):
    return TestClient(medapp.app)


def _mr(mv, study="SA", uid="UA", nz=24):
    return write_series(mv, study_uid=study, series_uid=uid, study_date="20250102",
                        study_desc="MRI BRAIN", series_desc="T1",
                        volume=phantom(shape=(nz, 48, 48)), spacing=(4.0, 1.0, 1.0),
                        origin=(-24, -24, -40))


def _cr(mv, extra, study="SX", uid="UX"):
    return write_series(mv, study_uid=study, series_uid=uid, study_date="20250103",
                        study_desc="CHEST", series_desc="PA", volume=phantom(shape=(1, 64, 64))[0:1],
                        spacing=(1.0, 1.0, 1.0), modality="CR", extra=extra)


# ---- maths --------------------------------------------------------------------------------

def test_ruler_in_plane():
    r = compute.measure("ruler", points_lps=[[0, 0, 0], [30, 0, 0]], pixel_points=None,
                        scale=None, voxel_mm=(0.5, 0.5, 5.0), plane_normal=[0, 0, 1])
    assert r["values"]["length_mm"] == pytest.approx(30.0)
    assert r["precision"]["mm"] == pytest.approx(0.5)


def test_ruler_precision_through_plane():
    r = compute.measure("ruler", [[0, 0, 0], [0, 0, 20]], None, None, (0.5, 0.5, 5.0), None)
    assert r["values"]["length_mm"] == pytest.approx(20.0)
    assert r["precision"]["mm"] == pytest.approx(5.0)
    d = compute.measure("ruler", [[0, 0, 0], [3, 0, 4]], None, None, (0.5, 0.5, 5.0), None)
    assert d["precision"]["mm"] == pytest.approx(np.hypot(0.6 * 0.5, 0.8 * 5.0))


def test_diameters():
    r = compute.measure("diameters", [[0, 0, 0], [12, 0, 0], [6, -4, 0], [6, 4, 0]],
                        None, None, (1, 1, 1), None)
    assert r["values"]["long_mm"] == pytest.approx(12.0)
    assert r["values"]["short_mm"] == pytest.approx(8.0)
    assert compute.format_values("diameters", r["values"]) == "12 × 8 mm"


def test_angle_right():
    r = compute.measure("angle", [[1, 0, 0], [0, 0, 0], [0, 1, 0]], None, None, (1, 1, 1), None)
    assert r["values"]["angle_deg"] == pytest.approx(90.0)
    assert compute.format_values("angle", r["values"]) == "90°"


def test_area_square():
    sq = [[0, 0, 3], [10, 0, 3], [10, 10, 3], [0, 10, 3]]
    r = compute.measure("area", sq, None, None, (1, 1, 1), [0, 0, 1])
    assert r["values"]["area_mm2"] == pytest.approx(100.0)
    assert r["precision"]["mm2"] == pytest.approx(40.0)  # perimeter x one voxel


def test_oblique_axes():
    axes = np.array([[0, 1, 0], [1, 0, 0], [0, 0, 1]], float).T  # row dir = +y, col dir = +x
    r = compute.measure("ruler", [[0, 0, 0], [10, 0, 0]], None, None, (2.0, 1.0, 5.0), None,
                        axes=axes)
    assert r["precision"]["mm"] == pytest.approx(1.0)  # along x = the column direction


def test_pixel_measure_without_scale():
    r = compute.measure("ruler", None, [[0, 0], [3, 4]], spacing.image_scale(Dataset()), None, None)
    assert r["values"] == {"length_px": pytest.approx(5.0)}
    assert r["note"] == "no scale on this image"
    assert compute.format_values("ruler", r["values"]) == "5 px"


# ---- X-ray scale --------------------------------------------------------------------------

def test_xray_scale_corrected():
    ds = Dataset()
    ds.ImagerPixelSpacing = [0.15, 0.15]
    ds.EstimatedRadiographicMagnificationFactor = 1.12
    s = spacing.image_scale(ds)
    assert s["mm_per_px"] == pytest.approx((0.15 / 1.12, 0.15 / 1.12))
    assert s["corrected"] is True and s["note"] == "corrected for magnification ×1.12"


def test_xray_scale_detector():
    ds = Dataset()
    ds.ImagerPixelSpacing = [0.15, 0.2]
    s = spacing.image_scale(ds)
    assert s["kind"] == "detector" and s["mm_per_px"] == pytest.approx((0.15, 0.2))
    assert s["note"] == "measured at the detector — the real size is usually 5–15% smaller"


def test_xray_scale_none():
    s = spacing.image_scale(Dataset())
    assert s["kind"] == "none" and s["mm_per_px"] is None and s["note"] == "no scale on this image"


def test_scale_pixelspacing_wins():
    ds = Dataset()
    ds.PixelSpacing = [0.5, 0.25]
    ds.ImagerPixelSpacing = [0.15, 0.15]
    ds.Modality = "CT"
    ds.ImagePositionPatient = [0, 0, 0]
    s = spacing.image_scale(ds)
    assert s["kind"] == "tomo" and s["mm_per_px"] == (0.5, 0.25)
    ds.PixelSpacingCalibrationType = "GEOMETRY"
    assert spacing.image_scale(ds)["kind"] == "calibrated"


# ---- brightness ---------------------------------------------------------------------------

def test_brightness_ct_hu(mv):
    vol = np.full((1, 16, 16), 1024 + 40, np.float32)
    vol[0, 4:8, 4:8] = 1024 + 100
    vol[0, 0, 0], vol[0, 15, 15] = 0, 65535  # stored range 0..65535 -> slope 1, intercept 0
    write_series(mv, study_uid="SC", series_uid="UC", study_date="20250101", study_desc="CT",
                 series_desc="x", volume=vol, spacing=(1, 1, 1), modality="CT",
                 extra={"RescaleSlope": "1", "RescaleIntercept": "-1024"})
    px, _ = imaging.get_image("UC", 0)
    mask = np.zeros(px.shape, bool)
    mask[4:8, 4:8] = True
    b = compute.brightness(px, mask, "CT")
    assert b["units"] == "HU" and b["mean"] == pytest.approx(100.0) and b["sd"] == pytest.approx(0)
    assert b["min"] == pytest.approx(100.0) and b["max"] == pytest.approx(100.0)


def test_brightness_mr_relative():
    px = np.arange(16.0).reshape(4, 4)
    b = compute.brightness(px, px > 7, "MR")
    assert b["units"] == "relative brightness (no units on MRI)"
    assert b["mean"] == pytest.approx(11.5)


# ---- API ----------------------------------------------------------------------------------

def test_xray_pixel_measurement(mv, client):
    _cr(mv, {"PixelSpacing": None, "ImagerPixelSpacing": [0.15, 0.15],
             "EstimatedRadiographicMagnificationFactor": 1.5})
    r = client.post("/api/measurements", json={"series_uid": "UX", "kind": "ruler",
                                               "image_index": 0,
                                               "pixel_points": [[0, 0], [30, 40]]})
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["sop_instance_uid"] and m["frame"] is None and m["points_lps"] is None
    assert m["values"]["length_mm"] == pytest.approx(5.0)  # 50 px x 0.1 mm
    assert m["note"].startswith("corrected for magnification") and m["text"] == "5 mm"
    assert client.get(f"/api/series/UX/image/0/measurements").json()[0]["display"]["mode"] == "full"
    # no scale: pixels
    _cr(mv, {"PixelSpacing": None}, study="SY", uid="UY")
    m = client.post("/api/measurements", json={"series_uid": "UY", "kind": "ruler",
                                               "image_index": 0,
                                               "pixel_points": [[0, 0], [3, 4]]}).json()
    assert m["values"] == {"length_px": 5.0} and m["note"] == "no scale on this image"


def test_mr_measurement_and_display(mv, client):
    _mr(mv)
    # drawn on image 10 (z = 0): 10 px along x
    m = client.post("/api/measurements", json={"series_uid": "UA", "kind": "ruler",
                                               "image_index": 10,
                                               "pixel_points": [[10, 20], [20, 20]],
                                               "label": "lesion"}).json()
    assert m["study_uid"] == "SA" and m["points_lps"] and m["pixel_points"] is None
    assert m["values"]["length_mm"] == pytest.approx(10.0)
    assert m["precision"]["mm"] == pytest.approx(1.0)
    here = client.get("/api/series/UA/image/10/measurements").json()
    assert here[0]["display"]["mode"] == "full" and len(here[0]["display"]["points"]) == 2
    assert client.get("/api/series/UA/image/11/measurements").json()[0]["display"]["mode"] == "chip"
    assert client.get("/api/series/UA/image/20/measurements").json() == []
    # from the 3D view: a line through the slices
    r = client.post("/api/measurements", json={"series_uid": "UA", "kind": "ruler",
                                               "points_ras": [[0, 0, -12], [0, 0, 12]]})
    assert r.status_code == 200, r.text
    assert r.json()["values"]["length_mm"] == pytest.approx(24.0)
    assert r.json()["precision"]["mm"] == pytest.approx(4.0)
    a = client.post("/api/measurements", json={"series_uid": "UA", "kind": "area",
                                               "points_ras": [[0, 0, 0], [-10, 0, 0], [-10, -10, 0]],
                                               "plane_normal_ras": [0, 0, 1]}).json()
    assert a["values"]["area_mm2"] == pytest.approx(50.0) and a["text"] == "50 mm²"
    out = client.post("/api/measurements", json={"series_uid": "UA", "kind": "ruler",
                                                 "points_ras": [[0, 0, 0], [500, 0, 0]]})
    assert out.status_code == 400


def test_crud_and_cascade(mv, client):
    _mr(mv)
    m = client.post("/api/measurements", json={"series_uid": "UA", "kind": "angle",
                                               "image_index": 5,
                                               "pixel_points": [[10, 5], [5, 5], [5, 10]]}).json()
    assert m["values"]["angle_deg"] == pytest.approx(90.0) and m["text"] == "90°"
    assert client.get(f"/api/measurements/{m['id']}").json()["id"] == m["id"]
    r = client.put(f"/api/measurements/{m['id']}", json={"label": "x", "color": "#00ff00"})
    assert r.json()["label"] == "x" and r.json()["color"] == "#00ff00"
    assert client.put(f"/api/measurements/{m['id']}", json={"kind": "ruler"}).status_code == 400
    assert client.put(f"/api/measurements/{m['id']}", json={"color": "red"}).status_code == 400
    assert len(client.get("/api/measurements", params={"study_uid": "SA"}).json()) == 1
    assert client.get("/api/measurements/999").status_code == 404
    assert client.delete(f"/api/measurements/{m['id']}").json() == {"ok": True}
    assert client.get(f"/api/measurements/{m['id']}").status_code == 404
    client.post("/api/measurements", json={"series_uid": "UA", "kind": "ruler", "image_index": 5,
                                           "pixel_points": [[1, 1], [2, 2]]})
    assert client.delete("/api/studies/SA").status_code == 200
    assert store.list_for_study("SA") == []


def test_api_validation(mv, client):
    _mr(mv)

    def post(**kw):
        body = {"series_uid": "UA", "kind": "ruler", "image_index": 5,
                "pixel_points": [[1, 1], [2, 2]], **kw}
        return client.post("/api/measurements", json=body)

    assert post().status_code == 200
    assert post(pixel_points=[[1, 1], [2, 2], [3, 3]]).status_code == 400
    assert post(color="red").status_code == 400
    assert post(label="x" * 121).status_code == 400
    assert post(label="x" * 120).status_code == 200
    assert post(kind="blob").status_code == 400
    assert post(series_uid="nope").status_code == 404
    assert post(pixel_points=[[1, 1], [99, 2]]).status_code == 400
    assert post(kind="angle", pixel_points=[[1, 1], [1, 1], [2, 2]]).status_code == 400
    assert post(kind="area", pixel_points=[[1, 1], [2, 2]]).status_code == 400
    assert post(image_index=99).status_code == 400


# ---- review fixes -------------------------------------------------------------------------

def _xr(**kw):
    ds = Dataset()
    ds.Modality = "CR"
    for k, v in kw.items():
        setattr(ds, k, v)
    return ds


def test_projection_pixelspacing_copy_of_imager_is_not_calibrated():
    s = spacing.image_scale(_xr(PixelSpacing=[0.15, 0.15], ImagerPixelSpacing=[0.15, 0.15]))
    assert s["kind"] == "detector" and s["note"].startswith("measured at the detector")
    s = spacing.image_scale(_xr(PixelSpacing=[0.15, 0.15], ImagerPixelSpacing=[0.15, 0.15],
                                EstimatedRadiographicMagnificationFactor=1.25))
    assert s["kind"] == "calibrated" and s["corrected"] is True
    assert s["mm_per_px"] == pytest.approx((0.12, 0.12))
    s = spacing.image_scale(_xr(PixelSpacing=[0.1, 0.1], ImagerPixelSpacing=[0.15, 0.15]))
    assert s["kind"] == "calibrated" and s["mm_per_px"] == (0.1, 0.1) and not s["corrected"]
    s = spacing.image_scale(_xr(PixelSpacing=[0.15, 0.15], ImagerPixelSpacing=[0.15, 0.15],
                                PixelSpacingCalibrationType="FIDUCIAL"))
    assert s["kind"] == "calibrated"
    mg = Dataset()
    mg.Modality = "MG"
    mg.PixelSpacing = mg.ImagerPixelSpacing = [0.07, 0.07]
    assert spacing.image_scale(mg)["kind"] == "detector"


def test_through_plane_ruler_display(mv, client):
    _mr(mv)  # image k lies at z = -40 + 4k; half_tol 2
    m = client.post("/api/measurements", json={"series_uid": "UA", "kind": "ruler",
                                               "points_ras": [[0, 0, -12], [0, 0, 12]]}).json()
    d10 = client.get("/api/series/UA/image/10/measurements").json()[0]["display"]
    assert d10["mode"] == "intersection" and len(d10["points"]) == 1
    d15 = client.get("/api/series/UA/image/15/measurements").json()[0]["display"]
    assert d15["mode"] == "chip" and d15["dist_mm"] == pytest.approx(8.0)
    assert client.get("/api/series/UA/image/20/measurements").json() == []
    assert m["precision"]["between_slices_mm"] == pytest.approx(4.0)
    assert m["precision"]["in_plane_mm"] == pytest.approx(1.0)
    assert m["precision_text"] == "± 1 mm in-plane, ± 4 mm between slices"
    # entirely inside one slice's half-thickness: drawn in full
    client.post("/api/measurements", json={"series_uid": "UA", "kind": "ruler",
                                           "points_ras": [[0, 0, 0], [-10, 0, 1]]})
    shown = client.get("/api/series/UA/image/10/measurements").json()
    assert [x["display"]["mode"] for x in shown] == ["intersection", "full"]


def test_diameters_order_and_perpendicular():
    sq = [[0, 0, 0], [8, 0, 0], [4, -6, 0], [4, 6, 0]]  # short pair given first
    r = compute.measure("diameters", sq, None, None, (1, 1, 1), None)
    assert r["values"]["long_mm"] == pytest.approx(12.0)
    assert r["values"]["short_mm"] == pytest.approx(8.0)
    with pytest.raises(ValueError, match="right angles"):
        compute.measure("diameters", [[0, 0, 0], [12, 0, 0], [0, 0, 0], [6, 6, 0]],
                        None, None, (1, 1, 1), None)


def test_diameters_api_rejects_skew(mv, client):
    _mr(mv)
    r = client.post("/api/measurements", json={"series_uid": "UA", "kind": "diameters",
                                               "image_index": 5,
                                               "pixel_points": [[5, 5], [25, 5], [10, 10], [20, 18]]})
    assert r.status_code == 400 and r.json()["error"] == "The two diameters must be at right angles."


def test_points_ras_malformed_is_400(mv, client):
    _mr(mv)
    for pts in ([], [[0, 0, 0]], [[0, 0, 0]] * 3, "x", [[0, 0]] * 2):
        r = client.post("/api/measurements", json={"series_uid": "UA", "kind": "ruler",
                                                   "points_ras": pts})
        assert r.status_code == 400, pts


def test_precision_text():
    assert compute.format_precision({"mm": 0.5, "in_plane_mm": 0.5, "between_slices_mm": 0.5}) \
        == "± 0.5 mm"
    assert compute.format_precision({"mm": 2, "in_plane_mm": 0.5, "between_slices_mm": 2.5}) \
        == "± 0.5 mm in-plane, ± 2.5 mm between slices"
    assert compute.format_precision({"px": 1.0}) == "± 1 px"
    # an angle or area gives its own figure, not the voxel size it came from
    assert compute.format_precision({"deg": 1.25, "in_plane_mm": 0.5,
                                     "between_slices_mm": 2.5}) == "± 1.2°"
    assert compute.format_precision({"mm2": 30.0, "in_plane_mm": 0.5,
                                     "between_slices_mm": 2.5}) == "± 30 mm²"
