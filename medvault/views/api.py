"""FastAPI router for saved views (/api/views*) and captures (/api/captures*).

A saved view is a named fly-view camera {position_lps, target_lps, up_lps, fov_deg} in DICOM
LPS mm, with the viewport layout and the shared state (show only, cuts, structure map ...) as
opaque JSON for the web app. GET /views/{id}/mapped?series= moves the camera onto another date
of a compare set through tags.mapping: position and target as points, up as a direction; the
result is always approximate.

A capture is a full-size PNG of a viewport, POSTed as the raw request body (Content-Type
image/png; ids in the query string). It is streamed to a temporary file under captures/ while
the bytes are counted (413 above MAX_CAPTURE_BYTES), its PNG signature + IHDR are checked on the
first 24 bytes, then the row is inserted and the file renamed to DATA_DIR/captures/<id>.png.
Errors are JSON {"error": "..."}.
"""
import json
import math
import struct
import uuid

import numpy as np
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from .. import db
from ..measure import store as measure_store
from ..profiles.guard import current_profile
from ..tags import mapping, validate
from ..tags.images import Bad as _Bad
from . import store

router = APIRouter(prefix="/api")

MAX_NAME = 120
MAX_STATE_BYTES = 64 * 1024
MAX_CAPTURE_BYTES = 20 * 1024 * 1024
MAX_CAPTURE_SIDE = 16384
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
EDITABLE = ("name", "camera", "layout", "state")
_guard, _vec = validate._guard, validate._vec


# ---- saved views ---------------------------------------------------------------------------

def _name(v):
    if not isinstance(v, str) or not v.strip():
        raise _Bad("A view needs a name")
    v = v.strip()
    if len(v) > MAX_NAME:
        raise _Bad(f"name is too long (at most {MAX_NAME} characters)")
    return v


def _camera(v):
    if not isinstance(v, dict):
        raise _Bad("camera must be {position_lps, target_lps, up_lps, fov_deg}")
    bad = set(v) - {"position_lps", "target_lps", "up_lps", "fov_deg"}
    if bad:
        raise _Bad(f"unknown camera field(s): {', '.join(sorted(bad))}")
    pos = _vec(v.get("position_lps"), 3, "position_lps")
    tgt = _vec(v.get("target_lps"), 3, "target_lps")
    up = _vec(v.get("up_lps"), 3, "up_lps")
    if np.linalg.norm(np.subtract(tgt, pos)) < 1e-6:
        raise _Bad("The camera's position and target must differ")
    if np.linalg.norm(up) < 1e-9:
        raise _Bad("up_lps must not be zero")
    fov = v.get("fov_deg", 50.0)
    if isinstance(fov, bool) or not isinstance(fov, (int, float)) or not math.isfinite(fov) \
            or not 1.0 <= fov <= 179.0:
        raise _Bad("fov_deg must be a number from 1 to 179")
    return {"position_lps": pos, "target_lps": tgt,
            "up_lps": (np.asarray(up) / np.linalg.norm(up)).tolist(), "fov_deg": float(fov)}


def _blob(v, what):
    if v is None:
        return None
    if not isinstance(v, dict):
        raise _Bad(f"{what} must be an object")
    if len(json.dumps(v)) > MAX_STATE_BYTES:
        raise _Bad(f"{what} is too large")
    return v


def _view(vid):
    v = store.get_view(vid)
    if not v:
        raise _Bad("view not found", 404)
    return v


def _create_view(body):
    uid = body.get("series_uid")
    s = db.one("SELECT * FROM series WHERE series_uid=?", (uid,)) if isinstance(uid, str) else None
    if not s:
        raise _Bad("series not found", 404)
    vid = store.create_view(study_uid=s["study_uid"], series_uid=uid, name=_name(body.get("name")),
                            camera_json=_camera(body.get("camera")),
                            layout_json=_blob(body.get("layout"), "layout"),
                            state_json=_blob(body.get("state"), "state"))
    if vid is None:   # deleted while this was being worked out
        raise _Bad("series not found", 404)
    return store.get_view(vid)


def _update_view(vid, body):
    _view(vid)
    bad = set(body) - set(EDITABLE)
    if bad:
        raise _Bad(f"can't change: {', '.join(sorted(bad))}")
    f = {}
    if "name" in body:
        f["name"] = _name(body["name"])
    if "camera" in body:
        f["camera_json"] = _camera(body["camera"])
    for k in ("layout", "state"):
        if k in body:
            f[f"{k}_json"] = _blob(body[k], k)
    store.update_view(vid, **f)
    return store.get_view(vid)


