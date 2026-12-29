import json
import warnings

import numpy as np
import pydicom
import pytest

from medvault import config, imaging
from medvault.compare import store
from helpers import add_scans, in_use, phantom, write_series


@pytest.fixture(autouse=True)
def _no_warnings():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        yield


def _mr(mv, vol, uid="1.2.3.4", **kw):
    args = dict(study_uid="1.2.3", series_uid=uid, study_date="20240101", study_desc="Brain",
                series_desc="T1", volume=vol, spacing=(4.0, 1.0, 1.0))
    args.update(kw)
    return write_series(mv, **args)


def test_phantom_is_deterministic_float32():
    a, b = phantom(), phantom()
    assert a.shape == (40, 96, 96) and a.dtype == np.float32
    assert np.array_equal(a, b)
    assert {300, 800, 1200} <= set(np.unique(a).tolist())
    assert not np.array_equal(a, phantom(seed=1))


def test_series_roundtrip_through_imaging(mv):
    vol = phantom()
    uid = _mr(mv, vol)
    idx = imaging.get_index(uid)
    assert len(idx) == 40
    tol = (vol.max() - vol.min()) / 65535.0 + 1e-3
    for k in (0, 7, 20, 39):
        arr, _ = imaging.get_image(uid, k)
        assert arr.shape == vol.shape[1:]
        assert np.abs(arr.astype(np.float32) - vol[k]).max() <= tol


def test_positions_step_by_spacing_along_normal(mv):
    # oblique direction: columns orthonormal, normal = cross(row, col)
    c, s = np.cos(0.3), np.sin(0.3)
    row, col = np.array([c, s, 0.0]), np.array([-s, c, 0.0])
    d = np.stack([row, col, np.cross(row, col)], axis=1)
    uid = _mr(mv, phantom(shape=(8, 16, 16)), origin=(5, -3, 2), direction=d)
    files = sorted((config.LIBRARY_DIR).rglob("*.dcm"))
    pos = np.array([[float(v) for v in pydicom.dcmread(f).ImagePositionPatient] for f in files])
    steps = np.diff(pos, axis=0)
    assert np.allclose(steps, 4.0 * d[:, 2], atol=1e-6)
    iop = [float(v) for v in pydicom.dcmread(files[0]).ImageOrientationPatient]
    assert np.allclose(iop, [*row, *col], atol=1e-6)
    assert np.allclose(pos[0], [5, -3, 2])
    assert len(imaging.get_index(uid)) == 8


def test_an_index_read_while_images_came_in_is_not_kept(mv, monkeypatch):
    """It would stay short until a restart."""
    uid = _mr(mv, phantom(shape=(4, 16, 16)))
    folder = next(config.LIBRARY_DIR.rglob("*.dcm")).parent
    late = {p: p.read_bytes() for p in sorted(folder.iterdir())[:2]}
    for p in late:
        p.unlink()
    real = pydicom.dcmread

    def dcmread(path, **k):
        while late:
            path_of_late, raw = late.popitem()
            path_of_late.write_bytes(raw)
            if not late:
                imaging.forget(uid)
        return real(path, **k)
    monkeypatch.setattr(imaging.pydicom, "dcmread", dcmread)
    assert len(imaging.get_index(uid)) == 4 == len(imaging.get_index(uid))
    assert imaging.get_index(uid) is imaging.get_index(uid)


def test_an_image_that_is_in_use_is_left_out_of_what_is_shown(mv, monkeypatch):
    """But not of where something is stored by its place: every one after it would be another image."""
    uid = _mr(mv, phantom(shape=(4, 16, 16)))
    names = [p.name for p in sorted(config.LIBRARY_DIR.rglob("*.dcm"))]
    readings = in_use(monkeypatch, names[1], {1, 2, 3})
    assert [p.name for p, _ in imaging.get_index(uid).entries] == [names[0], *names[2:]]
    with pytest.raises(OSError, match="can't be read just now"):
        imaging.complete_index(uid)
    assert len(imaging.get_index(uid)) == 3 and len(readings) == 2       # not read again for every picture
    with pytest.raises(OSError):
        imaging.complete_index(uid)
    assert [p.name for p, _ in imaging.complete_index(uid).entries] == names and len(readings) == 4
    assert imaging.get_index(uid) is imaging.complete_index(uid)


