"""FastAPI router for measurements: /api/measurements*, /api/series/{uid}/image/{i}/measurements.
Errors are JSON {"error": "..."}.

A measurement is made either on a 2D image (image_index + pixel_points; x = column, y = row)
or from the 3D view (points_ras in NiiVue world RAS mm, plane_normal_ras for an area outline).
On images with DICOM geometry the points are stored in LPS mm; on images without (X-ray,
fluoro) they stay pixels beside the image's SOP Instance UID and frame, and the scale comes
from the header (measure.spacing). The server computes the values and their precision.

Volumes: kind volume_outlines (outlines on two or more parallel slices: outlines_ras +
plane_normal_ras, or outlines [{image_index, pixel_points}]) and volume_grow (one seed point:
points_ras or image_index + pixel_points, plus tolerance in the scan's brightness units).

Brightness: an area drawn on a 2D image with "brightness": true also stores values.brightness
{mean, sd, min, max, units, pixels} over the pixels whose centres lie inside the outline (HU on
CT, "relative brightness (no units on MRI)" on MR); rows carry it as brightness_text.

The 2D viewer also uses GET /measurements/{id}/locate (the image to show it on),
/measurements/{id}/targets (the other dates it can be re-measured on) and
/measurements/{id}/snapshot.png (it drawn on its image, for report cards).

"Same spot on another date" (POST /measurements/{id}/same-spot) maps the points through the
compare transform (tags.mapping) into a new row with source_measurement_id; such rows are
approximate. GET /measurements/{id}/chain lists every linked row, oldest date first.
"""
import logging
import math
import re

import numpy as np
import pydicom
from fastapi import APIRouter, Body, Depends
from fastapi.responses import JSONResponse, Response

from .. import db, imaging
from ..profiles.guard import current_profile
from ..tags import geometry, mapping, validate
from ..tags.images import Bad as _Bad, entry as _entry, geoms as _geoms
from . import compute, spacing, store, volume

router = APIRouter(prefix="/api")
log = logging.getLogger("medvault.measure.api")

MAX_LABEL = 120
_guard, _vec, _outline, _inside = validate._guard, validate._vec, validate._outline, validate._inside
PALETTE = ("#ef4444", "#f59e0b", "#22c55e", "#06b6d4", "#3b82f6", "#a855f7", "#ec4899")
MAX_OUTLINE = 200
PX_SIMPLIFY_TOL = 0.25   # px: freehand jitter below this is dropped before the 200-point cap
MM_SIMPLIFY_TOL = 0.1    # mm, for outlines drawn in the 3D view
EDITABLE = ("label", "color")
# PUT may also move the points (the patient adjusting a measurement, e.g. one mapped from
# another date): the same keys as POST, recomputed the same way
GEOMETRY = ("image_index", "pixel_points", "points_ras", "plane_normal_ras", "outlines",
            "outlines_ras", "surface_pick")
# a point the 3D view picked off the volume render (where the scan becomes visible at the current
# window, not a voxel the patient chose): said beside the precision
SURFACE_NOTE = "picked on the rendered surface"
BRIGHT_2D = "Brightness is measured inside an outline drawn on a 2D image"
MAX_OUTLINES = 200
MAX_OUTLINE_POINTS = 20000  # raw 3D outline points across all outlines of one request
NO_GEOMETRY = "This image has no 3D position, so it can't be matched to another date."
NOT_LINKED = ("These two scans aren't linked by a ready comparison with good alignment, so the "
              "spot can't be matched.")
NOT_REACHED = "The other scan doesn't reach this spot."
ALL_KINDS = (*compute.KINDS, *compute.VOLUME_KINDS)


def _out(m):
    m = dict(m)
    m["text"] = compute.format_values(m["kind"], m["values"])
    m["precision_text"] = compute.format_precision(m["precision"])
    m["brightness_text"] = compute.format_brightness(m["values"])
    m["approximate"] = bool(m.get("approximate"))
    return m


class _Deleted(_Bad):
    """The scan was deleted while it was being measured: nothing was kept."""

    def __init__(self):
        super().__init__("Not found", 404)


