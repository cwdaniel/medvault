"""Deleting a person: every row and every file of theirs goes, nothing of anybody else's changes, and
whatever was still being made for them is dropped quietly.

Read from the tables and the folders themselves: the lists in the app join studies, so they look
empty anyway once those are gone."""
import logging
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pydicom
import pytest
import SimpleITK as sitk

from conftest import phantom, write_series
from helpers import import_disc
from medvault import (analysis, config, db, gpu, imaging, importer, jobs, meshes, ollama_client, removal, synthseg,
                      uploads, volume3d)
from medvault.assistant import agent
from medvault.compare import prepare, store as compare_store
from medvault.profiles import access, move, store as profile_store
from people import add_login, dump_all_tables, login_client, number_from, seed_profile

WORD, OTHER = "quimby", "zephyr"
# These hold nothing of a person: who can sign in, who is signed in, and the counters that keep a number
# from being used twice. (`removals` isn't here: it has to be empty again.)
NOT_THEIRS = ("logins", "sessions", "settings", "sqlite_sequence")


def _tables():
    return dump_all_tables(leave_out=NOT_THEIRS)


def _files():
    """Everything on disk but the database, folders too, with what is in it."""
    return {str(p.relative_to(config.DATA_DIR)): None if p.is_dir() else p.read_bytes()
            for p in config.DATA_DIR.rglob("*") if not p.name.startswith("medvault.db")}


def _state():
    return _tables(), _files()


def _changed(before):
    """What is different from the state `before`: rows by table, and names of files."""
    out = {}
    for was, now in zip(before, _state()):
        for k in {*was, *now}:
            if was.get(k) != now.get(k) or (k in was) != (k in now):
                a, b = was.get(k), now.get(k)
                out[k] = ([r for r in a if r not in b], [r for r in b if r not in a]) if isinstance(a, list) else (
                    "gone" if k not in now else "new" if k not in was else "changed")
    return out


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """The other person first, then the one to delete: what there was in between is what has to be left."""
    root = tmp_path_factory.mktemp("delete")
    work, clean = root / "work", root / "clean"
    with pytest.MonkeyPatch.context() as mp:
        _use(mp, work)
        # aligning takes long, and these scans are already aligned
        mp.setattr(prepare, "register", lambda *a, **k: sitk.Euler3DTransform())
        mp.setattr(prepare, "edge_quality", lambda *a, **k: (1.0, 1.0))
        db.init()
        logins = {name: add_login(name) for name in ("other", "theirs", "third")}
        number_from(1000)
        other = seed_profile(logins["other"], OTHER, logins["third"])
        for f in (config.LIBRARY_DIR / other["study"]).rglob("*.dcm"):    # named as an import names them
            f.rename(f.with_name(importer._safe(importer.read_header(f).SOPInstanceUID) + ".dcm"))
        without = _state()
        rowids = _rowids()
        theirs = seed_profile(logins["theirs"], WORD, logins["third"])
        profile_store.create_profile("x", None)     # so theirs isn't the highest number ...
        db.execute("DELETE FROM profiles WHERE name='x'")
        theirs["rows"] = {t: ids - rowids[t] for t, ids in _rowids().items()}
        shutil.copytree(work, clean)
        yield SimpleNamespace(work=work, clean=clean, logins=logins, other=other, theirs=theirs, without=without)


def _use(mp, folder):
    mp.setattr(config, "DATA_DIR", folder)
    mp.setattr(config, "LIBRARY_DIR", folder / "library")
    mp.setattr(config, "RESULTS_DIR", folder / "results")
    mp.setattr(config, "DB_PATH", folder / "medvault.db")


def _rowids():
    with db.conn() as c:
        return {t: {r[0] for r in c.execute(f"SELECT rowid FROM {t}")} for t in dump_all_tables()}


@pytest.fixture
def two(made, monkeypatch):
    if made.work.exists():
        shutil.rmtree(made.work)
    shutil.copytree(made.clean, made.work)
    _use(monkeypatch, made.work)
    monkeypatch.setattr(config, "LOGIN", True)
    monkeypatch.setattr(ollama_client, "chat", lambda *a, **k: "Fine.\nFLAG: no")
    monkeypatch.setattr(ollama_client, "unload_ours", lambda: None)
    monkeypatch.setattr(gpu, "free_mb", lambda: None)
    monkeypatch.setattr(synthseg, "available", lambda fresh=True: True)
    for name in ("_import_q", "_ai_q", "_compare_q", "_mesh_q"):
        monkeypatch.setattr(jobs, name, jobs.queue.Queue())
    for name in ("_mr_pending", "_ss_pending", "_mesh_pending"):
        monkeypatch.setattr(jobs, name, {})
    _forget_scans()
    yield SimpleNamespace(**vars(made), pid=made.theirs["profile"], study=made.theirs["study"],
                          series=made.theirs["series"], old=made.theirs["old_series"])
    _forget_scans()


def _forget_scans():
    imaging._index_cache.clear()
    imaging._load_file.cache_clear()


def _delete(two, name=WORD):
    return login_client(two.logins["theirs"]).request("DELETE", f"/api/profiles/{two.pid}", json={"name": name})


# ---- everything goes ----------------------------------------------------------------------------------------

def _fill_every_text(rows):
    """The word in every text field of theirs, also in one nobody has thought of here. What ties the
    records together (their ids) stays as it is."""
    with db.conn() as c:
        for table, ids in rows.items():
            texts = [r["name"] for r in c.execute(f"PRAGMA table_info({table})")
                     if r["type"] == "TEXT" and not r["pk"] and r["name"] not in ("path", "id")
                     and not r["name"].endswith(("_uid", "_uids", "_id"))]
            for col in texts:
                c.executemany(f"UPDATE {table} SET {col}=? WHERE rowid=?", [(WORD, i) for i in ids])


