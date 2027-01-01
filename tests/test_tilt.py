"""CTs taken with the gantry tilted: the table moves straight up while the slices lean, so each slice sits a little
to the side of the one before. Everything made of the whole stack has to follow the headers, not a straight pile."""
import json

import numpy as np
import pydicom
import pytest
import SimpleITK as sitk

from conftest import write_series
from medvault import analysis, config, db, imaging, stack, volume3d
from medvault.compare.volume import load_volume
from medvault.importer import _safe
from medvault.measure import volume as grow
from test_volume3d import fake_totalseg  # noqa: F401  (a fixture)

NZ, N, STEP, PX = 40, 90, 3.0, 1.5
BALL_R, SPOT_R = 32.0, 8.0
SPOT = np.array([15.0, 8.0, 42.0])      # a small bright ball near the top
LIVER, KIDNEY = 60, 150                 # what the fake TotalSegmentator knows them by


def _ct(mv, deg, uid="1.2.3", up=None):
    t = np.radians(deg)
    row, col = np.array([1.0, 0, 0]), np.array([0, np.cos(t), np.sin(t)])
    z = (np.arange(NZ) - (NZ - 1) / 2) * STEP if up is None else np.asarray(up, float)
    first = np.outer(z, [0, 0, 1.0]) - (row + col) * PX * (N - 1) / 2
    j, i = np.meshgrid(np.arange(N), np.arange(N), indexing="ij")
    at = first[:, None, None] + (i[..., None] * PX * row + j[..., None] * PX * col)[None]
    vol = np.full((NZ, N, N), -1000.0, np.float32)
    vol[(at ** 2).sum(-1) < BALL_R ** 2] = LIVER
    vol[((at - SPOT) ** 2).sum(-1) < SPOT_R ** 2] = KIDNEY
    write_series(mv, study_uid="1.2", series_uid=uid, study_date="20250101", study_desc="CT HEAD", series_desc="Head",
                 volume=vol, spacing=(STEP, PX, PX), direction=np.stack([row, col, np.cross(row, col)], 1), modality="CT",
                 extra={"RescaleSlope": 1, "RescaleIntercept": -1000})
    for k, f in enumerate(_files(uid)):
        ds = pydicom.dcmread(str(f))
        ds.ImagePositionPatient = [round(float(v), 6) for v in first[k]]
        ds.PixelData = (vol[k] + 1000).astype(np.uint16).tobytes()
        ds.save_as(str(f))
    imaging._index_cache.clear()
    return uid


def _files(uid):
    return sorted((config.LIBRARY_DIR / _safe("1.2") / _safe(uid)).glob("*.dcm"))


def _off_mm(img, files):
    """The most any slice's bright voxels are away from where its header puts them."""
    a, worst = sitk.GetArrayFromImage(img), 0.0
    for k, f in enumerate(files):
        ds = pydicom.dcmread(str(f))
        own = np.argwhere(ds.pixel_array == LIVER + 1000)
        if not len(own):
            continue
        (j, i), (y, x) = own[0], np.argwhere(a[k] == LIVER)[0]
        row, col = np.reshape(np.array(ds.ImageOrientationPatient, float), (2, 3))
        true = np.array(ds.ImagePositionPatient, float) + i * PX * row + j * PX * col
        worst = max(worst, float(np.linalg.norm(true - img.TransformIndexToPhysicalPoint((int(x), int(y), k)))))
    return worst


def _ml(img):
    return float((sitk.GetArrayViewFromImage(img) == LIVER).sum()) * np.prod(img.GetSpacing()) / 1000


@pytest.mark.parametrize("deg", [10, -20])
def test_every_slice_is_where_its_header_puts_it(mv, deg):
    uid = _ct(mv, deg)
    names = analysis._to_nifti(uid, mv / "ct.nii.gz")
    for img in (sitk.ReadImage(str(mv / "ct.nii.gz")), load_volume(uid)):
        assert _off_mm(img, names) < PX * 0.75      # half a pixel each way
        assert img.GetSpacing()[2] == pytest.approx(STEP * np.cos(np.radians(deg)), abs=1e-3)
        assert _ml(img) == pytest.approx(4 / 3 * np.pi * BALL_R ** 3 / 1000, rel=0.01)


