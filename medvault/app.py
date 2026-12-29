"""MedVault web server: JSON API + the dashboard page."""
import json
import logging
from pathlib import Path

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import (analysis, config, db, folders, imaging, jobs, ollama_client, pains, synthseg, uploads, visits, volume3d,
               volume3d_api)
from .assistant import agent as assistant_agent, api as assistant_api
from .assistant.api import chat_refused
from .auth import home, keycloak, sessions
from .compare import api as compare_api
from .measure import api as measure_api
from .profiles import access, api as profiles_api, guard, move, store as profile_store
from .profiles.guard import current_profile
from .mychart import api as mychart_api
from .records import api as records_api
from .tags import api as tags_api
from .views import api as views_api

log = logging.getLogger("medvault.app")

# Every endpoint, also one added later, is behind guard.check. The list of endpoints isn't served.
app = FastAPI(title="MedVault", docs_url=None, redoc_url=None, openapi_url=None,
              dependencies=[Depends(guard.check)])
app.add_exception_handler(guard.NotFound, guard.not_found)


def _series_or_404(uid):
    s = db.one("SELECT * FROM series WHERE series_uid=?", (uid,))
    if not s:
        raise HTTPException(404, "series not found")
    return s


# The dashboard is the Next.js app in web/, built to web/out by `npm run build` (setup.bat
# does this). Until it's built, "/" only says how to build it.
WEB_OUT = Path(__file__).resolve().parent.parent / "web" / "out"
NOT_BUILT_HTML = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>MedVault</title>
<p>The dashboard isn't built yet. Install Node.js, then run build_ui.bat.</p>
</html>
"""


@app.get("/")
def index(request: Request):
    if config.LOGIN and not sessions.find(request.cookies.get(sessions.COOKIE), background=True):
        return RedirectResponse(f"{config.PUBLIC_URL}/login", 303)
    if home.on() and not home.knows_it(request):
        return RedirectResponse("/login", 303)
    if (WEB_OUT / "index.html").exists():
        return FileResponse(WEB_OUT / "index.html")
    return HTMLResponse(NOT_BUILT_HTML, status_code=503)


@app.get("/api/health")
def health():
    """Liveness for Docker's healthcheck: answers without touching the database or Ollama."""
    return {"ok": True}


@app.get("/api/status")
def status():
    return {
        "ollama": ollama_client.status(),
        "totalseg": analysis.totalseg_available(),
        "synthseg": synthseg.available(fresh=False),
        "data_dir": str(config.DATA_DIR),
        "auto_analyze": config.AUTO_ANALYZE,
    }


@app.get("/api/studies")
def studies(pid: int = Depends(current_profile)):
    out = db.rows("SELECT * FROM studies WHERE profile_id=? ORDER BY study_date DESC, imported_at DESC",
                  (pid,))
    for s in out:
        s["series_count"] = db.one("SELECT COUNT(*) n FROM series WHERE study_uid=? AND hidden=0",
                                   (s["study_uid"],))["n"]
        s["flags"] = db.one("SELECT COUNT(*) n FROM findings WHERE study_uid=? AND kind='vision' "
                            "AND title='flag'", (s["study_uid"],))["n"]
        s["analyzed"] = bool(db.one("SELECT 1 x FROM findings WHERE study_uid=? LIMIT 1", (s["study_uid"],)))
    return out


@app.get("/api/studies/{uid}")
def study(uid: str):
    s = db.one("SELECT * FROM studies WHERE study_uid=?", (uid,))
    if not s:
        raise HTTPException(404)
    series = db.rows("SELECT * FROM series WHERE study_uid=? ORDER BY hidden, series_number", (uid,))
    for se in series:
        se["flags"] = db.one("SELECT COUNT(*) n FROM findings WHERE series_uid=? AND kind='vision' "
                             "AND title='flag'", (se["series_uid"],))["n"]
        se["seg"] = bool(db.one("SELECT 1 x FROM findings WHERE series_uid=? AND kind='totalseg'",
                                (se["series_uid"],)))
    s["series"] = series
    s["tag_count"] = db.one("SELECT COUNT(*) n FROM tags WHERE study_uid=?", (uid,))["n"]
    s["summary"] = analysis.clean_repeats(s.get("summary"))
    background = analysis.patient_context(s["profile_id"], s, full=False)
    s["patient_line"] = background.split("\n")[0].replace("Patient: ", "")
    return s


