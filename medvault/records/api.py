"""Health records: add files or type something in, look at it, correct it.

  GET    /api/records                       everything, without the long texts, and the files
  POST   /api/records                       something typed in
  GET / PUT / DELETE /api/records/{id}
  POST   /api/records/{id}/questions        have the AI propose what to ask the doctor about a visit
  POST   /api/records/questions             ... or about some results, a doctor, or where it hurts
  GET / PUT / DELETE /api/records/journey   what the AI made of all of it: start, pause, the patient's own words; PUT .../asks ticks one off
  GET    /api/records/news                  what has changed in new results; POST .../seen takes some off the list
  GET / PUT /api/records/providers          who the doctors in them are; say which one it is
  POST   /api/records/providers/look-up     ask the public list of providers about them
  POST   /api/records/providers/public      ask public sources about one of them: payments, research, sanctions ...
  POST   /api/records/providers/pages       read their pages on hospitals' websites: of one (key), at an address (url), or of all
  GET    /api/records/providers/pages       how far that is for all of them
  POST   /api/records/files?name=           a file: a portal's ZIP or XML, a PDF, a photo, a text, a ZIP with scans
  GET / DELETE /api/records/files/{id}      the original; or it and everything that came from it
  POST   /api/records/files/{id}/read       have the AI read it again
  POST   /api/records/files/{id}/checked    somebody has compared it with the original"""
import hashlib
import logging
import re
import shutil
import time
import uuid
import zipfile
from datetime import date
from pathlib import Path, PurePosixPath

import requests
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.concurrency import run_in_threadpool

from .. import db, importer, jobs, ollama_client, pains, uploads
from ..compare.report_pdf import safe_filename
from ..profiles import store as profile_store
from ..profiles.guard import Viewer, current_profile, found, viewer
from . import ccda, ics, journey, pages, providers, public, questions, reader, scores, sites, store, together, watch

log = logging.getLogger("medvault.records")
router = APIRouter(prefix="/api/records")

MAX_TEXT = {"body": 200000}         # the others: 300
MAX_MEMBER = 200 * 1024 * 1024      # of one document in a ZIP
MEASURES = ("value", "unit", "range", "flag", "panel")
TYPES = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png", "txt": "text/plain; charset=utf-8",
         "xml": "text/plain; charset=utf-8", "ics": "text/plain; charset=utf-8", "gif": "image/gif"}
READS = {"xml": ccda.read, "ics": ics.read}


# ---- files ---------------------------------------------------------------------------------------

@router.post("/files")
async def add_file(request: Request, name: str = "", anyway: bool = False, pid: int = Depends(current_profile),
                   v: Viewer = Depends(viewer)):
    """anyway: it says it is about somebody else, and they said to add it all the same."""
    store.folder().mkdir(parents=True, exist_ok=True)
    part = store.folder() / f"{uuid.uuid4().hex}.part"
    try:
        with open(part, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        name = PurePosixPath(name.replace("\\", "/")).name[:200] or "Document"
        return await run_in_threadpool(_take, part, name, pid, v, anyway)
    finally:
        part.unlink(missing_ok=True)


def _sniff(head, name):
    """What a file is, by its first bytes: pdf, jpg, png, xml, txt, zip, scan or None."""
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        return "zip"
    if b"%PDF-" in head:
        return "pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith(b"\x89PNG\r\n"):
        return "png"
    if head[128:132] == b"DICM":
        return "scan"
    if head.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"BEGIN:VCALENDAR"):
        return "ics"
    if head.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
        return "xml"
    return "txt" if name.lower().endswith((".txt", ".md")) else None


