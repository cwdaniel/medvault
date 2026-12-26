"""Tags API: CRUD + validation, per-image display, geometry-less series, 3D (RAS) creation,
cross-date mapping through a prepared compare set, cascade delete with the study, locate."""
from pathlib import Path

import numpy as np
import pydicom
import pytest

from conftest import phantom, write_series
from medvault import app as medapp, db, imaging, jobs, volume3d
from medvault.compare import prepare
from medvault.tags import mapping, store as tag_store
from people import api_client


@pytest.fixture
def client(mv, monkeypatch):
    monkeypatch.setattr(jobs, "enqueue_compare", lambda sid: (prepare.prepare_set(sid), 1)[1])
    return api_client()


def _mr(mv, study="SA", uid="UA", date="20250102", nz=24, **kw):
    kw.setdefault("volume", phantom(shape=(nz, 48, 48)))
    kw.setdefault("spacing", (4.0, 1.0, 1.0))
    kw.setdefault("origin", (-24, -24, -40))
    return write_series(mv, study_uid=study, series_uid=uid, study_date=date,
                        study_desc="MRI BRAIN", series_desc="T1", **kw)


def _tag(c, **body):
    body.setdefault("study_uid", "SA")
    body.setdefault("series_uid", "UA")
    body.setdefault("title", "Bright spot")
    return c.post("/api/tags", json=body)


def _image_tags(c, uid, i):
    r = c.get(f"/api/series/{uid}/image/{i}/tags")
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# CRUD + validation
# ---------------------------------------------------------------------------

def test_crud_and_validation(mv, client):
    _mr(mv)
    r = _tag(client, image_index=10, point_px=[20, 21], outline_px=[[18, 18], [24, 18], [24, 24]],
             note="n", question="What is it?", color="#ff0000", preset="brain", wc=40, ww=80)
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["title"] == "Bright spot" and t["status"] == "open" and t["question"] == "What is it?"
    assert t["point_lps"] == pytest.approx([-4.0, -3.0, 0.0])
    assert t["plane_normal"] == pytest.approx([0, 0, 1])
    assert len(t["outline_lps"]) == 3 and t["sop_instance_uid"]
    assert t["preset"] == "brain" and t["wc"] == 40 and t["ww"] == 80

    assert client.get(f"/api/tags/{t['id']}").json()["id"] == t["id"]
    r = client.put(f"/api/tags/{t['id']}", json={"status": "answered", "answer": "Benign"})
    assert r.status_code == 200 and r.json()["answer"] == "Benign"
    assert client.put(f"/api/tags/{t['id']}", json={"status": "bogus"}).status_code == 400
    assert client.put(f"/api/tags/{t['id']}", json={"title": "  "}).status_code == 400
    assert client.put(f"/api/tags/{t['id']}", json={"point_lps": [0, 0, 0]}).status_code == 400

    t2 = _tag(client, title="Second", image_index=3, point_px=[5, 5]).json()
    assert [x["id"] for x in client.get("/api/tags", params={"study_uid": "SA"}).json()] == \
        [t["id"], t2["id"]]
    assert [x["id"] for x in client.get("/api/tags", params={"status": "open"}).json()] == [t2["id"]]
    assert client.get("/api/tags", params={"status": "nope"}).status_code == 400
    assert client.post("/api/tags/order", json={"ids": [t2["id"], t["id"]]}).json() == {"ok": True}
    assert [x["id"] for x in client.get("/api/tags").json()] == [t2["id"], t["id"]]

    # validation
    bad = [
        dict(title="", image_index=1, point_px=[5, 5]),
        dict(image_index=1, point_px=[48, 5]),            # outside the 48-column image
        dict(image_index=1, point_px=[5, -0.6]),
        dict(image_index=99, point_px=[5, 5]),            # no such image
        dict(image_index=1),                              # no point
        dict(image_index=1, point_px=[5, 5], outline_px=[[1, 1], [2, 60], [3, 3]]),
        dict(image_index=1, point_px=[5, 5], outline_px=[[1, 1]] * 2001),
        dict(image_index=1, point_px=["a", 5]),
        dict(series_uid="nope", image_index=1, point_px=[5, 5]),
        dict(study_uid="nope", image_index=1, point_px=[5, 5]),
        dict(point_ras=[500, 500, 500]),                  # 3D point outside the volume
    ]
    for b in bad:
        r = _tag(client, **b)
        assert r.status_code in (400, 404), (b, r.text)
        assert "error" in r.json()

    # a long freehand outline is simplified to <= 200 points
    th = np.linspace(0, 2 * np.pi, 1500, endpoint=False)
    ring = [[24 + 10 * np.cos(a), 24 + 10 * np.sin(a)] for a in th]
    r = _tag(client, image_index=12, point_px=[24, 24], outline_px=ring)
    assert r.status_code == 200, r.text
    assert 3 <= len(r.json()["outline_lps"]) <= 200

    assert client.delete(f"/api/tags/{t['id']}").json() == {"ok": True}
    r = client.get(f"/api/tags/{t['id']}")
    assert r.status_code == 404 and "error" in r.json()
    assert client.put(f"/api/tags/{t['id']}", json={"note": "x"}).status_code == 404
    assert client.delete(f"/api/tags/{t['id']}").status_code == 404


