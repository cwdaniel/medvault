"""Rigid registration (3D Euler / 2D similarity), edge-NCC quality, canonical 1 mm LPS grid, and the
2D-stack slice mapping (nearest *acquired* earlier slice, transformed in-plane only).

Conventions (later tasks rely on them):
- ``register(fixed, moving, ...)`` returns a transform mapping FIXED physical points to MOVING
  physical points, so ``resample(moving, fixed_or_grid, tx)`` puts the moving image onto the
  reference.
- ``canonical_grid(ref)`` arrays are ``[z, y, x]`` with x -> patient Left, y -> Posterior,
  z -> Superior (LPS, identity direction, 1 mm).
"""
import numpy as np
import SimpleITK as sitk

SEED = 42


def register(fixed: sitk.Image, moving: sitk.Image, fixed_mask=None, moving_mask=None) -> sitk.Transform:
    dim = fixed.GetDimension()
    if moving.GetDimension() != dim:
        raise ValueError("register: fixed and moving images have different dimensions")
    if dim == 3 and min(*fixed.GetSize(), *moving.GetSize()) < 4:
        # ITK's multi-resolution smoothing fails on axes this thin; say so in plain words.
        raise ValueError("too few slices to align (need at least 4)")
    f = sitk.Cast(fixed, sitk.sitkFloat32)
    m = sitk.Cast(moving, sitk.sitkFloat32)
    base = sitk.Euler3DTransform() if dim == 3 else sitk.Similarity2DTransform()
    init = sitk.CenteredTransformInitializer(f, m, base,
                                             sitk.CenteredTransformInitializerFilter.MOMENTS)

    reg = sitk.ImageRegistrationMethod()
    reg.SetMetricAsMattesMutualInformation(numberOfHistogramBins=50)
    reg.SetMetricSamplingStrategy(reg.RANDOM)
    reg.SetMetricSamplingPercentage(0.10, SEED)
    if fixed_mask is not None:
        reg.SetMetricFixedMask(sitk.Cast(fixed_mask, sitk.sitkUInt8))
    if moving_mask is not None:
        reg.SetMetricMovingMask(sitk.Cast(moving_mask, sitk.sitkUInt8))
    reg.SetInterpolator(sitk.sitkLinear)
    reg.SetOptimizerAsRegularStepGradientDescent(learningRate=1.0, minStep=1e-4,
                                                 numberOfIterations=200,
                                                 relaxationFactor=0.5,
                                                 gradientMagnitudeTolerance=1e-8)
    reg.SetOptimizerScalesFromPhysicalShift()
    reg.SetShrinkFactorsPerLevel([4, 2, 1])
    reg.SetSmoothingSigmasPerLevel([2, 1, 0])
    reg.SmoothingSigmasAreSpecifiedInPhysicalUnitsOff()  # voxels, consistent with shrink factors
    reg.SetInitialTransform(init, inPlace=False)
    out = reg.Execute(f, m)
    # Execute wraps the result in a CompositeTransform; hand back the plain rigid transform.
    if isinstance(out, sitk.CompositeTransform) and out.GetNumberOfTransforms() == 1:
        out = out.GetNthTransform(0)
    return out.Downcast() if hasattr(out, "Downcast") else out


def ncc(a: np.ndarray, b: np.ndarray, mask: np.ndarray) -> float:
    """Normalised cross-correlation (Pearson r) of a and b inside mask; 0.0 if undefined."""
    a, b, mask = np.asarray(a, np.float64), np.asarray(b, np.float64), np.asarray(mask) > 0
    if a.shape != b.shape or a.shape != mask.shape:
        raise ValueError("ncc: array and mask shapes differ")
    if not mask.any():
        return 0.0
    x, y = a[mask], b[mask]
    x, y = x - x.mean(), y - y.mean()
    den = np.sqrt(float(np.dot(x, x)) * float(np.dot(y, y)))
    if not np.isfinite(den) or den <= 0:
        return 0.0
    return float(np.dot(x, y) / den)


EDGE_SIGMA_MM = 1.0   # gradient-magnitude smoothing
EDGE_ERODE_MM = 3.0   # drop the scalp/skin boundary from the quality mask