def _take(part, name, pid, v, anyway):
    with open(part, "rb") as f:
        kind = _sniff(f.read(1024), name)
    if kind == "scan":
        raise HTTPException(400, "That's a scan. Use Import a folder of scans, or add the ZIP it came in.")
    if kind is None:
        raise HTTPException(400, "MedVault can't read this kind of file. Save it as a PDF, or take a photo of it.")
    if kind != "zip":
        return _store([(name, kind, part.read_bytes())], pid, anyway)
    try:
        with zipfile.ZipFile(part) as z:
            docs, scans = _look_through(z)
            if not docs and not scans:
                raise HTTPException(400, "There are no health records or scans in this ZIP")
            done = _store(docs, pid, anyway)
            if scans:
                done["scans"] = _import_scans(z, scans, name, pid, v)
            return done
    except zipfile.BadZipFile as e:
        raise HTTPException(400, "This ZIP is damaged. Download it again.") from e
    except RuntimeError as e:       # how zipfile says so
        raise HTTPException(400, "This ZIP has a password. Unpack it first, then add what's in it.") from e


def _look_through(z):
    """([(name, kind, content)], [scan images]) of a ZIP. The pictures in a portal's download are its logos."""
    docs, scans = [], []
    for m in z.infolist():
        name = PurePosixPath(m.filename.replace("\\", "/")).name
        if m.is_dir() or not name or name.startswith("._"):
            continue
        with z.open(m) as f:
            kind = _sniff(f.read(1024), name)
        if kind == "scan" or (kind is None and name.lower().endswith(".dcm")):
            scans.append(m)
        elif kind in ("pdf", "jpg", "png", "xml") and m.file_size <= MAX_MEMBER:
            docs.append((name, kind, z.read(m)))
    docs = [d for d in docs if d[1] != "xml" or b"ClinicalDocument" in d[2][:20000]]
    if scans or any(kind == "xml" for _, kind, _ in docs):
        docs = [d for d in docs if d[1] not in ("jpg", "png")]
    return docs, scans


def _import_scans(z, members, name, pid, v):
    """The images of a ZIP go the way of an uploaded folder. Returns the import's job."""
    bid = uploads.create(pid)["id"]
    folder = uploads.incoming() / bid
    try:
        for n, m in enumerate(members):         # not by their own names, which could lead anywhere
            with z.open(m) as src, open(folder / f"{n:06d}.dcm", "wb") as out:
                shutil.copyfileobj(src, out)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        uploads.forget(bid)
        raise
    (folder / uploads.QUEUED).touch()
    return found(jobs.enqueue_import(pid, folder, name, None, cleanup=True, viewer=v))


def _store(files, pid, anyway):
    """{records, reading, known}: records found, documents the AI is going to read, files that were there already."""
    done = {"records": 0, "reading": 0, "known": 0}
    read = []
    for name, kind, content in files:
        try:
            read.append((name, kind, content, READS[kind](content) if kind in READS else None))
        except ccda.NotASummary as e:
            if len(files) == 1:
                raise HTTPException(400, "There's no appointment in this file" if kind == "ics" else "This isn't a health summary MedVault can read") from e
            log.warning("a summary couldn't be read: %s", e.__cause__ or "not one")
    if not anyway:
        _is_theirs([doc for *_, doc in read if doc], pid)
    for name, kind, content, doc in read:
        sha = hashlib.sha256(content).hexdigest()
        if doc:
            def keep(c, fid, doc=doc):
                old = store.outdated(c, pid, doc["plans"])
                for r in doc["records"]:
                    if old and r["data"].get("planned"):
                        continue
                    # only of these lists a newer one replaces an older one
                    store.add(c, pid, r, fid, asof=doc["date"] if r["kind"] in store.INFO else "")
                store.settle(c, pid, None if old else doc["plans"])
                for name, more in doc["providers"].items():
                    providers.keep(c, pid, name, **more)
            title = " · ".join(x for x in (doc["title"], doc["date"]) if x)
            fid = store.add_file(pid, title, kind, sha, content, text=doc["text"], then=keep)
            done["records"] += len(doc["records"]) if fid else 0
        else:
            fid = store.add_file(pid, name, kind, sha, content, status="waiting")
            if fid:
                reader.enqueue(fid)
                done["reading"] += 1
        found(fid)
        done["known"] += not fid
    births = {doc["birth"] for *_, doc in read if doc and len(doc["birth"]) == 10}
    if len(births) == 1:
        profile_store.fill_in_birth_date(pid, births.pop())
    watch.wake()
    return done


