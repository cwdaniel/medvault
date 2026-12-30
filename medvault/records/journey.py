"""The journey: what happened, what led to what, how each doctor sees it, and what is still open.

The local AI reads every visit once, with all that was written about it, and what it took from it is kept with the record
(records.gist). From those it puts the problems together (topics), tells the story of each, sums up what each doctor
thinks, looks whether what was asked for has happened, and lists what was named as a cause, ruled out and tried. After
that only what is new or has changed is read.

What it may not do: a date is always the record's own, a sentence always names the record it comes from, what a doctor
thinks or asks for has to be quoted, and is dropped if the quote isn't in the text. It starts when somebody presses the button."""
import hashlib
import json
import logging
import re
import threading
import time
from datetime import date, timedelta

from .. import config, db, gpu, ollama_client, removal
from . import context, providers, scores, sizes, store

log = logging.getLogger("medvault.records")

VERSION = "1"           # another one: everything is read again
KINDS = ("visit", "note", "test", "procedure", "document")
TESTS = ("test", "procedure")
ROOM = 24000            # characters in one request
MORE = 30000            # and in one with the text of the notes about a problem
MOST_TOPICS = 8
BACK = 730              # days: what was asked for before that isn't followed up any more
DUE = {"referral": 60, "test": 45, "visit": 180, "result": 30, "other": 60}      # days, where nobody said when
MARKS = ("done", "no", "")
AGAIN_S = 3600
_S, _N = {"type": "string"}, {"type": "integer"}


def _obj(**fields):
    return {"type": "object", "required": list(fields), "properties": fields}


def _list(most, **fields):
    return {"type": "array", "maxItems": most, "items": _obj(**fields)}


RULES = ("Rules:\n- Use only what the text says. Never add, guess or explain anything, and never diagnose.\n"
         "- Short plain sentences a patient understands. No dates in them: MedVault shows those itself.\n")
READ = ("You read what was written about one visit or test of a patient and take down the few things that matter for their journey.\n" + RULES +
        "- quote: 4 to 25 words copied exactly from the text, the place it comes from. Without one, leave the item out.")
READ_ASK = """Take down:
- title: what happened, in up to 8 plain words, e.g. "MRI of the head".
- about: the health problem it was about, in 1 to 4 plain words: what the patient came with, not the name of the test. Use one of the names used so far if it is the same problem. Empty for a check-up, a vaccine or anything routine.
- result: what came out of it, in one sentence. Empty if nothing is said.
- saw: how the provider sees the patient, from the provider's side, up to 5 points: what they think is going on and how sure they are, what they ruled out, what they doubt, how they describe the patient. Say it the way they mean it, also if it is uncomfortable to read. Not the patient's own complaints, and not old history that was only copied in.
- next: what still had to happen after this, up to 6, only things that can be ticked off: a referral, a test, a visit, a result to pass on, a call or a form. Not advice, not medicines, not "come back if it gets worse", and nothing that was already done there. who: "office" if the provider's side has to do it (send a referral, order, call, pass on a result), "patient" if the patient has to (book, go, bring). what: in a few words, with the specialty or the test. days: in how many days, 0 if it isn't said."""
READ_SCHEMA = _obj(title=_S, about=_S, result=_S, saw=_list(5, text=_S, quote=_S), next=_list(
    6, who={"type": "string", "enum": ["office", "patient"]}, kind={"type": "string", "enum": list(DUE)}, what=_S, days=_N, quote=_S))

TOPICS = "You sort the visits and tests of one patient into the health problems they were about.\n" + RULES
TOPICS_ASK = f"""Put the numbered names together into at most {MOST_TOPICS} journeys, the biggest first. One journey is the whole search for the cause of one problem: tests, referrals, second opinions and diagnoses that came out of it belong to it, even if they have another name. Don't join problems that only have the doctor in common.
- name: what the patient came with at the start, in 1 to 4 plain words.
- names: the numbers that belong to it. Each number once."""
TOPICS_SCHEMA = _obj(topics=_list(MOST_TOPICS, name=_S, names={"type": "array", "items": _N}))

STORY = "You tell a patient the story of one health problem from their own records, so that they see at a glance how one thing led to the next.\n" + RULES
STORY_ASK = """- steps: the turning points from the first to the last, up to 12: how it started, each referral, important test and its result, each change in what the doctors thought. One short sentence each, with who if it matters. record: the number of the record it comes from. from: the number of the earlier record that led to it, 0 if that isn't clear.
- now: where it stands after the last one, in one or two sentences, and the record it comes from. If a doctor thinks something the patient may see differently, say that it is this doctor's view.
- open: what the records leave unanswered, up to 4: a symptom nobody explained, results or opinions that don't fit together, a plan nothing came of. With the record it comes from. Leave it empty if there is nothing."""
STORY_SCHEMA = _obj(steps=_list(12, record=_N, text=_S, **{"from": _N}), now=_obj(text=_S, record=_N), open=_list(4, text=_S, record=_N))

VIEW = "You sum up how one doctor sees a patient, from the doctor's own notes, for the patient to read.\n" + RULES
VIEW_ASK = """- points: up to 6, the most important first: what this doctor thinks is going on, what they ruled out, what they doubt, how they describe the patient, and where their view changed. Say it the way they mean it, also if it is uncomfortable to read. One short sentence each, and the record it comes from."""
VIEW_SCHEMA = _obj(points=_list(6, text=_S, record=_N))