def _traces(v):
    """Where the word or one of their ids still is: table cells, and names of files and folders."""
    texts = [WORD, *(i for i in v.values() if isinstance(i, str))]
    numbers = {i for i in v.values() if isinstance(i, int)}
    found = []
    with db.conn() as c:
        for table in _tables():
            for row in c.execute(f"SELECT * FROM {table}"):
                found += [(table, k, row[k]) for k in row.keys()
                          if row[k] in numbers or isinstance(row[k], str) and any(t in row[k] for t in texts)]
    names = {str(n) for n in numbers}
    return found + [p for p in _files() if any(t in p for t in texts)
                    or names & {part.split(".")[0] for part in p.replace("\\", "/").split("/")}]


def test_deleting_a_person_leaves_no_trace(two, twice):
    import_disc(twice, two.pid, WORD)
    theirs = two.theirs
    without = {t: ids for t, ids in theirs["rows"].items() if t not in (*NOT_THEIRS, "removals")}
    assert [t for t, ids in without.items() if not ids] == [], "seed_profile makes nothing in these tables"
    _fill_every_text(without)
    ids = {k: v for k, v in theirs.items() if k != "rows"}
    before = _traces(ids)
    assert {t[0] for t in before if isinstance(t, tuple)} == set(without)
    assert {p.split("\\")[0].split("/")[0] for p in before if isinstance(p, str)} == {
        "library", "results", "captures", "measure_masks", "incoming", "records"}
    r = _delete(two)
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _traces(ids) == []
    tables, files = _state()
    assert tables == two.without[0]
    assert files == two.without[1]          # the other person's, byte for byte, and no folder too many


def _in_the_file(*words):
    """Which of these are in the bytes of the database file, or of a file SQLite keeps next to it."""
    data = b"".join(p.read_bytes() for p in config.DATA_DIR.glob("medvault.db*"))
    return [w for w in words if w.encode() in data]


def _write_a_lot(two, word):
    """Text of every length for their first scan, their chat and their health info, between what the other
    person writes: from a few words to more than one page of the database holds."""
    for n in range(40):
        long = f"{word} " + "and so on " * (n * n)
        for pid, study, text in ((two.pid, two.study, long), (two.other["profile"], two.other["study"], long.replace(word, OTHER))):
            db.add_finding(study, None, "vision", text, profile_id=pid)
            db.store_summary(study, text, profile_id=pid)       # in the place of the one before
            db.save_turn(pid, None, [("user", text, 1.0, None), ("assistant", text, 2.0, None)])
            profile_store.set_info(pid, {"other": text})


def test_deleted_text_is_not_left_in_the_file(two):
    """SQLite only marks the room of a deleted row as free, unless it is told to erase it."""
    _write_a_lot(two, "plugh")
    ids = [two.study, two.series, two.old]
    assert _in_the_file("plugh", WORD, *ids) == ["plugh", WORD, *ids]
    assert _delete(two).status_code == 200
    assert _in_the_file("plugh", WORD, *ids) == []
    assert _in_the_file(OTHER) == [OTHER]


def test_the_text_of_a_deleted_scan_is_not_left_in_the_file(two):
    for n in range(40):
        text = "plugh " + "and so on " * (n * n)
        db.add_finding(two.study, two.series, "vision", text, profile_id=two.pid)
        db.store_summary(two.study, text, profile_id=two.pid)
    db.execute("UPDATE studies SET reason='plugh', clinical_notes='plugh' WHERE study_uid=?", (two.study,))
    assert _in_the_file("plugh", two.study) == ["plugh", two.study]
    r = login_client(two.logins["theirs"], two.pid).delete(f"/api/studies/{two.study}")
    assert r.status_code == 200 and _in_the_file("plugh", two.study) == []
    assert _in_the_file(WORD) == [WORD]        # their other scan is still there


def test_the_other_person_goes_on_as_before(two):
    _delete(two)
    c = login_client(two.logins["other"], two.other["profile"])
    for path in ("/api/studies", "/api/chats", "/api/reports", "/api/compare/sets",
                 f"/api/captures/{two.other['capture']}.png", f"/api/series/{two.other['series']}/volume.nii.gz",
                 f"/api/measurements/{two.other['measurement']}/mask.bin"):
        assert c.get(path).status_code == 200, path
    r = login_client(two.logins["third"]).get("/api/me").json()     # both were shared with this one
    assert [p["name"] for p in r["profiles"]] == [OTHER]
    assert login_client(two.logins["theirs"]).get("/api/me").json()["profiles"] == []


@pytest.mark.parametrize("name", [None, "", "Quimby", "QUIMBY", " quimby", "quimby ", "quimb", OTHER, 7, ["quimby"]])
def test_the_name_has_to_be_typed_exactly(two, name):
    before = _state()
    r = _delete(two, name)
    assert r.status_code == 400 and r.json() == {"detail": "Type the name exactly as it is shown to delete this person"}
    assert login_client(two.logins["theirs"]).delete(f"/api/profiles/{two.pid}").status_code == 400
    assert _changed(before) == {}


def test_deleting_twice(two):
    assert _delete(two).status_code == 200
    r = _delete(two)
    assert r.status_code == 404 and r.json() == {"detail": "Not found", "error": "Not found"}
    move.delete_profile(two.pid)       # two at once: the second finds nothing left to do
    assert _changed(two.without) == {}


def test_a_number_is_never_used_again(two):
    _delete(two)
    assert profile_store.create_profile("New", two.logins["other"]) > two.pid


# ---- all at once, or not at all --------------------------------------------------------------------------------

