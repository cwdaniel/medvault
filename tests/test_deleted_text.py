"""Nothing of a deleted person or scan stays in the database file: it is written anew after such a delete, and
at every start.

SQLite is told to erase what is deleted (db.connect), but where it had moved rows to another place in the
file, a piece can stay. The databases below are ones where that was seen, with SQLite 3.50."""
import logging
import os
import random
import re
import sqlite3
import threading
import time
from contextlib import closing, contextmanager

import pytest

import run
from medvault import config, db, removal
from medvault.compare import store as compare_store
from medvault.profiles import store as profile_store
from people import api_client


@pytest.fixture
def folder(tmp_path, monkeypatch):
    for name, value in {"DATA_DIR": tmp_path, "LIBRARY_DIR": tmp_path / "library", "RESULTS_DIR": tmp_path / "results",
                        "DB_PATH": tmp_path / "medvault.db"}.items():
        monkeypatch.setattr(config, name, value)
    db.init()
    return tmp_path


def _write(seed, monkeypatch):
    """Four people who write in turns. Every text begins and ends with a mark of its own: <p1:23>. Returns
    their ids, and the marks of each study."""
    rnd, n, chats, marks = random.Random(seed), 0, {}, {}

    def text(who, lo, hi):
        nonlocal n
        n += 1
        mark = f"<p{who}:{n}>"
        return mark + "".join(rnd.choice("abcdefghij klmno") for _ in range(rnd.randrange(lo, hi))) + mark

    def health(who, longest, share=1.0):
        return {k: text(who, 10, longest) for k in db.PROFILE_KEYS if share == 1 or rnd.random() < share}
    with _quickly(monkeypatch):
        pids = [profile_store.create_profile(text(who, 5, 30), None, health(who, 400)) for who in range(4)]
        for step in range(60):
            who = rnd.randrange(4)
            pid, uid, first = pids[who], f"<p{who}:s{step}>", n + 1
            db.upsert_study(uid, profile_id=pid, patient_name=text(who, 5, 20), description=text(who, 5, 40),
                            study_date="20250101", modalities="MR")
            for s in range(rnd.randrange(1, 8)):
                db.upsert_series(f"{uid}{s}", uid, "", description=text(who, 5, 40))
                for i in range(rnd.randrange(0, 7)):
                    db.execute("INSERT INTO findings (study_uid, series_uid, kind, image_index, title, content, created_at) "
                               "VALUES (?,?,'vision',?,'x',?,1)", (uid, f"{uid}{s}", i, text(who, 200, 1800)))
            db.execute("UPDATE studies SET summary=?, reason=?, clinical_notes=? WHERE study_uid=?",
                       (text(who, 800, 4000), text(who, 10, 200), text(who, 0, 3000), uid))
            marks[uid] = [uid, *(f"<p{who}:{i}>" for i in range(first, n + 1))]
            for _ in range(rnd.randrange(0, 5)):
                chats[who] = db.save_turn(pid, chats.get(who) if rnd.random() < .8 else None, [
                    ("user", text(who, 10, 200), 1.0, None), ("assistant", text(who, 200, 3000), 2.0, "{}")])
            if rnd.random() < .3:
                profile_store.set_info(pid, health(who, 900, .5))
    return pids, marks


@contextmanager
def _quickly(monkeypatch):
    """The same file, without a new connection and a wait for the disk for each of 2000 rows."""
    with closing(db.connect(config.DB_PATH)) as c, monkeypatch.context() as m:
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA synchronous=OFF")
        c.execute("PRAGMA journal_mode=MEMORY")

        @contextmanager
        def conn():
            yield c
            c.commit()
        m.setattr(db, "conn", conn)
        yield


def _file():
    """The bytes of the database, and of whatever SQLite keeps next to it."""
    return b"".join(p.read_bytes() for p in config.DATA_DIR.glob("medvault.db*"))


def _marks_of(who):
    return re.findall(rb"<p%d:s?\d+>" % who, _file())


def _rows():
    """Every row there is, with the hidden number SQLite gives it, in its order."""
    with db.conn() as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {t: [tuple(r) for r in c.execute(f"SELECT rowid, * FROM {t} ORDER BY rowid")] for t in tables}


def _delete_person(pid):
    name = profile_store.get_profile(pid)["name"]
    return api_client(pid).request("DELETE", f"/api/profiles/{pid}", json={"name": name})