CHECK = "You check whether something that was asked for at a doctor's visit has happened, by looking at the patient's later records.\n" + RULES
CHECK_ASK = "For each request: record: the number of the one record listed under it that shows it was done or is booked, 0 if none clearly does. A visit with the same specialty counts for a referral. Another test of the same body part doesn't count for a test."
CHECK_SCHEMA = _obj(answers=_list(8, request=_N, record=_N))

CHECKED = ("You go through what was looked for and tried for one health problem of a patient, for the patient to read.\n" + RULES +
           "- quote: 4 to 25 words copied exactly from the record you name, the place it comes from. Without one, leave the item out.")
CHECKED_ASK = """- causes: what the providers or reports name as a possible cause or explanation of this problem, up to 12, each once, as the latest record about it sees it. name: 1 to 5 plain words. state: "likely" if a provider thinks this is it, "out" if a provider or a report says it isn't, or that there is no sign of it, "open" if it was named and not settled. A normal test alone rules nothing out: somebody has to say so. why: one short sentence on what that rests on. record: the number of the record that says it.
- tests: every record marked as Test, up to 20. looked: what it was meant to find or rule out, in a few words; if the text doesn't say, what this test is usually done for. showed: what it showed, in one short sentence, empty if it isn't said.
- tried: what was done against this problem, up to 8: a medicine, therapy, exercises, a procedure, a change. what: a few words. came: "helped", "no" if it didn't help, "stopped" if it was given up, "now" if it is still going on, "" if nothing is said. record: the number of the record that says it."""
CHECKED_SCHEMA = _obj(causes=_list(12, name=_S, state={"type": "string", "enum": ["likely", "out", "open"]}, why=_S, record=_N, quote=_S), tests=_list(20, record=_N, looked=_S, showed=_S),
                      tried=_list(8, what=_S, came={"type": "string", "enum": ["helped", "no", "stopped", "now", ""]}, record=_N, quote=_S))

_wake = threading.Event()
_busy = {}              # {person: {step, n, of}} while it is being made, or {error}


class _Stop(Exception):
    """Paused, or gone."""


# ---- the worker ----------------------------------------------------------------------------------

def start():
    threading.Thread(target=_worker, daemon=True, name="journey-worker").start()


def wake():
    _wake.set()


def _worker():
    pause = 60      # after the start: the page and the new records come first
    while True:
        _wake.wait(pause)
        _wake.clear()
        pause = AGAIN_S
        for j in db.rows("SELECT profile_id FROM journeys WHERE paused=0"):
            pid = j["profile_id"]
            try:
                build(pid)
                _busy.pop(pid, None)
            except _Stop:
                _busy.pop(pid, None)
            except (ollama_client.OllamaError, gpu.GpuBusy) as e:
                log.warning("the journey has to wait: %s", type(e).__name__)
                _busy[pid] = {"error": "The local AI isn't answering. MedVault tries again within an hour."}
            except Exception:
                log.exception("the journey couldn't be made")
                _busy[pid] = {"error": "Something went wrong. MedVault tries again within an hour."}


def _go_on(pid, step, n=0, of=0):
    """Before each request: is it still wanted, and is somebody chatting? Then the graphics card is theirs."""
    while True:
        row = db.one("SELECT paused FROM journeys WHERE profile_id=?", (pid,))
        if not row or row["paused"]:
            raise _Stop
        waiting = ollama_client.used_lately(but=config.TEXT_MODEL)
        _busy[pid] = {"step": step, "n": n, "of": of, "waiting": waiting}
        if not waiting:
            return
        time.sleep(5)


def _ai(prompt, system, schema, most=2000):
    """What the AI says, or None if that can't be read, even the second time."""
    for temperature in (0, 0.4):
        how = {"system": system, "schema": schema, "max_tokens": most, "num_ctx": 16384, "temperature": temperature}
        try:
            said = ollama_client.chat(prompt, **how)
        except gpu.GpuBusy:     # no room on the graphics card for half an hour: slower, then
            said = ollama_client.chat(prompt, wait=False, **how)
        try:
            got = json.loads(said)
            if isinstance(got, dict):
                return got
        except ValueError:
            pass
    log.warning("the AI's answer for the journey couldn't be read")
    return None


def _items(got, name):
    return [x for x in (got or {}).get(name) or [] if isinstance(x, dict)]


def _line(text, most=300):
    return " ".join(str(text or "").replace("**", "").split())[:most]


def _hash(*parts):
    return hashlib.sha1("\0".join((VERSION, *map(str, parts))).encode()).hexdigest()[:16]


def _plain(text):
    return " ".join(re.findall(r"[a-z0-9]+", str(text).lower()))


def quoted(quote, text):
    """Whether these words are in the text, however they are spaced and punctuated. text: _plain already."""
    parts = [p for p in map(_plain, re.split(r"\.{3}|…", str(quote or ""))) if p]
    return bool(parts) and sum(map(len, parts)) >= 8 and all(f" {p} " in f" {text} " for p in parts)