@app.put("/api/studies/{uid}/details")
def study_details(uid: str, body: dict = Body(...)):
    if not db.one("SELECT 1 x FROM studies WHERE study_uid=?", (uid,)):
        raise HTTPException(404)
    db.execute("UPDATE studies SET reason=?, clinical_notes=? WHERE study_uid=?",
               ((body.get("reason") or "").strip(), (body.get("clinical_notes") or "").strip(), uid))
    return {"ok": True}


@app.get("/api/profile")
def get_profile(pid: int = Depends(current_profile)):
    p = profile_store.get_info(pid)
    # suggest what the discs say, for fields the user hasn't filled in
    s = db.one("SELECT patient_birth, patient_sex FROM studies WHERE profile_id=? AND "
               "(patient_birth IS NOT NULL OR patient_sex IS NOT NULL) LIMIT 1", (pid,)) or {}
    b = s.get("patient_birth") or ""
    p["from_disc"] = {"dob": f"{b[:4]}-{b[4:6]}-{b[6:8]}" if len(b) == 8 else "",
                      "sex": {"M": "male", "F": "female"}.get((s.get("patient_sex") or "").upper(), "")}
    p["data_dir"] = str(config.DATA_DIR)
    return p


@app.put("/api/profile")
def put_profile(body: dict = Body(...), pid: int = Depends(current_profile)):
    if not profile_store.set_info(pid, body):
        raise guard.NotFound()
    return {"ok": True}


@app.get("/api/chats")
def chats(pid: int = Depends(current_profile)):
    return db.rows("SELECT c.id AS conv_id, MAX(m.created_at) AS updated, "
                   "(SELECT content FROM chat_messages f WHERE f.conv_id=c.id AND f.role='user' "
                   " ORDER BY id LIMIT 1) AS first "
                   "FROM chats c JOIN chat_messages m ON m.conv_id=c.id WHERE c.profile_id=? "
                   "GROUP BY c.id ORDER BY updated DESC", (pid,))


@app.get("/api/chats/{conv_id}")
def chat_history(conv_id: int, pid: int = Depends(current_profile)):
    rows = db.rows("SELECT id, role, content, created_at, meta FROM chat_messages WHERE conv_id=? ORDER BY id", (conv_id,))
    for r in rows:  # the Assistant's steps, ops and cards on its replies; None on plain chat rows
        try:
            r["meta"] = json.loads(r["meta"]) if r.get("meta") else None
        except ValueError:
            r["meta"] = None
    return assistant_agent.backfill_cards(pid, rows)  # replies saved before cards existed get theirs now


@app.delete("/api/chats/{conv_id}")
def delete_chat(conv_id: int):
    db.delete_chat(conv_id)
    return {"ok": True}


@app.post("/api/chat")
def chat(body: dict = Body(...), pid: int = Depends(current_profile)):
    msg = (body.get("message") or "").strip()
    if not msg:
        raise HTTPException(400, "Type a question first")
    try:
        conv_id, text = analysis.chat_reply(pid, body.get("conv_id"), msg,
                                            body.get("include_records", True))
    except (analysis.ChatNotFound, analysis.ChatLocked) as e:
        return chat_refused(e)
    except Exception as e:
        return JSONResponse({"error": f"{e}"}, 500)
    return {"conv_id": conv_id, "reply": text}


@app.post("/api/studies/{uid}/move")
def move_study(uid: str, body: dict = Body(...)):
    """Give the scan to somebody else (the check has made sure both people may be opened)."""
    if type(body.get("profile_id")) is not int:
        raise HTTPException(400, "Choose who to move it to")
    if not move.move_study(uid, body["profile_id"]):
        raise HTTPException(400, "They already have this scan")
    return {"ok": True}


@app.delete("/api/studies/{uid}")
def delete_study(uid: str):
    move.delete_study(uid)
    return {"ok": True}


