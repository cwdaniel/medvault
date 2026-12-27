"""3D viewer data: volume / label NIfTIs, their geometry, and the routes that serve them.

The synthetic CT places each "organ" at a known PHYSICAL (LPS) position with its own HU value;
the fake TotalSegmentator finds organs by HU only. So a label can only land on patient-right /
superior if the DICOM -> NIfTI -> mask -> label-map chain keeps the geometry right.
LPS: +x = patient LEFT, +y = posterior, +z = superior.
"""
import gzip
import json
import os
import shutil
import sys
import threading
from pathlib import Path

import numpy as np
import pydicom
import pytest
import SimpleITK as sitk

from conftest import phantom, write_series
from medvault import analysis, config, db, imaging, volume3d
from medvault import app as medapp
from medvault.compare.volume import load_volume
from medvault.importer import _safe
from helpers import in_use
from people import api_client

FAKE = Path(__file__).with_name("fake_totalseg.py")

# grid: 24 slices x 40 rows x 48 cols, spacing (z 5, y 2, x 2) mm, centred on CENTRE (LPS).
# DIRECTION (default): files written SUPERIOR -> INFERIOR (slice normal -z), InstanceNumbers
# reversed afterwards. FLIPPED: rows run toward patient RIGHT and columns toward ANTERIOR, so
# the NIfTI direction is not the identity.
NZ, NY, NX = 24, 40, 48
SZ, SY, SX = 5.0, 2.0, 2.0
CENTRE = np.array([-1.0, -1.0, 2.5])
XC, YC, ZC = CENTRE
DIRECTION = np.array([[1, 0, 0], [0, 1, 0], [0, 0, -1]], float)  # columns: row, col, normal
FLIPPED = np.array([[-1, 0, 0], [0, -1, 0], [0, 0, 1]], float)
ORGAN_HU = {"liver": 60, "spleen": 45, "kidney_right": 150, "kidney_left": 170}


def _origin(d):
    half = np.array([(NX - 1) * SX, (NY - 1) * SY, (NZ - 1) * SZ]) / 2
    return CENTRE - d @ half


def _physical_grid(d=DIRECTION):
    k, j, i = np.meshgrid(np.arange(NZ), np.arange(NY), np.arange(NX), indexing="ij")
    p = (_origin(d)[:, None, None, None] + d[:, 0, None, None, None] * (SX * i)
         + d[:, 1, None, None, None] * (SY * j) + d[:, 2, None, None, None] * (SZ * k))
    return p[0], p[1], p[2]  # LPS x, y, z per voxel (file k, row j, column i)


def _organ_masks(d=DIRECTION):
    x, y, z = _physical_grid(d)
    return {
        "liver": (x > XC - 30) & (x < XC - 8) & (z > ZC + 5),             # right, superior
        "spleen": (x > XC + 10) & (x < XC + 28) & (z > ZC + 5) & (y > YC),  # left, sup, post
        "kidney_right": (x > XC - 25) & (x < XC - 12) & (z < ZC - 10),     # right, inferior
        "kidney_left": (x > XC + 12) & (x < XC + 25) & (z < ZC - 10),      # left, inferior
    }


def _synthetic_ct(d=DIRECTION):
    x, y, _ = _physical_grid(d)
    vol = np.full((NZ, NY, NX), -1000.0, np.float32)
    vol[(np.abs(x - XC) < 44) & (np.abs(y - YC) < 34)] = 0.0  # body
    for name, m in _organ_masks(d).items():
        vol[m] = ORGAN_HU[name]
    return vol


def _expected_centroid(name, d=DIRECTION):
    x, y, z = _physical_grid(d)
    m = _organ_masks(d)[name]
    return np.array([x[m].mean(), y[m].mean(), z[m].mean()])


