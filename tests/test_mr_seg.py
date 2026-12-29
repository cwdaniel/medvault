"""MR structure mapping (TotalSegmentator total_mr) for the 3D view: which series is picked
automatically, labels on the served volume.nii.gz grid, the statistics finding, the
POST /api/series/{uid}/segment route and the job step.

The synthetic MR head + neck places each structure at a known PHYSICAL (LPS) position with its
own signal value, and is acquired SAGITTALLY (rows run posterior, columns inferior, slices
toward patient right), so the NIfTI direction is far from the identity. The fake
TotalSegmentator finds structures by signal only, so a label can only land where it was placed
if the DICOM -> volume.nii.gz -> mask -> label-map chain keeps the geometry right.
"""
import json

import numpy as np
import pytest
import SimpleITK as sitk

from conftest import phantom, write_series
from medvault import analysis, config, db, imaging, jobs, volume3d
from medvault import app as medapp
from medvault.importer import _safe
from test_volume3d import _write_ct, fake_totalseg  # noqa: F401  (fixture)
from people import api_client

STUDY = "STMRH"
# sagittal grid: each row of a slice runs inferior (NC columns along -z), successive rows run
# posterior (NR rows along +y), slices step toward patient left (NS along +x = row x column)
NS, NR, NC = 22, 48, 60
SS, SR, SC = 4.0, 2.0, 2.0
SAG = np.column_stack([[0, 0, -1], [0, 1, 0], [1, 0, 0]]).astype(float)  # row, column, normal
ORIGIN = np.array([-42.0, -47.0, 74.0])  # LPS of the first voxel of the first file


def _grid():
    k, j, i = np.meshgrid(np.arange(NS), np.arange(NR), np.arange(NC), indexing="ij")
    p = (ORIGIN[:, None, None, None] + SAG[:, 0, None, None, None] * (SC * i)
         + SAG[:, 1, None, None, None] * (SR * j) + SAG[:, 2, None, None, None] * (SS * k))
    return p[0], p[1], p[2]


def _structures():
    x, y, z = _grid()
    brain = ((x / 28) ** 2 + (y / 32) ** 2 + ((z - 40) / 24) ** 2) <= 1
    head = ((x / 34) ** 2 + (y / 38) ** 2 + ((z - 40) / 30) ** 2) <= 1
    cord = (np.abs(x) < 4) & (np.abs(y - 18) < 4) & (z > -38) & (z < 12)
    vert = (np.abs(x) < 8) & (y > -6) & (y < 10) & (z < 8)  # runs off the bottom edge
    return {"head": head & ~brain, "brain": brain, "spinal_cord": cord, "vertebrae": vert}


def _synthetic_mr():
    v = np.zeros((NS, NR, NC), np.float32)
    s = _structures()
    v[s["head"]] = 300.0  # scalp / skull: must NOT end up in the brain label
    v[s["brain"]] = 800.0
    v[s["vertebrae"]] = 1500.0
    v[s["spinal_cord"]] = 1200.0
    return v


def _write_head(mv, uid="MRT1", desc="SAG T1 3D", thick=None, study=STUDY, number=1):
    write_series(mv, study_uid=study, series_uid=uid, study_date="20260130",
                 study_desc="MR BRAIN W/O CONTRAST", series_desc=desc, volume=_synthetic_mr(),
                 spacing=(SS, SR, SC), origin=ORIGIN, direction=SAG,
                 extra={"SliceThickness": thick} if thick is not None else None)
    db.execute("UPDATE series SET series_number=? WHERE series_uid=?", (number, uid))
    imaging._index_cache.clear()
    return uid


def _write_plain(mv, uid, desc, nz, sz, study=STUDY, number=2, modality="MR"):
    write_series(mv, study_uid=study, series_uid=uid, study_date="20260130",
                 study_desc="MR BRAIN W/O CONTRAST", series_desc=desc,
                 volume=phantom(shape=(nz, 32, 32)), spacing=(sz, 1.0, 1.0),
                 origin=(-16, -16, -40), modality=modality)
    db.execute("UPDATE series SET series_number=? WHERE series_uid=?", (number, uid))
    imaging._index_cache.clear()
    return uid


