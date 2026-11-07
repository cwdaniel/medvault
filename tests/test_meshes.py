"""Smooth per-structure meshes for the fly view (medvault/meshes.py).

Label maps are written with nibabel and an explicit RAS affine, so the expected DICOM LPS
position of every shape is known independently of SimpleITK: LPS = RAS * (-1, -1, 1).
"""
import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from medvault import app as medapp
from medvault import jobs, meshes, synthseg, volume3d
from test_synthseg import mapped, service  # noqa: F401  (fixtures)
from test_volume3d import _expected_centroid, _rd, analysed_ct, fake_totalseg  # noqa: F401

nib = pytest.importorskip("nibabel")

UID = "MESH1"
RAS_TO_LPS = np.array([-1.0, -1.0, 1.0])


@pytest.fixture
def client(mv):
    return TestClient(medapp.app)


@pytest.fixture(autouse=True)
def _clean_jobs():
    jobs._mesh_pending.clear()
    meshes._failed.clear()
    yield
    while not jobs._mesh_q.empty():
        jobs._mesh_q.get()
    jobs._mesh_pending.clear()
    meshes._failed.clear()


def _write_labels(arr, affine, names, uid=UID):
    """labels.nii.gz (array in i, j, k order) + labels.json in the series' 3D cache dir."""
    d = volume3d._dir(uid)
    d.mkdir(parents=True, exist_ok=True)
    img = nib.Nifti1Image(np.asarray(arr, np.uint8), affine)
    img.set_qform(affine, 1)
    img.set_sform(affine, 1)
    nib.save(img, str(volume3d.labels_path(uid)))
    volume3d.labels_json_path(uid).write_text(json.dumps(names))


def _ball(shape, spacing, centre_idx, r_mm, value=1, out=None):
    """Voxels whose centre is within r_mm of centre_idx (index units) on a grid of spacing."""
    ii, jj, kk = np.meshgrid(*[np.arange(n) for n in shape], indexing="ij")
    d2 = sum(((g - c) * s) ** 2 for g, c, s in zip((ii, jj, kk), centre_idx, spacing))
    out = np.zeros(shape, np.uint8) if out is None else out
    out[d2 <= r_mm ** 2] = value
    return out


def _signed_volume(v, f):
    v = v.astype(np.float64)
    return np.einsum("ij,ij->i", v[f[:, 0]], np.cross(v[f[:, 1]], v[f[:, 2]])).sum() / 6.0


# rows: RAS axis of each voxel axis (i -> -S... a permuted, mirrored, shifted grid)
OBLIQUE = np.array([[0.0, 0.0, -1.0, 100.0],
                    [-1.0, 0.0, 0.0, 50.0],
                    [0.0, 1.0, 0.0, -20.0],
                    [0.0, 0.0, 0.0, 1.0]])


MIRRORED = np.diag([-1.0, 1.0, 1.0, 1.0])  # det < 0


@pytest.mark.parametrize("aff", [OBLIQUE, MIRRORED], ids=["oblique", "mirrored"])
def test_mesh_sphere_shape(mv, aff):
    arr = _ball((40, 40, 40), (1, 1, 1), (20, 20, 20), 10)
    _write_labels(arr, aff, {"1": "ball"})
    meshes.build(UID, "body")
    v, f = meshes.load(UID, "body")[1]
    centre_lps = (aff @ [20, 20, 20, 1])[:3] * RAS_TO_LPS
    r = np.linalg.norm(v - centre_lps, axis=1)
    assert r.min() > 9.0 and r.max() < 11.0
    assert v.mean(0) == pytest.approx(centre_lps, abs=0.3)
    # outward winding (positive signed volume) and Taubin keeps the size: no shrinkage
    vol = _signed_volume(v - centre_lps, f.astype(np.int64))
    assert vol == pytest.approx(4 / 3 * np.pi * 10 ** 3, rel=0.08)
    # every face normal points away from the centre (not just the total)
    vv = v.astype(np.float64) - centre_lps
    ff = f.astype(np.int64)
    n = np.cross(vv[ff[:, 1]] - vv[ff[:, 0]], vv[ff[:, 2]] - vv[ff[:, 0]])
    assert (np.einsum("ij,ij->i", n, vv[ff].mean(1)) > 0).mean() > 0.99


