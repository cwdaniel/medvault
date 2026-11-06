"""FastAPI router for /api/compare/*."""
import logging

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse, Response

from .. import db, imaging, jobs, ollama_client
from . import ai, pairing, render, store

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

_NO_STORE = {"Cache-Control": "no-store"}


def _status_for(msg):
    if msg == "comparison set not found":
        return 404
    if msg == "series not prepared for comparison":
        return 409
    return 400


def _png(fn, *args, **kw):
    try:
        data = fn(*args, **kw)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, _status_for(str(e)))
    return Response(data, media_type="image/png", headers=_NO_STORE)


def _json(fn, *args, **kw):
    try:
        return JSONResponse(fn(*args, **kw), headers=_NO_STORE)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, _status_for(str(e)))


def _err(msg, status=400):
    return JSONResponse({"error": msg}, status)


@router.get("/compare/candidates")
def candidates():
    out = pairing.propose()
    existing = {}
    for s in store.list_sets():  # newest first; keep the newest per key
        key = (s["reference_series_uid"], frozenset(m["series_uid"] for m in s["members"]))
        existing.setdefault(key, s["id"])
    for p in out:
        key = (p["reference_series_uid"], frozenset(p["earlier_series_uids"]))
        p["existing_set_id"] = existing.get(key)
    return out


@router.get("/compare/sets")
def list_sets():
    return store.list_sets()


def _series_row(uid):
    return db.one("SELECT s.*, st.study_date AS study_date, st.description AS study_description "
                  "FROM series s JOIN studies st ON st.study_uid = s.study_uid "
                  "WHERE s.series_uid=?", (uid,))


def _classify(row):
    try:
        header = imaging.get_index(row["series_uid"]).first
    except Exception as e:
        log.warning("no header for %s: %s", row["series_uid"], e)
        header = None
    return pairing.classify(row, {"description": row.get("study_description")}, header)


@router.post("/compare/sets")
def create_set(body: dict = Body(...)):
    ref_uid = body.get("reference_series_uid")
    earlier = body.get("earlier_series_uids")
    if not isinstance(ref_uid, str) or not ref_uid:
        return _err("Pick a reference series")
    if (not isinstance(earlier, list) or not earlier
            or not all(isinstance(u, str) and u for u in earlier)):
        return _err("Pick at least one earlier series")
    if len(set(earlier)) != len(earlier) or ref_uid in earlier:
        return _err("The same series was picked twice")
    ref = _series_row(ref_uid)
    if not ref:
        return _err(f"Series not found: {ref_uid}")
    rows = []
    dates = {ref.get("study_date")}
    for uid in earlier:
        row = _series_row(uid)
        if not row:
            return _err(f"Series not found: {uid}")
        d = row.get("study_date")
        if not d or not ref.get("study_date") or d in dates:
            return _err("Each scan in a comparison needs a different date")
        dates.add(d)
        rows.append(row)
    rinfo = _classify(ref)
    derived = None
    manual = rinfo.kind is None
    for row in rows:
        minfo = _classify(row)
        if minfo.kind is None:
            manual = True
            continue
        if rinfo.kind is None:
            continue
        related = rinfo.kind in ("swi", "gre") and minfo.kind in ("swi", "gre")
        if bool(rinfo.contrast) != bool(minfo.contrast) or (
                rinfo.kind != minfo.kind and not related):
            return _err("These scans aren't the same type, so they can't be compared: "
                        f"{ref.get('description')} vs {row.get('description')}")
        if rinfo.kind != minfo.kind:
            derived = "related"
    if manual:
        derived = "manual"
    elif derived is None:
        derived = "related" if rinfo.kind in ("swi", "gre") else rinfo.kind
    kind = body.get("kind")
    if kind != derived:  # client value only counts when it agrees with what the scans are
        kind = derived
    region = body.get("region") or rinfo.region or "other"
    seq = body.get("seq") or ref.get("description") or ref_uid
    sid = store.create_set(region, ref_uid, earlier, kind, seq)
    return {"id": sid, "job": jobs.enqueue_compare(sid)}


@router.get("/compare/sets/{set_id}")
def get_set(set_id: int):
    s = store.get_set(set_id)
    if not s:
        return _err("comparison set not found", 404)
    for m in s["members"]:
        m["quality_state"] = store.quality_state(m)
    return s


@router.delete("/compare/sets/{set_id}")
def delete_set(set_id: int):
    if not store.get_set(set_id):
        return _err("comparison set not found", 404)
    store.delete_set(set_id)
    return {"ok": True}


@router.post("/compare/sets/{set_id}/members/{uid}/quality")
def set_quality(set_id: int, uid: str, body: dict = Body(...)):
    s = store.get_set(set_id)
    if not s:
        return _err("comparison set not found", 404)
    if uid not in [m["series_uid"] for m in s["members"]]:
        return _err("series is not part of this comparison")
    flag = body.get("flag")
    if flag not in ("good", "off", None):
        return _err("flag must be 'good', 'off' or null")
    store.update_member(set_id, uid, user_quality=flag)
    return {"ok": True}


def _bad_flag(*vals):
    return any(v not in (0, 1) for v in vals)


@router.get("/compare/sets/{set_id}/image")
def image(set_id: int, series: str, plane: str = "axial", i: int = 0, aligned: int = 1,
          normalized: int = 1, wc: float | None = None, ww: float | None = None,
          size: int | None = None, earlier: str | None = None):
    if _bad_flag(aligned, normalized):
        return _err("aligned and normalized must be 0 or 1")
    if size is not None:
        size = max(64, min(2048, size))
    return _png(render.side_png, set_id, series, plane, i, bool(aligned), bool(normalized),
                wc, ww, size, earlier_uid=earlier)


@router.get("/compare/sets/{set_id}/window")
def window(set_id: int, earlier: str, plane: str = "axial", i: int = 0, normalized: int = 1):
    if _bad_flag(normalized):
        return _err("normalized must be 0 or 1")
    def go():
        wc, ww = render.shared_window(set_id, earlier, plane, i, bool(normalized))
        return {"wc": float(wc), "ww": float(ww)}
    return _json(go)


@router.get("/compare/sets/{set_id}/diff")
def diff(set_id: int, earlier: str, plane: str = "axial", i: int = 0):
    return _png(render.diff_png, set_id, earlier, plane, i)


@router.get("/compare/sets/{set_id}/slice")
def slice_(set_id: int, earlier: str, plane: str = "axial", i: int = 0):
    return _json(render.slice_info, set_id, earlier, plane, i)


@router.post("/compare/sets/{set_id}/ai")
def ai_compare(set_id: int, body: dict = Body(...)):
    earlier = body.get("earlier")
    plane = body.get("plane", "axial")
    i = body.get("i", 0)
    if not isinstance(earlier, str) or not earlier:
        return _err("earlier is required")
    if not isinstance(plane, str) or isinstance(i, bool) or not isinstance(i, int):
        return _err("plane must be text and i an integer")
    try:
        text, fid = ai.compare_slice(set_id, earlier, plane, i)
    except ValueError as e:
        return _err(str(e), _status_for(str(e)))
    except ollama_client.VisionUnsupported as e:
        return _err(str(e), 400)
    except ollama_client.OllamaError as e:
        return _err(str(e), 503)
    return JSONResponse({"text": text, "finding_id": fid}, headers=_NO_STORE)
