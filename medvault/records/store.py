"""The health records of each person, and the files they came from.

A record is one thing: a visit, a result, a medicine. `key` says what makes it that one, so a newer summary from
the same hospital brings what is new and updates the rest instead of adding everything a second time."""
import json
import re
import time
from datetime import date, timedelta

from .. import config, db, removal
from . import ekg, providers
from .units import unit_of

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


def file(file_id):
    return db.one("SELECT * FROM record_files WHERE id=?", (file_id,))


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
    newer or was changed by hand; nothing blank ever replaces something. Two hospitals can have the same thing, such as a
    vaccine: it stays the way the first one has it, and the other only adds what is missing. Otherwise it would change with every check."""
    data = measured(r["data"]) if r["kind"] in NUMBERS else r["data"]
    now = time.time()
    theirs = "(records.link_id<>excluded.link_id AND excluded.asof<=records.asof)"       # not so if one of them is from no hospital
    texts = ", ".join(f"{k}=CASE WHEN excluded.{k}<>'' AND (records.{k}='' OR {theirs} IS NOT 1) THEN excluded.{k} ELSE records.{k} END" for k in TEXTS)
    c.execute(
        "INSERT INTO records (profile_id, file_id, link_id, kind, date, title, doctor, place, body, data, by_ai, edited, "
        "asof, key, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?) "
        f"ON CONFLICT (profile_id, key) DO UPDATE SET {texts}, asof=excluded.asof, updated_at=excluded.updated_at, "
        f"data=CASE WHEN {theirs} THEN json_patch(excluded.data, records.data) ELSE json_patch(records.data, excluded.data) END, "
        "by_ai=MIN(records.by_ai, excluded.by_ai), file_id=CASE WHEN excluded.file_id IS NOT NULL AND (excluded.body<>'' "
        "OR records.file_id IS NULL) THEN excluded.file_id ELSE records.file_id END "
        "WHERE records.edited=0 AND excluded.asof>=records.asof AND excluded.by_ai<=records.by_ai",
        (pid, file_id, link_id, r["kind"], r["date"], r["title"], r["doctor"], r["place"], r["body"],
         json.dumps(data, ensure_ascii=False), int(by_ai), asof, key_of(r), now, now))


def outdated(c, pid, plans):
    """Whether a newer list of what is coming up is here already from the same hospital."""
    newest = c.execute("SELECT MAX(MAX(COALESCE(json_extract(data, '$.listed'), ''), COALESCE(json_extract(data, '$.unlisted'), ''))) FROM records "
                       "WHERE profile_id=? AND kind='visit' AND json_extract(data, '$.list')=?", (pid, plans["hospital"])).fetchone()[0] if plans else None
    return bool(newest) and newest > plans["day"]


def settle(c, pid, plans=None):
    """After something has come in. A planned visit that has been gives way to what the hospital says about it, and the page
    written for it moves along. plans: {hospital, day} of its newest list of what is coming up: what an older one had and this one
    doesn't may have been moved or cancelled."""
    today, since = date.today().isoformat(), (date.today() - timedelta(days=90)).isoformat()
    if plans and plans["hospital"]:
        mine = "profile_id=? AND kind='visit' AND date>=? AND json_extract(data, '$.list')=? AND json_extract(data, '$.listed')"
        c.execute(f"UPDATE records SET data=json_set(data, '$.unlisted', ?) WHERE {mine}<?", (plans["day"], pid, today, plans["hospital"], plans["day"]))
        c.execute(f"UPDATE records SET data=json_remove(data, '$.unlisted') WHERE {mine}>=?", (pid, today, plans["hospital"], plans["day"]))
    been = [tuple(r) for r in c.execute("SELECT id, date, doctor, body, json_extract(data, '$.planned') IS NOT NULL AND json_extract(data, '$.visit') IS NULL FROM records "
                                        "WHERE profile_id=? AND kind='visit' AND date BETWEEN ? AND ?", (pid, since, today))]
    for id, day, doctor, body, planned in been:
        if not planned or body:         # something was written there: it stays
            continue
        who = (providers.person(doctor) or {}).get("key")
        real = [r[0] for r in been if r[1] == day and not r[4] and (not who or not r[2] or who == (providers.person(r[2]) or {}).get("key"))]
        if len(real) == 1 and not c.execute("SELECT 1 FROM visits WHERE record_id=?", (real[0],)).fetchone():
            c.execute("UPDATE visits SET record_id=? WHERE record_id=?", (real[0], id))
            c.execute("DELETE FROM records WHERE id=?", (id,))


