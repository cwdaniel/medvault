"""FastAPI router for scan tags: /api/tags*, /api/series/{uid}/geometry/{i},
/api/series/{uid}/image/{i}/tags. Errors are JSON {"error": "..."}.

Creating a tag: either on a 2D image (image_index + point_px / outline_px in that image's
pixels; x = column, y = row, pixel centres at integers) or from the 3D view (point_ras /
outline_ras / plane_normal_ras in NiiVue world RAS mm). Tags on images with DICOM geometry are
stored in LPS mm with the drawing plane's normal; tags on images without geometry (X-ray, cine
frames) keep pixel coordinates plus the image's SOP Instance UID and frame, so they only ever
show on that one image and are never mapped to another date.
"""
import logging
import math
import os
import re

import numpy as np
import pydicom
from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse, Response

from .. import db, imaging
from ..compare import store as compare_store
from . import geometry, mapping, render, store
from .images import Bad as _Bad, entry as _entry, geoms as _geoms, index_of as _index_of

log = logging.getLogger("medvault.tags.api")
router = APIRouter(prefix="/api")

MAX_RAW_OUTLINE = 2000
MAX_OUTLINE = 200
PX_SIMPLIFY_TOL = 0.25   # px: freehand jitter below this is dropped before the 200-point cap
MM_SIMPLIFY_TOL = 0.1    # mm, for outlines drawn in the 3D view
MAX_TITLE = 120
MAX_TEXT = 4000
PALETTE = ("#ef4444", "#f59e0b", "#22c55e", "#06b6d4", "#3b82f6", "#a855f7", "#ec4899")
_HEX = re.compile(r"#[0-9a-fA-F]{6}")
EDITABLE = ("title", "note", "question", "status", "answer", "color")
_NO_STORE = {"Cache-Control": "no-store"}


def _err(msg, status=400):
    return JSONResponse({"error": msg}, status, headers=_NO_STORE)


def _ok(obj):
    return JSONResponse(obj, headers=_NO_STORE)


def _guard(fn):
    try:
        return _ok(fn())
    except _Bad as e:
        return _err(str(e), e.status)
    except ValueError as e:
        return _err(str(e), 400)


def _series(uid):
    s = db.one("SELECT * FROM series WHERE series_uid=?", (uid,))
    if not s:
        raise _Bad("series not found", 404)
    return s


def _tag_or_404(tag_id):
    t = store.get_tag(tag_id)
    if not t:
        raise _Bad("tag not found", 404)
    return t


def _date(v):
    d = re.sub(r"\D", "", str(v or ""))
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) >= 8 else str(v or "")


# ---- per-image facts ----------------------------------------------------------------------

# ---- input validation ---------------------------------------------------------------------

def _num(v, what):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise _Bad(f"{what} must be numbers")
    return float(v)


def _vec(v, n, what):
    if not isinstance(v, (list, tuple)) or len(v) != n:
        raise _Bad(f"{what} must be a list of {n} numbers")
    return [_num(x, what) for x in v]


def _outline(v, n, what):
    if v is None or v == []:
        return None
    if not isinstance(v, list):
        raise _Bad(f"{what} must be a list of points")
    if len(v) > MAX_RAW_OUTLINE:
        raise _Bad(f"The outline has too many points (at most {MAX_RAW_OUTLINE})")
    pts = [_vec(p, n, what) for p in v]
    if len(pts) < 3:
        raise _Bad("An outline needs at least three points")
    return pts


def _inside(x, y, rows, cols):
    return -0.5 <= x <= cols - 0.5 and -0.5 <= y <= rows - 0.5


def _nearest_image(geoms, p):
    """(i, x, y, dist) of the geometric image whose plane is nearest to LPS point p."""
    best = None
    for i, g in enumerate(geoms):
        if g is None:
            continue
        d = float(np.dot(np.asarray(p) - np.asarray(g["origin"]), g["normal"]))
        if best is None or abs(d) < abs(best[3]):
            best = (i, *geometry.lps_to_pixel(g, p)[:2], d)
    return best


def _check_in_volume(geoms, p):
    hit = _nearest_image(geoms, p)
    if hit is None:
        raise _Bad("This series has no 3D position information")
    i, x, y, d = hit
    g = geoms[i]
    if abs(d) > g["half_tol"] * 1.01 + 1e-3 or not _inside(x, y, g["rows"], g["cols"]):
        raise _Bad("That spot is outside this scan")


