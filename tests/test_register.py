import math

import numpy as np
import pytest
import SimpleITK as sitk

from conftest import phantom, write_series
from medvault.compare.register import (canonical_grid, coverage, edge_ncc, edge_quality,
                                       inplane_slice,
                                       map_slices, ncc, register, resample)
from medvault.compare.store import QUALITY_THRESHOLD
from medvault.compare.volume import head_mask, load_volume


def _img(arr, spacing, origin=None, direction=None):
    """sitk image from a numpy array ([z, y, x] or [y, x]); spacing is given as (x, y[, z])."""
    img = sitk.GetImageFromArray(np.asarray(arr, np.float32))
    img.SetSpacing(tuple(float(s) for s in spacing))
    if origin is not None:
        img.SetOrigin(tuple(float(o) for o in origin))
    if direction is not None:
        img.SetDirection(tuple(float(d) for d in np.asarray(direction, float).ravel()))
    return img


def _center(img):
    return img.TransformContinuousIndexToPhysicalPoint([(n - 1) / 2 for n in img.GetSize()])


def _mask_points(img, mask, n, seed=0):
    """n random physical points at head-mask voxels of img."""
    idx = np.argwhere(sitk.GetArrayViewFromImage(mask) > 0)  # [.., z, y, x]
    pick = idx[np.random.default_rng(seed).choice(len(idx), n, replace=False)]
    return [img.TransformIndexToPhysicalPoint([int(v) for v in p[::-1]]) for p in pick]


def _mean_error(tx_est, tx_true, pts):
    return float(np.mean([np.linalg.norm(np.subtract(tx_est.TransformPoint(p), tx_true.TransformPoint(p)))
                          for p in pts]))


def _phantom15(seed=0, origin=(0.0, 0.0, 0.0)):
    """3D phantom at 1.5 mm, lightly smoothed (sigma 1 mm) like real partial-volume edges. The
    raw step-edged phantom caps NCC at ~0.89 even with the TRUE transform, purely from the two
    linear interpolations (making the earlier copy, then resampling it back)."""
    img = _img(phantom(shape=(64, 64, 64), spacing=(1.5, 1.5, 1.5), seed=seed), (1.5, 1.5, 1.5),
               origin=origin)
    return sitk.SmoothingRecursiveGaussian(img, 1.0)


def test_recovers_known_rigid_transform():
    ref = _phantom15(0, origin=(-47.25, -40.0, -30.0))
    # sitk.Resample's transform maps OUTPUT points -> INPUT points: earlier(q) = ref(T(q)).
    t = sitk.Euler3DTransform(_center(ref), 0.0, 0.0, math.radians(6.0), (5.0, -3.0, 4.0))
    earlier = sitk.Resample(ref, ref, t, sitk.sitkLinear, 0.0, sitk.sitkFloat32)
    truth = t.GetInverse()  # a reference point p shows up at earlier point T^-1(p)

    ref_mask, mov_mask = head_mask(ref), head_mask(earlier)
    tx = register(ref, earlier, ref_mask, mov_mask)

    err = _mean_error(tx, truth, _mask_points(ref, ref_mask, 1000))
    m = sitk.GetArrayFromImage(ref_mask) > 0
    q = ncc(sitk.GetArrayFromImage(resample(earlier, ref, tx)), sitk.GetArrayFromImage(ref), m)
    q_before = ncc(sitk.GetArrayFromImage(resample(earlier, ref)), sitk.GetArrayFromImage(ref), m)
    print(f"rigid: mean point error {err:.3f} mm, ncc {q:.4f} (unregistered {q_before:.4f})")
    assert err < 1.5
    assert q > 0.9 and q > q_before


