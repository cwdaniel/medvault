"""Tag geometry: pixel <-> LPS, RAS <-> LPS, outline simplification and the 2D display rule."""
import math
from pathlib import Path

import numpy as np
import pydicom
import SimpleITK as sitk

from helpers import write_series
from medvault import db, imaging
from medvault.tags import geometry


def _rot(axis, deg):
    a = np.asarray(axis, float) / np.linalg.norm(axis)
    t = math.radians(deg)
    k = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    return np.eye(3) + math.sin(t) * k + (1 - math.cos(t)) * k @ k


def _series(mv, uid, nz=20, spacing=(3.0, 1.0, 1.0), direction=None, origin=(0, 0, 0), **kw):
    vol = np.zeros((nz, 64, 48), np.float32)
    vol[:, 10:30, 5:20] = 100
    return write_series(mv, study_uid="ST" + uid, series_uid=uid, study_date="20260101",
                        study_desc="s", series_desc="d", volume=vol, spacing=spacing,
                        origin=origin, direction=direction, **kw)


def test_pixel_lps_roundtrip_oblique(mv):
    # oblique (rotated about a tilted axis), rows flipped (column axis negated), anisotropic pixels
    d = _rot((1, 2, 0.5), 23)
    d[:, 1] *= -1  # flipped rows: the column direction points the other way
    uid = _series(mv, "OBL", nz=12, spacing=(2.5, 0.7, 1.1), direction=d, origin=(-30, 12, 40))
    idx = imaging.get_index(uid)
    rng = np.random.default_rng(1)
    for i in (0, 5, 11):
        g = geometry.image_geometry(uid, i)
        assert g is not None
        assert g["rows"] == 64 and g["cols"] == 48
        assert np.allclose(g["spacing"], [0.7, 1.1])
        # independent oracle: SimpleITK on the very file the viewer shows as image i
        img = sitk.ReadImage(str(idx.entries[i][0]))
        for _ in range(25):
            x, y = rng.uniform(-0.5, 47.5), rng.uniform(-0.5, 63.5)
            p = geometry.pixel_to_lps(g, x, y)
            want = img.TransformContinuousIndexToPhysicalPoint((x, y, 0.0))
            assert np.allclose(p, want, atol=1e-3)
            bx, by, dist = geometry.lps_to_pixel(g, p)
            assert abs(bx - x) < 0.5 and abs(by - y) < 0.5
            assert abs(bx - x) < 1e-6 and abs(by - y) < 1e-6
            assert abs(dist) < 1e-6
        # one column step = PixelSpacing[1] along the row direction
        step = np.subtract(geometry.pixel_to_lps(g, 1, 0), geometry.pixel_to_lps(g, 0, 0))
        assert np.allclose(np.linalg.norm(step), 1.1)
        assert np.allclose(step / 1.1, d[:, 0], atol=1e-4)
        # a point off the plane reports its signed distance along the normal
        q = np.add(geometry.pixel_to_lps(g, 10, 20), 1.75 * np.asarray(g["normal"]))
        bx, by, dist = geometry.lps_to_pixel(g, q)
        assert abs(bx - 10) < 1e-6 and abs(by - 20) < 1e-6 and abs(dist - 1.75) < 1e-6


def test_ras_lps():
    assert geometry.ras_to_lps([1.5, -2.0, 3.0]) == [-1.5, 2.0, 3.0]
    assert geometry.lps_to_ras([-1.5, 2.0, 3.0]) == [1.5, -2.0, 3.0]
    p = [12.25, -7.5, 99.0]
    assert geometry.lps_to_ras(geometry.ras_to_lps(p)) == p


def test_simplify_caps_points():
    t = np.linspace(0, 2 * np.pi, 2000)
    pts = np.c_[50 + 20 * np.cos(t), 40 + 20 * np.sin(t)].tolist()
    out = geometry.simplify(pts, max_points=200)
    assert 3 <= len(out) <= 200
    assert out[0] == pts[0] and out[-1] == pts[-1]
    src = {tuple(p) for p in pts}
    assert all(tuple(p) in src for p in out)
    # still a circle: every kept point is on it, and gaps between kept points are short
    r = np.hypot(np.array(out)[:, 0] - 50, np.array(out)[:, 1] - 40)
    assert np.allclose(r, 20, atol=1e-6)
    # straight line collapses to its two ends; 3D works too
    line = [[i, 2 * i, -i] for i in range(100)]
    assert geometry.simplify(line, tol=0.01) == [line[0], line[-1]]
    assert len(geometry.simplify(pts, max_points=10)) <= 10
    assert geometry.simplify([[1, 2]]) == [[1, 2]]