def test_geometry_route(mv, client):
    _mr(mv)
    g = client.get("/api/series/UA/geometry/3").json()
    assert g["rows"] == 48 and g["origin"] == pytest.approx([-24, -24, -28])
    assert client.get("/api/series/UA/geometry/999").json() == {"geometry": None}
    assert client.get("/api/series/nope/geometry/0").status_code == 404


def test_display_on_own_images(mv, client):
    _mr(mv)
    t = _tag(client, image_index=10, point_px=[20, 21],
             outline_px=[[18, 18], [24, 18], [24, 24]]).json()
    on = _image_tags(client, "UA", 10)
    assert len(on) == 1 and on[0]["tag"]["id"] == t["id"] and on[0]["mapped"] is False
    assert on[0]["display"]["mode"] == "full"
    assert on[0]["display"]["point"] == pytest.approx([20, 21])
    assert _image_tags(client, "UA", 12)[0]["display"]["mode"] == "chip"  # 8 mm away
    assert _image_tags(client, "UA", 20) == []
    assert client.get("/api/series/UA/image/99/tags").status_code == 404


# ---------------------------------------------------------------------------
# Series without geometry (X-ray, cine frames)
# ---------------------------------------------------------------------------

def test_geometry_less_tag_only_on_its_image(mv, client):
    # chest X-ray: one image, no position/orientation tags
    write_series(mv, study_uid="SX", series_uid="X1", study_date="20240101", study_desc="Chest",
                 series_desc="PA", volume=phantom()[20][None], spacing=(1.0, 0.5, 0.7),
                 modality="CR")
    r = _tag(client, study_uid="SX", series_uid="X1", image_index=0, point_px=[40, 50],
             outline_px=[[30, 40], [50, 40], [50, 60]])
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["point_lps"] is None and t["outline_lps"] is None and t["plane_normal"] is None
    assert t["pixel_point"] == [40, 50] and t["frame"] is None and t["sop_instance_uid"]
    on = _image_tags(client, "X1", 0)
    assert len(on) == 1 and on[0]["display"]["mode"] == "full"
    assert on[0]["display"]["point"] == [40, 50] and len(on[0]["display"]["points"]) == 3
    assert _tag(client, study_uid="SX", series_uid="X1", point_ras=[0, 0, 0]).status_code == 400
    assert mapping.map_tag(tag_store.get_tag(t["id"]), "UA") is None

    # cine loop: one multi-frame file -> three viewer images; a tag stays on its frame
    write_series(mv, study_uid="SC", series_uid="C1", study_date="20240101", study_desc="Swallow",
                 series_desc="Cine", volume=phantom(shape=(1, 32, 32)), spacing=(1, 1, 1),
                 modality="RF")
    f = next(Path(db.one("SELECT path FROM series WHERE series_uid='C1'")["path"]).glob("*.dcm"))
    ds = pydicom.dcmread(str(f))
    ds.NumberOfFrames = 3
    ds.PixelData = ds.PixelData * 3
    ds.save_as(str(f))
    imaging._index_cache.clear()
    assert len(imaging.get_index("C1")) == 3
    t = _tag(client, study_uid="SC", series_uid="C1", image_index=1, point_px=[10, 12]).json()
    assert t["frame"] == 1 and t["point_lps"] is None
    assert [len(_image_tags(client, "C1", i)) for i in range(3)] == [0, 1, 0]
    assert client.get(f"/api/tags/{t['id']}/locate").json() == {"image_index": 1, "x": 10, "y": 12}