def _neck15():
    """A neck-like phantom on the same 64^3 1.5 mm grid as _phantom15: a soft-tissue cylinder
    along z with a posterior column of bright 'vertebral bodies' and a dark anterior 'airway'."""
    n, sp = 64, 1.5
    z, y, x = np.meshgrid(*[(np.arange(n) - (n - 1) / 2) * sp] * 3, indexing="ij")
    vol = np.zeros((n, n, n), np.float32)
    vol[(x / 30) ** 2 + (y / 26) ** 2 <= 1] = 700
    vol[(x / 4) ** 2 + ((y + 14) / 4) ** 2 <= 1] = 50           # airway
    for zc in np.arange(-40, 41, 13.0):                          # vertebral bodies + discs
        vol[(x / 9) ** 2 + ((y - 6) / 7) ** 2 + ((z - zc) / 5) ** 2 <= 1] = 1400
    vol[(x / 3) ** 2 + ((y - 17) / 3) ** 2 <= 1] = 250          # spinal canal
    return sitk.SmoothingRecursiveGaussian(_img(vol, (sp, sp, sp)), 1.0)


def test_unrelated_volumes_score_low():
    # The user pairs a brain with a neck scan: registration finishes, but the edges don't match.
    # (A shifted copy of the same head phantom with part of it cut away is NOT unrelated for the
    # edge metric: the overlapping anatomy really is aligned and the missing part is featureless.)
    ref = _phantom15(0)
    other = _neck15()
    ref_mask = head_mask(ref)
    tx = register(ref, other, ref_mask, head_mask(other))
    warped = sitk.GetArrayFromImage(resample(other, ref, tx))
    m = sitk.GetArrayFromImage(ref_mask) > 0
    q = edge_ncc(sitk.GetArrayFromImage(ref), warped, m, ref.GetSpacing(),
                 valid=coverage(other, ref, tx))
    print(f"unrelated: edge ncc {q:.4f} (intensity {ncc(sitk.GetArrayFromImage(ref), warped, m):.4f})")
    assert q < QUALITY_THRESHOLD


def _shifted(img, mm):
    return sitk.Resample(img, img, sitk.TranslationTransform(3, (float(mm), 0.0, 0.0)),
                         sitk.sitkLinear, 0.0, sitk.sitkFloat32)


def test_edge_ncc_aligned_high_shifted_low():
    ref = _phantom15(0)
    a = sitk.GetArrayFromImage(ref)
    m = sitk.GetArrayFromImage(head_mask(ref)) > 0
    sp = ref.GetSpacing()
    # a different "scanner": contrast inverted between tissues, plus a global scale and offset
    other = np.where(a > 1000, 400.0, np.where(a > 500, 900.0, a)).astype(np.float32) * 1.7 + 50
    other = sitk.GetArrayFromImage(sitk.SmoothingRecursiveGaussian(sitk.GetImageFromArray(other), 1.0))
    q0 = edge_ncc(a, a, m, sp)
    q_vendor = edge_ncc(a, other, m, sp)
    q3 = edge_ncc(a, sitk.GetArrayFromImage(_shifted(ref, 3)), m, sp)
    q6 = edge_ncc(a, sitk.GetArrayFromImage(_shifted(ref, 6)), m, sp)
    print(f"edge ncc: same {q0:.3f} other-contrast {q_vendor:.3f} 3mm {q3:.3f} 6mm {q6:.3f}")
    assert q0 > 0.999
    assert q_vendor > QUALITY_THRESHOLD
    assert q0 > q3 > q6 and q6 < QUALITY_THRESHOLD


def test_edge_ncc_ignores_outside_coverage():
    # the earlier scan covers only part of the head: the edge of its field of view must not count
    ref = _phantom15(0)
    a = sitk.GetArrayFromImage(ref)
    m = sitk.GetArrayFromImage(head_mask(ref)) > 0
    part = a.copy()
    part[:24] = 0
    valid = np.ones(a.shape, bool)
    valid[:24] = False
    assert edge_ncc(a, part, m, ref.GetSpacing(), valid=valid) > 0.99
    assert edge_ncc(a, part, m, ref.GetSpacing()) < edge_ncc(a, part, m, ref.GetSpacing(), valid=valid)