def _grad_mag(arr, spacing, sigma):
    img = sitk.GetImageFromArray(np.ascontiguousarray(arr, dtype=np.float32))
    img.SetSpacing(tuple(float(v) for v in spacing))
    return sitk.GetArrayFromImage(sitk.GradientMagnitudeRecursiveGaussian(img, float(sigma)))


def _erode_mm(mask, spacing, mm):
    img = sitk.GetImageFromArray(np.ascontiguousarray(mask, dtype=np.uint8))
    img.SetSpacing(tuple(float(v) for v in spacing))
    dist = sitk.GetArrayFromImage(sitk.SignedMaurerDistanceMap(
        img, insideIsPositive=True, squaredDistance=False, useImageSpacing=True))
    return (np.asarray(mask) > 0) & (dist >= mm)


def _clip_to_mask(a, mask):
    lo, hi = np.percentile(a[mask], (0.5, 99.5))
    return np.clip(a, lo, hi)


def coverage(mov: sitk.Image, grid: sitk.Image, transform=None) -> np.ndarray:
    """Bool array on grid: where the (transformed) moving image has data at all, i.e. inside its
    field of view (resampling pads with 0 elsewhere)."""
    ones = sitk.Image(mov.GetSize(), sitk.sitkUInt8) + 1
    ones.CopyInformation(mov)
    if transform is None:
        transform = sitk.Transform(mov.GetDimension(), sitk.sitkIdentity)
    return sitk.GetArrayFromImage(sitk.Resample(ones, grid, transform, sitk.sitkNearestNeighbor,
                                                0, sitk.sitkUInt8)) > 0


def _eroded(mask, spacing, inplane, mm):
    if inplane and mask.ndim == 3:
        sp = tuple(spacing)[:2]
        return np.stack([_erode_mm(k, sp, mm) if k.any() else k for k in mask])
    return _erode_mm(mask, spacing, mm) if mask.any() else mask


def edge_quality(ref, mov, mask, spacing, inplane=False, sigma=EDGE_SIGMA_MM,
                 erode_mm=EDGE_ERODE_MM, valid=None):
    """(score, coverage). score: NCC of the gradient-magnitude images (Gaussian sigma in mm)
    inside the reference mask eroded by erode_mm. Edges line up whatever the scanner's
    brightness/contrast, so this reads good alignment as good across vendors where intensity NCC
    does not. Arrays are [z, y, x] or [y, x]; spacing is sitk order (x, y[, z]). inplane=True
    (2D stacks): gradients and erosion per slice, never through the thick, gapped slice direction.
    valid (optional, e.g. coverage()) restricts the score to where the earlier image has data, so
    the edge of its field of view isn't scored as a misaligned edge (it is eroded like the mask).
    coverage = |eroded reference mask & valid| / |eroded reference mask| (1.0 without valid):
    how much of the head the score actually judged. A high score on a sliver means little, so
    store.quality_state treats low coverage as "may be off".
    Each image is first clipped to its own 0.5-99.5 percentile inside the mask, so a few extreme
    pixels (e.g. X-ray side markers placed differently on each date) can't dominate."""
    ref, mov, mask = np.asarray(ref, np.float32), np.asarray(mov, np.float32), np.asarray(mask) > 0
    v = None if valid is None else np.asarray(valid) > 0
    if ref.shape != mov.shape or ref.shape != mask.shape or (v is not None and v.shape != mask.shape):
        raise ValueError("edge_ncc: array and mask shapes differ")
    ref_eroded = _eroded(mask, spacing, inplane, erode_mm)
    base = ref_eroded if ref_eroded.any() else mask
    if v is None:
        cov = 1.0 if base.any() else 0.0
    else:
        cov = float((base & v).sum() / base.sum()) if base.any() else 0.0
        mask = mask & v  # judge only where the earlier scan has data
    if mask.any():  # robust to a few extreme pixels (burnt-in markers, flow artefacts)
        ref, mov = _clip_to_mask(ref, mask), _clip_to_mask(mov, mask)
    if inplane and ref.ndim == 3:
        sp = tuple(spacing)[:2]
        ga = np.stack([_grad_mag(r, sp, sigma) for r in ref])
        gb = np.stack([_grad_mag(m, sp, sigma) for m in mov])
    else:
        ga, gb = _grad_mag(ref, spacing, sigma), _grad_mag(mov, spacing, sigma)
    em = ref_eroded if v is None else _eroded(mask, spacing, inplane, erode_mm)
    if em.sum() < 0.05 * mask.sum():  # tiny region: erosion would leave too little to judge
        em = mask
    return ncc(ga, gb, em), cov