@pytest.mark.parametrize("target, name", [(compare_store, "delete_set_rows"), (removal, "mark")])
def test_a_delete_that_fails_changes_nothing(two, monkeypatch, target, name):
    before, real = _state(), getattr(target, name)

    def fail(*a):
        real(*a)
        raise OSError("the disk is full")
    monkeypatch.setattr(target, name, fail)
    with pytest.raises(OSError):
        _delete(two)
    assert _changed(before) == {}


def test_files_that_are_locked_go_at_the_next_start(two, monkeypatch):
    folder = config.LIBRARY_DIR / two.study / two.series
    real = removal.shutil.rmtree
    with monkeypatch.context() as m:      # Windows refusing to delete a file somebody has open
        m.setattr(removal.shutil, "rmtree", lambda p, **k: None if p == folder else real(p, **k))
        assert _delete(two).status_code == 200
    assert [r["path"] for r in db.rows("SELECT path FROM removals")] == [str(folder)]
    removal.finish()
    assert _changed(two.without) == {}


def test_nothing_saved_during_the_delete_stays(two, monkeypatch):
    v, pid = two.theirs, two.pid
    owner = login_client(two.logins["theirs"], pid)
    writes = [
        lambda: compare_store.create_report(pid, WORD), lambda: compare_store.add_item(v["report"], note=WORD),
        lambda: compare_store.create_set("brain", v["series"], [v["old_series"]], "t1_3d", WORD),
        lambda: profile_store.set_info(pid, {"other": WORD}), lambda: db.new_chat(pid),
        lambda: db.save_turn(pid, None, [("user", WORD, 1.0, None)]),
        lambda: db.save_turn(pid, v["chat"], [("user", WORD, 1.0, None)]),
        lambda: db.new_job("import", WORD, profile_id=pid),
        lambda: db.upsert_study("late", profile_id=pid, patient_name=WORD),
        lambda: db.upsert_series("late", v["study"], "late"),
        lambda: jobs.enqueue_import(pid, WORD), lambda: jobs.enqueue_analysis(v["study"]),
        lambda: jobs.enqueue_segment(v["study"], v["series"]), lambda: jobs.enqueue_brain_detail(v["study"], v["series"]),
        lambda: jobs.enqueue_compare(v["compare_set"]), lambda: jobs.enqueue_meshes(v["series"], "body"),
    ]
    asks = [
        lambda: owner.post("/api/uploads"), lambda: owner.post("/api/reports", json={"title": WORD}),
        lambda: owner.post("/api/import", json={"path": str(config.DATA_DIR)}),
        lambda: owner.put(f"/api/profiles/{pid}", json={"name": WORD}),
        lambda: owner.post(f"/api/profiles/{pid}/shares", json={"username": WORD}),
        lambda: owner.post(f"/api/profiles/{pid}/hand-over", json={"share_id": v["share"]}),
    ]
    kept, answers, wrong = [], [], []
    monkeypatch.setattr(access, "is_server_owner", lambda *a: True)     # or /api/import wouldn't get that far

    def write(w):
        try:
            kept.append(w())
        except Exception as e:
            wrong.append(e)
    threads = [threading.Thread(target=write, args=(w,)) for w in writes]
    threads += [threading.Thread(target=lambda a=a: answers.append(a())) for a in asks]
    real = removal.mark

    def busy(c, paths):   # the delete holds the database here: everything has to wait for it
        for t in threads:
            t.start()
        time.sleep(1)
        return real(c, paths)
    with monkeypatch.context() as m:
        m.setattr(removal, "mark", busy)
        move.delete_profile(pid)
    for t in threads:
        t.join(60)
    assert wrong == [] and [k for k in kept if k and k != v["chat"]] == []
    assert [(r.status_code, r.json()) for r in answers] == [(404, {"detail": "Not found", "error": "Not found"})] * len(asks)
    assert _changed(two.without) == {}
    assert not jobs._mr_pending and not jobs._ss_pending and not jobs._mesh_pending


def test_nothing_is_stored_for_somebody_who_is_not_there(mv):
    assert not db.upsert_study("S", profile_id=99) and not db.upsert_study("S", profile_id=None)
    db.execute("INSERT INTO studies (study_uid, profile_id) VALUES ('left', 99)")
    assert not db.upsert_series("U", "left", "p") and not db.upsert_series("U", "nope", "p")
    assert db.new_chat(99) is None and db.save_turn(99, None, [("user", "x", 1.0, None)]) is None
    assert db.new_job("import", "x", profile_id=99) is None
    assert db.rows("SELECT * FROM chats") == []
    db.execute("INSERT INTO chats (id, profile_id) VALUES (5, 99)")
    db.save_turn(99, 5, [("user", "x", 1.0, None)])
    for table in ("series", "chat_messages", "jobs"):
        assert db.rows(f"SELECT * FROM {table}") == [], table
    assert [s["study_uid"] for s in db.rows("SELECT study_uid FROM studies")] == ["left"]
    # a study that is there keeps what it has, whoever asks
    assert db.upsert_study("S", profile_id=1, modalities="CT")
    assert not db.upsert_study("S", profile_id=99, modalities="MR")
    assert db.one("SELECT modalities FROM studies WHERE study_uid='S'")["modalities"] == "CT"
    assert db.upsert_series("U", "S", "p") and db.upsert_series("U", "S", "p")


# ---- while something is being made for them ------------------------------------------------------------------------

@pytest.fixture
def quiet(caplog):
    """Being deleted isn't a fault: nothing in the log may look like one."""
    caplog.set_level(logging.INFO)
    yield
    loud = [r.getMessage() for r in caplog.get_records("call") if r.levelno >= logging.WARNING or r.exc_info]
    assert loud == []


def _delete_at(mp, two, target, name, call=1):
    """Delete the person just as `name` runs for the `call`th time. Returns whether it came to that."""
    real, calls = getattr(target, name), []

    def late(*a, **k):
        calls.append(name)
        if len(calls) == call:
            move.delete_profile(two.pid)
        return real(*a, **k)
    mp.setattr(target, name, late)
    return lambda: len(calls) >= call


