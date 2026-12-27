"""Whose scans are on a disc? What it says about the patient, next to what MedVault knows about the person
they are being imported for. When that doesn't settle it, somebody is asked (jobs.py)."""
import re
import unicodedata
from datetime import date
from typing import Literal, NamedTuple

from .. import db
from . import store


class Patient(NamedTuple):
    """As the disc has them. Birth date "YYYYMMDD"; "" for what it doesn't say."""
    name: str
    birth: str


def birth_date(text) -> str:
    """A date as discs ("19550302") or health info ("1955-03-02") have it, as "YYYYMMDD". "" if it can't be
    somebody's birth date: programs that don't know it fill in all sorts of things."""
    m = re.fullmatch(r"([0-9]{4})([-.]?)([0-9]{2})\2([0-9]{2})", str(text or "").strip())
    try:
        born = date(int(m[1]), int(m[3]), int(m[4])) if m else None
    except ValueError:
        return ""
    return born.strftime("%Y%m%d") if born and date(1850, 1, 1) <= born <= date.today() else ""


def _parts(name):
    """The words of a name, without accents, capitals and initials. (A single letter is a whole name in
    scripts without capitals, such as Chinese.)"""
    plain = unicodedata.normalize("NFKD", re.sub("['’`]", "", name)).casefold()
    words = re.findall(r"[^\W\d_]+", "".join(ch for ch in plain if not unicodedata.combining(ch)))
    return {w for w in words if len(w) > 1 or w == w.upper()}


def same_name(a: str, b: str) -> bool:
    """Discs write one name in many ways: DOE^JOHN^A, Doe, John."""
    return bool(_parts(a)) and _parts(a) == _parts(b)


def _births(pid, scans):
    """Theirs from their health info, else all that are on their scans."""
    typed = birth_date(store.get_info(pid)["dob"])
    return {typed} if typed else {birth_date(s["patient_birth"]) for s in scans} - {""}


def _scans(pid):
    return db.rows("SELECT patient_name, patient_birth FROM studies WHERE profile_id=?", (pid,))


def known(pid: int) -> dict:
    """What there is to compare a disc with. Not their name in MedVault, which is a nickname. twin: somebody
    else added by the same login was born that day too, so the date alone doesn't tell them apart."""
    scans = _scans(pid)
    births = _births(pid, scans)
    birth = births.pop() if len(births) == 1 else ""      # several: scans of more than one person
    others = db.rows("SELECT id FROM profiles WHERE id<>? AND creator_login_id IS "
                     "(SELECT creator_login_id FROM profiles WHERE id=?)", (pid, pid))
    return {"birth": birth, "names": {s["patient_name"] for s in scans if s["patient_name"]},
            "has_scans": bool(scans),
            "twin": any(birth in _births(o["id"], _scans(o["id"])) for o in others)}


def verdict(patient: Patient, known: dict) -> Literal["ok", "ask", "unnamed"]:
    """May this patient's scans go to that person without asking? Birth dates decide if both have one, and
    otherwise the names on the person's earlier scans."""
    if not patient.name and not patient.birth:
        return "unnamed"
    if patient.birth and known["birth"]:
        if patient.birth != known["birth"]:
            return "ask"
        if not known.get("twin"):
            return "ok"
    return "ok" if any(same_name(patient.name, name) for name in known["names"]) else "ask"
