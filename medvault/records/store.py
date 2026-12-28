"""The health records of each person, and the files they came from.

A record is one thing: a visit, a result, a medicine. `key` says what makes it that one, so a newer summary from
the same hospital brings what is new and updates the rest instead of adding everything a second time."""
import json
import re
import time
from datetime import date

from .. import config, db, removal
from . import providers

KINDS = ("visit", "note", "lab", "test", "procedure", "vaccine", "medication", "allergy", "condition", "vital",
         "document", "other")
TEXTS = ("date", "title", "doctor", "place", "body")
NUMBERS = ("lab", "vital")
_DAY = re.compile(r"\d{4}(-\d\d(-\d\d)?)?")


def folder():
    return config.DATA_DIR / "records"


def path_of(f):
    """The original of a file: its kind is its extension (pdf, jpg, png, txt, xml)."""
    return folder() / f"{f['id']}.{f['kind']}"


# ---- numbers -------------------------------------------------------------------------------------

def number(text):
    """5.7 for "5.7" and "1,200" alike; None for "<0.5" or "negative", which can't be put on a line."""
    m = re.fullmatch(r"\s*(-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d*\.?\d+)\s*", str(text or ""))
    return float(m[1].replace(",", "")) if m else None


def limits(text):
    """(low, high) of "4.0 - 5.6 %", "<200", ">=60" and the like; None where there is none, or where there are
    several ("M 13-18; F 12-16") and it takes a person to say which."""
    s = str(text or "").replace(",", "").replace("–", "-")
    found = re.findall(r"(-?\d*\.?\d+)\s*(?:-|to)\s*(-?\d*\.?\d+)", s)
    if found:
        return tuple(map(float, found[0])) if len(found) == 1 else (None, None)
    m = re.search(r"([<>≤≥])\s*=?\s*(\d*\.?\d+)", s)
    if m:
        return (None, float(m[2])) if m[1] in "<≤" else (float(m[2]), None)
    return None, None


def measured(data):
    """A result's data with its number, its limits and whether it is outside them, also if the lab forgot to say."""
    data = dict(data)
    n = number(data.get("value"))
    low, high = limits(data.get("range"))
    if data.get("flag") in (None, "", "normal") and n is not None and (low is not None or high is not None):
        data["flag"] = "low" if low is not None and n < low else "high" if high is not None and n > high else "normal"
    data.update(num=n, low=low, high=high)
    return data


# ---- in ------------------------------------------------------------------------------------------

def key_of(r):
    kind, title, day = r["kind"], " ".join(r["title"].lower().split()), r["date"]
    if kind in ("visit", "note", "test", "other") and r.get("id"):
        return f"{kind}|{r['id']}"
    if kind in NUMBERS:
        return "|".join((kind, day, title, str(r["data"].get("value") or "").lower()))
    if kind in ("allergy", "condition"):
        return f"{kind}|{title}"
    return "|".join((kind, day, title, *((r["doctor"].lower(),) if kind in ("visit", "note") else ())))


def add(c, pid, r, file_id=None, asof="", by_ai=False, link_id=None):
    """Store one record on the caller's connection. One that is there already is updated, unless what is there is
    newer or was changed by hand; nothing blank ever replaces something."""
    data = measured(r["data"]) if r["kind"] in NUMBERS else r["data"]
    now = time.time()
    texts = ", ".join(f"{k}=CASE WHEN excluded.{k}<>'' THEN excluded.{k} ELSE records.{k} END" for k in TEXTS)
    c.execute(
        "INSERT INTO records (profile_id, file_id, link_id, kind, date, title, doctor, place, body, data, by_ai, edited, "
        "asof, key, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?) "
        f"ON CONFLICT (profile_id, key) DO UPDATE SET {texts}, asof=excluded.asof, updated_at=excluded.updated_at, "
        "data=json_patch(records.data, excluded.data), "
        "by_ai=MIN(records.by_ai, excluded.by_ai), file_id=CASE WHEN excluded.file_id IS NOT NULL AND (excluded.body<>'' "
        "OR records.file_id IS NULL) THEN excluded.file_id ELSE records.file_id END "
        "WHERE records.edited=0 AND excluded.asof>=records.asof AND excluded.by_ai<=records.by_ai",
        (pid, file_id, link_id, r["kind"], r["date"], r["title"], r["doctor"], r["place"], r["body"],
         json.dumps(data, ensure_ascii=False), int(by_ai), asof, key_of(r), now, now))