def test_edge_quality_reports_coverage():
    ref = _phantom15(0)
    a = sitk.GetArrayFromImage(ref)
    m = sitk.GetArrayFromImage(head_mask(ref)) > 0
    valid = np.zeros(a.shape, bool)
    valid[44:] = True  # older data only over the top of the head
    q, cov = edge_quality(a, a, m, ref.GetSpacing(), valid=valid)
    assert q > 0.99 and 0.0 < cov < 0.5
    q, cov = edge_quality(a, a, m, ref.GetSpacing())
    assert cov == 1.0


def test_sliver_of_coverage_reads_may_be_off():
    # ~70% of the head has no older coverage and the older copy is slightly misaligned (1.5 mm):
    # the sliver it does cover can score well, but the pair must still read "may be off"
    from medvault.compare import store
    ref = _phantom15(0)
    a = sitk.GetArrayFromImage(ref)
    m = sitk.GetArrayFromImage(head_mask(ref)) > 0
    old = sitk.GetArrayFromImage(_shifted(ref, 1.5))
    valid = np.zeros(a.shape, bool)
    zs = np.where(m.any(axis=(1, 2)))[0]
    valid[zs[0] + int(0.7 * (zs[-1] - zs[0])):] = True  # only the top ~30% of the head
    old[~valid] = 0
    q, cov = edge_quality(a, old, m, ref.GetSpacing(), valid=valid)
    print(f"sliver: edge ncc {q:.3f}, coverage {cov:.3f}")
    assert q > store.QUALITY_THRESHOLD and cov < store.COVERAGE_FLOOR
    member = {"user_quality": None, "auto_quality": q,
              "info": {"quality_metric": "edge_ncc", "coverage": cov}}
    assert store.quality_state(member) == "may_be_off"
    assert store.quality_state({**member, "user_quality": "good"}) == "good"


def test_edge_ncc_inplane_and_shapes():
    a = _phantom15(0)
    arr = sitk.GetArrayFromImage(a)
    m = sitk.GetArrayFromImage(head_mask(a)) > 0
    assert edge_ncc(arr, arr, m, (1.0, 1.0, 5.0), inplane=True) > 0.999
    with pytest.raises(ValueError, match="shapes"):
        edge_ncc(arr, arr[:-1], m, (1.0, 1.0, 1.0))


def test_coverage_marks_field_of_view():
    ref = _phantom15(0)
    small = sitk.RegionOfInterest(ref, (64, 64, 32), (0, 0, 0))
    cov = coverage(small, ref)
    assert cov[:32].all() and not cov[32:].any()


def test_register_2d_similarity():
    sp = 0.7
    ref = _img(phantom(shape=(1, 200, 200), spacing=(1.0, 1.0, 1.0), seed=3)[0], (sp, sp))
    ref = sitk.SmoothingRecursiveGaussian(ref, 1.0)  # see _phantom15: step edges are unrealistic
    t = sitk.Similarity2DTransform(1.0, math.radians(3.0), (6 * sp, -6 * sp), _center(ref))
    earlier = sitk.Resample(ref, ref, t, sitk.sitkLinear, 0.0, sitk.sitkFloat32)
    ref_mask = head_mask(ref)
    tx = register(ref, earlier, ref_mask, head_mask(earlier))
    assert tx.GetDimension() == 2
    err_px = _mean_error(tx, t.GetInverse(), _mask_points(ref, ref_mask, 1000)) / sp
    print(f"2d: mean point error {err_px:.3f} px")
    assert err_px < 1.0


