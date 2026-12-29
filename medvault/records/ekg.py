"""The values of an EKG. Every hospital writes their names its own way, and some only in the text of the report."""
import re

# what it is called here, how it is written, what it is. The usual values are those for adults at rest.
VALUES = [(name, re.compile(written, re.I), about) for name, written, about in (
    ("Ventricular rate", r"\bvent(?:ricular|\.)?\s*rate|\bheart rate|\bhr\b", "How often the lower chambers of the heart beat in a minute: the pulse. In adults at rest usually 60 to 100."),
    ("Atrial rate", r"\batrial\s*rate", "How often the upper chambers beat in a minute. Usually the same as the ventricular rate."),
    ("PR interval", r"\bp\s?-?\s?r\b(?!.*\bax[ei]s)", "How long the signal takes from the upper to the lower chambers. In adults usually 120 to 200 ms."),
    ("QRS duration", r"\bqrs\b(?!.*\bax[ei]s)", "How long the signal takes to spread through the lower chambers. In adults usually below 120 ms."),
    ("QTc interval", r"\bq\s?-?\s?t\s?-?c[bfh]?\b|\bcorrected q\s?-?t\b", "The QT interval, corrected for how fast the heart was beating. In adults usually below about 450 ms for men and 460 ms for women."),
    ("QT interval", r"\bq\s?-?\s?t\b", "How long the lower chambers take to beat and recover. It gets shorter when the heart beats faster, so doctors look at the QTc."),
    ("RR interval", r"\br\s?-?\s?r\b", "The time from one heartbeat to the next."),
    ("P axis", r"\bp\b.*\baxis", "The direction in which the signal travels through the upper chambers."),
    ("R axis", r"\b(?:r|qrs)\b.*\baxis", "The direction in which the signal travels through the lower chambers."),
    ("T axis", r"\bt\b.*\baxis", "The direction in which the lower chambers recover."))]
ABOUT = {name: about for name, _, about in VALUES}
ORDER = {name: i for i, name in enumerate(ABOUT)}
_IS = re.compile(r"\be[ck]g\b|electrocardio|\b12.?lead\b", re.I)
_AFTER = r"(?:interval|int\.?|duration|dur\.?|calculation|calc\.?|axis|\([a-z]+\)|[\s:=)])*(-?\d+(?:\.\d+)?)\b(?!\s*/)\s*(ms(?:ec)?|bpm|deg(?:rees)?)?"


def is_one(title):
    return bool(_IS.search(str(title or "")))


def name_of(title, panel=""):
    """What a value of an EKG is called here, "" if it isn't one. Without the panel only what nothing else is called."""
    title = str(title or "")
    if "/" in title:
        return ""       # "QT/QTc" are two
    found = next((name for name, written, _ in VALUES if written.search(title)), "")
    if found and not is_one(panel) and not re.search(r"\bq\s?-?t|qrs|\baxis|interval|ventricular|vent\.|atrial", title, re.I):
        return ""
    return found


def read(text):
    """[(name, value, unit)] that are written in a report as a name and its number; not those in a sentence."""
    out = {}
    pair = re.search(r"\bqt\s*/\s*qtc[bfh]?\b[^\d\n]{0,20}(\d+)\s*/\s*(\d+)", text, re.I)
    axes = re.search(r"\bp\W{0,3}r\W{0,3}t\s+ax[ei]s\W{0,5}?(-?\d+)[\s,/]+(-?\d+)[\s,/]+(-?\d+)", text, re.I)
    if pair:
        out |= {"QT interval": (pair[1], "ms"), "QTc interval": (pair[2], "ms")}
    if axes:
        out |= {"P axis": (axes[1], "degrees"), "R axis": (axes[2], "degrees"), "T axis": (axes[3], "degrees")}
    for name, written, _ in VALUES:
        how = written.pattern.replace(r"(?!.*\bax[ei]s)", "").replace(".*", r"[ -]?(?:wave)?[ -]?")
        m = name not in out and re.search(f"(?:{how}){_AFTER}", text, re.I)
        if m:
            out[name] = (m[1], m[2] or ("degrees" if "axis" in name else "bpm" if "rate" in name else "ms"))
    return [(name, *out[name]) for name in ORDER if name in out]
