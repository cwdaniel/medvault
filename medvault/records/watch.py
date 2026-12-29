"""Looks at every result that comes in, and says so when something has changed: "Noticed an increase in LDL".

Numbers are compared here, by rules (noticed). A written report, such as an EKG or an X-ray, is compared by the local AI
with the last one of the same kind: it picks out what both say about the same thing, and sizes.py lines that up. What it finds is kept with the record, as data.notice, until somebody has seen it.
Only results of the last two months count: years of old ones, which a first connection brings, are no news."""
import json
import logging
import re
import threading
from datetime import date, timedelta

from .. import db, gpu, ollama_client
from . import journey, sizes, store

log = logging.getLogger("medvault.records")

RECENT = 60             # days
AGAIN_S = 3600          # until the next try, when the AI wasn't there
CLIP = 6000             # characters of each report
MOST = 12               # findings side by side
OFF = {"high": "above", "low": "below", "abnormal": "outside"}
SYSTEM = (
    "You compare two reports of the same medical test of one patient, an earlier and a new one.\n"
    "Rules:\n"
    "- Use only what the two reports say. Don't diagnose, explain or advise.\n"
    "- items: what both reports say about the same thing, side by side: every measurement, score and category first, then the "
    f"findings and conclusions that differ. At most {MOST}. Pair only what is clearly the same thing in both.\n"
    "- name: what it is and where, in a few plain words, such as \"Left lobe\" or \"Nodule in the left lobe\". A size, a score and "
    "a description are items of their own.\n"
    "- before, now: what the earlier and the new report say, as short as possible. Copy numbers and units exactly as they are "
    "written there. Leave one empty if that report doesn't mention it.\n"
    "- Reports list the sides of a size in any order: 0.7 x 1.0 x 0.5 cm and 1.0 x 0.5 x 0.7 cm are the same size.\n"
    "- changed: true only if a finding, a measurement or the conclusion differs in a way a doctor would care about. Another "
    "wording, order, date, doctor or level of detail is no change.\n"
    "- what: one short sentence in plain words: what the new report says that differs, and what the earlier one said. "
    "Empty if nothing has changed."
)
SCHEMA = {"type": "object", "required": ["items", "changed", "what"], "properties": {
    "items": {"type": "array", "maxItems": MOST, "items": {"type": "object", "required": ["name", "before", "now"], "properties": {
        "name": {"type": "string"}, "before": {"type": "string"}, "now": {"type": "string"}}}},
    "changed": {"type": "boolean"}, "what": {"type": "string"}}}

_wake = threading.Event()


def start():
    threading.Thread(target=_worker, daemon=True, name="watch-worker").start()


def wake():
    """New results are here."""
    _wake.set()


def _worker():
    pause = 10      # soon after the start: for what came in just before MedVault was closed
    _again()
    while True:
        _wake.wait(pause)
        _wake.clear()
        pause = AGAIN_S
        try:
            for p in db.rows("SELECT DISTINCT profile_id FROM records WHERE looked=0"):
                look(p["profile_id"])
        except Exception:       # the next round does it
            log.exception("couldn't look at the new results")
        journey.wake()


def _again():
    """Notices from before findings were put side by side: the reports are compared once more, and the old notice stays until then."""
    db.execute("UPDATE records SET looked=0 WHERE looked=1 AND date>=? AND json_extract(data, '$.notice.by_ai') AND json_extract(data, '$.notice.rows') IS NULL",
               ((date.today() - timedelta(days=RECENT)).isoformat(),))


def look(pid):
    """At everything of this person that nobody has looked at yet."""
    new = {r["id"] for r in db.rows("SELECT id FROM records WHERE profile_id=? AND looked=0", (pid,))}
    since = (date.today() - timedelta(days=RECENT)).isoformat()
    rows = store.listed(pid)
    fresh = {r["id"] for r in rows if r["id"] in new and len(r["date"]) == 10 and r["date"] >= since}
    found = {}
    for t in store.series(rows):
        if t["kind"] == "lab" and t["points"][-1]["id"] in fresh:
            found[t["points"][-1]["id"]] = noticed(t)
    pairs = [(r, before) for r in rows if r["id"] in fresh and r["kind"] == "test" and (before := _before(r, rows))]
    _done({i: found.get(i) for i in new - {r["id"] for r, _ in pairs}})
    for r, before in pairs:
        try:
            _done({r["id"]: compare(r, before)})
        except (ollama_client.OllamaError, gpu.GpuBusy) as e:
            log.warning("the AI couldn't compare a report, MedVault tries again later: %s", type(e).__name__)
            return


def _done(notices):
    with db.conn() as c:
        for i, n in notices.items():
            if n:
                c.execute("UPDATE records SET looked=1, data=json_set(data, '$.notice', json(?)) WHERE id=? AND looked=0", (json.dumps(n, ensure_ascii=False), i))
            else:
                c.execute("UPDATE records SET looked=1, data=json_remove(data, '$.notice') WHERE id=? AND looked=0", (i,))


# ---- numbers -------------------------------------------------------------------------------------

def _size(a, b):
    """How big the step from one result to another is, next to the normal range: 1 is all of it. Without a range that has
    two ends, half of the earlier value counts as much."""
    x, y, low, high = a["data"]["num"], b["data"]["num"], b["data"].get("low"), b["data"].get("high")
    if low is not None and high is not None and high > low:
        return abs(y - x) / (high - low)
    return 2 * abs(y - x) / abs(x) if x else 0


