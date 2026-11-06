"""FastAPI router for /api/compare/*."""
from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse, Response

from .. import db, imaging, jobs
from . import pairing, render, store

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


def _set_or_404(set_id):
    s = store.get_set(set_id)
    if not s:
        raise HTTPException(404, "comparison set not found")
    return s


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


@router.post("/compare/sets")
def create_set(body: dict = Body(...)):
    ref_uid = body.get("reference_series_uid")
    earlier = body.get("earlier_series_uids") or []
    if not ref_uid or not earlier:
        raise HTTPException(400, "Pick a reference series and at least one earlier series")
    if len(set(earlier)) != len(earlier):
        raise HTTPException(400, "The same series was picked twice")
    ref = _series_row(ref_uid)
    if not ref:
        raise HTTPException(400, f"Series not found: {ref_uid}")
    dates = {ref.get("study_date")}
    for uid in earlier:
        row = _series_row(uid)
        if not row:
            raise HTTPException(400, f"Series not found: {uid}")
        d = row.get("study_date")
        if not d or not ref.get("study_date") or d in dates:
            raise HTTPException(400, "Each scan in a comparison needs a different date")
        dates.add(d)
    region, seq, kind = body.get("region"), body.get("seq"), body.get("kind")
    if not (region and seq and kind):
        try:
            header = imaging.get_index(ref_uid).first
        except Exception:
            header = None
        info = pairing.classify(ref, {"description": ref.get("study_description")}, header)
        derived = "related" if info.kind in ("swi", "gre") else info.kind
        region = region or info.region or "other"
        seq = seq or ref.get("description") or ref_uid
        kind = kind or derived or "same"
    sid = store.create_set(region, ref_uid, earlier, kind, seq)
    return {"id": sid, "job": jobs.enqueue_compare(sid)}


@router.get("/compare/sets/{set_id}")
def get_set(set_id: int):
    s = _set_or_404(set_id)
    for m in s["members"]:
        m["quality_state"] = store.quality_state(m)
    return s


@router.delete("/compare/sets/{set_id}")
def delete_set(set_id: int):
    _set_or_404(set_id)
    store.delete_set(set_id)
    return {"ok": True}


@router.post("/compare/sets/{set_id}/members/{uid}/quality")
def set_quality(set_id: int, uid: str, body: dict = Body(...)):
    s = _set_or_404(set_id)
    if uid not in [m["series_uid"] for m in s["members"]]:
        raise HTTPException(404, "series is not part of this comparison")
    flag = body.get("flag")
    if flag not in ("good", "off", None):
        raise HTTPException(400, "flag must be 'good', 'off' or null")
    store.update_member(set_id, uid, user_quality=flag)
    return {"ok": True}


@router.get("/compare/sets/{set_id}/image")
def image(set_id: int, series: str, plane: str = "axial", i: int = 0, aligned: int = 1,
          normalized: int = 1, wc: float | None = None, ww: float | None = None,
          size: int | None = None, earlier: str | None = None):
    return _png(render.side_png, set_id, series, plane, i, bool(aligned), bool(normalized),
                wc, ww, size, earlier_uid=earlier)


@router.get("/compare/sets/{set_id}/window")
def window(set_id: int, earlier: str, plane: str = "axial", i: int = 0, normalized: int = 1):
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
