"""Files of deleted records: only what a delete noted goes, never a folder in use, and nothing is
forgotten when it can't go right away. (Deleting a scan itself is in test_prompt_isolation.py.)"""
import logging
import os
import uuid
from pathlib import Path

import pytest

from medvault import config, db, importer, removal, uploads, volume3d
from medvault.compare import store as compare_store
from medvault.measure import store as measure_store
from medvault.views import store as views_store
from people import api_client


def _scan(study, *series, in_folder=None):
    """A study with these series, each a folder with one file in it. Returns the folders."""
    db.upsert_study(study, profile_id=1)
    folders = []
    for uid in series:
        folder = config.LIBRARY_DIR / (in_folder or study) / uid
        db.upsert_series(uid, study, _filled(folder))
        folders.append(folder)
    return folders


def _filled(folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.dcm").write_bytes(b"x")
    return folder


def _note(*paths):
    with db.conn() as c:
        return removal.mark(c, paths)


def _noted():
    return {r["path"] for r in db.rows("SELECT path FROM removals")}


def _delete_study(uid):
    r = api_client().delete(f"/api/studies/{uid}")
    assert r.status_code == 200 and r.json() == {"ok": True}


def _rows_of(uid):
    return db.rows("SELECT * FROM series WHERE study_uid=?", (uid,)) + db.rows(
        "SELECT * FROM studies WHERE study_uid=?", (uid,))


# ---- what may go at all ------------------------------------------------------------------------------

def _all_that_is_noted():
    """One of each thing that is ever noted for removal, asked of the code that makes its name."""
    mid, cid, sid = 41, 42, 43
    folder = config.LIBRARY_DIR / importer._safe("1.2.3") / importer._safe("1.2.3." + "4" * 60)
    return [_filled(folder), _filled(config.RESULTS_DIR / folder.name), _filled(volume3d._dir("1.2.9")),
            _filled(compare_store.set_folder(sid)), _file(views_store.capture_file(cid)),
            _file(measure_store.mask_path(mid)), _filled(uploads.incoming() / uuid.uuid4().hex)]


def test_what_medvault_makes_can_go(mv, caplog):
    noted = _note(*_all_that_is_noted())
    removal.finish(noted)
    assert _noted() == set() and caplog.records == []
    assert [p for p in config.DATA_DIR.rglob("*") if p.is_file() and not p.name.startswith("medvault.db")] == []


def test_the_shapes_do_not_depend_on_how_it_is_spelled(mv):
    """Windows doesn't tell big from small letters, and a folder may be noted by a longer way."""
    batch = _filled(uploads.incoming() / uuid.uuid4().hex)
    picture = _file(views_store.capture_file(7))
    removal.finish(_note(uploads.incoming() / batch.name.upper() if os.name == "nt" else batch,
                         config.LIBRARY_DIR / ".." / "captures" / picture.name))
    assert not batch.exists() and not picture.exists() and _noted() == set()


NOT_OURS = [".", "library", "results", "captures", "CAPTURES", "measure_masks", "incoming", "backup", "backup/1.png",
            "medvault.db", "medvault-before-profiles.db", "library/S", "library/S/S.1/deeper", "library/S/S.1/x.bin", "library/S/S.1/x/y.dcm", "library/S/x.dcm/deeper",
            "library/../captures", "library/S/../../incoming",
            "results/compare", "results/COMPARE", "results/x/../compare", "results/compare/x", "results/compare/7/deeper",
            "results/S.1/seg", "captures/a.dcm", "captures/7.jpg", "captures/7.png.dcm", "captures/7/8.png",
            "measure_masks/7.png", "measure_masks/x.npz", "incoming/7", "incoming/" + "g" * 32,
            "incoming/" + "a" * 32 + "/IM1", "..", "../elsewhere"]


@pytest.mark.parametrize("name", NOT_OURS)
def test_anything_else_stays(mv, monkeypatch, caplog, name):
    """Even with nothing in the database that points to it: a disc chooses the names of its folders."""
    data = mv / "data"           # one further down, so there is something around it as well
    for key, value in {"DATA_DIR": data, "LIBRARY_DIR": data / "library", "RESULTS_DIR": data / "results",
                       "DB_PATH": data / "medvault.db"}.items():
        monkeypatch.setattr(config, key, value)
    db.init()
    path = data / name
    if not path.exists():
        _file(path / "a.dcm" if "." not in path.name else path)
    before = _on_disk(mv)
    noted = _note(path)
    with caplog.at_level(logging.WARNING, "medvault.removal"):
        removal.finish(noted)
        removal.finish()
    assert _on_disk(mv) == before and _noted() == {str(path)}
    assert [r.getMessage() for r in caplog.records] == [
        f"not removing {path}: it isn't one of the files or folders MedVault makes"] * 2


def _on_disk(folder):
    return {str(p): None if p.is_dir() else p.read_bytes()
            for p in folder.rglob("*") if p.name != "medvault.db"}


# ---- what is in use ----------------------------------------------------------------------------------

def test_checking_what_is_in_use_stays_cheap(mv, monkeypatch):
    """Asking Windows where a folder really is takes a quarter of a millisecond: once for each scan
    there is, not again for every path that goes."""
    for study in range(5):
        for folder in _scan(f"S{study}", *[f"S{study}.{n}" for n in range(20)]):
            _filled(config.RESULTS_DIR / folder.name)
    asked, real = [], Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda p, *a, **k: asked.append(p) or real(p, *a, **k))
    _delete_study("S0")       # 20 series, so 40 paths; 80 series stay
    assert _noted() == set()
    assert len(asked) < 2 * 80 + 10 * 40


