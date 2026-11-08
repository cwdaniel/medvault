"""assistant.lesions: which finders fit a scan, and finds saved as grown-volume measurements."""
import numpy as np
import pytest
from fastapi.testclient import TestClient

from helpers import write_series
from medvault import app as medapp
from medvault.assistant import lesions
from medvault.measure import store
from test_volume3d import fake_totalseg  # noqa: F401  (fixture)

N = 48  # 1 mm grid centred on the origin


def _ct_with_blobs(mv, uid="CTL", blobs=((10, (0, 0, 0)), (4, (12, 10, -8)))):
    """A CT: body at 0 HU, lesion blobs (cube side mm, centre mm) painted at the fake tool's
    LESION_VALUE (-42)."""
    vol = np.zeros((N, N, N), np.float32)
    c = (N - 1) / 2
    for side, (x, y, z) in blobs:
        h = side // 2
        cz, cy, cx = int(round(c + z)), int(round(c + y)), int(round(c + x))
        vol[cz - h:cz + h, cy - h:cy + h, cx - h:cx + h] = -42.0
    o = -c
    write_series(mv, study_uid="STL", series_uid=uid, study_date="20260203", study_desc="CT CHEST",
                 series_desc="Chest 1mm", volume=vol, spacing=(1.0, 1.0, 1.0), origin=(o, o, o),
                 modality="CT")
    return uid


def test_tasks_for_unsupported():
    assert lesions.tasks_for({"modality": "MR", "body_part": "BRAIN"}) == []
    assert lesions.tasks_for({"modality": "CR", "body_part": "CHEST"}) == []
    assert lesions.tasks_for({"modality": "MR", "body_part": "CSPINE"}) == []


def test_tasks_for_by_body_part_and_map():
    assert lesions.tasks_for({"modality": "CT", "body_part": "ABDOMEN"}) == ["kidney_cysts", "liver_lesions"]
    assert lesions.tasks_for({"modality": "CT", "body_part": "CHEST"}) == ["lung_nodules", "pleural_pericard_effusion"]
    assert lesions.tasks_for({"modality": "CT", "body_part": "HEAD"}) == ["cerebral_bleed"]
    organs = [{"map": "organs", "raw": "liver", "name": "Liver"}, {"map": "organs", "raw": "lung_upper_lobe_left", "name": "x"}]
    assert lesions.tasks_for({"modality": "CT", "body_part": ""}, organs) == [
        "lung_nodules", "pleural_pericard_effusion", "kidney_cysts", "liver_lesions"]
    assert lesions.tasks_for({"modality": "CT", "body_part": ""}) == list(lesions.CT_TASKS)
    assert lesions.tasks_for({"modality": "MR", "body_part": "ABDOMEN"}) == ["liver_lesions_mr"]


def test_find_saves_measurements(mv, fake_totalseg):
    uid = _ct_with_blobs(mv)
    steps = []
    got = lesions.find(uid, "lung_nodules", progress=steps.append)
    assert steps and "lung nodules" in steps[0]
    assert [m["label"] for m in got] == ["Lung nodule 1", "Lung nodule 2"]
    big, small = got
    assert big["kind"] == "volume_grow"
    assert big["values"]["volume_ml"] == pytest.approx(1.0, abs=0.05)
    assert small["values"]["volume_ml"] == pytest.approx(0.064, abs=0.01)
    assert big["values"]["axes_mm"] == pytest.approx([10, 10, 10], abs=1.5)
    assert big["values"]["source"] == "totalseg:lung_nodules"
    assert big["values"]["tolerance"] >= 1.0
    assert big["note"] == "Found by TotalSegmentator (lung_nodules)"
    assert np.allclose(big["points_lps"][0], [0, 0, 0], atol=1.0)
    assert np.allclose(small["points_lps"][0], [12, 10, -8], atol=1.0)
    assert store.mask_path(big["id"]).exists()
    bb = big["values"]["mask_bbox"]
    assert bb["size"] == [10, 10, 10] and bb["order"] == "zyx"
    assert np.allclose(bb["origin_lps"], [-5, -5, -5], atol=0.6)
    c = TestClient(medapp.app)
    r = c.get(f"/api/measurements/{big['id']}/mask.bin")
    assert r.status_code == 200 and len(r.content) == 1000 and set(r.content) == {1}
    # the measurement reads like any grown volume
    m = c.get(f"/api/measurements/{big['id']}").json()
    assert m["text"].startswith("1 mL") and "10 × 10 × 10 mm" in m["text"]
    # running again replaces the earlier finds (still two rows)
    again = lesions.find(uid, "lung_nodules")
    assert len(again) == 2 and len(store.list_for_series(uid)) == 2
    assert {m["id"] for m in again}.isdisjoint({big["id"], small["id"]})


def test_find_keeps_renamed(mv, fake_totalseg):
    uid = _ct_with_blobs(mv)
    first = lesions.find(uid, "lung_nodules")
    store.update(first[0]["id"], label="The spot Dr Lee mentioned")
    lesions.find(uid, "lung_nodules")
    labels = sorted(m["label"] for m in store.list_for_series(uid))
    assert labels == ["Lung nodule 1", "Lung nodule 2", "The spot Dr Lee mentioned"]


def test_lost_mask_of_a_find_is_404_not_regrown(mv, fake_totalseg):
    uid = _ct_with_blobs(mv)
    m = lesions.find(uid, "lung_nodules")[0]
    store.mask_path(m["id"]).unlink()
    c = TestClient(medapp.app)
    r = c.get(f"/api/measurements/{m['id']}/mask.bin")
    assert r.status_code == 404 and "Find abnormalities" in r.json()["error"]


def test_find_nothing(mv, fake_totalseg):
    uid = _ct_with_blobs(mv, blobs=())
    assert lesions.find(uid, "liver_lesions") == []
