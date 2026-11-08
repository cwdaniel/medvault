"""Volumes in mL: from outlines drawn on parallel slices, or grown from one click.

from_outlines: each outline's area (projected on the drawing-plane normal) at its position along
the normal; the trapezoid rule between the drawn slices, plus half the mean slice gap beyond the
first and the last outline (the object is taken to end half a slice beyond what was drawn).
"Slice" here means the spacing the patient drew at, not the scan's slice thickness: sparse
outlines widen the ends, and the precision's end term (half a gap x each end area) says so.
Precision: the outline boundary is uncertain by one in-plane voxel along its perimeter, and each
end by half a slice gap.

grow: voxels whose brightness is within `tolerance` of the 3x3x3 mean around the seed, connected
to the seed through faces (6-connectivity), no further than GROW_RADIUS_MM from it. Precision:
half a voxel on every boundary voxel. Only the slab of slices within GROW_RADIUS_MM (+ one slice)
of the seed is read from disk; nothing is kept between grows.
"""
import math

import numpy as np
import SimpleITK as sitk
from scipy import ndimage

from .. import imaging
from ..tags import images

GROW_RADIUS_MM = 40.0
GROW_MAX_ML = 200.0
TOO_BIG = "Too big — lower the tolerance"
REACHED_LIMIT = f"stopped at the {GROW_RADIUS_MM:.0f} mm limit around the click"


class GrowTooBig(ValueError):
    """The grown region is larger than GROW_MAX_ML."""


def _unit(n):
    n = np.asarray(n, float)
    if n.shape != (3,) or np.linalg.norm(n) < 1e-9:
        raise ValueError("the drawing plane's normal must be a non-zero 3D vector")
    return n / np.linalg.norm(n)


def _area_perimeter(pts, n):
    p = np.asarray(pts, float)
    q = p - p.mean(0)
    area = abs(float(np.dot(0.5 * np.sum(np.cross(q, np.roll(q, -1, axis=0)), axis=0), n)))
    per = float(np.sum(np.linalg.norm(np.roll(p, -1, axis=0) - p, axis=1)))
    return area, per


def from_outlines(outlines_lps, plane_normal, voxel_mm=None) -> dict:
    """{"volume_ml", "precision_ml"} of closed outlines on parallel slices (LPS mm).
    voxel_mm: optional (row, col, slice) voxel size; its in-plane part sets the boundary error."""
    n = _unit(plane_normal)
    if not isinstance(outlines_lps, (list, tuple)) or len(outlines_lps) < 2:
        raise ValueError("A volume needs outlines on at least two slices")
    rows = []
    for o in outlines_lps:
        p = np.asarray(o, float)
        if p.ndim != 2 or p.shape[1] != 3 or len(p) < 3:
            raise ValueError("Each outline needs at least three 3D points")
        a, per = _area_perimeter(p, n)
        rows.append((float(p.mean(0) @ n), a, per))
    rows.sort()
    pos = np.array([r[0] for r in rows])
    gaps = np.diff(pos)
    if np.any(gaps < 1e-3):
        raise ValueError("Draw each outline on a different slice")
    half = float(gaps.mean()) / 2.0
    area = np.array([r[1] for r in rows])
    per = np.array([r[2] for r in rows])
    # trapezoid weights per slice, plus half a gap at each end
    w = np.zeros(len(rows))
    w[:-1] += gaps / 2
    w[1:] += gaps / 2
    w[0] += half
    w[-1] += half
    vol = float(np.sum(area * w))
    ip = 0.0
    if voxel_mm is not None:
        ip = float(max(voxel_mm[0], voxel_mm[1]))
    err = float(np.sum(per * ip * w)) + half * float(area[0] + area[-1])
    return {"volume_ml": vol / 1000.0, "precision_ml": err / 1000.0}


# ---- region grow --------------------------------------------------------------------------

SLAB_MARGIN_SLICES = 1