@pytest.fixture
def disc(two, tmp_path, monkeypatch):
    """A disc with two new scans on it, and one the other person has as well. It doesn't say whose they are, so
    nobody is asked."""
    folder = tmp_path / "disc"
    with monkeypatch.context() as m:
        _use(m, tmp_path / "elsewhere")
        db.init()
        profile_store.create_profile("x", None)
        for study in ("7.1", "7.2"):
            write_series(None, study_uid=study, series_uid=f"{study}.1", study_date="20260101", study_desc="CT",
                         series_desc="AX", volume=phantom(shape=(3, 16, 16)), spacing=(1, 1, 1),
                         extra={"PatientName": None})
        shutil.move(config.LIBRARY_DIR, folder)
    for f in (config.LIBRARY_DIR / two.other["study"]).rglob("*.dcm"):      # 20 images, read first
        ds = pydicom.dcmread(f)
        del ds.PatientName
        (folder / "0").mkdir(exist_ok=True)
        ds.save_as(folder / "0" / f.name)
    _forget_scans()
    return folder


@pytest.fixture
def twice(two, tmp_path, monkeypatch):
    """A disc that has one series number in two studies, 3 images each. The second has a series of its own too."""
    with monkeypatch.context() as m:
        _use(m, tmp_path / "elsewhere")
        db.init()
        for study, series in (("8.1", "8.9"), ("8.2", "8.9"), ("8.2", "8.3")):
            write_series(None, study_uid=study, series_uid=series, study_date="20260101", study_desc=WORD,
                         series_desc="AX", volume=phantom(shape=(3, 16, 16)), spacing=(1, 1, 1))
        return shutil.move(config.LIBRARY_DIR, tmp_path / "twice")


def _images():
    """The images there are, by folder in the library."""
    folders = [p.parent.relative_to(config.LIBRARY_DIR).as_posix() for p in config.LIBRARY_DIR.rglob("*.dcm")]
    return {f: folders.count(f) for f in folders}


def _mine(series):
    """Our keys of a series on a disc, as [(study, series)]."""
    return [(r["study_uid"], r["series_uid"]) for r in db.rows(
        "SELECT s.* FROM series s JOIN studies st USING(study_uid) WHERE s.dicom_uid=? ORDER BY st.dicom_uid", (series,))]


def test_a_series_number_in_two_studies_is_a_series_in_each(two, twice, caplog):
    """Its line in the database points to one folder, so images of the other study in there, or in a second one,
    would be found by nobody and stay when both studies are deleted."""
    before = _images()
    counts = [import_disc(twice, two.pid) for _ in range(2)]     # and again
    (one, first), (other, second) = _mine("8.9")
    [(also, alone)] = _mine("8.3")
    assert other == also != one and first != second
    kept = {f"{one}/{first}": 3, f"{other}/{second}": 3, f"{other}/{alone}": 3}
    assert _images() == before | kept
    assert {f"{r['study_uid']}/{r['series_uid']}": r["num_files"]
            for r in db.rows("SELECT * FROM series WHERE dicom_uid LIKE '8.%'")} == kept
    assert counts == [{one: 3, other: 6}, {}] and not [r for r in caplog.records if r.levelno >= logging.WARNING]
    move.delete_study(one)
    assert _images() == before | {k: 3 for k in kept if k.startswith(other)}
    move.delete_study(other)
    assert _images() == before


def test_numbers_that_somebody_else_has_already_are_no_reason_to_leave_anything_out(two, twice):
    """And nothing of theirs changes, or takes in anything of it."""
    db.execute("INSERT INTO studies (study_uid, dicom_uid, profile_id) VALUES ('anna', '8.2', ?)", (two.other["profile"],))
    for series in ("8.9", "8.3"):
        db.upsert_series(series, "anna", config.LIBRARY_DIR / "anna" / series)
    before = _state()
    assert sorted(import_disc(twice, two.pid).values()) == [3, 6]
    now = _state()
    assert all(set(rows) <= set(now[0][table]) for table, rows in before[0].items())
    assert {k: now[1][k] for k in before[1]} == before[1]
    assert {db.profile_of_series(series) for _, series in _mine("8.9") + _mine("8.3") if series not in ("8.9", "8.3")} == {two.pid}


@pytest.fixture
def crafted(two, tmp_path, monkeypatch):
    """crafted(study, series): a disc with one image, on which these are the scan's own numbers. Its
    folder in the library is named after them."""
    def make(study, series):
        with monkeypatch.context() as m:
            _use(m, tmp_path / "elsewhere")
            db.init()
            write_series(None, study_uid="9", series_uid="9.1", study_date="20260101", study_desc="CT",
                         series_desc="AX", volume=phantom(shape=(1, 16, 16)), spacing=(1, 1, 1),
                         extra={"StudyInstanceUID": study, "SeriesInstanceUID": series, "PatientName": None})
            return shutil.move(config.LIBRARY_DIR, tmp_path / "disc")
    return make


# study, series, and what a delete of it must not take along
CRAFTED = [("..", "captures", "captures"), ("..", "CAPTURES", "captures"), ("..", "captures.", "captures"),
           ("..", "measure_masks", "measure_masks"), ("..", "incoming", "incoming"),
           ("7.1", "compare", "results"), ("7.1", "COMPARE", "results")]
crafted_names = pytest.mark.parametrize("study, series, folder", CRAFTED, ids=[f"{a} {b}" for a, b, _ in CRAFTED])


