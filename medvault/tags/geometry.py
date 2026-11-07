"""Coordinate maths for scan tags.

Canonical frame: DICOM patient LPS, millimetres. Image pixels use x = column index and
y = row index, continuous, with pixel centres at integers (DICOM PS3.3 C.7.6.2.1.1):

    P = IPP + x * PixelSpacing[1] * IOP[0:3] + y * PixelSpacing[0] * IOP[3:6]

PixelSpacing[0] is the row spacing (distance between adjacent rows, i.e. along the column
direction IOP[3:6]); PixelSpacing[1] is the column spacing (along the row direction IOP[0:3]).
NiiVue reports world RAS mm, which is (-x, -y, z) of LPS.

Image i is the 2D viewer's image i: imaging.get_index(series_uid).entries[i].
"""
import math
import operator
import threading
from collections import OrderedDict

import numpy as np
import pydicom

from .. import imaging

PARALLEL_DEG = 10.0   # drawing plane counts as parallel to an image within this angle
CHIP_MM = 10.0        # "tag n mm away" edge chip within this distance
SINGLE_HALF_TOL = 0.5  # single-image series: only the image the tag was drawn on
MIN_SEGMENT_PX = 0.1  # intersection segments shorter than this are dropped (slivers)
_DUP_MM = 1e-3        # positions closer than this along the normal are the same position
_SAME_ORIENT_COS = math.cos(math.radians(1.0))  # neighbours must share the orientation

_lock = threading.Lock()
_cache = OrderedDict()  # series_uid -> (SeriesIndex object it was built from, [geometry|None])


# ---------------------------------------------------------------------------
# Per-image geometry
# ---------------------------------------------------------------------------

def _floats(v, n):
    if v is None:
        return None
    try:
        out = [float(x) for x in v]
    except (TypeError, ValueError):
        return None
    if len(out) != n or not all(math.isfinite(x) for x in out):
        return None
    return out


def _header_geometry(path):
    """Geometry of one single-frame DICOM file from its header, or None."""
    try:
        ds = pydicom.dcmread(str(path), stop_before_pixels=True, force=True)
    except Exception:
        return None
    ipp = _floats(ds.get("ImagePositionPatient"), 3)
    iop = _floats(ds.get("ImageOrientationPatient"), 6)
    ps = _floats(ds.get("PixelSpacing"), 2)
    try:
        rows, cols = int(ds.Rows), int(ds.Columns)
    except Exception:
        return None
    if ipp is None or iop is None or ps is None or ps[0] <= 0 or ps[1] <= 0:
        return None
    row, col = np.asarray(iop[:3]), np.asarray(iop[3:])
    if np.linalg.norm(row) < 1e-6 or np.linalg.norm(col) < 1e-6:
        return None
    row, col = row / np.linalg.norm(row), col / np.linalg.norm(col)
    normal = np.cross(row, col)
    nn = np.linalg.norm(normal)
    if nn < 1e-6:
        return None
    normal = normal / nn
    try:
        thick = float(ds.get("SliceThickness") or 0) or None
    except (TypeError, ValueError):
        thick = None
    return {"origin": [float(v) for v in ipp], "row": row.tolist(), "col": col.tolist(),
            "spacing": [ps[0], ps[1]], "rows": rows, "cols": cols, "normal": normal.tolist(),
            "_thick": thick}


