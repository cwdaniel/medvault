"""assistant.tools: schemas, the tools' texts and view ops, with the maps from the catalog tests."""
import numpy as np
import pytest

from medvault.assistant import tools
from medvault.measure import store
from test_assistant_catalog import _brain_map, _organ_map, _scan
from test_measure_volume import _sphere_series
from people import api_client


def test_tools_schema_valid():
    names = [t["function"]["name"] for t in tools.TOOLS]
    assert len(names) == 21 and len(set(names)) == 21
    for t in tools.TOOLS:
        f = t["function"]
        assert t["type"] == "function" and f["description"] and f["parameters"]["type"] == "object"
        assert set(f["parameters"]["required"]) <= set(f["parameters"]["properties"])
    assert set(tools._RUN) == set(names)


def test_resolve_uid_error(mv):
    r = tools.run("list_structures", {}, {"profile_id": 1})
    assert "error" in r and "list_scans" in r["error"]
    r = tools.run("list_structures", {"series_uid": "nope"}, {"profile_id": 1})
    assert "No scan" in r["error"]
    r = tools.run("fly_to_mars", {}, {"profile_id": 1})
    assert "Unknown tool" in r["error"]


def test_list_scans_and_open(mv):
    _scan(mv)
    _scan(mv, uid="S2", study="ST2", date="20260203", desc="ABDOMEN 3.00", modality="CT")
    r = tools.run("list_scans", {}, {"profile_id": 1, "series_uid": "S2"})
    assert "2026-02-03" in r["text"] and "series_uid=S2" in r["text"] and "OPEN NOW" in r["text"]
    r = tools.run("open_scan", {"series_uid": "S1", "image_index": 3}, {"profile_id": 1})
    assert r["ops"] == [{"op": "open_series", "series_uid": "S1", "study_uid": "ST1", "image_index": 3}]
    assert "SAG T1 3D" in r["text"] and "image 4" in r["text"]
    # loosely, by words from the description and date
    r = tools.run("open_scan", {"series_uid": "sag t1 3d 2026-01-30"}, {"profile_id": 1})
    assert r["ops"][0]["series_uid"] == "S1"
    r = tools.run("open_scan", {"series_uid": "the abdomen CT"}, {"profile_id": 1})
    assert r["ops"][0]["series_uid"] == "S2"
    r = tools.run("open_scan", {"series_uid": "2026"}, {"profile_id": 1})
    assert "Which one" in r["error"] and "S1" in r["error"] and "S2" in r["error"]
    r = tools.run("open_scan", {"series_uid": "knee"}, {"profile_id": 1})
    assert "No scan called" in r["error"]
    r = tools.run("open_scan", {"series_uid": "SAG T1 3D brain scan from January 2026"}, {"profile_id": 1})
    assert r["ops"][0]["series_uid"] == "S1"
    r = tools.run("open_scan", {"series_uid": "my February 2026 CT"}, {"profile_id": 1})
    assert r["ops"][0]["series_uid"] == "S2"
    r = tools.run("set_view", {"mode": "3d"}, {"profile_id": 1, "series_uid": "S1"})
    assert "no 3D view" in r["error"]  # the little test stack isn't a 3D volume
    r = tools.run("set_view", {"mode": "2d"}, {"profile_id": 1, "series_uid": "S1"})
    assert r["ops"] == [{"op": "show_3d", "on": False}]


def test_list_structures_without_map(mv):
    uid = _scan(mv)
    r = tools.run("list_structures", {}, {"profile_id": 1, "series_uid": uid})
    assert "map_structures" in r["text"] and "mL" not in r["text"]


def test_measure_structure_text_and_focus(mv):
    uid = _scan(mv)
    _brain_map(uid)
    r = tools.run("measure_structure", {"name": "left hippocampus"}, {"profile_id": 1, "series_uid": uid})
    assert "1.2 mL" in r["text"] and "20 × 10 × 6 mm" in r["text"]
    assert len(r["ops"]) == 1 and r["ops"][0]["op"] == "focus" and r["ops"][0]["series_uid"] == uid
    assert r["ops"][0]["image_index"] == 8  # the 4 mm slice nearest the centre of the 16-slice stack
    assert np.allclose(r["ops"][0]["lps"], [0, 0, 0], atol=1)
    r = tools.run("measure_structure", {"name": "ventricle"}, {"profile_id": 1, "series_uid": uid})
    assert "Which one" in r["error"] and "Left lateral ventricle" in r["error"]
    r = tools.run("measure_structure", {"name": "tumor"}, {"profile_id": 1, "series_uid": uid})
    assert "No structure called" in r["error"]
    r = tools.run("list_structures", {}, {"profile_id": 1, "series_uid": uid})
    assert "Left hippocampus: 1.2 mL (brain map)" in r["text"]