def add_file(pid, name, kind, sha, content, *, text="", status="done", then=None):
    """Keep an original. then(c, its id) stores what is in it, in the same transaction. Returns its id, or None if
    the person has been deleted, or 0 if they have this very file already."""
    folder().mkdir(parents=True, exist_ok=True)
    written = None
    try:
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            if c.execute("SELECT 1 FROM record_files WHERE profile_id=? AND sha=? AND record_id IS NULL", (pid, sha)).fetchone():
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
    return r and {**_row(r), "file_kind": (file(r["file_id"]) or {}).get("kind"), "files": db.rows("SELECT id, name, kind, status, text FROM record_files WHERE record_id=? ORDER BY id", (record_id,))}


def attached(pid):
    """{record: how many files the hospital has with it}"""
    return {r["record_id"]: r["n"] for r in db.rows("SELECT record_id, COUNT(*) AS n FROM record_files WHERE profile_id=? AND record_id IS NOT NULL GROUP BY record_id", (pid,))}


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
                   "FROM record_files f WHERE f.profile_id=? AND f.record_id IS NULL ORDER BY f.id DESC", (pid,))


# The same measurement with another LOINC code because the lab counts it another way: those of a blood count, and A1c.
SAME_TEST = {"26464-8": "6690-2", "804-5": "6690-2", "26453-1": "789-8", "20570-8": "4544-3", "30428-7": "787-2", "28539-5": "785-6",
             "28540-3": "786-4", "30385-9": "788-0", "26515-7": "777-3", "28542-9": "32623-1", "26499-4": "751-8", "26511-6": "770-8",
             "26474-7": "731-0", "26478-8": "736-9", "26484-6": "742-7", "26485-3": "5905-5", "26449-9": "711-2", "26450-7": "713-8",
             "26444-0": "704-7", "30180-4": "706-2", "17856-6": "4548-4"}


def series(rows):
    """The results of `rows` test by test: [{name, kind, points, plot, trend}], points oldest first. Hospitals call the
    same test differently; its LOINC code, where there is one, brings those together. plot: the points that can be
    compared, so numbers with a date and the unit of the newest; trend: what has changed."""
    rows = [r for r in rows if r["kind"] in NUMBERS]
    code_of = {r["title"].lower(): r["data"]["loinc"] for r in rows if r["data"].get("loinc")}
    tests = {}
    for r in sorted(rows, key=lambda r: (r["date"], r["id"])):
        name = r["title"].lower()
        code = r["data"].get("loinc") or code_of.get(name) or name
        value = ekg.name_of(r["title"], r["data"].get("panel")) if r["kind"] == "lab" else ""
        tests.setdefault((r["kind"], value or SAME_TEST.get(code, code)), []).append(r)
    return sorted(({"name": code if code in ekg.ABOUT else points[-1]["title"], "kind": kind, "points": points, "plot": (plot := _comparable(points)),
                    "trend": trend(plot) if plot and plot[-1] is points[-1] else None}
                   for (kind, code), points in tests.items()), key=lambda t: t["name"].lower())


def _comparable(points):
    loinc = next((p["data"]["loinc"] for p in points if p["data"].get("loinc")), "")
    some = [p for p in points if p["data"].get("num") is not None and p["date"]]
    return [p for p in some if unit_of(p["data"].get("unit"), loinc) == unit_of(some[-1]["data"].get("unit"), loinc)]


def trend(points):
    """What the newest of these results says next to those before it: {text, dir, run}; None for a single one. It says
    only what the numbers do, not whether that is good or bad. run: how many of the last results went one way."""
    if len(points) < 2:
        return None
    nums = [p["data"]["num"] for p in points]
    moves = [(b > a) - (b < a) for a, b in zip(nums, nums[1:])]
    run = 1
    while moves[-1] and run <= len(moves) and moves[-run] == moves[-1]:
        run += 1
    last, before, first = points[-1], points[-2], points[-run]
    said = [f"{'Up from' if moves[-1] > 0 else 'Down from' if moves[-1] < 0 else 'Same as'} {before['data']['value']} on {before['date']}"]
    if run > 2:
        said.append(f"{'Rising' if moves[-1] > 0 else 'Falling'} over the last {run} results, from {first['data']['value']} on {first['date']}")
    flags = [p["data"].get("flag") or "" for p in points]
    flag = flags[-1]
    if flag in ("high", "low", "abnormal"):
        times = next((i for i, f in enumerate(reversed(flags)) if f != flag), len(flags))
        name = "Outside the range" if flag == "abnormal" else flag.capitalize()
        said.append(f"{name} {times} times in a row" if times > 1 else f"{name} again" if flag in flags[:-1] else f"{name} for the first time here")
    elif flag == "normal" and flags[-2] in ("high", "low", "abnormal"):
        said.append("Back in the normal range")
    return {"text": ". ".join(said), "dir": "up" if moves[-1] > 0 else "down" if moves[-1] < 0 else "same", "run": run if run > 2 else 0}


# ---- what belongs to which visit -----------------------------------------------------------------

BY_DAY = ("note", "lab", "test", "procedure", "vaccine", "medication", "vital", "document")


