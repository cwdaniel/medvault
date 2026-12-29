"""FastAPI router for /api/compare/*."""
import logging
import time

from fastapi import APIRouter, Body, Depends
from fastapi.responses import JSONResponse, Response

from .. import db, imaging, jobs, ollama_client
from ..measure import api as measure_api, store as measure_store
from ..profiles.guard import current_profile, found
from ..tags import store as tag_store
from ..views import api as views_api, store as views_store
from . import ai, pairing, render, report_pdf, store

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
def candidates(pid: int = Depends(current_profile)):
    out = pairing.propose(pid)
    existing = {}
    for s in store.list_sets(pid):  # newest first; keep the newest per key
        key = (s["reference_series_uid"], frozenset(m["series_uid"] for m in s["members"]))
        existing.setdefault(key, s["id"])
    for p in out:
        key = (p["reference_series_uid"], frozenset(p["earlier_series_uids"]))
        p["existing_set_id"] = existing.get(key)
    return out


@router.get("/compare/sets")
def list_sets(pid: int = Depends(current_profile)):
    return store.list_sets(pid)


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
        if str(d) > str(ref.get("study_date")):
            return _err("The newer scan has to be the most recent date in the comparison")
        dates.add(d)
        rows.append(row)
    rinfo = _classify(ref)
    rcontrast = rinfo.contrast or pairing.has_contrast(ref.get("description"))
    derived = None
    manual = rinfo.kind is None
    for row in rows:
        minfo = _classify(row)
        # pre-contrast is never paired with +C, even for a pairing the classifier can't name
        if rcontrast != (minfo.contrast or pairing.has_contrast(row.get("description"))):
            return _err("These scans aren't the same type, so they can't be compared: "
                        f"{ref.get('description')} vs {row.get('description')} "
                        "(one was taken with contrast and the other without)")
        if minfo.kind is None:
            manual = True
            continue
        if rinfo.kind is None:
            continue
        related = rinfo.kind in ("swi", "gre") and minfo.kind in ("swi", "gre")
        if rinfo.kind != minfo.kind and not related:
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
    seq = body.get("seq") or ref.get("description") or ref["dicom_uid"]
    try:
        sid = found(store.create_set(region, ref_uid, earlier, kind, seq))  # set and members start "queued"
    except ValueError as e:
        return _err(str(e))
    return {"id": sid, "job": found(jobs.enqueue_compare(sid))}


@router.get("/compare/sets/{set_id}")
def get_set(set_id: int):
    s = store.get_set(set_id)
    if not s:
        return _err("comparison set not found", 404)
    for m in s["members"]:
        m["quality_state"] = store.quality_state(m)
        m["quality_note"] = store.quality_note(m)
    return s


@router.delete("/compare/sets/{set_id}")
def delete_set(set_id: int):
    if not store.get_set(set_id):
        return _err("comparison set not found", 404)
    store.delete_set(set_id)
    return {"ok": True}


@router.post("/compare/sets/{set_id}/prepare")
def prepare_again(set_id: int):
    """Re-run preparation for an existing set (e.g. one made by an older MedVault)."""
    s = store.get_set(set_id)
    if not s:
        return _err("comparison set not found", 404)
    if s["status"] in store.BUSY:  # one preparation per set at a time
        return _err("This comparison is already being prepared", 409)
    store.mark_queued(set_id)
    return {"job": found(jobs.enqueue_compare(set_id))}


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
          size: int | None = None, earlier: str | None = None, markers: int = 1):
    if _bad_flag(aligned, normalized, markers):
        return _err("aligned, normalized and markers must be 0 or 1")
    if size is not None:
        size = max(64, min(2048, size))
    return _png(render.side_png, set_id, series, plane, i, bool(aligned), bool(normalized),
                wc, ww, size, earlier_uid=earlier, markers=bool(markers))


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


# ---- reports -----------------------------------------------------------------------------------

def _report_or_404(rid):
    r = store.get_report(rid)
    return r, (None if r else _err("report not found", 404))


@router.get("/reports")
def list_reports(pid: int = Depends(current_profile)):
    return JSONResponse(store.list_reports(pid), headers=_NO_STORE)


@router.post("/reports")
def create_report(body: dict = Body(...), pid: int = Depends(current_profile)):
    title = body.get("title")
    if not isinstance(title, str) or not title.strip():
        return _err("A report needs a title")
    return {"id": found(store.create_report(pid, title.strip()))}


