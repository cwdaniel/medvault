"""Imports: every person gets a copy of a scan of their own, and what is on a disc goes to the right one.

"It's there" and "it's gone" are read from the tables and the folders themselves."""
import itertools
import json
import logging
import os
import random
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY

import pytest

from helpers import burn, import_disc as store, in_use
from medvault import analysis, config, db, imaging, importer, jobs, removal, uploads, volume3d
from medvault.assistant import tools
from medvault.compare import pairing, prepare, volume
from medvault.profiles import move, store as profile_store
from medvault.profiles.access import Viewer
from medvault.profiles.disc import Patient, one_spelling, same_name
from medvault.tags import store as tag_store
from people import add_login, api_client, dump_all_tables, login_client, share, stored_files
from test_stranger import prepared, two_logins  # noqa: F401  (two people with everything, and their logins)

JOHN = {"name": "DOE^JOHN", "birth": "19550302"}
JANE = {"name": "ROE^JANE", "birth": "19800101", "study": "2.7.1", "series": "2.7.1.1"}
NOBODY = {"name": None, "birth": None}


@pytest.fixture(autouse=True)
def queues(monkeypatch):
    for name in ("_import_q", "_ai_q", "_compare_q", "_mesh_q"):
        monkeypatch.setattr(jobs, name, jobs.queue.Queue())
    monkeypatch.setattr(jobs, "_asking", {}, raising=False)


@pytest.fixture
def cd(tmp_path_factory):
    """A place for discs, outside MedVault's own folders."""
    return tmp_path_factory.mktemp("discs")


def rows(table):
    return db.rows(f"SELECT * FROM {table}")


def library():
    """The images there are, by folder in the library."""
    folders = [p.parent.relative_to(config.LIBRARY_DIR).as_posix() for p in config.LIBRARY_DIR.rglob("*.dcm")]
    return {f: folders.count(f) for f in folders}


def on_disk():
    """Everything MedVault keeps but the database, folders too, with what is in it."""
    return {p.relative_to(config.DATA_DIR).as_posix(): None if p.is_dir() else p.read_bytes()
            for p in config.DATA_DIR.rglob("*") if not p.name.startswith("medvault.db")}


def state():
    """All that is kept, apart from the lines about jobs."""
    return dump_all_tables(leave_out=("jobs", "sqlite_sequence")), on_disk()


def folder_of(series):
    return Path(db.one("SELECT path FROM series WHERE series_uid=?", (series,))["path"])


def images():
    """How many images there are of each study, by whose it is and the disc's identifier."""
    there = {(st["profile_id"], st["dicom_uid"]): sum(
        len(list(Path(r["path"]).glob("*.dcm"))) for r in db.rows("SELECT path FROM series WHERE study_uid=?", (st["study_uid"],)))
        for st in rows("studies")}
    return {study: n for study, n in there.items() if n}


def shown(series):
    """Which image is at each place: the disc's identifier of it, and which of its frames."""
    return [(importer.read_header(path).SOPInstanceUID, frame) for path, frame in imaging.get_index(series).entries]


# ---- what is on a disc ---------------------------------------------------------------------------------

def test_reading_a_folder(cd, monkeypatch):
    burn(cd / "A", **JOHN)
    burn(cd / "A", files="COPY", **JOHN)                   # the same images once more
    burn(cd / "B", name="DOE^JOHN^^", birth="1955.03.02", study="1.2.4", series="1.2.4.1", images=2)
    burn(cd / "C", **JANE)
    burn(cd / "D", name=None, birth="19551399", study="1.2.5")
    (cd / "readme.bin").write_bytes(b"not a scan" * 100)
    read, told, real = [], [], importer.read_header
    monkeypatch.setattr(importer, "read_header", lambda p: read.append(p) or real(p))
    found = importer.read_folder(cd, lambda *a: told.append(a))
    assert {p: len(files) for p, files in found.items()} == {
        Patient("DOE JOHN", "19550302"): 5, Patient("ROE JANE", "19800101"): 3, Patient("", ""): 3}
    assert len(read) == len(set(read)) == 15
    f = found[Patient("ROE JANE", "19800101")][0]
    assert f == (cd / "C" / "IM1", "2.7.1", "2.7.1.1", "2.7.1.1.1", Patient("ROE JANE", "19800101"))
    assert told == [(0, 15, "Reading file 1 of 15")]       # a name of a file can be somebody's name


FATHER, SON = Patient("DOE JOHN", "19550302"), Patient("DOE JOHN", "19850101")
SON_A, SON_B = Patient("DOE JOHN A", "19850101"), Patient("DOE JOHN B", "19850101")
A, B, BLANK = Patient("ROE JANE", "19800101"), Patient("POE JIM", "19900101"), Patient("", "")


@pytest.mark.parametrize("said, whose", [
    ([A, BLANK], {A: 4}),
    ([BLANK, A, BLANK], {A: 6}),
    ([A, B, BLANK], {A: 2, B: 2, Patient("", "", "5.1"): 2}),
    ([BLANK, BLANK], {BLANK: 4}),
    ([SON, Patient("DOE JOHN", "")], {SON: 4}),                         # else the name alone would make it his father's
    ([SON, Patient("DOE JOHN", ""), BLANK], {SON: 6}),
    ([SON, Patient("", "19850101")], {SON: 4}),
    ([FATHER, SON, Patient("DOE JOHN", "")], {FATHER: 2, SON: 2, Patient("DOE JOHN", "", "5.1"): 2}),
    ([A, Patient("DOE JOHN", "")], {A: 2, Patient("DOE JOHN", ""): 2}),
    ([SON, Patient("JOHN DOE A", "")], {SON: 4}),                       # the same name, written otherwise
    ([Patient("Doe John", ""), SON], {SON: 4}),
    ([SON, Patient("DOE JANE", "")], {SON: 2, Patient("DOE JANE", ""): 2}),
    ([SON, Patient("JOHN DOE A", "19850101"), BLANK], {Patient("JOHN DOE A", "19850101"): 6}),
    ([Patient("DOE JOHN", ""), Patient("Doe John", ""), BLANK], {Patient("DOE JOHN", ""): 6}),
    ([FATHER, SON, Patient("DOE JOHN", ""), Patient("Doe John", "")], {FATHER: 2, SON: 2, Patient("DOE JOHN", "", "5.1"): 4}),
    ([Patient("1234", "19850101"), Patient("1234", "")], {Patient("1234", "19850101"): 4}),     # no words to compare
    # with an initial more or less: which of them is it?
    ([SON, SON_A, SON_B], {SON: 2, SON_A: 2, SON_B: 2}),
    ([SON_A, SON_B, Patient("DOE JOHN", "")], {SON_A: 2, SON_B: 2, Patient("DOE JOHN", "", "5.1"): 2}),
    ([SON_A, SON_B, BLANK], {SON_A: 2, SON_B: 2, Patient("", "", "5.1"): 2}),
    ([SON, SON_A, SON_B, Patient("DOE JOHN", "")], {SON: 2, SON_A: 2, SON_B: 2, Patient("DOE JOHN", "", "5.1"): 2}),
    ([SON, Patient("DOE JOHN A", ""), BLANK], {SON: 6}),
    ([SON, Patient("DOE JOHN A", ""), Patient("DOE JOHN B", ""), BLANK],
     {SON: 2, Patient("DOE JOHN A", "", "5.1"): 2, Patient("DOE JOHN B", "", "5.1"): 2, Patient("", "", "5.1"): 2}),
    ([SON, SON_B, Patient("DOE JOHN A", "")], {SON_B: 4, Patient("DOE JOHN A", "", "5.1"): 2}),
    ([SON_A, Patient("DOE JOHN B", "")], {SON_A: 2, Patient("DOE JOHN B", ""): 2}),
    ([SON_B, Patient("DOE JOHN A B", "19850101"), Patient("DOE JOHN A", "")],
     {Patient("DOE JOHN A B", "19850101"): 4, Patient("DOE JOHN A", "", "5.1"): 2}),
    ([Patient("ROE JANE", ""), Patient("", "19900101"), BLANK],
     {Patient("ROE JANE", ""): 2, Patient("", "19900101"): 2, Patient("", "", "5.1"): 2}),
], ids=lambda v: "-".join(f"{p.name[:3]}{p.birth[:4]}" for p in v) if isinstance(v, list) else "")
def test_what_an_image_leaves_out_the_others_of_its_study_say(cd, said, whose):
    for n, (name, birth, _) in enumerate(said):
        burn(cd / str(n), study="5.1", series=f"5.1.{n}", images=2, name=name or None, birth=birth or None)
    burn(cd / "other", **NOBODY, study="5.2", series="5.2.1", images=1)        # says nothing about 5.1, nor that about it
    found = {p: len(files) for p, files in importer.read_folder(cd).items()}
    assert found == {**whose, BLANK: whose.get(BLANK, 0) + 1}


def test_an_image_that_is_there_with_and_without_a_name_counts_once(cd):
    burn(cd / "a", **JANE)
    burn(cd / "b", **JANE | NOBODY)
    assert {p: len(files) for p, files in importer.read_folder(cd).items()} == {A: 3}


def test_an_image_that_is_there_in_two_spellings_counts_once(cd):
    burn(cd / "a", **JANE)
    burn(cd / "b", **JANE | {"name": "Roe^Jane^X"})
    assert {p: len(files) for p, files in importer.read_folder(cd).items()} == {Patient("Roe Jane X", "19800101"): 3}


@pytest.mark.parametrize("birth", ["", "19850101"], ids=["no birth date", "one birth date"])
@pytest.mark.parametrize("studies", [("5.1", "5.1", "5.1"), ("5.1", "5.2", "5.3")], ids=["one study", "three"])
@pytest.mark.parametrize("order", itertools.permutations(range(3)), ids=str)
def test_a_name_that_fits_two_others_stays_by_itself(cd, order, studies, birth):
    """John could be John A or John B, who are two people."""
    for place, n in enumerate(order):
        burn(cd / str(place), study=studies[n], series=f"{studies[n]}.{n}", images=n + 1, birth=birth or None,
             name=("DOE^JOHN", "DOE^JOHN^A", "DOE^JOHN^B")[n])
    assert {p: len(files) for p, files in importer.read_folder(cd).items()} == {
        Patient("DOE JOHN", birth): 1, Patient("DOE JOHN A", birth): 2, Patient("DOE JOHN B", birth): 3}


@pytest.mark.parametrize("order", itertools.permutations(range(4)), ids=str)
def test_names_that_all_fit_are_one_patient_in_every_order(cd, order):
    for place, n in enumerate(order):
        burn(cd / str(place), study=f"5.{n}", series=f"5.{n}.1", images=1, name=("DOE^JOHN", "Doe^John", "DOE^JOHN^A", "DOE^A JOHN^B")[n])
    assert {p: len(files) for p, files in importer.read_folder(cd).items()} == {Patient("DOE A JOHN B", "19550302"): 4}


def test_nobody_ends_up_with_a_name_that_isnt_theirs():
    """All sorts of folders. Every image goes with those of its study that say more than it does, if they are all one
    patient. Else somebody is asked. And no two whose names contradict each other are ever in one line of the question."""
    chance = random.Random(7)
    names = ["", "DOE JOHN", "Doe John", "DOE JOHN A", "DOE JOHN B", "DOE JOHN A B", "DOE JOHN 1", "DOE JOHN 2", "1234"]
    fits = lambda a, b: a == b or same_name(a, b)
    one = lambda a, b: (not a.name or not b.name or fits(a.name, b.name)) and (not a.birth or not b.birth or a.birth == b.birth)
    says = lambda p: bool(p.name) + bool(p.birth)
    for _ in range(3000):
        scans = [importer.ScanFile(Path(str(n)), f"5.{chance.randint(1, 2)}", "5", str(n), Patient(chance.choice(names), chance.choice(
            ["", "", "19850101", "19550302"]))) for n in range(chance.randint(2, 6))]
        found = importer._by_patient(scans)
        line = {f.image: patient for patient, files in found.items() for f in files}
        assert sorted(line) == [f.image for f in scans]
        for patient, files in found.items():
            assert all(one(f.patient, g.patient) for f in files for g in files) and all(one(patient, f.patient) for f in files), scans
            assert patient.name in {f.patient.name for f in files} and patient.study in ("", files[0].study), scans
        for f in scans:
            more = [g for g in scans if g.study == f.study and says(g.patient) > says(f.patient) and one(f.patient, g.patient)
                    and (g.patient.name or not f.patient.name) and (g.patient.birth or not f.patient.birth)]
            if more and not line[f.image].study:
                assert line[f.image] in {line[g.image] for g in more}, scans
                assert all(one(g.patient, h.patient) for g in more for h in more), scans
        # whatever is read first, also with some of the images there twice and another name on the copy
        scans += [f._replace(patient=chance.choice(scans).patient) for f in chance.sample(scans, chance.randint(0, 2))]
        found, spelled = importer._by_patient(scans), one_spelling(f.patient for f in scans)
        chance.shuffle(scans)
        assert one_spelling(f.patient for f in scans) == spelled, scans
        assert {p: sorted(files) for p, files in importer._by_patient(scans).items()} == {p: sorted(files) for p, files in found.items()}, scans


# ---- our own keys and folders -----------------------------------------------------------------------------

def test_a_new_key_is_the_discs_and_something_of_our_own():
    keys = {importer.new_key("1.2.3") for _ in range(200)}
    assert len(keys) == 200 and all(re.fullmatch(r"1\.2\.3-[0-9a-f]{8}", k) for k in keys)


@pytest.mark.parametrize("uid", ["../captures", "a/b", "a\\b", "a b", "a?b#c%", "ä", "x" * 5000])
def test_a_key_can_always_be_part_of_an_address(uid):
    """Without that nobody could open or delete the scan."""
    assert re.fullmatch(r"[A-Za-z0-9._-]{1,80}", importer.new_key(uid))


def _names_before(s, n=40):
    """How files were named before keys were our own: those that are there have to be found."""
    import hashlib
    s = re.sub(r"[^A-Za-z0-9._-]", "_", str(s or "unknown"))
    return s[:24] + "_" + hashlib.sha1(s.encode()).hexdigest()[:12] if len(s) > n else s


@pytest.mark.parametrize("uid", ["1.2.3", "1.2.840.113619.2.55.3.604688119.971", "1.2.840." + "9" * 56, "1" * 40, "1" * 41,
                                 "SE.1", "a b/c", "", None, "comparex", "1.compare", "..x", "MR-1_2", "unknown"])
def test_names_of_normal_files_stay_as_they_were(uid):
    assert importer._safe(uid) == _names_before(uid)


@pytest.mark.parametrize("uid", [".", "..", "...", "." * 40, "." * 64, "a.", "1.2.3.", "compare", "COMPARE", "Compare",
                                 "captures", "incoming", "measure_masks", "Measure_Masks", "compare.", "captures..."])
