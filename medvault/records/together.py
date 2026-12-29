"""Results that belong together: which panel a test is part of, and the results that hospitals send as something else."""
import re
from collections import Counter

from .. import db
from . import ekg, scores, store

# Hospitals call the same panel differently
_PANELS = [(name, re.compile(written, re.I)) for name, written in (
    ("Blood count", r"\bcbc\b|blood count|hemogram"), ("Metabolic panel", r"metabolic|\b[bc]mp\b|electrolytes|renal function"),
    ("Cholesterol", r"lipid|cholesterol"), ("Thyroid", r"thyroid|\btsh\b|\bfree t[34]\b"), ("Liver", r"\bhepatic\b|\bliver\b"),
    ("Iron", r"\biron\b|ferritin"), ("Urine test", r"urinalysis"))]
_LINE = re.compile(r"^- (.+?): ([<>]?-?\d[\d.,]*)(?: ([^(\n]+?))?(?: \(normal ([^)\n]+)\))?$", re.M)
_NAMED = re.compile(r"(.+): ([<>]?-?\d[\d.,]*)\s*(.*)")


def _known(name):
    return "EKG" if ekg.is_one(name) else next((panel for panel, written in _PANELS if written.search(name)), "")


def panel(test):
    """What a test (store.series) is shown with; "" if it is on its own."""
    if test["kind"] == "vital":
        return "Vital signs"
    if test["name"] in ekg.ABOUT:
        return "EKG"
    named = [_known(x) or x for p in reversed(test["points"]) if (x := str(p["data"].get("panel") or "").strip())]
    if named:
        n = Counter(x.lower() for x in named).most_common(1)[0][0]
        return next(x for x in named if x.lower() == n)
    return _known(test["name"])


def measures(pid, rows):
    """The intervals of an EKG and what else a report measured, which come as lines of its text or as findings of their
    own, and the totals of questionnaires: each as a result like those of a lab. rows: all of a person's records.
    `of` is the record it is in; its own id is below 0."""
    texts = {r["id"]: r["body"] for r in db.rows(
        "SELECT id, title, body FROM records WHERE profile_id=? AND (kind='test' OR kind='other' AND body LIKE '%Reference range:%')", (pid,))
        if "## Measurements\n" in r["body"] or "Reference range:" in r["body"] or ekg.is_one(r["title"])}
    there = {(r["date"], ekg.name_of(r["title"], r["data"].get("panel")) or r["title"].lower(), r["data"].get("num")) for r in rows if r["kind"] in store.NUMBERS}
    findings = [(r, m) for r in rows if r["kind"] == "other" and (m := _NAMED.fullmatch(r["title"]))]
    ekg_days = {r["date"] for r, m in findings if ekg.name_of(m[1])}
    out = []

    def add(r, n, title, value, unit, normal, panel):
        title = ekg.name_of(title, panel) or title
        data = store.measured({"value": value, "unit": (unit or "").strip(), "range": normal or "", "panel": panel, "flag": ""})
        key = (r["date"], title if title in ekg.ABOUT else title.lower(), data["num"])
        if data["num"] is None or not r["date"] or key in there:
            return
        there.add(key)
        out.append({**r, "id": -(r["id"] * 1000 + n), "of": r["id"], "kind": "lab", "title": title, "body": "", "data": data})

    for r in rows:
        if r["kind"] == "test" and r["id"] in texts:
            text = texts[r["id"]]
            found = [(m[1], m[2], m[3], m[4]) for m in _LINE.finditer(text.partition("## Measurements\n")[2])]
            if ekg.is_one(r["title"]):
                had = {ekg.name_of(f[0], "EKG") for f in found}
                found += [(*f, "") for f in ekg.read(text) if f[0] not in had]
            for n, f in enumerate(found[:900]):
                add(r, n, *f, r["title"])
    for r, m in findings:
        if (score := scores.meaning(r)):
            add(r, 0, score.partition(":")[0], m[2], "", "", "Questionnaires")
        elif ekg.name_of(m[1], "EKG" if r["date"] in ekg_days else ""):
            add(r, 0, m[1], m[2], m[3], _normal(texts.get(r["id"], "")), "EKG")
    return out


def _normal(text):
    """The reference range as it is written down with a finding (mychart/extras.py)."""
    said = next((x for x in text.split("\n") if x.startswith("Reference range:")), "")
    low, high = (re.search(rf"{k}: (-?[\d.]+)", said) for k in ("low", "high"))
    if low and high:
        return f"{low[1]} - {high[1]}"
    return f">={low[1]}" if low else f"<={high[1]}" if high else said.removeprefix("Reference range:").strip()[:60]


def tests(pid, rows):
    """(the tests of store.series, also with what measures() found, each with its panel and what it is; those measures)"""
    more, names = measures(pid, rows), {}
    found = store.series(rows + more)
    for t in found:
        p = panel(t)
        t["panel"], t["about"] = names.setdefault(p.lower(), p), ekg.ABOUT.get(t["name"], "")
    return sorted(found, key=lambda t: ekg.ORDER.get(t["name"], 0)), more