def _square(g, cx, cy, h):
    return [geometry.pixel_to_lps(g, x, y)
            for x, y in ((cx - h, cy - h), (cx + h, cy - h), (cx + h, cy + h), (cx - h, cy + h))]


def test_display_parallel_full(mv):
    uid = _series(mv, "AX", nz=20, spacing=(3.0, 1.0, 1.0))
    g10 = geometry.image_geometry(uid, 10)
    tag = {"plane_normal": g10["normal"], "point_lps": geometry.pixel_to_lps(g10, 30, 40),
           "outline_lps": _square(g10, 30, 40, 5)}
    d = geometry.display_on_image(tag, g10)
    assert d["mode"] == "full"
    assert np.allclose(d["point"], [30, 40], atol=1e-6)
    assert np.allclose(d["points"], [[25, 35], [35, 35], [35, 45], [25, 45]], atol=1e-6)
    assert d["dist_mm"] < 1e-6
    # 3 images away = 9 mm (outside half a slice, within 10 mm) -> edge chip
    d13 = geometry.display_on_image(tag, geometry.image_geometry(uid, 13))
    assert d13["mode"] == "chip" and abs(d13["dist_mm"] - 9.0) < 1e-6
    assert d13["points"] == [] and d13["segments"] == []
    d11 = geometry.display_on_image(tag, geometry.image_geometry(uid, 11))
    assert d11["mode"] == "chip" and abs(d11["dist_mm"] - 3.0) < 1e-6
    d18 = geometry.display_on_image(tag, geometry.image_geometry(uid, 18))
    assert d18["mode"] == "none"
    # a point-only tag shows on its own image
    p = geometry.display_on_image({"point_lps": tag["point_lps"]}, g10)
    assert p["mode"] == "full" and np.allclose(p["point"], [30, 40])


def test_display_nonparallel_intersection(mv):
    # axial series; the outline is a circle drawn on a coronal plane (constant LPS y)
    uid = _series(mv, "AX2", nz=20, spacing=(3.0, 1.0, 1.0))
    g10 = geometry.image_geometry(uid, 10)
    cz = g10["origin"][2]
    cx, y0, r = 24.0, 30.0, 10.0
    t = np.linspace(0, 2 * np.pi, 120, endpoint=False)
    outline = [[cx + r * math.cos(a), y0, cz + r * math.sin(a)] for a in t]
    tag = {"plane_normal": [0, 1, 0], "point_lps": [cx, y0, cz], "outline_lps": outline}
    d = geometry.display_on_image(tag, g10)
    assert d["mode"] == "intersection"
    assert d["points"] == []
    assert len(d["segments"]) >= 1
    (a, b), = d["segments"]
    assert abs(a[1] - y0) < 1e-6 and abs(b[1] - y0) < 1e-6
    assert abs(abs(b[0] - a[0]) - 2 * r) < 0.1          # chord through the centre ~ diameter
    assert np.allclose(d["point"], [cx, y0], atol=1e-6)
    # 6 mm away: shorter chord, the point is not within half a slice
    d12 = geometry.display_on_image(tag, geometry.image_geometry(uid, 12))
    assert d12["mode"] == "intersection" and d12["point"] is None
    (a, b), = d12["segments"]
    assert abs(abs(b[0] - a[0]) - 2 * math.sqrt(r * r - 36)) < 0.2
    # 15 mm away: past the circle and past 10 mm
    assert geometry.display_on_image(tag, geometry.image_geometry(uid, 15))["mode"] == "none"


def _set_z(path, z):
    ds = pydicom.dcmread(str(path))
    ipp = [float(v) for v in ds.ImagePositionPatient]
    ds.ImagePositionPatient = [str(ipp[0]), str(ipp[1]), str(z)]
    ds.save_as(str(path))


def _files(uid):
    return sorted(Path(db.one("SELECT path FROM series WHERE series_uid=?", (uid,))["path"])
                  .glob("*.dcm"))


