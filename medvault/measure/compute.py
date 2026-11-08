"""Measurement maths. Positions are DICOM LPS mm (or image pixels: x = column, y = row).

Precision of a length is the uncertainty of one voxel along the measured direction:
sqrt((ux*sx)^2 + (uy*sy)^2 + (uz*sz)^2), u the unit direction in voxel axes. A line through a
5 mm slice stack is therefore +-5 mm however sharp the in-plane pixels are.
"""
import math

import numpy as np

KINDS = {"ruler": (2, 2), "diameters": (4, 4), "angle": (3, 3), "area": (3, None)}
VOLUME_KINDS = ("volume_outlines", "volume_grow")  # measure.volume; values {"volume_ml", ...}
PERP_TOL_DEG = 10.0
MR_UNITS = "relative brightness (no units on MRI)"


def _frame(points_lps, pixel_points, scale, voxel_mm, axes):
    """(coords, spacing, unit): points in the frame of the voxel (or pixel) axes, in mm
    (or px when the image has no scale), the size of a voxel along each axis, and the unit."""
    if points_lps is not None:
        p = np.asarray(points_lps, float)
        if p.ndim != 2 or p.shape[1] != 3:
            raise ValueError("points_lps must be 3D points")
        a = np.eye(3) if axes is None else np.asarray(axes, float)
        p = p @ a  # columns of axes = voxel axis directions in LPS
        s = np.array([float(v) for v in voxel_mm]) if voxel_mm is not None else np.full(3, np.nan)
        return p, s, "mm"
    if pixel_points is None:
        raise ValueError("no points to measure")
    q = np.asarray(pixel_points, float)
    if q.ndim != 2 or q.shape[1] != 2:
        raise ValueError("pixel_points must be 2D points")
    mm = (scale or {}).get("mm_per_px")
    if mm:
        s = np.array([mm[1], mm[0], 0.0])  # x steps along columns, y along rows
        unit = "mm"
    else:
        s = np.array([1.0, 1.0, 0.0])
        unit = "px"
    p = np.column_stack([q * s[:2], np.zeros(len(q))])
    return p, s, unit


def _err(v, s):
    """Uncertainty of the length of vector v (frame coordinates) given voxel size s; None when
    the voxel size is unknown."""
    if np.isnan(s).any():
        return None
    n = np.linalg.norm(v)
    if n < 1e-12:
        return float(np.max(s))
    return float(np.sqrt(np.sum((v / n * s) ** 2)))


def _r(x, nd=6):
    return None if x is None else round(float(x), nd)


def _area(p):
    """Area of a planar polygon in 3D (vector area)."""
    q = p - p.mean(0)
    return float(np.linalg.norm(0.5 * np.sum(np.cross(q, np.roll(q, -1, axis=0)), axis=0)))


