"""Brain detail (FreeSurfer SynthSeg) through the local HTTP service.

The REAL service (docker/synthseg/server.py) runs in a thread with a fake mri_synthseg
(fake_synthseg.py) that writes labels at 1 mm on its own axis-aligned grid in the input's
physical space. The input is test_mr_seg's SAGITTAL head, so the label map only lands where
the structures were placed if MedVault resamples in physical space onto volume.nii.gz.
"""
import importlib.util
import json
import os
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
import SimpleITK as sitk

from conftest import write_series
from fake_synthseg import STRUCTURES, label_at
from medvault import config, db, imaging, jobs, synthseg, volume3d
from medvault import app as medapp
from test_mr_seg import STUDY, _rd, _write_head, _write_plain
from test_volume3d import _write_ct, fake_totalseg  # noqa: F401  (fixture)
from people import api_client

ROOT = Path(__file__).resolve().parent.parent
FAKE = Path(__file__).with_name("fake_synthseg.py")


def _load_server():
    spec = importlib.util.spec_from_file_location("medvault_synthseg_server",
                                                  ROOT / "docker" / "synthseg" / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def service(mv, monkeypatch):
    """The real server.py on a free localhost port, mri_synthseg replaced by the fake."""
    srv_mod = _load_server()
    if os.name == "nt":
        cmd = mv / "fake_synthseg.cmd"
        cmd.write_text(f'@"{sys.executable}" "{FAKE}" %*\r\n')
    else:
        cmd = mv / "fake_synthseg.sh"
        cmd.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
        cmd.chmod(0o755)
    monkeypatch.setattr(srv_mod, "CMD", str(cmd))
    monkeypatch.setattr(srv_mod, "THREADS", 3)
    log = mv / "fake_synthseg.log"
    monkeypatch.setenv("FAKE_SYNTHSEG_LOG", str(log))
    calls = []
    real = srv_mod.run_job
    monkeypatch.setattr(srv_mod, "run_job", lambda *a, **k: calls.append(1) or real(*a, **k))
    httpd = srv_mod.ThreadingHTTPServer(("127.0.0.1", 0), srv_mod.Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    monkeypatch.setattr(config, "SYNTHSEG_URL", f"http://127.0.0.1:{httpd.server_address[1]}")
    synthseg.reset_cache()
    httpd.mod, httpd.calls, httpd.log = srv_mod, calls, log
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    synthseg.reset_cache()


@pytest.fixture
def down(mv, monkeypatch):
    monkeypatch.setattr(config, "SYNTHSEG_URL", "http://127.0.0.1:9")  # nothing listens
    synthseg.reset_cache()
    yield
    synthseg.reset_cache()


@pytest.fixture
def client(mv):
    return api_client()


@pytest.fixture(autouse=True)
def _clean():
    jobs._mr_pending.clear()
    jobs._ss_pending.clear()
    yield
    while not jobs._ai_q.empty():
        jobs._ai_q.get()
    jobs._mr_pending.clear()
    jobs._ss_pending.clear()


@pytest.fixture
def mapped(service, mv):
    uid = _write_head(mv, thick="1.0")
    assert synthseg.segment_series(uid, profile_id=1) is True
    return uid


def _drain():
    while not jobs._ai_q.empty():
        jobs.run_analysis(*jobs._ai_q.get())


# ---------------------------------------------------------------------------
# names / lobes
# ---------------------------------------------------------------------------

def test_lobe_grouping_table():
    assert len(synthseg.DK_LOBE) == 34 and 4 not in synthseg.DK_LOBE
    lut = synthseg.LUT
    L = lambda lobe: synthseg.lobe_id("left", lobe)  # noqa: E731
    R = lambda lobe: synthseg.lobe_id("right", lobe)  # noqa: E731
    assert lut[1028] == L("frontal") == 101 and lut[2028] == R("frontal") == 201
    assert lut[1024] == L("frontal")      # precentral
    assert lut[1022] == L("parietal")     # postcentral
    assert lut[1025] == L("parietal")     # precuneus
    assert lut[2030] == R("temporal") and lut[1016] == L("temporal")  # parahippocampal
    assert lut[1011] == L("occipital") and lut[2021] == R("occipital")  # pericalcarine
    assert lut[1002] == L("cingulate") and lut[2023] == R("cingulate")
    assert lut[1035] == L("insula") and lut[2035] == R("insula")
    assert lut[1004] == 3 and lut[2004] == 42  # not a DK parcel: plain cortex of that side
    for fs in (4, 43, 14, 15, 10, 49, 11, 12, 17, 18, 16, 8, 47, 24):
        assert lut[fs] == fs
    names = {i: n for i, (n, _, _) in synthseg.LABELS.items()}
    assert names[4] == "Left lateral ventricle" and names[43] == "Right lateral ventricle"
    assert names[14] == "3rd ventricle" and names[15] == "4th ventricle"
    assert names[10] == "Left thalamus" and names[49] == "Right thalamus"
    assert names[16] == "Brainstem" and names[17] == "Left hippocampus"
    assert names[54] == "Right amygdala" and names[11] == "Left caudate" and names[51] == "Right putamen"
    assert names[101] == "Left frontal lobe" and names[206] == "Right insula"
    assert synthseg.LABELS[4][1] == synthseg.LABELS[14][1] == "fluid space (CSF)"
    assert max(synthseg.LABELS) < 256  # fits the uint8 label map
    got = synthseg.remap(np.array([0, 4, 1028, 2030, 9999, 77]))
    assert got.tolist() == [0, 4, 101, 203, 0, 0]


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------

def test_labels_on_served_volume_grid(mapped, service):
    uid = mapped
    rd = _rd(uid)
    vol = sitk.ReadImage(str(rd / "volume.nii.gz"))
    lab = sitk.ReadImage(str(synthseg.labels_path(uid)))
    assert lab.GetSize() == vol.GetSize()
    assert lab.GetOrigin() == pytest.approx(vol.GetOrigin(), abs=1e-6)
    assert lab.GetSpacing() == pytest.approx(vol.GetSpacing(), abs=1e-6)
    assert lab.GetDirection() == pytest.approx(vol.GetDirection(), abs=1e-9)
    assert lab.GetPixelID() == sitk.sitkUInt8
    assert volume3d._same_grid(volume3d._info(synthseg.labels_path(uid)), volume3d._info(rd / "volume.nii.gz"))
    # voxel for voxel: each volume voxel holds the label of its own physical position
    arr = sitk.GetArrayFromImage(lab)
    idx = np.argwhere(np.ones(arr.shape, bool))[:, ::-1]  # (i, j, k) = sitk index order
    pts = np.array([vol.TransformIndexToPhysicalPoint([int(v) for v in p]) for p in idx])
    def want(grow):
        return synthseg.remap(label_at(pts[:, 0], pts[:, 1], pts[:, 2], grow=grow)).reshape(arr.shape)

    # nearest neighbour from a 1 mm map: only voxels within ~1 mm of a boundary may differ
    inner, outer = want(-1.0), want(1.0)
    assert (inner > 0).sum() > 100
    assert np.array_equal(arr[inner > 0], inner[inner > 0])  # well inside: exactly right
    assert not arr[outer == 0].any()                           # well outside: nothing
    assert set(np.unique(arr)) == set(np.unique(want(0.0))) | {0}
    # the service was asked for CPU, parc, robust, its default thread count
    args = [json.loads(line) for line in service.log.read_text().splitlines()]
    assert args == [{"threads": 3, "cpu": True, "parc": True, "robust": True}]


def test_ventricle_lands_at_known_position_ras(mapped):
    """Read the map like NiiVue (affine only, RAS+) and find the ventricles where they were put."""
    nib = pytest.importorskip("nibabel")
    from nibabel.affines import apply_affine
    uid = mapped
    lab = nib.load(str(synthseg.labels_path(uid)))
    vol = nib.load(str(_rd(uid) / "volume.nii.gz"))
    assert np.allclose(lab.affine, vol.affine, atol=1e-4)
    data = np.asarray(lab.dataobj)

    def ras(i):
        return apply_affine(lab.affine, np.argwhere(data == i).mean(0))

    for fs_id in (4, 43, 10, 49):
        lps = np.array(STRUCTURES[fs_id][0])
        assert ras(fs_id) == pytest.approx(lps * [-1, -1, 1], abs=1.5), fs_id
    assert ras(4)[0] < 0 < ras(43)[0]  # RAS: left ventricle at -x (patient left), right at +x
    assert ras(101)[1] > ras(104)[1]   # frontal lobe anterior (+y RAS) of the occipital
    names = json.loads(synthseg.labels_json_path(uid).read_text())
    assert names["4"] == "Left lateral ventricle" and names["43"] == "Right lateral ventricle"
    assert {names[k] for k in ("101", "104", "201", "203")} == {
        "Left frontal lobe", "Left occipital lobe", "Right frontal lobe", "Right temporal lobe"}
    assert not any(int(k) >= 1000 for k in names)  # parcels grouped into lobes


def test_volumes_and_finding(mapped):
    uid = mapped
    v = json.loads(synthseg.volumes_path(uid).read_text())
    by = {s["name"]: s for s in v["structures"]}
    lobes = {s["name"]: s for s in v["lobes"]}
    # measured on SynthSeg's own 1 mm map: the vol.csv voxel counts are mm3
    assert by["Left lateral ventricle"]["volume_ml"] == pytest.approx(v["csv"]["label 4"] / 1000, abs=0.01)
    assert by["Left lateral ventricle"]["group"] == "fluid space (CSF)"
    frontal = (v["csv"]["label 1028"] + v["csv"]["label 1003"]) / 1000
    assert lobes["Left frontal lobe"]["volume_ml"] == pytest.approx(frontal, abs=0.01)
    assert set(lobes) == {"Left frontal lobe", "Left occipital lobe", "Right frontal lobe",
                          "Right temporal lobe"}
    f = db.one("SELECT content FROM findings WHERE series_uid=? AND kind='synthseg'", (uid,))
    r = json.loads(f["content"])
    assert r["source"] == "SynthSeg (FreeSurfer 8.2)"
    assert {s["name"] for s in r["structures"]} == set(by)
    assert {s["name"] for s in r["lobes"]} == set(lobes)
    assert all(set(s) >= {"name", "volume_ml"} for s in r["structures"] + r["lobes"])
    # nothing from TotalSegmentator / the 2D overlay was touched
    assert not (_rd(uid) / "labels.nii.gz").exists() and not (_rd(uid) / "overlay.npz").exists()


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------

def test_routes_flags_and_headers(service, mv, client):
    uid = _write_head(mv, thick="1.0")
    s = client.get(f"/api/series/{uid}").json()
    assert s["has_brain_detail"] is False and s["can_brain_detail"] is True
    assert s["brain_detail_eligible"] is True
    assert s["brain_detail_job"] is None
    for name in ("synthseg-labels.nii.gz", "synthseg-labels.json", "synthseg-labels-colors.json",
                 "synthseg-volumes.json"):
        r = client.get(f"/api/series/{uid}/{name}")
        assert r.status_code == 404 and "error" in r.json()
    assert synthseg.segment_series(uid, profile_id=1)
    s = client.get(f"/api/series/{uid}").json()
    assert s["has_brain_detail"] is True and s["can_brain_detail"] is False
    assert s["brain_detail_eligible"] is False  # done: nothing to offer
    assert [f for f in s["findings"] if f["kind"] == "synthseg"][0]["content"]["lobes"]
    r = client.get(f"/api/series/{uid}/synthseg-labels.nii.gz")
    assert r.status_code == 200 and r.content[:2] == b"\x1f\x8b"
    assert r.headers["content-type"] == "application/octet-stream"
    assert "content-encoding" not in r.headers
    assert r.headers["cache-control"] == "private, no-cache" and r.headers["etag"]
    assert r.content == synthseg.labels_path(uid).read_bytes()
    names = client.get(f"/api/series/{uid}/synthseg-labels.json").json()
    assert names["4"] == "Left lateral ventricle"
    cols = client.get(f"/api/series/{uid}/synthseg-labels-colors.json").json()
    assert set(cols) == set(names) and cols["4"] == [120, 18, 134]  # FreeSurfer LUT colour
    vols = client.get(f"/api/series/{uid}/synthseg-volumes.json")
    assert vols.headers["cache-control"] == "no-store" and vols.json()["lobes"]
    # a changed volume makes the map stale: not served, can be run again
    vj = _rd(uid) / "volume.json"
    vj.write_text(json.dumps([1, 2]))
    assert client.get(f"/api/series/{uid}/synthseg-labels.json").status_code == 404
    assert client.get(f"/api/series/{uid}").json()["has_brain_detail"] is False


def test_brain_detail_post_job_and_409(service, mv, client):
    _drain()
    uid = _write_head(mv, thick="1.0")
    assert client.post("/api/series/nope/brain-detail").status_code == 404
    r = client.post(f"/api/series/{uid}/brain-detail")
    assert r.status_code == 200, r.text
    jid = r.json()["job"]
    assert client.get(f"/api/series/{uid}").json()["brain_detail_job"] == jid
    r2 = client.post(f"/api/series/{uid}/brain-detail")
    assert r2.status_code == 409 and "already" in r2.json()["detail"]
    item = jobs._ai_q.get()
    assert item[1:] == (STUDY, [uid], ("synthseg",))
    jobs.run_analysis(*item)
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    assert job["status"] == "done", job["message"]
    assert jobs.brain_detail_pending(uid) is None
    assert synthseg.labels_current(uid)
    assert client.post(f"/api/series/{uid}/brain-detail").status_code == 200  # re-run allowed
    _drain()
    assert len(service.calls) == 2


def test_503_when_service_down(down, mv, client):
    uid = _write_head(mv, thick="1.0")
    assert synthseg.available() is False
    s = client.get(f"/api/series/{uid}").json()
    # the 3D view still offers the button, so the patient learns how to start the service
    assert s["can_brain_detail"] is False and s["brain_detail_eligible"] is True
    r = client.post(f"/api/series/{uid}/brain-detail")
    assert r.status_code == 503 and r.json()["detail"] == "Start the SynthSeg service: docker compose up -d synthseg"
    assert jobs._ai_q.empty()
    with pytest.raises(synthseg.SynthSegError, match="docker compose up -d synthseg"):
        synthseg.segment_series(uid, profile_id=1)
    assert jobs.SYNTHSEG_STEP not in jobs.default_steps()
    assert jobs.default_steps() == jobs.DEFAULT_STEPS


def test_not_eligible_400(service, mv, client):
    ct = _write_ct(mv)
    spine = write_series(mv, study_uid="SPINE", series_uid="LSP", study_date="20260101",
                         study_desc="MR LUMBAR SPINE", series_desc="SAG T2",
                         volume=np.full((24, 32, 32), 500.0), spacing=(3.0, 1.0, 1.0))
    short = _write_plain(mv, "SHORT", "AX T2", 12, 4.0)
    for bad, why in ((ct, "brain MRI"), (spine, "brain/head"), (short, "20 slices")):
        r = client.post(f"/api/series/{bad}/brain-detail")
        assert r.status_code == 400 and why in r.json()["detail"], r.json()
        assert synthseg.segment_series(bad, profile_id=1) is False
        s = client.get(f"/api/series/{bad}").json()
        assert s["can_brain_detail"] is False and s["brain_detail_eligible"] is False
    assert service.calls == [] and jobs._ai_q.empty()


def test_diffusion_and_derived_series_refused(service, mv, client):
    """ADC / DWI / SWI / b0 are not structural scans: 400 with a plain reason, no button."""
    for uid, desc in (("ADC", "dADC"), ("DWI", "B1000"), ("SWI", "SWI"), ("B0", "B0.")):
        _write_plain(mv, uid, desc, 24, 4.0)
        r = client.post(f"/api/series/{uid}/brain-detail")
        assert r.status_code == 400 and "structural scan" in r.json()["detail"], (desc, r.json())
        s = client.get(f"/api/series/{uid}").json()
        assert s["brain_detail_eligible"] is False and s["can_brain_detail"] is False
        assert synthseg.segment_series(uid, profile_id=1) is False
    t2 = _write_plain(mv, "T2AX", "AX T2", 24, 4.0)
    assert synthseg.why_not(db.one("SELECT * FROM series WHERE series_uid=?", (t2,))) is None
    assert service.calls == [] and jobs._ai_q.empty()


def test_non_brain_mr_excluded_but_total_mr_brain_counts(service, mv):
    _drain()
    spine = write_series(mv, study_uid="SPINE", series_uid="LSP", study_date="20260101",
                         study_desc="MR CERVICAL SPINE", series_desc="SAG T1 3D",
                         volume=np.full((24, 32, 32), 500.0), spacing=(1.0, 1.0, 1.0))
    jid = jobs.enqueue_analysis("SPINE", None, ("synthseg",))  # auto-pick of a spine study
    jobs.run_analysis(*jobs._ai_q.get())
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "done"
    assert service.calls == [] and not synthseg.has_labels(spine)
    # TotalSegmentator's total_mr found a brain in it: now it is a brain study
    volume3d.labels_json_path(spine).parent.mkdir(parents=True, exist_ok=True)
    volume3d.labels_json_path(spine).write_text(json.dumps({"1": "brain", "2": "spinal_cord"}))
    assert synthseg.is_brain(db.one("SELECT * FROM series WHERE series_uid=?", (spine,)))


def test_auto_path_runs_pick_and_skips_when_current(service, mv):
    _drain()
    t1 = _write_head(mv, "T1", "SAG T1 3D", thick="1.0", number=1)
    other = _write_head(mv, "T2", "SAG T2", number=2)

    def auto():
        jobs.enqueue_analysis(STUDY, None, ("synthseg",))
        jid = jobs._ai_q.queue[-1][0]
        jobs.run_analysis(*jobs._ai_q.get())
        assert db.one("SELECT * FROM jobs WHERE id=?", (jid,))["status"] == "done"

    auto()
    assert len(service.calls) == 1 and synthseg.has_labels(t1) and not synthseg.has_labels(other)
    auto()
    assert len(service.calls) == 1  # unchanged: kept, not re-run
    p = next(Path(db.one("SELECT path FROM series WHERE series_uid=?", (t1,))["path"]).glob("*.dcm"))
    os.utime(p, ns=(p.stat().st_atime_ns, p.stat().st_mtime_ns + 5_000_000_000))
    auto()
    assert len(service.calls) == 2  # the DICOM changed: run again
    assert jobs._ss_pending == {}


def test_default_steps_add_synthseg_only_when_up(service, mv, monkeypatch):
    assert jobs.default_steps() == jobs.DEFAULT_STEPS + ("synthseg",)
    assert "synthseg" not in jobs.DEFAULT_STEPS  # the constant itself is unchanged
    # the full pipeline (DEFAULT_STEPS) picks up the synthseg step at run time
    seen = []
    monkeypatch.setattr(synthseg, "segment_series", lambda uid, progress=None, **k: seen.append(uid))
    for name in ("totalseg_series", "totalseg_mr_series", "vision_series", "summarize_study"):
        monkeypatch.setattr(jobs.analysis, name, lambda *a, **k: None)
    t1 = _write_head(mv, "T1", "SAG T1 3D", thick="1.0", number=1)
    jobs.run_analysis(db.new_job("analyze", "x", profile_id=1), STUDY, None, jobs.DEFAULT_STEPS)
    assert seen == [t1]


def test_service_protocol_errors(service):
    import urllib.error
    import urllib.request
    base = config.SYNTHSEG_URL
    h = json.loads(urllib.request.urlopen(base + "/health", timeout=2).read())
    assert h["ok"] is True and h["threads"] == 3 and h["busy"] is False and "version" in h
    for body, q in ((b"", ""), (b"not gzip", ""), (b"\x1f\x8b" + b"0" * 10, "threads=0")):
        req = urllib.request.Request(base + "/segment?" + q, data=body, method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 400 and "error" in json.loads(e.value.read())
    # one job at a time: busy -> 409
    assert service.mod._job.acquire(blocking=False)
    try:
        req = urllib.request.Request(base + "/segment", data=b"\x1f\x8b" + b"0" * 10, method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 409
        assert json.loads(urllib.request.urlopen(base + "/health", timeout=2).read())["busy"] is True
    finally:
        service.mod._job.release()
    # mri_synthseg failing -> 500 with its log, and the temp folder is gone
    import tempfile
    before = set(Path(tempfile.gettempdir()).glob("synthseg-*"))
    req = urllib.request.Request(base + "/segment", data=b"\x1f\x8b" + b"0" * 10, method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=60)
    assert e.value.code == 500 and "failed" in json.loads(e.value.read())["error"]
    assert set(Path(tempfile.gettempdir()).glob("synthseg-*")) == before


def test_status_reports_synthseg(service, client):
    assert client.get("/api/status").json()["synthseg"] is True


# ---------------------------------------------------------------------------
# timeout / shutdown: the whole mri_synthseg process tree is killed
# ---------------------------------------------------------------------------

def test_timeout_kills_process_group_unit(monkeypatch, tmp_path):
    """Runs everywhere: Popen is faked, so this checks the calls the Linux container makes -
    a new session for mri_synthseg, killpg(SIGKILL) on timeout, wait, 504, lock + temp freed."""
    import subprocess
    srv = _load_server()
    made, killed = [], []

    class FakePopen:
        pid = 4242

        def __init__(self, args, **kw):
            made.append(kw)
            self.waits = 0
            self.done = False

        def poll(self):
            return 0 if self.done else None

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise subprocess.TimeoutExpired("mri_synthseg", timeout)
            self.done = True
            return -9

    monkeypatch.setattr(srv.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(srv.os, "killpg", lambda pid, sig: killed.append((pid, sig)), raising=False)
    monkeypatch.setattr(srv, "_cmd_path", lambda: "mri_synthseg")
    monkeypatch.setattr(srv, "TIMEOUT", 1)
    work = tmp_path / "work"

    def mkdtemp(prefix):
        work.mkdir()
        return str(work)

    monkeypatch.setattr(srv.tempfile, "mkdtemp", mkdtemp)
    status, _, body = srv.run_job(b"\x1f\x8b", 2)
    assert status == 504 and "stopped" in json.loads(body)["error"]
    assert made and made[0]["start_new_session"] is True
    assert killed == [(4242, getattr(srv.signal, "SIGKILL", 9))]
    assert not work.exists()  # temp folder removed
    assert srv._current is None and not srv._job.locked()
    # server stop (SIGTERM handler) kills a running tree too
    killed.clear()
    p = FakePopen([])
    srv._current = p
    srv.shutdown_jobs(wait=0.1)
    assert killed == [(4242, getattr(srv.signal, "SIGKILL", 9))]
    srv._current = None


@pytest.mark.skipif(os.name == "nt", reason="process groups: the service runs on Linux")
def test_timeout_kills_child_processes_posix(tmp_path, monkeypatch):
    import time
    import urllib.error
    import urllib.request
    srv = _load_server()
    pidfile = tmp_path / "child.pid"
    script = tmp_path / "slow_synthseg.sh"
    script.write_text(f"#!/bin/sh\nsleep 300 &\necho $! > {pidfile}\nsleep 300\n")
    script.chmod(0o755)
    monkeypatch.setattr(srv, "CMD", str(script))
    monkeypatch.setattr(srv, "TIMEOUT", 1)
    httpd = srv.ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/segment",
                                     data=b"\x1f\x8b" + b"0" * 10, method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=60)
        assert e.value.code == 504
        pid = int(pidfile.read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            pytest.fail(f"child process {pid} of mri_synthseg survived the timeout")
        assert not srv._job.locked()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_auto_enqueue_claims_pick(service, mv, client, monkeypatch):
    _drain()
    t1 = _write_head(mv, "T1", "SAG T1 3D", thick="1.0", number=1)
    jid = jobs.enqueue_analysis(STUDY, None, ("synthseg",))
    assert jobs.brain_detail_pending(t1) == jid
    assert client.post(f"/api/series/{t1}/brain-detail").status_code == 409
    jobs.run_analysis(*jobs._ai_q.get())
    assert jobs.brain_detail_pending(t1) is None
    # the full pipeline claims it too while the service is up (the other steps stubbed out)
    for name in ("totalseg_series", "totalseg_mr_series", "vision_series", "summarize_study"):
        monkeypatch.setattr(jobs.analysis, name, lambda *a, **k: None)
    jid = jobs.enqueue_analysis(STUDY)
    assert jobs.brain_detail_pending(t1) == jid
    jobs.run_analysis(*jobs._ai_q.get())
    assert jobs._ss_pending == {}
