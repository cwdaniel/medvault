"""Volumes (outlines on slices, region grow), the diameters right-angle check in mm, and
"measure the same spot on another date" with its chain."""
import math

import numpy as np
import pytest
from fastapi.testclient import TestClient

from conftest import phantom, write_series
from medvault import app as medapp
from medvault.measure import api as measure_api, compute, store, volume
from test_tags_api import SHIFT, client, pair  # noqa: F401  (the compare fixture)

NO_GEOMETRY = "This image has no 3D position, so it can't be matched to another date."


def _post(c, **body):
    return c.post("/api/measurements", json=body)


def _sphere_series(mv, uid="UG", r=8.0, n=64, sp=1.0, bright=1000.0):
    c = (n - 1) / 2
    z, y, x = np.ogrid[0:n, 0:n, 0:n]
    d = np.sqrt(((x - c) * sp) ** 2 + ((y - c) * sp) ** 2 + ((z - c) * sp) ** 2)
    vol = np.where(d <= r, bright, 0.0).astype(np.float32)
    o = -c * sp
    write_series(mv, study_uid="SG", series_uid=uid, study_date="20250101", study_desc="CT",
                 series_desc="sphere", volume=vol, spacing=(sp, sp, sp), origin=(o, o, o),
                 modality="CT")
    return uid


# ---- volume maths -------------------------------------------------------------------------

def test_volume_from_outlines_cylinder():
    th = np.linspace(0, 2 * np.pi, 128, endpoint=False)
    outs = [[[10 * math.cos(a), 10 * math.sin(a), z] for a in th] for z in (0.0, 5.0, 10.0)]
    r = volume.from_outlines(outs, [0, 0, 1])
    assert r["volume_ml"] == pytest.approx(math.pi * 100 * 15 / 1000, rel=0.02)
    # each end is uncertain by half a slice of the end outline
    assert r["precision_ml"] == pytest.approx(2 * 2.5 * math.pi * 100 / 1000, rel=0.02)
    with_px = volume.from_outlines(outs, [0, 0, 1], voxel_mm=(0.5, 0.5, 5.0))
    assert with_px["precision_ml"] > r["precision_ml"]
    with pytest.raises(ValueError):
        volume.from_outlines(outs[:1], [0, 0, 1])
    with pytest.raises(ValueError):
        volume.from_outlines([outs[0], outs[0]], [0, 0, 1])  # both on one slice


def test_grow_sphere(mv):
    uid = _sphere_series(mv)
    g = volume.grow(uid, [0.0, 0.0, 0.0], 300)
    want = 4 / 3 * math.pi * 512 / 1000
    assert g["volume_ml"] == pytest.approx(want, rel=0.10)
    assert 0 < g["precision_ml"] < 0.5 * want
    assert g["voxels"] == int(g["mask"].sum())
    assert g["mask_bbox"]["size"] == list(g["mask"].shape[::-1])
    assert all(15 <= s <= 18 for s in g["mask_bbox"]["size"])
    assert g["limited"] is False