def _write_ct(mv, uid="CT1", d=DIRECTION):
    write_series(mv, study_uid="STCT", series_uid=uid, study_date="20250101",
                 study_desc="CT ABDOMEN", series_desc="Abdomen 5mm", volume=_synthetic_ct(d),
                 spacing=(SZ, SY, SX), origin=_origin(d), direction=d, modality="CT")
    files = sorted((config.LIBRARY_DIR / _safe("STCT") / _safe(uid)).glob("*.dcm"))
    for k, f in enumerate(files):  # reversed instance numbers: the viewer-order quirk
        ds = pydicom.dcmread(str(f))
        ds.InstanceNumber = len(files) - k
        ds.save_as(str(f))
    imaging._index_cache.clear()
    return uid


@pytest.fixture
def fake_totalseg(mv, monkeypatch):
    if os.name == "nt":
        cmd = mv / "fake_totalseg.cmd"
        cmd.write_text(f'@"{sys.executable}" "{FAKE}" %*\r\n')
    else:
        cmd = mv / "fake_totalseg.sh"
        cmd.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
        cmd.chmod(0o755)
    monkeypatch.setattr(config, "TOTALSEG_CMD", str(cmd))
    assert analysis.totalseg_available()
    return cmd


@pytest.fixture
def client(mv):
    return api_client()


@pytest.fixture
def analysed_ct(mv, fake_totalseg):
    uid = _write_ct(mv)
    analysis.totalseg_series(uid, profile_id=1)
    return uid


def _rd(uid):
    return config.RESULTS_DIR / _safe(uid)


def _centroid_lps(img, arr, label):
    kji = np.argwhere(arr == label)
    pts = [img.TransformContinuousIndexToPhysicalPoint([float(i), float(j), float(k)])
           for k, j, i in kji]
    return np.mean(pts, axis=0)


def _geom(img):
    return img.GetSize(), img.GetOrigin(), img.GetSpacing(), img.GetDirection()


def _read_nifti_bytes(data, tmp):
    p = tmp / "got.nii.gz"
    p.write_bytes(data)
    return sitk.ReadImage(str(p))


# ---------------------------------------------------------------------------
# CT + TotalSegmentator labels: geometry
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("d", [DIRECTION, FLIPPED], ids=["sup-to-inf", "flipped-rows-cols"])
def test_ct_labels_geometry(mv, fake_totalseg, d):
    uid = _write_ct(mv, d=d)
    analysis.totalseg_series(uid, profile_id=1)
    rd = _rd(uid)
    assert volume3d.volume_path(uid) == rd / "ct.nii.gz"
    assert volume3d.ensure_volume(uid) == rd / "ct.nii.gz"
    mapping = json.loads((rd / "labels.json").read_text())
    # numbered by sorted mask filename, empty gallbladder (1) skipped
    assert mapping == {"2": "kidney_left", "3": "kidney_right", "4": "liver", "5": "spleen"}
    num = {v: int(k) for k, v in mapping.items()}

    vol = sitk.ReadImage(str(volume3d.volume_path(uid)))
    lab = sitk.ReadImage(str(rd / "labels.nii.gz"))
    assert lab.GetPixelID() == sitk.sitkUInt8
    assert lab.GetSize() == vol.GetSize()
    assert lab.GetOrigin() == pytest.approx(vol.GetOrigin(), abs=1e-6)
    assert lab.GetSpacing() == pytest.approx(vol.GetSpacing(), abs=1e-6)
    assert lab.GetDirection() == pytest.approx(vol.GetDirection(), abs=1e-6)

    larr, varr = sitk.GetArrayFromImage(lab), sitk.GetArrayFromImage(vol)
    for name, hu in ORGAN_HU.items():
        # voxel-for-voxel: every labelled voxel of the volume holds that organ's HU
        assert np.allclose(varr[larr == num[name]], hu, atol=1)
        # physical: the label sits exactly where the organ was placed in the DICOM
        c = _centroid_lps(lab, larr, num[name])
        assert c == pytest.approx(_expected_centroid(name, d), abs=0.5), name
        assert (larr == num[name]).sum() == _organ_masks(d)[name].sum()

    liver, spleen = _centroid_lps(lab, larr, num["liver"]), _centroid_lps(lab, larr, num["spleen"])
    assert liver[0] < XC and liver[2] > ZC          # patient right (low LPS x), superior
    assert spleen[0] > XC and spleen[2] > ZC        # patient left, superior
    assert _centroid_lps(lab, larr, num["kidney_left"])[0] > XC
    assert _centroid_lps(lab, larr, num["kidney_right"])[0] < XC

    # and the volume itself agrees with our own position-sorted reader in physical space
    ref = load_volume(uid)
    for name in ORGAN_HU:
        p = _expected_centroid(name, d)
        assert vol[vol.TransformPhysicalPointToIndex(tuple(p))] == pytest.approx(
            ref[ref.TransformPhysicalPointToIndex(tuple(p))], abs=1)


