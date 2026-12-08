"""Sharing the PC: CPU thread limits, Ollama keep-alive / unloading, and waiting for GPU room."""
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
    ollama_client._used.add("m1")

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
    assert seen["cmd"][-4:] == ["-nr", "7", "-ns", "7"]
    for k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "nnUNet_def_n_proc"):
        assert seen["env"][k] == "7"


# --- AI job order: all mapping first, then image reading ------------------------------------

def test_analysis_maps_every_series_before_reading_images(mv, monkeypatch):
    for uid, num in (("S1", 1), ("S2", 2)):
        db.upsert_study("ST", patient_name="P", study_date="20260101", modalities="CT")
        db.upsert_series(uid, "ST", mv / uid, modality="CT", description=uid, series_number=num)
        db.set_series_count(uid, 10)
    order = []
    monkeypatch.setattr(analysis, "totalseg_series", lambda u, p=None: order.append(("map", u)))
    monkeypatch.setattr(analysis, "vision_series", lambda u, p=None: order.append(("read", u)))
    monkeypatch.setattr(ollama_client, "model_vram_mb", lambda m: 17000)
    monkeypatch.setattr(gpu, "wait_for_room", lambda need, progress=None: order.append(("wait", need)))
    jid = db.new_job("analyze", "ST")
    jobs.run_analysis(jid, "ST", None, ("vision", "totalseg"))
    assert order == [("map", "S1"), ("map", "S2"), ("wait", 17000), ("read", "S1"), ("read", "S2")]
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "done"


def test_no_gpu_wait_before_reading_when_the_model_is_already_loaded(mv, monkeypatch):
    db.upsert_study("ST", patient_name="P", study_date="20260101", modalities="CT")
    db.upsert_series("S1", "ST", mv / "S1", modality="CT", description="S1", series_number=1)
    db.set_series_count("S1", 10)
    waited = []
    monkeypatch.setattr(analysis, "vision_series", lambda u, p=None: None)
    monkeypatch.setattr(ollama_client, "model_vram_mb", lambda m: 0)     # 0 = already in memory
    monkeypatch.setattr(gpu, "wait_for_room", lambda need, progress=None: waited.append(need))
    jobs.run_analysis(db.new_job("analyze", "ST"), "ST", None, ("vision",))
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
