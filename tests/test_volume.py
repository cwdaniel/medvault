import numpy as np
import pydicom
import pytest
import SimpleITK as sitk

from conftest import phantom, write_series
from medvault import imaging
from medvault.compare import volume
from medvault.compare.volume import GeometryError, load_volume, head_mask, n4, match_intensity


def _write(mv, uid="S1", vol=None, **kw):
    vol = phantom() if vol is None else vol
    write_series(mv, study_uid="ST1", series_uid=uid, study_date="20240101", study_desc="Brain",
                 series_desc="T1 test", volume=vol, spacing=(4.0, 1.0, 1.0), **kw)
    return vol


def test_load_volume_orders_by_position(mv):
    vol = _write(mv)
    nz = vol.shape[0]
    from medvault import db
    sdir = db.one("SELECT path FROM series WHERE series_uid=?", ("S1",))["path"]
    from pathlib import Path
    for f in Path(sdir).glob("*.dcm"):
        ds = pydicom.dcmread(str(f))
        ds.InstanceNumber = nz - int(ds.InstanceNumber) + 1  # reversed
        ds.save_as(str(f))
    imaging._index_cache.clear()
    img = load_volume("S1")
    arr = sitk.GetArrayFromImage(img)
    assert arr.dtype == np.float32 and arr.shape == vol.shape
    for k in (0, 10, 39):
        assert np.abs(arr[k] - vol[k]).max() < 0.05 * vol.max()
        assert abs(img.TransformIndexToPhysicalPoint((0, 0, k))[2] - 4.0 * k) < 1e-3


def test_missing_geometry_raises(mv):
    _write(mv, extra={"ImagePositionPatient": None})
    with pytest.raises(GeometryError):
        load_volume("S1")


def test_uneven_gaps_raise(mv):
    _write(mv)
    from medvault import db
    from pathlib import Path
    sdir = db.one("SELECT path FROM series WHERE series_uid=?", ("S1",))["path"]
    f = sorted(Path(sdir).glob("*.dcm"))[20]
    ds = pydicom.dcmread(str(f))
    ds.ImagePositionPatient = [0, 0, 80 + 2.0]
    ds.save_as(str(f))
    imaging._index_cache.clear()
    with pytest.raises(GeometryError, match="T1 test"):
        load_volume("S1")


def test_xray_is_2d(mv):
    write_series(mv, study_uid="ST1", series_uid="X1", study_date="20240101", study_desc="Chest",
                 series_desc="PA", volume=phantom()[20][None], spacing=(1.0, 0.5, 0.7), modality="CR")
    img = load_volume("X1")
    assert img.GetDimension() == 2
    assert img.GetSpacing() == pytest.approx((0.7, 0.5))


def test_head_mask_covers_phantom():
    ph = phantom()
    m = sitk.GetArrayFromImage(head_mask(_img(ph))) > 0
    t = ph > 0
    dice = 2 * (m & t).sum() / (m.sum() + t.sum())
    assert dice >= 0.9


def _img(arr):
    img = sitk.GetImageFromArray(arr.astype(np.float32))
    img.SetSpacing((1.0, 1.0, 4.0))
    return img


def test_match_intensity_removes_global_scale():
    ref = phantom()
    mov = ref * 1.7 + 120
    m = ref > 0
    out = match_intensity(mov, m, ref, m)
    a, b = np.median(out[m]), np.median(ref[m])
    assert abs(a - b) / b < 0.02


def test_n4_flattens_bias():
    ph = phantom()
    ramp = np.linspace(0.6, 1.4, ph.shape[2], dtype=np.float32)[None, None, :]
    biased = ph * ramp
    img = _img(biased)
    mask = head_mask(img)
    out = sitk.GetArrayFromImage(n4(img, mask))
    region = ph == 800
    cv = lambda a: a[region].std() / a[region].mean()
    assert cv(out) <= 0.5 * cv(biased)