def test_ct_2d_overlay_and_stats_unchanged(analysed_ct):
    uid = analysed_ct
    assert (_rd(uid) / "overlay.npz").exists()
    f = db.one("SELECT content FROM findings WHERE series_uid=? AND kind='totalseg'", (uid,))
    res = json.loads(f["content"])
    assert res["overlay"] is True
    assert {s["name"] for s in res["structures"]} == set(ORGAN_HU)
    assert res["not_found"] == ["gallbladder"]
    # 2D viewer order is ascending z, so file k (z = 60 - 5k) is view index NZ-1-k.
    # liver at x=-20 (col 14), y=0 (row 20), z=25 (file 7); spleen at x=18 (col 33), y=10 (row 25)
    assert analysis.overlay_label_at(uid, NZ - 1 - 7, 14, 20) == "liver"
    assert analysis.overlay_label_at(uid, NZ - 1 - 7, 33, 25) == "spleen"
    # numbers in overlay.npz match labels.json
    names = {s.split(":", 1)[1]: s.split(":", 1)[0]
             for s in np.load(_rd(uid) / "overlay.npz")["names"]}
    assert names == {v: k for k, v in json.loads((_rd(uid) / "labels.json").read_text()).items()}


def _one_more(uid):
    """A new image above all others, so every other one moves up a place."""
    [folder] = [Path(r["path"]) for r in db.rows("SELECT path FROM series WHERE series_uid=?", (uid,))]
    ds = pydicom.dcmread(str(imaging.get_index(uid).entries[0][0]))
    first, second = (np.array([float(v) for v in pydicom.dcmread(str(p)).ImagePositionPatient])
                     for p, _ in imaging.get_index(uid).entries[:2])
    ds.ImagePositionPatient = [float(v) for v in first - (second - first)]
    ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID = "1.9.9.9"
    ds.InstanceNumber = 0
    ds.save_as(str(folder / "more.dcm"))
    imaging.forget(uid)
    assert imaging.get_index(uid).entries[0][0].name == "more.dcm" and len(imaging.get_index(uid)) == NZ + 1


def _organs_on(uid):
    """{organ: the image its most of is said to be on}"""
    result = json.loads(db.one("SELECT content FROM findings WHERE series_uid=? AND kind='totalseg'", (uid,))["content"])
    return {s["name"]: imaging.get_index(uid).entries[s["slice"]][0].name for s in result["structures"]}


def _overlay_seen(uid, client):
    """Everything that shows it, on the image the liver is on."""
    i = NZ - 1 - 7
    flags = [{"structure": "liver", "note": "big", "slice": i}]
    f = db.one("SELECT id, content FROM findings WHERE series_uid=? AND kind='totalseg'", (uid,))
    db.execute("UPDATE findings SET content=? WHERE id=?", (json.dumps(json.loads(f["content"]) | {"flags": flags}), f["id"]))
    [found] = [x for x in client.get(f"/api/series/{uid}").json()["findings"] if x["kind"] == "totalseg"]
    return (analysis.overlay_png(uid, i) is not None, analysis.overlay_label_at(uid, i, 14, 20),
            [b["label"] for b in analysis.flagged_structure_boxes(uid, i)],
            client.get(f"/api/series/{uid}/overlay/{i}").status_code, found["content"]["overlay"])