@app.get("/api/series/{uid}")
def series(uid: str):
    s = _series_or_404(uid)
    try:
        s["info"] = imaging.series_info(uid)
    except Exception as e:
        s["info"] = {"count": 0, "error": str(e)}
    s["default_preset"] = imaging.default_preset(s)
    try:
        s.update(volume3d.flags(s))  # header-only; the volume itself is built on first request
    except Exception:
        log.exception("3D availability check failed for %s", uid)
        s.update({"has_3d": False, "has_labels": False, "can_segment": False})
    s["segment_job"] = jobs.segment_pending(uid)  # queued/running MR structure mapping, or None
    try:  # brain detail (SynthSeg): done, or could be started now (service up + brain MR)
        s.update(synthseg.flags(s))
    except Exception:
        log.exception("brain detail availability check failed for %s", uid)
        s.update({"has_brain_detail": False, "can_brain_detail": False, "brain_detail_eligible": False})
    s["brain_detail_job"] = jobs.brain_detail_pending(uid)
    fs = db.rows("SELECT * FROM findings WHERE series_uid=? ORDER BY kind, image_index, created_at", (uid,))
    for f in fs:
        if f["kind"] in ("vision", "question"):
            f["content"] = analysis.clean_repeats(f["content"])  # also tidies notes saved before the fix
        if f["kind"] in ("totalseg", "synthseg"):
            try:
                f["content"] = json.loads(f["content"])
                if f["content"].get("overlay"):      # not for the images there are now
                    f["content"]["overlay"] = analysis.has_overlay(uid)
            except Exception:
                pass
    s["findings"] = fs
    return s


@app.post("/api/series/{uid}/hide")
def hide_series(uid: str):
    s = _series_or_404(uid)
    db.execute("UPDATE series SET hidden=? WHERE series_uid=?", (0 if s["hidden"] else 1, uid))
    return {"hidden": not s["hidden"]}


@app.get("/api/series/{uid}/image/{i}")
def image(uid: str, i: int, preset: str = "auto", size: int = 0,
          wc: float | None = None, ww: float | None = None):
    _series_or_404(uid)
    try:
        png = imaging.render(uid, i, preset=preset, max_size=size or None, wc=wc, ww=ww)
    except Exception as e:
        raise HTTPException(500, f"Couldn't render image: {e}")
    return Response(png, media_type="image/png", headers={"Cache-Control": "max-age=3600"})


@app.get("/api/series/{uid}/window/{i}")
def window(uid: str, i: int, preset: str = "auto"):
    w = imaging.window_for(uid, i, preset)
    return {"wc": w[0], "ww": w[1]} if w else {}