def test_the_folder_of_a_study_goes_with_its_last_scan(mv):
    """It is named after the study. But not while there is anything in it."""
    first, second = _scan("S", "S.1", "S.2")
    [other] = _scan("T", "T.1")
    (other.parent / "notes").write_bytes(b"x")
    db.execute("DELETE FROM series WHERE series_uid='S.1'")
    removal.finish(_note(first))
    assert not first.exists() and (second / "a.dcm").exists()
    _delete_study("S")
    _delete_study("T")
    assert [p.relative_to(config.LIBRARY_DIR).as_posix() for p in config.LIBRARY_DIR.rglob("*")] == ["T", "T/notes"]
    assert _noted() == set()


def test_a_folder_that_goes_while_we_look_is_just_gone(mv, monkeypatch, caplog):
    """A job cleans up what the delete is removing as well. Windows then says where the folder was in
    its own way (\\\\?\\C:\\...), which is not inside ours."""
    [folder] = _scan("S", "S.1")
    db.execute("DELETE FROM series")
    real, asked = Path.resolve, []

    def resolve(p, *a, **k):
        if p == folder and not asked:
            asked.append(p)
            removal.shutil.rmtree(folder)
            return Path("\\\\?\\" + str(folder))
        return real(p, *a, **k)
    monkeypatch.setattr(Path, "resolve", resolve)
    removal.finish(_note(folder))
    assert asked and _noted() == set() and caplog.records == [] and not folder.parent.exists()


def test_a_scan_that_comes_back_during_a_removal_is_seen(mv, monkeypatch):
    first, second = _scan("S", "S.1", "S.2")
    db.execute("DELETE FROM series")
    real = removal.shutil.rmtree

    def rmtree(path, **k):      # while the first goes, the disc with the second is imported again
        real(path, **k)
        if path == first:
            db.upsert_series("S.2", "S", second)
    monkeypatch.setattr(removal.shutil, "rmtree", rmtree)
    removal.finish(_note(first, second))
    assert not first.exists() and (second / "a.dcm").exists()
    assert _noted() == set()


@pytest.mark.parametrize("parent", [lambda: config.LIBRARY_DIR / "S" / "S.1", lambda: config.LIBRARY_DIR / "S" / "S.1" / ".",
                                    lambda: config.LIBRARY_DIR / "gone" / ".." / "S" / "S.1"], ids=["plain", ".", ".."])
def test_a_folder_with_a_scan_in_use_inside_is_refused(mv, caplog, parent):
    [folder] = _scan("S", "S.1/deeper")
    noted = _note(parent())
    with caplog.at_level(logging.WARNING, "medvault.removal"):
        removal.finish(noted)
        removal.finish()
    assert (folder / "a.dcm").exists()
    assert _noted() == {str(parent())}      # not taken for done: it is refused each time, and said so
    assert len([r for r in caplog.records if "in use" in r.getMessage()]) == 2


def test_a_folder_with_results_in_use_inside_is_refused(mv):
    """The results of a scan are in use too, wherever a scan's own name puts them."""
    db.upsert_study("S", profile_id=1)
    db.upsert_series("S.1", "S", config.LIBRARY_DIR / "S" / "S.1")
    _filled(config.RESULTS_DIR / "S.1")
    removal.finish(_note(config.RESULTS_DIR / "S.1"))
    assert (config.RESULTS_DIR / "S.1" / "a.dcm").exists() and _noted() == set()