SHOWN, HIDDEN = (True, "liver", ["liver"], 200, True), (False, None, [], 404, False)


def test_an_overlay_is_only_shown_while_it_has_a_layer_for_every_image(analysed_ct, client):
    """Its layers are the images there were. With more of them, the liver would be drawn on another one."""
    uid = analysed_ct
    assert _overlay_seen(uid, client) == SHOWN
    _one_more(uid)
    assert _overlay_seen(uid, client) == HIDDEN
    analysis._overlay_cache.clear()                    # after a restart, too
    assert _overlay_seen(uid, client) == HIDDEN
    analysis.totalseg_series(uid, profile_id=1)
    assert (analysis.overlay_label_at(uid, NZ - 7, 14, 20), _overlay_seen(uid, client)[-1]) == ("liver", True)


def test_an_organ_map_of_a_scan_that_has_grown_meanwhile(mv, fake_totalseg, monkeypatch, client):
    uid = _write_ct(mv)
    analysis.totalseg_series(uid, profile_id=1)
    on, real = _organs_on(uid), analysis.gpu.run_reserved
    assert len(on) == 4

    def run(args):
        proc = real(args)
        _one_more(uid)
        return proc
    monkeypatch.setattr(analysis.gpu, "run_reserved", run)
    analysis.totalseg_series(uid, profile_id=1)
    assert _organs_on(uid) == on and _overlay_seen(uid, client) == HIDDEN


@pytest.mark.parametrize("reads", [{1}, range(1, 99)], ids=["for a moment", "for long"])
def test_an_image_that_is_in_use_when_the_organ_map_is_done(mv, fake_totalseg, monkeypatch, reads):
    """The scan has grown meanwhile. If it can't be found out where the organs are now, it keeps those it had."""
    uid = _write_ct(mv)
    analysis.totalseg_series(uid, profile_id=1)
    on, real = _organs_on(uid), analysis.gpu.run_reserved
    second = imaging.get_index(uid).entries[1][0].name
    with monkeypatch.context() as m:
        def run(args):
            proc = real(args)
            _one_more(uid)
            db.execute("UPDATE findings SET title='before'")
            imaging.forget(uid)
            in_use(m, second, reads)
            return proc
        m.setattr(analysis.gpu, "run_reserved", run)
        if reads == {1}:
            analysis.totalseg_series(uid, profile_id=1)
        else:
            with pytest.raises(OSError, match="can't be read"):
                analysis.totalseg_series(uid, profile_id=1)
    imaging.forget(uid)
    [found] = db.rows("SELECT title FROM findings")
    if reads == {1}:
        assert found["title"] is None and _organs_on(uid) == on
    else:
        assert found["title"] == "before"


def test_ct_without_ct_nifti_regenerates_same_grid(analysed_ct):
    uid = analysed_ct
    rd = _rd(uid)
    before = _geom(sitk.ReadImage(str(rd / "ct.nii.gz")))
    (rd / "ct.nii.gz").unlink()
    assert volume3d.ensure_volume(uid) == rd / "ct.nii.gz"  # not a load_volume volume.nii.gz
    assert not (rd / "volume.nii.gz").exists()
    assert _geom(sitk.ReadImage(str(rd / "ct.nii.gz"))) == before


def _shift_origin(path, dz):
    img = sitk.ReadImage(str(path))
    img.SetOrigin(tuple(np.array(img.GetOrigin()) + [0, 0, dz]))
    sitk.WriteImage(img, str(path), True)