def _rd(uid):
    return config.RESULTS_DIR / _safe(uid)


@pytest.fixture
def client(mv):
    return api_client()


@pytest.fixture(autouse=True)
def _clean_pending():
    jobs._mr_pending.clear()
    yield
    jobs._mr_pending.clear()


@pytest.fixture
def mapped(mv, fake_totalseg):
    uid = _write_head(mv, thick="1.0")
    assert analysis.totalseg_mr_series(uid, profile_id=1) is True
    return uid


# ---------------------------------------------------------------------------
# automatic pick
# ---------------------------------------------------------------------------

def test_auto_pick_prefers_3d_t1(mv):
    _write_plain(mv, "FLAIR", "AX T2 FLAIR", 30, 5.0, number=2)
    _write_plain(mv, "DWI", "AX DWI TRACE", 60, 2.0, number=3)  # most slices, but diffusion
    _write_plain(mv, "ADC", "AX ADC", 60, 2.0, number=4)
    _write_plain(mv, "LOC", "3 plane localizer", 40, 2.0, number=5)
    t1 = _write_head(mv, "T1", "SAG T1 3D", thick="1.0", number=6)
    assert analysis.mr_auto_pick(STUDY) == t1


def test_auto_pick_pre_contrast_and_fallback(mv):
    _write_head(mv, "POST", "AX T1 MPRAGE POST", thick="1.0", number=8)
    pre = _write_head(mv, "PRE", "AX T1 MPRAGE PRE", thick="1.0", number=9)
    assert analysis.mr_auto_pick(STUDY) == pre
    # no 3D T1: the eligible anatomical stack with the most slices, never DWI / SWI / ADC
    _write_plain(mv, "T2", "AX T2 SPACE", 40, 2.0, study="S2", number=1)
    _write_plain(mv, "FL2", "SAG FLAIR", 30, 3.0, study="S2", number=2)
    _write_plain(mv, "DWI2", "AX DIFFUSION", 80, 2.0, study="S2", number=3)
    _write_plain(mv, "SWI2", "AX SWI", 90, 2.0, study="S2", number=4)
    _write_plain(mv, "SHORT", "AX T2 TSE", 12, 4.0, study="S2", number=5)  # not 3D-eligible
    assert analysis.mr_auto_pick("S2") == "T2"
    db.execute("UPDATE series SET hidden=1 WHERE series_uid='T2'")
    assert analysis.mr_auto_pick("S2") == "FL2"
    assert analysis.mr_auto_pick("nope") is None


# ---------------------------------------------------------------------------
# totalseg_mr_series: geometry + finding
# ---------------------------------------------------------------------------

def test_mr_labels_on_volume_grid(mapped):
    uid = mapped
    rd = _rd(uid)
    args = json.loads((rd / "seg" / "args.json").read_text())
    assert args == {"task": "total_mr", "fast": config.TOTALSEG_FAST}
    assert not (rd / "ct.nii.gz").exists() and not (rd / "overlay.npz").exists()
    vol = sitk.ReadImage(str(rd / "volume.nii.gz"))
    lab = sitk.ReadImage(str(rd / "labels.nii.gz"))
    assert lab.GetSize() == vol.GetSize() == (NC, NR, NS)
    assert lab.GetOrigin() == pytest.approx(vol.GetOrigin(), abs=1e-4)
    assert lab.GetSpacing() == pytest.approx(vol.GetSpacing(), abs=1e-6)
    assert lab.GetDirection() == pytest.approx(vol.GetDirection(), abs=1e-6)
    assert volume3d.volume_path(uid) == rd / "volume.nii.gz"
    names = json.loads((rd / "labels.json").read_text())
    assert sorted(names.values()) == ["brain", "spinal_cord", "vertebrae"]  # discs: empty mask
    # voxel for voxel: the brain label is exactly the brain (not the scalp shell around it)
    arr = sitk.GetArrayFromImage(lab)
    num = {v: int(k) for k, v in names.items()}
    exp = _structures()
    # labels array is z,y,x of the NIfTI = (file k, row j, col i) like the DICOM stack here
    assert np.array_equal(arr == num["brain"], exp["brain"])
    assert np.array_equal(arr == num["spinal_cord"], exp["spinal_cord"])


