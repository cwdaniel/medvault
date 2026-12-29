"""What the local AI gets to know of somebody's health records: an overview in every chat, and what its tools look
up. Each line says when it was, and whether only the AI has read it so far."""
from datetime import date

from .. import db
from . import ekg, providers, store, together

NAMES = {"visit": "Visit", "note": "Doctor's note", "lab": "Lab result", "test": "Test report", "procedure": "Procedure",
         "vaccine": "Vaccine", "medication": "Medicine", "allergy": "Allergy", "condition": "Condition",
         "vital": "Measurement", "document": "Document", "other": "Other"}
UNCHECKED = "read from a document by AI, not checked"


def value(r):
    """"5.9 % (high, normal 4.0 - 5.6)\""""
    d = r["data"]
    about = [d.get("flag") if d.get("flag") != "normal" else "", f"normal {d['range']}" if d.get("range") else "",
             UNCHECKED if r["by_ai"] else ""]
    said = f"{d.get('value', '')} {d.get('unit', '')}".strip()
    return said + (f" ({', '.join(x for x in about if x)})" if any(about) else "")


def line(r, more=160):
    if r["kind"] in store.NUMBERS:
        return f"[record {r['id']}] {r['date'] or 'no date'} {r['title']}: {value(r)}"
    d = r["data"]
    about = [d.get("what"), r["doctor"], r["place"], d.get("how"), d.get("reaction"), ", ".join(d.get("about") or []),
             "not current" if d.get("state") == "past" else "", UNCHECKED if r["by_ai"] else "",
             " ".join(r["body"].split())[:more]]
    return f"[record {r['id']}] {r['date'] or 'no date'} {'Upcoming visit' if r['kind'] == 'visit' and r['date'] > date.today().isoformat() else NAMES[r['kind']]}: {r['title']}" + "".join(f"; {x}" for x in about if x)


def overview(pid, max_chars=7000):
    """The latest result of every test, those outside their range first, then the newest visits and reports."""
    rows = store.listed(pid)
    if not rows:
        return ""
    latest = [t["points"][-1] for t in store.series(rows)]
    latest.sort(key=lambda r: r["date"], reverse=True)
    latest.sort(key=lambda r: r["data"].get("flag") in (None, "", "normal"))
    told = [r for r in rows if r["kind"] in ("visit", "note", "test", "procedure", "document")]
    now = [r for r in rows if r["kind"] in store.INFO and r["data"].get("state") != "past"]
    out = ["--- Their doctors and other providers\n" + "\n".join(x[:200] for x in lines)] if (lines := providers.lines(pid)) else []
    for head, some, room in (("Current medicines, allergies and conditions in their health records", now, 0.3),
                             ("Latest lab results and measurements", latest, 0.65),
                             ("Visits, reports and documents, newest first", told, 1)):
        used = len("\n".join(out))
        lines = []
        for r in some:
            x = line(r)
            if used + len(x) > max_chars * room:
                lines.append("(more in the health records)")
                break
            lines.append(x)
            used += len(x) + 1
        if lines:
            out.append(f"--- {head}\n" + "\n".join(lines))
    return "\n".join(out)


def search(pid, words="", kind="", since="", until="", most=40):
    """Lines about the records with all these words, and places in the documents' own text that have them."""
    words = [w for w in str(words or "").lower().split() if w]
    rows = [r for r in store.listed(pid) if (not kind or r["kind"] == kind)
            and (not since or r["date"] >= since) and (not until or r["date"][:len(until)] <= until)]
    if words:
        bodies = {r["id"]: r["body"] for r in db.rows("SELECT id, body FROM records WHERE profile_id=?", (pid,))}
        rows = [r for r in rows if all(w in " ".join((r["title"], r["doctor"], r["place"], NAMES[r["kind"]],
                                                      str(r["data"].get("panel") or ""), " ".join(r["data"].get("about") or []),
                                                      bodies.get(r["id"], ""))).lower() for w in words)]
    out = [line(r) for r in rows[:most]]
    if len(rows) > most:
        out.append(f"({len(rows) - most} more; ask for fewer with a kind or dates)")
    if words and not kind and not since and not until and len(rows) < 5:
        for f in db.rows("SELECT id, name, text FROM record_files WHERE profile_id=? AND text<>''", (pid,)):
            low = f["text"].lower()
            if all(w in low for w in words):
                at = max(0, low.find(words[0]) - 200)
                out.append(f"In the document '{f['name']}' (file {f['id']}): ...{' '.join(f['text'][at:at + 600].split())}...")
            if len(out) >= most:
                break
    return out


def of_visit(pid, visit_id):
    """Lines about everything that was part of a visit."""
    return [line(r) for r in store.connected(store.listed(pid)) if r["visit_id"] == visit_id]


def history(pid, name):
    """The tests (store.series) whose name has all these words, or all of a panel, such as "EKG"."""
    words = str(name or "").lower().split()
    tests, _ = together.tests(pid, store.listed(pid))
    for t in tests:     # a line names the record that something is in
        for k in ("points", "plot"):
            t[k] = [{**p, "id": p.get("of", p["id"])} for p in t[k]]
    exact = [t for t in tests if t["name"].lower() == " ".join(words)] or [t for t in tests if t["panel"] and t["panel"] == (
        "EKG" if ekg.is_one(name) else next((x["panel"] for x in tests if x["panel"].lower() == " ".join(words)), None))]
    return exact or [t for t in tests if all(w in " ".join(p["title"] for p in t["points"]).lower() for w in words)]