def _live(item):
    """Measurement / view / capture items carry the current row (live-linked like tags), or the
    deleted text when it is gone."""
    kind = item.get("kind")
    if kind == "measurement":
        m = measure_store.get(item["measurement_id"]) if item.get("measurement_id") else None
        item["measurement"] = measure_api._out(m) if m else None
        if m:
            item["chain"] = measure_api.chain_entries(m["id"])
            item["chain_text"] = measure_api.chain_text(item["chain"])
        else:
            item["deleted_text"] = report_pdf.MEASUREMENT_DELETED
    elif kind == "view":
        v = views_store.get_view(item["view_id"]) if item.get("view_id") else None
        item["view"] = v
        if not v:
            item["deleted_text"] = report_pdf.VIEW_DELETED
    if kind in ("measurement", "view", "capture"):
        c = views_store.get_capture(item["capture_id"]) if item.get("capture_id") else None
        item["capture"] = views_api._capture_out(c) if c else None
        if item.get("capture_id") and not c:
            if kind == "capture":
                item["deleted_text"] = report_pdf.PICTURE_DELETED
            else:
                item["capture_deleted_text"] = report_pdf.PICTURE_DELETED
    return item


@router.get("/reports/{rid}")
def get_report(rid: int):
    r, bad = _report_or_404(rid)
    if bad:
        return bad
    r["items"] = [_live(i) for i in r["items"]]
    return JSONResponse(r, headers=_NO_STORE)


@router.put("/reports/{rid}")
def update_report(rid: int, body: dict = Body(...)):
    r, bad = _report_or_404(rid)
    if bad:
        return bad
    fields = {k: body[k] for k in ("title", "appointment") if k in body}
    if not all(v is None or isinstance(v, str) for v in fields.values()):
        return _err("title and appointment must be text")
    if "title" in fields and not (fields["title"] or "").strip():
        return _err("A report needs a title")
    store.update_report(rid, **fields)
    return {"ok": True}


@router.delete("/reports/{rid}")
def delete_report(rid: int):
    r, bad = _report_or_404(rid)
    if bad:
        return bad
    caps = [i.get("capture_id") for i in r["items"]]
    store.delete_report(rid)
    for cid in caps:
        _drop_unused_capture(cid)
    return {"ok": True}


def _drop_unused_capture(cid):
    """Delete picture cid (row and PNG) once no report item shows it: a replaced or removed
    picture can't be reached anywhere else, and the disk is nearly full."""
    if cid is None:
        return
    if db.one("SELECT id FROM report_items WHERE capture_id=? LIMIT 1", (cid,)):
        return
    views_store.delete_capture(cid)


# Report item kinds that link to a row: (id field, lookup, "not found" text).
LINKS = {
    "tag": ("tag_id", lambda i: tag_store.get_tag(i), "tag not found"),
    "measurement": ("measurement_id", lambda i: measure_store.get(i), "measurement not found"),
    "view": ("view_id", lambda i: views_store.get_view(i), "view not found"),
    "capture": ("capture_id", lambda i: views_store.get_capture(i), "picture not found"),
}
ITEM_KINDS = ("compare", *LINKS)
# the id fields each kind may carry (measurement and view items: an optional picture)
ALLOWED_IDS = {"compare": (), "tag": ("tag_id",), "measurement": ("measurement_id", "capture_id"),
               "view": ("view_id", "capture_id"), "capture": ("capture_id",)}
ID_OWNERS = {"tag_id": "tag", "measurement_id": "measurement", "view_id": "view",
             "capture_id": "measurement, view and capture"}


class _NotFound(Exception):
    """A linked row being set does not exist (404); str(e) says which."""


def _item_fields(body):
    f = {k: v for k, v in body.items() if k not in ("id", "report_id", "position")}
    bad = set(f) - store.ITEM_FIELDS
    if bad:
        raise ValueError(f"unknown field(s): {', '.join(sorted(bad))}")
    e = f.get("earlier_series_uids")
    if "earlier_series_uids" in f and not (isinstance(e, list) and all(isinstance(u, str) for u in e)):
        raise ValueError("earlier_series_uids must be a list of series uids")
    if f.get("mode") not in (None, "side", "overlay", "diff"):
        raise ValueError("mode must be side, overlay or diff")
    if f.get("kind") not in (None, *ITEM_KINDS):
        raise ValueError(f"kind must be one of {', '.join(ITEM_KINDS)}")
    for key in ID_OWNERS:
        v = f.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
            raise ValueError(f"{key} must be a {key[:-3]} id")
    return f


def _check_links(kind, merged, changed):
    """The item's id fields fit its kind (ValueError), and every id being set exists
    (_NotFound)."""
    for key, owner in ID_OWNERS.items():
        if merged.get(key) is not None and key not in ALLOWED_IDS[kind]:
            raise ValueError(f"{key} is only for {owner} items")
    if kind in LINKS and merged.get(LINKS[kind][0]) is None:
        raise ValueError(f"{LINKS[kind][0]} is required for a {kind} item")
    for key, get, missing in LINKS.values():
        if changed.get(key) is not None and not get(changed[key]):
            raise _NotFound(missing)
    if kind in ("measurement", "view") and merged.get("capture_id") is not None and (
            "capture_id" in changed or LINKS[kind][0] in changed):
        _check_picture_owner(kind, merged)