@crafted_names
@pytest.mark.parametrize("how", ["the scan", "the person", "the person, during the import", "at the next start"])
def test_a_disc_cannot_make_a_delete_take_somebody_elses_files(two, crafted, monkeypatch, caplog, how, study, series, folder):
    """The disc says itself what its scans are called. All of it goes, and nothing but that."""
    disc, anna = crafted(study, series), two.without[1]
    assert any(name.startswith(folder) and data for name, data in anna.items())
    before = _state()
    if how == "the person, during the import":
        happened = _delete_at(monkeypatch, two, importer, "_take_in")
    jobs.enqueue_import(two.pid, disc, "Disc", False)
    jobs._run_import(*jobs._import_q.get_nowait())
    if how == "the person, during the import":
        assert happened()
    else:
        [(key, ours)] = _mine(series)
        assert db.profile_of_series(ours) == two.pid
    if how == "the scan":
        r = login_client(two.logins["theirs"], two.pid).delete(f"/api/studies/{key}")
        assert r.status_code == 200 and _mine(series) == []
        assert {k: v for k, v in _changed(before).items() if k != "jobs"} == {}
    elif how == "the person":
        assert _delete(two).status_code == 200
    elif how == "at the next start":
        with monkeypatch.context() as m:
            m.setattr(removal, "finish", lambda *a: None)
            assert _delete(two).status_code == 200
        removal.finish()
    if how != "the scan":
        assert _changed(two.without) == {}
    # nothing had to be refused (pydicom has something to say about such numbers itself)
    assert not [r for r in caplog.records if r.name.startswith("medvault") and r.levelno >= logging.WARNING]


# The disc has 26 images. They are read, and then copied and looked at again.
IMPORT_MOMENTS = [(None, None, 1), (importer, "candidate_files", 1), (importer, "read_header", 1),
                  (importer, "read_header", 26), (importer, "store", 1), (importer, "_study_of", 1), (removal, "mark", 1),
                  (importer.shutil, "copyfile", 1), (importer.shutil, "copyfile", 5), (importer, "read_header", 27),
                  (importer, "read_header", 52), (importer, "_take_in", 1), (removal, "finish", 1),
                  (jobs, "enqueue_analysis", 1), (jobs, "enqueue_analysis", 3)]


@pytest.mark.parametrize("uploaded", [False, True], ids=["a folder", "an upload"])
@pytest.mark.parametrize("target, name, call", IMPORT_MOMENTS, ids=[f"{n or 'queued'} {k}" for _, n, k in IMPORT_MOMENTS])
def test_an_import_stops_and_keeps_nothing(two, disc, monkeypatch, quiet, target, name, call, uploaded):
    if uploaded:
        folder = uploads.incoming() / two.theirs["upload"]
        shutil.copytree(disc, folder, dirs_exist_ok=True)
        disc = folder
    jobs.enqueue_import(two.pid, disc, "Disc", True, cleanup=uploaded)
    happened = _delete_at(monkeypatch, two, target, name, call) if name else lambda: True
    if not name:
        move.delete_profile(two.pid)
    jobs._run_import(*jobs._import_q.get_nowait())
    while not jobs._ai_q.empty():       # queued for a scan that was in already
        jobs.run_analysis(*jobs._ai_q.get_nowait())
    assert happened()
    assert _changed(two.without) == {}
    assert disc.exists() != uploaded


def test_an_import_goes_through_without_a_delete(two, disc):
    """What makes the test above worth something."""
    jobs.enqueue_import(two.pid, disc, "Disc", True)
    jobs._run_import(*jobs._import_q.get_nowait())
    new = {r["dicom_uid"]: r["study_uid"] for r in db.rows("SELECT * FROM studies WHERE source='Disc'")}
    assert set(new) == {"7.1", "7.2", two.other["study"]}
    assert {db.profile_of_study(key) for key in new.values()} == {two.pid}
    assert db.profile_of_study(two.other["study"]) == two.other["profile"]
    assert len(list((config.LIBRARY_DIR / new["7.1"]).rglob("*.dcm"))) == 3
    # and the AI only reads what is theirs
    assert {(r["study_uid"], r["profile_id"]) for r in db.rows("SELECT * FROM jobs WHERE kind='analyze'")} == {
        (key, two.pid) for key in new.values()}


def _analysis(steps, named=False):
    """Of one scan that is named, or of the whole study. Its maps are made already, so in a whole study
    only a named one is mapped again."""
    def start(two):
        jobs.enqueue_analysis(two.study, [two.series] if named else None, steps)
        return lambda: jobs.run_analysis(*jobs._ai_q.get_nowait())
    return start


def _meshes(two):
    for path in volume3d._dir(two.series).glob("meshes-*"):
        path.unlink()
    jobs.enqueue_meshes(two.series, "body")
    return lambda: jobs.run_meshes(*jobs._mesh_q.get_nowait())


def _comparison(two):
    jobs.enqueue_compare(two.theirs["compare_set"])
    return lambda: jobs.run_compare(*jobs._compare_q.get_nowait())


def _finds_structures(args, timeout=None):
    """TotalSegmentator, which writes its folder at the end whatever happened to the scan."""
    scan, out = (Path(args[args.index(k) + 1]) for k in ("-i", "-o"))
    out.mkdir(parents=True)
    if scan.exists():
        sitk.WriteImage(sitk.Cast(sitk.ReadImage(str(scan)) > 0, sitk.sitkUInt8), str(out / "brain.nii.gz"))
    else:
        (out / "brain.nii.gz").write_bytes(b"what it had read before")
    return SimpleNamespace(returncode=0, stdout="", stderr="")