def test_misaligned_mask_is_refused_and_not_retried(analysed_ct, client, monkeypatch):
    uid = analysed_ct
    rd = _rd(uid)
    m = rd / "seg" / "liver.nii.gz"
    _shift_origin(m, 10)
    with pytest.raises(volume3d.LabelsRefused, match="not on the CT grid"):
        volume3d.build_labels(uid)
    assert not (rd / "labels.nii.gz").exists() and not (rd / "labels.json").exists()
    assert (rd / "labels.failed.json").exists()

    calls = []
    real = volume3d._build_labels_locked
    monkeypatch.setattr(volume3d, "_build_labels_locked", lambda u: (calls.append(u), real(u))[1])
    assert client.get(f"/api/series/{uid}").json()["has_labels"] is False
    for p in ("labels.nii.gz", "labels.json"):
        r = client.get(f"/api/series/{uid}/{p}")
        assert r.status_code == 404 and "not on the CT grid" in r.json()["error"]
    assert volume3d.backfill()["built"] == []
    assert calls == []  # the stored refusal answered; no rebuild attempted

    _shift_origin(m, -10)  # masks change (e.g. re-analysis) -> marker no longer matches
    assert client.get(f"/api/series/{uid}").json()["has_labels"] is True
    assert client.get(f"/api/series/{uid}/labels.json").json()["4"] == "liver"
    assert calls == [uid] and not (rd / "labels.failed.json").exists()


def test_stale_labels_not_served_after_ct_rewrite(analysed_ct, client):
    uid = analysed_ct
    rd = _rd(uid)
    old = (rd / "labels.nii.gz").read_bytes()
    _shift_origin(rd / "ct.nii.gz", 5)  # ct.nii.gz on a different grid; masks/labels unchanged
    r = client.get(f"/api/series/{uid}/labels.nii.gz")
    assert r.status_code == 404 and "not on the CT grid" in r.json()["error"]
    assert not (rd / "labels.nii.gz").exists() or (rd / "labels.nii.gz").read_bytes() != old


def test_reanalysis_drops_old_labels_first(analysed_ct, mv, monkeypatch):
    uid = analysed_ct
    bad = mv / ("fail.cmd" if os.name == "nt" else "fail.sh")
    bad.write_text("@exit /b 3\r\n" if os.name == "nt" else "#!/bin/sh\nexit 3\n")
    if os.name != "nt":
        bad.chmod(0o755)
    monkeypatch.setattr(config, "TOTALSEG_CMD", str(bad))
    with pytest.raises(RuntimeError, match="TotalSegmentator failed"):
        analysis.totalseg_series(uid, profile_id=1)
    rd = _rd(uid)
    assert not (rd / "labels.nii.gz").exists() and not (rd / "labels.json").exists()
    assert not (rd / "seg").exists()  # as before: a failed run leaves no masks
    assert (rd / "ct.nii.gz").exists() and not list(rd.glob("*partial*"))


