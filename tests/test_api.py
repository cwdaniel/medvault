import pytest

from conftest import phantom, write_series
from medvault import app as medapp, db, jobs
from medvault.compare import prepare, store
from people import api_client


@pytest.fixture
def client(mv, monkeypatch):
    monkeypatch.setattr(jobs, "enqueue_compare", lambda sid: (prepare.prepare_set(sid), 1)[1])
    return api_client()


def _study(mv, tag, date, vol, spacing, desc):
    write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                 study_desc="MRI BRAIN", series_desc=desc, volume=vol, spacing=spacing)


@pytest.fixture
def pair(mv, client):
    v = phantom(shape=(40, 40, 40), spacing=(1.5, 1.5, 1.5))
    _study(mv, "R", "20260130", v, (1.5, 1.5, 1.5), "T1 MPRAGE 3D")
    _study(mv, "E", "20240206", v, (1.5, 1.5, 1.5), "T1 MPRAGE 3D")
    return client


@pytest.fixture
def stack(mv, client):
    _study(mv, "R", "20260130", phantom(shape=(24, 64, 64), spacing=(4, 1.5, 1.5)),
           (4, 1.5, 1.5), "FLAIR_TRA")
    _study(mv, "E", "20240206", phantom(shape=(19, 64, 64), spacing=(5, 1.5, 1.5)),
           (5, 1.5, 1.5), "FLAIR_TRA")
    return client


def _create(c):
    r = c.post("/api/compare/sets", json={"reference_series_uid": "UR",
                                          "earlier_series_uids": ["UE"]})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_create_set_and_fetch_image(pair):
    sid = _create(pair)
    s = pair.get(f"/api/compare/sets/{sid}").json()
    assert s["status"] == "ready"
    assert s["members"][0]["quality_state"] in ("ok", "may_be_off")
    assert isinstance(s["members"][0]["info"], dict)
    r = pair.get(f"/api/compare/sets/{sid}/image",
                 params={"series": "UE", "plane": "axial", "i": 20})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    r = pair.get(f"/api/compare/sets/{sid}/image",
                 params={"series": "UR", "plane": "axial", "i": 20, "earlier": "UE"})
    assert r.status_code == 200
    w = pair.get(f"/api/compare/sets/{sid}/window",
                 params={"earlier": "UE", "plane": "axial", "i": 20}).json()
    assert set(w) == {"wc", "ww"}
    d = pair.get(f"/api/compare/sets/{sid}/diff", params={"earlier": "UE", "plane": "axial", "i": 20})
    assert d.headers["content-type"] == "image/png"
    assert isinstance(pair.get(f"/api/compare/sets/{sid}/slice",
                               params={"earlier": "UE", "plane": "axial", "i": 20}).json(), dict)
    assert pair.get("/api/compare/sets").json()[0]["id"] == sid
    c = pair.get("/api/compare/candidates").json()
    assert c and c[0]["existing_set_id"] == sid


def test_same_date_rejected(mv, client):
    v = phantom(shape=(20, 32, 32), spacing=(1.5, 1.5, 1.5))
    _study(mv, "R", "20260130", v, (1.5, 1.5, 1.5), "T1 MPRAGE 3D")
    _study(mv, "E", "20260130", v, (1.5, 1.5, 1.5), "T1 MPRAGE 3D")
    r = client.post("/api/compare/sets", json={"reference_series_uid": "UR",
                                               "earlier_series_uids": ["UE"]})
    assert r.status_code == 400
    r = client.post("/api/compare/sets", json={"reference_series_uid": "UR",
                                               "earlier_series_uids": ["nope"]})
    assert r.status_code == 404
    r = client.post("/api/compare/sets", json={"reference_series_uid": "UR",
                                               "earlier_series_uids": []})
    assert r.status_code == 400