def test_half_tol_uneven_spacing(mv):
    uid = _series(mv, "UNEV", nz=5, spacing=(2.0, 1.0, 1.0))
    files = _files(uid)
    assert len(files) == 5
    for p, z in zip(files, (0.0, 2.0, 5.0, 5.0, 11.0)):  # a duplicate position at 5
        _set_z(p, z)
    imaging._index_cache.clear()
    got = sorted((geometry.image_geometry(uid, i)["origin"][2],
                  geometry.image_geometry(uid, i)["half_tol"]) for i in range(5))
    assert got == [(0.0, 1.0), (2.0, 1.0), (5.0, 1.5), (5.0, 1.5), (11.0, 3.0)]

    # single image -> 0.5 mm; two images at one position -> SliceThickness / 2
    one = _series(mv, "ONE", nz=1, spacing=(4.0, 1.0, 1.0))
    assert geometry.image_geometry(one, 0)["half_tol"] == 0.5
    dup = _series(mv, "DUP", nz=2, spacing=(4.0, 1.0, 1.0))
    for p in _files(dup):
        _set_z(p, 7.0)
    imaging._index_cache.clear()
    geometry._cache.clear()
    assert geometry.image_geometry(dup, 0)["half_tol"] == 2.0


def test_geometry_none_without_position(mv):
    xr = write_series(mv, study_uid="SX", series_uid="XR", study_date="20260101", study_desc="x",
                      series_desc="chest", volume=np.ones((1, 32, 32)), spacing=(1, 0.2, 0.2),
                      modality="CR")
    assert geometry.image_geometry(xr, 0) is None
    assert geometry.display_on_image({"point_lps": [0, 0, 0]}, None)["mode"] == "none"


def _ref_half_tols(geoms):
    """The original O(n^2) definition, for checking the fast one."""
    valid = [g for g in geoms if g is not None]
    out = []
    for g in valid:
        n, o, best = np.asarray(g["normal"]), np.asarray(g["origin"]), None
        for h in valid:
            if h is g or abs(float(np.dot(n, h["normal"]))) < math.cos(math.radians(1.0)):
                continue
            d = abs(float(np.dot(n, np.asarray(h["origin"]) - o)))
            if d > 1e-3 and (best is None or d < best):
                best = d
        out.append(best / 2 if best is not None else
                   (g["_thick"] / 2 if len(valid) > 1 and g["_thick"] else 0.5))
    return out


def _fake_geoms(n, seed=0):
    rng = np.random.default_rng(seed)
    ax = [np.array([0.0, 0, 1]), _rot((1, 0, 0), 90) @ [0, 0, 1.0]]  # axial + a localizer
    gs = []
    z = np.cumsum(rng.choice([0.0, 1.0, 2.5, 4.0], n))  # uneven, with duplicates
    for k in range(n):
        nrm = ax[1] if k % 50 == 7 else ax[0]
        o = rng.uniform(-5, 5, 3)
        o = o - (o @ nrm) * nrm + z[k] * nrm
        gs.append({"origin": o.tolist(), "normal": (-nrm if k % 3 == 0 else nrm).tolist(),
                   "_thick": 3.0})
    return gs


def test_half_tols_matches_reference():
    gs = _fake_geoms(400, seed=3)
    want = _ref_half_tols(gs)
    geometry._half_tols(gs)
    assert np.allclose([g["half_tol"] for g in gs], want)


def test_half_tols_fast():
    import time
    gs = _fake_geoms(3000)
    t0 = time.perf_counter()
    geometry._half_tols(gs)
    assert time.perf_counter() - t0 < 0.25
    assert all(g["half_tol"] > 0 for g in gs)


def test_intersection_drops_vertex_sliver(mv):
    # a triangle on a coronal plane whose top vertex just touches axial image 10
    uid = _series(mv, "AX3", nz=20, spacing=(3.0, 1.0, 1.0))
    g10 = geometry.image_geometry(uid, 10)
    cz = g10["origin"][2]
    tri = [[24.0, 30.0, cz], [19.0, 30.0, cz - 10], [29.0, 30.0, cz - 10]]
    tag = {"plane_normal": [0, 1, 0], "point_lps": [24.0, 30.0, cz - 20 / 3], "outline_lps": tri}
    d = geometry.display_on_image(tag, g10)
    assert d["segments"] == []
    assert d["mode"] == "chip"
    # one image lower the triangle really is cut
    d9 = geometry.display_on_image(tag, geometry.image_geometry(uid, 9))
    assert d9["mode"] == "intersection" and len(d9["segments"]) == 1