def _slab(series_uid, seed_lps):
    """(sitk image of the slices within GROW_RADIUS_MM of the seed, index of its first slice in
    the series' slices sorted along the normal). Raises ValueError (plain words)."""
    idx = imaging.get_index(series_uid)
    geoms = images.geoms(series_uid)
    rows = []
    for (path, frame), g in zip(idx.entries, geoms):
        if frame is not None or g is None:
            raise ValueError("A volume needs a scan with 3D positions")
        rows.append((float(np.dot(g["origin"], g["normal"])), str(path), g))
    if len(rows) < 2:
        raise ValueError("A volume needs a scan with 3D positions")
    n0 = np.asarray(rows[0][2]["normal"], float)
    if any(abs(float(np.dot(n0, r[2]["normal"]))) < 0.9999 for r in rows):
        raise ValueError("The slices of this scan are not parallel, so it can't be grown in 3D")
    rows.sort(key=lambda r: r[0])
    pos = np.array([r[0] for r in rows])
    gaps = np.diff(pos)
    if np.any(gaps <= 1e-6):
        raise ValueError("This scan has several images at one position (e.g. several "
                         "b-values), so a volume can't be grown on it")
    if gaps.max() - gaps.min() > 0.10 * gaps.mean():
        raise ValueError("This scan's slices are unevenly spaced, so a volume can't be grown "
                         "on it")
    d = float(np.dot(seed_lps, n0))
    if d < pos[0] - gaps.mean() / 2 or d > pos[-1] + gaps.mean() / 2:
        raise ValueError("That spot is outside this scan")
    near = np.nonzero(np.abs(pos - d) <= GROW_RADIUS_MM)[0]
    k0 = max(int(near.min() if near.size else np.argmin(np.abs(pos - d))) - SLAB_MARGIN_SLICES, 0)
    k1 = min(int(near.max() if near.size else np.argmin(np.abs(pos - d))) + SLAB_MARGIN_SLICES,
             len(rows) - 1)
    if k1 == k0:  # the series reader needs two slices for a 3D image
        k1 = min(k0 + 1, len(rows) - 1)
        k0 = k1 - 1
    reader = sitk.ImageSeriesReader()
    reader.SetFileNames([r[1] for r in rows[k0:k1 + 1]])
    try:
        img = reader.Execute()
    except Exception as e:
        raise ValueError(f"This scan could not be read: {e}")
    if img.GetDimension() != 3:
        raise ValueError("A volume needs a scan with 3D positions")
    return sitk.Cast(img, sitk.sitkFloat32), k0