def _is_theirs(docs, pid):
    """A summary says who it is about. Ask before somebody's records go to another person of the family."""
    for doc in docs:
        question = profile_store.somebody_else(pid, doc["name"], doc["birth"])
        if question:
            raise HTTPException(409, question)


@router.get("/files/{file_id}")
def original(file_id: int):
    f = found(db.one("SELECT id, name, kind, text FROM record_files WHERE id=?", (file_id,)))
    name = safe_filename(Path(f["name"]).stem)
    how = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
           "Content-Disposition": f'{"inline" if f["kind"] in TYPES else "attachment"}; filename="{name}.{"txt" if f["kind"] == "xml" else f["kind"]}"'}
    if f["kind"] == "xml":      # what it says, rather than its code
        return Response(f["text"], media_type=TYPES["xml"], headers=how)
    if not store.path_of(f).is_file():
        found(None)
    return FileResponse(store.path_of(f), media_type=TYPES.get(f["kind"], "application/octet-stream"), headers=how)


@router.delete("/files/{file_id}")
def delete_file(file_id: int):
    store.delete_file(file_id)
    return {"ok": True}


@router.post("/files/{file_id}/read")
def read_again(file_id: int):
    f = found(db.one("SELECT kind, status FROM record_files WHERE id=?", (file_id,)))
    if f["kind"] not in ("pdf", "jpg", "png", "gif", "txt") or f["status"] in ("waiting", "reading"):
        raise HTTPException(409, "There's nothing to read again")
    reader.enqueue(file_id)
    return {"ok": True}


@router.post("/files/{file_id}/checked")
def checked(file_id: int):
    db.execute("UPDATE records SET by_ai=0, updated_at=? WHERE file_id=?", (time.time(), file_id))
    return {"ok": True}


# ---- records -------------------------------------------------------------------------------------

@router.get("")
def list_records(pid: int = Depends(current_profile)):
    rows, files = store.connected(store.listed(pid)), store.attached(pid)
    points = scores.pointers(rows)
    for r in rows:
        r["attached"] = files.get(r["id"], 0)
        r["points_to"], r["score"] = points.get(r["id"]), scores.meaning(r)
    tests, measures = together.tests(pid, rows)
    return {"records": rows, "files": store.files(pid), "measures": measures, "tests": [
        {**t, **{k: [p["id"] for p in t[k]] for k in ("points", "plot")}} for t in tests],
        "not_in_info": store.not_in_info(rows, profile_store.get_info(pid))}


def _texts(body):
    out = {}
    for k in store.TEXTS:
        if k in body:
            v = "" if body[k] is None else body[k]
            if not isinstance(v, str):
                raise HTTPException(400, f"{k} must be text")
            if len(v) > MAX_TEXT.get(k, 300):
                raise HTTPException(400, "That's too long")
            out[k] = v.strip()
    if out.get("date") and not store.is_day(out["date"]):
        raise HTTPException(400, "The date must be like 2026-01-31")
    if "title" in out and not out["title"]:
        raise HTTPException(400, "Give it a name")
    return out


def _measures(body):
    """The value of a result that is in the request, or None."""
    data = body.get("data")
    if data is None:
        return None
    if not isinstance(data, dict) or not all(isinstance(data.get(k, ""), str) for k in MEASURES):
        raise HTTPException(400, "data must be the parts of a result")
    return {k: data[k].strip()[:300] for k in MEASURES if k in data}


@router.post("")
def create(body: dict = Body(...), pid: int = Depends(current_profile)):
    kind, texts = body.get("kind"), {**dict.fromkeys(store.TEXTS, ""), **_texts(body)}
    if kind not in store.KINDS:
        raise HTTPException(400, "Say what kind of record it is")
    if not texts["title"]:
        raise HTTPException(400, "Give it a name")
    data, now = _measures(body) or {}, time.time()
    if kind == "visit" and texts["date"] > date.today().isoformat():
        data["planned"] = True
    rid = found(db.insert_for_profile("records", {
        **texts, "profile_id": pid, "kind": kind, "data": "{}", "by_ai": 0, "edited": 1, "asof": "",
        "key": f"typed|{uuid.uuid4().hex}", "created_at": now, "updated_at": now}))
    store.change(rid, {}, data)
    watch.wake()
    return found(store.get(rid))


