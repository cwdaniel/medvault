"""Whose scans are on a disc: comparing what it says about the patient with what is known about a person."""
import itertools
import random
from pathlib import Path

import pytest

from medvault import db, importer
from medvault.profiles import disc, store as profile_store
from medvault.profiles.access import Viewer
from medvault.profiles.disc import Patient, birth_date, same_name, verdict
from people import add_login, share

JOHN = Patient("DOE JOHN", "19550302")
HERE = Viewer(None, everyone=True)          # whoever is at this PC, with login off


@pytest.mark.parametrize("a,b,same", [("DOE^JOHN^^^", "Doe, John", True), ("doe^john^a", "DOE JOHN", True),
    ("MÜLLER^JÖRG", "Muller Jorg", True), ("DOE^JOHN", "DOE^JANE", False), ("", "DOE^JOHN", False),
    ("JOHN DOE", "DOE^JOHN", True), ("O'BRIEN^ANN", "OBRIEN ANN", True), ("SMITH-JONES^ANN", "Smith Jones, Ann", True),
    ("DOE^JOHN", "DOE", False), ("DOE", "DOE^JOHN", False), ("DOE^JOHN^MARK", "DOE^JOHN", False),
    ("WEIß^ANN", "WEISS^ANN", True), ("DOE^JOHN 2", "DOE^JOHN", False),
    ("", "", False), ("^^", "^", False), ("123", "123", False), ("X^Y", "X^Z", False), ("A", "A", False),
    ("王^伟", "王 伟", True), ("王^伟", "王^芳", False),
    # only an initial or a number tells these apart
    ("DOE^BABY BOY^A", "DOE^BABY BOY^B", False), ("DOE^BABY GIRL^A", "DOE^BABY GIRL^B", False), ("DOE^TWIN 1", "DOE^TWIN 2", False),
    ("DOE^JOHN^A", "DOE^JOHN^B", False), ("PATIENT^001", "PATIENT^002", False), ("ANON001", "ANON002", False),
    ("DOE^TWIN1A", "DOE^TWIN1B", False), ("WARD 1 BED 2", "WARD 2 BED 1", False), ("DOE^TWIN Ⅱ", "DOE^TWIN Ⅲ", False),
    ("DOE^TWIN １", "Twin 1, Doe", True), ("ANON001", "anon 001", True), ("PATIENT^001", "PATIENT^1", False),
    # one of them leaves out an initial, or a number
    ("DOE^JOHN^A B", "DOE^JOHN^B", True), ("DOE^JOHN^A B", "DOE^JOHN", True), ("DOE^JOHN^A B", "DOE^JOHN^B C", False),
    ("A^JOHN DOE", "DOE^JOHN^A", True), ("DOE^TWIN 1", "DOE^TWIN", False), ("ANON001", "ANON", False)])
def test_same_name(a, b, same):
    assert same_name(a, b) is same and same_name(b, a) is same


@pytest.mark.parametrize("text, date", [
    ("19550302", "19550302"), ("1955-03-02", "19550302"), ("1955.03.02", "19550302"), (" 19550302 ", "19550302"),
    ("20000229", "20000229"), ("20010229", ""), ("19551302", ""), ("19550230", ""), ("00000000", ""), ("19550000", ""),
    ("00010101", ""), ("29990101", ""), ("1955", ""), ("195503", ""), ("195503021", ""), ("1955/03/02", ""), ("", ""),
    (None, ""), ("March 1955", ""), ("19550302-19560302", ""), ("١٩٥٥٠٣٠٢", "")])
def test_an_impossible_birth_date_counts_as_none(text, date):
    assert birth_date(text) == date


def _known(birth="", names=(), **more):
    return {"birth": birth, "names": set(names), "has_scans": bool(names), **more}


