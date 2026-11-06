import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import phantom, write_series
from medvault import app as medapp, db, jobs, ollama_client
from medvault.compare import ai, prepare, store


@pytest.fixture
def client(mv, monkeypatch):
    monkeypatch.setattr(jobs, "enqueue_compare", lambda sid: (prepare.prepare_set(sid), 1)[1])
    return TestClient(medapp.app)


def _make(mv, kind="same", desc="T1 MPRAGE 3D"):
    v = phantom(shape=(40, 40, 40), spacing=(1.5, 1.5, 1.5))
    for tag, date in (("R", "20260130"), ("E", "20240206")):
        write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                     study_desc="MRI BRAIN", series_desc=desc, volume=v, spacing=(1.5, 1.5, 1.5))
    sid = store.create_set("brain", "UR", ["UE"], kind, "x")
    prepare.prepare_set(sid)
    return sid


def _capture(monkeypatch):
    got = {}

    def fake(prompt, images=None, **kw):
        got.update(prompt=prompt, images=images, kw=kw)
        return "Looks similar."
    monkeypatch.setattr(ollama_client, "chat", fake)
    return got


def _n_findings():
    return len(db.rows("SELECT * FROM compare_findings"))


def test_prompt_mentions_scanner_difference(mv, monkeypatch):
    sid = _make(mv)
    store.update_member(sid, "UE", info={**store.get_set(sid)["members"][0]["info"],
                                         "mov_scanner": "OLDCO Scan 1.5T",
                                         "ref_scanner": "NEWCO Scan 3T"})
    got = _capture(monkeypatch)
    text, fid = ai.compare_slice(sid, "UE", "axial", 20)
    assert "OLDCO Scan 1.5T" in got["prompt"] and "NEWCO Scan 3T" in got["prompt"]
    assert "NOT a change in the patient" in got["prompt"]
    assert got["kw"]["max_tokens"] == 600
    a, b = [Image.open(io.BytesIO(p)) for p in got["images"]]
    assert len(got["images"]) == 2 and a.size == b.size
    assert text == "Looks similar." and fid > 0


def test_adc_prompt_says_quantitative(mv, monkeypatch):
    sid = _make(mv, kind="adc")
    got = _capture(monkeypatch)
    ai.compare_slice(sid, "UE", "axial", 20)
    assert "quantitative ADC maps" in got["prompt"]


def test_related_and_manual_lines(mv, monkeypatch):
    got = _capture(monkeypatch)
    ai.compare_slice(_make(mv, kind="related"), "UE", "axial", 20)
    assert "related techniques" in got["prompt"]
    ai.compare_slice(_make(mv, kind="manual"), "UE", "axial", 20)
    assert "paired by the patient" in got["prompt"]


@pytest.mark.parametrize("exc,status", [(ollama_client.OllamaError, 503),
                                        (ollama_client.VisionUnsupported, 400)])
def test_ai_compare_reports_ollama_errors(mv, client, monkeypatch, exc, status):
    sid = _make(mv)

    def boom(*a, **k):
        raise exc("nope")
    monkeypatch.setattr(ollama_client, "chat", boom)
    r = client.post(f"/api/compare/sets/{sid}/ai", json={"earlier": "UE", "plane": "axial", "i": 20})
    assert r.status_code == status and "error" in r.json()
    assert _n_findings() == 0


def test_ai_endpoint_stores_finding(mv, client, monkeypatch):
    sid = _make(mv)
    _capture(monkeypatch)
    r = client.post(f"/api/compare/sets/{sid}/ai", json={"earlier": "UE", "plane": "axial", "i": 20})
    assert r.status_code == 200 and r.json()["text"] == "Looks similar."
    assert _n_findings() == 1
    assert client.post("/api/compare/sets/999/ai", json={"earlier": "UE"}).status_code == 404


def test_prompt_labels_each_image_with_its_own_series(mv, monkeypatch):
    for tag, date, desc in (("R", "20260130", "SWI_TRA"), ("E", "20240206", "AX GRE")):
        write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                     study_desc="MRI BRAIN", series_desc=desc,
                     volume=phantom(shape=(20, 40, 40), spacing=(4, 1.5, 1.5)),
                     spacing=(4, 1.5, 1.5))
    sid = store.create_set("brain", "UR", ["UE"], "related", "SWI_TRA")
    prepare.prepare_set(sid)
    got = _capture(monkeypatch)
    ai.compare_slice(sid, "UE", "axial", 10)
    line = next(ln for ln in got["prompt"].splitlines() if ln.startswith("Image 1:"))
    first, second = line.split("Image 2:")
    assert "AX GRE" in first and "SWI_TRA" not in first
    assert "SWI_TRA" in second and "AX GRE" not in second
    # an older cache without mov_label still names image 1 by its own series
    info = dict(store.get_set(sid)["members"][0]["info"])
    info.pop("mov_label")
    store.update_member(sid, "UE", info=info)
    ai.compare_slice(sid, "UE", "axial", 10)
    line = next(ln for ln in got["prompt"].splitlines() if ln.startswith("Image 1:"))
    assert "AX GRE" in line.split("Image 2:")[0]


def test_adc_prompt_does_not_claim_brightness_matching():
    p = ai.build_prompt("adc", {"seq_label": "dADC", "mov_label": "AX DIFFUSION_ADC"}, "")
    assert "brightness-matched" not in p.splitlines()[0]