@router.get("/news")
def news(pid: int = Depends(current_profile)):
    return watch.news(pid)


@router.post("/news/seen")
def news_seen(body: dict = Body(...), pid: int = Depends(current_profile)):
    ids = body.get("record_ids")
    if not isinstance(ids, list) or not all(type(i) is int for i in ids):
        raise HTTPException(400, "Say which ones")
    watch.seen(pid, ids)
    return {"ok": True}


def _propose(pid, **about):
    try:
        return questions.propose(pid, **about)
    except ollama_client.OllamaError as e:
        raise HTTPException(503, str(e)) from e


@router.post("/questions")
def questions_about(body: dict = Body(...), pid: int = Depends(current_profile)):
    """About these results, about what there is from one doctor, or about where it hurts: {record_ids}, {doctor} or {pains: true}."""
    if body.get("pains") is True:
        hurts = pains.current(pid)
        if not hurts:
            raise HTTPException(400, "Mark where it hurts first")
        return {"list": _propose(pid, ids=questions.of_pains(pid, hurts), hurts=hurts)}
    ids, doctor = body.get("record_ids"), body.get("doctor")
    if isinstance(doctor, str) and ids is None:
        ids = questions.of_doctor(pid, doctor)
        if not ids:
            raise HTTPException(400, "There is nothing from this doctor in the records yet")
    if not isinstance(ids, list) or not 0 < len(ids) <= 40 or not all(type(i) is int for i in ids):
        raise HTTPException(400, "Pick up to 40 results")
    return {"list": _propose(pid, ids=ids)}


@router.post("/{record_id}/questions")
def questions_of_visit(record_id: int, pid: int = Depends(current_profile)):
    r = found(store.get(record_id))
    if r["kind"] != "visit":
        raise HTTPException(400, "That isn't a visit")
    return questions.keep(record_id, _propose(pid, visit=record_id))


@router.get("/providers")
def list_providers(pid: int = Depends(current_profile)):
    return [{**p, "pages": None, "profile": pages.combined(p.get("pages") or [])} for p in providers.listed(pid)]


@router.get("/providers/pages")
def pages_progress(pid: int = Depends(current_profile)):
    at = pages.progress(pid)
    return {"running": bool(at), **(at or {"done": 0, "of": 0})}


@router.post("/providers/pages")
def get_pages(body: dict = Body(...), pid: int = Depends(current_profile)):
    key, url, drop = (body.get(k) or "" for k in ("key", "url", "drop"))
    if not key:
        pages.everybody(pid)
        return {"found": 0}
    if not isinstance(url, str) or not isinstance(drop, str):
        raise HTTPException(400, "url must be an address")
    p = found(next((p for p in providers.listed(pid) if p["key"] == key), None))
    try:
        some = [] if drop else pages.find(p, url.strip(), places=sites.of(pid))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except requests.RequestException as e:
        raise HTTPException(502, "That page can't be read right now") from e
    return {"found": len(some), "npi": providers.keep_pages(pid, p, some, drop) if some or drop else p.get("npi") or ""}


def _shown(s):
    return {"name": s["name"], "url": s["url"], "count": s["how"].get("count", 0), "search": not s["how"].get("lists")}


@router.get("/providers/sites")
def list_sites(pid: int = Depends(current_profile)):
    return {"sites": [_shown(s) for s in sites.of(pid)], "suggested": sites.suggested(pid)}


@router.post("/providers/sites")
def add_site(body: dict = Body(...), pid: int = Depends(current_profile)):
    """A hospital's website by its address: MedVault finds out where its doctors are."""
    url, name = body.get("url"), body.get("name") or ""
    if not isinstance(url, str) or not isinstance(name, str) or not 0 < len(url.strip()) <= 1000:
        raise HTTPException(400, "Write the address of the hospital's website, such as www.hospital.org")
    try:
        site = sites.add(pid, url, name)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except requests.RequestException as e:
        raise HTTPException(502, "That website can't be read right now") from e
    return {**_shown(site), "yours": pages.there(pid, site)}