ALL_STEPS = ("vision", "totalseg", "totalseg_mr", "synthseg", "summary")
JOB_MOMENTS = [
    *((_analysis(("vision", "summary")), t, n, k) for t, n, k in (
        (None, "queued", 1), (jobs.gpu, "room_for_model", 1), (analysis, "vision_series", 1), (imaging, "render", 1),
        (ollama_client, "chat", 1), (ollama_client, "chat", 3), (db, "add_finding", 2), (analysis, "summarize_study", 1),
        (db, "update_job", 1), (db, "update_job", 3))),
    (_analysis(ALL_STEPS), analysis, "mr_auto_pick", 1),
    *((_analysis(ALL_STEPS, named=True), t, n, 1) for t, n in (
        (analysis, "totalseg_mr_series"), (gpu, "wait_for_room"), (gpu, "run_reserved"),
        (volume3d, "clear_labels"), (volume3d, "build_labels"), (synthseg, "segment_series"), (synthseg, "_post"))),
    (_meshes, None, "queued", 1), (_meshes, meshes, "build", 1), (_meshes, meshes, "_label_mesh", 1),
    (_meshes, volume3d, "write_atomic", 1), (_meshes, volume3d, "write_atomic", 2),
    (_comparison, None, "queued", 1), (_comparison, prepare, "prepare_set", 1), (_comparison, prepare, "_Ref", 1),
    (_comparison, prepare, "load_volume", 1), (_comparison, prepare, "load_volume", 2),
    (_comparison, prepare, "register", 1), (_comparison, prepare, "_prep_stack", 1),
    (_comparison, prepare, "edge_quality", 1), (_comparison, prepare, "_prune", 1),
]


@pytest.fixture
def tools_answer(monkeypatch):
    """The programs the jobs run, without them."""
    monkeypatch.setattr(prepare, "register", lambda *a, **k: sitk.Euler3DTransform())
    monkeypatch.setattr(prepare, "edge_quality", lambda *a, **k: (1.0, 1.0))
    monkeypatch.setattr(analysis, "totalseg_available", lambda: True)
    monkeypatch.setattr(gpu, "run_reserved", _finds_structures)
    monkeypatch.setattr(synthseg, "_post", lambda data: b"not a zip")


@pytest.mark.parametrize("start, target, name, call", JOB_MOMENTS, ids=[
    f"{'analysis' if s.__name__ == 'start' else s.__name__[1:]}-{n}-{k}-{i}" for i, (s, _, n, k) in enumerate(JOB_MOMENTS)])
def test_a_job_stops_and_keeps_nothing(two, monkeypatch, quiet, tools_answer, start, target, name, call):
    run = start(two)
    happened = _delete_at(monkeypatch, two, target, name, call) if target else lambda: True
    if not target:
        move.delete_profile(two.pid)
    run()
    assert happened()
    assert _changed(two.without) == {}
    assert not jobs._mr_pending and not jobs._ss_pending and not jobs._mesh_pending


def test_a_job_does_not_go_on_reading_images(two, monkeypatch, quiet):
    """It stops at its next step, not after the last image of the last series."""
    asked = []

    def chat(*a, **k):
        asked.append(1)
        if len(asked) == 2:
            move.delete_profile(two.pid)
        return "Fine.\nFLAG: no"
    monkeypatch.setattr(ollama_client, "chat", chat)
    jobs.enqueue_analysis(two.study, None, ("vision", "summary"))
    jobs.run_analysis(*jobs._ai_q.get_nowait())
    assert len(asked) == 2


def test_a_job_stops_waiting_for_the_gpu(two, monkeypatch, quiet, tools_answer):
    """Half an hour, during which nobody else's job could run."""
    monkeypatch.setattr(gpu, "free_mb", lambda: 1)
    monkeypatch.setattr(config, "GPU_NEED_MB", 6000)
    waits = []

    def sleep(s):
        waits.append(s)
        assert len(waits) < 4, "still waiting"
        if len(waits) == 2:
            move.delete_profile(two.pid)
    real = gpu.wait_for_room
    monkeypatch.setattr(gpu, "wait_for_room", lambda need, progress=None: real(need, progress, sleep=sleep))
    jobs.enqueue_analysis(two.study, [two.series], ("totalseg_mr", "vision", "summary"))
    jobs.run_analysis(*jobs._ai_q.get_nowait())
    assert len(waits) == 2 and _changed(two.without) == {}


def test_a_real_fault_is_still_in_the_log(two, monkeypatch, caplog, tools_answer):
    """Quiet only when the scan is gone."""
    monkeypatch.setattr(analysis, "vision_series", lambda *a, **k: 1 / 0)
    jid = jobs.enqueue_analysis(two.study, [two.series], ("vision", "synthseg"))
    jobs.run_analysis(*jobs._ai_q.get_nowait())
    assert {r.getMessage() for r in caplog.records if r.exc_info} >= {"vision failed", "synthseg failed"}
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "error"


# ---- when somebody else has the scan by then -------------------------------------------------------------------------------

def _passes_on(two, how):
    """The scan turns out to be the other person's while something is being made of it. If it is moved to them, its
    key and its folders stay the same. If they import it themselves they have another copy. Either way they have
    everything a scan can have: it must all still be there."""
    if how == "moved":
        db.execute("UPDATE studies SET profile_id=? WHERE study_uid=?", (two.other["profile"], two.study))
        return
    findings = db.rows("SELECT * FROM findings WHERE study_uid=? ORDER BY id", (two.study,))
    move.delete_profile(two.pid) if how == "person deleted" else move.delete_study(two.study)
    [new] = import_disc(two.clean / "library" / two.study, two.other["profile"])
    keys = {r["dicom_uid"]: r["series_uid"] for r in db.rows("SELECT * FROM series WHERE study_uid=?", (new,))}
    # what can be made of it, as new as before, so that nothing looks out of date
    for old, series in keys.items():
        shutil.copytree(two.clean / "library" / two.study / old, config.LIBRARY_DIR / new / series, dirs_exist_ok=True)
    shutil.copytree(two.clean / "results" / two.series, volume3d._dir(keys[two.series]))
    with db.conn() as c:
        c.executemany("INSERT INTO findings (study_uid, series_uid, kind, content, created_at) VALUES (?,?,?,?,1)",
                      [(new, keys.get(f["series_uid"]), f["kind"], OTHER) for f in findings]
                      + [(new, keys[two.series], kind, OTHER) for kind in ("synthseg", "question")]
                      + [(new, None, "summary", OTHER)])
        c.execute("UPDATE studies SET summary=? WHERE study_uid=?", (OTHER, new))