# ---------------------------------------------------------------------------
# 3D view: a point picked in NIfTI RAS lands on the right 2D image and pixel
# ---------------------------------------------------------------------------

def test_create_from_ras_lands_on_right_pixel(mv, client):
    nib = pytest.importorskip("nibabel")
    from nibabel.affines import apply_affine
    # rows run toward patient right, columns toward anterior, anisotropic pixels
    d = np.array([[-1, 0, 0], [0, -1, 0], [0, 0, 1]], float)
    sz, sy, sx = 4.0, 1.2, 0.9
    origin = np.array([20.0, 25.0, -40.0])
    _mr(mv, volume=phantom(shape=(24, 40, 44)), spacing=(sz, sy, sx), origin=origin, direction=d)
    vol = nib.load(str(volume3d.ensure_volume("UA")))
    for vox in ([10.3, 20.6, 7.0], [3.0, 30.25, 15.0]):
        ras = apply_affine(vol.affine, vox)
        r = _tag(client, point_ras=list(ras), plane_normal_ras=[0, 0, 1],
                 outline_ras=[list(apply_affine(vol.affine, np.add(vox, o)))
                              for o in ([-2, -2, 0], [2, -2, 0], [2, 2, 0])])
        assert r.status_code == 200, r.text
        # expected from the DICOM geometry directly: LPS = (-R, -A, S)
        lps = np.array([-ras[0], -ras[1], ras[2]])
        k = (lps[2] - origin[2]) / sz
        x = (lps[0] - origin[0]) / (sx * d[0, 0])
        y = (lps[1] - origin[1]) / (sy * d[1, 1])
        assert abs(k - round(k)) < 1e-3
        shown = [o for o in _image_tags(client, "UA", int(round(k)))
                 if o["tag"]["id"] == r.json()["id"]]
        assert shown and shown[0]["display"]["mode"] == "full"
        px, py = shown[0]["display"]["point"]
        assert abs(px - x) <= 0.5 and abs(py - y) <= 0.5
        loc = client.get(f"/api/tags/{r.json()['id']}/locate").json()
        assert loc["image_index"] == int(round(k))


# ---------------------------------------------------------------------------
# Other date (compare mapping)
# ---------------------------------------------------------------------------

SHIFT = np.array([3.0, -2.0, 2.0])  # the earlier scan sits here relative to the reference


@pytest.fixture
def pair(mv, client):
    v = phantom(shape=(40, 40, 40), spacing=(1.5, 1.5, 1.5))
    for tag, date, org in (("R", "20260130", (0, 0, 0)), ("E", "20240206", tuple(SHIFT))):
        write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                     study_desc="MRI BRAIN", series_desc="T1 MPRAGE 3D", volume=v,
                     spacing=(1.5, 1.5, 1.5), origin=org)
    r = client.post("/api/compare/sets", json={"reference_series_uid": "UR",
                                               "earlier_series_uids": ["UE"]})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    s = client.get(f"/api/compare/sets/{sid}").json()
    assert s["status"] == "ready" and s["members"][0]["quality_state"] == "ok"
    return client, sid