def test_no_scan_is_called_like_a_folder_of_ours(uid):
    name = importer._safe(uid)
    assert name.strip(".") and not name.endswith(".") and len(name) <= 40
    assert name.lower() not in ("compare", "captures", "incoming", "measure_masks")
    assert importer._safe(uid) == name != importer._safe(uid + "x")


def test_a_scan_gets_a_key_and_a_folder_of_its_own(mv, cd):
    added = store(burn(cd / "a", **JOHN))
    [study], [series] = rows("studies"), rows("series")
    assert added == {study["study_uid"]: 3}
    assert re.fullmatch(r"1\.2\.3-[0-9a-f]{8}", study["study_uid"]) and study["dicom_uid"] == "1.2.3"
    assert re.fullmatch(r"1\.2\.3\.1-[0-9a-f]{8}", series["series_uid"]) and series["dicom_uid"] == "1.2.3.1"
    assert series["study_uid"] == study["study_uid"] and series["num_files"] == 3
    assert folder_of(series["series_uid"]) == config.LIBRARY_DIR / study["study_uid"] / series["series_uid"]
    assert sorted(p.name for p in folder_of(series["series_uid"]).iterdir()) == [f"1.2.3.1.{k}.dcm" for k in (1, 2, 3)]
    assert volume3d._dir(series["series_uid"]) == config.RESULTS_DIR / series["series_uid"]
    assert {k: study[k] for k in ("profile_id", "patient_name", "patient_id", "patient_birth", "study_date", "description",
                                  "modalities", "source")} == {
        "profile_id": 1, "patient_name": "DOE JOHN", "patient_id": "MRN 7", "patient_birth": "19550302",
        "study_date": "20260101", "description": "CT CHEST", "modalities": "CT", "source": "Disc"}
    assert (series["modality"], series["description"], series["series_number"]) == ("CT", "AX", 1)
    assert rows("removals") == []


def test_same_disc_in_two_profiles_is_two_copies(mv, cd):
    other = profile_store.create_profile("Other", None)
    disc = burn(cd / "a", **JOHN)
    [mine], [theirs] = store(disc), store(disc, other)
    assert mine != theirs and db.profile_of_study(mine) == 1 and db.profile_of_study(theirs) == other
    one, two = [r["series_uid"] for r in rows("series")]
    assert one != two and folder_of(one) != folder_of(two) and folder_of(one).parent != folder_of(two).parent
    assert volume3d._dir(one) != volume3d._dir(two)
    assert sorted(library().values()) == [3, 3]
    assert api_client(1).get(f"/api/series/{one}/thumb").status_code == 200
    db.execute("UPDATE series SET hidden=1 WHERE series_uid=?", (one,))
    before = library()[folder_of(two).relative_to(config.LIBRARY_DIR).as_posix()]
    move.delete_study(mine)
    assert not folder_of(two).parent.with_name(mine).exists() and before == 3 == sum(library().values())
    c = api_client(other)
    assert [s["study_uid"] for s in c.get("/api/studies").json()] == [theirs]
    assert c.get(f"/api/series/{two}/thumb").status_code == 200 and c.get(f"/api/series/{one}/thumb").status_code == 404


def test_importing_again_adds_nothing(mv, cd):
    disc = burn(cd / "a", **JOHN)
    store(disc)
    db.execute("UPDATE studies SET patient_name='corrected', patient_age=NULL, description='mine'")
    db.execute("UPDATE series SET hidden=1, description='mine'")
    before = state()
    assert store(disc) == {} and store(disc, label="Again") == {}
    assert state() == before


def test_importing_again_adds_what_is_missing(mv, cd):
    disc = burn(cd / "a", **JOHN, images=2)
    [study] = store(disc)
    [series] = rows("series")
    db.execute("UPDATE studies SET description='mine'")
    db.execute("UPDATE series SET hidden=1, description='mine'")
    old = {p.name: p.stat().st_mtime_ns for p in folder_of(series["series_uid"]).iterdir()}
    assert len(imaging.get_index(series["series_uid"])) == 2
    burn(cd / "a", **JOHN, images=2, first=3)
    burn(cd / "a" / "more", **JOHN | {"series": "1.2.3.2"}, images=1, modality="PT")
    assert store(disc) == {study: 3}
    first, second = rows("series")
    assert first == series | {"num_files": 4, "hidden": 1, "description": "mine"}
    assert (second["study_uid"], second["dicom_uid"], second["num_files"]) == (study, "1.2.3.2", 1)
    [row] = rows("studies")
    assert row["description"] == "mine" and row["modalities"] == "CT,PT"
    folder = folder_of(series["series_uid"])
    assert {n: folder.joinpath(n).stat().st_mtime_ns for n in old} == old and len(list(folder.iterdir())) == 4
    assert len(imaging.get_index(series["series_uid"])) == 4        # also for who had it on screen
    assert folder_of(second["series_uid"]).parent == folder.parent and len(list(folder.parent.iterdir())) == 2
    assert rows("removals") == []


def test_new_images_fill_in_what_was_missing(mv, cd):
    """Age, sex and birth date are sometimes only in some of the images. What is there is never replaced."""
    disc = burn(cd / "a", **JOHN | {"birth": None})
    store(disc)
    db.execute("UPDATE studies SET patient_name='corrected', description='mine', source='mine'")
    [before] = rows("studies")
    assert (before["patient_age"], before["patient_sex"], before["patient_birth"]) == (None, None, None)
    burn(disc, **JOHN | {"birth": None}, images=1, first=4, PatientSex="M")
    store(disc)
    assert rows("studies") == [before | {"patient_sex": "M"}]
    burn(disc, **JOHN, images=1, first=5, PatientSex="F", PatientAge="070Y", StudyDescription="OTHER", PatientID="OTHER")
    store(disc, label="Other")
    now = before | {"patient_sex": "M", "patient_age": "070Y", "patient_birth": "19550302"}
    assert rows("studies") == [now]
    burn(disc, **JOHN | {"birth": "19550303"}, images=1, first=6, PatientSex="F", PatientAge="071Y")
    assert store(disc) == {before["study_uid"]: 1} and rows("studies") == [now]


def test_long_text_on_a_disc_is_shortened(mv, cd):
    """A name can be megabytes, and is sent with every look at Activity. An identifier keeps what tells it apart."""
    long, number = "R" * 60_000, "1." + "2" * 5000
    for n in (1, 2):
        burn(cd / str(n), study=f"{number}.{n}", series=f"{number}.{n}.1", name=long, birth=None,
             StudyDescription=long, SeriesDescription=long, PatientID=long, BodyPartExamined=long, PatientAge=long)
    assert sorted(store(cd).values()) == [3, 3] and sorted(library().values()) == [3, 3]
    assert len({r["dicom_uid"] for r in rows("studies")}) == len({r["dicom_uid"] for r in rows("series")}) == 2
    assert max(len(str(v)) for table in ("studies", "series") for r in rows(table) for v in r.values()) <= 300
    assert store(cd) == {}


LONG = "1.2.840.113619.2.55.3.604688119.971.1234567890.123"      # as long as real ones are


@pytest.mark.parametrize("uid", ["1.2.3", LONG])
def test_a_scan_from_before_is_added_to_where_it_is(mv, cd, uid):
    """Its key is the disc's own identifier, and its folder is named after that."""
    series, disc = f"{uid}.1", burn(cd / "a", study=uid, series=f"{uid}.1", images=4)
    folder = config.LIBRARY_DIR / _names_before(uid) / _names_before(series)
    folder.mkdir(parents=True)
    for k in (1, 2):
        shutil.copyfile(disc / f"IM{k}", folder / (_names_before(f"{series}.{k}") + ".dcm"))
    db.upsert_study(uid, profile_id=1, patient_name="DOE JOHN", modalities="CT")
    db.upsert_series(series, uid, folder, modality="CT", description="AX", series_number=1)
    db.set_series_count(series, 2)
    tag = tag_store.create_tag(study_uid=uid, series_uid=series, title="here")
    volume3d._dir(series).mkdir(parents=True)
    (volume3d._dir(series) / "labels.json").write_text("{}")
    assert store(disc) == {uid: 2}
    assert [(r["series_uid"], r["path"], r["num_files"]) for r in rows("series")] == [(series, str(folder), 4)]
    assert library() == {folder.relative_to(config.LIBRARY_DIR).as_posix(): 4}
    assert store(disc) == {} and tag_store.get_tag(tag)["series_uid"] == series
    assert api_client().get(f"/api/series/{series}/image/3").status_code == 200
    move.delete_study(uid)
    assert [k for k, v in on_disk().items() if v is not None] == [] and library() == {} and rows("tags") == []


def test_a_deleted_scan_comes_back_as_a_new_one(mv, cd):
    disc = burn(cd / "a", **JOHN)
    [old] = store(disc)
    move.delete_study(old)
    [new] = store(disc)
    assert new != old and [f.split("/")[0] for f in library()] == [new]


def test_a_removal_that_is_still_busy_leaves_the_new_copy_alone(mv, cd, monkeypatch):
    disc = burn(cd / "a", **JOHN)
    [old] = store(disc)
    folder, real, again = folder_of(rows("series")[0]["series_uid"]), shutil.rmtree, []

    def rmtree(path, **k):
        if Path(path) == folder and not again:
            again.append(store(disc))
        return real(path, **k)
    monkeypatch.setattr(removal.shutil, "rmtree", rmtree)
    move.delete_study(old)
    [new] = again[0]
    assert not folder.parent.exists() and library() == {f"{new}/{rows('series')[0]['series_uid']}": 3}
    assert rows("removals") == []


def test_a_locked_folder_of_a_deleted_copy_goes_later_without_the_new_one(mv, cd, monkeypatch):
    disc = burn(cd / "a", **JOHN)
    [old] = store(disc)
    with monkeypatch.context() as m:
        m.setattr(removal.shutil, "rmtree", lambda *a, **k: None)
        move.delete_study(old)
    [new] = store(disc)
    assert len(library()) == 2
    removal.finish()
    assert [f.split("/")[0] for f in library()] == [new] and rows("removals") == []


def test_a_job_for_a_deleted_copy_leaves_the_new_one_alone(mv, cd, monkeypatch):
    disc = burn(cd / "a", **JOHN)
    [old] = store(disc)
    after = []

    def reading(*a, **k):
        if not after:
            move.delete_study(old)
            store(disc)
            after.append(state())
        return "Fine.\nFLAG: no"
    monkeypatch.setattr(analysis.ollama_client, "chat", reading)
    jid = jobs.enqueue_analysis(old, None, ("vision", "summary"))
    jobs.run_analysis(*jobs._ai_q.get_nowait())
    assert len(after) == 1 and state() == after[0] and len(rows("studies")) == 1
    assert db.one("SELECT status, message FROM jobs WHERE id=?", (jid,)) == {"status": "error", "message": jobs.SCAN_DELETED}


# ---- what is stored by an image's place in its series --------------------------------------------------------------

def _notes(series, other):
    """At each place a note of both kinds, an organ of the map, and an answer of the Assistant that opened it. All say
    themselves which image that is. The same places of another scan as well."""
    study = db.one("SELECT study_uid FROM series WHERE series_uid=?", (series,))["study_uid"]
    organs = {"structures": [], "flags": [{"structure": "none", "slice": None}], "not_found": ["liver"]}
    ops, cards = [{"op": "show_3d", "on": False}], [{"kind": "measurement", "id": 7, "series_uid": series}]
    for i, image in enumerate(shown(series)):
        for uid in (series, other):
            for kind in ("vision", "question"):
                db.add_finding(study, uid, kind, f"{uid} {image}", image_index=i, profile_id=1)
            ops += [{"op": op, "series_uid": uid, "image_index": i, "is": f"{uid} {image}"} for op in ("open_series", "focus")]
            cards.append({"kind": "scan", "series_uid": uid, "image_index": i, "is": f"{uid} {image}"})
        organs["structures"].append({"name": str(image), "slice": i})
        organs["flags"].append({"structure": str(image), "slice": i})
    ops.append({"op": "open_series", "series_uid": series, "image_index": None})
    db.add_finding(study, series, "totalseg", organs, profile_id=1)
    db.add_finding(study, None, "summary", "all fine", profile_id=1)
    db.save_turn(1, None, [("user", series, 1, None), ("assistant", "Here.", 2, json.dumps({"steps": [], "ops": ops, "cards": cards})),
                           ("assistant", "Here.", 3, "{" + series)])


def _belongs(series):
    """[(which image it says it is about, which image is at that place)] of everything _notes made."""
    now, pairs = shown(series), []
    for f in db.rows("SELECT * FROM findings WHERE series_uid=? ORDER BY id", (series,)):
        if f["kind"] == "totalseg":
            organs = json.loads(f["content"])
            assert organs["not_found"] == ["liver"] and organs["flags"][0] == {"structure": "none", "slice": None}
            pairs += [(s.get("name") or s["structure"], str(now[s["slice"]])) for s in organs["structures"] + organs["flags"][1:]]
        else:
            pairs.append((f["content"], f"{series} {now[f['image_index']]}"))
    meta = json.loads(db.one("SELECT meta FROM chat_messages WHERE id=2")["meta"])
    return pairs + [(x["is"], f"{series} {now[x['image_index']]}") for x in meta["ops"] + meta["cards"]
                    if "is" in x and x["series_uid"] == series]


MORE = pytest.mark.parametrize("first, more", [((5, 6, 7, 8), (1, 2, 3, 4)), ((2, 4, 6), (1, 3, 5, 7)), ((1, 2), (3, 4)), ((3,), (12, 1))],
                               ids=["before", "in between", "after", "both"])


@MORE
@pytest.mark.parametrize("frames", [1, 2])
def test_notes_stay_with_their_image_when_a_series_grows(mv, cd, first, more, frames):
    for k in first:
        burn(cd / "a", **JOHN, images=1, first=k, NumberOfFrames=frames)
    store(cd / "a")
    [series] = [r["series_uid"] for r in rows("series")]
    store(burn(cd / "b", **JANE, images=len(first)))
    [other] = [r["series_uid"] for r in rows("series") if r["series_uid"] != series]
    _notes(series, other)
    was, theirs = _belongs(series), db.rows("SELECT * FROM findings WHERE series_uid=?", (other,))
    assert len(was) == len(first) * frames * 7 and all(said == there for said, there in was)
    for k in more:
        burn(cd / "a", **JOHN, images=1, first=k, NumberOfFrames=frames)
    store(cd / "a")
    assert len(shown(series)) == (len(first) + len(more)) * frames
    assert _belongs(series) == was
    assert db.rows("SELECT * FROM findings WHERE series_uid=?", (other,)) == theirs
    meta = json.loads(db.one("SELECT meta FROM chat_messages WHERE id=2")["meta"])
    assert [x["image_index"] for x in meta["ops"] if x.get("series_uid") == other][::2] == list(range(len(first) * frames))
    assert meta["ops"][-1]["image_index"] is None and meta["cards"][0] == {"kind": "measurement", "id": 7, "series_uid": series}