def test_grow_api_and_mask(mv):
    c = TestClient(medapp.app)
    uid = _sphere_series(mv)
    r = _post(c, series_uid=uid, kind="volume_grow", points_ras=[[0, 0, 0]], tolerance=300)
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["values"]["volume_ml"] == pytest.approx(2.14, rel=0.1)
    assert " mL · " in m["text"] and m["text"].endswith(" mm") and m["precision_text"].startswith("± ")
    assert m["points_lps"] == [[0.0, 0.0, 0.0]] or np.allclose(m["points_lps"], [[0, 0, 0]])
    b = c.get(f"/api/measurements/{m['id']}/mask.bin")
    assert b.status_code == 200 and b.headers["content-type"] == "application/octet-stream"
    sx, sy, sz = (int(v) for v in b.headers["x-mask-size"].split(","))
    arr = np.frombuffer(b.content, np.uint8)
    assert arr.size == sx * sy * sz and int(arr.sum()) == m["values"]["voxels"]
    # a lost mask file is grown again
    store.mask_path(m["id"]).unlink()
    assert c.get(f"/api/measurements/{m['id']}/mask.bin").content == b.content
    # shown on the image through the seed
    on = c.get(f"/api/series/{uid}/image/32/measurements").json()
    assert [o["measurement"]["id"] for o in on] == [m["id"]]
    # the 2D way: a click on an image
    r2 = _post(c, series_uid=uid, kind="volume_grow", image_index=32, pixel_points=[[32, 32]],
               tolerance=300)
    assert r2.status_code == 200 and r2.json()["sop_instance_uid"]
    for bad in (dict(tolerance=0), dict(tolerance="x"), dict(points_ras=[[0, 0, 0], [1, 1, 1]])):
        body = dict(series_uid=uid, kind="volume_grow", points_ras=[[0, 0, 0]], tolerance=300)
        body.update(bad)
        assert _post(c, **body).status_code == 400, bad
    ruler = _post(c, series_uid=uid, kind="ruler", points_ras=[[0, 0, 0], [5, 0, 0]]).json()
    assert c.get(f"/api/measurements/{ruler['id']}/mask.bin").status_code == 404
    assert c.delete(f"/api/measurements/{m['id']}").status_code == 200
    assert not store.mask_path(m["id"]).exists()


def test_grow_too_big(mv):
    c = TestClient(medapp.app)
    write_series(mv, study_uid="SU", series_uid="UU", study_date="20250101", study_desc="CT",
                 series_desc="flat", volume=np.full((48, 48, 48), 500, np.float32),
                 spacing=(2.0, 2.0, 2.0), origin=(-47, -47, -47), modality="CT")
    r = _post(c, series_uid="UU", kind="volume_grow", points_ras=[[0, 0, 0]], tolerance=50)
    assert r.status_code == 400 and r.json()["error"] == "Too big — lower the tolerance"
    with pytest.raises(volume.GrowTooBig):
        volume.grow("UU", [0, 0, 0], 50)


def test_volume_outlines_api(mv):
    c = TestClient(medapp.app)
    write_series(mv, study_uid="SA", series_uid="UA", study_date="20250102",
                 study_desc="MRI BRAIN", series_desc="T1", volume=phantom(shape=(24, 48, 48)),
                 spacing=(4.0, 1.0, 1.0), origin=(-24, -24, -40))
    sq = [[10, 10], [20, 10], [20, 20], [10, 20]]  # 10 x 10 mm on 1 mm pixels
    r = _post(c, series_uid="UA", kind="volume_outlines",
              outlines=[{"image_index": i, "pixel_points": sq} for i in (8, 10, 12)])
    assert r.status_code == 200, r.text
    m = r.json()
    # slices 8 mm apart: 16 mm between the ends + 4 mm beyond each = 24 mm x 100 mm2
    assert m["values"]["volume_ml"] == pytest.approx(2.4) and m["text"] == "2.4 mL"
    assert len(m["points_lps"]) == 3
    on = c.get("/api/series/UA/image/10/measurements").json()
    assert on[0]["display"]["mode"] == "full" and len(on[0]["display"]["points"]) == 4
    assert c.get("/api/series/UA/image/9/measurements").json()[0]["display"]["mode"] == "chip"
    # from the 3D view
    ras = [[[-x, -y, z] for x, y in ((-5, -5), (5, -5), (5, 5), (-5, 5))] for z in (-8, 0, 8)]
    r = _post(c, series_uid="UA", kind="volume_outlines", outlines_ras=ras,
              plane_normal_ras=[0, 0, 1])
    assert r.status_code == 200 and r.json()["values"]["volume_ml"] == pytest.approx(2.4)
    bad = [dict(outlines=[{"image_index": 8, "pixel_points": sq}]),
           dict(outlines_ras=ras),                      # no plane normal
           dict(outlines=[{"image_index": 8, "pixel_points": sq[:2]},
                          {"image_index": 9, "pixel_points": sq}])]
    for b in bad:
        assert _post(c, series_uid="UA", kind="volume_outlines", **b).status_code == 400, b