def _from_pixels(uid, body, fields):
    i = body.get("image_index")
    if isinstance(i, float) and i.is_integer():
        i = int(i)
    sop, frame, rows, cols = _entry(uid, i)
    g = geometry.image_geometry(uid, i)
    if g is not None:
        rows, cols = g["rows"], g["cols"]
    if body.get("point_px") is None:
        raise _Bad("Click the spot on the image first")
    point = _vec(body.get("point_px"), 2, "point_px")
    outline = _outline(body.get("outline_px"), 2, "outline_px")
    for x, y in [point, *(outline or [])]:
        if not _inside(x, y, rows, cols):
            raise _Bad("That spot is outside the image")
    if outline:
        outline = geometry.simplify(outline, MAX_OUTLINE, PX_SIMPLIFY_TOL)
    fields.update(sop_instance_uid=sop, frame=frame)
    if g is None:
        fields.update(pixel_point=point, pixel_outline=outline)
    else:
        fields.update(point_lps=geometry.pixel_to_lps(g, *point),
                      outline_lps=[geometry.pixel_to_lps(g, *p) for p in outline] if outline else None,
                      plane_normal=list(g["normal"]))


def _from_ras(uid, body, fields):
    geoms = _geoms(uid)
    if not any(geoms):
        raise _Bad("This series has no 3D position information, so it can only be tagged "
                   "on its 2D images")
    point = geometry.ras_to_lps(_vec(body.get("point_ras"), 3, "point_ras"))
    outline = _outline(body.get("outline_ras"), 3, "outline_ras")
    outline = [geometry.ras_to_lps(p) for p in outline] if outline else None
    for p in [point, *(outline or [])]:
        _check_in_volume(geoms, p)
    if outline:
        outline = geometry.simplify(outline, MAX_OUTLINE, MM_SIMPLIFY_TOL)
    normal = None
    if outline and body.get("plane_normal_ras") is None:
        raise _Bad("plane_normal_ras is required with outline_ras")
    if body.get("plane_normal_ras") is not None:
        n = np.asarray(geometry.ras_to_lps(_vec(body["plane_normal_ras"], 3, "plane_normal_ras")))
        if np.linalg.norm(n) < 1e-9:
            raise _Bad("plane_normal_ras must not be zero")
        normal = (n / np.linalg.norm(n)).tolist()
    fields.update(point_lps=point, outline_lps=outline, plane_normal=normal)


def _opt_text(body, key):
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise _Bad(f"{key} must be text")
    v = v.strip()
    limit = MAX_TITLE if key == "title" else MAX_TEXT
    if len(v) > limit:
        raise _Bad(f"{key} is too long (at most {limit} characters)")
    return v


def _color(body):
    """#rrggbb from the body (400 when malformed); None when absent."""
    v = _opt_text(body, "color")
    if v is None:
        return None
    if not _HEX.fullmatch(v):
        raise _Bad("color must be like #ff0000")
    return v.lower()


# ---- display ------------------------------------------------------------------------------

def _pixel_display(tag):
    return {"mode": "full", "points": tag.get("pixel_outline") or [], "segments": [],
            "point": tag.get("pixel_point"), "dist_mm": None}


def _own_display(tag, uid, i, g):
    if tag.get("point_lps") is not None:
        return geometry.display_on_image(tag, g) if g is not None else None
    if tag.get("pixel_point") is None:
        return None
    sop, frame, _, _ = _entry(uid, i)
    if sop and sop == tag.get("sop_instance_uid") and frame == tag.get("frame"):
        return _pixel_display(tag)
    return None


def _mapped_geo(tag, m):
    return {**tag, "point_lps": m["point_lps"], "outline_lps": m["outline_lps"],
            "plane_normal": m["plane_normal"]}


def _from_date(tag):
    st = db.one("SELECT study_date FROM studies WHERE study_uid=?", (tag.get("study_uid"),))
    return _date((st or {}).get("study_date"))


def _image_tags(uid, i):
    _series(uid)
    if not 0 <= i < len(imaging.get_index(uid).entries):
        raise _Bad("no such image in this series", 404)
    g =geometry.image_geometry(uid, i)
    out = []
    for t in store.tags_for_series(uid):
        d = _own_display(t, uid, i, g)
        if d and d["mode"] != "none":
            out.append({"tag": t, "display": d, "mapped": False})
    if g is None:
        return out
    sets = compare_store.list_sets()  # once per request: this runs on every slice scroll
    for src in mapping.linked_series(uid, sets):
        for t in store.tags_for_series(src):
            m = mapping.map_tag(t, uid, sets)
            if not m:
                continue
            d = geometry.display_on_image(_mapped_geo(t, m), g)
            if d["mode"] != "none":
                out.append({"tag": t, "display": d, "mapped": True, "from_date": _from_date(t),
                            "quality_state": m["quality_state"], "set_id": m["set_id"]})
    return out


