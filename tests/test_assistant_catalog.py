"""assistant.catalog: scans, mapped structures, name lookup, structure size from the map."""
import json

import nibabel as nib
import numpy as np
import pytest

from helpers import write_series
from medvault import db, synthseg, volume3d
from medvault.assistant import catalog

N = 64  # 1 mm grid, centred on the origin
BOX = (20, 10, 6)  # x, y, z mm


def _grid_affine():
    o = -(N - 1) / 2
    aff = np.eye(4)
    aff[:3, 3] = (o, o, o)
    return aff


def _label_array(label=17, box=BOX):
    arr = np.zeros((N, N, N), np.uint8)  # nibabel order (i, j, k) = (x, y, z)
    c = N // 2
    sx, sy, sz = box
    arr[c - sx // 2:c + sx // 2, c - sy // 2:c + sy // 2, c - sz // 2:c + sz // 2] = label
    return arr


def _scan(mv, uid="S1", study="ST1", date="20260130", desc="SAG T1 3D", modality="MR"):
    o = -(N - 1) / 2
    write_series(mv, study_uid=study, series_uid=uid, study_date=date, study_desc="MR BRAIN",
                 series_desc=desc, volume=np.zeros((16, 16, 16), np.float32), spacing=(4.0, 4.0, 4.0),
                 origin=(o, o, o), modality=modality)
    return uid


def _brain_map(uid):
    d = synthseg.labels_path(uid).parent
    d.mkdir(parents=True, exist_ok=True)
    img = nib.Nifti1Image(_label_array(17), _grid_affine())
    img.set_data_dtype(np.uint8)
    nib.save(img, str(synthseg.labels_path(uid)))
    synthseg.labels_json_path(uid).write_text(json.dumps(
        {"17": "Left hippocampus", "53": "Right hippocampus", "4": "Left lateral ventricle",
         "43": "Right lateral ventricle"}))
    synthseg.volumes_path(uid).write_text(json.dumps({"structures": [
        {"id": 17, "name": "Left hippocampus", "group": "deep", "volume_ml": 1.2},
        {"id": 53, "name": "Right hippocampus", "group": "deep", "volume_ml": 3.9},
        {"id": 4, "name": "Left lateral ventricle", "group": "csf", "volume_ml": 5.2},
        {"id": 43, "name": "Right lateral ventricle", "group": "csf", "volume_ml": 4.8}],
        "lobes": [{"id": 101, "name": "Left frontal lobe", "group": "lobe", "volume_ml": 87.1}]}))


def _organ_map(uid):
    d = volume3d.labels_path(uid).parent
    d.mkdir(parents=True, exist_ok=True)
    img = nib.Nifti1Image(_label_array(3, (10, 10, 10)), _grid_affine())
    img.set_data_dtype(np.uint8)
    nib.save(img, str(volume3d.labels_path(uid)))
    volume3d.labels_json_path(uid).write_text(json.dumps({"3": "kidney_left", "4": "liver"}))
    row = db.one("SELECT study_uid FROM series WHERE series_uid=?", (uid,))
    db.add_finding(row["study_uid"], uid, "totalseg", {
        "structures": [{"name": "kidney_left", "volume_ml": 1.0}, {"name": "liver", "volume_ml": 1500.5}],
        "flags": [{"structure": "kidney", "note": "kidney: left side is 2.1× the other (1.0 vs 0.5 mL)."}]},
        profile_id=db.profile_of_series(uid))


def test_list_scans_marks_open(mv):
    _scan(mv)
    _scan(mv, uid="S2", study="ST2", date="20260203", desc="ABDOMEN 3.00", modality="CT")
    got = catalog.list_scans(1, open_uid="S2")
    assert [g["date"] for g in got] == ["2026-02-03", "2026-01-30"]
    assert got[0]["series"][0]["open"] is True and got[1]["series"][0]["open"] is False
    assert got[0]["series"][0]["maps"] == []
    s = catalog.scan_summary(1, "S1")
    assert s["description"] == "SAG T1 3D" and s["date"] == "2026-01-30" and s["maps"] == []
    assert catalog.scan_summary(1, "nope") is None


def test_structures_brain_and_organs(mv):
    uid = _scan(mv)
    assert catalog.structures(uid) == []
    _brain_map(uid)
    _organ_map(uid)
    assert catalog.maps_of(uid) == ["organs", "brain"]
    got = catalog.structures(uid)
    by = {s["name"]: s for s in got}
    assert by["Left hippocampus"] == {"id": 17, "name": "Left hippocampus", "map": "brain", "volume_ml": 1.2}
    assert by["Left frontal lobe"]["map"] == "brain"
    assert by["Left kidney"]["map"] == "organs" and by["Left kidney"]["volume_ml"] == 1.0
    assert by["Liver"]["volume_ml"] == 1500.5
    assert catalog.flags(uid) == ["kidney: left side is 2.1× the other (1.0 vs 0.5 mL)."]


def test_match_structure_fuzzy_and_ambiguous(mv):
    uid = _scan(mv)
    _brain_map(uid)
    hit, cands = catalog.match_structure(uid, "hippocampus left")
    assert hit["id"] == 17 and cands == []
    hit, cands = catalog.match_structure(uid, "LEFT_HIPPOCAMPUS")
    assert hit["id"] == 17
    hit, cands = catalog.match_structure(uid, "ventricle")
    assert hit is None and {c["id"] for c in cands} == {4, 43}
    hit, cands = catalog.match_structure(uid, "frontal")
    assert hit["id"] == 101
    assert catalog.match_structure(uid, "tumor") == (None, [])
    assert catalog.match_structure(uid, "") == (None, [])


def test_structure_metrics_box(mv):
    uid = _scan(mv)
    _brain_map(uid)
    m = catalog.structure_metrics(uid, {"id": 17, "map": "brain"})
    assert m["volume_ml"] == pytest.approx(1.2, abs=0.01)
    assert m["voxels"] == 20 * 10 * 6
    assert m["axes_mm"][0] == pytest.approx(20, abs=1.5)
    assert m["axes_mm"][1] == pytest.approx(10, abs=1.5)
    assert m["axes_mm"][2] == pytest.approx(6, abs=1.5)
    assert np.allclose(m["centre_lps"], [0, 0, 0], atol=1.0)
    assert catalog.structure_metrics(uid, {"id": 99, "map": "brain"})["voxels"] == 0


def test_pretty_names():
    assert catalog.pretty("kidney_left") == "Left kidney"
    assert catalog.pretty("aorta") == "Aorta"
    assert catalog.pretty("lung_upper_lobe_right") == "Right lung upper lobe"