def grow_image(img, seed_lps, tolerance, slice_offset=0) -> dict:
    """grow() on a loaded sitk image (LPS). Also returns "mask": the uint8 mask over mask_bbox,
    array order (z, y, x). slice_offset: index of the image's first slice in the whole series
    (mask_bbox.start is in whole-series voxel indices)."""
    tol = float(tolerance)
    if not math.isfinite(tol) or tol <= 0:
        raise ValueError("tolerance must be a positive number")
    arr = sitk.GetArrayViewFromImage(img)  # (z, y, x)
    size = np.array(img.GetSize())  # (x, y, z)
    sp = np.array(img.GetSpacing(), float)
    ci = np.asarray(img.TransformPhysicalPointToContinuousIndex([float(v) for v in seed_lps]))
    seed = np.round(ci).astype(int)
    if np.any(seed < 0) or np.any(seed >= size):
        raise ValueError("That spot is outside this scan")
    r = np.ceil(GROW_RADIUS_MM / sp).astype(int)
    lo = np.maximum(seed - r, 0)
    hi = np.minimum(seed + r + 1, size)
    sub = np.asarray(arr[lo[2]:hi[2], lo[1]:hi[1], lo[0]:hi[0]], np.float32)
    s = seed - lo  # seed in sub, (x, y, z)
    nb = sub[max(s[2] - 1, 0):s[2] + 2, max(s[1] - 1, 0):s[1] + 2, max(s[0] - 1, 0):s[0] + 2]
    mean = float(nb.mean())
    zz, yy, xx = np.ogrid[0:sub.shape[0], 0:sub.shape[1], 0:sub.shape[2]]
    # voxel axes are orthonormal (direction is a rotation), so index offsets x spacing are mm
    d2 = ((xx - s[0]) * sp[0]) ** 2 + ((yy - s[1]) * sp[1]) ** 2 + ((zz - s[2]) * sp[2]) ** 2
    inside = d2 <= GROW_RADIUS_MM ** 2
    cand = (np.abs(sub - mean) <= tol) & inside
    cand[s[2], s[1], s[0]] = True
    lab, _ = ndimage.label(cand, structure=ndimage.generate_binary_structure(3, 1))
    mask = lab == lab[s[2], s[1], s[0]]
    voxels = int(mask.sum())
    vox_ml = float(np.prod(sp)) / 1000.0
    vol = voxels * vox_ml
    if vol > GROW_MAX_ML:
        raise GrowTooBig(TOO_BIG)
    edge = mask & ~ndimage.binary_erosion(mask, ndimage.generate_binary_structure(3, 1),
                                          border_value=0)
    prec = int(edge.sum()) * vox_ml * 0.5
    # reached the radius bound: some mask voxel next to a candidate just outside it
    shell = (np.abs(sub - mean) <= tol) & ~inside
    limited = bool(np.any(ndimage.binary_dilation(mask) & shell))
    zs, ys, xs = np.nonzero(mask)
    axes_mm = widths_mm(xs, ys, zs, sp)
    b0 = np.array([xs.min(), ys.min(), zs.min()])
    b1 = np.array([xs.max(), ys.max(), zs.max()]) + 1
    crop = mask[b0[2]:b1[2], b0[1]:b1[1], b0[0]:b1[0]].astype(np.uint8)
    start = (lo + b0).astype(int)
    series_start = start + np.array([0, 0, int(slice_offset)])
    bbox = {"start": series_start.tolist(), "size": (b1 - b0).astype(int).tolist(),
            "origin_lps": [float(v) for v in img.TransformIndexToPhysicalPoint(
                [int(v) for v in start])],
            "spacing": sp.tolist(), "direction": [float(v) for v in img.GetDirection()],
            "order": "zyx"}
    return {"volume_ml": vol, "precision_ml": prec, "mask_bbox": bbox, "voxels": voxels,
            "seed_mean": mean, "limited": limited, "mask": crop, "axes_mm": axes_mm}


def widths_mm(xs, ys, zs, sp) -> list:
    """A region's size: its extent along its three principal axes (longest first), mm, from the
    voxel indices inside it and the voxel spacing (x, y, z; the voxel axes are orthonormal, so
    index x spacing is mm). Each extent spans voxel edges, not centres (one voxel = its size)."""
    p = np.stack([xs * sp[0], ys * sp[1], zs * sp[2]], axis=1).astype(np.float64)
    if len(p) < 2:
        return sorted((round(float(v), 1) for v in sp), reverse=True)
    q = p - p.mean(axis=0)
    _, vecs = np.linalg.eigh(q.T @ q)
    out = []
    for k in range(3):
        e = vecs[:, k]
        t = q @ e
        out.append(float(np.ptp(t) + np.abs(e) @ np.asarray(sp, float)))
    return sorted((round(v, 1) for v in out), reverse=True)


def grow(series_uid, seed_lps, tolerance) -> dict:
    """{"volume_ml", "precision_ml", "mask_bbox", "voxels", ...} of the region grown from the
    LPS seed. Raises GrowTooBig above GROW_MAX_ML, ValueError for a bad seed / series.
    mask_bbox: start (x, y, z voxel index), size (x, y, z), origin_lps of the start voxel,
    spacing, direction (row-major 3x3) and the byte order of the mask ("zyx": x fastest)."""
    img, k0 = _slab(series_uid, [float(v) for v in seed_lps])
    return grow_image(img, seed_lps, tolerance, k0)