def test_diameters_right_angle_judged_in_mm():
    """Pixels 2 mm tall and 1 mm wide: axes at right angles in mm pass even though they are
    not at right angles in pixels, and the other way round fails."""
    scale = {"mm_per_px": (2.0, 1.0), "note": None}
    # long axis (10, 10) px = (10, 20) mm; (-20, 10) mm = (-20, 5) px is at right angles
    ok = compute.measure("diameters", pixel_points=[[0, 0], [10, 10], [25, 0], [5, 5]],
                         scale=scale)
    assert ok["values"]["long_mm"] == pytest.approx(math.hypot(10, 20))
    assert ok["values"]["short_mm"] == pytest.approx(math.hypot(20, 10))
    with pytest.raises(ValueError, match="right angles"):  # perpendicular in px only
        compute.measure("diameters", pixel_points=[[0, 0], [10, 10], [10, 0], [0, 10]],
                        scale=scale)


# ---- same spot on another date ------------------------------------------------------------

def _diameters(c):
    # image 20 of UR, 1.5 mm pixels: long 8 px = 12 mm, short 16/3 px = 8 mm
    r = _post(c, series_uid="UR", kind="diameters", image_index=20, label="cyst",
              pixel_points=[[14, 20], [22, 20], [18, 20 - 8 / 3], [18, 20 + 8 / 3]])
    assert r.status_code == 200, r.text
    return r.json()


def test_same_spot_maps_and_links(pair):
    c, sid = pair
    m = _diameters(c)
    assert m["text"] == "12 × 8 mm" and m["approximate"] is False
    r = c.post(f"/api/measurements/{m['id']}/same-spot", json={"target_series_uid": "UE"})
    assert r.status_code == 200, r.text
    n = r.json()
    assert n["source_measurement_id"] == m["id"] and n["approximate"] is True
    assert n["series_uid"] == "UE" and n["study_uid"] == "SE" and n["set_id"] == sid
    assert n["quality_state"] == "ok" and n["label"] == "cyst"
    assert np.allclose(np.array(n["points_lps"]), np.array(m["points_lps"]) + SHIFT, atol=1.0)
    assert n["values"]["long_mm"] == pytest.approx(12.0, abs=0.05)
    assert n["values"]["short_mm"] == pytest.approx(8.0, abs=0.05)
    assert c.get(f"/api/measurements/{n['id']}").json()["approximate"] is True
    for mid in (m["id"], n["id"]):
        ch = c.get(f"/api/measurements/{mid}/chain").json()
        assert [e["date"] for e in ch] == ["2024-02-06", "2026-01-30"]
        assert [e["id"] for e in ch] == [n["id"], m["id"]]
        assert [e["series_uid"] for e in ch] == ["UE", "UR"]
        assert ch[0]["text"] == "12 × 8 mm" and ch[0]["values"]["long_mm"] > 11.9
    assert measure_api.chain_text(measure_api.chain_entries(m["id"])) == \
        "2024-02-06: 12 × 8 mm ± 1.5 mm (approx.) → 2026-01-30: 12 × 8 mm ± 1.5 mm"
    assert c.get("/api/measurements/999/chain").status_code == 404
    # a grown volume is grown again on the other date
    g = _post(c, series_uid="UR", kind="volume_grow", points_ras=[[-29, -29, 29]],
              tolerance=50).json()
    r = c.post(f"/api/measurements/{g['id']}/same-spot", json={"target_series_uid": "UE"})
    assert r.status_code == 200, r.text
    assert r.json()["values"]["volume_ml"] == pytest.approx(g["values"]["volume_ml"], rel=0.15)
    assert c.get(f"/api/measurements/{r.json()['id']}/mask.bin").status_code == 200
    # nothing to map onto: own scan, unknown scan, alignment flagged off
    assert c.post(f"/api/measurements/{m['id']}/same-spot",
                  json={"target_series_uid": "UR"}).status_code == 400
    assert c.post(f"/api/measurements/{m['id']}/same-spot",
                  json={"target_series_uid": "nope"}).status_code == 404
    c.post(f"/api/compare/sets/{sid}/members/UE/quality", json={"flag": "off"})
    r = c.post(f"/api/measurements/{m['id']}/same-spot", json={"target_series_uid": "UE"})
    assert r.status_code == 400 and r.json()["error"] == measure_api.NOT_LINKED