@app.get("/api/series/{uid}/thumb")
def thumb(uid: str):
    s = _series_or_404(uid)
    try:
        n = len(imaging.get_index(uid))
        jpg = imaging.render(uid, n // 2, preset=imaging.default_preset(s), max_size=256, fmt="JPEG")
    except Exception:
        raise HTTPException(500)
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/series/{uid}/overlay/{i}")
def overlay(uid: str, i: int):
    png = analysis.overlay_png(uid, i)
    if png is None:
        raise HTTPException(404)
    return Response(png, media_type="image/png", headers={"Cache-Control": "max-age=3600"})


@app.get("/api/series/{uid}/highlights/{i}")
def highlights(uid: str, i: int):
    return analysis.flagged_structure_boxes(uid, i)


@app.get("/api/series/{uid}/label")
def label(uid: str, i: int, x: int, y: int):
    return {"name": analysis.overlay_label_at(uid, i, x, y)}


def _server_owner(v: guard.Viewer = Depends(guard.viewer)):
    """In front of what reaches into the server's own folders, which belong to no person in particular."""
    if not access.is_server_owner(v):
        raise HTTPException(403, 'Only whoever runs this server can import from its folders. '
                                 'Use "Choose folder…" instead.')


@app.get("/api/folders", dependencies=[Depends(_server_owner)])
def list_folders(path: str = ""):
    """Browse this PC's folders for the Import dialog (empty path = drives)."""
    return folders.list_folder(path)


@app.post("/api/import", dependencies=[Depends(_server_owner)])
def do_import(body: dict = Body(...), pid: int = Depends(current_profile),
              v: guard.Viewer = Depends(guard.viewer)):
    path = body.get("path", "").strip().strip('"')
    if not path or not Path(path).exists():
        raise HTTPException(400, "That folder doesn't exist")
    return {"job": guard.found(jobs.enqueue_import(pid, path, body.get("label") or path,
                                                   body.get("auto_analyze"), viewer=v))}


@app.post("/api/imports/{job_id}/answer")
def answer_import(job_id: int, body: dict = Body(...)):
    """{answers: {"p1": a profile's number, or null to leave them out, ...}}, for everybody it asks about."""
    try:
        jobs.answer_import(job_id, body.get("answers"))
    except jobs.NotAsking:
        raise HTTPException(409, "This import isn't waiting for an answer")
    except ValueError:
        raise HTTPException(400, "Say for each of them whose scans they are, or leave them out")
    return {"ok": True}


@app.post("/api/analyze")
def do_analyze(body: dict = Body(...)):
    uid = body.get("study_uid")
    if not db.one("SELECT 1 x FROM studies WHERE study_uid=?", (uid,)):
        raise HTTPException(404)
    steps = body.get("steps") or list(jobs.DEFAULT_STEPS)
    if "totalseg_mr" in steps and any(jobs.segment_pending(u) for u in body.get("series_uids") or []):
        raise HTTPException(409, "Structure mapping is already queued or running for this series")
    return {"job": guard.found(jobs.enqueue_analysis(uid, body.get("series_uids"), steps))}


def _queued(jid, study_uid, busy):
    """The answer for a job there can be only one of."""
    if jid is None:
        if not db.study_exists(study_uid):     # deleted just now
            raise guard.NotFound()
        raise HTTPException(409, busy)
    return {"job": jid}


@app.post("/api/series/{uid}/segment")
def segment(uid: str):
    """Map structures (brain, spinal cord, vertebrae, ...) on one MR series with TotalSegmentator
    total_mr, for the 3D view's "show only" choices. Runs on the AI worker like any analysis."""
    s = _series_or_404(uid)
    reason = analysis.can_segment_mr(s)
    if reason == analysis.HIDDEN_REASON:
        raise HTTPException(400, reason)
    if reason:
        raise HTTPException(400, f"Can't map structures on this series: {reason}")
    return _queued(jobs.enqueue_segment(s["study_uid"], uid), s["study_uid"],
                   "Structure mapping is already queued or running for this series")


@app.post("/api/series/{uid}/brain-detail")
def brain_detail(uid: str):
    """Detailed brain map (lobes, ventricles, thalamus, hippocampus, ...) with FreeSurfer
    SynthSeg, run by the local Docker service, on the AI worker like any analysis."""
    s = _series_or_404(uid)
    reason = synthseg.why_not(s)
    if reason:
        raise HTTPException(400, f"Can't map brain detail on this series: {reason}")
    if not synthseg.available():
        raise HTTPException(503, synthseg.START_MSG)
    return _queued(jobs.enqueue_brain_detail(s["study_uid"], uid), s["study_uid"],
                   "Brain detail is already queued or running for this series")


@app.post("/api/ask")
def ask(body: dict = Body(...), pid: int = Depends(current_profile)):
    uid = body.get("series_uid")
    _series_or_404(uid)
    q = (body.get("question") or "").strip() or "What do you see on this image? Anything abnormal?"
    try:
        text = analysis.ask_image(uid, int(body.get("index", 0)), q, body.get("preset", "auto"),
                                  body.get("wc"), body.get("ww"), profile_id=pid)
    except db.ScanGone:
        raise guard.NotFound()
    except ollama_client.VisionUnsupported as e:
        return JSONResponse({"error": str(e)}, 400)
    except Exception as e:
        return JSONResponse({"error": f"{e}"}, 500)
    return {"answer": text}


@app.get("/api/jobs")
def job_list(limit: int = 15, pid: int = Depends(current_profile)):
    return jobs.recent(pid, limit)


app.include_router(compare_api.router)  # before the static mount, which catches everything
app.include_router(assistant_api.router)
app.include_router(volume3d_api.router)
app.include_router(tags_api.router)
app.include_router(measure_api.router)
app.include_router(views_api.router)
app.include_router(uploads.router)
app.include_router(visits.router)
app.include_router(pains.router)
app.include_router(records_api.router)
app.include_router(mychart_api.router)
app.include_router(profiles_api.router)
app.include_router(profiles_api.sharing)
app.include_router(keycloak.router)
app.include_router(home.router)


class Page(StaticFiles):
    """The built dashboard's files (JS/CSS under /_next, favicon...). They aren't behind the guard, so
    nothing under /api is ever answered from here."""

    def lookup_path(self, path):
        if [p.lower() for p in Path(path).parts[:1]] == ["api"]:
            return "", None
        return super().lookup_path(path)


# Mounted last so the API routes above always win.
if WEB_OUT.exists():
    app.mount("/", Page(directory=WEB_OUT, html=True), name="web")