def map_camera(cam, source_uid, target_uid, sets=None):
    """(camera on target_uid, quality_state, set id) or None when no ready set links them."""
    pos, tgt, up = (np.asarray(cam[k], float) for k in ("position_lps", "target_lps", "up_lps"))
    hit = mapping._map_points([pos.tolist(), tgt.tolist(), (pos + up).tolist()],
                              source_uid, target_uid, sets)
    if hit is None:
        return None
    (p2, t2, tip), quality, s = hit
    up2 = mapping.unit_between(p2, tip) or cam["up_lps"]
    return ({"position_lps": p2, "target_lps": t2, "up_lps": up2,
             "fov_deg": cam.get("fov_deg", 50.0)}, quality, s["id"])


def _mapped(vid, series):
    v = _view(vid)
    if not isinstance(series, str) or not series:
        raise _Bad("series is required")
    if not db.one("SELECT 1 x FROM series WHERE series_uid=?", (series,)):
        raise _Bad("series not found", 404)
    if series == v["series_uid"]:
        return {"view": v, "series_uid": series, "camera": v["camera"], "approximate": False,
                "quality_state": None, "set_id": None}
    hit = map_camera(v["camera"] or {}, v["series_uid"], series) if v.get("camera") else None
    if hit is None:
        raise _Bad("This view can't be opened on that scan: no ready comparison with good "
                   "alignment links them.", 404)
    cam, quality, sid = hit
    return {"view": v, "series_uid": series, "camera": cam, "approximate": True,
            "quality_state": quality, "set_id": sid}


def _targets(vid):
    """Scans of other dates this view can be opened on (linked to its series by a ready
    comparison with good alignment), oldest first: [{series_uid, study_uid, date,
    description}]. The mapped camera itself comes from /views/{id}/mapped."""
    from ..measure.api import fmt_date
    v = _view(vid)
    sets = mapping.compare_store.list_sets(db.profile_of_study(v["study_uid"]))
    out = []
    for uid in mapping.linked_series(v["series_uid"], sets):
        if not mapping._chain(v["series_uid"], uid, sets):
            continue
        s = db.one("SELECT s.series_uid, s.study_uid, s.description, st.study_date FROM series s "
                   "JOIN studies st USING(study_uid) WHERE s.series_uid=?", (uid,))
        if not s or s["study_uid"] == v["study_uid"]:
            continue
        out.append({"series_uid": uid, "study_uid": s["study_uid"],
                    "date": fmt_date(s["study_date"]), "description": s["description"],
                    "_d": str(s["study_date"] or "")})
    out.sort(key=lambda t: t.pop("_d"))
    return out


@router.get("/views")
def list_views(study_uid: str | None = None, series_uid: str | None = None,
               pid: int = Depends(current_profile)):
    return _guard(lambda: store.list_views(pid, study_uid, series_uid))


@router.post("/views")
def create_view(body: dict = Body(...)):
    return _guard(lambda: _create_view(body))


@router.get("/views/{vid}")
def get_view(vid: int):
    return _guard(lambda: _view(vid))


@router.put("/views/{vid}")
def update_view(vid: int, body: dict = Body(...)):
    return _guard(lambda: _update_view(vid, body))


@router.delete("/views/{vid}")
def delete_view(vid: int):
    def go():
        _view(vid)
        store.delete_view(vid)
        return {"ok": True}
    return _guard(go)


@router.get("/views/{vid}/targets")
def view_targets(vid: int):
    return _guard(lambda: _targets(vid))


@router.get("/views/{vid}/mapped")
def mapped_view(vid: int, series: str | None = None):
    return _guard(lambda: _mapped(vid, series))


# ---- captures ------------------------------------------------------------------------------

def png_size(head):
    """(width, height) from a PNG's first 24 bytes (signature + IHDR); _Bad when not a PNG."""
    if not head.startswith(PNG_MAGIC) or len(head) < 24 or head[12:16] != b"IHDR":
        raise _Bad("That file is not a PNG picture")
    w, h = struct.unpack(">II", head[16:24])
    if not (0 < w <= MAX_CAPTURE_SIDE and 0 < h <= MAX_CAPTURE_SIDE):
        raise _Bad("That picture's size is not usable")
    return w, h


def _too_big():
    return _Bad(f"The picture is too big (at most {MAX_CAPTURE_BYTES // (1024 * 1024)} MB)", 413)


def _opt_id(raw, key, exists, what):
    if raw is None or str(raw).strip() == "":
        return None
    try:
        v = int(str(raw).strip())
    except ValueError:
        raise _Bad(f"{key} must be a number")
    if not exists(v):
        raise _Bad(f"{what} not found", 404)
    return v