def test_same_spot_refused_without_geometry(pair):
    c, _ = pair
    write_series(None, study_uid="SX", series_uid="UX", study_date="20250103",
                 study_desc="CHEST", series_desc="PA", volume=phantom(shape=(1, 64, 64)),
                 spacing=(1.0, 1.0, 1.0), modality="CR")
    m = _post(c, series_uid="UX", kind="ruler", image_index=0,
              pixel_points=[[10, 10], [20, 10]]).json()
    assert m["points_lps"] is None
    r = c.post(f"/api/measurements/{m['id']}/same-spot", json={"target_series_uid": "UR"})
    assert r.status_code == 400 and r.json()["error"] == NO_GEOMETRY


def test_grow_reads_only_the_slab(mv, monkeypatch):
    """A tall series (160 slices at 1 mm): only the slices within 40 mm (+1) of the seed are
    read, nothing is cached, and mask_bbox indexes the whole series."""
    n, nz = 24, 160
    vol = np.zeros((nz, n, n), np.float32)
    z, y, x = np.ogrid[0:nz, 0:n, 0:n]
    vol[((x - 11.5) ** 2 + (y - 11.5) ** 2 + (z - 120) ** 2) <= 25] = 1000  # r = 5 at slice 120
    write_series(mv, study_uid="ST", series_uid="UT", study_date="20250101", study_desc="CT",
                 series_desc="tall", volume=vol, spacing=(1.0, 1.0, 1.0),
                 origin=(-11.5, -11.5, 0.0), modality="CT")
    read = []
    orig = volume.sitk.ImageSeriesReader.SetFileNames

    def spy(self, names):
        read.append(len(names))
        return orig(self, names)
    monkeypatch.setattr(volume.sitk.ImageSeriesReader, "SetFileNames", spy)
    g = volume.grow("UT", [0.0, 0.0, 120.0], 300)
    assert read == [81]  # slices 80..159 within 40 mm, plus one below (the series ends at 159)
    assert g["volume_ml"] == pytest.approx(4 / 3 * math.pi * 125 / 1000, rel=0.15)
    b = g["mask_bbox"]
    assert b["start"][2] == 116 and b["size"][2] == 9  # |dz| <= 4 (x, y centres are half-integers)
    assert b["origin_lps"][2] == pytest.approx(116.0)
    assert not hasattr(volume, "_cache")
    with pytest.raises(ValueError, match="outside"):
        volume.grow("UT", [0.0, 0.0, 400.0], 300)


def test_chain_survives_deleting_a_middle_row(pair):
    """A -> B -> C: deleting B keeps A and C in one chain, and C stays approximate."""
    c, _ = pair
    write_series(None, study_uid="SO", series_uid="UO", study_date="20230101",
                 study_desc="MRI BRAIN", series_desc="T1 MPRAGE 3D",
                 volume=phantom(shape=(40, 40, 40), spacing=(1.5, 1.5, 1.5)),
                 spacing=(1.5, 1.5, 1.5), origin=(1, 1, 1))
    a = _diameters(c)
    b = c.post(f"/api/measurements/{a['id']}/same-spot", json={"target_series_uid": "UE"}).json()
    cc = store.create(study_uid="SO", series_uid="UO", kind="diameters",
                      points_lps=b["points_lps"], values_json=b["values"],
                      precision_json=b["precision"], source_measurement_id=b["id"],
                      approximate=1)
    assert [e["id"] for e in measure_api.chain_entries(a["id"])] == [cc, b["id"], a["id"]]
    assert c.delete(f"/api/measurements/{b['id']}").status_code == 200
    assert [e["id"] for e in measure_api.chain_entries(a["id"])] == [cc, a["id"]]
    got = c.get(f"/api/measurements/{cc}").json()
    assert got["source_measurement_id"] == a["id"] and got["approximate"] is True
    # deleting the source's whole study: the copy keeps its flag
    c.delete("/api/studies/SR")
    got = c.get(f"/api/measurements/{cc}").json()
    assert got["source_measurement_id"] is None and got["approximate"] is True