def _new(fields, mask=None):
    """Store a new measurement and its grown mask; returns its id. _Deleted if the scan has gone."""
    mid = store.create(**fields)
    if mid is None or (mask is not None and not _save_mask(mid, mask)):
        raise _Deleted()
    return mid


def _guard_new(series_uid, fn):
    """_guard for the requests that add a measurement to a scan: one deleted meanwhile answers
    like any missing one, however the work failed (reading files that are going, or storing)."""
    row = db.one("SELECT study_uid FROM series WHERE series_uid=?", (series_uid,)) \
        if isinstance(series_uid, str) else None
    gone = []

    def go():
        try:
            return fn()
        except Exception as e:
            if not (isinstance(e, _Deleted) or row and not db.study_exists(row["study_uid"])):
                raise
            gone.append(True)
    out = _guard(go)
    if gone:
        return JSONResponse({"detail": "Not found", "error": "Not found"}, 404)
    return out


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
    validate._check_all_in_volume(geoms, pts)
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
    fields.update(sop_instance_uid=sop, frame=frame, _px=pts)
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


def _brightness(uid, i, pts, modality):
    """values.brightness of an outline (pixel points) on image i."""
    from skimage.draw import polygon
    arr, _ = imaging.get_image(uid, i)
    arr = np.asarray(arr)
    if arr.ndim != 2:
        raise _Bad("Brightness can only be measured on a greyscale image")
    rr, cc = polygon([p[1] for p in pts], [p[0] for p in pts], shape=arr.shape)
    mask = np.zeros(arr.shape, bool)
    mask[rr, cc] = True
    if not mask.any():
        raise _Bad("The outline is too small to measure brightness — draw it a little bigger")
    b = compute.brightness(arr, mask, modality)
    return {**{k: round(float(b[k]), 2) for k in ("mean", "sd", "min", "max")},
            "units": b["units"], "pixels": int(mask.sum())}


# ---- volumes ------------------------------------------------------------------------------

def _surface_pick(body):
    """body.surface_pick (3D points only): some point was picked on the rendered scan surface."""
    v = body.get("surface_pick", False)
    if not isinstance(v, bool):
        raise _Bad("surface_pick must be true or false")
    if v and body.get("points_ras") is None:
        raise _Bad("surface_pick is only for points picked in the 3D view (points_ras)")
    return v


def _with_note(note, extra):
    return "; ".join(x for x in (note, extra) if x) or None


def _tolerance(body):
    t = body.get("tolerance")
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) or t <= 0:
        raise _Bad("tolerance must be a positive number")
    return float(t)


def _count_outlines(raw):
    if not isinstance(raw, list) or len(raw) < 2:
        raise _Bad("A volume needs outlines on at least two slices")
    if len(raw) > MAX_OUTLINES:
        raise _Bad(f"Too many outlines (at most {MAX_OUTLINES})")


def _outlines_from_ras(uid, body):
    geoms = _geoms(uid)
    raw = body.get("outlines_ras")
    _count_outlines(raw)
    if sum(len(o) for o in raw if isinstance(o, list)) > MAX_OUTLINE_POINTS:
        raise _Bad(f"The outlines have too many points (at most {MAX_OUTLINE_POINTS} in all)")
    outs = []
    for o in raw:
        pts = _outline(o, 3, "outlines_ras")
        if pts is None:
            raise _Bad("An outline needs at least three points")
        pts = [geometry.ras_to_lps(p) for p in pts]
        validate._check_all_in_volume(geoms, pts)
        outs.append(geometry.simplify(pts, MAX_OUTLINE, MM_SIMPLIFY_TOL))
    if body.get("plane_normal_ras") is None:
        raise _Bad("plane_normal_ras is required for a volume")
    n = np.asarray(geometry.ras_to_lps(_vec(body["plane_normal_ras"], 3, "plane_normal_ras")))
    if np.linalg.norm(n) < 1e-9:
        raise _Bad("plane_normal_ras must not be zero")
    return outs, (n / np.linalg.norm(n)).tolist()


def _index(i):
    return int(i) if isinstance(i, float) and i.is_integer() else i