def measure(kind, points_lps=None, pixel_points=None, scale=None, voxel_mm=None,
            plane_normal=None, axes=None) -> dict:
    """Values, precision and note of one measurement. voxel_mm is the voxel size along the
    voxel axes (default the LPS axes; `axes` = 3x3 matrix whose columns are the voxel axes in
    LPS for oblique scans). `scale` (spacing.image_scale) applies to pixel_points only."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    lo, hi = KINDS[kind]
    pts = points_lps if points_lps is not None else pixel_points
    n = 0 if pts is None else len(pts)
    if n < lo or (hi is not None and n > hi):
        need = f"exactly {lo}" if hi == lo else f"at least {lo}"
        raise ValueError(f"A {kind} needs {need} points")
    p, s, u = _frame(points_lps, pixel_points, scale, voxel_mm, axes)
    note = (scale or {}).get("note") if points_lps is None else None
    res = _measure(kind, p, s, u, note)
    if u == "mm" and not np.isnan(s).any():
        res["precision"]["in_plane_mm"] = _r(max(s[0], s[1]))
        if s[2] > 0:
            res["precision"]["between_slices_mm"] = _r(s[2])
    return res


def _measure(kind, p, s, u, note):

    if kind == "ruler":
        v = p[1] - p[0]
        return {"values": {f"length_{u}": _r(np.linalg.norm(v))},
                "precision": {u: _r(_err(v, s))}, "note": note}
    if kind == "diameters":
        # p is in mm (frame coordinates scaled by the voxel / pixel size), so right angles are
        # judged in real space even on anisotropic pixels; px only when the image has no scale
        va, vb = p[1] - p[0], p[3] - p[2]
        na, nb = np.linalg.norm(va), np.linalg.norm(vb)
        if na > 1e-9 and nb > 1e-9 and abs(float(np.dot(va, vb))) / (na * nb) >                 math.sin(math.radians(PERP_TOL_DEG)):
            raise ValueError("The two diameters must be at right angles.")
        if nb > na:
            va, vb, na, nb = vb, va, nb, na
        e = [_err(va, s), _err(vb, s)]
        return {"values": {f"long_{u}": _r(na), f"short_{u}": _r(nb)},
                "precision": {u: _r(None if None in e else max(e))}, "note": note}
    if kind == "angle":
        a, b = p[0] - p[1], p[2] - p[1]
        la, lb = np.linalg.norm(a), np.linalg.norm(b)
        if la < 1e-9 or lb < 1e-9:
            raise ValueError("The angle's arms must have some length")
        cos = float(np.clip(np.dot(a, b) / (la * lb), -1, 1))
        ea, eb = _err(a, s), _err(b, s)
        deg = None if ea is None or eb is None else math.degrees(math.hypot(ea / la, eb / lb))
        return {"values": {"angle_deg": _r(math.degrees(math.acos(cos)))},
                "precision": {"deg": _r(deg)}, "note": note}
    # area: closed outline; its boundary is uncertain by one voxel along each edge
    edges = np.roll(p, -1, axis=0) - p
    errs = [_err(e, s) for e in edges]
    prec = None if None in errs else sum(float(np.linalg.norm(e)) * x
                                         for e, x in zip(edges, errs))
    return {"values": {f"area_{u}2": _r(_area(p))}, "precision": {f"{u}2": _r(prec)},
            "note": note}


def _num(v):
    t = f"{v:.1f}"
    return t[:-2] if t.endswith(".0") else t


def format_precision(precision) -> str:
    """'± 0.5 mm in-plane, ± 2.5 mm between slices' when the two differ, else a
    single '± x mm' (or px); an angle, area or volume states its own figure ('± 1.2°',
    '± 30 mm²', '± 0.1 mL'), not the voxel size; '' when unknown."""
    pr = precision or {}
    for k, unit in (("deg", "°"), ("mm2", " mm²"), ("px2", " px²"), ("ml", " mL")):
        if pr.get(k) is not None:
            return f"± {_num(pr[k])}{unit}"
    ip, bs = pr.get("in_plane_mm"), pr.get("between_slices_mm")
    if ip is not None and bs is not None and abs(ip - bs) > 1e-9:
        return f"± {_num(ip)} mm in-plane, ± {_num(bs)} mm between slices"
    for k, unit in (("mm", " mm"), ("px", " px")):
        if pr.get(k) is not None:
            return f"± {_num(pr[k])}{unit}"
    return ""


def format_precision_short(precision) -> str:
    """One compact '± x unit' for a line that lists several values (the 'Over time' chain): the
    measurement's own figure (its error along the measured direction), else the larger of the
    in-plane / between-slices voxel sizes; '' when unknown."""
    pr = precision or {}
    for k, unit in (("deg", "°"), ("mm2", " mm²"), ("px2", " px²"), ("ml", " mL"),
                    ("mm", " mm"), ("px", " px")):
        if pr.get(k) is not None:
            return f"± {_num(pr[k])}{unit}"
    vals = [pr[k] for k in ("in_plane_mm", "between_slices_mm") if pr.get(k) is not None]
    return f"± {_num(max(vals))} mm" if vals else ""


def format_values(kind, values) -> str:
    """Label text for a measurement: '30 mm', '12 × 8 mm', '90°', '100 mm²', '1.4 mL'."""
    v = values or {}
    if kind in VOLUME_KINDS:
        ml = v.get("volume_ml")
        if ml is None:
            return ""
        t = f"{ml:.2f} mL" if ml < 1 else f"{_num(ml)} mL"
        ax = v.get("axes_mm")  # a grown shape's size: its three widths, longest first
        if kind == "volume_grow" and isinstance(ax, list) and len(ax) == 3:
            t += " · " + " × ".join(_num(a) for a in ax) + " mm"
        return t
    if kind == "angle":
        return f"{_num(v['angle_deg'])}°"
    for u in ("mm", "px"):
        if kind == "ruler" and f"length_{u}" in v:
            return f"{_num(v[f'length_{u}'])} {u}"
        if kind == "diameters" and f"long_{u}" in v:
            return f"{_num(v[f'long_{u}'])} × {_num(v[f'short_{u}'])} {u}"
        if kind == "area" and f"area_{u}2" in v:
            return f"{_num(v[f'area_{u}2'])} {u}²"
    return ""


def brightness(pixels, mask, modality) -> dict:
    """Mean / SD / min / max of the pixels under the mask. CT is in HU; MR has no units."""
    px = np.asarray(pixels, float)
    m = np.asarray(mask, bool)
    if px.shape != m.shape:
        raise ValueError("mask and image differ in size")
    vals = px[m]
    if vals.size == 0:
        raise ValueError("nothing selected")
    mod = str(modality).upper()
    units = "HU" if mod == "CT" else MR_UNITS if mod == "MR" else "pixel value"
    return {"mean": float(vals.mean()), "sd": float(vals.std()), "min": float(vals.min()),
            "max": float(vals.max()), "units": units}


def format_brightness(values) -> str:
    """'mean 40 HU, SD 5 HU, range 20 to 60 HU' (CT); MR and other images give the plain numbers
    followed by their units text. '' when the measurement has no brightness."""
    b = (values or {}).get("brightness")
    if not b:
        return ""
    u = b.get("units") or ""
    if u == "HU":
        return (f"mean {_num(b['mean'])} HU, SD {_num(b['sd'])} HU, "
                f"range {_num(b['min'])} to {_num(b['max'])} HU")
    return (f"mean {_num(b['mean'])}, SD {_num(b['sd'])}, range {_num(b['min'])} to "
            f"{_num(b['max'])} — {u}")