@router.delete("/providers/sites")
def remove_site(url: str = "", pid: int = Depends(current_profile)):
    sites.remove(pid, url)
    return {"ok": True}


@router.post("/providers/look-up")
def look_up_providers(body: dict = Body(...), pid: int = Depends(current_profile)):
    states = body.get("states")
    if not isinstance(states, list) or len(states) > 6 or not all(isinstance(s, str) and re.fullmatch("[A-Z]{2}", s) for s in states):
        raise HTTPException(400, "Pick up to six states")
    key, name = body.get("key") or "", body.get("name") or ""
    if not isinstance(key, str) or not isinstance(name, str) or name and not providers.person(name[:200]):
        raise HTTPException(400, "Write their first and last name")
    done = providers.look_up(pid, list(dict.fromkeys(states)), key, name[:200])
    if done["failed"] and done["failed"] == sum(done.values()):
        raise HTTPException(502, "The public list of providers can't be reached right now. Try again in a moment.")
    return done


@router.post("/providers/public")
def look_at_provider(body: dict = Body(...), pid: int = Depends(current_profile)):
    p = found(next((p for p in providers.listed(pid) if p["key"] == body.get("key")), None))
    if not p.get("npi"):
        raise HTTPException(400, "Look them up first, so that it's clear who they are")
    said = public.about(p)
    if len(said["silent"]) == len(public.SOURCES):
        raise HTTPException(502, "None of the public sources can be reached right now. Try again in a moment.")
    providers.note(pid, p, said)
    return said


@router.put("/providers")
def pick_provider(body: dict = Body(...), pid: int = Depends(current_profile)):
    key, npi = body.get("key"), body.get("npi")
    if not isinstance(key, str) or not isinstance(npi, str) or not re.fullmatch(r"([0-9]{10})?", npi):
        raise HTTPException(400, "An NPI has 10 digits")
    try:
        if not providers.pick(pid, key, npi):
            raise HTTPException(404, "The public list has nobody with that NPI")
    except requests.RequestException as e:
        raise HTTPException(502, "The public list of providers can't be reached right now. Try again in a moment.") from e
    return {"ok": True}


@router.get("/journey")
def the_journey(pid: int = Depends(current_profile)):
    return journey.page(pid)


@router.put("/journey")
def start_journey(body: dict = Body(...), pid: int = Depends(current_profile)):
    own, paused = body.get("own"), body.get("paused")
    if own is not None and (not isinstance(own, str) or len(own) > 4000) or paused is not None and not isinstance(paused, bool):
        raise HTTPException(400, "own must be a text of up to 4000 characters, and paused true or false")
    journey.begin(pid, own if own is None else own.strip(), paused)
    return journey.page(pid)


@router.delete("/journey")
def forget_journey(pid: int = Depends(current_profile)):
    journey.forget(pid)
    return {"ok": True}


@router.put("/journey/asks")
def mark_ask(body: dict = Body(...), pid: int = Depends(current_profile)):
    record, ask = body.get("record"), body.get("ask")
    if not isinstance(record, int) or not re.fullmatch(r"[0-9a-f]{8}", str(ask)) or body.get("mark") not in journey.MARKS:
        raise HTTPException(400, "record and ask must be from the list, and mark done, no or empty")
    journey.mark(pid, f"{record}:{ask}", body["mark"])
    return journey.page(pid)


@router.get("/{record_id}")
def get(record_id: int):
    return found(store.get(record_id))


@router.put("/{record_id}")
def save(record_id: int, body: dict = Body(...)):
    if not store.change(record_id, _texts(body), _measures(body)):
        found(None)
    watch.wake()
    return found(store.get(record_id))


@router.delete("/{record_id}")
def delete(record_id: int):
    store.delete(record_id)
    return {"ok": True}