def test_ncc_basics():
    rng = np.random.default_rng(0)
    a = rng.normal(size=(10, 10))
    m = np.ones_like(a, bool)
    assert abs(ncc(a, 3 * a + 7, m) - 1.0) < 1e-9
    assert abs(ncc(a, -a, m) + 1.0) < 1e-9
    assert ncc(a, np.ones_like(a), m) == 0.0
    assert ncc(a, a, np.zeros_like(m)) == 0.0


def test_canonical_grid_orientation(mv):
    # Patient (LPS) space: x -> Left, y -> Posterior, z -> Superior.
    # Head ellipsoid, an ANTERIOR blob (low y), a patient-RIGHT blob (low x), a SUPERIOR blob (high z).
    anterior, right, superior = (0.0, -40.0, 0.0), (-35.0, 0.0, 0.0), (0.0, 0.0, 40.0)
    rowdir, coldir, normal = np.array([0, 1, 0.]), np.array([0, 0, 1.]), np.array([1, 0, 0.])
    origin = np.array([-60.0, -80.0, -70.0])
    nk, nj, ni, sk = 60, 140, 160, 2.0  # sagittal slices along x (2 mm); rows along z, cols along y
    k, j, i = np.meshgrid(np.arange(nk), np.arange(nj), np.arange(ni), indexing="ij")
    p = (origin[:, None, None, None] + i * rowdir[:, None, None, None] + j * coldir[:, None, None, None]
         + k * sk * normal[:, None, None, None])
    x, y, z = p

    def ball(c, r):
        return (x - c[0]) ** 2 + (y - c[1]) ** 2 + (z - c[2]) ** 2 <= r * r

    vol = np.zeros((nk, nj, ni), np.float32)
    vol[(x / 55) ** 2 + (y / 70) ** 2 + (z / 62) ** 2 <= 1] = 800
    vol[ball(anterior, 8)] = 1500
    vol[ball(right, 8)] = 300
    vol[ball(superior, 8)] = 1200
    write_series(mv, study_uid="ST1", series_uid="SAG", study_date="20240101", study_desc="Brain",
                 series_desc="sag t1", volume=vol, spacing=(sk, 1.0, 1.0), origin=origin,
                 direction=np.stack([rowdir, coldir, normal], axis=1))
    img = load_volume("SAG")
    assert np.allclose(np.array(img.GetDirection()).reshape(3, 3), np.stack([rowdir, coldir, normal], 1))

    grid = canonical_grid(img)
    assert grid.GetDirection() == (1, 0, 0, 0, 1, 0, 0, 0, 1)
    assert grid.GetSpacing() == (1.0, 1.0, 1.0)
    # covers the reference's physical bounding box
    lo, hi = origin, origin + np.array([(nk - 1) * sk, ni - 1, nj - 1])
    g0 = np.array(grid.GetOrigin())
    g1 = np.array(grid.TransformIndexToPhysicalPoint([n - 1 for n in grid.GetSize()]))
    assert np.all(g0 <= lo + 1e-6) and np.all(g1 >= hi - 1e-6)

    arr = sitk.GetArrayFromImage(resample(img, grid))  # [z, y, x]
    nz, ny, nx = arr.shape

    def idx(pt):
        return np.round(np.subtract(pt, g0)).astype(int)  # (ix, iy, iz) on the 1 mm identity grid

    def centroid(plane, value):
        rr, cc = np.nonzero(np.abs(plane - value) < 60)
        assert len(rr) > 50
        return rr.mean(), cc.mean()

    # axial = arr[i]: anterior at the top (low row), patient right at low column
    ax = arr[idx((0, 0, 0))[2]]
    r_ant, c_ant = centroid(ax, 1500)
    r_rt, c_rt = centroid(ax, 300)
    assert r_ant < ny / 2 and abs(r_ant - idx(anterior)[1]) <= 1.5 and abs(c_ant - idx(anterior)[0]) <= 1.5
    assert c_rt < nx / 2 and abs(c_rt - idx(right)[0]) <= 1.5 and abs(r_rt - idx(right)[1]) <= 1.5
    # coronal = flipud(arr[:, i, :]): superior at the top, patient right at low column
    cor = np.flipud(arr[:, idx((0, 0, 0))[1], :])
    r_sup, _ = centroid(cor, 1200)
    assert r_sup < nz / 2 and abs(r_sup - (nz - 1 - idx(superior)[2])) <= 1.5
    # sagittal = flipud(arr[:, :, i]): superior at the top, anterior at low column
    sag = np.flipud(arr[:, :, idx((0, 0, 0))[0]])
    r_sup, _ = centroid(sag, 1200)
    _, c_ant = centroid(sag, 1500)
    assert r_sup < nz / 2 and c_ant < ny / 2


