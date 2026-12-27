"""Folder upload from the browser: the Import dialog's "Choose folder…" sends a picked folder
(a CD drive, a USB stick, any folder) one file at a time, then asks for it to be imported.

Files are staged under DATA_DIR/incoming/<batch id>/ keeping their relative paths, then handed
to the normal import job, which copies them into the library and deletes the staging folder. If it has
to ask whose scans these are, the folder stays until somebody has answered.
This is how scans get in when MedVault runs in Docker (it can't see the PC's drives), and it
works the same with start.bat.

Routes:
  GET    /api/uploads/rules           which files the browser should skip (the importer's rules)
  POST   /api/uploads                 -> {id}: a new, empty batch
  PUT    /api/uploads/{id}/files?path=<relative path>   body = the file's bytes
  POST   /api/uploads/{id}/import     {label, auto_analyze} -> {job}
  DELETE /api/uploads/{id}            cancel: remove the batch
"""
import logging
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from . import config, db, importer, jobs, removal
from .profiles.guard import NotFound, Viewer, current_profile, found, viewer

log = logging.getLogger("medvault.uploads")
router = APIRouter()

_ID = re.compile(r"^[0-9a-f]{32}$")
QUEUED = ".queued"   # marker: the batch now belongs to an import job


def incoming():
    return config.DATA_DIR / "incoming"


def _batch(bid):
    if not _ID.match(bid or ""):
        raise HTTPException(404, "No such upload")
    d = incoming() / bid
    if not d.is_dir():
        raise HTTPException(404, "No such upload")
    return d


def _queued(d):
    return (d / QUEUED).exists()


def _target(d, rel):
    """The file path for `rel` inside batch folder d, or 400 when it isn't a plain relative path."""
    parts = (rel or "").split("/")
    if (not rel or "\\" in rel or ":" in rel or rel.startswith("/")
            or any(p in ("", ".", "..") for p in parts) or rel == QUEUED):
        raise HTTPException(400, "Bad file path")
    t = (d / Path(*parts)).resolve()
    if d.resolve() not in t.parents:
        raise HTTPException(400, "Bad file path")
    return t


def _mark_active(d):
    """Note activity on batch d (keeps clean_stale away from a slow upload). Never creates it:
    a write that races a cancel must not leave a stray file behind."""
    try:
        os.utime(d)
    except OSError:
        pass


def clean_stale(max_age_s=86400):
    """Remove batches whose import is over (a restart ended it), those nobody has touched for
    max_age_s (an upload abandoned mid-way, a cancel that couldn't delete files still open) and any
    stray file. Not one whose import is still to come or going on: somebody can take days to answer it.
    Runs at startup and whenever a new upload starts. Returns how many were removed."""
    root, n = incoming(), 0
    cutoff = time.time() - max_age_s
    going_on = {r["id"]: r["going_on"] for r in db.rows(
        "SELECT b.id, j.status IN ('queued','running','asking') AS going_on "
        "FROM upload_batches b JOIN jobs j ON b.job_id = j.id")}
    for d in root.iterdir() if root.is_dir() else ():
        try:
            if not d.is_dir():
                d.unlink()
                n += 1
            elif not going_on.get(d.name, d.stat().st_mtime >= cutoff):
                shutil.rmtree(d, ignore_errors=True)
                forget(d.name)
                n += 1
        except OSError:
            continue
    for r in db.rows("SELECT id FROM upload_batches"):
        if not (root / r["id"]).is_dir():      # its folder went, but not the row (a crash)
            forget(r["id"])
    if n:
        log.info("removed %d stale upload batches", n)
    return n


def forget(bid):
    """The batch is over: nothing can be added to it or imported from it any more."""
    db.execute("DELETE FROM upload_batches WHERE id=?", (bid,))


@router.get("/api/uploads/rules")
def rules():
    return {"skip_ext": sorted(importer.SKIP_EXT), "skip_names": sorted(importer.SKIP_NAMES),
            "skip_dirs": sorted(importer.SKIP_DIRS), "min_bytes": importer.MIN_BYTES}


@router.post("/api/uploads")
def create(pid: int = Depends(current_profile)):
    clean_stale()
    bid = uuid.uuid4().hex
    (incoming() / bid).mkdir(parents=True)     # before its row: clean_stale drops rows without a folder
    row = {"id": bid, "profile_id": pid, "created_at": time.time()}
    if db.insert_for_profile("upload_batches", row) is None:
        (incoming() / bid).rmdir()             # the person was deleted just now
        raise NotFound()
    return {"id": bid}


def _is_over(bid, d):
    """The upload was cancelled, or its person deleted, while a file of it was still arriving. That
    file goes too, with the folder that was made again for it."""
    if db.one("SELECT 1 x FROM upload_batches WHERE id=?", (bid,)):
        return False
    with removal.delete() as (_, files):
        files.append(d)
    return True


@router.put("/api/uploads/{bid}/files")
async def put_file(bid: str, request: Request, path: str = ""):
    d = _batch(bid)
    if _queued(d):
        raise HTTPException(409, "This upload is already being imported")
    t = _target(d, path)
    n, failed = 0, None
    try:
        t.parent.mkdir(parents=True, exist_ok=True)
        with open(t, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
                n += len(chunk)
    except Exception as e:
        failed = e
    if await run_in_threadpool(_is_over, bid, d):
        raise NotFound()
    if failed:
        raise failed
    _mark_active(d)
    return {"ok": True, "bytes": n}


@router.post("/api/uploads/{bid}/import")
def start_import(bid: str, body: dict = Body(default={}), pid: int = Depends(current_profile),
                 v: Viewer = Depends(viewer)):
    d = _batch(bid)
    if _queued(d):
        raise HTTPException(409, "This upload is already being imported")
    if not any(p.is_file() for p in d.rglob("*")):
        raise HTTPException(400, "Nothing was uploaded")
    (d / QUEUED).touch()
    job = jobs.enqueue_import(pid, d, body.get("label") or "Uploaded folder", body.get("auto_analyze"),
                              cleanup=True, viewer=v)
    return {"job": found(job)}


@router.delete("/api/uploads/{bid}")
def cancel(bid: str):
    d = _batch(bid)
    if _queued(d):
        raise HTTPException(409, "This upload is already being imported")
    shutil.rmtree(d, ignore_errors=True)
    forget(bid)
    return {"ok": True}
