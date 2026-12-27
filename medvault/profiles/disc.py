"""Whose scans are on a disc? What it says about the patient, next to what MedVault knows about the person
they are being imported for. When that doesn't settle it, somebody is asked (jobs.py)."""
import re
import unicodedata
from datetime import date
from functools import lru_cache
from typing import Literal, NamedTuple

from .. import db
from . import access, store


class Patient(NamedTuple):
    """As the disc has them. Birth date "YYYYMMDD"; "" for what it doesn't say."""
    name: str
    birth: str
    study: str = ""     # for images that could be those of several patients: the study that names all of them


def birth_date(text) -> str:
    """A date as discs ("19550302") or health info ("1955-03-02") have it, as "YYYYMMDD". "" if it can't be
    somebody's birth date: programs that don't know it fill in all sorts of things."""
    m = re.fullmatch(r"([0-9]{4})([-.]?)([0-9]{2})\2([0-9]{2})", str(text or "").strip())
    try:
        born = date(int(m[1]), int(m[3]), int(m[4])) if m else None
    except ValueError:
        return ""
    return born.strftime("%Y%m%d") if born and date(1850, 1, 1) <= born <= date.today() else ""


@lru_cache(maxsize=10_000)      # on a disc with many names each is compared with all others
def _parts(name):
    """The words of a name, without accents, capitals and initials. (A single letter is a whole name in
    scripts without capitals, such as Chinese.)"""
    plain = unicodedata.normalize("NFKD", re.sub("['’`]", "", name)).casefold()
    words = re.findall(r"[^\W\d_]+", "".join(ch for ch in plain if not unicodedata.combining(ch)))
    return frozenset(w for w in words if len(w) > 1 or w == w.upper())


def same_name(a: str, b: str) -> bool:
    """Discs write one name in many ways: DOE^JOHN^A, Doe, John."""
    return bool(_parts(a)) and _parts(a) == _parts(b)


def one_spelling(patients) -> dict[Patient, Patient]:
    """Each of them as the first one with the same name (see same_name) and the same birth date is written."""
    first = {}
    return {p: first.setdefault((_parts(p.name) or p.name, p.birth), p) for p in patients}


def births_on_scans(pid: int) -> set[str]:
    """All that their scans have. Several: scans of more than one person."""
    return {birth_date(s["patient_birth"])
            for s in db.rows("SELECT patient_birth FROM studies WHERE profile_id=?", (pid,))} - {""}


def _births(pid):
    """Theirs from their health info, else all that are on their scans."""
    typed = birth_date(store.get_info(pid)["dob"])
    return {typed} if typed else births_on_scans(pid)


def known(pid: int, viewer: access.Viewer) -> dict:
    """What there is to compare a disc with. Not their name in MedVault, which is a nickname. And nothing at all
    if their scans have several birth dates and nobody has typed one in: whose is a new disc then?

    twin: somebody else was born that day too, so the date alone doesn't tell them apart. Only somebody whom the
    viewer, who started the import, may open: of anybody else they'd find out when that person was born."""
    names = [s["patient_name"] for s in db.rows("SELECT patient_name FROM studies WHERE profile_id=?", (pid,))]
    births = _births(pid)
    mixed = len(births) > 1
    birth = "" if mixed else "".join(births)
    others = [r["id"] for r in db.rows("SELECT id FROM profiles WHERE id<>?", (pid,))]
    return {"birth": birth, "names": set() if mixed else {name for name in names if name}, "has_scans": bool(names),
            "twin": any(birth in _births(other) for other in others if access.can_open(viewer, other))}


def verdict(patient: Patient, known: dict) -> Literal["ok", "ask", "unnamed"]:
    """May this patient's scans go to that person without asking? Birth dates decide if both have one, and
    otherwise the names on the person's earlier scans."""
    if patient.study:
        return "ask"
    if not patient.name and not patient.birth:
        return "unnamed"
    if patient.birth and known["birth"]:
        if patient.birth != known["birth"]:
            return "ask"
        if not known.get("twin"):
            return "ok"
    return "ok" if any(same_name(patient.name, name) for name in known["names"]) else "ask"
