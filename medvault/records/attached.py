"""The files a hospital has with a report or a note: the PDF of an EKG, pictures of an ultrasound, a scanned letter. Each is kept as
it came, next to its record. If the record has no words of its own, it gets those of the PDF; where there are only pictures of
words, the local AI copies them out (reader.py), and they stay marked as the AI's."""
import hashlib
import io
import logging
import time

import pypdfium2
from PIL import Image, ImageSequence

from .. import db, removal
from . import reader, store

log = logging.getLogger("medvault.records")
SHOWN = ("pdf", "jpg", "png", "gif")        # what a browser shows; the others are there to be downloaded
OTHERS = {"application/dicom": "dcm", "text/rtf": "rtf", "application/rtf": "rtf", "video/mp4": "mp4", "video/mpeg": "mpg"}


def as_shown(content, said=""):
    """(kind, content), by what it is and not by what the hospital says it is. Kinds of pictures that browsers don't show become one they do."""
    head = content[:1024]
    for kind, sign in (("pdf", b"%PDF-"), ("jpg", b"\xff\xd8\xff"), ("png", b"\x89PNG\r\n"), ("gif", b"GIF8")):
        if head.startswith(sign) or kind == "pdf" and sign in head:
            return kind, content
    if head[128:132] == b"DICM":
        return "dcm", content
    try:
        with Image.open(io.BytesIO(content)) as img:
            pages, out = [p.convert("RGB") for p in ImageSequence.Iterator(img)], io.BytesIO()
            if len(pages) > 1:          # a fax of several pages
                pages[0].save(out, "PDF", save_all=True, append_images=pages[1:], resolution=150)
                return "pdf", out.getvalue()
            pages[0].save(out, "PNG")
            return "png", out.getvalue()
    except Exception:       # no picture, or a damaged one
        return OTHERS.get(said.split(";")[0].strip().lower(), "bin"), content


def words(kind, content):
    """(what a PDF says, whether that is all of it): a page that is a picture has no words yet."""
    if kind != "pdf":
        return "", False
    try:
        pdf = pypdfium2.PdfDocument(content)
        try:
            pages = [p.get_textpage().get_text_bounded().replace("\r\n", "\n").strip() for p in pdf]
        finally:
            pdf.close()
    except Exception as e:      # damaged, or with a password
        log.info("a PDF's text: %s", type(e).__name__)
        return "", True
    return "\n\n".join(filter(None, pages)), all(len(p) >= reader.FEW for p in pages)


def there(link_id):
    """Where the files that are here already came from."""
    return {f["src"] for f in db.rows("SELECT f.src FROM record_files f JOIN records r ON r.id=f.record_id WHERE r.link_id=?", (link_id,))}


def keep(link, f, content):
    """Store one, and its record if that isn't here yet. f: {src, type, name, record} (mychart/fhir.py). Returns its id, 0 if it is
    here already, None if the connection or the person is gone."""
    kind, content = as_shown(content, f["type"])
    text, whole = words(kind, content)
    sha, pid, written = hashlib.sha256(content).hexdigest(), link["profile_id"], None
    store.folder().mkdir(parents=True, exist_ok=True)
    try:
        with removal.delete() as (c, gone):
            if not c.execute("SELECT 1 FROM mychart_links WHERE id=?", (link["id"],)).fetchone():
                return None
            store.add(c, pid, f["record"], link_id=link["id"])
            rid, body = c.execute("SELECT id, body FROM records WHERE profile_id=? AND key=?", (pid, store.key_of(f["record"]))).fetchone()
            if c.execute("SELECT 1 FROM record_files WHERE record_id=? AND sha=?", (rid, sha)).fetchone():
                return 0
            for (old,) in c.execute("SELECT id FROM record_files WHERE record_id=? AND src=?", (rid, f["src"])).fetchall():     # it has been changed there
                c.execute("DELETE FROM record_files WHERE id=?", (old,))
                gone += store.folder().glob(f"{old}.*")
            if text and not body:
                c.execute("UPDATE records SET body=? WHERE id=? AND edited=0", (text[:200000], rid))
            read = not body and not whole and kind in SHOWN
            fid = db.insert_for_profile("record_files", {
                "profile_id": pid, "record_id": rid, "src": f["src"], "name": f["name"][:200], "kind": kind, "sha": sha, "text": text,
                "status": "waiting" if read else "done", "message": "", "created_at": time.time()}, c)
            if fid is None:
                return None
            written = store.path_of({"id": fid, "kind": kind})
            written.write_bytes(content)
    except BaseException:
        if written:
            written.unlink(missing_ok=True)
        raise
    if read:
        reader.enqueue(fid)
    return fid