# ---- after a delete -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("seed", [9, 11, 17, 19])
def test_nothing_of_a_deleted_person_is_left(folder, monkeypatch, seed):
    pids, _ = _write(seed, monkeypatch)
    before = _rows()
    others = [_marks_of(who) for who in (0, 2, 3)]
    assert _marks_of(1) and all(others)
    assert _delete_person(pids[1]).status_code == 200
    assert _marks_of(1) == []
    for who, marks in zip((0, 2, 3), others):
        assert set(_marks_of(who)) == set(marks)
    # the others' rows have the same numbers as before, and are in the same order
    for table, rows in _rows().items():
        assert rows == [r for r in before[table] if r in set(rows)] and (rows or not before[table]), table


@pytest.mark.parametrize("seed, uid", [(11, "<p1:s48>"), (15, "<p0:s8>"), (19, "<p1:s36>"), (24, "<p3:s46>")])
def test_nothing_of_a_deleted_scan_is_left(folder, monkeypatch, seed, uid):
    pids, marks = _write(seed, monkeypatch)
    assert all(m.encode() in _file() for m in marks[uid])
    r = api_client(pids[int(uid[2])]).delete(f"/api/studies/{uid}")
    assert r.status_code == 200
    assert [m for m in marks[uid] if m.encode() in _file()] == []
    assert len(_marks_of(int(uid[2]))) > 100        # what else they have is all there


@pytest.fixture
def anna(folder):
    """One person with one scan, for the tests in which the text doesn't matter."""
    pid = profile_store.create_profile("Anna", None)
    db.upsert_study("S", profile_id=pid)
    images = config.LIBRARY_DIR / "S" / "S.1"
    images.mkdir(parents=True)
    db.upsert_series("S.1", "S", images)
    return pid


BOTH = pytest.mark.parametrize("delete", [_delete_person, lambda pid: api_client(pid).delete("/api/studies/S")],
                               ids=["person", "scan"])


@BOTH
def test_it_is_written_when_the_delete_is_over(anna, monkeypatch, delete):
    seen = []

    def rewrite():
        with closing(sqlite3.connect(config.DB_PATH, timeout=0)) as c:
            c.execute("BEGIN EXCLUSIVE")       # nobody is reading or writing, not the delete either
            seen.append(c.execute("SELECT COUNT(*) FROM removals").fetchone()[0])
        seen.append((config.LIBRARY_DIR / "S").exists())
    monkeypatch.setattr(db, "rewrite", rewrite)
    assert delete(anna).status_code == 200
    assert seen == [0, False]


def test_numbers_and_order_stay(folder):
    """A comparison's scans are read in the order SQLite numbered them itself, and an id is never used again."""
    pid = profile_store.create_profile("Anna", None)
    for uid in "edcba":
        db.upsert_study(uid, profile_id=pid)
        db.upsert_series(uid, uid, "")
    sets = [compare_store.create_set("brain", "a", list(order), "same", "x") for order in ("ecd", "dbe", "bdc")]
    last = profile_store.create_profile("Last", None)
    compare_store.delete_set(sets[1])           # leaves a gap
    db.execute("DELETE FROM profiles WHERE id=?", (last,))
    before = _rows()
    db.rewrite()
    assert _rows() == before
    assert [[m["series_uid"] for m in compare_store.get_set(s)["members"]] for s in (sets[0], sets[2])] == [
        ["e", "c", "d"], ["b", "d", "c"]]
    assert compare_store.create_set("brain", "a", ["b"], "same", "x") > sets[2]
    assert profile_store.create_profile("New", None) > last


# ---- at the start ---------------------------------------------------------------------------------------------

@pytest.fixture
def start(monkeypatch):
    """start(): MedVault's start, without its workers and its web server. Returns what was started."""
    started = []
    monkeypatch.setattr(run.jobs, "start", lambda: started.append("jobs"))
    monkeypatch.setattr(run, "_backfill_3d", lambda: None)
    monkeypatch.setattr(run.uvicorn, "run", lambda *a, **k: started.append("server"))
    monkeypatch.setattr(run.config, "OPEN_BROWSER", False)

    def go():
        run.main()
        return started
    return go