def edge_ncc(ref, mov, mask, spacing, inplane=False, sigma=EDGE_SIGMA_MM, erode_mm=EDGE_ERODE_MM,
             valid=None):
    """The score of edge_quality (see there)."""
    return edge_quality(ref, mov, mask, spacing, inplane, sigma, erode_mm, valid)[0]


def _geom(img):
    dim = img.GetDimension()
    o = np.array(img.GetOrigin(), float)
    d = np.array(img.GetDirection(), float).reshape(dim, dim)
    s = np.array(img.GetSpacing(), float)
    return o, d, s


def canonical_grid(ref: sitk.Image) -> sitk.Image:
    """1 mm, identity-direction (LPS) image covering ref's physical bounding box (voxel centres
    of all 2^dim corners)."""
    dim = ref.GetDimension()
    size = ref.GetSize()
    corners = []
    for c in range(2 ** dim):
        idx = [(size[a] - 1) if (c >> a) & 1 else 0 for a in range(dim)]
        corners.append(ref.TransformContinuousIndexToPhysicalPoint([float(v) for v in idx]))
    corners = np.array(corners)
    lo, hi = corners.min(0), corners.max(0)
    n = [int(np.ceil(hi[a] - lo[a] - 1e-6)) + 1 for a in range(dim)]
    grid = sitk.Image(n, sitk.sitkFloat32)
    grid.SetSpacing([1.0] * dim)
    grid.SetOrigin([float(v) for v in lo])
    grid.SetDirection(np.eye(dim).ravel().tolist())
    return grid


def resample(img: sitk.Image, grid: sitk.Image, transform=None, default=0) -> sitk.Image:
    """Linear resample of img onto grid; transform maps grid points -> img points."""
    if transform is None:
        transform = sitk.Transform(img.GetDimension(), sitk.sitkIdentity)
    return sitk.Resample(sitk.Cast(img, sitk.sitkFloat32), grid, transform, sitk.sitkLinear,
                         float(default), sitk.sitkFloat32)


# ---- 2D stacks -------------------------------------------------------------------------------

class _Mapper:
    """tx applied to (N, 3) arrays of physical points. Rigid/affine transforms are applied as an
    exact affine map (derived once from tx itself and checked on probe points); anything else
    falls back to point-by-point."""

    def __init__(self, tx: sitk.Transform):
        self.tx = tx
        self.b = np.array(tx.TransformPoint((0.0, 0.0, 0.0)))
        self.a = np.stack([np.array(tx.TransformPoint(tuple(e))) - self.b for e in np.eye(3)], axis=1)
        self.affine = None  # decided on the first call

    def __call__(self, pts: np.ndarray) -> np.ndarray:
        if self.affine is None:
            probe = np.linspace(0, len(pts) - 1, min(8, len(pts))).astype(int)
            self.affine = all(np.allclose(self.tx.TransformPoint(tuple(pts[i])),
                                          pts[i] @ self.a.T + self.b, atol=1e-4) for i in probe)
        if self.affine:
            return pts @ self.a.T + self.b
        return np.array([self.tx.TransformPoint(tuple(p)) for p in pts])


def _slice_points(ref: sitk.Image, r: int) -> np.ndarray:
    """Physical points of every pixel of reference slice r, shape (ny*nx, 3), row-major [y, x]."""
    o, d, s = _geom(ref)
    nx, ny = ref.GetSize()[0], ref.GetSize()[1]
    j, i = np.meshgrid(np.arange(ny, dtype=float), np.arange(nx, dtype=float), indexing="ij")
    idx = np.stack([i.ravel(), j.ravel(), np.full(i.size, float(r))], axis=1)
    return o + (idx * s) @ d.T