def test_verdict_table():
    """The spec's table, row by row, and what it leaves open."""
    # birth dates match, whatever the names
    assert verdict(JOHN, _known("19550302")) == "ok"
    assert verdict(JOHN, _known("19550302", ["ROE JANE"])) == "ok"
    assert verdict(Patient("", "19550302"), _known("19550302", ["DOE JOHN"])) == "ok"
    # ... and differ
    assert verdict(JOHN, _known("19550303")) == "ask"
    assert verdict(JOHN, _known("19550303", ["DOE JOHN"])) == "ask"
    # one of them has no birth date: the names on earlier scans
    assert verdict(JOHN, _known("", ["ROE JANE", "Doe, John"])) == "ok"
    assert verdict(JOHN, _known("", ["ROE JANE"])) == "ask"
    assert verdict(Patient("DOE JOHN", ""), _known("19550302", ["DOE JOHN"])) == "ok"
    assert verdict(Patient("DOE JANE", ""), _known("19550302", ["DOE JOHN"])) == "ask"
    assert verdict(Patient("", "19550302"), _known("", ["DOE JOHN"])) == "ask"
    # ... and nothing to compare with
    assert verdict(JOHN, _known()) == "ask"
    assert verdict(Patient("DOE JOHN", ""), _known("19550302")) == "ask"
    # the disc says nothing
    assert verdict(Patient("", ""), _known()) == "unnamed"
    assert verdict(Patient("", ""), _known("19550302", ["DOE JOHN"])) == "unnamed"
    # ... or could be several patients of one study
    assert verdict(Patient("", "", "1.2.3"), _known("19550302", ["DOE JOHN"])) == "ask"
    assert verdict(Patient("DOE JOHN", "", "1.2.3"), _known("", ["DOE JOHN"])) == "ask"
    # somebody else here was born that day too
    assert verdict(JOHN, _known("19550302", ["DOE JIM"], twin=True)) == "ask"
    assert verdict(JOHN, _known("19550302", ["DOE JIM", "DOE JOHN"], twin=True)) == "ok"
    assert verdict(JOHN, _known("19550302", twin=True)) == "ask"
    assert verdict(Patient("", "19550302"), _known("19550302", ["DOE JOHN"], twin=True)) == "ask"
    assert verdict(JOHN, _known("19550303", ["DOE JOHN"], twin=True)) == "ask"
    # ... so the name has to be one they had before, to the letter and the number, and none that could be the other's
    one, two, neither = Patient("DOE TWIN A", "19550302"), Patient("DOE TWIN B", "19550302"), Patient("DOE TWIN", "19550302")
    twins = _known("19550302", ["DOE TWIN A"], twin=True, twin_names={"DOE TWIN B"})
    assert [verdict(p, twins) for p in (one, two, neither)] == ["ok", "ask", "ask"]
    assert [verdict(p._replace(birth=""), twins) for p in (one, two, neither)] == ["ok", "ask", "ask"]
    assert verdict(Patient("Twin, Doe A.", ""), twins) == "ok"
    assert verdict(one, twins | {"twin_names": {"DOE TWIN"}}) == "ask" == verdict(one, twins | {"names": {"DOE TWIN"}})
    assert verdict(neither, twins | {"names": {"DOE TWIN"}, "twin_names": {"DOE TWIN"}}) == "ask"


# ---- what is known about somebody ---------------------------------------------------------------------

def _person(dob="", scans=(), creator=None):
    """scans: (name, birth date) on each earlier one."""
    pid = profile_store.create_profile("Nick", creator, {"dob": dob})
    for n, (name, birth) in enumerate(scans):
        db.upsert_study(f"{pid}.{n}", profile_id=pid, patient_name=name, patient_birth=birth)
    return pid


@pytest.mark.parametrize("dob, scans, birth, names", [
    ("", [], "", set()),
    ("1955-03-02", [], "19550302", set()),
    ("1955-03-02", [("DOE JOHN", "19991231")], "19550302", {"DOE JOHN"}),       # what they typed in comes first
    ("", [("DOE JOHN", "19550302"), ("Doe, John", None), ("DOE JOHN", "")], "19550302", {"DOE JOHN", "Doe, John"}),
    ("", [("DOE JOHN", "00000000")], "", {"DOE JOHN"}),
    # scans of two people: nothing on them says who this is
    ("", [("DOE JOHN", "19550302"), ("ROE JANE", "19800101")], "", set()),
    ("", [("DOE JOHN", "19550302"), ("DOE JOHN", "19550303"), ("DOE JOHN", None)], "", set()),
    ("1955-03-02", [("DOE JOHN", "19550302"), ("ROE JANE", "19800101")], "19550302", {"DOE JOHN", "ROE JANE"}),
    ("sometime in 1955", [("DOE JOHN", "19550302")], "19550302", {"DOE JOHN"}),
    ("", [("", None), (None, None)], "", set()),
])
def test_what_is_known_about_somebody(mv, dob, scans, birth, names):
    known = disc.known(_person(dob, scans), HERE)
    assert {k: known[k] for k in ("birth", "names", "has_scans")} == {
        "birth": birth, "names": names, "has_scans": bool(scans)}