def test_deleting_a_scan_leaves_the_scans_below_its_folder(mv):
    """A disc can name a series ".": its folder is then the one all the study's series are in."""
    [inside] = _scan("S", "S.1")
    _scan("ODD", ".", in_folder="S")
    _delete_study("ODD")
    assert (inside / "a.dcm").exists() and not _rows_of("ODD")


# ---- whose turn it is ------------------------------------------------------------------------------------

def test_a_delete_finishes_only_its_own(mv):
    """What an earlier delete left behind may be a disc somebody is importing again right now."""
    [mine] = _scan("S", "S.1")
    old = _filled(config.LIBRARY_DIR / "OLD" / "OLD.1")
    _note(old)
    _delete_study("S")
    assert not mine.exists() and old.exists() and _noted() == {str(old)}
    removal.finish()         # the next start
    assert not old.exists() and _noted() == set()


def test_a_second_delete_keeps_its_own_note(mv):
    """Deleted, imported again and deleted again while the first is still removing files."""
    [folder] = _scan("S", "S.1")
    first = _note(folder)
    second = _note(folder)
    removal.finish(first)            # finds the folder in use again
    assert folder.exists() and _noted() == {str(folder)}
    db.execute("DELETE FROM series")
    removal.finish(second)
    assert not folder.exists() and _noted() == set()


def test_a_removal_that_was_done_already_does_nothing(mv):
    """Somebody else's removal finished it, and the disc's files are being copied in again."""
    folder = _filled(config.LIBRARY_DIR / "S" / "S.1")
    noted = _note(folder)
    removal.finish()
    assert not folder.exists()
    _filled(folder)
    removal.finish(noted)
    assert (folder / "a.dcm").exists()


# ---- when it doesn't work ----------------------------------------------------------------------------------

@pytest.mark.parametrize("broken", ["finish", "_finish_one"])
def test_a_delete_succeeds_even_if_its_files_cannot_go(mv, monkeypatch, broken):
    """The rows are gone for good by then, so the browser hears that it worked."""
    [folder] = _scan("S", "S.1")

    def fail(*a):
        raise OSError("the disk is not ready")
    with monkeypatch.context() as m:
        m.setattr(removal, broken, fail)
        _delete_study("S")
    assert not _rows_of("S") and folder.exists()
    assert _noted() == {str(folder), str(config.RESULTS_DIR / "S.1")}
    removal.finish()
    assert not folder.exists() and _noted() == set()


# ---- one comparison, picture or measurement --------------------------------------------------------------------

def _comparison():
    sid = compare_store.create_set("brain", "S.1", ["S.2"], "same", "x")
    return f"/api/compare/sets/{sid}", _filled(compare_store.set_folder(sid)), "compare_sets"


def _picture():
    cid = views_store.create_capture(study_uid="S", series_uid="S.1")
    return f"/api/captures/{cid}", _file(views_store.capture_file(cid)), "captures"


def _measurement():
    mid = measure_store.create(study_uid="S", series_uid="S.1", kind="volume_grow")
    return f"/api/measurements/{mid}", _file(measure_store.mask_path(mid)), "measurements"


def _file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


one_thing = pytest.mark.parametrize("make", [_comparison, _picture, _measurement],
                                    ids=["comparison", "picture", "measurement"])


@one_thing
def test_a_locked_file_of_one_thing_is_not_forgotten(mv, monkeypatch, make):
    _scan("S", "S.1", "S.2")
    address, path, table = make()
    rmtree, unlink = removal.shutil.rmtree, Path.unlink

    def locked(p, *a, **k):
        raise PermissionError("somebody has it open")
    with monkeypatch.context() as m:
        m.setattr(removal.shutil, "rmtree", lambda p, **k: None if p == path else rmtree(p, **k))
        m.setattr(Path, "unlink", lambda p, *a, **k: locked(p) if p == path else unlink(p, *a, **k))
        assert api_client().delete(address).status_code == 200
    assert db.rows(f"SELECT * FROM {table}") == [] and path.exists()
    assert _noted() == {str(path)}
    removal.finish()
    assert not path.exists() and _noted() == set()


@one_thing
def test_deleting_one_thing_happens_all_at_once_or_not_at_all(mv, monkeypatch, make):
    _scan("S", "S.1", "S.2")
    address, path, table = make()
    before = db.rows(f"SELECT * FROM {table}")

    def fail(c, paths):
        raise OSError("the disk is full")
    with monkeypatch.context() as m:
        m.setattr(removal, "mark", fail)
        with pytest.raises(OSError):
            api_client().delete(address)
    assert db.rows(f"SELECT * FROM {table}") == before and path.exists()
    assert api_client().delete(address).status_code == 200
    assert db.rows(f"SELECT * FROM {table}") == [] and not path.exists() and _noted() == set()