def _stacks(shift_mm=2.0):
    """Same 1 mm anatomy sampled as a 4 mm x 39 reference and a 5 mm x 25 earlier stack whose
    anatomy is shifted by shift_mm in z. Returns ref, earlier, the true ref->earlier transform."""
    hi = _img(phantom(shape=(170, 96, 96), spacing=(1.0, 1.0, 1.0), seed=0), (1, 1, 1),
              origin=(-47.5, -47.5, -84.5))

    def grid(n, s, z0):
        g = sitk.Image([96, 96, n], sitk.sitkFloat32)
        g.SetSpacing((1.0, 1.0, s))
        g.SetOrigin((-47.5, -47.5, z0))
        return g

    ref = sitk.Resample(hi, grid(39, 4.0, -76.0), sitk.Transform(), sitk.sitkLinear, 0.0, sitk.sitkFloat32)
    # earlier(q) = hi(q - shift): anatomy at reference point p appears at earlier point p + shift
    earlier = sitk.Resample(hi, grid(25, 5.0, -60.0), sitk.TranslationTransform(3, (0, 0, -shift_mm)),
                            sitk.sitkLinear, 0.0, sitk.sitkFloat32)
    return ref, earlier, sitk.TranslationTransform(3, (0.0, 0.0, shift_mm))


def test_map_slices_picks_acquired_slices():
    ref, earlier, tx = _stacks()
    ref_mask = sitk.GetArrayFromImage(head_mask(ref))
    rows = map_slices(ref, earlier, tx, ref_mask)
    assert len(rows) == 39
    idxs = [r["earlier_index"] for r in rows]
    assert all(isinstance(i, int) and 0 <= i < 25 for i in idxs)
    assert all(b >= a for a, b in zip(idxs, idxs[1:]))
    covered = 0
    for r, row in enumerate(rows):
        kz = (-76.0 + 4 * r + 2.0 - (-60.0)) / 5.0  # continuous earlier slice index of this slice
        if -0.5 <= kz <= 24.5:  # inside the earlier stack's coverage
            covered += 1
            assert row["earlier_index"] == int(np.floor(kz + 0.5))
            assert row["offset_mm"] <= 2.5 + 1e-6
            assert row["warn"] == (row["offset_mm"] > 2.5)
        else:  # the earlier stack is shorter (120 mm vs 152 mm): clamped and flagged
            assert row["earlier_index"] in (0, 24)
            assert row["offset_mm"] > 2.5 and row["warn"]
    assert covered >= 30
    print("offsets:", [round(r["offset_mm"], 2) for r in rows])


def test_inplane_slice_never_blends_slices():
    ref, earlier, _ = _stacks()
    const = np.repeat(np.arange(25, dtype=np.float32)[:, None, None], 96, 1).repeat(96, 2)
    stack = sitk.GetImageFromArray(const)
    stack.CopyInformation(earlier)
    # tilted about x so the continuous earlier z varies across each slice (trilinear would blend)
    tx = sitk.Euler3DTransform((0, 0, 0), math.radians(3.0), 0.0, math.radians(2.0), (1.5, -1.0, 2.0))
    ref_mask = sitk.GetArrayFromImage(head_mask(ref))
    rows = map_slices(ref, stack, tx, ref_mask)
    for aligned in (True, False):
        for r, row in enumerate(rows):
            out = inplane_slice(ref, stack, tx, r, row["earlier_index"], aligned)
            assert out.shape == (96, 96) and out.dtype == np.float32
            vals = out[ref_mask[r] > 0]
            if vals.size:
                assert np.all(vals == row["earlier_index"]), (r, aligned, np.unique(vals))