def test_concurrent_label_requests_build_once(analysed_ct, monkeypatch):
    uid = analysed_ct
    (_rd(uid) / "labels.nii.gz").unlink()
    (_rd(uid) / "labels.json").unlink()
    calls = []
    real = volume3d._build_labels_locked
    monkeypatch.setattr(volume3d, "_build_labels_locked", lambda u: (calls.append(u), real(u))[1])
    out = []
    ts = [threading.Thread(target=lambda: out.append(volume3d.ensure_labels(uid)[1]))
          for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(calls) == 1 and len(out) == 4 and all(o["4"] == "liver" for o in out)


def test_nibabel_ras_readback(analysed_ct):
    """NIfTI world space is RAS+ (+x = patient Right, +y = Anterior, +z = Superior). Read the
    files the way NiiVue does (affine only) and check the organs are on the right sides."""
    nib = pytest.importorskip("nibabel")
    from nibabel.affines import apply_affine
    uid = analysed_ct
    lab = nib.load(str(_rd(uid) / "labels.nii.gz"))
    vol = nib.load(str(volume3d.volume_path(uid)))
    assert np.allclose(lab.affine, vol.affine, atol=1e-4)
    data = np.asarray(lab.dataobj)
    num = {v: int(k) for k, v in json.loads((_rd(uid) / "labels.json").read_text()).items()}

    def ras(name):
        return apply_affine(lab.affine, np.argwhere(data == num[name]).mean(0))

    centre = apply_affine(vol.affine, (np.array(vol.shape[:3]) - 1) / 2)
    liver, spleen = ras("liver"), ras("spleen")
    assert liver[0] > spleen[0]                       # liver further to the patient's Right
    assert liver[0] > centre[0] and spleen[0] < centre[0]
    assert liver[2] > centre[2] and spleen[2] > centre[2]   # both superior
    assert spleen[1] < centre[1]                      # spleen posterior (RAS +y = anterior)
    assert ras("kidney_right")[0] > ras("kidney_left")[0]
    assert ras("kidney_right")[2] < centre[2]
    # and RAS is LPS with x, y negated
    assert liver == pytest.approx(_expected_centroid("liver") * [-1, -1, 1], abs=0.5)


def test_label_failure_does_not_break_totalseg(mv, fake_totalseg, monkeypatch):
    uid = _write_ct(mv)
    monkeypatch.setattr(volume3d, "build_labels", lambda u: 1 / 0)
    analysis.totalseg_series(uid, profile_id=1)
    f = db.one("SELECT content FROM findings WHERE series_uid=? AND kind='totalseg'", (uid,))
    assert json.loads(f["content"])["overlay"] is True
    assert not (_rd(uid) / "labels.nii.gz").exists()


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------

def _assert_raw_gzip(r):
    assert r.status_code == 200, r.text
    assert "content-encoding" not in r.headers
    assert r.headers["content-type"] == "application/octet-stream"
    # the browser may keep it, asking again each time (ETag → 304)
    assert r.headers["cache-control"] == "private, no-cache" and r.headers["etag"]
    assert r.content[:2] == b"\x1f\x8b"
    gzip.decompress(r.content)  # a complete gzip stream


def test_routes_ct(analysed_ct, client, tmp_path):
    uid = analysed_ct
    s = client.get(f"/api/series/{uid}").json()
    assert s["has_3d"] is True and s["has_labels"] is True
    r = client.get(f"/api/series/{uid}/volume.nii.gz")
    _assert_raw_gzip(r)
    assert r.content == (_rd(uid) / "ct.nii.gz").read_bytes()
    # a reopen (or a Fly remount) with the same file costs a 304, not the whole scan again
    again = client.get(f"/api/series/{uid}/volume.nii.gz",
                       headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and again.content == b""
    assert again.headers["etag"] == r.headers["etag"]
    assert client.get(f"/api/series/{uid}/volume.nii.gz",
                      headers={"If-None-Match": '"other"'}).status_code == 200
    r = client.get(f"/api/series/{uid}/labels.nii.gz")
    _assert_raw_gzip(r)
    lab = _read_nifti_bytes(r.content, tmp_path)
    assert lab.GetSize() == (NX, NY, NZ)
    j = client.get(f"/api/series/{uid}/labels.json")
    assert j.status_code == 200 and j.json()["4"] == "liver"


def test_routes_build_labels_on_demand(analysed_ct, client):
    uid = analysed_ct
    (_rd(uid) / "labels.nii.gz").unlink()
    (_rd(uid) / "labels.json").unlink()
    assert client.get(f"/api/series/{uid}").json()["has_labels"] is True  # seg/ is enough
    assert not (_rd(uid) / "labels.nii.gz").exists()  # the series endpoint built nothing
    assert client.get(f"/api/series/{uid}/labels.json").json()["4"] == "liver"
    _assert_raw_gzip(client.get(f"/api/series/{uid}/labels.nii.gz"))


def test_label_colours_match_2d_overlay(analysed_ct, client):
    """One colour per organ: labels-colors.json gives each structure NAME the colour the 2D
    overlay PNG paints it (matched by name, not just by number)."""
    uid = analysed_ct
    names3d = client.get(f"/api/series/{uid}/labels.json").json()
    cols = client.get(f"/api/series/{uid}/labels-colors.json").json()
    assert set(cols) == set(names3d)
    lab2d, names2d, pal = analysis._overlay(uid)
    by_name_2d = {name: [int(c) for c in pal[int(i)]] for i, name in names2d.items()}
    for i, name in names3d.items():
        assert cols[i] == by_name_2d[name], name
        assert all(60 <= c < 255 for c in cols[i])
    # and the PNG really uses it: a liver pixel of the overlay image has the liver colour
    from io import BytesIO
    from PIL import Image
    png = np.asarray(Image.open(BytesIO(analysis.overlay_png(uid, NZ - 1 - 7))))
    liver = next(k for k, v in names3d.items() if v == "liver")
    assert list(png[20, 14, :3]) == cols[liver]
    # the palette is prefix-stable: an id's colour doesn't depend on how many labels exist
    assert (analysis.label_palette(3) == analysis.label_palette(40)[:4]).all()


def test_label_colours_404_without_labels(mv, client):
    uid = _write_mr(mv)
    assert client.get(f"/api/series/{uid}/labels-colors.json").status_code == 404
    assert client.get("/api/series/nope/labels-colors.json").status_code == 404


def _write_mr(mv, uid="MR1", nz=24):
    write_series(mv, study_uid="STMR", series_uid=uid, study_date="20250102",
                 study_desc="MRI BRAIN", series_desc="T1", volume=phantom(shape=(nz, 48, 48)),
                 spacing=(4.0, 1.0, 1.0), origin=(-24, -24, -40))
    return uid


def test_mr_volume_on_demand(mv, client, tmp_path):
    uid = _write_mr(mv)
    s = client.get(f"/api/series/{uid}").json()
    assert s["has_3d"] is True and s["has_labels"] is False
    assert not (_rd(uid) / "volume.nii.gz").exists()
    r = client.get(f"/api/series/{uid}/volume.nii.gz")
    _assert_raw_gzip(r)
    got = _read_nifti_bytes(r.content, tmp_path)
    ref = load_volume(uid)
    assert got.GetSize() == ref.GetSize()
    assert got.GetOrigin() == pytest.approx(ref.GetOrigin(), abs=1e-4)
    assert got.GetSpacing() == pytest.approx(ref.GetSpacing(), abs=1e-6)
    assert got.GetDirection() == pytest.approx(ref.GetDirection(), abs=1e-6)
    assert np.allclose(sitk.GetArrayFromImage(got), sitk.GetArrayFromImage(ref), atol=1e-3)
    for p in ("labels.nii.gz", "labels.json"):
        r = client.get(f"/api/series/{uid}/{p}")
        assert r.status_code == 404 and "error" in r.json()


def test_volume_cache(mv):
    uid = _write_mr(mv)
    p = volume3d.ensure_volume(uid)
    t = p.stat().st_mtime_ns
    assert volume3d.ensure_volume(uid) == p and p.stat().st_mtime_ns == t
    files = sorted(Path(db.one("SELECT path FROM series WHERE series_uid=?", (uid,))["path"])
                   .glob("*.dcm"))
    for f in files:
        os.utime(f, (p.stat().st_mtime + 10,) * 2)  # series changed after the volume was built
    volume3d.ensure_volume(uid)
    assert p.stat().st_mtime_ns != t
    t = p.stat().st_mtime_ns
    old = os.stat(files[-2]).st_mtime
    files[-1].unlink()  # one slice fewer, newest mtime unchanged -> still rebuilt
    os.utime(files[-2], (old, old))
    imaging._index_cache.clear()
    volume3d.ensure_volume(uid)
    assert p.stat().st_mtime_ns != t
    assert sitk.ReadImage(str(p)).GetSize()[2] == 23
    assert not list(p.parent.glob("*partial*"))


def test_cast():
    a = sitk.GetImageFromArray(np.array([[[-1024.0, 0.0, 3000.0]]], np.float32))
    assert volume3d._cast(a).GetPixelID() == sitk.sitkInt16
    b = sitk.GetImageFromArray(np.array([[[0.5, 1.0]]], np.float32))
    assert volume3d._cast(b).GetPixelID() == sitk.sitkFloat32
    c = sitk.GetImageFromArray(np.array([[[0.0, 40000.0]]], np.float32))
    assert volume3d._cast(c).GetPixelID() == sitk.sitkFloat32


def test_xray_not_3d(mv, client):
    write_series(mv, study_uid="STX", series_uid="X1", study_date="20240101", study_desc="Chest",
                 series_desc="PA", volume=phantom()[20][None], spacing=(1.0, 0.5, 0.7),
                 modality="CR")
    s = client.get("/api/series/X1").json()
    assert s["has_3d"] is False and s["has_labels"] is False
    r = client.get("/api/series/X1/volume.nii.gz")
    assert r.status_code == 404 and "CT or MR" in r.json()["error"]


def test_multiframe_not_3d(mv, client):
    uid = _write_mr(mv)
    f = sorted(Path(db.one("SELECT path FROM series WHERE series_uid=?", (uid,))["path"])
               .glob("*.dcm"))[0]
    ds = pydicom.dcmread(str(f))
    ds.NumberOfFrames = 2
    ds.PixelData = ds.PixelData * 2
    ds.save_as(str(f))
    imaging._index_cache.clear()
    assert client.get(f"/api/series/{uid}").json()["has_3d"] is False
    r = client.get(f"/api/series/{uid}/volume.nii.gz")
    assert r.status_code == 404 and "multi-frame" in r.json()["error"]


def test_short_stack_and_mixed_orientation_not_3d(mv):
    assert not volume3d.eligible(db.one("SELECT * FROM series WHERE series_uid=?",
                                        (_write_mr(mv, "MRS", nz=12),)))
    uid = _write_mr(mv, "MRO")
    f = sorted(Path(db.one("SELECT path FROM series WHERE series_uid=?", (uid,))["path"])
               .glob("*.dcm"))[3]
    ds = pydicom.dcmread(str(f))
    ds.ImageOrientationPatient = [1, 0, 0, 0, 0, -1]
    ds.save_as(str(f))
    imaging._index_cache.clear()
    row = db.one("SELECT * FROM series WHERE series_uid=?", (uid,))
    assert "orientation" in volume3d.why_not(row)


def test_unknown_series_404(mv, client):
    assert client.get("/api/series/nope/volume.nii.gz").status_code == 404
    assert client.get("/api/series/nope/labels.json").status_code == 404


# ---------------------------------------------------------------------------
# backfill
# ---------------------------------------------------------------------------

def test_backfill(analysed_ct, capsys):
    uid = analysed_ct
    rd = _rd(uid)
    (rd / "labels.nii.gz").unlink()
    (rd / "labels.json").unlink()
    assert volume3d.backfill() == {"built": [uid], "failed": [], "needs_reanalysis": []}
    assert (rd / "labels.nii.gz").exists()
    assert volume3d.backfill()["built"] == []  # nothing to do twice
    shutil.rmtree(rd / "seg")
    (rd / "labels.nii.gz").unlink()
    assert volume3d.backfill() == {"built": [], "failed": [], "needs_reanalysis": [uid]}
    assert volume3d.main(["backfill"]) == 0
    assert "re-run TotalSegmentator" in capsys.readouterr().out