# ---- what is kept --------------------------------------------------------------------------------

def _data(pid):
    row = db.one("SELECT data FROM journeys WHERE profile_id=?", (pid,))
    return json.loads(row["data"] or "{}") if row else {}


def _keep(pid, part, value):
    """One part of it. What was deleted in the meantime doesn't come back with it."""
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT data FROM journeys WHERE profile_id=?", (pid,)).fetchone()
        if not row:
            raise _Stop
        have = {i for (i,) in c.execute("SELECT id FROM records WHERE profile_id=?", (pid,))}
        data = store.without({**json.loads(row[0] or "{}"), part: value}, have)
        c.execute("UPDATE journeys SET data=?, updated_at=? WHERE profile_id=?", (json.dumps(data, ensure_ascii=False), time.time(), pid))


def begin(pid, own=None, paused=None):
    """Start it, go on, pause it, or change the patient's own words about it."""
    with db.conn() as c:
        c.execute("INSERT OR IGNORE INTO journeys (profile_id, own, data, marks, paused, updated_at) SELECT id, '', '{}', '{}', 0, ? FROM profiles WHERE id=?", (time.time(), pid))
        if own is not None:
            c.execute("UPDATE journeys SET own=? WHERE profile_id=?", (own, pid))
        if paused is not None:
            c.execute("UPDATE journeys SET paused=? WHERE profile_id=?", (int(paused), pid))
    if db.one("SELECT 1 FROM journeys WHERE profile_id=? AND paused=0", (pid,)):
        _busy[pid] = {"step": "start"}
    else:
        _busy.pop(pid, None)
    wake()


def forget(pid):
    """Everything the AI wrote for it. The records stay."""
    with removal.delete() as (c, _):
        c.execute("DELETE FROM journeys WHERE profile_id=?", (pid,))
        c.execute("UPDATE records SET gist=NULL WHERE profile_id=?", (pid,))
    _busy.pop(pid, None)


def mark(pid, ask, what):
    """Somebody says that it is done, or that it isn't needed."""
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT marks FROM journeys WHERE profile_id=?", (pid,)).fetchone()
        if row:
            marks = {**json.loads(row[0] or "{}"), ask: what}
            c.execute("UPDATE journeys SET marks=? WHERE profile_id=?", (json.dumps({k: v for k, v in marks.items() if v}), pid))


# ---- what happened -------------------------------------------------------------------------------

def events(pid):
    """(everything that happened, oldest first, all records). An event is a visit with all that belongs to it, or a note or
    test that belongs to none. gist: what the AI took from it, {} if it has nothing to read or hasn't been read."""
    rows, today = store.connected(store.listed(pid)), date.today().isoformat()
    gists = {r["id"]: json.loads(r["gist"]) for r in db.rows("SELECT id, gist FROM records WHERE profile_id=? AND gist IS NOT NULL", (pid,))}
    parts, out = {}, []
    for r in rows:
        if r["visit_id"]:
            parts.setdefault(r["visit_id"], []).append(r)
    for r in rows:
        if r["kind"] in KINDS and not r["visit_id"] and r["date"] and r["date"] <= today and not r["data"].get("unlisted"):
            own = parts.get(r["id"], [])
            out.append({"id": r["id"], "date": r["date"], "r": r, "parts": own, "gist": gists.get(r["id"], {}),
                        "doctor": r["doctor"] or next((p["doctor"] for p in own if p["doctor"] and p["kind"] in KINDS), "")})
    return sorted(out, key=lambda e: (e["date"], e["id"])), rows


_ORDER = {k: i for i, k in enumerate(("note", "document", "procedure", "test"))}


def _bare(r, more=0):
    """What a record is, without what changes by itself: whether a medicine is still taken, how far an order is."""
    return " ".join((r["kind"], r["date"], r["title"], context.value(r) if r["kind"] in store.NUMBERS else ""))


def _written(e, bodies, files, points, line=context.line):
    """Everything that was written about an event, or "" if that is too little to read."""
    told = [e["r"], *sorted((p for p in e["parts"] if p["kind"] in _ORDER), key=lambda p: _ORDER[p["kind"]])]
    out = ["\n".join(filter(None, (line(r, 0), bodies.get(r["id"], ""), *(f"From its file: {t[:6000]}" for t in files.get(r["id"], []))))) for r in told]
    if sum(len(bodies.get(r["id"], "")) + sum(map(len, files.get(r["id"], []))) for r in told) < 60:
        return ""
    for p in e["parts"]:
        off = p["data"].get("flag") not in (None, "", "normal")
        if p["kind"] in store.NUMBERS and off or p["kind"] not in (*store.NUMBERS, *_ORDER):
            out.append(line(p, 160) + (f" -> {points[p['id']]['text']}" if points.get(p["id"], {}).get("text") else ""))
    return "\n\n".join(out)


def _clip(text):
    """The beginning, and the end, where a note has its assessment and plan."""
    return text if len(text) <= ROOM else f"{text[:ROOM * 3 // 5]}\n[...]\n{text[-ROOM * 2 // 5:]}"


# ---- making it -----------------------------------------------------------------------------------