def test_mr_nibabel_ras(mapped):
    """Read the files the way NiiVue does (affine only, RAS+: +x Right, +y Anterior, +z
    Superior) and check each structure is where it was placed."""
    nib = pytest.importorskip("nibabel")
    from nibabel.affines import apply_affine
    uid = mapped
    lab = nib.load(str(_rd(uid) / "labels.nii.gz"))
    vol = nib.load(str(_rd(uid) / "volume.nii.gz"))
    assert np.allclose(lab.affine, vol.affine, atol=1e-4)
    data = np.asarray(lab.dataobj)
    num = {v: int(k) for k, v in json.loads((_rd(uid) / "labels.json").read_text()).items()}

    def ras(name):
        return apply_affine(lab.affine, np.argwhere(data == num[name]).mean(0))

    x, y, z = _grid()
    for name in ("brain", "spinal_cord"):
        m = _structures()[name]
        lps = np.array([x[m].mean(), y[m].mean(), z[m].mean()])
        assert ras(name) == pytest.approx(lps * [-1, -1, 1], abs=0.6), name
    brain, cord, vert = ras("brain"), ras("spinal_cord"), ras("vertebrae")
    assert brain[2] > cord[2] + 40          # brain well above the cord
    assert cord[1] < vert[1]                # cord posterior to the vertebral bodies
    assert abs(cord[0]) < 1 and abs(brain[0]) < 1  # both midline


def test_mr_statistics_finding(mapped):
    uid = mapped
    f = db.one("SELECT content FROM findings WHERE series_uid=? AND kind='totalseg'", (uid,))
    r = json.loads(f["content"])
    assert r["modality"] == "MR" and r["intensity_unit"] == "signal"
    assert r["overlay"] is False and r["not_found"] == [] and r["flags"] == []
    by = {s["name"]: s for s in r["structures"]}
    assert set(by) == {"brain", "spinal_cord"}  # vertebrae touch the edge: not measured
    assert r["at_edge"] == ["vertebrae"]
    vox_ml = SS * SR * SC / 1000
    assert by["brain"]["volume_ml"] == pytest.approx(_structures()["brain"].sum() * vox_ml, abs=0.1)
    assert by["brain"]["mean_hu"] == pytest.approx(800, abs=5)  # field name kept; unit = signal
    assert by["brain"]["slice"] is None
    assert analysis.overlay_png(uid, 0) is None


def test_mr_flags_and_routes(mv, fake_totalseg, client):
    uid = _write_head(mv, thick="1.0")
    s = client.get(f"/api/series/{uid}").json()
    assert s["has_3d"] is True and s["has_labels"] is False and s["can_segment"] is True
    assert s["segment_job"] is None
    assert client.get(f"/api/series/{uid}/labels.json").status_code == 404
    analysis.totalseg_mr_series(uid, profile_id=1)
    s = client.get(f"/api/series/{uid}").json()
    assert s["has_labels"] is True and s["can_segment"] is False
    tf = [f for f in s["findings"] if f["kind"] == "totalseg"][0]["content"]
    assert tf["intensity_unit"] == "signal"
    names = client.get(f"/api/series/{uid}/labels.json").json()
    assert sorted(names.values()) == ["brain", "spinal_cord", "vertebrae"]
    cols = client.get(f"/api/series/{uid}/labels-colors.json").json()
    assert set(cols) == set(names)
    r = client.get(f"/api/series/{uid}/labels.nii.gz")
    assert r.status_code == 200 and r.content[:2] == b"\x1f\x8b"
    # labels built on demand from seg/ when labels.nii.gz is gone
    (_rd(uid) / "labels.nii.gz").unlink()
    assert client.get(f"/api/series/{uid}").json()["has_labels"] is True
    assert client.get(f"/api/series/{uid}/labels.json").json() == names


