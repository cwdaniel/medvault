"""FastAPI router for measurements: /api/measurements*, /api/series/{uid}/image/{i}/measurements.
Errors are JSON {"error": "..."}.

A measurement is made either on a 2D image (image_index + pixel_points; x = column, y = row)
or from the 3D view (points_ras in NiiVue world RAS mm, plane_normal_ras for an area outline).
On images with DICOM geometry the points are stored in LPS mm; on images without (X-ray,
fluoro) they stay pixels beside the image's SOP Instance UID and frame, and the scale comes
from the header (measure.spacing). The server computes the values and their precision.
"""
import numpy as np
import pydicom
from fastapi import APIRouter, Body

from .. import db, imaging
from ..tags import geometry, validate
from ..tags.images import Bad as _Bad, entry as _entry, geoms as _geoms
from . import compute, spacing, store

router = APIRouter(prefix="/api")

MAX_LABEL = 120
_guard, _vec, _outline, _inside = validate._guard, validate._vec, validate._outline, validate._inside
PALETTE = ("#ef4444", "#f59e0b", "#22c55e", "#06b6d4", "#3b82f6", "#a855f7", "#ec4899")
MAX_OUTLINE = 200
PX_SIMPLIFY_TOL = 0.25   # px: freehand jitter below this is dropped before the 200-point cap
MM_SIMPLIFY_TOL = 0.1    # mm, for outlines drawn in the 3D view
EDITABLE = ("label", "color")


def _out(m):
    m = dict(m)
    m["text"] = compute.format_values(m["kind"], m["values"])
    m["precision_text"] = compute.format_precision(m["precision"])
    return m


def _label(body):
    v = body.get("label")
    if v is None:
        return None
    if not isinstance(v, str):
        raise _Bad("label must be text")
    v = v.strip()
    if len(v) > MAX_LABEL:
        raise _Bad(f"label is too long (at most {MAX_LABEL} characters)")
    return v or None


def _color(body):
    v = body.get("color")
    if v is None:
        return None
    if not isinstance(v, str) or not validate._HEX.fullmatch(v.strip()):
        raise _Bad("color must be like #ff0000")
    return v.strip().lower()


def _get(mid):
    m = store.get(mid)
    if not m:
        raise _Bad("measurement not found", 404)
    return m


def _voxel(g):
    """(voxel_mm, axes) of an image's geometry: voxel size along the row direction, the column
    direction and the slice normal, and those directions as columns."""
    sz = 2.0 * float(g["half_tol"])
    axes = np.column_stack([g["row"], g["col"], g["normal"]])
    return (g["spacing"][1], g["spacing"][0], sz), axes


def _points(kind, v, n, what):
    if kind == "area":
        pts = _outline(v, n, what)
        if pts is None:
            raise _Bad("An area needs an outline of at least three points")
        return pts
    want = compute.KINDS[kind][0]
    if not isinstance(v, list) or len(v) != want:
        raise _Bad(f"A {kind} needs exactly {want} points")
    return [_vec(p, n, what) for p in v]


def _header(uid, i):
    path, _ = imaging.get_index(uid).entries[i]
    return pydicom.dcmread(str(path), stop_before_pixels=True, force=True)


def _from_ras(uid, kind, body, fields):
    geoms = _geoms(uid)
    if not any(geoms):
        raise _Bad("This series has no 3D position information, so it can only be measured "
                   "on its 2D images")
    pts = [geometry.ras_to_lps(p) for p in _points(kind, body.get("points_ras"), 3, "points_ras")]
    for p in pts:
        validate._check_in_volume(geoms, p)
    if kind == "area":
        pts = geometry.simplify(pts, MAX_OUTLINE, MM_SIMPLIFY_TOL)
    normal = None
    if body.get("plane_normal_ras") is not None:
        n = np.asarray(geometry.ras_to_lps(_vec(body["plane_normal_ras"], 3, "plane_normal_ras")))
        if np.linalg.norm(n) < 1e-9:
            raise _Bad("plane_normal_ras must not be zero")
        normal = (n / np.linalg.norm(n)).tolist()
    elif kind == "area":
        raise _Bad("plane_normal_ras is required for an area")
    g = geoms[validate._nearest_image(geoms, pts[0])[0]]
    voxel, axes = _voxel(g)
    fields.update(points_lps=pts, plane_normal=normal)
    fields["_calc"] = dict(points_lps=pts, voxel_mm=voxel, axes=axes, plane_normal=normal)


def _from_pixels(uid, kind, body, fields):
    i = body.get("image_index")
    if isinstance(i, float) and i.is_integer():
        i = int(i)
    sop, frame, rows, cols = _entry(uid, i)
    g = geometry.image_geometry(uid, i)
    if g is not None:
        rows, cols = g["rows"], g["cols"]
    pts = _points(kind, body.get("pixel_points"), 2, "pixel_points")
    for x, y in pts:
        if not _inside(x, y, rows, cols):
            raise _Bad("That spot is outside the image")
    if kind == "area":
        pts = geometry.simplify(pts, MAX_OUTLINE, PX_SIMPLIFY_TOL)
    fields.update(sop_instance_uid=sop, frame=frame)
    if g is not None:
        lps = [geometry.pixel_to_lps(g, *p) for p in pts]
        voxel, axes = _voxel(g)
        fields.update(points_lps=lps, plane_normal=list(g["normal"]))
        fields["_calc"] = dict(points_lps=lps, voxel_mm=voxel, axes=axes,
                               plane_normal=list(g["normal"]))
    else:
        scale = spacing.image_scale(_header(uid, i))
        fields.update(pixel_points=pts)
        fields["_calc"] = dict(pixel_points=pts, scale=scale)