def _focus(d):
    """A pixel to centre on for a display: the point, else the outline / cut centre."""
    if d.get("point") is not None:
        return d["point"]
    pts = d.get("points") or [p for s in d.get("segments") or [] for p in s]
    if not pts:
        return None
    return np.mean(np.asarray(pts, float), axis=0).tolist()


def _locate(tag_id, series_uid):
    t = _tag_or_404(tag_id)
    uid = series_uid or t["series_uid"]
    _series(uid)
    if uid == t["series_uid"]:
        if t.get("point_lps") is None:
            i = _index_of(uid, t.get("sop_instance_uid"), t.get("frame"))
            if i is None or t.get("pixel_point") is None:
                raise _Bad("the image this tag was drawn on is no longer in the series", 404)
            x, y = t["pixel_point"]
            return {"image_index": i, "x": x, "y": y}
        geo = t
    else:
        m = mapping.map_tag(t, uid, compare_store.list_sets())
        if not m:
            raise _Bad("this tag is not shown on that series", 404)
        geo = _mapped_geo(t, m)
    hit = render.pick_image(geo, uid)  # ties at one position: the image it was drawn on
    if hit is None or _focus(hit[1]) is None:
        raise _Bad("no image of that series shows this tag", 404)
    x, y = _focus(hit[1])
    return {"image_index": hit[0], "x": x, "y": y}


def _mapped_target(tag, sets=None, uncovered=None):
    """(series_uid, mapping) of the first linked series (newest compare set first) with an
    image that contains the mapped tag — the "same spot on the other date" — or None. A series
    the tag maps onto but whose images don't reach the spot (it lies outside that scan) is
    skipped; the first such series uid is appended to `uncovered` when a list is given."""
    if tag.get("point_lps") is None:
        return None
    sets = compare_store.list_sets() if sets is None else sets
    for other in mapping.linked_series(tag["series_uid"], sets):
        m = mapping.map_tag(tag, other, sets)
        if not m:
            continue
        if render.pick_image(_mapped_geo(tag, m), other, require_on_image=True) is not None:
            return other, m
        if uncovered is not None and not uncovered:
            uncovered.append(other)
    return None


def _series_date(uid):
    s = db.one("SELECT study_uid FROM series WHERE series_uid=?", (uid,)) or {}
    st = db.one("SELECT study_date FROM studies WHERE study_uid=?", (s.get("study_uid"),)) or {}
    return s.get("study_uid"), _date(st.get("study_date"))


def _mapped_info(tag_id):
    """{"mapped": target or None, "uncovered": {series_uid, study_uid, date} or None} — uncovered
    names the other date whose scan doesn't reach this spot (only when nothing is mapped)."""
    t = _tag_or_404(tag_id)
    missed = []
    hit = _mapped_target(t, uncovered=missed)
    if hit is None:
        if not missed:
            return {"mapped": None, "uncovered": None}
        study_uid, date = _series_date(missed[0])
        return {"mapped": None,
                "uncovered": {"series_uid": missed[0], "study_uid": study_uid, "date": date}}
    uid, m = hit
    study_uid, date = _series_date(uid)
    return {"mapped": {"series_uid": uid, "study_uid": study_uid, "date": date,
                       "set_id": m["set_id"], "quality_state": m["quality_state"]},
            "uncovered": None}


def _tags3d(uid):
    """Tags to draw in the series' 3D view (LPS mm): its own tags with geometry, plus tags of
    linked series mapped onto it through a ready compare set (flagged, always approximate)."""
    _series(uid)
    out = [{"tag": t, "point_lps": t["point_lps"], "outline_lps": t.get("outline_lps"),
            "mapped": False} for t in store.tags_for_series(uid) if t.get("point_lps") is not None]
    sets = compare_store.list_sets()
    for src in mapping.linked_series(uid, sets):
        for t in store.tags_for_series(src):
            m = mapping.map_tag(t, uid, sets)
            if m:
                out.append({"tag": t, "point_lps": m["point_lps"], "outline_lps": m["outline_lps"],
                            "mapped": True, "from_date": _from_date(t),
                            "quality_state": m["quality_state"], "set_id": m["set_id"]})
    return out


# ---- routes -------------------------------------------------------------------------------

@router.get("/series/{uid}/geometry/{i}")
def series_geometry(uid: str, i: int):
    def go():
        _series(uid)
        return geometry.image_geometry(uid, i) or {"geometry": None}
    return _guard(go)


@router.get("/series/{uid}/image/{i}/tags")
def image_tags(uid: str, i: int):
    return _guard(lambda: _image_tags(uid, i))


