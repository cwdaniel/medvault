"""PDFs, photos and notes: the local AI finds the visits, results and letters in them.

It runs in the background, one document at a time and a few pages at a time. What it finds is marked as read by
the AI until somebody has compared it with the original, and a result whose number isn't in the text it was read
from is left out."""
import io
import json
import logging
import queue
import re
import threading

import pypdfium2
from PIL import Image, ImageOps

from .. import db, ollama_client
from . import store, watch

log = logging.getLogger("medvault.records")

PART = 7000             # characters read at once
MAX_SIDE = 1600         # of a page that is looked at as a picture
FEW = 40                # a PDF page with fewer characters than this is a scan of paper

SYSTEM = (
    "You sort a patient's medical paperwork. You are given a piece of a document and list what is in it.\n"
    "Rules:\n"
    "- Use only what the text says. Never add, guess, convert, round or correct anything.\n"
    "- Copy test names, values, units and reference ranges exactly as they are printed.\n"
    "- Dates as YYYY-MM-DD. Leave a date, doctor or place empty if the text doesn't say it. Never use a date of "
    "birth or the date of printing as the date of a visit or test."
)
ASK = (
    "List:\n"
    "- items: each visit, test report (imaging, pathology, heart test ...), procedure, vaccine or letter in this "
    "text, once. title: what it is, in a few words. summary: what was found, said, decided and planned, in short "
    "plain sentences, with every medicine and dose that is mentioned. Don't list single lab values here.\n"
    "- results: every lab result or measurement with a value. panel: the group it is printed under. flag: only if "
    "the text itself marks it (H, L, *, high, low, abnormal). date: when the sample was taken.\n"
    "Leave a list empty if there is nothing for it."
)
_S = {"type": "string"}


def _list_of(**fields):
    return {"type": "array", "items": {"type": "object", "required": list(fields), "properties": fields}}


SCHEMA = {"type": "object", "required": ["items", "results"], "properties": {
    "items": _list_of(kind={"type": "string", "enum": ["visit", "test", "procedure", "vaccine", "letter"]}, title=_S,
                      date=_S, doctor=_S, place=_S, summary=_S),
    "results": _list_of(name=_S, value=_S, unit=_S, range=_S,
                        flag={"type": "string", "enum": ["", "high", "low", "abnormal"]}, date=_S, panel=_S)}}
TRANSCRIBE = ("Copy all the text on this page of a medical document, line by line, exactly as it is printed. Write the "
              "cells of a table row on one line, separated by ' | '. Write [unreadable] where you can't read it. Only the text, "
              "nothing else.")

_q = queue.Queue()


class _Gone(Exception):
    """The document was deleted while it was being read."""


def start():
    """At the start of the app: the worker, and what it hadn't finished when the app was closed."""
    for part in store.folder().glob("*.part"):      # an upload that was cut off
        part.unlink(missing_ok=True)
    for f in db.rows("SELECT id FROM record_files WHERE status IN ('waiting', 'reading') ORDER BY id"):
        enqueue(f["id"])
    threading.Thread(target=_worker, daemon=True, name="records-worker").start()


def enqueue(file_id):
    f = db.one("SELECT name, profile_id FROM record_files WHERE id=?", (file_id,))
    if f:
        db.execute("UPDATE record_files SET status='waiting', message='' WHERE id=?", (file_id,))
        _q.put((file_id, db.new_job("records", f["name"], "Waiting for the AI", profile_id=f["profile_id"])))


def _worker():
    while True:
        read_file(*_q.get())