def _half_tols(geoms):
    """half_tol for each image: half the distance along its normal to the nearest other image
    position (same orientation, duplicates ignored); fallback SliceThickness / 2; a series with
    a single geometric image gets SINGLE_HALF_TOL.

    O(n log n): images are grouped by orientation (normals within 1 deg of the group's first
    image, either sign), origins projected onto that normal and sorted; positions closer than
    _DUP_MM chain into one position, and each image takes the nearer of the gaps to the
    neighbouring positions on either side."""
    valid = [g for g in geoms if g is not None]
    if not valid:
        return
    normals = np.array([g["normal"] for g in valid], float)
    origins = np.array([g["origin"] for g in valid], float)
    best = np.full(len(valid), np.inf)
    todo = np.arange(len(valid))
    while todo.size:
        rep = normals[todo[0]]
        same = np.abs(normals[todo] @ rep) >= _SAME_ORIENT_COS
        grp, todo = todo[same], todo[~same]
        pos = origins[grp] @ rep
        order = np.argsort(pos, kind="stable")
        sp = pos[order]
        if sp.size < 2:
            continue
        cid = np.concatenate([[0], np.cumsum(np.diff(sp) > _DUP_MM)])  # position cluster ids
        ncl = int(cid[-1]) + 1
        if ncl < 2:
            continue
        first = np.searchsorted(cid, np.arange(ncl), side="left")    # first index of cluster
        last = np.searchsorted(cid, np.arange(ncl), side="right") - 1  # last index of cluster
        left = np.full(sp.size, np.inf)
        right = np.full(sp.size, np.inf)
        has_prev = cid > 0
        left[has_prev] = sp[has_prev] - sp[last[cid[has_prev] - 1]]
        has_next = cid < ncl - 1
        right[has_next] = sp[first[cid[has_next] + 1]] - sp[has_next]
        best[grp[order]] = np.minimum(left, right)
    for g, b in zip(valid, best):
        if np.isfinite(b):
            g["half_tol"] = float(b) / 2.0
        elif len(valid) > 1 and g["_thick"]:
            g["half_tol"] = g["_thick"] / 2.0
        else:
            g["half_tol"] = SINGLE_HALF_TOL
    for g in valid:
        del g["_thick"]


def _series_geometry(series_uid):
    idx = imaging.get_index(series_uid)
    with _lock:
        hit = _cache.get(series_uid)
        if hit and hit[0] is idx:
            _cache.move_to_end(series_uid)
            return hit[1]
    geoms = [None if frame is not None else _header_geometry(path)
             for path, frame in idx.entries]
    _half_tols(geoms)
    with _lock:
        _cache[series_uid] = (idx, geoms)
        while len(_cache) > 20:
            _cache.popitem(last=False)
    return geoms


def image_geometry(series_uid, i):
    """{origin, row, col, spacing:[row_mm, col_mm], rows, cols, normal, half_tol} of the
    viewer's image i, or None (multi-frame entry, no IPP/IOP/PixelSpacing, out of range)."""
    geoms = _series_geometry(series_uid)
    try:
        i = operator.index(i)
    except TypeError:
        return None
    if i < 0 or i >= len(geoms) or geoms[i] is None:
        return None
    g = geoms[i]
    return {k: (list(v) if isinstance(v, list) else v) for k, v in g.items()}


# ---------------------------------------------------------------------------
# Conversions
# ---------------------------------------------------------------------------

def _basis(g):
    """Columns: one column step, one row step (mm vectors), unit normal."""
    return np.column_stack([np.asarray(g["row"]) * g["spacing"][1],
                            np.asarray(g["col"]) * g["spacing"][0],
                            np.asarray(g["normal"])])


def pixel_to_lps(g, x, y):
    p = np.asarray(g["origin"]) + _basis(g)[:, :2] @ np.array([float(x), float(y)])
    return p.tolist()


def lps_to_pixel(g, p):
    """(x, y, dist_mm): the point's pixel position projected onto the image plane and its
    signed distance from the plane along the normal."""
    x, y, d = np.linalg.solve(_basis(g), np.asarray(p, float) - np.asarray(g["origin"]))
    return float(x), float(y), float(d)


def ras_to_lps(p):
    return [-float(p[0]), -float(p[1]), float(p[2])]


def lps_to_ras(p):
    return [-float(p[0]), -float(p[1]), float(p[2])]


# ---------------------------------------------------------------------------
# Outline simplification (Ramer-Douglas-Peucker)
# ---------------------------------------------------------------------------

def _rdp_keep(a, tol):
    n = len(a)
    keep = np.zeros(n, bool)
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        s, e = stack.pop()
        if e <= s + 1:
            continue
        seg = a[e] - a[s]
        L = np.linalg.norm(seg)
        rel = a[s + 1:e] - a[s]
        if L < 1e-12:
            dist = np.linalg.norm(rel, axis=1)
        else:
            u = seg / L
            dist = np.linalg.norm(rel - np.outer(rel @ u, u), axis=1)
        k = int(np.argmax(dist))
        if dist[k] > tol:
            m = s + 1 + k
            keep[m] = True
            stack.append((s, m))
            stack.append((m, e))
    return keep