def _outlines_from_pixels(uid, body):
    raw = body.get("outlines")
    _count_outlines(raw)
    outs, normal = [], None
    for o in raw:
        if not isinstance(o, dict):
            raise _Bad("each outline must be {image_index, pixel_points}")
        i = _index(o.get("image_index"))
        _entry(uid, i)
        g = geometry.image_geometry(uid, i)
        if g is None:
            raise _Bad("A volume needs a scan with 3D positions")
        if normal is None:
            normal = list(g["normal"])
        elif abs(float(np.dot(normal, g["normal"]))) < math.cos(math.radians(10)):
            raise _Bad("Draw every outline on parallel slices")
        pts = _outline(o.get("pixel_points"), 2, "pixel_points")
        if pts is None:
            raise _Bad("An outline needs at least three points")
        for x, y in pts:
            if not _inside(x, y, g["rows"], g["cols"]):
                raise _Bad("That spot is outside the image")
        pts = geometry.simplify(pts, MAX_OUTLINE, PX_SIMPLIFY_TOL)
        outs.append([geometry.pixel_to_lps(g, *p) for p in pts])
    return outs, normal


def _seed(uid, body):
    """(seed LPS, sop, frame) of a volume_grow request."""
    if body.get("points_ras") is not None:
        pts = body["points_ras"]
        if not isinstance(pts, list) or len(pts) != 1:
            raise _Bad("A grown volume needs exactly 1 point")
        p = geometry.ras_to_lps(_vec(pts[0], 3, "points_ras"))
        validate._check_in_volume(_geoms(uid), p)
        return p, None, None
    i = _index(body.get("image_index"))
    sop, frame, _, _ = _entry(uid, i)
    g = geometry.image_geometry(uid, i)
    if g is None:
        raise _Bad("A volume needs a scan with 3D positions")
    pts = body.get("pixel_points")
    if not isinstance(pts, list) or len(pts) != 1:
        raise _Bad("A grown volume needs exactly 1 point")
    x, y = _vec(pts[0], 2, "pixel_points")
    if not _inside(x, y, g["rows"], g["cols"]):
        raise _Bad("That spot is outside the image")
    return geometry.pixel_to_lps(g, x, y), sop, frame


def _voxel_near(uid, p):
    geoms = _geoms(uid)
    hit = validate._nearest_image(geoms, p)
    return None if hit is None else _voxel(geoms[hit[0]])[0]


def _save_mask(mid, mask):
    """False (and no file left) if the measurement was deleted while its mask was written."""
    path = store.mask_path(mid)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(path, mask=mask.astype(np.uint8))
    if store.get(mid):
        return True
    store.drop_mask(mid)
    return False


def _grow_fields(uid, seed, tol):
    try:
        g = volume.grow(uid, seed, tol)
    except volume.GrowTooBig as e:
        raise _Bad(str(e))
    values = {"volume_ml": round(g["volume_ml"], 4), "voxels": g["voxels"], "tolerance": tol,
              "mask_bbox": g["mask_bbox"], "axes_mm": g["axes_mm"]}
    note = volume.REACHED_LIMIT if g.get("limited") else None
    return values, {"ml": round(g["precision_ml"], 4)}, note, g["mask"]


def _outline_fields(outs, normal, voxel):
    r = volume.from_outlines(outs, normal, voxel)
    return {"volume_ml": round(r["volume_ml"], 4)}, {"ml": round(r["precision_ml"], 4)}


def _create_volume(uid, kind, body, fields, surface=False):
    if not any(_geoms(uid)):
        raise _Bad("A volume needs a scan with 3D positions")
    mask = None
    if kind == "volume_outlines":
        if body.get("outlines_ras") is not None:
            outs, normal = _outlines_from_ras(uid, body)
        elif body.get("outlines") is not None:
            outs, normal = _outlines_from_pixels(uid, body)
        else:
            raise _Bad("Draw the outlines on the slices first")
        values, prec = _outline_fields(outs, normal, _voxel_near(uid, outs[0][0]))
        fields.update(points_lps=outs, plane_normal=normal, values_json=values,
                      precision_json=prec, note=None)
    else:
        tol = _tolerance(body)
        seed, sop, frame = _seed(uid, body)
        values, prec, note, mask = _grow_fields(uid, seed, tol)
        fields.update(points_lps=[seed], sop_instance_uid=sop, frame=frame, values_json=values,
                      precision_json=prec, note=_with_note(note, SURFACE_NOTE if surface else None))
    return _new(fields, mask)