@pytest.mark.parametrize("what", ["vision", "question"])
def test_a_note_goes_to_the_image_the_ai_was_shown(mv, cd, monkeypatch, what):
    """The series grows while the AI is looking at one of its images."""
    store(burn(cd / "a", **JOHN, images=4, first=5))
    [series] = [r["series_uid"] for r in rows("series")]
    seen, real, there = [], imaging.render, [str(image) for image in shown(series)]

    def render(uid, i, **k):
        seen.append(str(shown(uid)[i]))
        return real(uid, i, **k)

    def chat(prompt, **k):
        if len(seen) == 2 or what == "question":
            store(burn(cd / "a", **JOHN, images=4, first=1))
        return f"{seen[-1]}\nFLAG: no"
    monkeypatch.setattr(imaging, "render", render)
    monkeypatch.setattr(analysis.ollama_client, "chat", chat)
    if what == "vision":
        analysis.vision_series(series, profile_id=1)
    else:
        analysis.ask_image(series, 2, "what?", profile_id=1)
    notes = db.rows("SELECT * FROM findings WHERE kind=? ORDER BY id", (what,))
    assert len(shown(series)) == 8 and seen == (there if what == "vision" else there[2:3])
    assert [str(shown(series)[f["image_index"]]) for f in notes] == seen == [f["content"].splitlines()[0] for f in notes]


def _damage(path, value):
    """Another number of frames in the file, which can be one that is no number."""
    raw = path.read_bytes()
    [at] = [m.start() for m in re.finditer(re.escape(b"\x28\x00\x08\x00IS"), raw)]
    end = at + 8 + int.from_bytes(raw[at + 6:at + 8], "little")
    path.write_bytes(raw[:at + 6] + len(value).to_bytes(2, "little") + value + raw[end:])


@pytest.mark.parametrize("damaged", ["there", "new"])
@pytest.mark.parametrize("frames", [b"abc ", b"1\\2 ", b"1.5 ", b"3000000 "], ids=["text", "two numbers", "a fraction", "too many"])
def test_a_damaged_number_of_frames(mv, cd, damaged, frames):
    """It is one image then. All of the disc is stored, and nothing changes its place."""
    burn(cd / "a", **JOHN, images=4, first=5, NumberOfFrames=1)
    if damaged == "there":
        _damage(cd / "a" / "IM6", frames)
    store(cd / "a")
    [series] = [r["series_uid"] for r in rows("series")]
    assert len(imaging.get_index(series)) == 4
    _notes(series, "other")
    was = _belongs(series)
    burn(cd / "a", **JOHN, images=4, first=1, NumberOfFrames=1)
    if damaged == "new":
        _damage(cd / "a" / "IM2", frames)
    burn(cd / "b", **JANE)
    assert sorted(store(cd).values()) == [3, 4] and sorted(library().values()) == [3, 8]
    assert len(imaging.get_index(series)) == 8 and _belongs(series) == was and all(said == there for said, there in was)


@pytest.mark.parametrize("image, read", [(5, 1), (8, 1), (2, 2)], ids=["the first one there", "the last one there", "a new one"])
def test_an_image_that_is_in_use_while_a_series_grows(mv, cd, monkeypatch, image, read):
    """Without it, everything after it would go to the image next to its own, for good. So nothing is stored, and the
    import can be done again."""
    store(burn(cd / "a", **JOHN, images=4, first=5))
    [series] = [r["series_uid"] for r in rows("series")]
    _notes(series, "other")
    was, before = _belongs(series), state()
    burn(cd / "a", **JOHN, images=4, first=1)
    burn(cd / "b", **JOHN, study="1.2.4", series="1.2.4.1")
    with monkeypatch.context() as m:
        readings = in_use(m, f"1.2.3.1.{image}.dcm", {read})       # a new one is read once when it is copied
        jid = start(cd)
        assert len(readings) >= read
    assert job(jid) == {"status": "error", "message": "Import failed: Permission denied", "question": None}
    assert state() == before and _belongs(series) == was
    assert job(start(cd))["message"] == "Imported 7 images in 2 studies" and _belongs(series) == was


NO_IMAGES = {"empty": lambda raw: b"", "text": lambda raw: b"x" * 900, "cut short": lambda raw: raw[:len(raw) // 2],
             "cut short in a list": lambda raw: raw[:raw.index(b"\x08\x00\x20\x00DA")] + b"\x08\x00\x40\x11SQ\0\0" + b"\xff" * 4,
             "compressed, it says": lambda raw: raw.replace(b"UI\x14\0001.2.840.10008.1.2.1\0", b"UI\x16\0001.2.840.10008.1.2.1.99")}


@pytest.mark.parametrize("damage", NO_IMAGES.values(), ids=NO_IMAGES)
def test_a_file_that_is_no_image_any_more_moves_nothing(mv, cd, damage):
    """Trying again wouldn't help, so the import goes on. The others keep their notes, whether that file counts or not."""
    [study] = store(burn(cd / "a", **JOHN, images=4, first=5))
    [series] = [r["series_uid"] for r in rows("series")]
    file = folder_of(series) / "1.2.3.1.6.dcm"
    file.write_bytes(damage(file.read_bytes()))
    names = lambda: [path.name for path, _ in imaging.get_index(series).entries]
    there = names()
    assert {f"1.2.3.1.{k}.dcm" for k in (5, 7, 8)} <= set(there)
    for i, name in enumerate(there):
        db.add_finding(study, series, "vision", name, image_index=i, profile_id=1)
    burn(cd / "a", **JOHN, images=4, first=1)
    assert store(cd / "a") == {study: 4} and len(names()) == len(there) + 4
    assert [names()[f["image_index"]] for f in rows("findings")] == there


@pytest.mark.parametrize("reads", [{1}, range(1, 99)], ids=["for a moment", "for long"])
@pytest.mark.parametrize("what", ["vision", "question"])
def test_an_image_that_is_in_use_when_the_ai_is_done(mv, cd, monkeypatch, what, reads):
    """The series has grown meanwhile, so where the note belongs has to be found out just then."""
    store(burn(cd / "a", **JOHN, images=4, first=5))
    [series] = [r["series_uid"] for r in rows("series")]
    names = lambda: [path.name for path, _ in imaging.get_index(series).entries]
    seen, real, there = [], imaging.render, names()
    with monkeypatch.context() as m:
        def render(uid, i, **k):
            seen.append(names()[i])
            return real(uid, i, **k)

        def chat(prompt, **k):
            if len(seen) == 2 or what == "question":
                store(burn(cd / "a", **JOHN, images=4, first=1))
                in_use(m, "1.2.3.1.2.dcm", reads)
            return f"{seen[-1]}\nFLAG: no"
        m.setattr(imaging, "render", render)
        m.setattr(analysis.ollama_client, "chat", chat)
        ask = lambda: (analysis.vision_series(series, profile_id=1) if what == "vision" else
                       analysis.ask_image(series, 2, "what?", profile_id=1))
        if reads == {1}:
            ask()
        else:
            with pytest.raises(OSError, match="can't be read"):
                ask()
    imaging.forget(series)
    notes = db.rows("SELECT * FROM findings WHERE kind=? ORDER BY id", (what,))
    expected = there if what == "vision" else there[2:3]
    assert [f["content"].splitlines()[0] for f in notes] == (expected if reads == {1} else expected[:len(seen) - 1])
    assert len(names()) == 8 and [names()[f["image_index"]] for f in notes] == [f["content"].splitlines()[0] for f in notes]


@pytest.mark.parametrize("what", ["vision", "question"])
def test_what_the_ai_says_about_a_series_that_is_shown_without_one_of_its_images(mv, cd, monkeypatch, what):
    """That one was in use when somebody opened the series. They ask about the image they see."""
    store(burn(cd / "a", **JOHN, images=4))
    [series] = [r["series_uid"] for r in rows("series")]
    names = lambda: [path.name for path, _ in imaging.get_index(series).entries]
    in_use(monkeypatch, "1.2.3.1.2.dcm", {1})
    on_screen, seen, real = names(), [], imaging.render
    assert on_screen == [f"1.2.3.1.{k}.dcm" for k in (1, 3, 4)]

    def render(uid, i, **k):
        seen.append(names()[i])
        return real(uid, i, **k)
    monkeypatch.setattr(imaging, "render", render)
    monkeypatch.setattr(analysis.ollama_client, "chat", lambda prompt, **k: f"{seen[-1]}\nFLAG: no")
    if what == "vision":
        analysis.vision_series(series, profile_id=1)
    else:
        analysis.ask_image(series, 1, "what?", profile_id=1)
    imaging.forget(series)
    notes = [(names()[f["image_index"]], f["content"].splitlines()[0]) for f in rows("findings")]
    assert len(names()) == 4 and notes == [(n, n) for n in (names() if what == "vision" else on_screen[1:2])]


LAST_STEPS = [(db, "set_series_count", 1), (db, "set_series_count", 2), (importer.shutil, "move", 3), (db, "upsert_series", 1),
              (removal, "keep", 2), (removal, "keep", 4), (imaging, "forget", 1)]


@pytest.mark.parametrize("locked", [False, True], ids=["", "and Windows has the files locked"])
@pytest.mark.parametrize("target, name, n", LAST_STEPS, ids=lambda v: v if isinstance(v, str) else "")
def test_an_import_that_fails_at_the_end_changes_nothing(mv, cd, monkeypatch, target, name, n, locked):
    """The images, how many there are and the notes change together, or not at all."""
    store(burn(cd / "a", **JOHN, images=4, first=5))
    [series] = [r["series_uid"] for r in rows("series")]
    _notes(series, "other")
    was, before = _belongs(series), state()
    burn(cd / "a", **JOHN, images=4, first=1)
    burn(cd / "b", **JANE)

    def fail():
        shown(series)                      # somebody has it on screen, and looks at another image just now
        raise sqlite3.OperationalError("database or disk is full")
    with monkeypatch.context() as m:
        happened = _call(m, target, name, n, fail)
        if locked:
            m.setattr(removal, "finish", lambda *a: None)
        with pytest.raises(sqlite3.OperationalError):
            store(cd)
        assert happened()
    if not locked:
        assert state() == before and len(shown(series)) == 4 and _belongs(series) == was
    assert sum(store(cd).values()) == 7
    assert _belongs(series) == was and len(shown(series)) == 8
    assert db.one("SELECT num_files FROM series WHERE series_uid=?", (series,))["num_files"] == 8
    removal.finish()                       # the next start takes nothing of it away
    assert sorted(library().values()) == [3, 8] and rows("removals") == []


# ---- discs with odd numbers on them ----------------------------------------------------------------------------

ODD = ["..", "...", ".", "a.", "compare", "COMPARE", "../captures", "../../x", "incoming", "/etc", "C:", "",
       "measure_masks", "a/b", "x" * 300]


@pytest.mark.parametrize("study, series", [*((odd, "1.2.3.1") for odd in ODD), *(("1.2.3", odd) for odd in ODD),
                                           *((odd, odd) for odd in ODD), ("..", "captures"), ("..", "captures.")])
def test_a_disc_with_odd_numbers_stays_in_its_own_folder(mv, cd, study, series):
    """Nothing of it lands anywhere else, and deleting it takes exactly that away."""
    store(burn(cd / "b", **JANE))
    for name in ("captures/7.png", "measure_masks/7.npz", "incoming/" + "a" * 32 + "/IM1", "results/compare/7/a.npz"):
        path = config.DATA_DIR / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"theirs")
    before = state()
    disc = burn(cd / "a", study=study, series=series, name="DOE^JOHN")
    [key] = store(disc)
    assert db.one("SELECT dicom_uid FROM studies WHERE study_uid=?", (key,))["dicom_uid"] == study
    [row] = db.rows("SELECT * FROM series WHERE study_uid=?", (key,))
    assert row["dicom_uid"] == series and row["num_files"] == 3
    folder, results = Path(row["path"]), volume3d._dir(row["series_uid"])
    results.mkdir()
    (results / "volume.json").write_text("{}")
    new = {k for k in on_disk() if k not in before[1]}
    assert new == {p.relative_to(config.DATA_DIR).as_posix() for p in (
        folder.parent, folder, *folder.iterdir(), results, results / "volume.json")}
    assert folder.resolve() == folder and folder.parent.parent == config.LIBRARY_DIR
    assert results.resolve() == results and results.parent == config.RESULTS_DIR
    assert store(disc) == {}                       # it is found again
    c = api_client()
    assert c.get(f"/api/series/{row['series_uid']}/thumb").status_code == 200
    assert c.delete(f"/api/studies/{key}").status_code == 200
    assert state() == before


def test_an_odd_scan_from_before_goes_with_all_that_was_made_from_it(mv):
    """Its folder still has the name of ours it was given then; what is made of it now goes elsewhere."""
    folder, comparison = config.LIBRARY_DIR / "7.1" / "compare", config.RESULTS_DIR / "compare" / "7"
    comparison.mkdir(parents=True)
    before = on_disk()
    folder.mkdir(parents=True)
    burn(folder, study="7.1", series="compare")
    db.upsert_study("7.1", profile_id=1)
    db.upsert_series("compare", "7.1", folder)
    made = volume3d._dir("compare")
    assert made.parent == config.RESULTS_DIR and made.name != "compare"
    made.mkdir()
    move.delete_study("7.1")
    assert on_disk() == before and rows("removals") == [{"path": str(comparison.parent), "created_at": ANY}]


# ---- one series number in two studies ----------------------------------------------------------------------------

def test_a_series_number_in_two_studies_is_two_series(mv, cd):
    burn(cd / "a" / "1", study="1.1", series="1.9", images=3)
    burn(cd / "a" / "2", study="1.2", series="1.9", images=2)
    added = store(cd / "a")
    assert sorted(added.values()) == [2, 3]
    got = {r["study"]: (r["num_files"], len(list(Path(r["path"]).iterdir()))) for r in db.rows(
        "SELECT st.dicom_uid AS study, s.* FROM series s JOIN studies st USING(study_uid) WHERE s.dicom_uid='1.9'")}
    assert got == {"1.1": (3, 3), "1.2": (2, 2)}
    assert len({r["series_uid"] for r in rows("series")}) == 2 and store(cd / "a") == {}


# ---- where the disc's own identifier is meant, and not our key ----------------------------------------------------

def test_a_scan_without_a_name_is_called_what_the_disc_calls_it(mv, cd):
    """In Activity, in comparisons and in what is said about a scan that can't be aligned."""
    store(burn(cd / "b", study="1.2.4", series="1.2.4.1", name="DOE^JOHN", StudyDate="20250101"))
    [first] = [r["series_uid"] for r in rows("series")]
    [study] = store(burn(cd / "a", **JOHN, StudyDescription=""))
    [series] = [r["series_uid"] for r in rows("series") if r["series_uid"] != first]
    db.execute("UPDATE series SET description='' WHERE series_uid=?", (series,))
    target = lambda jid: db.one("SELECT target FROM jobs WHERE id=?", (jid,))["target"]
    assert target(jobs.enqueue_analysis(study, None, ("summary",))) == "1.2.3"
    assert target(jobs.enqueue_meshes(series, "body")) == "1.2.3.1 (organ surfaces)"
    assert prepare._series_context(series)[3] == "1.2.3.1"
    r = api_client().post("/api/compare/sets", json={"reference_series_uid": series, "earlier_series_uids": [first]})
    assert r.status_code == 200, r.text
    assert db.one("SELECT seq FROM compare_sets")["seq"] == "1.2.3.1"
    index = imaging.get_index(series)
    index.first.SeriesDescription = ""
    assert volume._desc(index) == "1.2.3.1"