@pytest.mark.parametrize("said, images", [
    ("1", 1), ("0", 1), ("-3", 1), ("240", 240), ("100000", 100_000), ("100001", 1), ("1000000000", 1), ("", 1), ("abc", 1),
    ("1.5", 1), ("1\\2", 1)])
def test_how_many_images_are_in_a_file(said, images):
    ds = pydicom.Dataset()
    ds[0x00280008] = pydicom.dataelem.RawDataElement(pydicom.tag.Tag(0x00280008), "IS", len(said), said.encode(), 0, False, True)
    assert imaging._frames(ds) == images and imaging._frames(pydicom.Dataset()) == 1


def test_ds_values_fit_16_chars(mv):
    _mr(mv, phantom(shape=(3, 16, 16)), origin=(1 / 3, 2 / 3, 1 / 7), spacing=(1 / 3, 0.7, 0.7),
        direction=np.eye(3) * 0.7071067811865476)
    ds = pydicom.dcmread(next(config.LIBRARY_DIR.rglob("*.dcm")))
    for kw in ("ImagePositionPatient", "ImageOrientationPatient", "PixelSpacing",
               "SliceThickness", "RescaleSlope", "RescaleIntercept"):
        v = ds[kw].value
        for x in (v if hasattr(v, "__len__") else [v]):
            assert len(str(x)) <= 16, (kw, x)


def test_xray_cr_single_slice(mv):
    img = phantom(shape=(1, 64, 80))[0:1]
    uid = _mr(mv, img, uid="9.9", modality="CR", spacing=(1.0, 0.2, 0.2))
    ds = pydicom.dcmread(next(config.LIBRARY_DIR.rglob("*.dcm")))
    assert ds.Modality == "CR" and "ImagePositionPatient" not in ds
    assert "ImageOrientationPatient" not in ds
    assert [float(v) for v in ds.PixelSpacing] == [0.2, 0.2]
    assert len(imaging.get_index(uid)) == 1
    arr, _ = imaging.get_image(uid, 0)
    assert arr.shape == (64, 80)
    assert np.abs(arr - img[0]).max() <= (img.max() - img.min()) / 65535.0 + 1e-3


def test_extra_sets_and_deletes_tags(mv):
    _mr(mv, phantom(shape=(2, 16, 16)),
        extra={"ViewPosition": "PA", "ImagePositionPatient": None, "SliceThickness": None})
    for f in config.LIBRARY_DIR.rglob("*.dcm"):
        ds = pydicom.dcmread(f)
        assert ds.ViewPosition == "PA"
        assert "ImagePositionPatient" not in ds
        assert "SliceThickness" not in ds


def test_store_json_update_and_delete(mv):
    add_scans("R", "E1", "E2")
    sid = store.create_set("brain", "R", ["E1", "E2"], "same", "t1")
    store.update_member(sid, "E1", info={"a": [1, 2]}, status="done", auto_quality=0.8)
    m = store.get_set(sid)["members"]
    assert m[0]["info"] == {"a": [1, 2]} and m[0]["status"] == "done" and m[1]["info"] is None
    r = store.create_report(1, "x")
    iid = store.add_item(r, set_id=sid, earlier_series_uids=["E1", "E2"])
    assert store.get_report(r)["items"][0]["earlier_series_uids"] == ["E1", "E2"]
    d = config.RESULTS_DIR / "compare" / str(sid)
    d.mkdir(parents=True)
    (d / "x.npy").write_bytes(b"1")
    store.delete_set(sid)
    assert store.get_set(sid) is None and not d.exists()