def _lps_of(c, uid, i, xy, dist=0.0):
    g = c.get(f"/api/series/{uid}/geometry/{i}").json()
    return (np.array(g["origin"]) + xy[0] * g["spacing"][1] * np.array(g["row"])
            + xy[1] * g["spacing"][0] * np.array(g["col"]))


def test_mapped_tag_on_other_date(pair):
    c, sid = pair
    t = _tag(c, study_uid="SR", series_uid="UR", image_index=20, point_px=[18, 22],
             outline_px=[[15, 19], [21, 19], [21, 25], [15, 25]]).json()
    want = np.array(t["point_lps"]) + SHIFT  # the same anatomy on the earlier date
    # the earlier series' image nearest to the mapped point (1.5 mm slices from z = 2)
    k = int(round((want[2] - SHIFT[2]) / 1.5))
    got = [o for o in _image_tags(c, "UE", k) if o["tag"]["id"] == t["id"]]
    assert len(got) == 1, got
    o = got[0]
    assert o["mapped"] is True and o["from_date"] == "2026-01-30" and o["quality_state"] == "ok"
    assert o["set_id"] == sid and o["display"]["mode"] == "full"
    assert len(o["display"]["points"]) == 4
    p = _lps_of(c, "UE", k, o["display"]["point"])
    g = c.get(f"/api/series/UE/geometry/{k}").json()
    p_full = p + np.array(g["normal"]) * (want - p) @ np.array(g["normal"])
    assert np.linalg.norm(p_full - want) < 1.0
    assert abs(np.linalg.norm(p - want) - o["display"]["dist_mm"]) < 1.0
    m = mapping.map_tag(tag_store.get_tag(t["id"]), "UE")
    assert np.linalg.norm(np.array(m["point_lps"]) - want) < 1.0
    # own tag on the reference is not flagged mapped; nothing is mapped onto itself
    own = _image_tags(c, "UR", 20)
    assert [o["mapped"] for o in own] == [False]
    assert mapping.map_tag(tag_store.get_tag(t["id"]), "UR") is None

    # the other way round: a tag on the earlier scan shows on the reference (inverse)
    t2 = _tag(c, study_uid="SE", series_uid="UE", title="Old", image_index=10,
              point_px=[25, 12]).json()
    want2 = np.array(t2["point_lps"]) - SHIFT
    m2 = mapping.map_tag(tag_store.get_tag(t2["id"]), "UR")
    assert np.linalg.norm(np.array(m2["point_lps"]) - want2) < 1.0
    loc = c.get(f"/api/tags/{t2['id']}/locate", params={"series": "UR"}).json()
    assert loc["image_index"] == int(round(want2[2] / 1.5))
    assert np.linalg.norm(_lps_of(c, "UR", loc["image_index"], (loc["x"], loc["y"]))[:2]
                          - want2[:2]) < 1.0
    items = _image_tags(c, "UR", loc["image_index"])
    assert any(o["mapped"] and o["tag"]["id"] == t2["id"] and o["from_date"] == "2024-02-06"
               for o in items)


def test_no_mapping_when_quality_off(pair):
    c, sid = pair
    t = _tag(c, study_uid="SR", series_uid="UR", image_index=20, point_px=[18, 22]).json()
    k = int(round((t["point_lps"][2]) / 1.5))
    assert any(o["mapped"] for o in _image_tags(c, "UE", k))
    assert c.post(f"/api/compare/sets/{sid}/members/UE/quality", json={"flag": "off"}).json() == \
        {"ok": True}
    assert not any(o["mapped"] for o in _image_tags(c, "UE", k))
    assert mapping.map_tag(tag_store.get_tag(t["id"]), "UE") is None
    assert c.get(f"/api/tags/{t['id']}/locate", params={"series": "UE"}).status_code == 404
    c.post(f"/api/compare/sets/{sid}/members/UE/quality", json={"flag": "good"})
    assert mapping.map_tag(tag_store.get_tag(t["id"]), "UE")["quality_state"] == "good"
    # a set that is not ready maps nothing
    db.execute("UPDATE compare_sets SET status='preparing' WHERE id=?", (sid,))
    assert mapping.map_tag(tag_store.get_tag(t["id"]), "UE") is None