def test_the_assistant_finds_a_scan_by_the_discs_identifier(mv, cd):
    """Somebody can have that from another program. Two copies of it are two scans, and it asks which."""
    other = profile_store.create_profile("Other", None)
    store(burn(cd / "a", **JOHN))
    [key] = [r["series_uid"] for r in rows("series")]
    ctx = {"profile_id": 1}
    assert tools.find_scan(1, "1.2.3.1") == (key, []) == tools.find_scan(1, key)
    assert tools.resolve_uid({"series_uid": "1.2.3.1"}, ctx) == (key, None) == tools.resolve_uid({"series_uid": key}, ctx)
    assert tools.find_scan(other, "1.2.3.1") == tools.find_scan(other, key) == (None, [])
    assert tools.resolve_uid({"series_uid": "1.2.3.1"}, {"profile_id": other})[0] is None
    burn(cd / "b", study="1.2.4", series="1.2.3.1", name="DOE^JOHN")
    store(cd / "b")
    assert tools.find_scan(1, "1.2.3.1")[0] is None and tools.resolve_uid({"series_uid": "1.2.3.1"}, ctx)[0] is None
    assert tools.find_scan(1, key) == (key, [])


def test_which_scan_is_compared_does_not_depend_on_our_keys(mv):
    """Of two alike, the one that comes first on the disc."""
    for study, date in (("a", "20250101"), ("b", "20260101")):
        db.upsert_study(study, profile_id=1, study_date=date, description="MRI BRAIN")
        for key, dicom_uid in ((f"{study}.z", "1.1"), (f"{study}.y", "1.2")):
            db.upsert_series(key, study, "p", dicom_uid=dicom_uid, modality="MR", description="AX FLAIR", series_number=1)
    header = SimpleNamespace(ImageOrientationPatient=[1, 0, 0, 0, 1, 0])
    [pair] = pairing.propose(1, header_for=lambda uid: header)
    assert (pair["reference_series_uid"], pair["earlier_series_uids"]) == ("b.z", ["a.z"])


# ---- when something happens in between --------------------------------------------------------------------------------

def _call(mp, target, name, n, do):
    """do() just as `name` runs for the n-th time. Returns whether it came to that."""
    real, calls = getattr(target, name), []

    def late(*a, **k):
        calls.append(name)
        if len(calls) == n:
            do()
        return real(*a, **k)
    mp.setattr(target, name, late)
    return lambda: len(calls) >= n


CHANGES = {
    "another image": lambda f: burn(f, **JOHN, images=1, first=9, files="X") and (f / "X9").replace(f / "IM3"),
    "another person": lambda f: burn(f, **JOHN | {"name": "ROE^JANE"}),
    "another spelling": lambda f: burn(f, **JOHN | {"name": "DOE^JOHN^A"}),
    "another birth date": lambda f: burn(f, **JOHN | {"birth": "19550303"}),
    "another study": lambda f: burn(f, **JOHN, study="1.2.9", series="1.2.3.1"),
    "a file is gone": lambda f: (f / "IM2").unlink(),
    "everything is gone": lambda f: shutil.rmtree(f),
    "not a scan any more": lambda f: (f / "IM2").write_bytes(b"x" * 900),
}
changes = pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
SWAPPED = "The folder changed since MedVault read it. Import it again."


@changes
@pytest.mark.parametrize("before", ["nothing", "some of it", "all of it"])
def test_another_disc_in_the_drive_stores_nothing(mv, cd, change, before):
    """Files on discs are called the same, so a name says nothing about what is in it by now."""
    other = profile_store.create_profile("Other", None)
    if before != "nothing":
        store(burn(cd / "a" / "john", **JOHN, images=1 if before == "some of it" else 3))
    burn(cd / "a" / "john", **JOHN)
    burn(cd / "a" / "jane", **JANE)
    files = importer.read_folder(cd / "a")
    was = state()
    change(cd / "a" / "john")
    wanted = {other: files[Patient("ROE JANE", "19800101")], 1: files[Patient("DOE JOHN", "19550302")]}
    if before == "all of it":       # nothing has to be copied of John's, so nothing can be the wrong image
        assert {k: sum(v.values()) for k, v in importer.store(wanted, 1, "Disc").added.items()} == {other: 3, 1: 0}
        return
    with pytest.raises(importer.FolderChanged, match=re.escape(SWAPPED)):
        importer.store(wanted, 1, "Disc")
    assert state() == was


@pytest.mark.parametrize("target, name, n", [(importer.shutil, "copyfile", 1), (importer.shutil, "copyfile", 2),
                                             (importer.shutil, "copyfile", 3), (importer.shutil, "copyfile", 5),
                                             (importer, "_take_in", 1), (removal, "mark", 1)])
def test_a_scan_deleted_during_the_import_stays_deleted(mv, cd, monkeypatch, target, name, n):
    """The disc has more of it than there was: two images and a series. Its other scans go on."""
    [old] = store(burn(cd / "a" / "1", **JOHN))
    burn(cd / "a" / "1", **JOHN, first=4, images=2)
    burn(cd / "a" / "2", **JOHN, study="1.2.3", series="1.2.3.2", images=1)
    burn(cd / "a" / "3", **JANE)
    files = [f for patient in importer.read_folder(cd / "a").values() for f in patient]
    happened = _call(monkeypatch, target, name, n, lambda: move.delete_study(old))
    stored = importer.store({1: files}, 1, "Disc")
    assert happened() and stored.left_out == 3
    [study], [series] = rows("studies"), rows("series")
    assert study["dicom_uid"] == "2.7.1" and stored.added == {1: {study["study_uid"]: 3}}
    assert library() == {f"{study['study_uid']}/{series['series_uid']}": 3} and rows("removals") == []
    assert [p.name for p in config.LIBRARY_DIR.iterdir()] == [study["study_uid"]]


def test_a_scan_moved_to_somebody_else_during_the_import_gets_nothing(mv, cd, monkeypatch):
    other = profile_store.create_profile("Other", None)
    [old] = store(burn(cd / "a", **JOHN))
    burn(cd / "a", **JOHN, first=4)
    was = on_disk()
    _call(monkeypatch, importer, "_take_in", 1,
          lambda: db.execute("UPDATE studies SET profile_id=? WHERE study_uid=?", (other, old)))
    assert store(cd / "a") == {} and on_disk() == was and [r["num_files"] for r in rows("series")] == [3]


def test_what_somebody_else_who_is_gone_was_to_get_is_left_out(mv, cd, monkeypatch):
    other = profile_store.create_profile("Other", None)
    burn(cd / "a", **JOHN)
    burn(cd / "b", **JANE)
    files = importer.read_folder(cd)
    wanted = {1: files[Patient("DOE JOHN", "19550302")], other: files[Patient("ROE JANE", "19800101")]}
    _call(monkeypatch, importer.shutil, "copyfile", 2, lambda: move.delete_profile(other))
    stored = importer.store(wanted, 1, "Disc")
    [study] = rows("studies")
    assert stored == ({1: {study["study_uid"]: 3}}, 3) and study["dicom_uid"] == "1.2.3" and list(library().values()) == [3]


@pytest.mark.parametrize("n", [1, 2, 5])
def test_a_scratched_disc(mv, cd, monkeypatch, n):
    """What could be read before stays, and nothing of the image that couldn't. The rest is added another time."""
    burn(cd / "a", **JOHN)
    burn(cd / "b", **JANE)
    real, calls = shutil.copyfile, []

    def copyfile(source, target):
        calls.append(target)
        if len(calls) == n:
            target.write_bytes(b"half an im")
            raise OSError(5, "Input/output error", str(source))
        return real(source, target)
    with monkeypatch.context() as m:
        m.setattr(importer.shutil, "copyfile", copyfile)
        with pytest.raises(OSError, match="Input/output"):
            store(cd)
    assert sum(library().values()) == n - 1 == sum(r["num_files"] for r in rows("series"))
    assert all(p.stat().st_size > 256 for p in config.LIBRARY_DIR.rglob("*.dcm")) and rows("removals") == []
    assert sum(store(cd).values()) == 6 - (n - 1)
    assert sorted(library().values()) == [3, 3] == [r["num_files"] for r in rows("series")]


@pytest.mark.parametrize("target, name, n", [(importer.shutil, "copyfile", 1), (importer.shutil, "copyfile", 3),
                                             (importer, "_take_in", 1), *LAST_STEPS])
def test_medvault_is_closed_half_way(mv, cd, monkeypatch, target, name, n):
    """No image may stay that nothing in the database points to: nobody could ever delete it."""
    store(burn(cd / "a", **JOHN))
    burn(cd / "a", **JOHN, first=4)
    burn(cd / "b", **JANE)
    tables, files = state()

    def closed():
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(removal, "finish", lambda *a: None)
        happened = _call(m, target, name, n, closed)
        with pytest.raises(KeyboardInterrupt):
            store(cd)
    assert happened() and on_disk() != files
    removal.finish()                       # the next start
    assert state() == (tables, files)


@pytest.mark.parametrize("whole_person", [False, True])
def test_a_delete_waits_until_an_import_is_in(mv, cd, monkeypatch, whole_person):
    """And then takes what was added along."""
    [old] = store(burn(cd / "a", **JOHN))
    burn(cd / "a", **JOHN, first=4)
    delete = threading.Thread(target=move.delete_profile if whole_person else move.delete_study,
                              args=(1,) if whole_person else (old,))

    def begin():
        delete.start()
        time.sleep(0.5)
        assert delete.is_alive()
    assert _call(monkeypatch, importer.shutil, "move", 2, begin) and store(cd / "a") == {old: 3}
    delete.join(30)
    assert rows("studies") == rows("series") == rows("removals") == [] and library() == {}


def test_the_images_nobody_points_to_are_never_more_than_a_moment_there(mv, cd, monkeypatch):
    """A folder is noted for removal before it is made, and that is taken back with the line that points to it."""
    burn(cd / "a", **JOHN)
    seen = []

    def look():
        noted = {r["path"] for r in rows("removals")}
        seen.append(({str(p.parent) for p in config.LIBRARY_DIR.rglob("*.dcm")} <= noted, rows("series")))
    _call(monkeypatch, importer, "_take_in", 1, look)
    store(cd / "a")
    assert seen == [(True, [])] and rows("removals") == [] and len(rows("series")) == 1


# ---- whose scans are these? ------------------------------------------------------------------------------------------

JOHN_ID, JANE_ID = Patient("DOE JOHN", "19550302"), Patient("ROE JANE", "19800101")
UNNAMED = "The disc doesn't say whose scans these are."
HERE = Viewer(None, everyone=True)          # whoever is at this PC, with login off


def take():
    """The import worker takes the next one."""
    jobs._run_import(*jobs._import_q.get_nowait())


def start(folder, pid=1, auto=False, cleanup=False):
    jid = jobs.enqueue_import(pid, folder, "Disc", auto, cleanup, HERE)
    take()
    return jid


def answer(jid, **people):
    jobs.answer_import(jid, people)
    take()


def job(jid):
    return db.one("SELECT status, message, question FROM jobs WHERE id=?", (jid,))


def question(jid):
    assert job(jid)["status"] == "asking"
    return json.loads(job(jid)["question"])


def whose():
    """Who has which studies, by the disc's identifiers."""
    return sorted((r["profile_id"], r["dicom_uid"]) for r in rows("studies"))


def person(name, dob="", creator=None):
    return profile_store.create_profile(name, creator, {"dob": dob})


def born(pid):
    return profile_store.get_info(pid)["dob"]


@pytest.fixture
def dad(mv):
    """The person that is open: number 1, without a birth date."""
    return 1


@pytest.fixture
def anna(mv):
    return person("Anna")


@pytest.fixture
def both(cd):
    """A folder with John's scan (3 images), and Jane's (2)."""
    burn(cd / "both" / "1", **JOHN)
    burn(cd / "both" / "2", **JANE, images=2)
    return cd / "both"


TWO_PEOPLE = [("DOE JOHN", "19550302"), ("ROE JANE", "19800101")]


@pytest.mark.parametrize("dob, scans, twin, patient, verdict", [
    ("1955-03-02", [], None, ("DOE^JOHN", "19550302"), "ok"),
    ("1955-03-02", [("ROE JANE", "19800101")], None, ("DOE^JOHN", "19550302"), "ok"),
    ("1955-03-03", [], None, ("DOE^JOHN", "19550302"), "ask"),
    ("1955-03-03", [("DOE JOHN", "19550302")], None, ("DOE^JOHN", "19550302"), "ask"),
    ("", [("Doe, John", "19550302")], None, ("ROE^JANE", "19550302"), "ok"),
    ("", [("DOE JOHN", "19550303")], None, ("DOE^JOHN", "19550302"), "ask"),
    ("", [("Doe, John", None)], None, ("DOE^JOHN^A", "19550302"), "ok"),
    ("", [("Doe, John", None)], None, ("DOE^JANE", "19550302"), "ask"),
    ("1955-03-02", [("Doe, John", None)], None, ("DOE^JOHN", None), "ok"),
    ("1955-03-02", [("Doe, John", None)], None, ("DOE^JANE", "19551399"), "ask"),
    ("1955-03-02", [], None, ("DOE^JOHN", None), "ask"),
    ("", [], None, ("DOE^JOHN", "19550302"), "ask"),
    ("", [], None, (None, "19550302"), "ask"),
    ("", [], None, (None, None), "unnamed"),
    ("1955-03-02", [("DOE JOHN", "19550302")], None, ("^^^", "00000000"), "unnamed"),
    ("1955-03-02", [("DOE JOHN", "19550302")], "1955-03-02", ("DOE^JOHN", "19550302"), "ok"),
    ("1955-03-02", [("DOE JOHN", "19550302")], "1955-03-02", ("DOE^JIM", "19550302"), "ask"),
    ("1955-03-02", [], "1955-03-02", ("DOE^JOHN", "19550302"), "ask"),
    ("", TWO_PEOPLE, None, ("DOE^JOHN", "19850101"), "ask"),               # a son of the same name
    ("", TWO_PEOPLE, None, ("DOE^JOHN", "19550302"), "ask"),
    ("", TWO_PEOPLE, None, ("ROE^JANE", None), "ask"),
    ("", TWO_PEOPLE, None, (None, None), "unnamed"),
    ("1955-03-02", TWO_PEOPLE, None, ("DOE^JOHN", "19550302"), "ok"),
    ("1955-03-02", TWO_PEOPLE, None, ("DOE^JOHN", "19850101"), "ask"),
])
def test_every_verdict_in_a_real_import(mv, cd, dob, scans, twin, patient, verdict):
    profile_store.set_info(1, {"dob": dob})
    for n, (name, birth) in enumerate(scans):
        db.upsert_study(f"earlier {n}", profile_id=1, patient_name=name, patient_birth=birth)
    if twin:
        person("Jim", twin)
    before = state()
    jid = start(burn(cd / "a", name=patient[0], birth=patient[1]))
    if verdict == "ask":
        [asked] = question(jid)
        assert asked == {"key": "p1", "name": (patient[0] or "").replace("^", " "), "images": 3,
                         "birth": patient[1] if patient[1] and patient[1] != "19551399" else ""}
        assert state() == before
        answer(jid, p1=1)
    text = "Imported 3 images in 1 study"
    assert job(jid) == {"status": "done", "question": None, "message": text + (f". {UNNAMED}" if verdict == "unnamed" else "")}
    assert (1, "1.2.3") in whose() and sum(library().values()) == 3


