"""Questions for the doctor, from one visit or from some test results: the local AI proposes them and sorts them by how
soon each one needs an answer.

What has changed in a result is worked out here (store.trend), not by the AI. Each question names the record it comes
from, and a number that isn't one of those it was given is dropped."""
import json
import logging
import re
from datetime import date

from .. import analysis, db, ollama_client, pains
from . import context, providers, store

log = logging.getLogger("medvault.records")

WHEN = ("soon", "visit", "message")
MOST = 8
ROOM = 24000        # characters of records in one request
SYSTEM = (
    "You help a patient, or a relative, get the most out of their own health records by proposing what to ask their doctor.\n"
    "Rules:\n"
    "- Use only what is in the records below. Never add a result, date, diagnosis or medicine of your own.\n"
    "- Don't diagnose and don't tell them to start, stop or change a medicine. Ask the doctor about it instead.\n"
    "- Ask what a doctor can answer: what a result means for them, what caused a change, what happens next, what to "
    "watch for, whether a follow-up that was planned has happened. Nothing a dictionary could answer.\n"
    "- Plain words, one question each, most important first. Few good questions are better than many.\n"
    "- Results marked high or low, results that keep moving in one direction, and follow-ups nobody has done come first."
)
SCHEMA = {"type": "object", "required": ["questions"], "properties": {"questions": {"type": "array", "maxItems": MOST, "items": {
    "type": "object", "required": ["question", "why", "when", "record"], "properties": {
        "question": {"type": "string"}, "why": {"type": "string"}, "when": {"type": "string", "enum": list(WHEN)}, "record": {"type": "integer"}}}}}}
ASK = f"""Propose up to {MOST} questions. For each one:
- question: the question, as they would say it to the doctor.
- why: one short sentence that says what in the records it comes from, with the date or the number.
- when: "soon" if it shouldn't wait for the next visit (call the office), "visit" for the next visit, "message" if a short message to the office is enough. If you aren't sure between two, take the sooner one.
- record: the number of the record it comes from, the one after the word "record" in its line."""


def _bodies(ids):
    marks = ",".join("?" * len(ids))
    return {r["id"]: r["body"] for r in db.rows(f"SELECT id, body FROM records WHERE id IN ({marks})", ids)} if ids else {}


def _results(rows, wanted):
    """The tests these results belong to: each with its newest results and what has changed."""
    out = []
    for t in store.series(rows):
        if any(p["id"] in wanted for p in t["points"]):
            off = t["points"][-1]["data"].get("flag") not in (None, "", "normal")
            out.append((not off, "\n".join([*map(context.line, t["points"][-6:]), *([f"  What changed: {t['trend']['text']}"] if t["trend"] else [])])))
    return [text for _, text in sorted(out, key=lambda x: x[0])]


def of_doctor(pid, name):
    """The ids of the last three visits with this doctor and what belongs to them, and of the newest of what else they wrote."""
    who = (providers.person(name) or {}).get("key")
    p = next((p for p in providers.listed(pid) if p["key"] == who), None) if who else None
    if not p:
        return []
    theirs, today, rows = set(p["ids"]), date.today().isoformat(), store.connected(store.listed(pid))
    visits = [r["id"] for r in rows if r["id"] in theirs and r["kind"] == "visit" and r["date"] <= today][:3]
    more = [r["id"] for r in rows if r["kind"] != "visit" and r["date"] <= today and (r["visit_id"] in visits or r["id"] in theirs)]
    return [*visits, *more][:40]


def of_pains(pid, hurts, most=12):
    """The ids of the newest visits, notes and reports that mention where it hurts."""
    said = re.compile(rf"\b({'|'.join(sorted({w for p in hurts for w in pains.words(p['region'])}))})\b", re.I)
    bodies = {r["id"]: r["body"] for r in db.rows("SELECT id, body FROM records WHERE profile_id=?", (pid,))}
    today = date.today().isoformat()
    return [r["id"] for r in store.listed(pid) if r["kind"] not in (*store.NUMBERS, *store.INFO) and r["date"] <= today
            and said.search(" ".join((r["title"], *(r["data"].get("about") or []), bodies.get(r["id"]) or "")))][:most]


def material(pid, ids, visit=None):
    """(what the AI gets to read, the numbers of the records in it)"""
    rows = store.connected(store.listed(pid))
    mine = [r for r in rows if r["visit_id"] == visit] if visit else [r for r in rows if r["id"] in ids]
    wanted = {r["id"] for r in mine if r["kind"] in store.NUMBERS}
    told = [r for r in rows if r["id"] == visit] + [r for r in mine if r["kind"] not in store.NUMBERS]
    bodies, parts = _bodies([r["id"] for r in told]), []
    if told:
        parts.append("The visit, and what was written about it:" if visit else "Records:")
    for r in told:
        parts.append(f"{context.line(r, 0)}\n{bodies.get(r['id'], '')[:5000]}".strip())
    results = _results(rows, wanted)
    if results:
        parts.append("Test results, those outside their range first:\n" + "\n".join(results))
    now = [r["title"] for r in rows if r["kind"] == "medication" and r["data"].get("state") == "current"]
    if now:
        parts.append("Medicines they take now: " + "; ".join(now[:40]))
    # the results have to fit even after a very long note
    text = "\n\n".join(parts)
    if len(text) > ROOM and results:
        tail = "\n\n".join(parts[-2 if now else -1:])[:ROOM // 2]
        text = text[:ROOM - len(tail)] + "\n\n" + tail
    text = text[:ROOM]
    return text, {int(n) for n in re.findall(r"\[record (\d+)\]", text)}


def propose(pid, ids=(), visit=None, hurts=()):
    """[{question, why, when, record}], the most urgent first. hurts: what is marked on the body (pains.current), if it is about that."""
    text, known = material(pid, set(ids), visit)
    if hurts:
        text = ("The questions are for a visit about where it hurts, as they marked it on a body (their own left and right):\n"
                + "\n".join(f"- {p['text']}" for p in hurts) + "\nLook for what has to do with it in the records, and leave the rest of them alone. "
                f"A question that comes from a mark and from no record has the record 0.\n\n{text}")
    who = analysis.patient_context(pid)
    answer = ollama_client.chat(f"{who}\n\n{text}\n\n{ASK}".strip(), system=SYSTEM, schema=SCHEMA, max_tokens=2500, num_ctx=16384, wait=False)
    try:
        got = json.loads(answer).get("questions") or []
        out = [{"question": _line(q.get("question")), "why": _line(q.get("why")), "when": q.get("when") if q.get("when") in WHEN else "visit",
                "record": q.get("record") if q.get("record") in known else None} for q in got[:MOST]]
    except (ValueError, AttributeError, TypeError) as e:
        log.warning("the AI's questions couldn't be read: %s", type(e).__name__)
        raise ollama_client.OllamaError("The AI didn't finish the questions. Try again.") from e
    return sorted((q for q in out if q["question"]), key=lambda q: WHEN.index(q["when"]))


def _line(text):
    return " ".join(str(text or "").replace("**", "").split())[:500]


def keep(visit, some):
    """With the visit itself, so that they are there the next time and go when it is deleted."""
    kept = {"day": date.today().isoformat(), "list": some}
    db.execute("UPDATE records SET data=json_set(data, '$.questions', json(?)) WHERE id=?", (json.dumps(kept, ensure_ascii=False), visit))
    return kept