def read_file(file_id, jid):
    """One document (the worker's loop body); never raises."""
    def tell(message, progress=None, status="reading"):
        if not db.one("SELECT 1 x FROM record_files WHERE id=?", (file_id,)):
            raise _Gone()
        db.execute("UPDATE record_files SET status=?, message=? WHERE id=?", (status, message, file_id))
        db.update_job(jid, "running" if status == "reading" else status, message, progress)
    try:
        f = db.one("SELECT * FROM record_files WHERE id=?", (file_id,))
        if not f:
            raise _Gone()
        tell("Opening the document", 0)
        pages = _pages(f, tell)
        text = "\n\n".join(pages)
        db.execute("UPDATE record_files SET text=? WHERE id=?", (text, file_id))
        if f["record_id"]:      # a hospital's file, whose record is here already: only its words were missing
            tell("Read by the AI", 1, "done")
            return
        parts = split(pages)
        found, unread = [], []
        for n, (first, last, part) in enumerate(parts):
            where = f"page {first}" if first == last else f"pages {first}-{last}"
            tell(f"Reading {where} of {len(pages)}", 0.3 + 0.7 * n / len(parts))
            try:
                found += records_in(part, first, last)
            except ValueError as e:
                log.warning("the AI's list for %s of document %s couldn't be read: %s", where, file_id, e)
                unread.append(where)
        if not found and not unread:
            found = [_record("document", f["name"], body=text[:20000])]
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute("SELECT 1 FROM record_files WHERE id=?", (file_id,)).fetchone():
                raise _Gone()
            c.execute("DELETE FROM records WHERE file_id=? AND edited=0", (file_id,))     # of an earlier try
            for r in found:
                store.add(c, f["profile_id"], r, file_id, by_ai=True)
        watch.wake()
        if unread:
            tell(f"Couldn't read {', '.join(unread)}. Look at the original.", 1, "error")
        else:
            tell("Read by the AI", 1, "done")
    except _Gone:
        db.update_job(jid, "error", "The document was deleted", 1)
    except Exception as e:
        log.exception("couldn't read document %s", file_id)
        why = str(e) if isinstance(e, (ollama_client.OllamaError, ollama_client.VisionUnsupported)) else f"Couldn't read it: {e}"
        db.execute("UPDATE record_files SET status='error', message=? WHERE id=?", (why, file_id))
        db.update_job(jid, "error", why, 1)


# ---- its text ------------------------------------------------------------------------------------

def _pages(f, tell):
    """The text of each page. A page that is a picture is copied out by the picture model."""
    path = store.path_of(f)
    if f["kind"] == "txt":
        return [path.read_text("utf-8", errors="replace")]
    if f["kind"] != "pdf":
        with Image.open(path) as img:
            tell("Reading the picture", 0.05)
            return [_look(ImageOps.exif_transpose(img))]
    pdf = pypdfium2.PdfDocument(path)
    try:
        pages = []
        for n, page in enumerate(pdf):
            text = page.get_textpage().get_text_bounded().replace("\r\n", "\n").strip()
            if len(text) < FEW:
                tell(f"Reading page {n + 1} of {len(pdf)}, which is a picture", 0.3 * n / len(pdf))
                text = _look(page.render(scale=MAX_SIDE / max(page.get_size())).to_pil())
            pages.append(text)
        return pages
    finally:
        pdf.close()


def _look(img):
    img = img.convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    img.save(out, "PNG")
    return ollama_client.chat(TRANSCRIBE, images=[out.getvalue()], temperature=0, max_tokens=4000, num_ctx=16384,
                              repeat_penalty=1.0)


def split(pages):
    """[(first page, last page, text)], each about as much as the AI reads well at once."""
    parts = []
    for n, page in enumerate(pages, 1):
        for at in range(0, len(page), PART):
            piece = page[at:at + PART]
            if parts and len(parts[-1][2]) + len(piece) <= PART:
                parts[-1] = (parts[-1][0], n, f"{parts[-1][2]}\n\n{piece}")
            elif piece.strip():
                parts.append((n, n, piece))
    return parts


# ---- what is in it -------------------------------------------------------------------------------

def _record(kind, title, day="", doctor="", place="", body="", **data):
    return {"kind": kind, "title": title[:300], "date": day if store.is_day(day) else "", "doctor": doctor[:200],
            "place": place[:200], "body": body, "data": {k: v for k, v in data.items() if v}}


def _flat(text):
    return re.sub(r"\s+", "", text).lower()


def records_in(text, first=1, last=1):
    """The records the AI finds in a piece of a document. ValueError if its answer can't be used."""
    answer = json.loads(ollama_client.chat(f'The text:\n"""\n{text}\n"""\n\n{ASK}', system=SYSTEM, schema=SCHEMA,
                                           temperature=0, max_tokens=6000, num_ctx=16384, repeat_penalty=1.0))
    if not isinstance(answer, dict):
        raise ValueError("not an object")
    pages = [first, last]

    def items(name, need):
        for x in answer.get(name) or []:
            x = {k: " ".join(str(v or "").split()) if k != "summary" else str(v or "").strip() for k, v in x.items()}
            if all(x.get(k) for k in need):
                yield x
    out = [_record("document" if x["kind"] == "letter" else x["kind"], x["title"], x.get("date", ""), x.get("doctor", ""),
                   x.get("place", ""), x.get("summary", ""), pages=pages) for x in items("items", ("kind", "title"))]
    there = _flat(text)
    for x in items("results", ("name", "value")):
        if _flat(x["value"]) not in there or _flat(x["name"]) not in there:
            log.info("left out a result that isn't in the text")
            continue
        out.append(_record("lab", x["name"], x.get("date", ""), value=x["value"], unit=x.get("unit"), range=x.get("range"),
                           flag=x.get("flag"), panel=x.get("panel"), pages=pages))
    return out