def add_file(pid, name, kind, sha, content, *, text="", status="done", then=None):
    """Keep an original. then(c, its id) stores what is in it, in the same transaction. Returns its id, or None if
    the person has been deleted, or 0 if they have this very file already."""
    folder().mkdir(parents=True, exist_ok=True)
    written = None
    try:
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            if c.execute("SELECT 1 FROM record_files WHERE profile_id=? AND sha=?", (pid, sha)).fetchone():
                return 0
            fid = db.insert_for_profile("record_files", {
                "profile_id": pid, "name": name, "kind": kind, "sha": sha, "status": status, "message": "", "text": text,
                "created_at": time.time()}, c)
            if fid is None:
                return None
            written = path_of({"id": fid, "kind": kind})
            written.write_bytes(content)
            if then:
                then(c, fid)
        return fid
    except BaseException:
        if written:
            written.unlink(missing_ok=True)
        raise


# ---- out -----------------------------------------------------------------------------------------

def _row(r):
    r["data"] = json.loads(r["data"] or "{}")
    r["by_ai"] = bool(r["by_ai"])
    return r


_SHOWN = "id, file_id, link_id, kind, date, title, doctor, place, data, by_ai, asof"


def get(record_id):
    r = db.one(f"SELECT {_SHOWN}, body, profile_id FROM records WHERE id=?", (record_id,))
    return r and _row(r)


def listed(pid):
    """Everything of this person, newest first, with only the beginning of the long texts."""
    rows = db.rows(f"SELECT {_SHOWN}, substr(body, 1, 300) AS body FROM records WHERE profile_id=? "
                   "ORDER BY date DESC, id DESC", (pid,))
    return _still_taken([_row(r) for r in rows])


def _still_taken(rows):
    """A medicine that a hospital's newer list doesn't have any more isn't a current one."""
    newest = {}
    for r in rows:
        if r["kind"] == "medication" and r["asof"]:
            newest[r["place"]] = max(newest.get(r["place"], ""), r["asof"])
    for r in rows:
        if r["kind"] == "medication" and r["asof"] and r["asof"] < newest[r["place"]] and r["data"].get("state") == "current":
            r["data"] = {**r["data"], "state": "past", "last_listed": r["asof"]}
    return rows


def files(pid):
    return db.rows("SELECT f.id, f.name, f.kind, f.status, f.message, f.created_at, "
                   "(SELECT COUNT(*) FROM records r WHERE r.file_id=f.id) AS records, "
                   "(SELECT COUNT(*) FROM records r WHERE r.file_id=f.id AND r.by_ai=1) AS unchecked "
                   "FROM record_files f WHERE f.profile_id=? ORDER BY f.id DESC", (pid,))


# The same measurement with another LOINC code because the lab counts it another way: those of a blood count, and A1c.
SAME_TEST = {"26464-8": "6690-2", "804-5": "6690-2", "26453-1": "789-8", "20570-8": "4544-3", "30428-7": "787-2", "28539-5": "785-6",
             "28540-3": "786-4", "30385-9": "788-0", "26515-7": "777-3", "28542-9": "32623-1", "26499-4": "751-8", "26511-6": "770-8",
             "26474-7": "731-0", "26478-8": "736-9", "26484-6": "742-7", "26485-3": "5905-5", "26449-9": "711-2", "26450-7": "713-8",
             "26444-0": "704-7", "30180-4": "706-2", "17856-6": "4548-4"}