def test_can_segment_false_without_totalseg(mv, client, monkeypatch):
    monkeypatch.setattr(config, "TOTALSEG_CMD", "definitely-not-installed-totalseg")
    uid = _write_head(mv, thick="1.0")
    assert client.get(f"/api/series/{uid}").json()["can_segment"] is False
    r = client.post(f"/api/series/{uid}/segment")
    assert r.status_code == 400 and "not installed" in r.json()["detail"]


def test_mr_misaligned_mask_refused(mapped, client):
    uid = mapped
    m = _rd(uid) / "seg" / "brain.nii.gz"
    img = sitk.ReadImage(str(m))
    img.SetOrigin(tuple(np.array(img.GetOrigin()) + [0, 0, 6]))
    sitk.WriteImage(img, str(m), True)
    with pytest.raises(volume3d.LabelsRefused, match="not on the MR grid"):
        volume3d.build_labels(uid)
    r = client.get(f"/api/series/{uid}/labels.json")
    assert r.status_code == 404 and "not on the MR grid" in r.json()["error"]
    assert client.get(f"/api/series/{uid}").json()["has_labels"] is False


def test_stale_mr_labels_rebuilt_when_volume_changes(mapped):
    """labels.nii.gz on a grid that is no longer the served volume's is never served."""
    uid = mapped
    rd = _rd(uid)
    lab = sitk.ReadImage(str(rd / "labels.nii.gz"))
    lab.SetOrigin(tuple(np.array(lab.GetOrigin()) + [5, 0, 0]))
    sitk.WriteImage(lab, str(rd / "labels.nii.gz"), True)
    path, mapping = volume3d.ensure_labels(uid)  # rebuilt from seg/ on the volume grid
    got = sitk.ReadImage(str(path))
    vol = sitk.ReadImage(str(rd / "volume.nii.gz"))
    assert got.GetOrigin() == pytest.approx(vol.GetOrigin(), abs=1e-4)
    assert sorted(mapping.values()) == ["brain", "spinal_cord", "vertebrae"]


def test_totalseg_mr_skips_non_mr_and_ineligible(mv, fake_totalseg):
    ct = _write_ct(mv)
    assert analysis.totalseg_mr_series(ct, profile_id=1) is False
    short = _write_plain(mv, "SHORT", "AX T2", 12, 4.0)
    assert analysis.totalseg_mr_series(short, profile_id=1) is False
    assert not (_rd(ct) / "seg").exists() and not (_rd(short) / "seg").exists()


def test_ct_finding_gets_hu_unit_and_ct_task(mv, fake_totalseg):
    uid = _write_ct(mv)
    analysis.totalseg_series(uid, profile_id=1)
    r = json.loads(db.one("SELECT content FROM findings WHERE series_uid=? AND kind='totalseg'",
                          (uid,))["content"])
    assert r["intensity_unit"] == "HU" and r["modality"] == "CT" and r["overlay"] is True
    assert json.loads((_rd(uid) / "seg" / "args.json").read_text())["task"] == "total"
    assert volume3d.flags(db.one("SELECT * FROM series WHERE series_uid=?", (uid,)))["can_segment"] is False


# ---------------------------------------------------------------------------
# POST /api/series/{uid}/segment and the job step
# ---------------------------------------------------------------------------

def _drain():
    while not jobs._ai_q.empty():
        jobs.run_analysis(*jobs._ai_q.get())