def _mask_bytes(mid):
    m = _get(mid)
    if m["kind"] != "volume_grow":
        raise _Bad("This measurement has no grown region", 404)
    try:
        with np.load(store.mask_path(mid)) as z:
            mask = z["mask"]
    except (OSError, KeyError, ValueError):  # missing or damaged: grow it again
        v = m["values"] or {}
        if str(v.get("source") or "").startswith("totalseg:"):  # found, not grown: nothing to regrow from
            raise _Bad("This region was found by TotalSegmentator; run Find abnormalities again", 404)
        g = volume.grow(m["series_uid"], m["points_lps"][0], v["tolerance"])
        mask = g["mask"]
        _save_mask(mid, mask)
    return mask.astype(np.uint8)


# ---- same spot on another date ------------------------------------------------------------

def _flat_points(m):
    """(flat list of LPS points, rebuild(flat) -> points_lps in the measurement's shape)."""
    pts = m["points_lps"]
    if m["kind"] != "volume_outlines":
        return list(pts), list
    lens = [len(o) for o in pts]

    def rebuild(f):
        out, k = [], 0
        for n in lens:
            out.append(f[k:k + n])
            k += n
        return out
    return [p for o in pts for p in o], rebuild


def _same_spot(mid, body):
    m = _get(mid)
    target = body.get("target_series_uid") if isinstance(body, dict) else None
    s = db.one("SELECT * FROM series WHERE series_uid=?", (target,)) \
        if isinstance(target, str) else None
    if not s:
        raise _Bad("series not found", 404)
    if m.get("points_lps") is None:
        raise _Bad(NO_GEOMETRY)
    if target == m["series_uid"]:
        raise _Bad("That is this measurement's own scan")
    geoms = _geoms(target)
    if not any(geoms):
        raise _Bad("That scan has no 3D position, so the spot can't be matched on it.")
    flat, rebuild = _flat_points(m)
    normal = m.get("plane_normal")
    extra = []
    if normal is not None and np.linalg.norm(normal) > 1e-9:
        base = np.asarray(flat[0], float)
        extra = [(base + np.asarray(normal, float) / np.linalg.norm(normal)).tolist()]
    hit = mapping._map_points(flat + extra, m["series_uid"], target)
    if hit is None:
        raise _Bad(NOT_LINKED)
    mapped, quality, cset = hit
    new_normal = mapping.unit_between(mapped[0], mapped[-1]) if extra else None
    mapped = mapped[:len(flat)]
    try:
        for p in mapped:
            validate._check_in_volume(geoms, p)
    except _Bad:
        raise _Bad(NOT_REACHED)
    pts = rebuild(mapped)
    fields = {"study_uid": s["study_uid"], "series_uid": target, "kind": m["kind"],
              "label": m.get("label"), "color": m.get("color"), "points_lps": pts,
              "plane_normal": new_normal, "source_measurement_id": mid, "approximate": 1}
    mask = None
    if m["kind"] == "volume_outlines":
        values, prec = _outline_fields(pts, new_normal or m["plane_normal"],
                                       _voxel_near(target, pts[0][0]))
        fields.update(values_json=values, precision_json=prec, note=None)
    elif m["kind"] == "volume_grow":
        values, prec, note, mask = _grow_fields(target, pts[0], (m["values"] or {})["tolerance"])
        fields.update(values_json=values, precision_json=prec, note=note)
    else:
        g = geoms[validate._nearest_image(geoms, pts[0])[0]]
        voxel, axes = _voxel(g)
        res = compute.measure(m["kind"], points_lps=pts, voxel_mm=voxel, axes=axes,
                              plane_normal=new_normal)
        if (m["values"] or {}).get("brightness"):
            b = _brightness_on(target, geoms, pts)
            if b:
                res["values"]["brightness"] = b
        fields.update(values_json=res["values"], precision_json=res["precision"],
                      note=res["note"])
    out = _out(store.get(_new(fields, mask)))
    out.update(quality_state=quality, set_id=cset["id"])
    return out