def test_disc_without_a_name_says_so(dad, cd):
    jid = start(burn(cd / "a", name=None, birth=None))
    assert job(jid)["status"] == "done" and job(jid)["message"].endswith(". " + UNNAMED)
    assert whose() == [(dad, "1.2.3")]


@pytest.mark.parametrize("series", ["2.7.1.1", "2.7.1.2"], ids=["in the same series", "in another series"])
@pytest.mark.parametrize("first", ["named", "unnamed"])
@pytest.mark.parametrize("who", ["anna", "dad", None])
def test_images_without_a_name_go_with_the_others_of_their_study(dad, anna, cd, series, first, who):
    burn(cd / ("1" if first == "named" else "2"), **JANE)
    burn(cd / ("2" if first == "named" else "1"), **JANE | NOBODY | {"series": series}, first=4)
    before = state()
    jid = start(cd)
    assert question(jid) == [{"key": "p1", "name": "ROE JANE", "birth": "19800101", "images": 6}]
    pid = {"anna": anna, "dad": dad, None: None}[who]
    answer(jid, p1=pid)
    assert images() == ({(pid, "2.7.1"): 6} if who else {})
    assert job(jid)["message"] == ("Imported 6 images in 1 study" if who else "Nothing was imported. Left out 6 images.")
    assert who or state() == before


@pytest.mark.parametrize("who", ["anna", None])
def test_a_study_that_names_nobody_still_goes_to_the_open_person(dad, anna, cd, who):
    """Whatever is said about the others in the folder."""
    burn(cd / "a", **JANE)
    burn(cd / "a", **JANE | NOBODY, first=4)
    burn(cd / "b", **NOBODY, study="3.1", series="3.1.1", images=2)
    jid = start(cd)
    assert [(q["name"], q["images"]) for q in question(jid)] == [("ROE JANE", 6)]
    answer(jid, p1=anna if who else None)
    assert images() == {(dad, "3.1"): 2} | ({(anna, "2.7.1"): 6} if who else {})
    assert job(jid)["message"] == (f"Imported 8 images in 2 studies. {UNNAMED}" if who else
                                   f"Imported 2 images in 1 study. Left out 6 images. {UNNAMED}")


def test_images_without_a_name_in_a_study_of_two_patients_are_asked_about(dad, anna, cd):
    """John's needn't be asked about, but these could just as well be Jane's."""
    db.upsert_study("earlier", profile_id=dad, patient_name="DOE JOHN", patient_birth="19550302")
    for study in ("2.7.1", "2.8.1"):
        burn(cd / study / "0", **NOBODY, study=study, series=f"{study}.3", images=1)      # read first, asked about last
        burn(cd / study / "1", **JANE | {"study": study, "series": f"{study}.1"}, images=3)
        burn(cd / study / "2", **JOHN, study=study, series=f"{study}.2", images=2)
    jid = start(cd)
    assert question(jid) == [{"key": "p1", "name": "ROE JANE", "birth": "19800101", "images": 6},
                             {"key": "p2", "name": "", "birth": "", "images": 1}, {"key": "p3", "name": "", "birth": "", "images": 1}]
    answer(jid, p1=anna, p2=anna, p3=None)
    assert images() == {(dad, "2.7.1"): 2, (dad, "2.8.1"): 2, (anna, "2.7.1"): 4, (anna, "2.8.1"): 3}
    assert job(jid)["message"] == "Imported 11 images in 4 studies. Left out 1 image."


def test_images_without_a_name_go_along_when_nobody_has_to_be_asked(dad, cd):
    profile_store.set_info(dad, {"dob": "1980-01-01"})
    burn(cd / "a", **JANE)
    burn(cd / "a", **JANE | NOBODY, first=4)
    assert job(start(cd)) == {"status": "done", "message": "Imported 6 images in 1 study", "question": None}
    assert images() == {(dad, "2.7.1"): 6}


def test_a_son_of_the_same_name_gets_all_of_his_study(dad, anna, cd):
    """Some of its images only have the name, which is on his father's earlier scans as well."""
    db.upsert_study("earlier", profile_id=dad, patient_name="DOE JOHN", patient_birth="19550302")
    burn(cd / "a", **JOHN | {"birth": "19850101"})
    burn(cd / "a", **JOHN | {"birth": None}, first=4)
    jid = start(cd)
    assert question(jid) == [{"key": "p1", "name": "DOE JOHN", "birth": "19850101", "images": 6}]
    answer(jid, p1=anna)
    assert images() == {(anna, "1.2.3"): 6}


SPELLINGS = pytest.mark.parametrize("spelling", ["DOE^JOHN^A", "Doe^John", "JOHN^DOE"])


@SPELLINGS
def test_a_son_gets_all_of_his_study_however_his_name_is_written(dad, anna, cd, spelling):
    db.upsert_study("earlier", profile_id=dad, patient_name="DOE JOHN", patient_birth="19550302")
    burn(cd / "a", **JOHN | {"birth": "19850101"})
    burn(cd / "a", **JOHN | {"birth": None, "name": spelling}, first=4)
    jid = start(cd)
    assert question(jid) == [{"key": "p1", "name": "DOE JOHN", "birth": "19850101", "images": 6}]
    answer(jid, p1=anna)
    assert images() == {(anna, "1.2.3"): 6} and job(jid)["message"] == "Imported 6 images in 1 study"


@SPELLINGS
def test_two_spellings_of_one_patient_are_one_question(dad, anna, cd, spelling):
    """In one study and in two. Nor is there one about the images without a name."""
    burn(cd / "a", **JOHN)
    burn(cd / "a", **JOHN | {"name": spelling}, first=4)
    burn(cd / "a", **JOHN | NOBODY, first=7)
    burn(cd / "b", **JOHN | {"name": spelling}, study="1.2.4", series="1.2.4.1")
    jid = start(cd)
    shown = "DOE JOHN A" if spelling == "DOE^JOHN^A" else "DOE JOHN"        # nothing it says is left out
    assert question(jid) == [{"key": "p1", "name": shown, "birth": "19550302", "images": 12}]
    answer(jid, p1=anna)
    assert images() == {(anna, "1.2.3"): 9, (anna, "1.2.4"): 3} and born(anna) == "1955-03-02"


@pytest.mark.parametrize("birth", [None, "20240101"], ids=["no birth date", "one birth date"])
@pytest.mark.parametrize("study", ["7.1", "7.2"], ids=["one study", "two"])
@pytest.mark.parametrize("one, two", [("DOE^BABY BOY^A", "DOE^BABY BOY^B"), ("DOE^TWIN 1", "DOE^TWIN 2"), ("DOE^JOHN^A", "DOE^JOHN^B"),
                                      ("PATIENT^001", "PATIENT^002"), ("ANON001", "ANON002")])
def test_names_that_differ_in_an_initial_or_a_number_are_two_questions(dad, anna, cd, one, two, study, birth):
    burn(cd / "a", name=one, birth=birth, study="7.1", series="7.1.1")
    burn(cd / "b", name=two, birth=birth, study=study, series="7.2.1", images=2)
    jid = start(cd)
    assert question(jid) == [{"key": "p1", "name": one.replace("^", " "), "birth": birth or "", "images": 3},
                             {"key": "p2", "name": two.replace("^", " "), "birth": birth or "", "images": 2}]
    answer(jid, p1=dad, p2=anna)
    assert images() == {(dad, "7.1"): 3, (anna, study): 2}


@pytest.mark.parametrize("first", ["DOE^JOHN", "DOE^JOHN^A"])
@pytest.mark.parametrize("copies", [False, True], ids=["other images", "the same images"])
def test_every_way_a_name_is_written_has_to_be_theirs(dad, cd, first, copies):
    """John could be John B, who is open. John A is not, and these are his."""
    db.upsert_study("earlier", profile_id=dad, patient_name="DOE JOHN B", patient_birth="19550302")
    second = "DOE^JOHN" if first == "DOE^JOHN^A" else "DOE^JOHN^A"
    burn(cd / "a", name=first, birth=None)
    burn(cd / "b", name=second, birth=None, first=1 if copies else 4)
    assert question(start(cd)) == [{"key": "p1", "name": "DOE JOHN A", "birth": "", "images": 3 if copies else 6}]


@pytest.mark.parametrize("earlier, twins, name, birth, verdict", [
    ("DOE BABY GIRL A", "DOE BABY GIRL B", "DOE^BABY GIRL^A", "20240101", "ok"),
    ("DOE BABY GIRL A", "DOE BABY GIRL B", "DOE^BABY GIRL^B", "20240101", "ask"),
    ("DOE BABY GIRL A", "DOE BABY GIRL B", "DOE^BABY GIRL", "20240101", "ask"),
    ("DOE BABY GIRL A", "DOE BABY GIRL B", "DOE^BABY GIRL^A", None, "ok"),
    ("DOE BABY GIRL A", "DOE BABY GIRL B", "DOE^BABY GIRL^B", None, "ask"),
    ("DOE BABY GIRL A", "DOE BABY GIRL B", "DOE^BABY GIRL", None, "ask"),
    ("DOE BABY GIRL", "DOE BABY GIRL", "DOE^BABY GIRL", "20240101", "ask"),
    ("DOE BABY GIRL A", "DOE BABY GIRL", "DOE^BABY GIRL^A", "20240101", "ask"),
    ("DOE BABY GIRL A", None, "DOE^BABY GIRL^A", "20240101", "ok"),
    ("DOE BABY GIRL A", None, "DOE^BABY GIRL^B", "20240101", "ask"),
    ("DOE TWIN 1", "DOE TWIN 2", "DOE^TWIN 1", "20240101", "ok"),
    ("DOE TWIN 1", "DOE TWIN 2", "DOE^TWIN 2", "20240101", "ask"),
    ("DOE TWIN 1", "DOE TWIN 2", "DOE^TWIN", "20240101", "ask"),
])
def test_the_disc_of_a_twin(mv, cd, earlier, twins, name, birth, verdict):
    """Newborn twins are often registered as one name with A and B, or 1 and 2."""
    emma, mia = person("Emma", "2024-01-01"), person("Mia", "2024-01-01")
    db.upsert_study("hers", profile_id=emma, patient_name=earlier, patient_birth="20240101")
    if twins:
        db.upsert_study("the twin's", profile_id=mia, patient_name=twins, patient_birth="20240101")
    before = state()
    jid = start(burn(cd / "a", name=name, birth=birth), emma)
    if verdict == "ask":
        assert question(jid) == [{"key": "p1", "name": name.replace("^", " "), "birth": birth or "", "images": 3}]
        assert state() == before
        answer(jid, p1=mia)
    assert images() == {(emma if verdict == "ok" else mia, "1.2.3"): 3} and job(jid)["message"] == "Imported 3 images in 1 study"


def test_a_twins_disc_with_images_that_leave_the_letter_out(mv, cd):
    """Those could be the other's."""
    emma, _ = person("Emma", "2024-01-01"), person("Mia", "2024-01-01")
    db.upsert_study("hers", profile_id=emma, patient_name="DOE BABY GIRL A", patient_birth="20240101")
    burn(cd / "a", name="DOE^BABY GIRL^A", birth="20240101")
    burn(cd / "b", name="DOE^BABY GIRL", birth="20240101", first=4)
    assert [(q["name"], q["images"]) for q in question(start(cd, emma))] == [("DOE BABY GIRL A", 6)]


def folder_of_several(cd, *patients):
    """A study for each (name, birth date). The first has 1 image, the second 2, and so on."""
    for n, (name, birth) in enumerate(patients, 1):
        burn(cd / str(n), name=name, birth=birth, study=f"7.{n}", series=f"7.{n}.1", images=n)
    return cd


GIRL, GIRL_A, GIRL_B = [(name, "20240101") for name in ("DOE^BABY GIRL", "DOE^BABY GIRL^A", "DOE^BABY GIRL^B")]


NO_DATE_A, NO_DATE_B = (GIRL_A[0], None), (GIRL_B[0], None)


def import_several(cd, patients, pid, asked, other):
    """Asks about those (1 is the first) and nobody else. The other person gets them, and the one that is open the rest."""
    before = state()
    jid = start(folder_of_several(cd, *patients), pid)
    if asked:
        assert question(jid) == [{"key": f"p{k}", "name": (patients[n - 1][0] or "").replace("^", " "), "birth": patients[n - 1][1] or "",
                                  "images": n} for k, n in enumerate(asked, 1)]
        assert state() == before
        answer(jid, **{f"p{k}": other for k in range(1, len(asked) + 1)})
    assert job(jid)["status"] == "done"
    assert images() == {(other if n in asked else pid, f"7.{n}"): n for n in range(1, len(patients) + 1)}