def _capture_out(c):
    c = dict(c)
    c["approximate"] = bool(c.get("approximate"))
    c["url"] = f"/api/captures/{c['id']}.png"
    return c


def _capture_fields(q):
    """Row fields from the query string (series_uid, optional study_uid / view_id /
    measurement_id / approximate). A picture of a view or measurement shown on another scan, or
    of a mapped measurement, is approximate whatever the client says."""
    uid = (q.get("series_uid") or "").strip()
    s = db.one("SELECT * FROM series WHERE series_uid=?", (uid,)) if uid else None
    if not s:
        raise _Bad("series not found", 404)
    study = q.get("study_uid")
    if study is not None and study != s["study_uid"]:
        raise _Bad("That series is not in that study")
    view_id = _opt_id(q.get("view_id"), "view_id", store.get_view, "view")
    mid = _opt_id(q.get("measurement_id"), "measurement_id", measure_store.get, "measurement")
    flag = q.get("approximate")
    if flag not in (None, "", "0", "1", "true", "false"):
        raise _Bad("approximate must be 0 or 1")
    approx = flag in ("1", "true")
    v = store.get_view(view_id) if view_id else None
    m = measure_store.get(mid) if mid else None
    approx = approx or bool(v and v["series_uid"] != uid) or bool(
        m and (m["series_uid"] != uid or m.get("approximate")))
    return {"study_uid": s["study_uid"], "series_uid": uid, "view_id": view_id,
            "measurement_id": mid, "approximate": 1 if approx else 0}


def _finish_capture(fields, tmp, w, h):
    """Insert the row, then move the uploaded file into place (the row goes if that fails)."""
    cid = store.create_capture(**fields, width=w, height=h, path=None)
    if cid is None:   # deleted while the picture was uploading
        raise _Bad("series not found", 404)
    try:
        tmp.replace(store.capture_file(cid))
    except OSError:
        store.delete_capture(cid)
        raise _Bad("The picture could not be saved (is the disk full?)", 500)
    store.update_capture(cid, path=f"captures/{cid}.png")
    saved = store.get_capture(cid)
    if not saved:   # the scan was deleted before the file got there, so nothing else removes it
        store.capture_file(cid).unlink(missing_ok=True)
        raise _Bad("series not found", 404)
    return _capture_out(saved)


async def _create_capture(request):
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ctype != "image/png":
        raise _Bad("Send the picture as the request body with Content-Type image/png", 415)
    try:
        n = int(request.headers.get("content-length") or 0)
    except ValueError:
        n = 0
    if n > MAX_CAPTURE_BYTES:
        raise _too_big()
    fields = await run_in_threadpool(_capture_fields, dict(request.query_params))
    folder = store.capture_file(0).parent
    await run_in_threadpool(folder.mkdir, parents=True, exist_ok=True)
    tmp = folder / f"upload-{uuid.uuid4().hex}.part"
    size, head, w, h = 0, b"", None, None
    try:
        with open(tmp, "wb") as f:  # chunks are small; memory stays constant
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_CAPTURE_BYTES:
                    raise _too_big()
                if w is None:
                    head += chunk[:24 - len(head)]
                    if len(head) >= 24:
                        w, h = png_size(head)
                f.write(chunk)
        if w is None:
            png_size(head)  # fewer than 24 bytes: not a PNG
        return await run_in_threadpool(_finish_capture, fields, tmp, w, h)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _capture(cid):
    c = store.get_capture(cid)
    if not c:
        raise _Bad("picture not found", 404)
    return c


@router.post("/captures")
async def create_capture(request: Request):
    """Body: the PNG itself (Content-Type: image/png), at most MAX_CAPTURE_BYTES. Query:
    series_uid, optional study_uid, view_id, measurement_id, approximate=1."""
    try:
        return validate._ok(await _create_capture(request))
    except _Bad as e:
        return validate._err(str(e), e.status)


@router.get("/captures")
def list_captures(study_uid: str | None = None, pid: int = Depends(current_profile)):
    return _guard(lambda: [_capture_out(c) for c in store.list_captures(pid, study_uid)])


@router.get("/captures/{cid}.png")
def capture_png(cid: int):
    try:
        _capture(cid)
    except _Bad as e:
        return validate._err(str(e), e.status)
    path = store.capture_file(cid)
    if not path.is_file():
        return validate._err("picture not found", 404)
    return FileResponse(path, media_type="image/png",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/captures/{cid}")
def get_capture(cid: int):
    return _guard(lambda: _capture_out(_capture(cid)))


@router.delete("/captures/{cid}")
def delete_capture(cid: int):
    def go():
        _capture(cid)
        store.delete_capture(cid)
        return {"ok": True}
    return _guard(go)