def _brightness_on(uid, geoms, pts):
    """values.brightness of an outline (LPS) on the image it lies on, or None when it lies on
    no single image (or that image can't give one)."""
    hit = validate._nearest_image(geoms, pts[0])
    if hit is None:
        return None
    g = geoms[hit[0]]
    px = [geometry.lps_to_pixel(g, p) for p in pts]
    if any(abs(q[2]) > float(g["half_tol"]) for q in px):
        return None
    try:
        return _brightness(uid, hit[0], [[q[0], q[1]] for q in px], _modality(uid))
    except (_Bad, ValueError):
        return None


def fmt_date(d):
    d = str(d or "").strip()
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if re.fullmatch(r"\d{8}", d) else d


def chain_entries(mid):
    """Every measurement linked to mid through source_measurement_id (its source, the source's
    source ..., and everything re-measured from any of them), oldest scan date first:
    [{id, date, series_uid, values, text, approximate}]. [] when mid does not exist."""
    m = store.get(mid)
    if not m:
        return []
    seen, root = {m["id"]}, m
    while root.get("source_measurement_id") is not None:
        up = store.get(root["source_measurement_id"])
        if not up or up["id"] in seen:
            break
        seen.add(up["id"])
        root = up
    todo, rows, done = [root], [], set()
    while todo:
        r = todo.pop()
        if r["id"] in done:
            continue
        done.add(r["id"])
        rows.append(r)
        todo += [c for c in map(store.get, store.children(r["id"])) if c and c["id"] not in done]
    out = []
    for r in rows:
        st = db.one("SELECT study_date FROM studies WHERE study_uid=?", (r["study_uid"],)) or {}
        out.append(((str(st.get("study_date") or ""), r.get("created_at") or 0, r["id"]),
                    {"id": r["id"], "date": fmt_date(st.get("study_date")),
                     "series_uid": r["series_uid"], "values": r["values"],
                     "text": compute.format_values(r["kind"], r["values"]),
                     "precision_text": compute.format_precision_short(r.get("precision")),
                     "approximate": bool(r.get("approximate"))}))
    return [e for _, e in sorted(out, key=lambda t: t[0])]


def chain_entry_text(e):
    """'2026-01-30: 14 × 9 mm ± 1.5 mm (approx.)': the date, value and its precision; a
    mapped entry the patient has not adjusted is marked approximate."""
    value = " ".join(x for x in (e["text"], e.get("precision_text")) if x)
    return f"{e['date'] or 'date unknown'}: {value}{' (approx.)' if e.get('approximate') else ''}"


def chain_text(entries):
    """'2024-02-06: 12 × 8 mm ± 1.5 mm → 2026-01-30: 14 × 9 mm ± 1.5 mm (approx.)' ('' for
    fewer than two entries)."""
    if len(entries) < 2:
        return ""
    return " → ".join(chain_entry_text(e) for e in entries)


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


def _focus(d):
    return (0 if d["mode"] in ("full", "intersection") else 1, d["dist_mm"] or 0.0)


def _volume_display(m, g):
    if m["kind"] == "volume_grow":
        return geometry.display_on_image({"point_lps": m["points_lps"][0]}, g)
    best = None
    for o in m["points_lps"]:
        tag = {"point_lps": np.mean(np.asarray(o, float), axis=0).tolist(), "outline_lps": o,
               "plane_normal": m.get("plane_normal")}
        d = geometry.display_on_image(tag, g)
        if d["mode"] != "none" and (best is None or _focus(d) < _focus(best)):
            best = d
    return best


def _display(m, uid, i, g):
    """How measurement m appears on image i (geometry g) of series uid, or None."""
    if m.get("points_lps") is not None:
        if g is None:
            return None
        if m["kind"] in compute.VOLUME_KINDS:
            return _volume_display(m, g)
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
def list_measurements(study_uid: str | None = None, pid: int = Depends(current_profile)):
    def go():
        rows = store.list_for_profile(pid)
        return [_out(m) for m in rows if study_uid is None or m["study_uid"] == study_uid]
    return _guard(go)