# ---- display ------------------------------------------------------------------------------

_SEGMENTS = {"ruler": [(0, 1)], "diameters": [(0, 1), (2, 3)], "angle": [(0, 1), (1, 2)]}


def _line_display(kind, pts, g):
    """Display rule for ruler / diameters / angle on an image with geometry g: drawn in full
    when every point lies within half a slice of the plane; else where its segments cross the
    plane; else an "n mm away" chip (nearest point) within CHIP_MM; else nothing."""
    px = [geometry.lps_to_pixel(g, p) for p in pts]
    d = [q[2] for q in px]
    tol = float(g["half_tol"])
    dist = min(abs(v) for v in d)
    if all(abs(v) <= tol for v in d):
        return {"mode": "full", "points": [[q[0], q[1]] for q in px], "segments": [],
                "point": None, "dist_mm": max(abs(v) for v in d)}
    hits = [[px[k][0], px[k][1]] for k in range(len(px)) if abs(d[k]) <= tol]
    for a, b in _SEGMENTS[kind]:
        if d[a] * d[b] < 0 and abs(d[a]) > tol and abs(d[b]) > tol:
            t = d[a] / (d[a] - d[b])
            hits.append([px[a][0] + t * (px[b][0] - px[a][0]),
                         px[a][1] + t * (px[b][1] - px[a][1])])
    if hits:
        return {"mode": "intersection", "points": hits, "segments": [], "point": None,
                "dist_mm": dist}
    if dist <= geometry.CHIP_MM:
        k = min(range(len(d)), key=lambda j: abs(d[j]))
        return {"mode": "chip", "points": [], "segments": [], "point": [px[k][0], px[k][1]],
                "dist_mm": dist}
    return {"mode": "none", "points": [], "segments": [], "point": None, "dist_mm": dist}


def _display(m, uid, i, g):
    """How measurement m appears on image i (geometry g) of series uid, or None."""
    if m.get("points_lps") is not None:
        if g is None:
            return None
        pts = m["points_lps"]
        if m["kind"] == "area":
            tag = {"point_lps": np.mean(np.asarray(pts, float), axis=0).tolist(),
                   "outline_lps": pts, "plane_normal": m.get("plane_normal")}
            return geometry.display_on_image(tag, g)
        return _line_display(m["kind"], pts, g)
    if m.get("pixel_points") is None:
        return None
    sop, frame, _, _ = _entry(uid, i)
    if sop and sop == m.get("sop_instance_uid") and frame == m.get("frame"):
        return {"mode": "full", "points": m["pixel_points"], "segments": [], "point": None,
                "dist_mm": None}
    return None


def _image_measurements(uid, i):
    if not db.one("SELECT 1 x FROM series WHERE series_uid=?", (uid,)):
        raise _Bad("series not found", 404)
    if not 0 <= i < len(imaging.get_index(uid).entries):
        raise _Bad("no such image in this series", 404)
    g = geometry.image_geometry(uid, i)
    out = []
    for m in store.list_for_series(uid):
        d = _display(m, uid, i, g)
        if d and d["mode"] != "none":
            out.append({"measurement": _out(m), "display": d, "mapped": False})
    return out


# ---- routes -------------------------------------------------------------------------------

@router.get("/series/{uid}/image/{i}/measurements")
def image_measurements(uid: str, i: int):
    return _guard(lambda: _image_measurements(uid, i))


@router.get("/measurements")
def list_measurements(study_uid: str | None = None):
    return _guard(lambda: [_out(m) for m in store.list_for_study(study_uid)])


@router.post("/measurements")
def create_measurement(body: dict = Body(...)):
    def go():
        uid, kind = body.get("series_uid"), body.get("kind")
        s = db.one("SELECT * FROM series WHERE series_uid=?", (uid,)) if isinstance(uid, str) else None
        if not s:
            raise _Bad("series not found", 404)
        if kind not in compute.KINDS:
            raise _Bad(f"kind must be one of {', '.join(compute.KINDS)}")
        label, color = _label(body), _color(body)
        fields = {"study_uid": s["study_uid"], "series_uid": uid, "kind": kind, "label": label,
                  "color": color or PALETTE[store.count() % len(PALETTE)]}
        if body.get("points_ras") is not None:
            _from_ras(uid, kind, body, fields)
        elif body.get("pixel_points") is not None and body.get("image_index") is not None:
            _from_pixels(uid, kind, body, fields)
        else:
            raise _Bad("Pick the points on an image first")
        res = compute.measure(kind, **fields.pop("_calc"))
        fields.update(values_json=res["values"], precision_json=res["precision"],
                      note=res["note"])
        return _out(store.get(store.create(**fields)))
    return _guard(go)


@router.get("/measurements/{mid}")
def get_measurement(mid: int):
    return _guard(lambda: _out(_get(mid)))


@router.put("/measurements/{mid}")
def update_measurement(mid: int, body: dict = Body(...)):
    def go():
        _get(mid)
        bad = set(body) - set(EDITABLE)
        if bad:
            raise _Bad(f"can't change: {', '.join(sorted(bad))}")
        fields = {}
        if "label" in body:
            fields["label"] = _label(body)
        if "color" in body:
            fields["color"] = _color(body)
            if fields["color"] is None:
                raise _Bad("color must be like #ff0000")
        store.update(mid, **fields)
        return _out(store.get(mid))
    return _guard(go)


@router.delete("/measurements/{mid}")
def delete_measurement(mid: int):
    def go():
        _get(mid)
        store.delete(mid)
        return {"ok": True}
    return _guard(go)