def test_the_name_in_medvault_never_counts(mv):
    pid = profile_store.create_profile("DOE JOHN", None)
    assert disc.known(pid, HERE)["names"] == set() and verdict(JOHN, disc.known(pid, HERE)) == "ask"


def test_twins(mv):
    """Only somebody the login that imports may open counts, whoever added them. Of anybody else it isn't told."""
    mine, theirs = add_login("mine"), add_login("theirs")
    john = _person("1955-03-02", creator=mine)
    share(john, theirs)
    said = lambda login, patient=JOHN: verdict(patient, disc.known(john, Viewer(login)))
    assert said(mine) == said(theirs) == "ok"
    _person("1955-03-02")                                    # nobody can open them
    _person("1955-03-03", creator=mine)
    assert said(mine) == said(theirs) == "ok"
    _person("", [("DOE JIM", "19550302")], creator=mine)     # their date is known from a scan
    assert (said(mine), said(theirs)) == ("ask", "ok")
    share(_person("1955-03-02", creator=mine), theirs)
    assert said(mine) == said(theirs) == "ask"
    db.upsert_study("earlier", profile_id=john, patient_name="DOE JOHN")
    assert said(mine) == said(theirs) == "ok"
    assert said(mine, Patient("DOE JIM", "19550302")) == "ask"


def test_the_names_of_a_twin(mv):
    """Only of somebody born that day whom the login may open."""
    mine = add_login("mine")
    emma = _person("2024-01-01", [("DOE GIRL A", "20240101")], creator=mine)
    _person("", [("DOE GIRL B", "20240101"), ("DOE GIRL", ""), (None, "20240101")], creator=mine)
    _person("2024-01-01", [("DOE GIRL C", None)])
    _person("2024-01-02", [("DOE GIRL D", None)], creator=mine)
    assert disc.known(emma, Viewer(mine))["twin_names"] == {"DOE GIRL B", "DOE GIRL"}
    assert disc.known(emma, HERE)["twin_names"] == {"DOE GIRL B", "DOE GIRL", "DOE GIRL C"}
    assert disc.known(emma, Viewer(add_login("theirs")))["twin_names"] == set()


def test_a_twin_that_is_only_shared_counts_too(mv):
    """Said to somebody who has one of the two themselves."""
    mine, theirs = add_login("mine"), add_login("theirs")
    john, jim = _person("1955-03-02", creator=mine), _person("1955-03-02", creator=theirs)
    assert verdict(JOHN, disc.known(john, Viewer(mine))) == "ok"
    share(jim, mine)
    assert verdict(JOHN, disc.known(john, Viewer(mine))) == "ask"


def test_twins_without_login(mv):
    """Whoever is at this PC may open everybody, whoever added them."""
    first, second = _person("1955-03-02"), _person("1955-03-02", creator=add_login("before"))
    assert verdict(JOHN, disc.known(first, HERE)) == verdict(JOHN, disc.known(second, HERE)) == "ask"


def test_nobody_goes_in_unasked_with_somebody_else():
    """All sorts of folders and people. Two whose names or birth dates contradict each other only go in together if
    the person has scans with both of the names."""
    chance = random.Random(11)
    names = ["", "DOE JOHN", "Doe John", "DOE JOHN A", "DOE JOHN B", "DOE JOHN 1", "ROE JANE", "1234"]
    births = ["", "", "19850101", "19550302"]
    together = 0
    for _ in range(3000):
        scans = [importer.ScanFile(Path(str(n)), f"5.{chance.randint(1, 4)}", "5", str(n), Patient(chance.choice(names), chance.choice(births)))
                 for n in range(chance.randint(2, 6))]
        written = {p: {f.patient.name or p.name for f in files} for p, files in importer._by_patient(scans).items()}
        known = {"birth": chance.choice(births), "names": set(chance.sample(names[1:], chance.randint(0, 2))), "twin": False, "twin_names": set()}
        unasked = [p for p in written if p not in disc.to_ask(written, known)]
        for a, b in itertools.combinations(unasked, 2):
            if (a.birth and b.birth and a.birth != b.birth) or any(m and n and m != n and not same_name(m, n) for m in written[a] for n in written[b]):
                together += 1
                assert all(any(n.casefold() == k.casefold() for k in known["names"]) for n in written[a] | written[b]), (written, known)
    assert together