@pytest.mark.parametrize("earlier, twins, patients, asked", [
    (None, None, [GIRL_A, GIRL_B], [1, 2]),
    ("DOE BABY GIRL A", None, [GIRL_A, GIRL_B], [2]),
    ("DOE BABY GIRL A", None, [GIRL_B, GIRL_A], [1]),
    ("DOE BABY GIRL", None, [GIRL_A, GIRL_B], [1, 2]),                     # it could be either
    ("DOE TWIN 1", None, [("DOE^TWIN 1", "20240101"), ("DOE^TWIN 2", "20240101")], [2]),
    (None, None, [("DOE^EMMA", "20240101"), ("DOE^MAX", "20240101")], [1, 2]),
    ("DOE EMMA", None, [("DOE^EMMA", "20240101"), ("DOE^MAX", "20240101")], [2]),
    # a name that fits both of them is not settled by itself, nor is no name
    (None, None, [GIRL, GIRL_A, GIRL_B], [1, 2, 3]),
    ("DOE BABY GIRL", None, [GIRL, GIRL_A, GIRL_B], [1, 2, 3]),
    ("DOE BABY GIRL A", None, [GIRL, GIRL_A, GIRL_B], [1, 3]),
    ("DOE BABY GIRL A", None, [GIRL_A, GIRL_B, (None, "20240101")], [2, 3]),
    # the twin in MedVault counts as well
    ("DOE BABY GIRL A", "DOE BABY GIRL B", [GIRL_A, GIRL_B], [2]),
    ("DOE BABY GIRL A", "DOE BABY GIRL", [GIRL_A, GIRL_B], [1, 2]),
    ("DOE BABY GIRL", "DOE BABY BOY", [GIRL, GIRL_A, GIRL_B], [1, 2, 3]),
    # one patient, or not born the same day: the birth date says enough
    (None, None, [GIRL_A, ("Baby Girl^Doe", "20240101"), ("doe^baby girl^a", "20240101")], []),
    (None, None, [GIRL_A, (None, "20240101")], []),
    (None, None, [GIRL_A, ("DOE^PAUL", "20200505")], [2]),
    (None, None, [GIRL_A, ("DOE^BABY GIRL^B", "20240102")], [2]),          # born after midnight
    (None, None, [GIRL_A, ("DOE^BABY GIRL^B", None)], [2]),
    ("DOE EMMA", None, [("DOE^EMMA^A", None), ("DOE^MAX", None)], [2]),    # no birth date: the names decide, as ever
])
def test_twins_in_one_folder(mv, cd, earlier, twins, patients, asked):
    """That they are two people the folder says itself, also if MedVault only knows one of them."""
    emma, mia = person("Emma", "2024-01-01"), person("Mia", "2024-01-01" if twins else "")
    for who, name in ((emma, earlier), (mia, twins)):
        if name:
            db.upsert_study(f"earlier {who}", profile_id=who, patient_name=name, patient_birth="20240101")
    import_several(cd, patients, emma, asked, mia)


@pytest.mark.parametrize("dob, birth", [("2024-01-01", "20240101"), ("", None)], ids=["her birth date known", "not known"])
@pytest.mark.parametrize("earlier, patients, asked", [
    ("DOE BABY GIRL", [NO_DATE_A, NO_DATE_B], [1, 2]),
    ("DOE BABY GIRL", [GIRL_A, NO_DATE_B], [1, 2]),
    ("DOE BABY GIRL", [NO_DATE_A, GIRL_B], [1, 2]),
    ("DOE BABY GIRL A", [NO_DATE_A, NO_DATE_B], [2]),
    ("DOE BABY GIRL A", [NO_DATE_B, NO_DATE_A], [1]),
    ("DOE BABY GIRL A", [GIRL_A, NO_DATE_B], [2]),
    ("DOE BABY GIRL A", [NO_DATE_A, GIRL_B], [2]),
    ("DOE BABY GIRL A", [(GIRL[0], None), NO_DATE_A, NO_DATE_B], [1, 3]),              # the first could be either's
    # somebody who is asked about anyway changes nothing for the others
    ("DOE JOHN", [("DOE^JOHN^A", None), ("ROE^JANE", None)], [2]),
    ("DOE JOHN", [("DOE^JOHN^A", None), ("ROE^JANE", "19800101")], [2]),
    ("DOE JOHN", [("DOE^JOHN^A", "20240101"), ("ROE^JANE", None)], [2]),
    ("DOE JOHN", [("DOE^JOHN^A", "20240101"), ("ROE^JANE", "19800101")], [2]),
    ("DOE JOHN", [("DOE^JOHN^A", None), ("ROE^JANE", None), (None, "19800101")], [2, 3]),
])
def test_no_import_gives_one_person_two_peoples_scans_unasked(mv, cd, dob, birth, earlier, patients, asked):
    """Whether they'd go in by their birth date or by their name."""
    emma, mia = person("Emma", dob), person("Mia")
    db.upsert_study("hers", profile_id=emma, patient_name=earlier, patient_birth=birth)
    import_several(cd, patients, emma, asked, mia)


@pytest.mark.parametrize("dob, patients, asked", [
    # with a birth date she'd go in by that, and he by his name
    ("2024-01-01", [("DOE^JOHN^A", None), ("ROE^JANE", "20240101")], [1, 2]),
    ("2024-01-01", [("DOE^JOHN", None), ("ROE^JANE", "20240101")], [2]),
    ("2024-01-01", [("DOE^JOHN", None), ("ROE^JANE", None), (None, "20240101")], [2]),
    ("", [("DOE^JOHN^A", "20240101"), ("ROE^JANE", "20240101")], [2]),
    # father and son
    ("", [("DOE^JOHN", "19550302"), ("DOE^JOHN", "19850101")], [1, 2]),
    ("", [("DOE^JOHN^A", "19550302"), ("DOE^JOHN^B", "19850101")], [1, 2]),
    ("", [("DOE^JOHN", None), ("DOE^JOHN", "19550302"), ("DOE^JOHN", "19850101")], [1, 2, 3]),
    ("1955-03-02", [("DOE^JOHN", None), ("DOE^JOHN", "19550302"), ("DOE^JOHN", "19850101")], [1, 3]),
    ("", [("DOE^JOHN", None), ("DOE^JOHN", "19550302")], []),
])
def test_different_people_are_told_apart_by_name_or_birth_date(mv, cd, dob, patients, asked):
    john, jane = person("John", dob), person("Jane")
    db.upsert_study("his", profile_id=john, patient_name="DOE JOHN", patient_birth=None)
    import_several(cd, patients, john, asked, jane)


def test_every_way_the_others_name_is_written_counts(mv, cd):
    """Some images of girl A don't have the letter. Then those of girl B could be hers, whoever has them."""
    emma = person("Emma", "2024-01-01")
    db.upsert_study("hers", profile_id=emma, patient_name="DOE BABY GIRL B", patient_birth="20240101")
    folder_of_several(cd, GIRL_A, GIRL_B)
    assert [q["name"] for q in question(start(cd, emma))] == ["DOE BABY GIRL A"]
    burn(cd / "1", name="DOE^BABY GIRL", birth=None, study="7.1", series="7.1.1", first=2)
    assert [q["name"] for q in question(start(cd, emma))] == ["DOE BABY GIRL A", "DOE BABY GIRL B"]


@pytest.mark.parametrize("twin", [False, True], ids=["alone", "with a twin they can't see"])
@pytest.mark.parametrize("earlier, asked", [(None, ["DOE BABY GIRL A", "DOE BABY GIRL B"]), ("DOE BABY GIRL A", ["DOE BABY GIRL B"])])
def test_everybody_is_asked_about_twins_in_their_own_folder(mv, cd, monkeypatch, earlier, asked, twin):
    """It tells nobody anything about people they can't open."""
    creator, shared = add_login("creator"), add_login("shared")
    emma = person("Emma", "2024-01-01", creator)
    share(emma, shared)
    if twin:
        person("Mia", "2024-01-01", creator)
    if earlier:
        db.upsert_study("hers", profile_id=emma, patient_name=earlier, patient_birth="20240101")
    folder_of_several(cd, GIRL_A, GIRL_B)
    monkeypatch.setattr(config, "LOGIN", True)
    for login in (creator, shared):
        jid = upload(cd, client=login_client(login, emma))[1]
        take()
        assert [q["name"] for q in question(jid)] == asked


def test_another_name_in_the_same_study_is_somebody_else(dad, anna, cd):
    burn(cd / "a", **JOHN)
    burn(cd / "a", **JOHN | {"name": "DOE^JANE", "birth": None}, first=4)
    burn(cd / "a", **JOHN | {"name": "DOE^JIM"}, first=7)
    jid = start(cd)
    assert [(q["name"], q["birth"], q["images"]) for q in question(jid)] == [
        ("DOE JOHN", "19550302", 3), ("DOE JANE", "", 3), ("DOE JIM", "19550302", 3)]
    answer(jid, p1=dad, p2=anna, p3=None)
    assert images() == {(dad, "1.2.3"): 3, (anna, "1.2.3"): 3}


def test_nothing_is_stored_before_the_answer(dad, anna, both):
    burn(both / "3", name=None, birth=None, study="3.1", series="3.1.1")
    db.upsert_study("earlier", profile_id=dad, patient_name="ROE JANE", patient_birth="19800101")
    before = state()
    jid = start(both)
    assert question(jid) == [{"key": "p1", "name": "DOE JOHN", "birth": "19550302", "images": 3}]
    assert job(jid)["message"] == "Whose scans are these?"
    assert state() == before                 # not the ones it needn't ask about either
    answer(jid, p1=anna)
    assert whose() == [(dad, "2.7.1"), (dad, "3.1"), (dad, "earlier"), (anna, "1.2.3")]
    assert job(jid)["message"] == f"Imported 8 images in 3 studies. {UNNAMED}"


def test_answer_can_split_a_mixed_folder(dad, anna, both):
    burn(both / "3", study="3.1", series="3.1.1", name="POE^JIM", birth="19900101", images=4)
    jid = start(both)
    assert [(q["key"], q["name"], q["images"]) for q in question(jid)] == [
        ("p1", "DOE JOHN", 3), ("p2", "ROE JANE", 2), ("p3", "POE JIM", 4)]
    answer(jid, p1=dad, p2=anna, p3=None)
    assert whose() == [(dad, "1.2.3"), (anna, "2.7.1")]
    assert job(jid) == {"status": "done", "message": "Imported 5 images in 2 studies. Left out 4 images.", "question": None}
    assert (born(dad), born(anna)) == ("1955-03-02", "1980-01-01")


def test_two_patients_can_be_one_person(dad, both):
    """The disc of somebody who has changed names. Two birth dates can't both be right, so neither is saved."""
    jid = start(both)
    answer(jid, p1=dad, p2=dad)
    assert whose() == [(dad, "1.2.3"), (dad, "2.7.1")] and born(dad) == ""


def test_a_clean_up_that_fails_changes_nothing_about_the_import(dad, cd, monkeypatch, caplog):
    """All is stored by then. What there is to remove goes at the next start."""
    [old] = store(burn(cd / "a", **JOHN | NOBODY))
    burn(cd / "a", **JOHN, first=4)
    jid, real = start(cd, auto=True), db.rows
    assert question(jid)

    def locked(sql, args=()):
        if sql.startswith("SELECT path, created_at FROM removals"):
            raise sqlite3.OperationalError("database is locked")
        return real(sql, args)
    with monkeypatch.context() as m:
        m.setattr(db, "rows", locked)
        answer(jid, p1=dad)
    assert job(jid) == {"status": "done", "message": "Imported 3 images in 1 study", "question": None}
    assert born(dad) == "1955-03-02" and [r["study_uid"] for r in rows("jobs") if r["kind"] == "analyze"] == [old]
    assert "database is locked" in caplog.text and len(rows("removals")) == 1       # the folder they were copied to
    removal.finish()
    assert rows("removals") == [] and list(library().values()) == [6] and len(list((config.LIBRARY_DIR / old).iterdir())) == 1


def test_a_clean_up_that_fails_hides_no_other_error(dad, cd, monkeypatch):
    jid, real = start(burn(cd / "a", **JOHN)), db.rows
    shutil.rmtree(cd / "a")

    def locked(sql, args=()):
        if sql.startswith("SELECT path, created_at FROM removals"):
            raise sqlite3.OperationalError("database is locked")
        return real(sql, args)
    with monkeypatch.context() as m:
        m.setattr(db, "rows", locked)
        answer(jid, p1=dad)
    assert job(jid) == {"status": "error", "message": SWAPPED, "question": None}
    removal.finish()
    assert rows("removals") == [] and library() == {} and list(config.LIBRARY_DIR.iterdir()) == []


# ---- the birth date --------------------------------------------------------------------------------------------------

def test_yes_saves_the_birth_date_when_empty(dad, anna, cd):
    jid = start(burn(cd / "a", **JOHN))
    answer(jid, p1=dad)
    assert born(dad) == "1955-03-02" and born(anna) == ""
    assert job(start(burn(cd / "b", study="1.2.4", series="1.2.4.1")))["status"] == "done"       # and isn't asked again


@pytest.mark.parametrize("who", ["dad", "anna"])
def test_no_birth_date_is_saved_next_to_scans_with_another(dad, anna, cd, who):
    """Somebody else's disc, put with theirs all the same. Else the next one of that patient would go in without a
    question, and the AI would be told a wrong age about the scans that were there."""
    pid = {"dad": dad, "anna": anna}[who]
    db.upsert_study("earlier", profile_id=pid, patient_name="DOE JOHN", patient_birth="19550302")
    answer(start(burn(cd / "a", **JANE)), p1=pid)
    assert born(dad) == born(anna) == "" and images() == {(pid, "2.7.1"): 3}
    question(start(burn(cd / "b", **JANE | {"study": "2.7.2", "series": "2.7.2.1"}), pid))


def test_no_birth_date_is_saved_when_another_comes_in_at_the_same_time(dad, cd):
    """John's scans were theirs without a question, by the name."""
    db.upsert_study("earlier", profile_id=dad, patient_name="DOE JOHN")
    burn(cd / "a", **JOHN)
    burn(cd / "b", **JANE)
    jid = start(cd)
    assert [q["name"] for q in question(jid)] == ["ROE JANE"]
    answer(jid, p1=dad)
    assert born(dad) == "" and images() == {(dad, "1.2.3"): 3, (dad, "2.7.1"): 3}


def test_the_birth_date_of_the_earlier_scans_is_saved(dad, cd):
    db.upsert_study("earlier", profile_id=dad, patient_name="DOE JOHN", patient_birth="19550302")
    person("Jim", "1955-03-02")
    jid = start(burn(cd / "a", **JOHN | {"name": "DOE^JIM"}))         # which of the two is it?
    answer(jid, p1=dad)
    assert born(dad) == "1955-03-02"


def test_scans_of_two_people_settle_nothing_until_somebody_sees_to_it(dad, anna, cd):
    """A library from before profiles can be like that: everybody's scans are in one."""
    for study, (name, birth) in zip(("e1", "e2"), TWO_PEOPLE):
        db.upsert_study(study, profile_id=dad, patient_name=name, patient_birth=birth)
    n = iter(range(9))
    disc = lambda: start(burn(cd / str(k := next(n)), **JOHN, study=f"5.{k}", series=f"5.{k}.1"))
    answer(jid := disc(), p1=dad)
    assert job(jid)["status"] == "done" and born(dad) == ""
    assert question(disc())                                        # yes doesn't end it
    db.execute("UPDATE studies SET profile_id=? WHERE study_uid='e2'", (anna,))
    assert job(disc())["status"] == "done"
    db.execute("UPDATE studies SET profile_id=? WHERE study_uid='e2'", (dad,))
    assert question(disc())
    profile_store.set_info(dad, {"dob": "1955-03-02"})
    assert job(disc())["status"] == "done"


def test_yes_keeps_an_existing_birth_date(mv, cd):
    profile_store.set_info(1, {"dob": "1955-03-03", "sex": "male"})
    jid = start(burn(cd / "a", **JOHN))
    answer(jid, p1=1)
    assert whose() == [(1, "1.2.3")] and born(1) == "1955-03-03" and profile_store.get_info(1)["sex"] == "male"