def test_surface_pick_note(mv):
    c = TestClient(medapp.app)
    uid = _sphere_series(mv)
    note = measure_api.SURFACE_NOTE
    r = _post(c, series_uid=uid, kind="ruler", points_ras=[[0, 0, 0], [5, 0, 0]], surface_pick=True)
    assert r.status_code == 200, r.text
    assert r.json()["note"] == note == "picked on the rendered surface"
    plain = _post(c, series_uid=uid, kind="ruler", points_ras=[[0, 0, 0], [5, 0, 0]]).json()
    assert plain["note"] is None
    # adjusting: the note follows the new points' pick
    m = c.put(f"/api/measurements/{plain['id']}",
              json={"points_ras": [[0, 0, 0], [6, 0, 0]], "surface_pick": True}).json()
    assert m["note"] == note and m["values"]["length_mm"] == pytest.approx(6.0)
    m = c.put(f"/api/measurements/{plain['id']}", json={"points_ras": [[0, 0, 0], [6, 0, 0]]}).json()
    assert m["note"] is None
    g = _post(c, series_uid=uid, kind="volume_grow", points_ras=[[0, 0, 0]], tolerance=300,
              surface_pick=True).json()
    assert g["note"] == note
    for bad in ("yes", 1):
        assert _post(c, series_uid=uid, kind="ruler", points_ras=[[0, 0, 0], [5, 0, 0]],
                     surface_pick=bad).status_code == 400
    assert _post(c, series_uid=uid, kind="ruler", image_index=32,
                 pixel_points=[[30, 32], [34, 32]], surface_pick=True).status_code == 400


# ---- a grown shape's widths (its size, tracked with its volume) --------------------------------

def _box_series(mv, uid="UB", n=64, size=(20, 10, 6)):
    """a bright box (x, y, z mm on a 1 mm grid) centred in a dark volume"""
    vol = np.zeros((n, n, n), np.float32)
    c = n // 2
    sx, sy, sz = size
    vol[c - sz // 2:c + sz // 2, c - sy // 2:c + sy // 2, c - sx // 2:c + sx // 2] = 1000.0
    o = -(n - 1) / 2
    write_series(mv, study_uid="SB", series_uid=uid, study_date="20250101", study_desc="CT",
                 series_desc="box", volume=vol, spacing=(1.0, 1.0, 1.0), origin=(o, o, o),
                 modality="CT")
    return uid


def test_grow_widths_box(mv):
    uid = _box_series(mv)
    g = volume.grow(uid, [-0.5, -0.5, -0.5], 300)
    a = g["axes_mm"]
    assert len(a) == 3 and a == sorted(a, reverse=True)
    assert a[0] == pytest.approx(20, abs=1.5)
    assert a[1] == pytest.approx(10, abs=1.5)
    assert a[2] == pytest.approx(6, abs=1.5)


def test_grow_widths_sphere_and_text(mv):
    c = TestClient(medapp.app)
    uid = _sphere_series(mv)
    m = _post(c, series_uid=uid, kind="volume_grow", points_ras=[[0, 0, 0]], tolerance=300).json()
    a = m["values"]["axes_mm"]
    assert all(a_ == pytest.approx(16, abs=2) for a_ in a)
    # the label says the size too: "2.1 mL · 16 × 16 × 16 mm"
    assert m["text"].startswith(compute.format_values("volume_grow", {"volume_ml": m["values"]["volume_ml"]}))
    assert " · " in m["text"] and m["text"].endswith(" mm") and m["text"].count("×") == 2
    # an older row without widths keeps the plain volume text
    assert compute.format_values("volume_grow", {"volume_ml": 2.0}) == "2 mL"