def _measured(uid, kind, body, modality, bright):
    """Row fields (points, image, values, precision, note) of a ruler / diameters / angle / area
    from POST or PUT body geometry; values.brightness when bright (2D areas only)."""
    fields = {}
    if body.get("points_ras") is not None:
        _from_ras(uid, kind, body, fields)
    elif body.get("pixel_points") is not None and body.get("image_index") is not None:
        _from_pixels(uid, kind, body, fields)
    else:
        raise _Bad("Pick the points on an image first")
    if bright and (kind != "area" or "_px" not in fields):
        raise _Bad(BRIGHT_2D)
    res = compute.measure(kind, **fields.pop("_calc"))
    px = fields.pop("_px", None)
    if bright:
        res["values"]["brightness"] = _brightness(uid, _index(body.get("image_index")), px,
                                                  modality)
    fields.update(values_json=res["values"], precision_json=res["precision"], note=res["note"])
    return fields


def _bright_flag(body):
    bright = body.get("brightness", False)
    if not isinstance(bright, bool):
        raise _Bad("brightness must be true or false")
    return bright


def _modality(uid):
    return (db.one("SELECT modality FROM series WHERE series_uid=?", (uid,)) or {}).get("modality")


def _move(m, body):
    """Fields of measurement m with its points moved to the body's geometry (validated and
    recomputed like POST). The kind stays; brightness is measured again when it had one; the
    row is no longer approximate (the patient placed the points), unless body.keep_approximate:
    "Place on this slice" only projects the mapped points onto an image, so they are still the
    registration's points and stay approximate until the patient adjusts a handle."""
    uid, kind = m["series_uid"], m["kind"]
    keep = body.get("keep_approximate", False)
    if not isinstance(keep, bool):
        raise _Bad("keep_approximate must be true or false")
    blank = {"points_lps": None, "plane_normal": None, "pixel_points": None,
             "sop_instance_uid": None, "frame": None,
             "approximate": 1 if keep and m.get("approximate") else 0}
    if kind == "volume_grow":
        raise _Bad("A grown volume can't be moved — grow it again from a new spot")
    surface = _surface_pick(body)
    if kind == "volume_outlines":
        if body.get("outlines_ras") is not None:
            outs, normal = _outlines_from_ras(uid, body)
        elif body.get("outlines") is not None:
            outs, normal = _outlines_from_pixels(uid, body)
        else:
            raise _Bad("Draw the outlines on the slices first")
        values, prec = _outline_fields(outs, normal, _voxel_near(uid, outs[0][0]))
        return {**blank, "points_lps": outs, "plane_normal": normal, "values_json": values,
                "precision_json": prec, "note": None}
    had = bool((m.get("values") or {}).get("brightness"))
    bright = had and body.get("points_ras") is None  # 3D-placed points: no image to read
    f = {**blank, **_measured(uid, kind, body, _modality(uid), bright)}
    if surface:
        f["note"] = _with_note(f.get("note"), SURFACE_NOTE)
    return f


@router.post("/measurements")
def create_measurement(body: dict = Body(...)):
    def go():
        uid, kind = body.get("series_uid"), body.get("kind")
        s = db.one("SELECT * FROM series WHERE series_uid=?", (uid,)) if isinstance(uid, str) else None
        if not s:
            raise _Bad("series not found", 404)
        if kind not in ALL_KINDS:
            raise _Bad(f"kind must be one of {', '.join(ALL_KINDS)}")
        label, color = _label(body), _color(body)
        fields = {"study_uid": s["study_uid"], "series_uid": uid, "kind": kind, "label": label,
                  "color": color or PALETTE[
                      store.count(db.profile_of_series(uid)) % len(PALETTE)]}
        bright = _bright_flag(body)
        surface = _surface_pick(body)
        if kind in compute.VOLUME_KINDS:
            if bright:
                raise _Bad(BRIGHT_2D)
            return _out(store.get(_create_volume(uid, kind, body, fields, surface)))
        fields.update(_measured(uid, kind, body, s["modality"], bright))
        if surface:
            fields["note"] = _with_note(fields.get("note"), SURFACE_NOTE)
        return _out(store.get(_new(fields)))
    return _guard_new(body.get("series_uid"), go)


@router.get("/measurements/{mid}")
def get_measurement(mid: int):
    return _guard(lambda: _out(_get(mid)))