def test_yes_keeps_one_typed_in_meanwhile(dad, cd):
    jid = start(burn(cd / "a", **JOHN))
    jobs.answer_import(jid, {"p1": dad})
    profile_store.set_info(dad, {"dob": "1955-03-03"})
    take()
    assert born(dad) == "1955-03-03"


@pytest.mark.parametrize("birth, who", [(None, "dad"), ("19551399", "dad"), ("19550302", None)],
                         ids=["the disc has none", "an impossible one", "left out"])
def test_when_no_birth_date_is_saved(dad, anna, cd, birth, who):
    jid = start(burn(cd / "a", birth=birth))
    answer(jid, p1=dad if who else None)
    assert job(jid)["status"] == "done" and born(dad) == born(anna) == ""


def test_no_birth_date_is_saved_without_a_question(dad, cd):
    """Nobody has said yes to it: the name was the same."""
    db.upsert_study("earlier", profile_id=dad, patient_name="DOE JOHN")
    assert job(start(burn(cd / "a", **JOHN)))["status"] == "done" and born(dad) == ""


# ---- text that can't be sent, or is endless ---------------------------------------------------------------------------

def test_a_name_with_half_a_character(dad, anna, cd):
    """An old character set can give one, and no page can be sent with it: nobody could answer."""
    disc = burn(cd / "a", **JOHN, SpecificCharacterSet="utf_7")
    for p in disc.iterdir():
        raw = p.read_bytes()
        assert raw.count(b"DOE^JOHN") == raw.count(b"CT CHEST") == 1
        p.write_bytes(raw.replace(b"DOE^JOHN", b"DOE+2AA-").replace(b"CT CHEST", b"CT +2AA-"))
    jid = start(disc)
    r = api_client(dad).get("/api/jobs")
    assert r.status_code == 200 and r.json()[0]["question"] == [{"key": "p1", "name": "DOE", "birth": "19550302", "images": 3}]
    r = api_client(dad).post(f"/api/imports/{jid}/answer", json={"answers": {"p1": anna}})
    assert r.status_code == 200
    take()
    [study] = rows("studies")
    assert (study["patient_name"], study["description"], study["profile_id"]) == ("DOE", "CT", anna)
    assert api_client(anna).get("/api/studies").status_code == 200
    db.execute("DELETE FROM profile_info WHERE profile_id=?", (anna,))
    db.execute("UPDATE studies SET patient_birth=NULL")
    assert job(start(disc, anna)) == {"status": "done", "message": jobs.NOTHING_NEW, "question": None}      # the same name


def test_an_endless_name_is_not_sent_whole(dad, cd):
    jid = start(burn(cd / "a", name="R" * 60_000, birth=None))
    [asked] = question(jid)
    assert set(asked["name"]) == {"R"} and len(asked["name"]) <= 300 and len(api_client().get("/api/jobs").text) < 1000
    answer(jid, p1=dad)
    assert job(start(burn(cd / "b", name="R" * 60_000, birth=None, study="1.2.4")))["status"] == "done"


# ---- answers ---------------------------------------------------------------------------------------------------------

NO_ANSWER = [None, {}, [], "p1", {"p1": 1}, {"p2": 1}, {"p1": 1, "p2": None, "p3": 1}, {"p1": 1, "p3": None}, {"p1": 1, "p2": True},
             {"p1": 1, "p2": "1"}, {"p1": 1, "p2": 1.0}, {"p1": 1, "p2": [1]}, {"p1": 1, "p2": {"p2": 1}}, {"P1": 1, "p2": 1}]


@pytest.mark.parametrize("answers", NO_ANSWER, ids=str)
def test_an_answer_that_is_not_one(dad, both, answers):
    jid = start(both)
    asked = job(jid)
    r = api_client().post(f"/api/imports/{jid}/answer", json={"answers": answers})
    assert r.status_code == 400 and r.json() == {"detail": "Say for each of them whose scans they are, or leave them out"}
    assert job(jid) == asked and jobs._import_q.empty()
    assert api_client().post(f"/api/imports/{jid}/answer", json={}).status_code == 400
    r = api_client().post(f"/api/imports/{jid}/answer", json={"answers": {"p1": dad, "p2": None}})
    assert r.status_code == 200 and r.json() == {"ok": True}
    take()
    assert whose() == [(dad, "1.2.3")]


def test_an_answer_naming_nobody_there_is(dad, both):
    jid = start(both)
    for nobody in (0, -1, 99, 10 ** 30):
        r = api_client().post(f"/api/imports/{jid}/answer", json={"answers": {"p1": dad, "p2": nobody}})
        assert r.status_code == 404 and question(jid)


def test_answering_what_is_not_asking(dad, cd):
    asked = lambda jid: api_client().post(f"/api/imports/{jid}/answer", json={"answers": {"p1": dad}})
    not_asking = {"detail": "This import isn't waiting for an answer"}
    jid = start(burn(cd / "a", **JOHN))
    assert asked(jid).status_code == 200
    r = asked(jid)                                     # twice, before the worker comes to it
    assert r.status_code == 409 and r.json() == not_asking and jobs._import_q.qsize() == 1
    take()
    assert asked(jid).status_code == 409 and whose() == [(dad, "1.2.3")]
    other_kind = db.new_job("compare", "x", profile_id=dad)
    assert asked(other_kind).status_code == 409 and asked(99).status_code == 404