def test_image_endpoint_clamps_and_rejects_bad_plane(stack):
    sid = _create(stack)
    r = stack.get(f"/api/compare/sets/{sid}/image",
                  params={"series": "UE", "plane": "axial", "i": 9999})
    assert r.status_code == 200
    r = stack.get(f"/api/compare/sets/{sid}/image",
                  params={"series": "UE", "plane": "sagittal", "i": 1})
    assert r.status_code == 400 and "error" in r.json()
    assert stack.get("/api/compare/sets/999/image",
                     params={"series": "UE", "plane": "axial"}).status_code == 404
    r = stack.get(f"/api/compare/sets/{sid}/image",
                  params={"series": "zzz", "plane": "axial"})
    assert r.status_code == 404
    db.upsert_series("UX", "SE", "nowhere")      # there, but not in this comparison
    r = stack.get(f"/api/compare/sets/{sid}/image",
                  params={"series": "UX", "plane": "axial"})
    assert r.status_code == 400


def _two(mv, d1, d2, desc_r, desc_e):
    v = phantom(shape=(20, 32, 32), spacing=(1.5, 1.5, 1.5))
    _study(mv, "R", "20260130", v, (1.5, 1.5, 1.5), desc_r)
    _study(mv, "E", "20240206", v, (1.5, 1.5, 1.5), desc_e)


def _post(c):
    return c.post("/api/compare/sets", json={"reference_series_uid": "UR",
                                             "earlier_series_uids": ["UE"], "kind": "t1"})


def test_mismatched_types_rejected(mv, client):
    _two(mv, 0, 0, "T1 MPRAGE 3D", "FLAIR_TRA")
    r = _post(client)
    assert r.status_code == 400 and "same type" in r.json()["error"]


def test_contrast_mismatch_rejected(mv, client):
    _two(mv, 0, 0, "T1 MPRAGE 3D", "T1 MPRAGE 3D +C")
    assert _post(client).status_code == 400


def test_gre_swi_is_related(mv, client):
    _two(mv, 0, 0, "SWI_TRA", "GRE_TRA")
    r = _post(client)
    assert r.status_code == 200
    assert store.get_set(r.json()["id"])["kind"] == "related"


def test_unclassifiable_is_manual(mv, client):
    _two(mv, 0, 0, "mystery one", "mystery two")
    r = _post(client)
    assert r.status_code == 200
    assert store.get_set(r.json()["id"])["kind"] == "manual"


def test_bad_inputs_are_json_errors(pair):
    r = pair.post("/api/compare/sets", json={"reference_series_uid": "UR",
                                             "earlier_series_uids": "UE"})
    assert r.status_code == 400 and "error" in r.json()
    sid = _create(pair)
    r = pair.post(f"/api/compare/sets/{sid}/members/zzz/quality", json={"flag": "off"})
    assert r.status_code == 404 and "error" in r.json()
    db.upsert_series("UX", "SE", "nowhere")      # there, but not in this comparison
    r = pair.post(f"/api/compare/sets/{sid}/members/UX/quality", json={"flag": "off"})
    assert r.status_code == 400 and "error" in r.json()
    r = pair.get(f"/api/compare/sets/{sid}/image",
                 params={"series": "UE", "plane": "axial", "aligned": 2})
    assert r.status_code == 400
    assert pair.get("/api/compare/sets/999").json() == {"detail": "Not found", "error": "Not found"}


def test_quality_flag_overrides(pair):
    sid = _create(pair)
    url = f"/api/compare/sets/{sid}/members/UE/quality"
    assert pair.post(url, json={"flag": "off"}).json() == {"ok": True}
    assert pair.get(f"/api/compare/sets/{sid}").json()["members"][0]["quality_state"] == "off"
    pair.post(url, json={"flag": None})
    assert pair.get(f"/api/compare/sets/{sid}").json()["members"][0]["quality_state"] in ("ok", "may_be_off")
    assert pair.post(url, json={"flag": "bogus"}).status_code == 400