def test_show_structures_ops(mv):
    uid = _scan(mv)
    _brain_map(uid)
    r = tools.run("show_structures", {"names": ["Left hippocampus"], "how": "only"}, {"profile_id": 1, "series_uid": uid})
    assert r["ops"] == [{"op": "show_3d", "on": True}, {"op": "show_only", "ids": [17], "mode": "hide", "map": "brain"}]
    r = tools.run("show_structures", {"names": ["left hippocampus", "right hippocampus"], "how": "fade_others"}, {"profile_id": 1, "series_uid": uid})
    assert r["ops"][1] == {"op": "show_only", "ids": [17, 53], "mode": "fade", "map": "brain"}
    r = tools.run("show_structures", {"names": ["all"]}, {"profile_id": 1, "series_uid": uid})
    assert r["ops"][1]["ids"] is None
    r = tools.run("show_structures", {"names": ["nothing here"]}, {"profile_id": 1, "series_uid": uid})
    assert "error" in r


def test_focus_and_close_up(mv):
    uid = _scan(mv)
    _brain_map(uid)
    r = tools.run("focus_on", {"what": "left hippocampus"}, {"profile_id": 1, "series_uid": uid})
    assert r["ops"][0]["op"] == "focus"
    r = tools.run("close_up", {"what": "left hippocampus"}, {"profile_id": 1, "series_uid": uid})
    assert r["ops"] == [{"op": "open_fly", "series_uid": uid, "show_only": [17], "map": "brain", "frame": None}]
    r = tools.run("focus_on", {"what": "nothing"}, {"profile_id": 1, "series_uid": uid})
    assert "error" in r


def test_grow_at_from_context_point(mv):
    uid = _sphere_series(mv)  # r = 8 mm sphere at the origin, 1 mm grid
    r = tools.run("grow_at", {}, {"profile_id": 1, "series_uid": uid})
    assert "click" in r["error"]
    r = tools.run("grow_at", {"tolerance": 300}, {"profile_id": 1, "series_uid": uid, "point_lps": [0, 0, 0]})
    assert "mL" in r["text"] and "measurement id" in r["text"]
    mid = r["data"]["measurement_id"]
    m = store.get(mid)
    assert m["kind"] == "volume_grow" and m["values"]["volume_ml"] == pytest.approx(2.14, abs=0.2)
    assert [o["op"] for o in r["ops"]] == ["open_series", "refresh_measurements", "measurement_focus"]
    assert r["cards"][0]["id"] == mid
    # the default tolerance (CT: 48) works too, and a 2D pixel context point
    r = tools.run("grow_at", {}, {"profile_id": 1, "series_uid": uid, "pixel": {"image_index": 31, "x": 31.5, "y": 31.5}})
    assert "tolerance 48" in r["text"]
    # focus_on a measurement by label and by id; rename; list; delete
    store.update(mid, label="The round thing")
    r = tools.run("focus_on", {"what": "round thing"}, {"profile_id": 1, "series_uid": uid})
    assert any(o == {"op": "measurement_focus", "id": mid} for o in r["ops"])
    r = tools.run("focus_on", {"what": str(mid)}, {"profile_id": 1, "series_uid": uid})
    assert any(o == {"op": "measurement_focus", "id": mid} for o in r["ops"])
    r = tools.run("update_measurement", {"id": mid, "label": "Sphere", "color": "#FF0000"}, {"profile_id": 1})
    assert store.get(mid)["label"] == "Sphere" and store.get(mid)["color"] == "#ff0000"
    r = tools.run("update_measurement", {"id": mid, "color": "red"}, {"profile_id": 1})
    assert "error" in r
    r = tools.run("list_measurements", {"scope": "scan"}, {"profile_id": 1, "series_uid": uid})
    assert "Sphere:" in r["text"] and f"measurement id {mid}" in r["text"]
    r = tools.run("delete_measurement", {"id": mid}, {"profile_id": 1})
    assert store.get(mid) is None and "Deleted" in r["text"]