@router.put("/measurements/{mid}")
def update_measurement(mid: int, body: dict = Body(...)):
    def go():
        m = _get(mid)
        bad = set(body) - set(EDITABLE) - set(GEOMETRY) - {"keep_approximate"}
        if bad:
            raise _Bad(f"can't change: {', '.join(sorted(bad))}")
        if "keep_approximate" in body and not any(k in body for k in GEOMETRY):
            raise _Bad("keep_approximate goes with new points")
        fields = _move(m, body) if any(k in body for k in GEOMETRY) else {}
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


@router.get("/measurements/{mid}/mask.bin")
def measurement_mask(mid: int):
    """The grown region as uint8 (1 inside) over values.mask_bbox, x fastest (z, y, x order).
    Header X-Mask-Size: "x,y,z"."""
    try:
        mask = _mask_bytes(mid)
    except _Bad as e:
        return validate._err(str(e), e.status)
    except ValueError as e:
        return validate._err(str(e), 400)
    z, y, x = mask.shape
    return Response(mask.tobytes(order="C"), media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Mask-Size": f"{x},{y},{z}"})


@router.post("/measurements/{mid}/same-spot")
def same_spot(mid: int, body: dict = Body(...)):
    return _guard_new(body.get("target_series_uid"), lambda: _same_spot(mid, body))


@router.get("/measurements/{mid}/chain")
def measurement_chain(mid: int):
    def go():
        _get(mid)
        return chain_entries(mid)
    return _guard(go)


# ---- what the 2D viewer needs ------------------------------------------------------------

def _locate(mid):
    from . import render
    m = _get(mid)
    hit = render.pick_image(m)
    if hit is not None:
        return {"image_index": hit[0]}
    flat = _flat_points(m)[0] if m.get("points_lps") is not None else []
    if flat:
        geoms = _geoms(m["series_uid"])
        near = validate._nearest_image(geoms, flat[0]) if any(geoms) else None
        if near is not None:
            return {"image_index": near[0]}
    raise _Bad("This measurement isn't on an image of its series", 404)


def _targets(mid):
    """Scans of other dates this measurement can be re-measured on (linked by a ready
    comparison with good alignment), oldest first: [{series_uid, study_uid, date, description,
    measurement_id}] (measurement_id: the linked measurement already there, else None).
    [] for measurements without 3D positions."""
    m = _get(mid)
    if m.get("points_lps") is None:
        return []
    sets = mapping.compare_store.list_sets(db.profile_of_study(m["study_uid"]))
    have = {}
    for e in chain_entries(mid):
        have.setdefault(e["series_uid"], e["id"])
    out = []
    for uid in mapping.linked_series(m["series_uid"], sets):
        if not mapping._chain(m["series_uid"], uid, sets):
            continue
        s = db.one("SELECT s.series_uid, s.study_uid, s.description, st.study_date FROM series s "
                   "JOIN studies st USING(study_uid) WHERE s.series_uid=?", (uid,))
        if not s or s["study_uid"] == m["study_uid"]:
            continue
        out.append({"series_uid": uid, "study_uid": s["study_uid"],
                    "date": fmt_date(s["study_date"]), "description": s["description"],
                    "measurement_id": have.get(uid), "_d": str(s["study_date"] or "")})
    out.sort(key=lambda t: t.pop("_d"))
    return out


@router.get("/measurements/{mid}/locate")
def locate_measurement(mid: int):
    return _guard(lambda: _locate(mid))


@router.get("/measurements/{mid}/targets")
def measurement_targets(mid: int):
    return _guard(lambda: _targets(mid))


@router.get("/measurements/{mid}/snapshot.png")
def measurement_snapshot(mid: int, size: str = "1024"):
    """The measurement drawn on the image it lies on (measure.render); 404 when it lies on no
    single image (3D-only). Bad query values answer in the API's {"error"} shape."""
    from . import render
    try:
        m = _get(mid)
        try:
            size = max(64, min(int(size), 1024))
        except ValueError:
            raise _Bad("size must be a whole number of pixels")
        png = render.measurement_snapshot(m, size)
    except _Bad as e:
        return validate._err(str(e), e.status)
    except ValueError as e:  # lies on no single image (3D-only), or its image is gone
        return validate._err(str(e) or "image unavailable", 404)
    except Exception:  # unreadable DICOM, file gone ...
        log.warning("measurement %s snapshot failed", mid, exc_info=True)
        return validate._err("image unavailable", 500)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-cache"})