def series(rows):
    """The results of `rows` test by test: [{name, kind, points}], points oldest first. Hospitals call the same
    test differently; its LOINC code, where there is one, brings those together."""
    rows = [r for r in rows if r["kind"] in NUMBERS]
    code_of = {r["title"].lower(): r["data"]["loinc"] for r in rows if r["data"].get("loinc")}
    tests = {}
    for r in sorted(rows, key=lambda r: (r["date"], r["id"])):
        name = r["title"].lower()
        code = r["data"].get("loinc") or code_of.get(name) or name
        tests.setdefault((r["kind"], SAME_TEST.get(code, code)), []).append(r)
    return sorted(({"name": points[-1]["title"], "kind": kind, "points": points}
                   for (kind, _), points in tests.items()), key=lambda t: t["name"].lower())


INFO = {"medication": "medications", "allergy": "allergies", "condition": "conditions"}


def as_line(r):
    """A medicine, allergy or condition as one line of Health info."""
    d = r["data"]
    extra = d.get("how") if r["kind"] == "medication" else d.get("reaction") if r["kind"] == "allergy" else (
        f"since {r['date']}" if r["date"] else "")
    return f"{r['title']} ({extra})" if extra else r["title"]


def not_in_info(rows, info):
    """What the records say and Health info doesn't: [{id, field, text}]."""
    out, seen = [], set()
    for r in rows:
        field = INFO.get(r["kind"])
        if not field or r["data"].get("state") == "past":
            continue
        first = re.split(r"[\s,(]+", r["title"].lower())[0]
        if first in seen or re.search(rf"\b{re.escape(first)}", info.get(field, "").lower()):
            continue
        seen.add(first)
        out.append({"id": r["id"], "field": field, "text": as_line(r)})
    return out


# ---- change --------------------------------------------------------------------------------------

def is_day(text):
    if not _DAY.fullmatch(text):
        return False
    try:
        date.fromisoformat((text + "-01-01")[:10])
        return True
    except ValueError:
        return False


def change(record_id, texts, data=None):
    """What somebody typed is right from then on: no later file changes it."""
    with db.conn() as c:
        row = c.execute("SELECT kind, data FROM records WHERE id=?", (record_id,)).fetchone()
        if row is None:
            return False
        if data is not None:
            data = {**json.loads(row[1] or "{}"), **data}
            texts = {**texts, "data": json.dumps(measured(data) if row[0] in NUMBERS else data, ensure_ascii=False)}
        values = {**texts, "edited": 1, "by_ai": 0, "updated_at": time.time()}
        c.execute(f"UPDATE records SET {', '.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), record_id))
        return True


def delete(record_id):
    """One record. The connection it came from is told, or it would be back tomorrow."""
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute("UPDATE mychart_links SET deleted = deleted || (SELECT key FROM records WHERE id=?1) || char(10) "
                  "WHERE id = (SELECT link_id FROM records WHERE id=?1)", (record_id,))
        c.execute("DELETE FROM records WHERE id=?", (record_id,))


def delete_file(file_id):
    """The original and everything that came from it."""
    with removal.delete() as (c, gone):
        gone += folder().glob(f"{int(file_id)}.*")
        whose = c.execute("SELECT profile_id FROM record_files WHERE id=?", (file_id,)).fetchone()
        c.execute("DELETE FROM records WHERE file_id=?", (file_id,))
        if whose:
            providers.tidy(c, whose[0])
        c.execute("DELETE FROM record_files WHERE id=?", (file_id,))


def delete_for_profile(c, pid):
    """Every row, on the caller's connection. Returns the files that go with them."""
    gone = [p for (fid,) in c.execute("SELECT id FROM record_files WHERE profile_id=?", (pid,)) for p in folder().glob(f"{fid}.*")]
    for table in ("records", "record_files", "providers", "mychart_links"):
        c.execute(f"DELETE FROM {table} WHERE profile_id=?", (pid,))
    return gone