def test_segment_route(mv, fake_totalseg, client):
    _drain()
    uid = _write_head(mv, thick="1.0")
    ct = _write_ct(mv)
    xr = write_series(mv, study_uid="SX", series_uid="XR1", study_date="20250101",
                      study_desc="XR CHEST", series_desc="PA", volume=np.zeros((1, 16, 16)),
                      spacing=(1, 0.5, 0.5), modality="CR")
    assert client.post("/api/series/nope/segment").status_code == 404
    for bad in (ct, xr):
        r = client.post(f"/api/series/{bad}/segment")
        assert r.status_code == 400 and "Can't map structures" in r.json()["detail"]
    short = _write_plain(mv, "SHORT", "AX T2", 12, 4.0)
    r = client.post(f"/api/series/{short}/segment")
    assert r.status_code == 400 and "20 slices" in r.json()["detail"]

    r = client.post(f"/api/series/{uid}/segment")
    assert r.status_code == 200, r.text
    jid = r.json()["job"]
    assert client.get(f"/api/series/{uid}").json()["segment_job"] == jid
    r2 = client.post(f"/api/series/{uid}/segment")
    assert r2.status_code == 409 and "already" in r2.json()["detail"]
    item = jobs._ai_q.get()
    assert item[1:] == (STUDY, [uid], ("totalseg_mr",))
    jobs.run_analysis(*item)
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    assert job["status"] == "done", job["message"]
    assert jobs.segment_pending(uid) is None
    s = client.get(f"/api/series/{uid}").json()
    assert s["has_labels"] is True and s["can_segment"] is False
    assert client.post(f"/api/series/{uid}/segment").status_code == 200  # re-run is allowed
    _drain()


def test_worker_segments_only_the_auto_pick(mv, fake_totalseg):
    _drain()
    t1 = _write_head(mv, "T1", "SAG T1 3D", thick="1.0", number=1)
    other = _write_head(mv, "T2", "SAG T2", number=2)
    dwi = _write_head(mv, "DWI", "SAG DWI", number=3)
    jid = jobs.enqueue_analysis(STUDY, None, ("totalseg", "totalseg_mr"))
    jobs.run_analysis(*jobs._ai_q.get())
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "done"
    assert (_rd(t1) / "labels.nii.gz").exists()
    assert not (_rd(other) / "seg").exists() and not (_rd(dwi) / "seg").exists()
    # explicit series: every eligible MR in the list (here the T2 on demand)
    jobs.enqueue_analysis(STUDY, [other], ("totalseg_mr",))
    jobs.run_analysis(*jobs._ai_q.get())
    assert (_rd(other) / "labels.nii.gz").exists()
    assert jobs._mr_pending == {}


def test_default_steps_include_mr():
    assert "totalseg_mr" in jobs.DEFAULT_STEPS
    import inspect
    assert inspect.signature(jobs.enqueue_analysis).parameters["steps"].default == jobs.DEFAULT_STEPS


# ---------------------------------------------------------------------------
# review fixes: untitled 3D T1s, no needless re-segmentation, hidden, claims
# ---------------------------------------------------------------------------

def test_auto_pick_finds_bravo_without_t1_in_name(mv):
    _write_plain(mv, "FL", "AX FLAIR", 30, 5.0, study="S3", number=2)
    _write_plain(mv, "LOC", "LOCALIZER", 40, 1.0, study="S3", number=3)
    bravo = _write_plain(mv, "BR", "FSPGR BRAVO", 160, 1.0, study="S3", number=4)
    assert analysis.mr_auto_pick("S3") == bravo


def test_auto_pick_tiers_and_exclusions(mv):
    # unnamed leftovers are a last resort, but excluded names never qualify
    _write_plain(mv, "LOC", "SURVEY", 60, 1.0, study="S4", number=1)
    _write_plain(mv, "CAL", "ASSET calibration", 60, 1.0, study="S4", number=2)
    _write_plain(mv, "MPR", "BRAVO_MPR_ax", 60, 1.0, study="S4", number=3)
    assert analysis.mr_auto_pick("S4") is None
    odd = _write_plain(mv, "ODD", "BRAIN STUFF", 40, 2.0, study="S4", number=4)
    assert analysis.mr_auto_pick("S4") == odd
    _write_plain(mv, "FL", "AX FLAIR", 50, 3.0, study="S4", number=5)
    assert analysis.mr_auto_pick("S4") == "FL"  # a known kind beats a leftover
    _write_plain(mv, "VB", "VIBE", 30, 3.0, study="S4", number=6)
    assert analysis.mr_auto_pick("S4") == "VB"  # 3D token beats a 2D kind
    _write_plain(mv, "T1", "SAG T1 3D", 25, 1.0, study="S4", number=7)
    db.execute("UPDATE series SET num_files=200 WHERE series_uid='T1'")
    assert analysis.mr_auto_pick("S4") == "T1"  # t1_3d beats all