# ---------------------------------------------------------------------------
# Cascade and locate
# ---------------------------------------------------------------------------

def test_remove_study_deletes_tags(mv, client):
    _mr(mv)
    _mr(mv, study="SB", uid="UB", date="20240101")
    for i in range(3):
        _tag(client, image_index=i, point_px=[5, 5])
    keep = _tag(client, study_uid="SB", series_uid="UB", image_index=1, point_px=[5, 5]).json()
    assert client.get("/api/studies/SA").json()["tag_count"] == 3
    assert client.delete("/api/studies/SA").json() == {"ok": True}
    # the table itself: lists join studies, so they are empty once the study is gone anyway
    assert db.rows("SELECT id FROM tags WHERE study_uid='SA'") == []
    assert [t["id"] for t in client.get("/api/tags").json()] == [keep["id"]]
    assert client.get("/api/studies/SB").json()["tag_count"] == 1


def test_locate(mv, client):
    _mr(mv)
    t = _tag(client, image_index=10, point_px=[20.4, 21.2],
             outline_px=[[18, 18], [24, 18], [24, 24]]).json()
    loc = client.get(f"/api/tags/{t['id']}/locate").json()
    assert loc["image_index"] == 10
    assert loc["x"] == pytest.approx(20.4) and loc["y"] == pytest.approx(21.2)
    assert client.get(f"/api/tags/{t['id']}/locate", params={"series": "UA"}).json() == loc
    _mr(mv, study="SB", uid="UB", date="20240101")  # not linked by any compare set
    r = client.get(f"/api/tags/{t['id']}/locate", params={"series": "UB"})
    assert r.status_code == 404 and "error" in r.json()
    assert client.get("/api/tags/9999/locate").status_code == 404


# ---------------------------------------------------------------------------
# Hardening from the Task 2 review: rotation, earlier<->earlier, perf, validation
# ---------------------------------------------------------------------------

def _rz(deg):
    a = np.radians(deg)
    return np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])


def _tx(deg, center, trans):
    """(sitk transform written to disk, numpy callable) for a rotation about z + translation."""
    import SimpleITK as sitk
    t = sitk.Euler3DTransform()
    t.SetCenter([float(v) for v in center])
    t.SetRotation(0.0, 0.0, float(np.radians(deg)))
    t.SetTranslation([float(v) for v in trans])
    R, c, tr = _rz(deg), np.asarray(center, float), np.asarray(trans, float)
    return t, (lambda p: R @ (np.asarray(p, float) - c) + c + tr)


@pytest.fixture
def trio(mv, client):
    """Reference UR plus two earlier scans UA, UB in one ready set whose tx.tfm files are
    constructed with known rotations (5 deg and -3 deg about z) and translations."""
    from medvault.compare import store as cs
    import SimpleITK as sitk
    v = phantom(shape=(40, 40, 40), spacing=(1.5, 1.5, 1.5))
    for tag, date in (("R", "20260130"), ("A", "20250206"), ("B", "20240206")):
        write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                     study_desc="MRI BRAIN", series_desc="T1 MPRAGE 3D", volume=v,
                     spacing=(1.5, 1.5, 1.5))
    sid = cs.create_set("brain", "UR", ["UA", "UB"], "same", "T1 MPRAGE 3D")
    center = (29.0, 29.0, 29.0)
    fa, na = _tx(5.0, center, (4.0, -3.0, 2.0))
    fb, nb = _tx(-3.0, center, (-2.0, 5.0, -4.0))
    for uid, f in (("UA", fa), ("UB", fb)):
        d = prepare.cache_dir(sid, uid, None)
        d.mkdir(parents=True, exist_ok=True)
        sitk.WriteTransform(f, str(d / "tx.tfm"))
        cs.update_member(sid, uid, status="ready", info={"dims": "3d"})
    cs.update_set(sid, status="ready")
    return client, na, nb