def _check_picture_owner(kind, merged):
    """A measurement or view item's picture shows that measurement or view: its capture links
    to it, or links to nothing and was taken on the same series (ValueError otherwise). Rows
    already gone are left to the deleted texts."""
    key, get, _ = LINKS[kind]
    c = views_store.get_capture(merged["capture_id"])
    owner = get(merged[key])
    if not c or not owner:
        return
    if c.get(key) == owner["id"]:
        return
    if (c.get("measurement_id") is None and c.get("view_id") is None
            and c.get("series_uid") == owner["series_uid"]):
        return
    raise ValueError(f"That picture is of a different {kind}")


@router.post("/reports/{rid}/items")
def add_item(rid: int, body: dict = Body(...)):
    r, bad = _report_or_404(rid)
    if bad:
        return bad
    try:
        f = _item_fields(body)
        kind = f.get("kind") or "compare"
        _check_links(kind, f, f)
        if kind in LINKS:
            key = LINKS[kind][0]
            for i in r["items"]:  # a tag / measurement / view / picture is listed once
                if i.get("kind") == kind and i.get(key) == f[key]:
                    return {"id": i["id"], "already": True}
            keep = ("note", "position", *ALLOWED_IDS[kind])
            return {"id": found(store.add_item(rid, kind=kind, **{k: f[k] for k in keep if k in f}))}
        if "set_id" not in f or "earlier_series_uids" not in f:
            raise ValueError("set_id and earlier_series_uids are required")
        return {"id": found(store.add_item(rid, **f))}
    except _NotFound as e:
        return _err(str(e), 404)
    except ValueError as e:
        return _err(str(e))


@router.post("/reports/{rid}/tags")
def add_open_questions(rid: int, body: dict = Body(default={})):
    """Add every tag with an open question (status open, question written) that the report does
    not already list, in the tags' global order. Optional study_uid limits it to one study."""
    r, bad = _report_or_404(rid)
    if bad:
        return bad
    study = body.get("study_uid") if isinstance(body, dict) else None
    if study is not None and not isinstance(study, str):
        return _err("study_uid must be text")
    have = {i.get("tag_id") for i in r["items"] if i.get("kind") == "tag"}
    added = []
    for t in tag_store.list_tags(r["profile_id"], study_uid=study, status="open"):
        if (t.get("question") or "").strip() and t["id"] not in have:
            added.append(found(store.add_item(rid, kind="tag", tag_id=t["id"])))
    return {"added": len(added), "ids": added}


def _item_row(rid, iid):
    return db.one("SELECT id FROM report_items WHERE id=? AND report_id=?", (iid, rid))


@router.put("/reports/{rid}/items/{iid}")
def update_item(rid: int, iid: int, body: dict = Body(...)):
    if not _item_row(rid, iid):
        return _err("report item not found", 404)
    try:
        f = _item_fields(body)
        row = db.one("SELECT * FROM report_items WHERE id=?", (iid,)) or {}
        merged = {**row, **f}
        _check_links(merged.get("kind") or "compare", merged, f)
        store.update_item(iid, **f)
    except _NotFound as e:
        return _err(str(e), 404)
    except ValueError as e:
        return _err(str(e))
    if "capture_id" in f and row.get("capture_id") != f["capture_id"]:
        _drop_unused_capture(row.get("capture_id"))
    return {"ok": True}


@router.delete("/reports/{rid}/items/{iid}")
def delete_item(rid: int, iid: int):
    if not _item_row(rid, iid):
        return _err("report item not found", 404)
    cid = (db.one("SELECT capture_id FROM report_items WHERE id=?", (iid,)) or {}).get("capture_id")
    store.delete_item(iid)
    _drop_unused_capture(cid)
    return {"ok": True}


@router.post("/reports/{rid}/order")
def order_items(rid: int, body: dict = Body(...)):
    r, bad = _report_or_404(rid)
    if bad:
        return bad
    ids = body.get("item_ids")
    if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool)
                                            for i in ids):
        return _err("item_ids must be a list of integers")
    store.reorder_items(rid, ids)
    return {"ok": True}


@router.get("/reports/{rid}/pdf")
def report_pdf_download(rid: int):
    r, bad = _report_or_404(rid)
    if bad:
        return bad
    try:
        data = report_pdf.build_pdf(rid)
    except Exception:
        log.exception("PDF build failed for report %s", rid)
        return _err("Could not build the PDF", 500)
    name = (f"MedVault comparison - {report_pdf.safe_filename(r['title'])} - "
            f"{time.strftime('%Y-%m-%d')}.pdf")
    return Response(data, media_type="application/pdf", headers={
        **_NO_STORE, "Content-Disposition": f'attachment; filename="{name}"'})