def test_quality_state_unit():
    ok = {"quality_metric": "edge_ncc", "coverage": 0.9}
    q = store.quality_state
    assert q({"user_quality": "good", "auto_quality": 0.1, "info": ok}) == "good"
    assert q({"user_quality": None, "auto_quality": 0.4, "info": ok}) == "may_be_off"
    assert q({"user_quality": None, "auto_quality": 0.9, "info": ok}) == "ok"
    assert q({"user_quality": None, "auto_quality": None}) == "ok"  # not prepared yet
    t = store.QUALITY_THRESHOLD
    assert q({"user_quality": None, "auto_quality": t - 0.01, "info": ok}) == "may_be_off"
    assert q({"user_quality": None, "auto_quality": t, "info": ok}) == "ok"


def test_quality_state_coverage_floor_and_old_metric():
    q = store.quality_state
    thin = {"quality_metric": "edge_ncc", "coverage": store.COVERAGE_FLOOR - 0.01}
    assert q({"user_quality": None, "auto_quality": 0.95, "info": thin}) == "may_be_off"
    assert q({"user_quality": "good", "auto_quality": 0.95, "info": thin}) == "good"
    edge = {"quality_metric": "edge_ncc", "coverage": store.COVERAGE_FLOOR}
    assert q({"user_quality": None, "auto_quality": 0.95, "info": edge}) == "ok"
    # prepared by an older MedVault (intensity NCC, no marker): never claim it looks fine
    old = {"user_quality": None, "auto_quality": 0.95, "info": {"quality": 0.95}}
    assert q(old) == "may_be_off"
    assert "prepare" in store.quality_note(old)
    assert store.quality_note({"user_quality": None, "auto_quality": 0.95,
                               "info": {"quality_metric": "edge_ncc", "coverage": 0.9}}) is None
    assert q({"user_quality": "off", "auto_quality": 0.95, "info": {}}) == "off"



def test_not_ready_member_is_409(pair, monkeypatch):
    sid = _create(pair)
    store.update_member(sid, "UE", status="error", message="x")
    r = pair.get(f"/api/compare/sets/{sid}/image", params={"series": "UE", "plane": "axial"})
    assert r.status_code == 409


def test_deleting_study_removes_its_sets(pair, mv):
    sid = _create(pair)
    d = mv / "results" / "compare" / str(sid)
    assert d.exists()
    assert pair.delete("/api/studies/SR").status_code == 200
    assert pair.get(f"/api/compare/sets/{sid}").status_code == 404
    assert not d.exists()
    assert pair.delete(f"/api/compare/sets/{sid}").status_code == 404


def test_prepare_again_requeues_set(pair, monkeypatch):
    sid = _create(pair)
    calls = []
    monkeypatch.setattr(jobs, "enqueue_compare", lambda s: (calls.append(s), 7)[1])
    r = pair.post(f"/api/compare/sets/{sid}/prepare")
    assert r.status_code == 200 and r.json() == {"job": 7} and calls == [sid]
    assert pair.post("/api/compare/sets/9999/prepare").status_code == 404


def test_manual_pair_still_checks_contrast(mv, client):
    _two(mv, 0, 0, "COR +C", "COR PD")  # neither is a sequence MedVault can name
    r = _post(client)
    assert r.status_code == 400 and "aren't the same type" in r.json()["error"]


def test_reference_must_be_newest(mv, client):
    _two(mv, 0, 0, "mystery one", "mystery two")
    r = client.post("/api/compare/sets", json={"reference_series_uid": "UE",
                                               "earlier_series_uids": ["UR"]})
    assert r.status_code == 400 and "most recent" in r.json()["error"]


def test_reenqueue_refused_while_busy(pair, monkeypatch):
    sid = _create(pair)
    calls = []
    monkeypatch.setattr(jobs, "enqueue_compare", lambda s: (calls.append(s), 7)[1])
    assert pair.post(f"/api/compare/sets/{sid}/prepare").status_code == 200
    s = store.get_set(sid)  # marked queued at once, members too
    assert s["status"] == "queued" and {m["status"] for m in s["members"]} == {"queued"}
    r = pair.post(f"/api/compare/sets/{sid}/prepare")
    assert r.status_code == 409
    assert r.json() == {"error": "This comparison is already being prepared"}
    assert calls == [sid]