def test_mapping_rotated_reference_to_earlier(trio):
    c, na, nb = trio
    t = _tag(c, study_uid="SR", series_uid="UR", image_index=22, point_px=[30, 12],
             outline_px=[[27, 9], [33, 9], [33, 15]]).json()
    tag = tag_store.get_tag(t["id"])
    for target, f in (("UA", na), ("UB", nb)):
        m = mapping.map_tag(tag, target)
        assert np.linalg.norm(np.array(m["point_lps"]) - f(tag["point_lps"])) < 1.0
        for got, src in zip(m["outline_lps"], tag["outline_lps"]):
            assert np.linalg.norm(np.array(got) - f(src)) < 1.0
        # the drawing-plane normal turns with the transform (z axis stays z for a z rotation)
        assert m["plane_normal"] == pytest.approx([0, 0, 1], abs=1e-6)
    # rotation really matters here: more than 1 mm from a translation-only guess
    assert np.linalg.norm(na(tag["point_lps"]) - (np.array(tag["point_lps"]) + [4, -3, 2])) > 1.0


def test_mapping_earlier_to_earlier_composes(trio):
    c, na, nb = trio
    t = _tag(c, study_uid="SA", series_uid="UA", title="On A", image_index=18,
             point_px=[10, 31]).json()
    tag = tag_store.get_tag(t["id"])
    # A -> reference is inverse(T_A); reference -> B is T_B
    ref = np.linalg.solve(_rz(5.0), np.array(tag["point_lps"]) - [4, -3, 2] - 29.0) + 29.0
    expected = nb(ref)
    m = mapping.map_tag(tag, "UB")
    assert m is not None
    assert np.linalg.norm(np.array(m["point_lps"]) - expected) < 1.0
    # and back again lands on the original point
    back = mapping.map_tag({**tag, "series_uid": "UB", "point_lps": m["point_lps"],
                            "outline_lps": None}, "UA")
    assert np.linalg.norm(np.array(back["point_lps"]) - tag["point_lps"]) < 1.0


def test_image_tags_reads_compare_sets_once(trio, monkeypatch):
    from medvault.compare import store as cs
    c, _, _ = trio
    for uid, st in (("UR", "SR"), ("UA", "SA"), ("UB", "SB")):
        _tag(c, study_uid=st, series_uid=uid, image_index=20, point_px=[10, 10])
    real, calls = cs.list_sets, []
    monkeypatch.setattr(cs, "list_sets", lambda pid: (calls.append(1), real(pid))[1])
    out = _image_tags(c, "UB", 20)
    assert len(calls) <= 1 and any(o["mapped"] for o in out)


def test_outline_ras_needs_plane_normal(mv, client):
    _mr(mv)
    ring = [[-4, -4, 0], [4, -4, 0], [4, 4, 0]]
    r = _tag(client, point_ras=[0, 0, 0], outline_ras=ring)
    assert r.status_code == 400 and r.json()["error"] == "plane_normal_ras is required with outline_ras"
    assert _tag(client, point_ras=[0, 0, 0], outline_ras=ring,
                plane_normal_ras=[0, 0, 1]).status_code == 200
    assert _tag(client, point_ras=[0, 0, 0]).status_code == 200  # a point alone needs no normal