# all the work a job does, apart from its own bookkeeping
WORK = ((imaging, "render"), (volume3d, "ensure_volume"), (volume3d, "write_atomic"), (volume3d, "clear_labels"),
        (volume3d, "build_labels"), (ollama_client, "chat"), (gpu, "run_reserved"), (synthseg, "_post"),
        (meshes, "_label_mesh"), (db, "add_finding"), (db, "clear_findings"), (db, "store_summary"))


def _pass_on_at(mp, two, how, target, name, call):
    """It becomes the other person's just as `name` runs for the `call`th time, or right now. Returns the
    state it is in then, and the work that was begun afterwards."""
    at, begun, calls = [], [], []

    def now():
        _passes_on(two, how)
        at.append(_state())
    if not target:
        now()
    for place, work in WORK:
        def noted(*a, real=getattr(place, work), work=work, **k):
            begun.extend([work] if at else [])
            return real(*a, **k)
        mp.setattr(place, work, noted)
    if target:
        real = getattr(target, name)

        def late(*a, **k):
            calls.append(name)
            if len(calls) == call:
                now()
            return real(*a, **k)
        mp.setattr(target, name, late)
    return at, begun


def _changed_since(at):
    """Apart from the lines about the jobs themselves, and from a folder with nothing in it."""
    return {k: v for k, v in _changed(at[0]).items() if k != "jobs" and not (v == "new" and (config.DATA_DIR / k).is_dir())}


def _organs_of_a_ct(two):
    """There the map goes with a volume and an overlay of its own."""
    db.execute("UPDATE series SET modality='CT' WHERE series_uid=?", (two.series,))
    return _analysis(("totalseg",), named=True)(two)


HOW = pytest.mark.parametrize("how", ["person deleted", "scan deleted", "moved"])
# what is begun already when the scan passes on, and so comes to its end
TAKEN_MOMENTS = [
    *((_analysis(("vision", "summary")), t, n, k, begun) for t, n, k, begun in (
        (None, "queued", 1, []), (jobs.gpu, "room_for_model", 1, []), (analysis, "vision_series", 1, []),
        (imaging, "render", 1, ["render", "chat", "add_finding"]), (ollama_client, "chat", 1, ["chat", "add_finding"]),
        (ollama_client, "chat", 3, ["chat", "add_finding"]), (db, "add_finding", 2, ["add_finding"]),
        (analysis, "summarize_study", 1, []), (db, "store_summary", 1, ["store_summary"]),
        (db, "update_job", 1, []), (db, "update_job", 3, ["render", "chat", "add_finding"]))),
    (_analysis(("summary",)), ollama_client, "chat", 1, ["chat", "store_summary"]),
    (_analysis(ALL_STEPS), analysis, "mr_auto_pick", 1, []),
    *((_analysis(ALL_STEPS, named=True), t, n, 1, begun) for t, n, begun in (
        (None, "queued", []), (analysis, "totalseg_mr_series", []), (gpu, "wait_for_room", []),
        (gpu, "run_reserved", ["run_reserved"]), (synthseg, "segment_series", []), (synthseg, "_post", ["_post"]))),
    (_organs_of_a_ct, gpu, "wait_for_room", 1, []), (_organs_of_a_ct, gpu, "run_reserved", 1, ["run_reserved"]),
    (_meshes, None, "queued", 1, []), (_meshes, meshes, "build", 1, []),
    (_meshes, meshes, "_label_mesh", 1, ["_label_mesh"]),
]


@HOW
@pytest.mark.parametrize("start, target, name, call, last", TAKEN_MOMENTS, ids=[
    f"{'analysis' if s.__name__ == 'start' else s.__name__[1:]}-{n}-{k}-{i}" for i, (s, _, n, k, _) in enumerate(TAKEN_MOMENTS)])
def test_a_job_leaves_the_next_persons_copy_alone(two, monkeypatch, quiet, tools_answer, how, start, target, name, call, last):
    """Imported into the wrong person, deleted, and imported again for the right one while the AI is busy."""
    run = start(two)
    [job] = db.rows("SELECT id FROM jobs WHERE status='queued' AND kind<>'import'")
    at, begun = _pass_on_at(monkeypatch, two, how, target, name, call)
    run()
    assert at and _changed_since(at) == {}
    if how != "moved" and "render" in last:
        last = ["render"]                      # which finds no image: what they imported is another copy
    assert begun == last                       # it stops there, and doesn't look at what is theirs
    assert [r["profile_id"] for r in db.rows("SELECT * FROM studies WHERE dicom_uid=?", (two.study,))] == [two.other["profile"]]
    left = db.rows("SELECT status, message, progress FROM jobs WHERE id=?", (job["id"],))
    assert left == ([] if how == "person deleted" else [{"status": "error", "message": jobs.SCAN_DELETED, "progress": 1}])
    assert not jobs._mr_pending and not jobs._ss_pending and not jobs._mesh_pending


@HOW
@pytest.mark.parametrize("start, target, name", [
    (_analysis(("vision", "summary")), ollama_client, "chat"), (_analysis(ALL_STEPS, named=True), gpu, "run_reserved"),
    (_analysis(ALL_STEPS, named=True), volume3d, "build_labels"), (_organs_of_a_ct, volume3d, "build_labels"),
    (_analysis(ALL_STEPS, named=True), synthseg, "_post"), (_meshes, meshes, "_label_mesh")],
    ids=["reading", "organs", "organs in 3D", "organs of a CT in 3D", "brain", "surfaces"])