def _moving_index(ref, mov, tx, r, aligned, mapper=None):
    """Continuous moving index (N, 3) [K_x, K_y, K_z] of the pixels of reference slice r."""
    p = _slice_points(ref, r)
    nx, ny = ref.GetSize()[0], ref.GetSize()[1]
    if aligned:
        q = (mapper or _Mapper(tx))(p)
    else:
        c = np.array(ref.TransformContinuousIndexToPhysicalPoint(((nx - 1) / 2, (ny - 1) / 2, float(r))))
        q = p + (np.array(tx.TransformPoint(tuple(c))) - c)
    o, d, s = _geom(mov)
    return np.linalg.solve(d * s, (q - o).T).T  # (D diag(s))^-1 (q - o)


def _slice_mask(ref_mask_arr, r, n):
    if ref_mask_arr is None:
        return np.ones(n, bool)
    m = np.asarray(ref_mask_arr)[r].ravel() > 0
    return m if m.any() else np.ones(n, bool)  # empty slice: use the whole slice


def map_slices(ref: sitk.Image, mov: sitk.Image, tx: sitk.Transform, ref_mask_arr,
               aligned: bool = True) -> list:
    """For each reference slice: the nearest acquired earlier slice, its mean through-plane
    distance (mm) over the reference head mask, and whether that exceeds half a slice."""
    n_mov = mov.GetSize()[2]
    sz = mov.GetSpacing()[2]
    rows = []
    mapper = _Mapper(tx)
    for r in range(ref.GetSize()[2]):
        k = _moving_index(ref, mov, tx, r, aligned, mapper)
        m = _slice_mask(ref_mask_arr, r, len(k))
        kz = k[m, 2]
        k_star = int(min(max(np.floor(kz.mean() + 0.5), 0), n_mov - 1))
        offset = float(np.mean(np.abs(kz - k_star)) * sz)
        rows.append({"earlier_index": k_star, "offset_mm": offset, "warn": bool(offset > 0.5 * sz)})
    return rows


def _bilinear(plane: np.ndarray, kx: np.ndarray, ky: np.ndarray, default=0.0) -> np.ndarray:
    """Bilinear sample of a 2D [y, x] array at continuous (kx, ky); outside the pixel area
    (more than half a pixel beyond the edge centres) -> default."""
    h, w = plane.shape
    inside = (kx >= -0.5) & (kx <= w - 0.5) & (ky >= -0.5) & (ky <= h - 0.5)
    x = np.clip(kx, 0, w - 1)
    y = np.clip(ky, 0, h - 1)
    x0 = np.minimum(np.floor(x).astype(int), max(w - 2, 0))
    y0 = np.minimum(np.floor(y).astype(int), max(h - 2, 0))
    x1, y1 = np.minimum(x0 + 1, w - 1), np.minimum(y0 + 1, h - 1)
    fx, fy = x - x0, y - y0
    p = plane.astype(np.float64)
    v = ((p[y0, x0] * (1 - fx) + p[y0, x1] * fx) * (1 - fy)
         + (p[y1, x0] * (1 - fx) + p[y1, x1] * fx) * fy)
    return np.where(inside, v, default)


def inplane_slice(ref: sitk.Image, mov: sitk.Image, tx: sitk.Transform, ref_index: int,
                  earlier_index: int, aligned: bool) -> np.ndarray:
    """Moving slice earlier_index, sampled in-plane at the reference slice's pixels (never between
    moving slices). Returns float32 [y, x] in the reference slice's pixel grid."""
    nx, ny, nz = ref.GetSize()
    ref_index = int(min(max(ref_index, 0), nz - 1))
    earlier_index = int(min(max(earlier_index, 0), mov.GetSize()[2] - 1))
    k = _moving_index(ref, mov, tx, ref_index, aligned)
    plane = sitk.GetArrayViewFromImage(mov)[earlier_index]
    return _bilinear(plane, k[:, 0], k[:, 1]).reshape(ny, nx).astype(np.float32)