def test_compare_over_time_structure(mv):
    a = _scan(mv, uid="A", study="STA", date="20250101")
    b = _scan(mv, uid="B", study="STB", date="20260130")
    _brain_map(a)
    _brain_map(b)
    # the later map says the left hippocampus is bigger
    import json
    from medvault import synthseg
    v = json.loads(synthseg.volumes_path(b).read_text())
    v["structures"][0]["volume_ml"] = 1.5
    synthseg.volumes_path(b).write_text(json.dumps(v))
    r = tools.run("compare_over_time", {"what": "left hippocampus"}, {"profile_id": 1, "series_uid": b})
    assert "2025-01-01" in r["text"] and "2026-01-30" in r["text"]
    assert "+0.30 mL" in r["text"] and "+25%" in r["text"]
    r = tools.run("compare_over_time", {"what": "left hippocampus", "to_date": "2025-01-01"}, {"profile_id": 1, "series_uid": b})
    assert "Change" not in r["text"]
    r = tools.run("compare_over_time", {"what": "nothing at all"}, {"profile_id": 1, "series_uid": b})
    assert "error" in r


def test_compare_over_time_measurement_single(mv):
    uid = _sphere_series(mv)
    r = tools.run("grow_at", {"tolerance": 300}, {"profile_id": 1, "series_uid": uid, "point_lps": [0, 0, 0]})
    mid = r["data"]["measurement_id"]
    store.update(mid, label="Blob")
    r = tools.run("compare_over_time", {"what": "Blob"}, {"profile_id": 1, "series_uid": uid})
    assert "Blob over time" in r["text"] and "Only one date" in r["text"]


def test_find_abnormalities_unsupported_sentence(mv):
    uid = _scan(mv)  # an MR brain
    from medvault import db
    db.execute("UPDATE series SET body_part='BRAIN' WHERE series_uid=?", (uid,))
    r = tools.run("find_abnormalities", {}, {"profile_id": 1, "series_uid": uid})
    assert "no abnormality finder" in r["text"] and "grow_at" in r["text"] and not r["ops"]
    r = tools.run("find_abnormalities", {"kind": "nonsense"}, {"profile_id": 1, "series_uid": uid})
    assert "Unknown finder" in r["error"]
    r = tools.run("find_abnormalities", {"kind": "cerebral_bleed"}, {"profile_id": 1, "series_uid": uid})
    assert "is for CT scans" in r["error"] and "grow_at" in r["error"]


def test_find_abnormalities_ct_runs_fake(mv, monkeypatch):
    from test_assistant_lesions import _ct_with_blobs
    from test_volume3d import fake_totalseg as _fx  # noqa: F401
    import test_volume3d
    # the fixture by hand (it monkeypatches TOTALSEG_CMD)
    cmd = test_volume3d.fake_totalseg.__wrapped__(mv, monkeypatch)
    assert cmd
    uid = _ct_with_blobs(mv)
    _organ_map(uid)  # kidney_left box at the origin: the big blob sits "in the Left kidney"
    seen = []
    r = tools.run("find_abnormalities", {"kind": "lung_nodules"}, {"profile_id": 1, "series_uid": uid}, progress=seen.append)
    assert seen and "Found 2" in r["text"] and "Lung nodule 1" in r["text"] and "in the Left kidney" in r["text"]
    assert [o["op"] for o in r["ops"]] == ["open_series", "refresh_measurements", "focus", "measurement_focus"]
    assert r["ops"][0]["series_uid"] == uid and r["ops"][0]["image_index"] is not None
    assert len(r["data"]["measurement_ids"]) == 2
    # the finds come back as cards the chat shows as clickable pictures
    assert [c["label"] for c in r["cards"]] == ["Lung nodule 1", "Lung nodule 2"]
    c = r["cards"][0]
    assert c["kind"] == "measurement" and c["series_uid"] == uid and c["study_uid"] == "STL" and "mL" in c["text"]
    from medvault import app as medapp
    snap = api_client().get(f"/api/measurements/{c['id']}/snapshot.png?size=320")
    assert snap.status_code == 200 and snap.headers["content-type"] == "image/png"


def test_describe():
    assert tools.describe("measure_structure", {"name": "liver"}) == "Measuring liver"
    assert tools.describe("find_abnormalities", {}) .startswith("Finding abnormalities")
    assert tools.describe("made_up", {}) == "Made up"