def test_mesh_lps_not_ras(mv):
    """A ball on the patient's RIGHT, ANTERIOR, SUPERIOR (RAS +x, +y, +z) must come out at
    LPS -x, -y, +z."""
    aff = np.diag([1.0, 1.0, 1.0, 1.0])
    aff[:3, 3] = [10.0, 20.0, 30.0]
    _write_labels(_ball((30, 30, 30), (1, 1, 1), (15, 15, 15), 6), aff, {"1": "ball"})
    meshes.build(UID, "body")
    v, _ = meshes.load(UID, "body")[1]
    assert v.mean(0) == pytest.approx([-25.0, -35.0, 45.0], abs=0.3)


def test_mesh_extent_anisotropic(mv):
    sp = (0.5, 0.5, 5.0)
    aff = np.diag([*sp, 1.0])
    arr = _ball((60, 60, 7), sp, (30, 30, 3), 10)
    _write_labels(arr, aff, {"1": "ball"})
    meshes.build(UID, "body")
    v, _ = meshes.load(UID, "body")[1]
    ext = v.max(0) - v.min(0)
    assert ext[2] == pytest.approx(20.0, abs=5.0)
    assert ext[0] == pytest.approx(20.0, abs=1.5) and ext[1] == pytest.approx(20.0, abs=1.5)
    assert v.mean(0)[2] == pytest.approx(15.0, abs=0.5)


def test_mesh_budget(mv):
    arr = _ball((130, 130, 130), (1, 1, 1), (65, 65, 65), 60)
    _write_labels(arr, np.eye(4), {"1": "big"})
    meshes.build(UID, "body")
    lab = json.loads(meshes.index_path(UID, "body").read_text())["labels"][0]
    assert 10_000 < lab["i_count"] / 3 <= meshes.MAX_TRIS_LABEL
    v, f = meshes.load(UID, "body")[1]
    assert int(f.max()) < len(v)
    r = np.linalg.norm(v - 65.0 * RAS_TO_LPS, axis=1)
    assert r.min() > 56 and r.max() < 63  # decimated, still a sphere