def build(pid):
    """Everything that is new or has changed since the last time."""
    some, rows = events(pid)
    _read(pid, some, rows)
    some, rows = events(pid)
    _topics(pid, some)
    _stories(pid, some)
    _views(pid, some)
    _checks(pid, some, rows)
    _checked(pid, some, rows)


def _texts(pid):
    """({record: its text}, {record: the texts of its files})"""
    bodies = {r["id"]: r["body"] or "" for r in db.rows("SELECT id, body FROM records WHERE profile_id=?", (pid,))}
    files = {}
    for f in db.rows("SELECT record_id, text FROM record_files WHERE profile_id=? AND record_id IS NOT NULL AND text<>''", (pid,)):
        if f["text"] not in bodies.get(f["record_id"], ""):
            files.setdefault(f["record_id"], []).append(f["text"])
    return bodies, files


def _read(pid, some, rows):
    bodies, files = _texts(pid)
    points = scores.pointers(rows)
    todo = []
    for e in some:
        text = _written(e, bodies, files, points)
        of, had = _hash(_written(e, bodies, files, points, _bare)) if text else "", e["gist"].get("of", "")
        if had and had == _hash(text):      # read before _bare: it is the same text
            db.execute("UPDATE records SET gist=json_set(gist, '$.of', ?) WHERE id=? AND profile_id=?", (of, e["id"], pid))
        elif of != had:
            todo.append((e, text, of))
    names = list(dict.fromkeys(e["gist"]["about"] for e in some if e["gist"].get("about")))
    for i, (e, text, of) in enumerate(todo):
        got = {}
        if text:
            _go_on(pid, "read", i, len(todo))
            said = _ai(f"{_clip(text)}\n\n{'Names used so far: ' + '; '.join(names[-40:]) if names else ''}\n\n{READ_ASK}", READ, READ_SCHEMA)
            got = {"of": of, **(_gist(said, text) if said else {"failed": True})}
            if got.get("about") and got["about"] not in names:
                names.append(got["about"])
        db.execute("UPDATE records SET gist=? WHERE id=? AND profile_id=?", (json.dumps(got, ensure_ascii=False) if got else None, e["id"], pid))


def _gist(said, text):
    plain = _plain(text)

    def right(x):
        return quoted(x.get("quote"), plain) and sizes.copied(_line(x.get("text") or x.get("what")), text)
    result = _line(said.get("result"))
    return {
        "title": _line(said.get("title"), 90), "about": _line(said.get("about"), 50).rstrip("."), "result": result if sizes.copied(result, text) else "",
        "saw": [{"text": _line(x["text"]), "quote": _line(x["quote"])} for x in _items(said, "saw")[:5] if x.get("text") and right(x)],
        "next": [{"who": "office" if x.get("who") == "office" else "patient", "kind": x.get("kind") if x.get("kind") in DUE else "other", "what": _line(x["what"], 160),
                  "days": x["days"] if isinstance(x.get("days"), int) and 0 < x["days"] < 800 else 0, "quote": _line(x["quote"])}
                 for x in _items(said, "next")[:6] if x.get("what") and right(x)]}


def _short(e, most=2000):
    """An event in a few lines, for the AI."""
    g = e["gist"]
    out = [f"[record {e['id']}] {e['date']} {', '.join(filter(None, (e['doctor'], e['r']['place'])))}: {g.get('title') or e['r']['title']}"]
    out += [f"  Result: {g['result']}"] if g.get("result") else []
    out += [f"  The provider's view: {x['text']}" for x in g.get("saw", [])]
    out += [f"  Still had to happen: {x['what']}" for x in g.get("next", [])]
    return "\n".join(out)[:most]


def _topics(pid, some):
    by = {}
    for e in some:
        if e["gist"].get("about"):
            by.setdefault(e["gist"]["about"].lower(), []).append(e)
    own = (db.one("SELECT own FROM journeys WHERE profile_id=?", (pid,)) or {}).get("own") or ""
    names = sorted(by, key=lambda n: -len(by[n]))[:80]
    lines = []
    for i, n in enumerate(names, 1):
        first = by[n] if len(by[n]) <= 6 else by[n][:3] + by[n][-3:]
        lines.append(f"{i}. {by[n][0]['gist']['about']} ({len(by[n])}): " + " | ".join(f"{e['date']} {e['doctor']}: {e['gist']['title']}"[:140] for e in first))
    text = "\n".join(lines)[:ROOM]
    of = _hash(text, own)
    if not names or _data(pid).get("topics", {}).get("of") == of:
        return
    topics = [{"name": by[names[0]][0]["gist"]["about"], "names": names}] if len(names) == 1 else []
    if not topics:
        _go_on(pid, "topics")
        said = _ai(f"{text}\n\n{'How the patient tells it: ' + own if own else ''}\n\n{TOPICS_ASK}", TOPICS, TOPICS_SCHEMA)
        left = set(names)
        for t in _items(said, "topics"):
            mine = [names[n - 1] for n in t.get("names") or [] if isinstance(n, int) and 0 < n <= len(names) and names[n - 1] in left]
            if mine and _line(t.get("name")):
                left -= set(mine)
                topics.append({"name": _line(t["name"], 50).rstrip("."), "names": list(dict.fromkeys(mine))})
        for n in names:         # what the AI forgot
            if n in left and len(by[n]) > 1 and len(topics) < MOST_TOPICS:
                topics.append({"name": by[n][0]["gist"]["about"], "names": [n]})
    _keep(pid, "topics", {"of": of, "list": topics})