def test_a_step_that_fails_then_is_not_a_fault(two, monkeypatch, quiet, tools_answer, how, start, target, name):
    """Its files went away under it."""
    run = start(two)
    at = []

    def fails(*a, **k):
        _passes_on(two, how)
        at.append(_state())
        raise OSError("the file is gone")
    monkeypatch.setattr(target, name, fails)
    run()
    assert len(at) == 1 and _changed_since(at) == {}


def test_a_job_without_its_line_in_the_list_does_nothing(two, monkeypatch, quiet, tools_answer):
    """That line goes with the person, so without it nobody can say whose job it is."""
    before = _state()
    for start in (_analysis(ALL_STEPS, named=True), _organs_of_a_ct):
        run = start(two)
        db.execute("DELETE FROM jobs WHERE status='queued' AND kind<>'import'")
        run()
    db.execute("UPDATE series SET modality='MR' WHERE series_uid=?", (two.series,))
    assert _changed(before) == {}


@HOW
@pytest.mark.parametrize("moment", ["ask_image", "chat"])
def test_an_answer_to_ask_is_not_stored_with_somebody_else(two, monkeypatch, how, moment):
    place = analysis if moment == "ask_image" else ollama_client
    at, _ = _pass_on_at(monkeypatch, two, how, place, moment, 1)
    r = login_client(two.logins["theirs"], two.pid).post("/api/ask", json={"series_uid": two.series, "index": 1})
    assert at and _changed_since(at) == {}
    if moment == "chat":      # it was asked while the scan was still theirs
        assert r.status_code == 200 and r.json() == {"answer": "Fine.\nFLAG: no"}
    else:
        assert r.status_code == 404 and r.json() == {"detail": "Not found", "error": "Not found"}


def test_ai_text_is_stored_with_the_person_it_was_written_for(two):
    before, theirs, somebody = _state(), two.pid, two.other["profile"]
    text = (two.study, two.series, "vision", "x")
    assert db.add_finding(*text, profile_id=somebody) is None
    assert db.add_finding(*text, profile_id=None) is None
    db.clear_findings(two.series, ["vision", "totalseg"], profile_id=somebody)
    assert db.store_summary(two.study, "x", profile_id=somebody) is False
    assert _changed(before) == {}
    assert db.add_finding(*text, profile_id=theirs)
    db.clear_findings(two.series, ["vision"], profile_id=theirs)
    assert [f["kind"] for f in db.rows("SELECT kind FROM findings WHERE study_uid=?", (two.study,))] == ["totalseg"]
    for summary in ("one", "two"):
        assert db.store_summary(two.study, summary, profile_id=theirs) is True
        assert db.one("SELECT summary FROM studies WHERE study_uid=?", (two.study,)) == {"summary": summary}
        assert db.rows("SELECT content FROM findings WHERE study_uid=? AND kind='summary'", (two.study,)) == [
            {"content": summary}]
    for store in (lambda: db.add_finding(*text), lambda: db.clear_findings(two.series, ["vision"]),
                  lambda: db.store_summary(two.study, "x")):
        with pytest.raises(TypeError):      # nobody may leave out whose it is
            store()


def test_a_summary_and_its_finding_are_stored_together(two, monkeypatch):
    before = _state()

    def fail(*a, **k):
        raise OSError("the disk is full")
    monkeypatch.setattr(db, "add_finding", fail)
    with pytest.raises(OSError):
        db.store_summary(two.study, "x", profile_id=two.pid)
    assert _changed(before) == {}


# ---- while a request is being answered -----------------------------------------------------------------------------------

@pytest.mark.parametrize("carry_on", [False, True], ids=["new chat", "old chat"])
@pytest.mark.parametrize("assistant", [False, True], ids=["chat", "assistant"])
def test_an_answer_that_comes_afterwards_is_not_stored(two, monkeypatch, assistant, carry_on):
    def answer(*a, **k):
        move.delete_profile(two.pid)
        return {"role": "assistant", "content": "Fine."} if assistant else "Fine."
    monkeypatch.setattr(ollama_client, "chat_tools" if assistant else "chat", answer)
    conv = two.theirs["chat"] if carry_on else None
    if assistant:
        assert agent.run_turn(two.pid, conv, "hi", {}, model="m")["reply"] == "Fine."
    else:
        assert analysis.chat_reply(two.pid, conv, "hi")[1] == "Fine."
    assert _changed(two.without) == {}


def test_a_file_that_is_still_being_sent_does_not_stay(two, monkeypatch):
    happened = _delete_at(monkeypatch, two, uploads, "_target")      # and then its folder is made again
    r = login_client(two.logins["theirs"], two.pid).put(
        f"/api/uploads/{two.theirs['upload']}/files", params={"path": "a/IM9"}, content=b"x" * 300)
    assert happened() and r.status_code == 404 and _changed(two.without) == {}


@pytest.mark.parametrize("path, target, name", [
    ("volume.nii.gz", volume3d, "_write_atomic"), ("labels.nii.gz", volume3d, "_info")])
def test_a_volume_that_is_still_being_built_does_not_stay(two, monkeypatch, path, target, name):
    folder = volume3d._dir(two.series)
    for old in ("volume.json", "labels.nii.gz"):
        (folder / old).unlink()
    if path.startswith("labels"):
        (folder / "seg").mkdir()
        sitk.WriteImage(sitk.ReadImage(str(folder / "volume.nii.gz")) * 0, str(folder / "seg" / "brain.nii.gz"))
    happened = _delete_at(monkeypatch, two, target, name)
    r = login_client(two.logins["theirs"], two.pid).get(f"/api/series/{two.series}/{path}")
    assert happened() and r.status_code == 404 and _changed(two.without) == {}
