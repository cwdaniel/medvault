"""Volumes in mL: from outlines drawn on parallel slices, or grown from one click.

from_outlines: each outline's area (projected on the drawing-plane normal) at its position along
the normal; the trapezoid rule between the drawn slices, plus half the mean slice gap beyond the
first and the last outline (the object is taken to end half a slice beyond what was drawn).
Precision: the outline boundary is uncertain by one in-plane voxel along its perimeter, and each
end by half a slice gap.

grow: voxels whose brightness is within `tolerance` of the 3x3x3 mean around the seed, connected
to the seed through faces (6-connectivity), no further than GROW_RADIUS_MM from it. Precision:
half a voxel on every boundary voxel.
"""
import math
import threading
from collections import OrderedDict

import numpy as np
import SimpleITK as sitk
from scipy import ndimage

from .. import imaging
from ..compare import volume as compare_volume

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

_lock = threading.Lock()
_cache = OrderedDict()  # series_uid -> (series index object, sitk image); the patient re-grows


def _load(series_uid):
    idx = imaging.get_index(series_uid)
    with _lock:
        hit = _cache.get(series_uid)
    if hit and hit[0] is idx:
        return hit[1]
    try:
        img = compare_volume.load_volume(series_uid)
    except compare_volume.GeometryError as e:
        raise ValueError(str(e))
    if img.GetDimension() != 3:
        raise ValueError("A volume needs a scan with 3D positions")
    with _lock:
        _cache[series_uid] = (idx, img)
        while len(_cache) > 2:
            _cache.popitem(last=False)
    return img


def grow_image(img, seed_lps, tolerance) -> dict:
    """grow() on a loaded sitk image (LPS). Also returns "mask": the uint8 mask over mask_bbox,
    array order (z, y, x)."""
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
    b0 = np.array([xs.min(), ys.min(), zs.min()])
    b1 = np.array([xs.max(), ys.max(), zs.max()]) + 1
    crop = mask[b0[2]:b1[2], b0[1]:b1[1], b0[0]:b1[0]].astype(np.uint8)
    start = (lo + b0).astype(int)
    bbox = {"start": start.tolist(), "size": (b1 - b0).astype(int).tolist(),
            "origin_lps": [float(v) for v in img.TransformIndexToPhysicalPoint(
                [int(v) for v in start])],
            "spacing": sp.tolist(), "direction": [float(v) for v in img.GetDirection()],
            "order": "zyx"}
    return {"volume_ml": vol, "precision_ml": prec, "mask_bbox": bbox, "voxels": voxels,
            "seed_mean": mean, "limited": limited, "mask": crop}


def grow(series_uid, seed_lps, tolerance) -> dict:
    """{"volume_ml", "precision_ml", "mask_bbox", "voxels", ...} of the region grown from the
    LPS seed. Raises GrowTooBig above GROW_MAX_ML, ValueError for a bad seed / series.
    mask_bbox: start (x, y, z voxel index), size (x, y, z), origin_lps of the start voxel,
    spacing, direction (row-major 3x3) and the byte order of the mask ("zyx": x fastest)."""
    return grow_image(_load(series_uid), seed_lps, tolerance)