def test_mesh_total_budget_and_tiny_labels(mv, monkeypatch):
    monkeypatch.setattr(meshes, "MAX_TRIS_TOTAL", 3000)
    arr = _ball((80, 80, 80), (1, 1, 1), (20, 40, 40), 15, 1)
    _ball((80, 80, 80), (1, 1, 1), (58, 40, 40), 15, 2, out=arr)
    arr[2:4, 2:4, 2:4] = 3  # 8 voxels: below MIN_VOXELS
    _write_labels(arr, np.eye(4), {"1": "a", "2": "b", "3": "speck"})
    meshes.build(UID, "body")
    idx = json.loads(meshes.index_path(UID, "body").read_text())
    assert [lab["id"] for lab in idx["labels"]] == [1, 2]
    assert idx["triangles"] == sum(lab["i_count"] // 3 for lab in idx["labels"]) <= 3000


def test_mesh_cache_invalidated(mv, monkeypatch):
    _write_labels(_ball((40, 40, 40), (1, 1, 1), (20, 20, 20), 8), np.eye(4), {"1": "ball"})
    meshes.build(UID, "body")
    calls = []
    real = meshes._build
    monkeypatch.setattr(meshes, "_build", lambda *a: calls.append(1) or real(*a))
    meshes.build(UID, "body")
    assert calls == []  # unchanged labels: cache reused
    _write_labels(_ball((40, 40, 40), (1, 1, 1), (20, 20, 20), 14), np.eye(4), {"1": "ball"})
    assert meshes.cached(UID, "body") is None
    meshes.build(UID, "body")
    assert calls == [1]
    v, _ = meshes.load(UID, "body")[1]
    assert np.linalg.norm(v - 20.0 * RAS_TO_LPS, axis=1).max() > 13


def test_mesh_routes_202_then_200(analysed_ct, client):
    uid = analysed_ct
    r = client.get(f"/api/series/{uid}/meshes/body.json")
    assert r.status_code == 202
    jid = r.json()["job_id"]
    assert client.get(f"/api/series/{uid}/meshes/body.json").json() == {"job_id": jid}  # one job
    assert client.get(f"/api/series/{uid}/meshes/body.bin").status_code == 404
    jobs.run_meshes(*jobs._mesh_q.get())
    assert jobs._mesh_q.empty() and jobs.meshes_pending(uid, "body") is None
    job = [j for j in client.get("/api/jobs").json() if j["id"] == jid][0]
    assert job["kind"] == "meshes" and job["status"] == "done"
    r = client.get(f"/api/series/{uid}/meshes/body.json")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    idx = r.json()
    assert idx["version"] == 1 and idx["map"] == "body" and idx["labels"]
    b = client.get(f"/api/series/{uid}/meshes/body.bin")
    assert b.status_code == 200 and b.headers["content-type"] == "application/octet-stream"
    assert len(b.content) == idx["bin_bytes"]
    assert client.get(f"/api/series/{uid}/meshes/lungs.json").status_code == 404
    assert client.get("/api/series/NOPE/meshes/body.json").status_code == 404
    # no brain map on this CT
    assert client.get(f"/api/series/{uid}/meshes/brain.json").status_code == 404


def test_mesh_failure_reported_not_requeued(mv, client, analysed_ct, monkeypatch):
    uid = analysed_ct
    monkeypatch.setattr(meshes, "_build", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    jid = client.get(f"/api/series/{uid}/meshes/body.json").json()["job_id"]
    jobs.run_meshes(*jobs._mesh_q.get())
    r = client.get(f"/api/series/{uid}/meshes/body.json")
    assert r.status_code == 500 and "boom" in r.json()["error"]
    assert jobs._mesh_q.empty()
    job = [j for j in client.get("/api/jobs").json() if j["id"] == jid][0]
    assert job["status"] == "error"


def test_mesh_index_names_colors(analysed_ct, client):
    uid = analysed_ct
    meshes.build(uid, "body")
    idx = client.get(f"/api/series/{uid}/meshes/body.json").json()
    names = client.get(f"/api/series/{uid}/labels.json").json()
    cols = client.get(f"/api/series/{uid}/labels-colors.json").json()
    import SimpleITK as sitk
    img = sitk.ReadImage(str(volume3d.labels_path(uid)))
    arr = sitk.GetArrayFromImage(img)
    voxel_ml = float(np.prod(img.GetSpacing())) / 1000
    assert {str(lab["id"]) for lab in idx["labels"]} == set(names)
    got = meshes.load(uid, "body")
    for lab in idx["labels"]:
        k = str(lab["id"])
        assert lab["name"] == names[k] and lab["color"] == cols[k]
        assert lab["volume_ml"] == pytest.approx((arr == lab["id"]).sum() * voxel_ml, rel=1e-3)
        # the organ surface sits where the organ was placed in LPS (real DICOM -> NIfTI chain)
        v, _ = got[lab["id"]]
        assert v.mean(0) == pytest.approx(_expected_centroid(names[k]), abs=5.0), names[k]


def test_brain_meshes_ventricles_in_lps(mapped, client):
    from fake_synthseg import STRUCTURES
    uid = mapped
    assert client.get(f"/api/series/{uid}/meshes/brain.json").status_code == 202
    jobs.run_meshes(*jobs._mesh_q.get())
    idx = client.get(f"/api/series/{uid}/meshes/brain.json").json()
    names = json.loads(synthseg.labels_json_path(uid).read_text())
    cols = synthseg.colors(names.keys())
    by = {lab["id"]: lab for lab in idx["labels"]}
    for lab in idx["labels"]:
        assert lab["name"] == names[str(lab["id"])] and lab["color"] == cols[str(lab["id"])]
    got = meshes.load(uid, "brain")
    for fs_id in (4, 43):
        assert by[fs_id]["name"].endswith("lateral ventricle")
        v, _ = got[fs_id]
        assert v.mean(0) == pytest.approx(STRUCTURES[fs_id][0], abs=1.5), fs_id


def test_voxel_counts_match_bincount_without_big_temporary():
    import tracemalloc
    from scipy import ndimage
    rng = np.random.default_rng(1)
    arr = np.zeros((120, 160, 160), np.uint8)
    for lid in (1, 2, 5, 9):
        c = rng.integers(20, 100, 3)
        arr[c[0] - 15:c[0] + 15, c[1] - 20:c[1] + 20, c[2] - 10:c[2] + 10] = lid
    arr[0, 0, :7] = 7  # a speck
    ids = [1, 2, 3, 5, 7, 9]  # 3 is named but absent
    boxes = ndimage.find_objects(arr, max_label=max(ids))
    tracemalloc.start()
    got = meshes.voxel_counts(arr, ids, boxes)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    old = np.bincount(arr.ravel(), minlength=10)
    assert got == {i: int(old[i]) for i in ids}
    assert peak < arr.nbytes  # the old bincount made an 8x int64 copy of the whole map


def test_mesh_names_json_change_invalidates(mv):
    _write_labels(_ball((40, 40, 40), (1, 1, 1), (20, 20, 20), 8), np.eye(4), {"1": "ball"})
    meshes.build(UID, "body")
    volume3d.labels_json_path(UID).write_text(json.dumps({"1": "renamed ball"}))
    assert meshes.cached(UID, "body") is None
    meshes.build(UID, "body")
    assert meshes.cached(UID, "body")["labels"][0]["name"] == "renamed ball"


def test_decimate_always_meets_budget():
    v = np.random.default_rng(0).normal(size=(3000, 3)) * 50
    f = np.random.default_rng(1).integers(0, 3000, (6000, 3))
    for budget in (1, 10, 500):
        nv, nf = meshes._decimate(v, f, budget)
        assert len(nf) <= budget and (len(nf) == 0 or int(nf.max()) < len(nv))


def test_mesh_bin_version_and_etag(analysed_ct, client):
    uid = analysed_ct
    meshes.build(uid, "body")
    idx = client.get(f"/api/series/{uid}/meshes/body.json").json()
    bid = idx["build_id"]
    r = client.get(f"/api/series/{uid}/meshes/body.bin?v={bid}")
    assert r.status_code == 200 and r.headers["etag"] == f'"{bid}"'
    import hashlib
    assert hashlib.sha1(r.content).hexdigest()[:16] == bid
    assert r.headers["cache-control"] == "private, no-cache"
    assert client.get(f"/api/series/{uid}/meshes/body.bin?v={bid}",
                      headers={"If-None-Match": f'"{bid}"'}).status_code == 304
    assert client.get(f"/api/series/{uid}/meshes/body.bin?v=stale").status_code == 409


def test_enqueue_meshes_race_one_job(analysed_ct, monkeypatch):
    import threading
    import time as _t
    from medvault import db
    real = db.new_job
    monkeypatch.setattr(db, "new_job", lambda *a, **k: (_t.sleep(0.2), real(*a, **k))[1])
    got = []
    ts = [threading.Thread(target=lambda: got.append(jobs.enqueue_meshes(analysed_ct, "body")))
          for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(set(got)) == 1 and got[0] and jobs._mesh_q.qsize() == 1