def simplify(points, max_points=200, tol=0.0):
    """Ramer-Douglas-Peucker with tolerance tol (same units as the points), then the smallest
    larger tolerance that brings the outline to at most max_points. Keeps the first and last
    points; returns a subset of the input points (as lists)."""
    pts = [list(p) for p in points]
    if len(pts) <= 2:
        return pts
    max_points = max(2, int(max_points))
    a = np.asarray(pts, float)
    tol = float(tol or 0.0)
    keep = _rdp_keep(a, tol)
    if keep.sum() > max_points:
        lo, hi = tol, float(np.linalg.norm(a.max(0) - a.min(0))) + 1.0
        best = _rdp_keep(a, hi)
        for _ in range(50):
            mid = (lo + hi) / 2
            k = _rdp_keep(a, mid)
            if k.sum() <= max_points:
                hi, best = mid, k
            else:
                lo = mid
        keep = best
    return [pts[i] for i in np.flatnonzero(keep)]


# ---------------------------------------------------------------------------
# Display rule on a 2D image (spec: "Decisions from the builder review", item 3)
# ---------------------------------------------------------------------------

def _none(dist=None):
    return {"mode": "none", "points": [], "segments": [], "point": None,
            "dist_mm": float(dist) if dist is not None else None}


def _plane_cut(g, outline):
    """Segments (pixel coords) where the closed outline polygon's interior meets image g's
    plane: edge crossings sorted along the cut line, paired even-odd."""
    n = np.asarray(g["normal"])
    o = np.asarray(g["origin"])
    v = np.asarray(outline, float)
    d = (v - o) @ n
    d = np.where(np.abs(d) < 1e-9, 1e-9, d)  # a vertex on the plane counts as just above it
    hits = []
    for k in range(len(v)):
        a, b = k, (k + 1) % len(v)
        if (d[a] > 0) != (d[b] > 0):
            t = d[a] / (d[a] - d[b])
            hits.append(v[a] + t * (v[b] - v[a]))
    if len(hits) < 2:
        return []
    hits = np.asarray(hits)
    # order along the direction of greatest spread of the crossings (the cut line)
    c = hits - hits.mean(0)
    _, _, vt = np.linalg.svd(c, full_matrices=False)
    hits = hits[np.argsort(c @ vt[0])]
    segs = []
    for k in range(0, len(hits) - 1, 2):
        pa, pb = lps_to_pixel(g, hits[k]), lps_to_pixel(g, hits[k + 1])
        if math.hypot(pb[0] - pa[0], pb[1] - pa[1]) < MIN_SEGMENT_PX:
            continue  # a vertex just touching the plane: a sliver, not a cut
        segs.append([[pa[0], pa[1]], [pb[0], pb[1]]])
    return segs


def display_on_image(tag, g):
    """How a geometric tag appears on the image with geometry g.

    full         - drawing plane parallel to the image (normals within 10 deg, or a point-only
                   tag) and the point within g.half_tol: outline projected + point.
    intersection - not parallel: the outline's cut with the image plane (segments) when it
                   crosses, plus the point when within g.half_tol.
    chip         - otherwise, point within 10 mm: "tag n mm away" (point = its projection).
    none         - otherwise (or no geometry / no LPS point).
    dist_mm is the point's distance from the image plane (None when there is no geometry or
    no LPS point to measure from)."""
    if g is None or not tag or tag.get("point_lps") is None:
        return _none()
    px, py, d = lps_to_pixel(g, tag["point_lps"])
    dist = abs(d)
    tol = float(g["half_tol"])
    outline = tag.get("outline_lps") or []
    near = dist <= tol
    tn = tag.get("plane_normal")
    if len(outline) < 3 or tn is None or np.linalg.norm(tn) < 1e-9:
        parallel = True
    else:
        tn = np.asarray(tn, float) / np.linalg.norm(tn)
        parallel = abs(float(np.dot(tn, g["normal"]))) >= math.cos(math.radians(PARALLEL_DEG))
    if parallel and near:
        pts = [list(lps_to_pixel(g, p)[:2]) for p in outline]
        return {"mode": "full", "points": pts, "segments": [], "point": [px, py],
                "dist_mm": dist}
    if not parallel:
        segs = _plane_cut(g, outline)
        if segs or near:
            return {"mode": "intersection", "points": [], "segments": segs,
                    "point": [px, py] if near else None, "dist_mm": dist}
    if dist <= CHIP_MM:
        return {"mode": "chip", "points": [], "segments": [], "point": [px, py],
                "dist_mm": dist}
    return _none(dist)
