"""Imports: every person gets a copy of a scan of their own, and what is on a disc goes to the right one.

"It's there" and "it's gone" are read from the tables and the folders themselves."""
import re
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY

import pytest

from helpers import burn, import_disc as store
from medvault import analysis, config, db, imaging, importer, jobs, removal, volume3d
from medvault.assistant import tools
from medvault.compare import pairing, prepare, volume
from medvault.profiles import move, store as profile_store
from medvault.profiles.disc import Patient
from medvault.tags import store as tag_store
from people import api_client, dump_all_tables

JOHN = {"name": "DOE^JOHN", "birth": "19550302"}
JANE = {"name": "ROE^JANE", "birth": "19800101", "study": "2.7.1", "series": "2.7.1.1"}


@pytest.fixture(autouse=True)
def queues(monkeypatch):
    for name in ("_import_q", "_ai_q", "_compare_q", "_mesh_q"):
        monkeypatch.setattr(jobs, name, jobs.queue.Queue())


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
                                             (importer, "_take_in", 1), (removal, "keep", 1), (importer.shutil, "move", 2)])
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
    now, there = state()
    assert now == tables
    # an image that had reached its place may stay: it is one of that scan
    assert {k: v for k, v in there.items() if not re.search(r"\.1\.[4-6]\.dcm$", k)} == files
    assert name in ("move", "keep") or there == files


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
