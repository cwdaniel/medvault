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


class _Parts(NamedTuple):
    words: frozenset
    numbers: tuple
    initials: frozenset


@lru_cache(maxsize=10_000)      # on a disc with many names each is compared with all others
def _parts(name):
    """What a name is made of, without accents and capitals. A number can be stuck to a word (ANON001). A single
    letter is an initial, but a whole name in scripts without capitals, such as Chinese."""
    plain = unicodedata.normalize("NFKD", re.sub("['’`]", "", name)).casefold()
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch))
    words = frozenset(re.findall(r"[^\W\d_]+", plain))
    initials = frozenset(w for w in words if len(w) == 1 and w != w.upper())
    return _Parts(words - initials, tuple(re.findall(r"\d+", plain)), initials)


def same_name(a: str, b: str) -> bool:
    """Discs write one name in many ways: DOE^JOHN^A, Doe, John. An initial can be left out. But with another one,
    or another number, it is somebody else: twins are often DOE^BABY BOY^A and ^B, or DOE^TWIN 1 and 2."""
    a, b = _parts(a), _parts(b)
    return (bool(a.words) and (a.words, a.numbers) == (b.words, b.numbers)
            and (a.initials <= b.initials or b.initials <= a.initials))


def one_name(names) -> bool:
    """Can all of these be one name? DOE JOHN fits both DOE JOHN A and DOE JOHN B, but those are two people."""
    names = sorted(names, key=lambda name: len(_parts(name).initials))
    return all(same_name(a, b) for a, b in zip(names, names[1:]))


def one_spelling(patients) -> dict[Patient, Patient]:
    """Two ways to write one name, with the same birth date, are one patient: {each: the shortest of them}. A name
    that fits two others who are not each other could be either's, so it stays by itself."""
    alike, one = {}, {}
    for p in dict.fromkeys(patients):
        parts = _parts(p.name)
        alike.setdefault((parts[:2] if parts.words else p.name, p.birth), []).append(p)
    for group in alike.values():
        group.sort(key=lambda p: (len(_parts(p.name).initials), p.name))
        fitting = {p: [q for q in group if q == p or same_name(p.name, q.name)] for p in group}
        sure = {p for p in group if one_name(q.name for q in fitting[p])}
        for p in group:
            one[p] = next(q for q in fitting[p] if p in sure and q in sure or _parts(p.name) == _parts(q.name))
    return one


def fullest(names, default) -> str:
    """The one of these ways to write a name that has the most initials."""
    return min(names, key=lambda name: (-len(_parts(name).initials), name), default=default)


def births_on_scans(pid: int) -> set[str]:
    """All that their scans have. Several: scans of more than one person."""
    return {birth_date(s["patient_birth"])
            for s in db.rows("SELECT patient_birth FROM studies WHERE profile_id=?", (pid,))} - {""}


def _births(pid):
    """Theirs from their health info, else all that are on their scans."""
    typed = birth_date(store.get_info(pid)["dob"])
    return {typed} if typed else births_on_scans(pid)


def _names(pid):
    """The name on each of their scans."""
    return [s["patient_name"] for s in db.rows("SELECT patient_name FROM studies WHERE profile_id=?", (pid,))]


def known(pid: int, viewer: access.Viewer) -> dict:
    """What there is to compare a disc with. Not their name in MedVault, which is a nickname. And nothing at all
    if their scans have several birth dates and nobody has typed one in: whose is a new disc then?

    twin: somebody else was born that day too, so the date alone doesn't tell them apart. twin_names are those on
    their scans. Only somebody whom the viewer, who started the import, may open: of anybody else they'd find out
    when that person was born."""
    names = _names(pid)
    births = _births(pid)
    mixed = len(births) > 1
    birth = "" if mixed else "".join(births)
    others = [r["id"] for r in db.rows("SELECT id FROM profiles WHERE id<>?", (pid,))]
    twins = [other for other in others if access.can_open(viewer, other) and birth in _births(other)]
    return {"birth": birth, "names": set() if mixed else {name for name in names if name}, "has_scans": bool(names),
            "twin": bool(twins), "twin_names": {name for twin in twins for name in _names(twin) if name}}


def verdict(patient: Patient, known: dict) -> Literal["ok", "ask", "unnamed"]:
    """May this patient's scans go to that person without asking? Birth dates decide if both have one, and
    otherwise the names on the person's earlier scans. With a twin it has to be one of those names to the initial,
    and none that could be the twin's."""
    if patient.study:
        return "ask"
    if not patient.name and not patient.birth:
        return "unnamed"
    if patient.birth and known["birth"]:
        if patient.birth != known["birth"]:
            return "ask"
        if not known.get("twin"):
            return "ok"
    fitting = [name for name in known["names"] if same_name(patient.name, name)]
    if known.get("twin"):
        fitting = [name for name in fitting if _parts(patient.name) == _parts(name)
                   and not any(same_name(patient.name, other) for other in known.get("twin_names", ()))]
    return "ok" if fitting else "ask"


def to_ask(written: dict[Patient, set[str]], known: dict) -> list[Patient]:
    """The patients of a folder somebody has to say whose they are. `written` has every way the name of each is written
    in it, and all have to be settled: John can be John B, whose folder this is for, but not if some images say John A.

    And no import gives one person the scans of two people without a question. If both would go in, by date or by name,
    each is the other's twin, whether MedVault knows them or not. Who is asked about anyway changes nothing for the rest."""
    def asks(patient, known):
        return any(verdict(patient._replace(name=name), known) == "ask" for name in written[patient])

    def with_twins(patient):
        beside = _twins_beside(patient, written, unasked)
        return known | {"twin": True, "twin_names": {name for p in beside for name in written[p]}} if beside else known

    unasked = {p for p in written if not asks(p, known)}
    return [p for p in written if p not in unasked or asks(p, with_twins(p))]


def _twins_beside(patient, written, unasked):
    """Whom in the folder this one could be taken for. DOE JOHN next to DOE JOHN A and DOE JOHN B, or next to a father
    and a son of that name, could be either: then it's both, asked about or not. And so could one without a name be."""
    different, fitting = [], []
    for p in written:
        if not _one_person([patient, p], written):
            different.append(p)
        elif p != patient and (patient.name and p.name or patient.birth == p.birth):      # else they have nothing in common
            fitting.append(p)
    return [p for p in different if p in unasked] + ([] if _one_person(fitting, written) else fitting)


def _one_person(patients, written):
    """Could these all be the same? Yes, if neither their names nor their birth dates contradict each other."""
    return (len({p.birth for p in patients} - {""}) < 2
            and one_name({name for p in patients for name in written[p]} - {""}))