def test_register_rejects_too_few_slices():
    import pytest
    ref = _phantom15(0)
    for nz in (1, 3):
        thin = _img(phantom(shape=(nz, 64, 64), spacing=(1.5, 1.5, 1.5), seed=0), (1.5, 1.5, 1.5))
        with pytest.raises(ValueError, match="too few slices"):
            register(ref, thin, head_mask(ref), None)
        with pytest.raises(ValueError, match="too few slices"):
            register(thin, ref)


def test_inplane_slice_matches_sitk_geometry():
    """Pins the in-plane geometry (K_x vs K_y, reshape order) against sitk.Resample: non-square
    80x112 reference, oblique direction, anisotropic and different in-plane spacings, moving axes
    rotated in-plane relative to the reference, and an in-plane rigid transform, so every
    reference slice coincides with a moving slice (k* == r, offset 0)."""
    rot = np.array(sitk.VersorTransform((0.2, 0.1, 1.0), 0.3).GetMatrix()).reshape(3, 3)
    normal = rot[:, 2]
    ref = sitk.Image([112, 80, 8], sitk.sitkFloat32)  # array [8, 80, 112]
    ref.SetSpacing((0.8, 1.1, 4.0))
    ref.SetOrigin((-20.0, -15.0, -10.0))
    ref.SetDirection(rot.ravel().tolist())

    spin = np.array(sitk.VersorTransform(tuple(normal), 0.25).GetMatrix()).reshape(3, 3)
    mov_dir = spin @ rot  # same slice normal, in-plane axes rotated
    a = np.random.default_rng(0).random((8, 150, 130)).astype(np.float32)
    mov = sitk.SmoothingRecursiveGaussian(sitk.GetImageFromArray(a), 2.0)  # [8, 150, 130]
    mov.SetSpacing((0.9, 0.7, 4.0))
    mov.SetDirection(mov_dir.ravel().tolist())
    mov.SetOrigin(tuple(np.array(ref.GetOrigin()) - 20.0 * mov_dir[:, 0] - 15.0 * mov_dir[:, 1]))

    c = ref.TransformContinuousIndexToPhysicalPoint((55.5, 39.5, 3.0))
    tx = sitk.VersorRigid3DTransform()
    tx.SetCenter(c)
    tx.SetRotation(tuple(normal), 0.2)
    tx.SetTranslation(tuple(2.0 * rot[:, 0] - 1.5 * rot[:, 1]))

    gt = sitk.GetArrayFromImage(sitk.Resample(mov, ref, tx, sitk.sitkLinear, 0.0, sitk.sitkFloat32))
    inside = sitk.GetArrayFromImage(sitk.Resample(mov * 0 + 1, ref, tx, sitk.sitkNearestNeighbor,
                                                  0.0, sitk.sitkFloat32)) > 0
    rows = map_slices(ref, mov, tx, None)
    assert [r["earlier_index"] for r in rows] == list(range(8))
    assert max(r["offset_mm"] for r in rows) < 1e-6 and not any(r["warn"] for r in rows)
    for r in range(8):
        out = inplane_slice(ref, mov, tx, r, rows[r]["earlier_index"], True)
        assert out.shape == (80, 112)
        valid = inside[r]
        assert valid.sum() > 0.5 * valid.size
        diff = float(np.abs(out - gt[r])[valid].max())
        print(f"slice {r}: valid {valid.mean():.2f}, max abs diff vs sitk {diff:.2e}")
        assert diff < 1e-4
