"""Sharing the PC: CPU thread limits, Ollama keep-alive / unloading, and waiting for GPU room."""
import threading
import importlib.util
import subprocess
from pathlib import Path

import pytest
import requests

from medvault import analysis, config, db, gpu, jobs, ollama_client, synthseg


# --- CPU threads -----------------------------------------------------------------------------

@pytest.mark.parametrize("env,cpus,want", [(None, 32, 16), (None, 1, 1), (None, 3, 1), ("8", 32, 8),
                                           ("0", 32, 16), ("x", 32, 16), (" 12 ", 32, 12)])
def test_threads_default_half_the_cpus(env, cpus, want):
    assert config._threads(env, cpus) == want


def _load_synthseg_server():
    path = Path(__file__).resolve().parent.parent / "docker" / "synthseg" / "server.py"
    spec = importlib.util.spec_from_file_location("synthseg_server_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_synthseg_service_defaults_to_half_the_cpus(monkeypatch):
    srv = _load_synthseg_server()
    monkeypatch.delenv("SYNTHSEG_THREADS", raising=False)
    monkeypatch.setattr(srv.os, "cpu_count", lambda: 32)
    assert srv._default_threads() == 16
    monkeypatch.setenv("SYNTHSEG_THREADS", "6")
    assert srv._default_threads() == 6


# --- GPU room --------------------------------------------------------------------------------

def _smi(monkeypatch, outputs):
    """nvidia-smi answers: each call pops the next output (an Exception is raised)."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        out = outputs.pop(0) if len(outputs) > 1 else outputs[0]
        if isinstance(out, Exception):
            raise out
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(gpu.subprocess, "run", run)
    return calls


def test_free_mb_reads_the_first_gpu(monkeypatch):
    _smi(monkeypatch, ["24000\n31000\n"])
    assert gpu.free_mb() == 24000


@pytest.mark.parametrize("out", [FileNotFoundError("nvidia-smi"), "garbage\n", ""])
def test_free_mb_unknown_without_nvidia_smi(monkeypatch, out):
    _smi(monkeypatch, [out])
    assert gpu.free_mb() is None


def test_wait_returns_at_once_when_there_is_room(monkeypatch):
    _smi(monkeypatch, ["20000\n"])
    slept = []
    gpu.wait_for_room(6000, sleep=slept.append)
    assert slept == []


def test_wait_returns_at_once_when_the_gpu_is_unknown(monkeypatch):
    _smi(monkeypatch, [FileNotFoundError("nvidia-smi")])
    slept = []
    gpu.wait_for_room(6000, sleep=slept.append)
    assert slept == []


def test_wait_waits_until_another_program_frees_memory(monkeypatch):
    _smi(monkeypatch, ["2000\n", "3000\n", "9000\n"])
    slept, said = [], []
    gpu.wait_for_room(6000, progress=lambda f, m: said.append(m), sleep=slept.append)
    assert len(slept) == 2
    assert said and "Waiting for the GPU" in said[0] and "another program" in said[0]


def test_wait_gives_up_after_the_limit(monkeypatch):
    _smi(monkeypatch, ["1000\n"])
    clock = iter(range(0, 10_000, 5))
    with pytest.raises(gpu.GpuBusy, match="GPU"):
        gpu.wait_for_room(6000, sleep=lambda s: None, now=lambda: next(clock), limit_s=60)


# --- Ollama keep-alive and unloading ---------------------------------------------------------

class _Resp:
    status_code = 200

    def __init__(self, j=None):
        self._j = j or {"message": {"content": "ok"}}

    def json(self):
        return self._j

    def raise_for_status(self):
        pass


@pytest.fixture
def ollama_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(config, "OLLAMA_URLS", ["http://o:1"])
    ollama_client._reset_cache()
    ollama_client._used.clear()
    monkeypatch.setattr(gpu, "room_for_model", lambda model, progress=None: None)

    def post(url, json=None, timeout=None):
        calls.append((url, json))
        return _Resp()

    monkeypatch.setattr(requests, "post", post)
    return calls


def test_chat_sends_the_keep_alive(ollama_calls, monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_KEEP_ALIVE", "30s")
    ollama_client.chat("hi", model="m1")
    ollama_client.chat_tools([{"role": "user", "content": "x"}], [], "m2")
    bodies = [b for u, b in ollama_calls if u.endswith("/api/chat")]
    assert [b["keep_alive"] for b in bodies] == ["30s", "30s"]


def test_unload_releases_only_models_medvault_used(ollama_calls):
    ollama_client.chat("hi", model="m1")
    ollama_calls.clear()
    ollama_client.unload_ours()
    assert ollama_calls == [("http://o:1/api/generate", {"model": "m1", "keep_alive": 0})]
    ollama_calls.clear()
    ollama_client.unload_ours()                  # nothing of ours loaded any more
    assert ollama_calls == []


def test_unload_survives_ollama_being_down(monkeypatch):
    ollama_client._used.clear()
    ollama_client._used["m1"] = ollama_client.time.monotonic()

    def post(*a, **k):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "post", post)
    ollama_client.unload_ours()                  # no exception


# --- TotalSegmentator launch -----------------------------------------------------------------

def test_run_totalseg_limits_threads_unloads_and_waits(monkeypatch):
    order = []
    monkeypatch.setattr(config, "THREADS", 7)
    monkeypatch.setattr(config, "GPU_NEED_MB", 5000)
    monkeypatch.setattr(ollama_client, "unload_ours", lambda: order.append("unload"))
    monkeypatch.setattr(gpu, "wait_for_room", lambda need, progress=None: order.append(("wait", need)))
    seen = {}

    def run(cmd, **kw):
        order.append("run")
        seen["cmd"], seen["env"] = cmd, kw["env"]
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(gpu.subprocess, "run", run)
    gpu.run_totalseg(["-i", "a.nii.gz", "-o", "out"])
    assert order == ["unload", ("wait", 5000), "run"]
    assert seen["cmd"][0] == config.TOTALSEG_CMD
    # TotalSegmentator's own helper-process defaults (1 and 6) are only ever lowered, never raised
    assert seen["cmd"][-4:] == ["-nr", "1", "-ns", "6"]
    for k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "nnUNet_def_n_proc"):
        assert seen["env"][k] == "7"


# --- AI job order: all mapping first, then image reading ------------------------------------

def test_analysis_maps_every_series_before_reading_images(mv, monkeypatch):
    for uid, num in (("S1", 1), ("S2", 2)):
        db.upsert_study("ST", profile_id=1, patient_name="P", study_date="20260101", modalities="CT")
        db.upsert_series(uid, "ST", mv / uid, modality="CT", description=uid, series_number=num)
        db.set_series_count(uid, 10)
    order = []
    monkeypatch.setattr(analysis, "totalseg_series", lambda u, p=None, **k: order.append(("map", u)))
    monkeypatch.setattr(analysis, "vision_series", lambda u, p=None, **k: order.append(("read", u)))
    monkeypatch.setattr(ollama_client, "model_vram_mb", lambda m: 17000)
    monkeypatch.setattr(gpu, "wait_for_room", lambda need, progress=None: order.append(("wait", need)))
    jid = db.new_job("analyze", "ST", profile_id=1)
    jobs.run_analysis(jid, "ST", None, ("vision", "totalseg"))
    assert order == [("map", "S1"), ("map", "S2"), ("wait", 17000), ("read", "S1"), ("read", "S2")]
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "done"


def test_no_gpu_wait_before_reading_when_the_model_is_already_loaded(mv, monkeypatch):
    db.upsert_study("ST", profile_id=1, patient_name="P", study_date="20260101", modalities="CT")
    db.upsert_series("S1", "ST", mv / "S1", modality="CT", description="S1", series_number=1)
    db.set_series_count("S1", 10)
    waited = []
    monkeypatch.setattr(analysis, "vision_series", lambda u, p=None, **k: None)
    monkeypatch.setattr(ollama_client, "model_vram_mb", lambda m: 0)     # 0 = already in memory
    monkeypatch.setattr(gpu, "wait_for_room", lambda need, progress=None: waited.append(need))
    jobs.run_analysis(db.new_job("analyze", "ST", profile_id=1), "ST", None, ("vision",))
    assert waited == []


def test_model_vram_zero_when_already_loaded(monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_URLS", ["http://o:1"])
    ollama_client._reset_cache()

    def get(url, timeout=None):
        if url.endswith("/api/ps"):
            return _Resp({"models": [{"name": "medgemma:27b"}]})
        return _Resp({"models": [{"name": "medgemma:27b", "size": 17_400_000_000}]})

    monkeypatch.setattr(requests, "get", get)
    assert ollama_client.model_vram_mb("medgemma:27b") == 0


def test_model_vram_is_its_size_when_not_loaded(monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_URLS", ["http://o:1"])
    ollama_client._reset_cache()

    def get(url, timeout=None):
        if url.endswith("/api/ps"):
            return _Resp({"models": []})
        return _Resp({"models": [{"name": "medgemma:27b", "size": 17_400_000_000}]})

    monkeypatch.setattr(requests, "get", get)
    assert ollama_client.model_vram_mb("medgemma:27b") == 17400


def test_model_vram_zero_when_ollama_is_down(monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_URLS", ["http://o:1"])
    ollama_client._reset_cache()

    def get(url, timeout=None):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "get", get)
    assert ollama_client.model_vram_mb("medgemma:27b") == 0


def test_run_totalseg_lowers_helper_processes_on_small_settings(monkeypatch):
    monkeypatch.setattr(config, "THREADS", 2)
    monkeypatch.setattr(ollama_client, "unload_ours", lambda: None)
    monkeypatch.setattr(gpu, "wait_for_room", lambda need, progress=None: None)
    seen = {}
    monkeypatch.setattr(gpu.subprocess, "run",
                        lambda cmd, **kw: seen.setdefault("cmd", cmd) and subprocess.CompletedProcess(cmd, 0, "", ""))
    gpu.run_totalseg(["-i", "a"])
    assert seen["cmd"][-4:] == ["-nr", "1", "-ns", "2"]


# --- a busy GPU never costs the existing maps, and ends the job's GPU work quickly ------------

def _busy(*a, **k):
    raise gpu.GpuBusy("The GPU stayed busy")


@pytest.mark.parametrize("modality", ["CT", "MR"])
def test_busy_gpu_keeps_the_existing_map(mv, monkeypatch, modality):
    from conftest import phantom, write_series
    from medvault import volume3d
    write_series(mv, study_uid="SB", series_uid="UB", study_date="20260101", study_desc="X",
                 series_desc="AX", volume=phantom(shape=(24, 32, 32)), spacing=(2, 1, 1), modality=modality)
    seg = analysis._results_dir("UB") / "seg"
    seg.mkdir(parents=True, exist_ok=True)
    (seg / "liver.nii.gz").write_bytes(b"old map")
    cleared = []
    monkeypatch.setattr(analysis, "totalseg_available", lambda: True)
    monkeypatch.setattr(volume3d, "clear_labels", lambda uid: cleared.append(uid))
    monkeypatch.setattr(ollama_client, "unload_ours", lambda: None)
    monkeypatch.setattr(gpu, "wait_for_room", _busy)
    run = analysis.totalseg_series if modality == "CT" else analysis.totalseg_mr_series
    with pytest.raises(gpu.GpuBusy):
        run("UB", profile_id=1)
    assert (seg / "liver.nii.gz").read_bytes() == b"old map"
    assert cleared == []


def _two_ct_series(mv):
    for uid, num in (("S1", 1), ("S2", 2)):
        db.upsert_study("ST", profile_id=1, patient_name="P", study_date="20260101", modalities="CT")
        db.upsert_series(uid, "ST", mv / uid, modality="CT", description=uid, series_number=num)
        db.set_series_count(uid, 10)


def test_busy_gpu_ends_the_jobs_gpu_work_at_once(mv, monkeypatch):
    _two_ct_series(mv)
    calls = []

    def totalseg(uid, p=None, **k):
        calls.append(("map", uid))
        raise gpu.GpuBusy("The GPU stayed busy for 30 min")

    monkeypatch.setattr(analysis, "totalseg_series", totalseg)
    monkeypatch.setattr(analysis, "vision_series", lambda u, p=None, **k: calls.append(("read", u)))
    monkeypatch.setattr(analysis, "summarize_study", lambda *a, **k: calls.append("summary"))
    monkeypatch.setattr(gpu, "room_for_model", lambda m, progress=None: calls.append(("room", m)))
    jid = db.new_job("analyze", "ST", profile_id=1)
    jobs.run_analysis(jid, "ST", None, ("vision", "totalseg", "summary"))
    assert calls == [("map", "S1")]               # one 30-minute wait, not one per series
    job = db.one("SELECT status, message FROM jobs WHERE id=?", (jid,))
    assert job["status"] == "error" and "GPU" in job["message"]


def test_summary_waits_for_room_for_its_model(mv, monkeypatch):
    _two_ct_series(mv)
    order = []
    monkeypatch.setattr(config, "TEXT_MODEL", "text-model")
    monkeypatch.setattr(gpu, "room_for_model", lambda m, progress=None: order.append(("room", m)))
    monkeypatch.setattr(analysis, "summarize_study", lambda *a, **k: order.append("summary"))
    jobs.run_analysis(db.new_job("analyze", "ST", profile_id=1), "ST", None, ("summary",))
    assert order == [("room", "text-model"), "summary"]


def test_summary_skipped_when_its_model_wont_fit(mv, monkeypatch):
    _two_ct_series(mv)
    said = []
    monkeypatch.setattr(gpu, "room_for_model", _busy)
    monkeypatch.setattr(analysis, "summarize_study", lambda *a, **k: said.append("summary"))
    jid = db.new_job("analyze", "ST", profile_id=1)
    jobs.run_analysis(jid, "ST", None, ("summary",))
    assert said == []
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "error"


# --- every Ollama call waits for a running mapping step and for room -------------------------

class _RecLock:
    def __init__(self, order):
        self.order = order

    def __enter__(self):
        self.order.append("lock")

    def __exit__(self, *a):
        self.order.append("unlock")


def test_chat_waits_for_mapping_and_room_before_loading(ollama_calls, monkeypatch):
    order = []
    monkeypatch.setattr(gpu, "_lock", _RecLock(order))
    monkeypatch.setattr(gpu, "room_for_model", lambda m, progress=None: order.append(("room", m)))
    real_post = requests.post
    monkeypatch.setattr(requests, "post", lambda url, json=None, timeout=None: (order.append("post"),
                                                                                real_post(url, json, timeout))[1])
    ollama_client.chat("hi", model="m1")
    ollama_client.chat_tools([{"role": "user", "content": "x"}], [], "m2")
    assert order == ["lock", ("room", "m1"), "unlock", "post", "post"]       # the Assistant: somebody is waiting


# --- only unload what MedVault loaded recently ------------------------------------------------

@pytest.mark.parametrize("value,secs", [("30s", 30), ("5m", 300), ("1h", 3600), ("0", 0), ("45", 45),
                                        ("-1", float("inf")), ("1m30s", 90)])
def test_keep_alive_seconds(value, secs):
    assert ollama_client._keep_alive_s(value) == secs


def test_unload_skips_models_whose_keep_alive_ran_out(ollama_calls, monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_KEEP_ALIVE", "30s")
    clock = {"t": 1000.0}
    monkeypatch.setattr(ollama_client.time, "monotonic", lambda: clock["t"])
    ollama_client.chat("hi", model="old")
    clock["t"] += 120                              # long gone from Ollama by itself
    ollama_client.chat("hi", model="recent")
    clock["t"] += 10
    ollama_calls.clear()
    ollama_client.unload_ours()
    assert ollama_calls == [("http://o:1/api/generate", {"model": "recent", "keep_alive": 0})]


# --- the app process itself keeps to the thread limit -----------------------------------------

def test_process_thread_limits(monkeypatch):
    import SimpleITK as sitk
    before = sitk.ProcessObject.GetGlobalDefaultNumberOfThreads()
    monkeypatch.setattr(config, "THREADS", 3)
    for k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        monkeypatch.delenv(k, raising=False)
    try:
        gpu.limit_process_threads()
        assert sitk.ProcessObject.GetGlobalDefaultNumberOfThreads() == 3
        import os
        assert os.environ["OMP_NUM_THREADS"] == "3"
    finally:
        sitk.ProcessObject.SetGlobalDefaultNumberOfThreads(before)


def test_somebody_who_asks_does_not_wait_for_room(ollama_calls, monkeypatch):
    monkeypatch.setattr(gpu, "room_for_model", _busy)
    monkeypatch.setattr(gpu, "free_mb", lambda: 22_600)
    monkeypatch.setattr(ollama_client, "model_vram_mb", lambda model: 23_900)
    told = []
    with gpu._lock:         # something in the background is waiting for room
        ollama_client._before_load("m", wait=False, tell=told.append)
    assert len(told) == 1 and "23 GB of the graphics card free" in told[0] and "24 GB" in told[0]
    gpu._mapping.set()
    threading.Timer(0.6, gpu._mapping.clear).start()
    ollama_client._before_load("m", wait=False, tell=told.append)
    assert told[1].startswith("A scan is being mapped") and not gpu._mapping.is_set()