def test_a_start_clears_what_was_left_before(folder, monkeypatch, start):
    """By a small delete, by one after which the file couldn't be written anew, and from before MedVault
    erased anything."""
    _write(3, monkeypatch)
    with closing(sqlite3.connect(config.DB_PATH)) as c:
        c.execute("PRAGMA secure_delete=OFF")
        for (table,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            for col in [r[1] for r in c.execute(f"PRAGMA table_info({table})") if r[2] == "TEXT"]:
                c.execute(f"DELETE FROM {table} WHERE {col} LIKE '<p1:%'")
        c.commit()
    assert len(_marks_of(1)) > 100
    assert start() == ["jobs", "server"]
    assert _marks_of(1) == [] and _marks_of(0)


# ---- when it can't be done -------------------------------------------------------------------------------------

def _somebody_reads(monkeypatch):
    """Another program has the database open and doesn't let go."""
    monkeypatch.setattr(db, "REWRITE_WAIT_S", 0.2)
    c = sqlite3.connect(config.DB_PATH, isolation_level=None, check_same_thread=False)
    c.execute("BEGIN")
    c.execute("SELECT * FROM studies").fetchall()
    return c


class _Full(sqlite3.Connection):
    def execute(self, sql, *a):
        if sql == "VACUUM":
            raise sqlite3.OperationalError("database or disk is full")
        return super().execute(sql, *a)


def _the_disk_is_full(monkeypatch):
    real = db.connect
    monkeypatch.setattr(db, "connect", lambda *a, **k: real(*a, **k, factory=_Full))
    return sqlite3.connect(":memory:", check_same_thread=False)      # nothing to let go of afterwards


PROBLEMS = pytest.mark.parametrize("problem, says", [
    (_somebody_reads, "database is locked"), (_the_disk_is_full, "database or disk is full")], ids=["busy", "full"])


def _one_line(caplog, says):
    [r] = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert r.exc_info is None and "\n" not in r.getMessage() and says in r.getMessage()


@BOTH
@PROBLEMS
def test_a_delete_works_all_the_same(anna, monkeypatch, caplog, delete, problem, says):
    held, real = [], removal.finish
    # just before the file is written anew; any sooner, and the delete itself would have to wait
    monkeypatch.setattr(removal, "finish", lambda noted: real(noted) or held.append(problem(monkeypatch)))
    r = delete(anna)
    held[0].close()
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert db.rows("SELECT * FROM studies") == [] and not (config.LIBRARY_DIR / "S").exists()
    _one_line(caplog, says)


@PROBLEMS
def test_medvault_starts_all_the_same(anna, monkeypatch, caplog, start, problem, says):
    held = []
    monkeypatch.setattr(run.importer, "backfill_demographics", lambda: held.append(problem(monkeypatch)))
    assert start() == ["jobs", "server"]
    held[0].close()
    _one_line(caplog, says)


# ---- meanwhile -------------------------------------------------------------------------------------------------

def test_everybody_else_waits_for_it(anna, monkeypatch, tmp_path):
    """Requests and jobs, reading and writing: they are late, and nothing fails."""
    temp = tmp_path / "temp"
    temp.mkdir()
    for name in ("TMP", "TEMP", "TMPDIR", "SQLITE_TMPDIR"):
        monkeypatch.setenv(name, str(temp))
    for n in range(60):      # more than SQLite keeps in memory by itself
        db.add_finding("S", "S.1", "vision", os.urandom(50_000).hex(), profile_id=anna)
    jid = db.new_job("analyze", "x", profile_id=anna)
    browser = api_client(anna)
    done, wrong, begun, copies = {}, [], [], set()
    asks = {"read": lambda: browser.get("/api/studies").status_code,
            "write": lambda: browser.post("/api/reports", json={"title": "Visit"}).status_code,
            "job reads": lambda: db.profile_of_study("S"),
            "job writes": lambda: db.update_job(jid, "running", "Reading") or "ok",
            "job stores": lambda: db.store_summary("S", "Fine.", profile_id=anna)}

    def ask(name):
        try:
            done[name] = asks[name](), time.time()
        except Exception as e:
            wrong.append((name, e))
    threads = [threading.Thread(target=ask, args=(name,)) for name in asks]

    def during():
        copies.update(p.name for p in temp.iterdir())
        if not begun and _locked():
            begun.append(time.time())
            for t in threads:
                t.start()
            time.sleep(1)
            begun.append(dict(done))
            begun.append(time.time())
    real = db.connect

    def connect(*a, **k):
        c = real(*a, **k)
        if "isolation_level" in k:         # the one that writes the file anew
            c.set_progress_handler(during, 500)
        return c
    monkeypatch.setattr(db, "connect", connect)
    db.rewrite()
    for t in threads:
        t.join(30)
    assert wrong == [] and {k: v for k, (v, _) in done.items()} == {
        "read": 200, "write": 200, "job reads": anna, "job writes": "ok", "job stores": True}
    assert begun[1] == {} and all(at > begun[2] for _, at in done.values())       # none of them before
    assert db.one("SELECT status, message FROM jobs") == {"status": "running", "message": "Reading"}
    assert db.one("SELECT title FROM reports") == {"title": "Visit"}
    assert db.one("SELECT summary FROM studies") == {"summary": "Fine."}
    assert copies == set()        # no copy of the records in the computer's folder for temporary files


def _locked():
    with closing(sqlite3.connect(config.DB_PATH, timeout=0)) as c:
        try:
            c.execute("SELECT 1 FROM studies").fetchall()
        except sqlite3.OperationalError:
            return True
    return False
