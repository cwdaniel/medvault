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


def test_match_intensity_keeps_background_at_reference_background():
    # Background (outside the mask, 0) must not be lifted to grey through the 1st-percentile anchor.
    ref = phantom()
    ref_bg = ref.copy()
    ref_bg[ref == 0] = 7.0  # the reference background level
    mov = ref * 1.7 + 120
    mov[ref == 0] = 0.0
    m = ref > 0
    out = match_intensity(mov, m, ref_bg, m)
    assert np.allclose(out[~m], 7.0, atol=1e-3)
    assert abs(np.median(out[m]) - np.median(ref[m])) / np.median(ref[m]) < 0.02
    # global max -> global max, and the mapping stays monotonic
    assert out.max() == pytest.approx(ref_bg.max(), rel=1e-5)
    order = np.argsort(mov.ravel(), kind="stable")
    assert (np.diff(out.ravel()[order]) >= -1e-3).all()


def test_match_anchors_dedupe():
    # a constant masked region (all quantiles equal) must still give an increasing x for interp
    ref = np.zeros((4, 8, 8), np.float32)
    ref[:, 2:6, 2:6] = 500
    mov = ref * 2
    mx, rx = volume.match_anchors(mov, mov > 0, ref, ref > 0)
    assert (np.diff(mx) > 0).all() and (np.diff(rx) >= 0).all()
    out = volume.apply_anchors(mov, mx, rx)
    assert np.allclose(out, ref)


@pytest.mark.parametrize("scale, label, factor", [(1.0e-6, "1", 1.0e6), (1.0e-3, "1e-3", 1.0e3),
                                                  (1.0, "1e-6", 1.0)])
def test_adc_units_detected_per_series(scale, label, factor):
    # phantom values 300..1500 are ADC in x10^-6 mm2/s; the same tissue stored in other units
    ph = phantom()
    m = ph > 0
    assert volume.adc_units(ph * scale, m) == (label, factor)


def test_adc_units_ignore_zero_voxels_in_mask():
    # a mask that is mostly zero-valued voxels (e.g. masked-out background inside the head mask)
    # must not drag the 99th percentile down into the wrong unit
    arr = np.zeros((10, 20, 20), np.float32)
    arr[0, 0, :2] = 1000.0  # 0.05% of the mask is tissue, the rest is 0
    assert volume.adc_units(arr, np.ones(arr.shape, bool)) == ("1e-6", 1.0)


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


def _series_path(uid):
    from medvault import db
    from pathlib import Path
    return sorted(Path(db.one("SELECT path FROM series WHERE series_uid=?", (uid,))["path"]).glob("*.dcm"))


def _xray(mv, uid="X1", **kw):
    write_series(mv, study_uid="ST1", series_uid=uid, study_date="20240101", study_desc="Chest",
                 series_desc="PA", volume=phantom()[20][None], spacing=(1.0, 0.5, 0.7),
                 modality="CR", **kw)


def test_rescale_applied_matches_viewer(mv):
    _write(mv, vol=phantom() * 3 - 50)
    arr = sitk.GetArrayFromImage(load_volume("S1"))
    entries = imaging.get_index("S1").entries
    for k in (0, 17, 39):
        path = _series_path("S1")[k]  # file k sits at z = 4k
        vi = [i for i, (p, _) in enumerate(entries) if p == path][0]
        assert np.allclose(arr[k], imaging.get_image("S1", vi)[0], atol=1e-3)


def test_multiframe_rejected(mv):
    _write(mv)
    for f in _series_path("S1")[:1]:
        ds = pydicom.dcmread(str(f))
        ds.NumberOfFrames = 2
        ds.PixelData = ds.PixelData * 2
        ds.save_as(str(f))
    imaging._index_cache.clear()
    with pytest.raises(GeometryError, match="multi-frame"):
        load_volume("S1")


def test_duplicate_positions_raise(mv):
    _write(mv)
    f = _series_path("S1")[5]
    ds = pydicom.dcmread(str(f))
    ds.ImagePositionPatient = [0, 0, 24]  # same as slice 6
    ds.save_as(str(f))
    imaging._index_cache.clear()
    with pytest.raises(GeometryError, match="T1 test"):
        load_volume("S1")


def test_missing_orientation_raises(mv):
    _write(mv, extra={"ImageOrientationPatient": None})
    with pytest.raises(GeometryError, match="T1 test"):
        load_volume("S1")


def test_xray_spacing_fallbacks(mv):
    _xray(mv, "A", extra={"PixelSpacing": None, "ImagerPixelSpacing": [0.2, 0.3]})
    assert load_volume("A").GetSpacing() == pytest.approx((0.3, 0.2))
    _xray(mv, "B", extra={"PixelSpacing": None})
    assert load_volume("B").GetSpacing() == pytest.approx((1.0, 1.0))


def test_2d_head_mask_and_n4(mv):
    _xray(mv)
    img = load_volume("X1")
    m = head_mask(img)
    assert m.GetDimension() == 2 and sitk.GetArrayFromImage(m).any()
    out = n4(img, m)
    assert out.GetSize() == img.GetSize()


def test_monochrome1_xray_is_not_inverted(mv):
    _xray(mv, "M2")
    _xray(mv, "M1", extra={"PhotometricInterpretation": "MONOCHROME1"})
    a = sitk.GetArrayFromImage(load_volume("M2"))
    b = sitk.GetArrayFromImage(load_volume("M1"))
    # same stored pixels, MONOCHROME1 label -> must come out inverted (bright = dense restored)
    assert np.corrcoef(a.ravel(), b.ravel())[0, 1] < -0.99


def test_empty_and_constant_guards():
    with pytest.raises(GeometryError, match="no head"):
        head_mask(_img(np.full((8, 16, 16), 5.0)))
    ref = phantom()
    with pytest.raises(ValueError, match="empty mask"):
        match_intensity(ref, np.zeros(ref.shape, bool), ref, ref > 0)
    with pytest.raises(ValueError, match="shapes"):
        match_intensity(ref, np.ones((2, 2), bool), ref, ref > 0)


def test_n4_thin_volume():
    ph = phantom(shape=(3, 48, 48))
    img = _img(ph)
    out = n4(img, head_mask(img))
    assert out.GetSize() == img.GetSize()