def test_auto_pick_negative_spacing_between_slices(mv):
    # a negative SpacingBetweenSlices (some Philips headers) must not win the voxel tiebreak
    a = _write_plain(mv, "A", "AX FLAIR", 30, 3.0, study="S5", number=1)
    b = _write_plain(mv, "B", "AX FLAIR", 30, 3.0, study="S5", number=2)
    import pathlib
    import pydicom
    for uid, sp in ((a, -4.0), (b, 2.0)):
        for p in pathlib.Path(db.one("SELECT path FROM series WHERE series_uid=?", (uid,))["path"]).glob("*.dcm"):
            ds = pydicom.dcmread(p)
            ds.SpacingBetweenSlices = sp
            ds.save_as(p)
    imaging._index_cache.clear()
    assert analysis.mr_auto_pick("S5") == b  # |2| < |-4|


def test_segment_hidden_series_is_400(mv, fake_totalseg, client):
    _drain()
    uid = _write_head(mv, thick="1.0")
    db.execute("UPDATE series SET hidden=1 WHERE series_uid=?", (uid,))
    r = client.post(f"/api/series/{uid}/segment")
    assert r.status_code == 400 and "hidden" in r.json()["detail"] and "unhide" in r.json()["detail"]
    assert jobs._ai_q.empty()


def test_auto_path_skips_up_to_date_labels(mv, fake_totalseg, monkeypatch):
    _drain()
    t1 = _write_head(mv, "T1", "SAG T1 3D", thick="1.0", number=1)
    calls = []
    real = analysis.totalseg_mr_series
    monkeypatch.setattr(analysis, "totalseg_mr_series",
                        lambda uid, progress=None, **k: calls.append(uid) or real(uid, progress, **k))

    def auto():
        jobs.enqueue_analysis(STUDY, None, ("totalseg_mr",))
        jobs.run_analysis(*jobs._ai_q.get())

    auto()
    assert calls == [t1] and (_rd(t1) / "labels.nii.gz").exists()
    auto()
    assert calls == [t1]  # nothing changed: labels kept, not re-segmented
    assert (_rd(t1) / "labels.nii.gz").exists()
    # the DICOM changed: stamp differs, so it runs again
    import os, pathlib
    p = next(pathlib.Path(db.one("SELECT path FROM series WHERE series_uid=?", (t1,))["path"]).glob("*.dcm"))
    os.utime(p, ns=(p.stat().st_atime_ns, p.stat().st_mtime_ns + 5_000_000_000))
    auto()
    assert calls == [t1, t1]
    # a refusal marker also forces a re-run
    volume3d.labels_failed_path(t1).write_text("{}")
    auto()
    assert calls == [t1, t1, t1]
    # explicit POST /segment always re-runs even when current
    jobs.enqueue_analysis(STUDY, [t1], ("totalseg_mr",))
    jobs.run_analysis(*jobs._ai_q.get())
    assert calls == [t1, t1, t1, t1]
    jobs.enqueue_analysis(STUDY, [t1], ("totalseg_mr",))
    jobs.run_analysis(*jobs._ai_q.get())
    assert len(calls) == 5


def test_auto_enqueue_claims_pick_and_analyze_respects_it(mv, fake_totalseg, client):
    _drain()
    t1 = _write_head(mv, "T1", "SAG T1 3D", thick="1.0", number=1)
    jid = jobs.enqueue_analysis(STUDY, None, ("totalseg_mr",))
    assert jobs.segment_pending(t1) == jid
    assert client.post(f"/api/series/{t1}/segment").status_code == 409
    r = client.post("/api/analyze", json={"study_uid": STUDY, "series_uids": [t1],
                                          "steps": ["totalseg_mr"]})
    assert r.status_code == 409
    jobs.run_analysis(*jobs._ai_q.get())
    assert jobs.segment_pending(t1) is None
    r = client.post("/api/analyze", json={"study_uid": STUDY, "series_uids": [t1],
                                          "steps": ["totalseg_mr"]})
    assert r.status_code == 200
    _drain()