def connected(rows):
    """Tells each record which visit it was part of: visit_id, and visit_by, "hospital" when the hospital says so and
    "day" when it doesn't and only one visit of that day fits. Both are None for the rest."""
    visits = [r for r in rows if r["kind"] == "visit"]
    number = {r["data"]["visit"]: r["id"] for r in visits if r["data"].get("visit")}
    on = {}
    for v in visits:
        for day in _days(v["date"], v["data"].get("until")):
            on.setdefault(day, []).append(v)
    for r in rows:
        r["visit_id"] = r["visit_by"] = None
        if r["kind"] == "visit":
            continue
        if r["data"].get("visit") in number:
            r["visit_id"], r["visit_by"] = number[r["data"]["visit"]], "hospital"
        elif r["kind"] in BY_DAY:
            fit = [v for v in on.get(r["date"], []) if None in (v["link_id"], r["link_id"]) or v["link_id"] == r["link_id"]]
            if len(fit) > 1:
                who = (providers.person(r["doctor"]) or {}).get("key")
                fit = [v for v in fit if who and who == (providers.person(v["doctor"]) or {}).get("key")]
            if len(fit) == 1:
                r["visit_id"], r["visit_by"] = fit[0]["id"], "day"
    return rows


def _days(first, last):
    """Every day of a visit: a stay in the hospital has several."""
    if len(first) != 10:
        return []
    start = date.fromisoformat(first)
    n = (date.fromisoformat(last) - start).days if last and len(last) == 10 else 0
    return [(start + timedelta(days=i)).isoformat() for i in range(min(max(n, 0), 90) + 1)]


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
            had = json.loads(row[1] or "{}")
            data = {**had, **data}
            if data.get("value") != had.get("value"):       # what was noticed about the old number doesn't count any more
                data.pop("notice", None)
                texts = {**texts, "looked": 0}
            texts = {**texts, "data": json.dumps(measured(data) if row[0] in NUMBERS else data, ensure_ascii=False)}
        values = {**texts, "edited": 1, "by_ai": 0, "updated_at": time.time()}
        c.execute(f"UPDATE records SET {', '.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), record_id))
        return True


def delete(record_id):
    """One record. The connection it came from is told, or it would be back tomorrow."""
    with removal.delete() as (c, gone):
        c.execute("UPDATE mychart_links SET deleted = deleted || (SELECT key FROM records WHERE id=?1) || char(10) "
                  "WHERE id = (SELECT link_id FROM records WHERE id=?1)", (record_id,))
        c.execute("DELETE FROM records WHERE id=?", (record_id,))
        gone += left_over(c)


def without(x, have):
    """Without every part that names a record (journey.py) that isn't one of these any more."""
    def gone(v):
        return isinstance(v, dict) and v.get("record") and v["record"] not in have
    if isinstance(x, dict):
        return {k: without(v, have) for k, v in x.items() if not gone(v)}
    return [without(v, have) for v in x if not gone(v)] if isinstance(x, list) else x


def left_over(c):
    """The hospital's files with records that aren't here any more go too, and what the journey says about them, on the caller's
    connection. Returns where the files are."""
    for pid, data in c.execute("SELECT profile_id, data FROM journeys").fetchall():
        kept = without(json.loads(data or "{}"), {i for (i,) in c.execute("SELECT id FROM records WHERE profile_id=?", (pid,))})
        c.execute("UPDATE journeys SET data=? WHERE profile_id=?", (json.dumps(kept, ensure_ascii=False), pid))
    ids = [i for (i,) in c.execute("SELECT id FROM record_files WHERE record_id IS NOT NULL AND record_id NOT IN (SELECT id FROM records)").fetchall()]
    c.executemany("DELETE FROM record_files WHERE id=?", [(i,) for i in ids])
    return [p for i in ids for p in folder().glob(f"{i}.*")]


def delete_file(file_id):
    """The original and everything that came from it."""
    with removal.delete() as (c, gone):
        gone += folder().glob(f"{int(file_id)}.*")
        whose = c.execute("SELECT profile_id FROM record_files WHERE id=?", (file_id,)).fetchone()
        c.execute("DELETE FROM records WHERE file_id=?", (file_id,))
        if whose:
            providers.tidy(c, whose[0])
        c.execute("DELETE FROM record_files WHERE id=?", (file_id,))
        gone += left_over(c)


def delete_for_profile(c, pid):
    """Every row, on the caller's connection. Returns the files that go with them."""
    gone = [p for (fid,) in c.execute("SELECT id FROM record_files WHERE profile_id=?", (pid,)) for p in folder().glob(f"{fid}.*")]
    for table in ("records", "record_files", "providers", "provider_sites", "journeys", "mychart_links"):
        c.execute(f"DELETE FROM {table} WHERE profile_id=?", (pid,))
    return gone