def noticed(t):
    """What is worth a notice about the newest result of a test (one of store.series), or None: {title, text, dir}.
    It says what the numbers do, not what that means."""
    name, points, trend, last = t["name"], t["points"], t["trend"], t["points"][-1]
    now = OFF.get(last["data"].get("flag"))
    was = OFF.get(points[-2]["data"].get("flag")) if len(points) > 1 else None
    says = f"{last['data'].get('value', '')} {last['data'].get('unit') or ''}".strip() + f" on {last['date']}"
    normal = f"Normal: {last['data']['range']}" if last["data"].get("range") else ""

    def notice(title, more, way=""):
        return {"title": title, "text": ". ".join(filter(None, (says, more, normal))) + ".", "dir": way}
    if len(points) == 1:
        return notice(f"{name} is {now} the normal range", "It's the first result of this test here") if now else None
    if not trend:           # words, or another unit: all that can be compared is what the lab says about them
        return notice(f"Noticed a change in {name}", f"Before: {points[-2]['data'].get('value', '')} on {points[-2]['date']}") if bool(now) != bool(was) else None
    if was and last["data"].get("flag") == "normal":
        return notice(f"{name} is back in the normal range", trend["text"].removesuffix(". Back in the normal range"), trend["dir"])
    way = {"up": "an increase", "down": "a decrease"}.get(trend["dir"])
    if now and not was:
        return notice(f"Noticed {way} in {name}" if way else f"{name} is {now} the normal range", trend["text"], trend["dir"])
    plot = t["plot"]
    further = (now, trend["dir"]) in (("above", "up"), ("below", "down"))
    if way and (_size(plot[-2], plot[-1]) > (0.25 if further else 0.5) or trend["run"] and _size(plot[-trend["run"]], plot[-1]) > 0.25):
        return notice(f"Noticed {way} in {name}", trend["text"], trend["dir"])
    return None


# ---- reports -------------------------------------------------------------------------------------

def _test_of(title):
    """The same for each way to write the same test."""
    t = " ".join(re.sub(r"[^a-z0-9]+", " ", title.lower()).split())
    if re.search(r"\b(ekg|ecg|electrocardiogra\w+)\b", t) and not re.search(r"monitor|holter|stress|event", t):
        return "ekg"
    return t


def _before(r, rows):
    """The last report of the same test before this one."""
    same = [x for x in rows if x["kind"] == "test" and x["date"] and x["date"] < r["date"] and x["body"] and _test_of(x["title"]) == _test_of(r["title"])]
    return max(same, key=lambda x: (x["date"], x["id"])) if same and r["body"] else None


def compare(r, before):
    old, new = (store.get(x["id"]) for x in (before, r))
    if not old or not new or " ".join(old["body"].split()) == " ".join(new["body"].split()):
        return None
    prompt = f"Test: {new['title']}\n\nEarlier report, {old['date']}:\n{old['body'][:CLIP]}\n\nNew report, {new['date']}:\n{new['body'][:CLIP]}"
    how = {"system": SYSTEM, "schema": SCHEMA, "max_tokens": 1500, "temperature": 0}
    try:
        answer = ollama_client.chat(prompt, **how)
    except gpu.GpuBusy:         # no room on the graphics card for half an hour: slower, then
        answer = ollama_client.chat(prompt, wait=False, **how)
    try:
        said = json.loads(answer)
        what, changed = _line(said["what"], 500), said["changed"] is True
        items = [[_line(i.get(k), 200) for k in ("name", "before", "now")] for i in (said.get("items") or [])[:MOST]]
    except (ValueError, KeyError, TypeError, AttributeError):
        log.warning("the AI's comparison of a report couldn't be read")
        return None
    # a number that isn't in the report is a mistake of the AI
    right = [i for i in items if i[0] and (i[1] or i[2]) and sizes.copied(i[1], old["body"]) and sizes.copied(i[2], new["body"])]
    lined = [sizes.side_by_side(*i) for i in right]
    rows, much = [row for row, _ in lined], any(m for _, m in lined)
    differ = [row for row in rows if row["says"] != "Same"]
    if not much and not (changed and (differ or what and len(rows) == 0 or what and len(right) < len(items))):
        return None         # also if the AI took the same size in another order for a change
    text = ". ".join(map(_told, differ[:4])) + (", and more." if len(differ) > 4 else ".") if differ else what
    return {"title": f"Noticed a change in {new['title']}", "text": f"{text} Compared with {old['date']}.", "dir": "", "by_ai": True,
            "rows": rows, "old": {"id": old["id"], "date": old["date"]}}


def _line(text, most):
    return " ".join(str(text or "").replace("**", "").split())[:most]


def _told(row):
    if row["by"]:
        return f"{row['name']}: {row['says'].lower()} ({row['by']})"
    return f"{row['name']}: {row['now'] or 'not mentioned any more'}, {'before ' + row['before'] if row['before'] else 'not mentioned before'}"


# ---- for the page --------------------------------------------------------------------------------

def news(pid):
    """What nobody has seen yet, newest first."""
    return [{"id": r["id"], "kind": r["kind"], "date": r["date"], "place": r["place"], "read_by_ai": bool(r["by_ai"]), **json.loads(r["notice"])} for r in db.rows(
        "SELECT id, kind, date, place, by_ai, json_extract(data, '$.notice') AS notice FROM records WHERE profile_id=? AND looked<2 "
        "AND json_extract(data, '$.notice') IS NOT NULL ORDER BY date DESC, id DESC", (pid,))]


def seen(pid, ids):
    with db.conn() as c:
        c.executemany("UPDATE records SET looked=2 WHERE id=? AND profile_id=? AND looked<2", [(i, pid) for i in ids])