def test_two_answers_at_the_same_moment(dad, anna, cd, monkeypatch):
    """Two tabs. Both have seen that it is asking before either has answered."""
    jid = start(burn(cd / "a", **JOHN))
    at_once, real, codes = threading.Barrier(6), db.answered, {}

    def answered(*a):
        at_once.wait(20)
        return real(*a)
    monkeypatch.setattr(db, "answered", answered)

    def say(n):
        r = api_client().post(f"/api/imports/{jid}/answer", json={"answers": {"p1": (dad, anna)[n % 2]}})
        codes[n] = r.status_code
    threads = [threading.Thread(target=say, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    [won] = [n for n, code in codes.items() if code == 200]
    assert sorted(codes.values()) == [200, 409, 409, 409, 409, 409] and jobs._import_q.qsize() == 1
    take()
    assert whose() == [((dad, anna)[won % 2], "1.2.3")]


# ---- what others may learn from it -------------------------------------------------------------------------------------

FOLDER = "ROE_JANE_2024"        # folders are often called after the patient


@pytest.mark.parametrize("uploaded", [False, True], ids=["a folder", "an upload"])
@pytest.mark.parametrize("john, jane", [("dad", "dad"), ("dad", "anna"), ("anna", "anna"), ("dad", None), (None, "dad"), (None, None)])
def test_the_folders_name_goes_when_somebody_else_is_involved(dad, anna, cd, caplog, uploaded, john, jane):
    caplog.set_level(logging.DEBUG)
    burn(cd / FOLDER / "1", **JOHN)
    burn(cd / FOLDER / "2", **JANE, images=2)
    if uploaded:
        jid = upload(cd / FOLDER, label=FOLDER)[1]
    else:
        jid = api_client(dad).post("/api/import", json={"path": str(cd / FOLDER), "auto_analyze": True}).json()["job"]
    take()
    listed = lambda: api_client(dad).get("/api/jobs").json()
    assert [q["name"] for q in question(jid)] == ["DOE JOHN", "ROE JANE"] and FOLDER in listed()[0]["target"]
    who = {"dad": dad, "anna": anna, None: None}
    jobs.answer_import(jid, {"p1": who[john], "p2": who[jane]})
    stays = john == jane == "dad"
    row = lambda: str(db.one("SELECT * FROM jobs WHERE id=?", (jid,)))
    assert (FOLDER in row()) is stays          # at once: a restart would end the job here
    take()
    assert job(jid)["status"] == "done" and FOLDER not in job(jid)["message"]
    assert (FOLDER in row()) is (FOLDER in json.dumps(listed())) is stays
    sources = [r["source"] for r in rows("studies")]
    assert len(sources) == len([p for p in (john, jane) if p])
    if stays:
        assert all(FOLDER in s for s in sources)
    else:
        assert FOLDER not in str(dump_all_tables()) and all(s == db.OTHER_FOLDER for s in sources)
        assert [j["target"] for j in listed() if j["kind"] == "import"] == [db.OTHER_FOLDER]
        # without the times, which are numbers that can have a 1980 in them by chance
        told = [{k: v for k, v in j.items() if k not in ("created_at", "updated_at")} for j in listed()]
        assert not [w for w in ("ROE", "JANE", "Anna", "1980") if w in json.dumps(told) + str(sources)]
    logged = [r for r in caplog.records if r.name.startswith("medvault")]
    assert logged and not [r for r in logged if FOLDER in r.getMessage() + str(r.exc_text)]


@pytest.mark.parametrize("fault", ["swapped", "broken"])
def test_the_folders_name_goes_also_when_the_import_fails(dad, anna, cd, monkeypatch, caplog, fault):
    caplog.set_level(logging.DEBUG)
    disc = burn(cd / FOLDER, **JANE)
    jid = jobs.enqueue_import(dad, disc, FOLDER, False)
    take()
    if fault == "swapped":
        shutil.rmtree(disc)
    else:
        def copyfile(source, target):
            raise OSError(5, "Input/output error", str(source), None, str(target))
        monkeypatch.setattr(importer.shutil, "copyfile", copyfile)
    answer(jid, p1=anna)
    assert job(jid)["status"] == "error" and FOLDER not in str(dump_all_tables())
    assert not [r for r in caplog.records if FOLDER in r.getMessage() + str(r.exc_text)]


def test_activity_tells_nobody_where_the_rest_went(dad, anna, both, caplog):
    """Whoever shares the open person reads their Activity, and may not know of Anna at all."""
    caplog.set_level(logging.DEBUG)
    jid = start(both, auto=True)
    listed = api_client(dad).get("/api/jobs").json()
    assert [(j["id"], j["status"], [q["name"] for q in j["question"]]) for j in listed] == [(jid, "asking", ["DOE JOHN", "ROE JANE"])]
    answer(jid, p1=dad, p2=anna)
    [study] = [r for r in rows("studies") if r["profile_id"] == anna]
    [ours] = [j for j in api_client(dad).get("/api/jobs").json() if j["kind"] == "import"]
    assert ours["question"] is None and ours["message"] == "Imported 5 images in 2 studies"
    text = json.dumps(api_client(dad).get("/api/jobs").json())
    for word in ("Anna", "JANE", "ROE", "2.7.1", study["study_uid"], "19800101", "1980"):
        assert word not in text
    # and each has their own scan looked at
    assert {(r["profile_id"], db.profile_of_study(r["study_uid"])) for r in rows("jobs") if r["kind"] == "analyze"} == {
        (dad, dad), (anna, anna)}
    logged = " ".join(r.getMessage() + str(r.exc_text) for r in caplog.records)
    assert not [w for w in ("JANE", "JOHN", "19550302", "19800101") if w in logged]


def test_a_file_that_cannot_be_read_is_not_named(dad, anna, both, monkeypatch):
    """Its name, and the folder it was going to, can say whose it is."""
    jid = start(both)

    def copyfile(source, target):
        raise OSError(5, "Input/output error", str(source), None, str(target))
    monkeypatch.setattr(importer.shutil, "copyfile", copyfile)
    answer(jid, p1=None, p2=anna)
    assert job(jid) == {"status": "error", "message": "Import failed: Input/output error", "question": None}
    assert whose() == [] and born(anna) == "" and rows("removals") == [] and library() == {}


# ---- the worker, and an import that waits ---------------------------------------------------------------------------------

def upload(folder, pid=1, client=None, label=None):
    """What the browser does with "Choose folder...". Returns (batch, job)."""
    c = client or api_client(pid)
    bid = c.post("/api/uploads").json()["id"]
    for p in (p for p in folder.rglob("*") if p.is_file()):
        path = p.relative_to(folder).as_posix()
        assert c.put(f"/api/uploads/{bid}/files", params={"path": path}, content=p.read_bytes()).status_code == 200
    r = c.post(f"/api/uploads/{bid}/import", json={"auto_analyze": False, "label": label})
    assert r.status_code == 200, r.text
    return bid, r.json()["job"]


def staged():
    root = uploads.incoming()
    return ({p.name for p in root.iterdir()} if root.is_dir() else set()) | {r["id"] for r in rows("upload_batches")}


def test_the_worker_takes_the_next_job_while_one_is_asking(dad, anna, cd):
    first = jobs.enqueue_import(dad, burn(cd / "a", **JOHN), "Disc", False)
    second = jobs.enqueue_import(anna, burn(cd / "b", name=None, birth=None, study="3.1"), "Disc", False)
    threading.Thread(target=jobs._import_worker, daemon=True).start()

    def until(jid, status):
        for _ in range(200):
            if job(jid)["status"] == status:
                return True
            time.sleep(0.05)
    assert until(second, "done") and job(first)["status"] == "asking"
    jobs.answer_import(first, {"p1": anna})
    assert until(first, "done") and whose() == [(anna, "1.2.3"), (anna, "3.1")]


def test_the_uploaded_folder_stays_until_the_answer(dad, cd):
    bid, jid = upload(burn(cd / "a", **JOHN))
    take()
    assert question(jid) and staged() == {bid} and len(list((uploads.incoming() / bid).glob("IM*"))) == 3
    c = api_client()
    assert c.put(f"/api/uploads/{bid}/files", params={"path": "IM9"}, content=b"x" * 300).status_code == 409
    assert c.delete(f"/api/uploads/{bid}").status_code == c.post(f"/api/uploads/{bid}/import", json={}).status_code == 409
    answer(jid, p1=dad)
    assert staged() == set() and whose() == [(dad, "1.2.3")]


@pytest.mark.parametrize("known", [False, True])
def test_everything_left_out(dad, both, known):
    """Said in plain words, and the folder goes."""
    if known:
        db.upsert_study("earlier", profile_id=dad, patient_name="DOE JOHN", patient_birth="19550302")
        store(both / "1")
    uploads.incoming().mkdir()
    before = state()
    bid, jid = upload(both)
    take()
    asked = question(jid)
    answer(jid, **{q["key"]: None for q in asked})
    assert job(jid) == {"status": "done", "question": None, "message": f"{jobs.NOTHING_NEW}. Left out 2 images." if known
                        else "Nothing was imported. Left out 5 images."}
    assert staged() == set() and state() == before


def test_importing_again_says_there_was_nothing_new(dad, cd):
    profile_store.set_info(dad, {"dob": "1955-03-02"})
    disc = burn(cd / "a", **JOHN)
    first, second = job(start(disc, auto=True)), job(start(disc, auto=True))
    assert first["message"] == "Imported 3 images in 1 study"
    assert second == {"status": "done", "message": "Nothing new: these scans were imported before", "question": None}
    assert jobs._ai_q.qsize() == 1             # nothing to look at again
    burn(cd / "a", **JOHN, first=4, images=1)
    assert job(start(disc, auto=True))["message"] == "Imported 1 image in 1 study" and jobs._ai_q.qsize() == 2


def test_a_folder_without_scans_says_so(dad, cd):
    (cd / "readme.bin").write_bytes(b"not a scan" * 100)
    assert job(start(cd)) == {"status": "error", "message": "No DICOM images found on this disc/folder", "question": None}
    assert job(start(cd / "gone"))["message"] == "That folder isn't there any more"


@changes
def test_a_disc_swapped_while_it_waits(dad, anna, cd, change):
    burn(cd / "a" / "john", **JOHN)
    burn(cd / "a" / "jane", **JANE)
    before = state()
    jid = start(cd / "a")
    change(cd / "a" / "john")
    answer(jid, p1=dad, p2=anna)
    assert job(jid) == {"status": "error", "message": SWAPPED, "question": None}
    assert state() == before                   # Jane's isn't there either, and no birth date


# ---- somebody is deleted, or MedVault is closed, meanwhile ----------------------------------------------------------------------

@pytest.mark.parametrize("uploaded", [False, True], ids=["a folder", "an upload"])
@pytest.mark.parametrize("when", ["queued", "about to ask", "asking", "answered", "copying", "taken in"])
def test_import_into_a_deleted_profile_stores_nothing(anna, both, monkeypatch, caplog, when, uploaded):
    """Also not what was for somebody else: it was this person's import."""
    uploads.incoming().mkdir()
    before = state()
    dad = person("Dad")
    jid = upload(both, dad)[1] if uploaded else jobs.enqueue_import(dad, both, "Disc", True)
    gone = lambda: move.delete_profile(dad)
    if when not in ("queued", "about to ask"):
        take()
        assert question(jid)
        if when != "asking":
            jobs.answer_import(jid, {"p1": dad, "p2": anna})
    if when == "about to ask":
        _call(monkeypatch, db, "ask", 1, gone)
    elif when == "copying":
        _call(monkeypatch, importer.shutil, "copyfile", 4, gone)
    elif when == "taken in":
        _call(monkeypatch, importer, "_take_in", 1, gone)
    else:
        gone()
    if when == "asking":
        with pytest.raises(jobs.NotAsking):
            jobs.answer_import(jid, {"p1": dad, "p2": anna})
    while not jobs._import_q.empty():
        take()
    assert state() == before
    assert job(jid) is None and staged() == set() and jobs._ai_q.empty()
    assert when == "asking" or jobs._asking == {}
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING and r.name.startswith("medvault")]


@pytest.mark.parametrize("copying", [False, True])
def test_somebody_chosen_who_is_deleted_meanwhile_is_left_out(dad, anna, both, monkeypatch, copying):
    jid = start(both)
    jobs.answer_import(jid, {"p1": dad, "p2": anna})
    if copying:
        _call(monkeypatch, importer.shutil, "copyfile", 5, lambda: move.delete_profile(anna))
    else:
        move.delete_profile(anna)
    take()
    assert job(jid)["message"] == "Imported 3 images in 1 study. Left out 2 images."
    assert whose() == [(dad, "1.2.3")] and list(library().values()) == [3] and rows("removals") == []
    assert db.rows("SELECT * FROM profile_info WHERE profile_id=?", (anna,)) == []


def test_everybody_chosen_is_deleted_meanwhile(dad, anna, cd):
    bid, jid = upload(burn(cd / "a", **JOHN))
    take()
    jobs.answer_import(jid, {"p1": anna})
    move.delete_profile(anna)
    take()
    assert job(jid) == {"status": "done", "message": "Nothing was imported. Left out 3 images.", "question": None}
    assert staged() == set() and whose() == [] and library() == {}


def test_what_waited_for_somebody_deleted_is_not_kept_in_memory(dad, anna, cd):
    jid = start(burn(cd / "a", **JOHN), person("Gone"))
    move.delete_profile(db.one("SELECT profile_id FROM jobs WHERE id=?", (jid,))["profile_id"])
    second = start(burn(cd / "b", **JANE))
    assert set(jobs._asking) == {second}


def test_restart_while_asking(dad, anna, cd):
    bid, jid = upload(burn(cd / "a", **JOHN), label=FOLDER)
    other = api_client(anna).post("/api/uploads").json()["id"]        # one that is still being sent
    take()
    assert question(jid)
    db.init()
    assert job(jid) == {"status": "error", "message": "MedVault restarted. Import this folder again.", "question": None}
    assert FOLDER not in str(dump_all_tables())
    r = api_client().post(f"/api/imports/{jid}/answer", json={"answers": {"p1": dad}})
    assert r.status_code == 409 and jobs._import_q.empty()
    assert uploads.clean_stale() == 1 and staged() == {other}
    assert whose() == [] and library() == {}


@pytest.mark.parametrize("status", ["queued", "running"])
def test_restart_during_an_import(dad, cd, status):
    bid, jid = upload(burn(cd / "a", **JOHN))
    db.update_job(jid, status)
    db.init()
    assert job(jid)["message"] == "Interrupted (app was closed)" and uploads.clean_stale() == 1 and staged() == set()


def test_only_a_start_of_medvault_ends_a_question(dad, cd, monkeypatch):
    """Not a helper program that opens the same database."""
    jid = start(burn(cd / "a", **JOHN))
    monkeypatch.setattr(volume3d, "backfill", lambda: {"built": [], "failed": [], "needs_reanalysis": []})
    assert volume3d.main(["backfill"]) == 0
    assert question(jid)
    answer(jid, p1=dad)
    assert whose() == [(dad, "1.2.3")]


def test_a_folder_is_not_stale_while_its_import_is_not_over(dad, cd):
    """Somebody can take a day to answer."""
    bid, jid = upload(burn(cd / "a", **JOHN))

    def cleaned():
        two_days = time.time() - 2 * 86400
        os.utime(uploads.incoming() / bid, (two_days, two_days))
        uploads.clean_stale()
        return staged() == set()
    assert not cleaned()                       # queued
    db.update_job(jid, "running")
    assert not cleaned()
    take()
    assert question(jid) and not cleaned()
    jobs.answer_import(jid, {"p1": dad})
    assert not cleaned()                       # queued again
    db.update_job(jid, "error")
    assert cleaned()


# ---- logins ------------------------------------------------------------------------------------------------------------

def test_answer_cannot_name_a_strangers_profile(two_logins):
    victim, own = two_logins.victim, two_logins.own
    c = login_client(two_logins.logins["never"], own["profile"])
    before = dump_all_tables(), stored_files()
    for answers in ({"p1": own["profile"], "p2": victim["profile"]}, {"p1": victim["profile"], "p2": own["profile"]},
                    {"p1": None, "p2": victim["profile"]}, {str(victim["profile"]): own["profile"]}):
        r = c.post(f"/api/imports/{own['job']}/answer", json={"answers": answers})
        assert r.status_code == 404 and r.json() == {"detail": "Not found", "error": "Not found"}
    r = c.post(f"/api/imports/{victim['job']}/answer", json={"answers": {"p1": own["profile"], "p2": None}})
    assert r.status_code == 404 and (dump_all_tables(), stored_files()) == before
    assert job(own["job"])["status"] == "asking" and jobs._import_q.empty()
    assert c.post(f"/api/imports/{own['job']}/answer", json={"answers": {"p1": own["profile"], "p2": None}}).status_code == 200


def test_an_answer_can_name_everybody_the_login_can_open(two_logins):
    """Their own people and those shared with them, in one answer, whoever is open in that tab."""
    own, victim = two_logins.own, two_logins.victim
    extra = profile_store.create_profile("Extra", two_logins.logins["shared"])
    for open_now in (victim["profile"], extra, None):
        db.ask(victim["job"], [{"key": "p1"}, {"key": "p2"}], "Whose scans are these?")
        jobs._asking.setdefault(victim["job"], jobs._Waiting((victim["job"], "x", "x", False, False), {}, {"p1": JOHN_ID, "p2": JANE_ID}))
        c = login_client(two_logins.logins["shared"], open_now)
        r = c.post(f"/api/imports/{victim['job']}/answer", json={"answers": {"p1": victim["profile"], "p2": extra}})
        assert r.status_code == 200, r.text
    assert db.profile_of_study(own["study"]) == own["profile"]


@pytest.mark.parametrize("login", ["creator", "shared", "shared with a twin of their own", "both shared", "off"])
def test_only_who_may_open_the_twin_is_asked(mv, cd, monkeypatch, login):
    """Somebody the person is shared with could else find out, date by date, when somebody they can't see was born."""
    creator, shared = add_login("creator"), add_login("shared")
    dad, jim = person("Dad", "1955-03-02", creator), person("Jim", "1955-03-02", creator)
    share(dad, shared)
    if login == "shared with a twin of their own":
        person("Bob", "1955-03-02", shared)
    elif login == "both shared":
        share(jim, shared)
    monkeypatch.setattr(config, "LOGIN", login != "off")
    client = api_client(dad) if login == "off" else login_client(creator if login == "creator" else shared, dad)
    jid = upload(burn(cd / "a", **JOHN), client=client)[1]
    take()
    assert job(jid)["status"] == ("done" if login == "shared" else "asking")
    if login != "off":          # the other way in, for who may use the server's own folders
        db.execute("UPDATE logins SET is_owner=1")
        r = client.post("/api/import", json={"path": str(burn(cd / "b", **JOHN, study="1.2.4", series="1.2.4.1")), "auto_analyze": False})
        take()
        assert job(r.json()["job"])["status"] == ("done" if login == "shared" else "asking")


def test_a_share_that_has_ended_meanwhile(mv, cd, monkeypatch):
    """Who may open whom is looked up when the disc is compared."""
    creator, shared = add_login("creator"), add_login("shared")
    dad, jim = person("Dad", "1955-03-02", creator), person("Jim", "1955-03-02", creator)
    share(dad, shared)
    share(jim, shared)
    monkeypatch.setattr(config, "LOGIN", True)
    jid = upload(burn(cd / "a", **JOHN), client=login_client(shared, dad))[1]
    db.execute("DELETE FROM profile_shares WHERE profile_id=?", (jim,))
    take()
    assert job(jid)["status"] == "done"


def test_somebody_elses_numbers_on_a_disc_reveal_and_change_nothing(two_logins, cd):
    """The attack: send a file that carries the numbers of a scan you know somebody else has."""
    victim, own = two_logins.victim, two_logins.own
    image = importer.read_header(next((config.LIBRARY_DIR / victim["study"]).rglob("*.dcm"))).SOPInstanceUID
    c = login_client(two_logins.logins["never"], own["profile"])

    def theirs():
        tables, files = dump_all_tables(leave_out=("sessions", "sqlite_sequence", "jobs", "upload_batches")), stored_files()
        mine = {r["study_uid"] for r in db.rows("SELECT study_uid FROM studies WHERE profile_id<>?", (victim["profile"],))}
        return ({t: [r for r in rs if not any(k in r for k in mine)] for t, rs in tables.items()},
                {f: config.DATA_DIR.joinpath(f).read_bytes() for f in files if victim["study"] in f and "-" not in f})
    before, seen = theirs(), []
    assert before[1]
    for study, series, sop in ((victim["study"], victim["series"], image), ("8.8.1", "8.8.1.1", "8.8.1.1.1")):
        disc = burn(cd / study, study=study, series=series, images=1, name=None, birth=None, SOPInstanceUID=sop)
        bid, jid = upload(disc, client=c)
        take()
        [listed] = [j for j in c.get("/api/jobs").json() if j["id"] == jid]
        [scan] = [s for s in c.get("/api/studies").json() if s["dicom_uid"] == study]
        seen.append({k: v for k, v in listed.items() if k not in ("id", "created_at", "updated_at")})
        assert scan["series_count"] == 1 and c.get(f"/api/studies/{scan['study_uid']}").status_code == 200
        assert c.get(f"/api/studies/{study}").status_code == 404
    assert seen[0] == seen[1] and seen[0]["message"] == f"Imported 1 image in 1 study. {UNNAMED}"
    assert theirs() == before


def test_upload_batch_belongs_to_a_profile(two_logins):
    victim, own = two_logins.victim, two_logins.own
    for profile in (own["profile"], victim["profile"], None):
        c = login_client(two_logins.logins["never"], profile)
        for r in (c.put(f"/api/uploads/{victim['upload']}/files", params={"path": "IM2"}, content=b"x" * 300),
                  c.post(f"/api/uploads/{victim['upload']}/import", json={}), c.delete(f"/api/uploads/{victim['upload']}")):
            assert r.status_code == 404 and r.json() == {"detail": "Not found", "error": "Not found"}
    assert [p.name for p in (uploads.incoming() / victim["upload"]).iterdir()] == ["IM1"] and jobs._import_q.empty()


NOT_THE_OWNER = {"detail": 'Only whoever runs this server can import from its folders. Use "Choose folder…" instead.'}


def test_server_folders_are_for_the_server_owner(two_logins, cd):
    own = two_logins.own
    login = two_logins.logins["never"]
    c = login_client(login, own["profile"])
    for path in (str(cd), str(cd / "nowhere"), ""):
        for r in (c.get("/api/folders", params={"path": path}), c.post("/api/import", json={"path": path})):
            assert r.status_code == 403 and r.json() == NOT_THE_OWNER
    assert login_client(login).get("/api/folders").status_code == 403         # no person needed to be told that
    r = c.post("/api/import", json={"path": str(cd)}, headers={"X-Profile": str(two_logins.victim["profile"])})
    assert r.status_code == 404 and jobs._import_q.empty()
    db.execute("UPDATE logins SET is_owner=1 WHERE id=?", (login,))
    assert c.get("/api/folders", params={"path": str(cd)}).status_code == 200
    assert c.post("/api/import", json={"path": str(cd)}).status_code == 200
    r = c.post("/api/import", json={"path": str(cd)}, headers={"X-Profile": str(two_logins.victim["profile"])})
    assert r.status_code == 404 and jobs._import_q.qsize() == 1               # nor everybody's records for them


def test_without_login_whoever_is_here_may_use_folders(dad, cd):
    assert api_client().get("/api/folders", params={"path": str(cd)}).status_code == 200
    assert api_client().post("/api/import", json={"path": str(cd)}).status_code == 200


def test_an_import_that_asks_stays_in_the_list(mv):
    """The page shows the latest jobs only, but nobody could answer a question that isn't there."""
    asking = db.execute("INSERT INTO jobs (profile_id, kind, target, status, message, progress, created_at) "
                        "VALUES (1, 'import', 'Disc', 'asking', '', 0, 0)")
    for n in range(20):
        db.execute("INSERT INTO jobs (profile_id, kind, target, status, message, progress, created_at) "
                   "VALUES (1, 'analyze', 'x', 'done', '', 1, ?)", (n,))
    listed = [j["id"] for j in jobs.recent(1, 15)]
    assert len(listed) == 15 and listed[1:] == sorted(listed[1:], reverse=True)
    assert db.one("SELECT status FROM jobs WHERE id=?", (listed[0],))["status"] == "asking", asking