def test_color_and_length_validation(mv, client):
    _mr(mv)
    ok = _tag(client, image_index=2, point_px=[5, 5])
    assert ok.status_code == 200 and __import__("re").fullmatch(r"#[0-9a-f]{6}", ok.json()["color"])
    for bad in ("red", "#fff", "#gggggg", "ff0000", "#ff00000", "javascript:1"):
        r = _tag(client, image_index=2, point_px=[5, 5], color=bad)
        assert r.status_code == 400 and "color" in r.json()["error"], bad
    assert _tag(client, image_index=2, point_px=[5, 5], color="#AbCdEf").json()["color"] == "#abcdef"
    tid = ok.json()["id"]
    assert client.put(f"/api/tags/{tid}", json={"color": "nope"}).status_code == 400
    assert client.put(f"/api/tags/{tid}", json={"color": "#00ff00"}).json()["color"] == "#00ff00"
    r = _tag(client, image_index=2, point_px=[5, 5], title="x" * 121)
    assert r.status_code == 400 and "120" in r.json()["error"]
    assert _tag(client, image_index=2, point_px=[5, 5], title="x" * 120).status_code == 200
    for k in ("note", "question"):
        r = _tag(client, image_index=2, point_px=[5, 5], **{k: "y" * 4001})
        assert r.status_code == 400 and "4000" in r.json()["error"]
        assert _tag(client, image_index=2, point_px=[5, 5], **{k: "y" * 4000}).status_code == 200
    for k in ("note", "question", "answer"):
        r = client.put(f"/api/tags/{tid}", json={k: "z" * 4001})
        assert r.status_code == 400 and "4000" in r.json()["error"]
    assert client.put(f"/api/tags/{tid}", json={"answer": "z" * 4000}).status_code == 200


# ---------------------------------------------------------------------------
# Final review fixes
# ---------------------------------------------------------------------------

def test_partial_put_keeps_other_fields(mv, client):
    """I3: PUT changes only the fields it carries (the card sends only what was edited)."""
    _mr(mv)
    t = _tag(client, image_index=3, point_px=[5, 5], note="n", question="q").json()
    assert client.put(f"/api/tags/{t['id']}", json={"answer": "All fine"}).status_code == 200
    r = client.put(f"/api/tags/{t['id']}", json={"note": "typo fixed"}).json()
    assert r["note"] == "typo fixed" and r["answer"] == "All fine" and r["question"] == "q"
    assert r["title"] == "Bright spot" and r["status"] == "open"


def test_shared_positions_prefer_tagged_image(mv, client):
    """I2: two images at every position (like DWI b0 / b1000): locate and the snapshot pick the
    image the tag was drawn on, not the first image at that position."""
    _mr(mv, nz=24)
    sdir = Path(db.one("SELECT path FROM series WHERE series_uid='UA'")["path"])
    files = sorted(sdir.glob("*.dcm"))
    assert len(files) == 24
    first = pydicom.dcmread(str(files[0]))
    for k, f in enumerate(files):  # files 2j and 2j+1 share position j
        ds = pydicom.dcmread(str(f))
        ds.ImagePositionPatient = [first.ImagePositionPatient[0], first.ImagePositionPatient[1],
                                   float(first.ImagePositionPatient[2]) + 4.0 * (k // 2)]
        ds.save_as(str(f))
    from medvault.tags import images, render
    idx = imaging.get_index("UA")
    pos = [geometry_z(images, k) for k in range(len(idx.entries))]
    assert pos[10] == pos[11] and pos[11] != pos[12]
    b1000 = _tag(client, image_index=11, point_px=[20, 20]).json()
    b0 = _tag(client, image_index=10, point_px=[20, 20]).json()
    assert b1000["point_lps"] == b0["point_lps"] and b1000["sop_instance_uid"] != b0["sop_instance_uid"]
    for t, want in ((b1000, 11), (b0, 10)):
        assert client.get(f"/api/tags/{t['id']}/locate").json()["image_index"] == want
        assert render.pick_image(tag_store.get_tag(t["id"]), "UA")[0] == want
    # both images still show either tag
    assert {o["tag"]["id"] for o in _image_tags(client, "UA", 10)} == {b0["id"], b1000["id"]}
    assert {o["tag"]["id"] for o in _image_tags(client, "UA", 11)} == {b0["id"], b1000["id"]}
    # a 3D-drawn tag (no SOP) keeps the first image at the position
    t3 = tag_store.get_tag(b1000["id"])
    assert render.pick_image({**t3, "sop_instance_uid": None, "frame": None}, "UA")[0] == 10


def geometry_z(images, k):
    from medvault.tags import geometry
    return round(float(geometry.image_geometry("UA", k)["origin"][2]), 3)
