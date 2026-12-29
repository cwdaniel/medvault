"""Records that only point to a result: "SCREENING: See PHQ-9 flowsheet". This finds the result itself
among the other records, and says what the number of a common questionnaire stands for. Nothing here asks the AI."""
import re
from datetime import date

# name, how it is written, the highest score, and what each part of the scale is called by those who made it
KNOWN = (
    ("PHQ-9", re.compile(r"\bphq\W{0,2}9\b|patient health questionnaire\W{0,3}9\b", re.I), 27,
     ((4, "none to minimal"), (9, "mild"), (14, "moderate"), (19, "moderately severe"), (27, "severe"))),
    ("PHQ-2", re.compile(r"\bphq\W{0,2}2\b|patient health questionnaire\W{0,3}2\b", re.I), 6, ((2, "negative screen"), (6, "positive screen"))),
    ("GAD-7", re.compile(r"\bgad\W{0,2}7\b|generali[sz]ed anxiety disorder\W{0,3}7\b", re.I), 21,
     ((4, "minimal"), (9, "mild"), (14, "moderate"), (21, "severe"))),
)
POINTS = re.compile(r"\bsee\b[^.\n]{0,60}\b(flow\s?sheets?|results?|reports?|notes?|scan\w*|attach\w*|media|chart|documents?|below|comments?|tab)\b", re.I)
NEAR = 14       # days between the two


def _number(r):
    """The score in a record: "PHQ-9 Total Score: 4", or a result of its own."""
    said = str(r["data"].get("value") or (r["title"].rsplit(":", 1)[1] if ":" in r["title"] else ""))
    m = re.match(r"\s*(\d{1,2})(?:\.0+)?\s*(?:/\s*\d+|points?|\{?score\}?)?\s*$", said, re.I)
    return int(m[1]) if m else None


def meaning(r):
    """"PHQ-9: 4 of 27, none to minimal" of a record that is the total of a questionnaire, else ""."""
    for name, written, top, scale in KNOWN:
        if written.search(r["title"]):
            n = _number(r)
            # without the word, it can be the answer to one of its questions
            if n is None or n > top or not re.search(r"\b(total|score)\b", r["title"], re.I) and not re.fullmatch(r"\W*", written.sub("", r["title"].split(":")[0])):
                return ""
            return f"{name}: {n} of {top}, {next(word for most, word in scale if n <= most)}"
    return ""


def _apart(a, b):
    try:
        return abs((date.fromisoformat(a["date"]) - date.fromisoformat(b["date"])).days)
    except ValueError:
        return 9999


def pointers(rows):
    """{id: {asked, text, records}} of those that only point somewhere. rows: all of a person's (store.connected). text is
    what was found there, "" if it isn't among the records."""
    totals = [(r, m) for r in rows if (m := meaning(r))]
    out = {}
    for r in rows:
        said = str(r["data"].get("value") or "") if r["kind"] in ("lab", "vital") else f"{r['title']}\n{r['body'] if len(r['body']) < 300 else ''}"
        if not POINTS.search(said):
            continue
        names = [k[0] for k in sorted((k for k in KNOWN if k[1].search(said)), key=lambda k: k[1].search(said).start())]
        found = []
        if names:
            for name in names:
                near = sorted((_apart(r, t), t["id"], m, t) for t, m in totals if m.startswith(name) and t["id"] != r["id"] and (
                    _apart(r, t) <= NEAR or r.get("visit_id") and r["visit_id"] == t.get("visit_id")))
                if near:
                    found.append((near[0][3], near[0][2]))
        elif r["kind"] in ("lab", "vital"):
            if r["body"].strip():       # "See note", and the note is right there
                out[r["id"]] = {"asked": r["title"], "text": " ".join(r["body"].split())[:300], "records": [r["id"]]}
                continue
        else:
            head = [w for w in re.findall(r"[a-z]{4,}", r["title"].split(":")[0].lower()) if w not in ("screening", "exam", "test")]
            found = [(t, t["title"]) for t in rows if head and t["id"] != r["id"] and _apart(r, t) <= 1 and all(w in t["title"].lower() for w in head)
                     and not POINTS.search(t["title"]) and (t["data"].get("value") or ":" in t["title"])][:3]
        out[r["id"]] = {"asked": " or ".join(names) or r["title"].split(":")[0].strip().capitalize()[:80], "records": [t["id"] for t, _ in found],
                        "text": "; ".join(f"{m} ({t['date']})" for t, m in found)}
    return out