@router.get("/tags")
def list_tags(study_uid: str | None = None, status: str | None = None):
    def go():
        if status is not None and status not in store.STATUSES:
            raise _Bad(f"status must be one of {', '.join(store.STATUSES)}")
        return store.list_tags(study_uid=study_uid, status=status)
    return _guard(go)


@router.post("/tags/order")
def order_tags(body: dict = Body(...)):
    def go():
        ids = body.get("ids")
        if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool)
                                                for i in ids):
            raise _Bad("ids must be a list of tag ids")
        store.reorder_tags(ids)
        return {"ok": True}
    return _guard(go)


@router.post("/tags")
def create_tag(body: dict = Body(...)):
    def go():
        study_uid, uid = body.get("study_uid"), body.get("series_uid")
        if not isinstance(study_uid, str) or not db.one(
                "SELECT 1 x FROM studies WHERE study_uid=?", (study_uid,)):
            raise _Bad("study not found", 404)
        s = db.one("SELECT * FROM series WHERE series_uid=?", (uid,)) if isinstance(uid, str) else None
        if not s or s["study_uid"] != study_uid:
            raise _Bad("series not found in this study", 404)
        title = _opt_text(body, "title")
        if not title:
            raise _Bad("A tag needs a title")
        fields = {"study_uid": study_uid, "series_uid": uid, "title": title}
        for k in ("note", "question", "preset"):
            fields[k] = _opt_text(body, k)
        fields["color"] = _color(body) or PALETTE[len(store.list_tags()) % len(PALETTE)]
        for k in ("wc", "ww"):
            fields[k] = None if body.get(k) is None else _num(body[k], k)
        if body.get("point_ras") is not None:
            _from_ras(uid, body, fields)
        elif body.get("image_index") is not None:
            _from_pixels(uid, body, fields)
        else:
            raise _Bad("Pick a spot on an image first")
        return store.get_tag(store.create_tag(**fields))
    return _guard(go)


@router.get("/tags/{tag_id}")
def get_tag(tag_id: int):
    return _guard(lambda: _tag_or_404(tag_id))


@router.put("/tags/{tag_id}")
def update_tag(tag_id: int, body: dict = Body(...)):
    def go():
        _tag_or_404(tag_id)
        bad = set(body) - set(EDITABLE)
        if bad:
            raise _Bad(f"can't change: {', '.join(sorted(bad))}")
        fields = {k: _opt_text(body, k) for k in body if k != "color"}
        if "color" in body:
            fields["color"] = _color(body)
            if fields["color"] is None:
                raise _Bad("color must be like #ff0000")
        store.update_tag(tag_id, **fields)
        return store.get_tag(tag_id)
    return _guard(go)


@router.delete("/tags/{tag_id}")
def delete_tag(tag_id: int):
    def go():
        _tag_or_404(tag_id)
        store.delete_tag(tag_id)
        return {"ok": True}
    return _guard(go)


@router.get("/tags/{tag_id}/locate")
def locate_tag(tag_id: int, series: str | None = None):
    return _guard(lambda: _locate(tag_id, series))


@router.get("/series/{uid}/tags3d")
def series_tags3d(uid: str):
    return _guard(lambda: _tags3d(uid))


@router.get("/tags/{tag_id}/mapped")
def tag_mapped(tag_id: int):
    return _guard(lambda: _mapped_info(tag_id))


@router.get("/tags/{tag_id}/snapshot.png")
def tag_snapshot(tag_id: int, mapped: str = "0", size: str = "1024"):
    """The tag drawn on the image that shows it best (render.tag_snapshot); mapped=1: the same
    spot on the other date (first linked series with an image that contains it; 404 when there
    is none). Bad query values answer in the API's {"error"} shape, not FastAPI's 422."""
    try:
        t = _tag_or_404(tag_id)
        if mapped not in ("0", "1", "true", "false"):
            raise _Bad("mapped must be 0 or 1")
        try:
            size = max(64, min(int(size), 1024))
        except ValueError:
            raise _Bad("size must be a whole number of pixels")
        if mapped in ("1", "true"):
            hit = _mapped_target(t)
            if hit is None:
                raise _Bad("this tag is not shown on another date", 404)
            png = render.tag_snapshot(t, hit[0], hit[1], max_size=size)
        else:
            png = render.tag_snapshot(t, max_size=size)
    except _Bad as e:
        return _err(str(e), e.status)
    except (ValueError, OSError) as e:
        return _err(str(e) or "image unavailable", 404)
    except Exception as e:  # unreadable DICOM, damaged transform ...
        log.warning("tag %s snapshot failed: %s", tag_id, e)
        return _err("image unavailable", 404)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-cache"})