def test_a_straight_scan_is_left_as_it_was(mv):
    files = _files(_ct(mv, 0))
    reader = sitk.ImageSeriesReader()
    reader.SetFileNames([str(f) for f in files])
    a, b = reader.Execute(), stack.read(files)
    assert a.GetSize() == b.GetSize() and a.GetDirection() == b.GetDirection()
    assert a.GetOrigin() == b.GetOrigin() and a.GetSpacing() == b.GetSpacing()
    assert np.array_equal(sitk.GetArrayFromImage(a), sitk.GetArrayFromImage(b))
    assert stack.tilted(files) is None and stack.moves(files) is None


def test_a_tilt_too_small_to_move_a_pixel_is_no_tilt(mv):
    files = _files(_ct(mv, 0.6))        # 1.2 mm from the first slice to the last
    for f in files:
        ds = pydicom.dcmread(str(f))
        ds.PixelSpacing = [3, 3]
        ds.save_as(str(f))
    assert stack.tilted(files) is None and stack.moves(files) is None       # or it would be made again every time


def test_organs_and_the_overlay_of_a_tilted_scan(mv, fake_totalseg):  # noqa: F811
    uid = _ct(mv, 15)
    analysis.totalseg_series(uid, profile_id=1)
    found = json.loads(db.one("SELECT content FROM findings WHERE series_uid=? AND kind='totalseg'", (uid,))["content"])
    liver = next(s for s in found["structures"] if s["name"] == "liver")
    assert liver["volume_ml"] == pytest.approx(4 / 3 * np.pi * BALL_R ** 3 / 1000, rel=0.01)
    shown = np.load(volume3d._dir(uid) / "overlay.npz")
    number = next(int(s.split(":")[0]) for s in shown["names"] if s.endswith(":liver"))
    for i, (path, _) in enumerate(imaging.get_index(uid).entries):
        assert np.array_equal(shown["labels"][i] == number, pydicom.dcmread(str(path)).pixel_array == LIVER + 1000)
    assert volume3d.ensure_labels(uid)


def test_measuring_from_a_click_starts_where_the_click_was(mv):
    g = grow.grow(_ct(mv, 15), SPOT.tolist(), 40)
    assert g["seed_mean"] == pytest.approx(KIDNEY)
    assert g["volume_ml"] == pytest.approx(4 / 3 * np.pi * SPOT_R ** 3 / 1000, rel=0.1)


def test_a_leaning_volume_from_before_is_made_again(mv, fake_totalseg, monkeypatch):  # noqa: F811
    uid = _ct(mv, 15)
    with monkeypatch.context() as m:        # as it was: no slice is moved
        m.setattr(stack, "moves", lambda files: None)
        plain = volume3d.ensure_volume(uid)
        assert _off_mm(sitk.ReadImage(str(plain)), _files(uid)) > 5
        analysis.totalseg_series(uid, profile_id=1)
    with pytest.raises(volume3d.LabelsRefused, match="Analyse the scan again"):
        volume3d.ensure_labels(uid)
    assert _off_mm(sitk.ReadImage(str(volume3d.ensure_volume(uid))), _files(uid)) < PX * 0.75
    analysis.totalseg_series(uid, profile_id=1)
    assert volume3d.ensure_labels(uid)


def test_no_organ_sizes_for_a_scan_with_missing_slices(mv, fake_totalseg):  # noqa: F811
    z = np.arange(NZ) * STEP
    uid = _ct(mv, 0, up=np.where(np.arange(NZ) >= 20, z + 5 * STEP, z))
    analysis.totalseg_series(uid, profile_id=1)
    found = json.loads(db.one("SELECT content FROM findings WHERE series_uid=? AND kind='totalseg'", (uid,))["content"])
    assert "uneven" in found["error"] and "structures" not in found