def _sorted(some, data):
    """[(topic, its events)], the one with the most first."""
    topics = data.get("topics", {}).get("list", [])
    of = {n: t["name"] for t in topics for n in t["names"]}
    out = {}
    for e in some:
        if name := of.get(e["gist"].get("about", "").lower()):
            out.setdefault(name, []).append(e)
    return sorted(out.items(), key=lambda x: -len(x[1]))


def _pointed(x, ids, text, most=300):
    """A sentence of the AI, if the record it names is one it was given and its numbers are in there."""
    said = _line(x.get("text"), most)
    return {"text": said, "record": x["record"]} if said and x.get("record") in ids and sizes.copied(said, text) else None


def _stories(pid, some):
    data = _data(pid)
    had, now = data.get("stories", {}), {}
    todo = [(name, mine) for name, mine in _sorted(some, data) if len(mine) > 1]
    for i, (name, mine) in enumerate(todo):
        text = "\n".join(_short(e, max(160, ROOM // len(mine))) for e in mine)[:ROOM]
        of = _hash(name, text)
        if had.get(name, {}).get("of") == of:
            now[name] = had[name]
            continue
        _go_on(pid, "stories", i, len(todo))
        said = _ai(f"The problem: {name}\n\n{text}\n\n{STORY_ASK}", STORY, STORY_SCHEMA)
        when = {e["id"]: (e["date"], e["id"]) for e in mine}
        steps = {}
        for x in _items(said, "steps"):
            if step := _pointed(x, when, text):
                before = x.get("from")
                steps.setdefault(step["record"], {**step, "from": before if before in when and when[before] < when[step["record"]] else 0})
        last = said.get("now") if said and isinstance(said.get("now"), dict) else {}
        now[name] = {"of": of, "steps": sorted(steps.values(), key=lambda s: when[s["record"]]), "now": _pointed(last, when, text, 500),
                     "open": [p for x in _items(said, "open") if (p := _pointed(x, when, text))]}
        _keep(pid, "stories", {**had, **now})
    _keep(pid, "stories", now)


def _seen(some):
    """{doctor: [their events with what they think]}"""
    out = {}
    for e in some:
        who = providers.person(e["doctor"]) if e["gist"].get("saw") else None
        if who:
            out.setdefault(who["key"], []).append(e)
    return out


def _views(pid, some):
    had, now = _data(pid).get("views", {}), {}
    todo = [(k, mine) for k, mine in _seen(some).items() if sum(len(e["gist"]["saw"]) for e in mine) > 5]      # fewer are shown as they are
    for i, (key, mine) in enumerate(todo):
        text = "\n".join(_short(e, max(200, ROOM // len(mine))) for e in mine)[-ROOM:]
        of = _hash(text)
        if had.get(key, {}).get("of") != of:
            _go_on(pid, "views", i, len(todo))
            said = _ai(f"The doctor: {mine[-1]['doctor']}\n\n{text}\n\n{VIEW_ASK}", VIEW, VIEW_SCHEMA)
            ids = {e["id"] for e in mine}
            had = {**had, key: {"of": of, "points": [p for x in _items(said, "points") if (p := _pointed(x, ids, text))]}}
            _keep(pid, "views", had)
        now[key] = had[key]
    _keep(pid, "views", now)


# ---- what has been checked -----------------------------------------------------------------------

def _end(text, most):
    """What a note or report comes to: from its last assessment or impression on, or its end."""
    text = " ".join(text.split())
    at = [m.start() for m in re.finditer(r"\b(?:assessment|impression|conclusion)", text, re.I) if len(text) - m.start() > 80]
    return text[at[-1]:][:most] if at else text[-most:]


def _in_full(e, bodies, files, most):
    """An event in a few lines, and what each note and report of it comes to."""
    told = [r for r in (e["r"], *e["parts"]) if r is e["r"] or r["kind"] in _ORDER]
    out = [_short(e, most // 2)]
    for r in told:
        said = "\n".join((bodies.get(r["id"], ""), *files.get(r["id"], [])))
        if r["kind"] in TESTS or len(said) >= 60:
            out.append(f"  [record {r['id']}] {'Test' if r['kind'] in TESTS else 'Note'}, {r['title']}: {_end(said, max(200, most // 2 // len(told)))}")
    return "\n".join(out)


def _checked(pid, some, rows):
    """For each problem: what could be behind it and what became of that, what each test was for, and what was tried."""
    data = _data(pid)
    had, now, todo = data.get("checked", {}), {}, _sorted(some, data)
    (bodies, files), points = _texts(pid), scores.pointers(rows)
    for i, (name, mine) in enumerate(todo):
        text = "\n".join(_in_full(e, bodies, files, max(300, MORE // len(mine))) for e in mine)[-MORE:]
        of = _hash(name, text)
        if had.get(name, {}).get("of") == of:
            now[name] = had[name]
            continue
        _go_on(pid, "checked", i, len(todo))
        said = _ai(f"The problem: {name}\n\n{text}\n\n{CHECKED_ASK}", CHECKED, CHECKED_SCHEMA, 3500)
        kinds, wrote = {}, {}
        for e in mine:
            all_of_it = _written(e, bodies, files, points)
            for r in (e["r"], *e["parts"]):
                kinds[r["id"]], wrote[r["id"]] = r["kind"], (all_of_it, _plain(all_of_it))

        def backed(x):
            return x.get("record") in wrote and quoted(x.get("quote"), wrote[x["record"]][1])

        def told(x, field):         # without a number that isn't there
            line = _line(x.get(field), 240)
            return line if sizes.copied(line, wrote[x["record"]][0]) else ""
        causes = {}
        for x in _items(said, "causes"):
            if backed(x) and x.get("state") in ("likely", "out", "open") and (cause := _line(x.get("name"), 60).rstrip(".")):
                causes.setdefault(cause.lower(), {"name": cause, "state": x["state"], "why": told(x, "why"), "record": x["record"], "quote": _line(x["quote"])})
        now[name] = {"of": of, "causes": list(causes.values()),
                     "tests": [{"record": x["record"], "looked": _line(x.get("looked"), 120).rstrip("."), "showed": told(x, "showed")} for x in _items(said, "tests") if kinds.get(x.get("record")) in TESTS],
                     "tried": [{"what": _line(x["what"], 90).rstrip("."), "came": x.get("came") if x.get("came") in ("helped", "no", "stopped", "now") else "", "record": x["record"], "quote": _line(x["quote"])}
                               for x in _items(said, "tried") if x.get("what") and backed(x) and sizes.copied(_line(x["what"], 90), wrote[x["record"]][0])]}
        _keep(pid, "checked", {**had, **now})
    _keep(pid, "checked", now)


def _tests(mine, checked, filed):
    """Every test there was for a problem, oldest first, with what the AI took from it, else its own words if they are few.
    written: whether the records say what it showed. filed: the records with files."""
    said, out = {t["record"]: t for t in (checked or {}).get("tests", [])}, []
    for e in mine:
        for r in (e["r"], *e["parts"]):
            if r["kind"] in TESTS:
                t, own = said.get(r["id"], {}), e["gist"] if r is e["r"] else {}
                words = " ".join((r["body"] or "").split())
                showed = t.get("showed") or own.get("result", "") or (words if len(words) <= 160 and "#" not in words else "")
                out.append({"record": r["id"], "date": r["date"] or e["date"], "title": own.get("title") or r["title"], "looked": t.get("looked", ""), "showed": showed,
                            "written": bool(showed or words or r["id"] in filed)})
        labs = [p for p in e["parts"] if p["kind"] == "lab"]
        if labs:
            names, off = list(dict.fromkeys(p["data"].get("panel") or p["title"] for p in labs)), [p["title"] for p in labs if p["data"].get("flag") not in (None, "", "normal")]
            out.append({"record": e["id"], "date": e["date"], "title": ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else ""), "looked": "", "written": True,
                        "showed": f"{len(labs)} value{'s' * (len(labs) != 1)}, " + (f"{len(off)} outside the range: {', '.join(off[:4])}" if off else "none marked outside the range")})
    return out


# ---- what is still open --------------------------------------------------------------------------

_COMMON = set("the and for with from your you their new per any all has have was will not are visit visits office appointment schedule scheduled book call send sent test tests testing "
              "result results refer referral referred consult consultation patient clinic doctor see return follow followup week weeks month months day days order ordered repeat "
              "check discuss review evaluation evaluate specialist ambulatory outpatient hospital health medical center after next with".split())


def _stems(text):
    return {w[:5] for w in re.findall(r"[a-z0-9]+", str(text).lower()) if len(w) > 2 and w not in _COMMON}


def asks(some, rows):
    """What was asked for in the last two years, newest first: {id, record, date, doctor, who, kind, what, days, quote}."""
    since, out = (date.today() - timedelta(days=BACK)).isoformat(), []
    for e in some:
        for x in e["gist"].get("next", []) if e["date"] >= since else []:
            out.append({**x, "record": e["id"], "date": e["date"], "doctor": e["doctor"]})
    for r in rows:          # referrals the hospital lists without a visit
        if r["kind"] == "other" and r["data"].get("what") == "Orders and referrals" and not r["visit_id"] and r["date"] >= since and re.search(r"referral|consult", r["title"], re.I):
            out.append({"who": "office", "kind": "referral", "what": r["title"], "days": 0, "quote": "", "record": r["id"], "date": r["date"], "doctor": r["doctor"],
                        "done": "status: completed" in r["body"].lower()})
    for a in out:
        a["id"] = f"{a['record']}:{hashlib.sha1(a['what'].lower().encode()).hexdigest()[:8]}"
    return sorted({a["id"]: a for a in out}.values(), key=lambda a: a["date"], reverse=True)


def _could_be(a, rows, fields):
    """The later records that have to do with a request, the likeliest first."""
    want, who, seen, out = _stems(a["what"]), (providers.person(a["doctor"]) or {}).get("key"), set(), []
    for r in rows:
        if r["kind"] not in (*KINDS, "lab", "vaccine") or r["date"] < a["date"] or a["record"] in (r["id"], r["visit_id"]) and r["kind"] not in ("lab", "test", "procedure") or r["id"] == a["record"]:
            continue
        once = (r["date"], r["data"].get("panel") or r["title"])
        if once in seen:
            continue
        seen.add(once)
        p = (providers.person(r["doctor"]) or {}).get("key")
        n = len(want & _stems(" ".join((r["title"], r["doctor"], r["place"], fields.get(p, ""), str(r["data"].get("panel") or ""), " ".join(r["data"].get("about") or [])))))
        n += 2 if a["kind"] == "visit" and r["kind"] == "visit" and who and p == who and r["date"] > a["date"] else 0
        if n:
            out.append((-n, r["date"], r["id"], r))
    return [x[3] for x in sorted(out, key=lambda x: x[:3])[:8]]


def _checks(pid, some, rows):
    had, now, todo = _data(pid).get("checks", {}), {}, []
    fields = {p["key"]: p.get("specialty") or "" for p in providers.listed(pid)}
    for a in asks(some, rows):
        could = _could_be(a, rows, fields)
        lines = [f"  {context.line(r, 0)}" + (f"; {f}" if (f := fields.get((providers.person(r['doctor']) or {}).get('key'))) else "") for r in could]
        of = _hash(a["what"], *lines)
        if had.get(a["id"], {}).get("of") == of:
            now[a["id"]] = had[a["id"]]
        elif not could:
            now[a["id"]] = {"of": of, "record": 0}
        else:
            todo.append((a, could, lines, of))
    for i in range(0, len(todo), 8):
        _go_on(pid, "checks", i, len(todo))
        batch = todo[i:i + 8]
        said = _ai("\n\n".join(f"Request {n}, {a['date']}, {a['doctor']}: {a['what']}\n" + "\n".join(lines) for n, (a, _, lines, _) in enumerate(batch, 1)) + f"\n\n{CHECK_ASK}", CHECK, CHECK_SCHEMA)
        found = {x.get("request"): x.get("record") for x in _items(said, "answers")}
        for n, (a, could, _, of) in enumerate(batch, 1):
            now[a["id"]] = {"of": of, "record": found.get(n) if found.get(n) in {r["id"] for r in could} else 0}
        _keep(pid, "checks", now)
    _keep(pid, "checks", now)


def _state(a, check, mark, rows, today):
    """done, no (not needed), planned, waiting, or late: nothing in the records since."""
    if mark or a.get("done"):
        return mark or "done"
    if r := rows.get((check or {}).get("record")):
        return "planned" if r["date"] > today else "done"
    due = date.fromisoformat(a["date"]) + timedelta(days=a["days"] + 14 if a["days"] else DUE[a["kind"]]) if len(a["date"]) == 10 else date.min
    return "late" if due.isoformat() < today else "waiting"


# ---- for the page and the AI ---------------------------------------------------------------------

def page(pid):
    row = db.one("SELECT own, data, marks, paused FROM journeys WHERE profile_id=?", (pid,))
    some, rows = events(pid)
    out = {"on": bool(row), "paused": bool(row and row["paused"]), "own": (row or {}).get("own") or "", "busy": _busy.get(pid) if row else None,
           "events": [], "topics": [], "views": [], "asks": [], "unread": sum(1 for e in some if e["gist"].get("failed"))}
    data, marks = (json.loads(row["data"] or "{}"), json.loads(row["marks"] or "{}")) if row else ({}, {})
    topic, filed = {}, {f["record_id"] for f in db.rows("SELECT DISTINCT record_id FROM record_files WHERE profile_id=? AND record_id IS NOT NULL", (pid,))}
    for name, mine in _sorted(some, data):
        topic.update({e["id"]: name for e in mine})
        story, checked = data.get("stories", {}).get(name, {}), data.get("checked", {}).get(name)
        out["topics"].append({"name": name, "count": len(mine), "first": mine[0]["date"], "last": mine[-1]["date"],
                              "steps": story.get("steps", []), "now": story.get("now"), "open": story.get("open", []),
                              "checked": {k: checked[k] for k in ("causes", "tried")} if checked else None, "tests": _tests(mine, checked, filed)})
    for e in some:
        g = e["gist"]
        out["events"].append({"id": e["id"], "date": e["date"], "kind": e["r"]["kind"], "title": g.get("title") or e["r"]["title"], "topic": topic.get(e["id"], ""), "doctor": e["doctor"],
                              "place": e["r"]["place"], "result": g.get("result", ""), "saw": g.get("saw", [])})
    for key, mine in _seen(some).items():
        points = data.get("views", {}).get(key, {}).get("points") or [{**x, "record": e["id"]} for e in reversed(mine) for x in e["gist"]["saw"]][:6]
        quotes = {e["id"]: e["gist"]["saw"] for e in mine}
        out["views"].append({"key": key, "name": mine[-1]["doctor"], "first": mine[0]["date"], "last": mine[-1]["date"], "visits": len(mine), "points": [
            {**p, "quote": p.get("quote") or max(quotes.get(p["record"], [{"text": "", "quote": ""}]), key=lambda x: len(_stems(x["text"]) & _stems(p["text"])))["quote"]} for p in points]})
    out["views"].sort(key=lambda v: v["last"], reverse=True)
    by, today = {r["id"]: r for r in rows}, date.today().isoformat()
    for a in asks(some, rows) if row else []:
        check = data.get("checks", {}).get(a["id"])
        if check or marks.get(a["id"]) or a.get("done"):       # not looked at yet: nothing to say about it
            out["asks"].append({**{k: a[k] for k in ("id", "record", "date", "doctor", "who", "kind", "what", "quote")}, "topic": topic.get(a["record"], ""),
                                "state": _state(a, check, marks.get(a["id"]), by, today), "by": (check or {}).get("record") or None, "marked": bool(marks.get(a["id"]))})
    return out


_SAYS = {"late": "nothing in the records since, so ask", "waiting": "not yet", "planned": "booked"}


_CAUSE = {"likely": "A provider thinks it is", "out": "Ruled out by a provider or report", "open": "Named, not settled"}
_CAME = {"helped": "it helped", "no": "it didn't help", "stopped": "given up", "now": "still going on", "": "no word on how it went"}


def _found(t):
    c = t["checked"] or {"causes": [], "tried": []}
    return [f"{_CAUSE[x['state']]}: {x['name']}. {x['why']} [record {x['record']}]" for x in c["causes"]] + [f"Tried: {x['what']}, {_CAME[x['came']]} [record {x['record']}]" for x in c["tried"]]


def _open(some):
    return [f"- {a['date']} {a['doctor']}: {a['what']} ({_SAYS[a['state']]}) [record {a['record']}]" for a in some if a["state"] in _SAYS]


def text(pid, provider="", words="", most=14000):
    """All of it for the AI, or what has to do with a provider or a problem."""
    p, date_of = page(pid), {}
    date_of = {e["id"]: e for e in p["events"]}

    def has(*texts):
        said = " ".join(map(str, texts)).lower()
        return all(w in said for w in f"{provider} {words}".lower().replace(".", " ").replace(",", " ").split() if w not in ("dr", "md", "do"))
    out = [f"How the patient tells it: {p['own']}"] if p["own"] else []
    for t in p["topics"]:
        lines = [f"- {date_of[s['record']]['date']} {date_of[s['record']]['doctor']}: {s['text']} [record {s['record']}]" for s in t["steps"] if s["record"] in date_of]
        if has(t["name"], *lines):
            out.append(f"Journey \"{t['name']}\", {t['first']} to {t['last']}, {t['count']} visits and tests:\n" + "\n".join(
                [*lines, *([f"Where it stands: {t['now']['text']}"] if t["now"] else []), *(f"Not answered: {x['text']} [record {x['record']}]" for x in t["open"]), *_found(t),
                 *(f"Test: {x['date']} {x['title']}: {x['showed'] or ('read the record for the result' if x['written'] else 'no result in the records')} [record {x['record']}]" for x in t["tests"][-25:])]))
    for v in p["views"]:
        if has(v["name"], *(x["text"] for x in v["points"])) and (provider or words or len(out) < 12):
            out.append(f"How {v['name']} sees it, from their notes:\n" + "\n".join(f"- {x['text']} [record {x['record']}]" + (f" They wrote: \"{x['quote']}\"" if x["quote"] else "") for x in v["points"]))
    for who, head in (("office", "Still open on the doctors' side"), ("patient", "Still open on the patient's side")):
        if lines := _open([a for a in p["asks"] if a["who"] == who and has(a["doctor"], a["what"], a["topic"])]):
            out.append(f"{head}:\n" + "\n".join(lines[:40]))
    dates = [f"{e['date']} {e['doctor']}: {e['title']}" + (f" ({e['topic']})" if e["topic"] else "") + (f". {e['result']}" if e["result"] else "") + f" [record {e['id']}]"
             for e in p["events"] if has(e["doctor"], e["title"], e["topic"], e["result"])]
    if dates:
        room = max(2000, most - len("\n\n".join(out)))
        while len("\n".join(dates)) > room and len(dates) > 10:
            dates.pop(0)
        out.append("Every visit and test, oldest first:\n" + "\n".join(dates))
    if not p["on"]:
        out.append("The AI hasn't read the visits for the journey yet. The patient can start that under Health records, Journey.")
    return "\n\n".join(out)[:most]


def brief(pid, most=2500):
    """Where each problem stands and what is overdue, for every chat."""
    row = db.one("SELECT own FROM journeys WHERE profile_id=?", (pid,))
    if not row:
        return ""
    p = page(pid)
    out = [f"How they tell it: {p['own'][:600]}"] if p["own"] else []
    for t in p["topics"]:
        if t["now"]:
            out.append(f"{t['name']}, {t['first']} to {t['last']}: {t['now']['text']}" + "".join(
                f" {head}: {', '.join(names)}." for state, head in _CAUSE.items() if (names := [x["name"] for x in (t["checked"] or {}).get("causes", []) if x["state"] == state])))
    out += [f"Asked for, and nothing in the records since: {a['what']} ({a['doctor']}, {a['date']})" for a in p["asks"] if a["state"] == "late"][:8]
    return ("--- Their journey so far (health_journey has all of it)\n" + "\n".join(out))[:most] if out else ""
