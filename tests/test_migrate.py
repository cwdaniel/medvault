"""Upgrading a database from before profiles: everything moves into one profile, in one step,
with a copy of the old file kept next to it."""
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from medvault import config, db
from medvault.profiles import migrate, store

OLD_SCHEMA = (Path(__file__).parent / "old_schema.sql").read_text(encoding="utf-8")

# the columns db.init() had added to real databases by then
LATER_COLS = {
    "studies": ("patient_age TEXT", "patient_sex TEXT", "patient_birth TEXT", "reason TEXT",
                "clinical_notes TEXT"),
    "report_items": ("kind TEXT DEFAULT 'compare'", "tag_id INTEGER", "measurement_id INTEGER",
                     "view_id INTEGER", "capture_id INTEGER"),
    "measurements": ("approximate INTEGER DEFAULT 0",),
    "captures": ("approximate INTEGER DEFAULT 0",),
    "chat_messages": ("meta TEXT",),
}

ROWS = """
INSERT INTO studies (study_uid, patient_name, study_date, imported_at, summary)
    VALUES ('S1', 'DOE^JOHN', '20200105', 200, 'older'), ('S2', 'Jane Doe', '20240310', 100, 'newer');
INSERT INTO series (series_uid, study_uid, num_files, path) VALUES ('A', 'S1', 3, 'a'), ('B', 'S2', 4, 'b');
INSERT INTO findings (study_uid, series_uid, kind, content) VALUES ('S1', 'A', 'vision', 'ok');
INSERT INTO tags (study_uid, series_uid, title) VALUES ('S1', 'A', 'Spot');
INSERT INTO measurements (study_uid, series_uid, kind) VALUES ('S1', 'A', 'ruler');
INSERT INTO measurements (study_uid, series_uid, kind, source_measurement_id)
    VALUES ('S2', 'B', 'ruler', 1);
INSERT INTO reports (title, created_at) VALUES ('Appointment', 1);
INSERT INTO report_items (report_id, set_id, position) VALUES (1, 1, 0);
INSERT INTO compare_sets (region, status) VALUES ('head', 'ready');
INSERT INTO compare_members (set_id, series_uid, status) VALUES (1, 'A', 'ready');
INSERT INTO captures (series_uid, path) VALUES ('A', 'captures/1.png');
INSERT INTO chat_messages (conv_id, role, content, created_at)
    VALUES (3, 'user', 'hi', 10), (3, 'assistant', 'hello', 11), (7, 'user', 'again', 20);
INSERT INTO jobs (kind, target, status, message) VALUES ('import', 'x', 'done', 'Done');
INSERT INTO profile (key, value) VALUES ('medications', 'lisinopril 10 mg daily'), ('allergies', '');
"""

LATER_VALUES = """
UPDATE studies SET patient_sex='F', reason='headache' WHERE study_uid='S2';
UPDATE report_items SET kind='tag', tag_id=1;
UPDATE chat_messages SET meta='{"steps": []}' WHERE role='assistant';
UPDATE captures SET approximate=1;
"""


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path / "library")
    monkeypatch.setattr(config, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "medvault.db")
    return tmp_path


def sql(script, path=None):
    with closing(sqlite3.connect(path or config.DB_PATH)) as c:
        c.executescript(script)
        c.commit()


def make_old(rows=ROWS, later=True):
    sql(OLD_SCHEMA)
    if later:
        sql("".join(f"ALTER TABLE {t} ADD COLUMN {col};" for t, cols in LATER_COLS.items()
                    for col in cols))
    sql(rows)


def dump(path=None):
    """Every table's columns and rows, exactly as they are on disk."""
    with closing(sqlite3.connect(path or config.DB_PATH)) as c:
        out = {}
        for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            cols = [r[1] for r in c.execute(f"PRAGMA table_info({t})")]
            out[t] = (cols, sorted(c.execute(f"SELECT * FROM {t}").fetchall(), key=repr))
        return out


def names():
    return [r["name"] for r in db.rows("SELECT name FROM profiles")]


def backup():
    return config.DB_PATH.parent / migrate.BACKUP_NAME


@pytest.fixture
def old_db(data_dir):
    make_old()
    sql(LATER_VALUES)
    return data_dir


def test_everything_lands_in_one_profile(old_db):
    db.init()
    p = db.rows("SELECT * FROM profiles")
    assert [(x["name"], x["creator_login_id"]) for x in p] == [("Jane Doe", None)]
    for t in ("studies", "reports", "compare_sets", "jobs", "chats"):
        assert {r["profile_id"] for r in db.rows(f"SELECT profile_id FROM {t}")} == {p[0]["id"]}
    assert store.get_info(p[0]["id"])["medications"] == "lisinopril 10 mg daily"
    assert {r["id"] for r in db.rows("SELECT id FROM chats")} == {3, 7}
    assert [r["created_at"] for r in db.rows("SELECT created_at FROM chats ORDER BY id")] == [10, 20]
    assert all(r["dicom_uid"] == r["study_uid"] for r in db.rows("SELECT * FROM studies"))
    assert all(r["dicom_uid"] == r["series_uid"] for r in db.rows("SELECT * FROM series"))


def test_old_rows_are_unchanged(old_db):
    before = dump()
    db.init()
    after = dump()
    info = before.pop("profile")[1]
    assert "profile" not in after
    assert sorted((k, v) for _, k, v in after["profile_info"][1]) == sorted(info)
    # SQLite's own id counters: the old ones stay, the new tables add theirs
    assert set(before.pop("sqlite_sequence")[1]) <= set(after["sqlite_sequence"][1])
    for t, (cols, rows) in before.items():
        new_cols, new_rows = after[t]
        keep = [new_cols.index(c) for c in cols]
        assert sorted((tuple(r[i] for i in keep) for r in new_rows), key=repr) == rows, t


def test_nothing_deleted_stays_in_the_upgraded_file(old_db):
    """The upgrade moves the health information to another table, and drops the old one."""
    sql("UPDATE profile SET value='plugh ' || hex(zeroblob(9000)) || ' plugh' WHERE key='medications'")
    db.init()
    assert b"plugh" in config.DB_PATH.read_bytes()
    db.execute("DELETE FROM profile_info")
    assert b"plugh" not in config.DB_PATH.read_bytes()
    assert b"plugh" in backup().read_bytes()        # that copy is kept as it was


def test_every_connection_erases_what_it_deletes(old_db, monkeypatch):
    opened, real = [], sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: opened.append(real(*a, **k, factory=_Kept)) or opened[-1])
    db.init()
    db.rows("SELECT * FROM studies")
    assert len(opened) >= 5         # the upgrade's own, the two of the copy, init's and that one
    assert [c.erases for c in opened] == [1] * len(opened)


class _Kept(sqlite3.Connection):
    erases = None

    def close(self):
        self.erases = self.execute("PRAGMA secure_delete").fetchone()[0]
        super().close()


def test_database_without_the_later_columns(data_dir):
    make_old(later=False)
    db.init()
    assert [r["approximate"] for r in db.rows("SELECT approximate FROM measurements ORDER BY id")
            ] == [0, 1]
    assert db.one("SELECT kind FROM report_items")["kind"] == "compare"
    assert names() == ["Jane Doe"]


def test_upgraded_database_matches_a_new_one(data_dir):
    def shape():
        cols = {t: set(c) for t, (c, _) in dump().items()}
        indexes = {(r["tbl_name"], r["name"]) for r in
                   db.rows("SELECT tbl_name, name FROM sqlite_master WHERE type='index'")}
        return cols, indexes

    db.init()
    new = shape()
    assert "removals" in new[0]
    os.remove(config.DB_PATH)
    make_old(later=False)
    db.init()
    assert shape() == new
    assert {"ix_studies_profile", "ix_reports_profile", "ix_compare_sets_profile",
            "ix_jobs_profile", "ix_chats_profile", "ix_batches_profile",
            "ix_shares_profile"} <= {name for _, name in new[1]}


@pytest.mark.parametrize("studies, name", [
    ("('1', 'DOE^JANE^^', '20240101', 1)", "DOE JANE"),
    ("('1', 'First', '20240101', 1), ('2', 'Second', '20240101', 2)", "Second"),
    ("('1', 'Dated', '20200101', 1), ('2', 'Undated', '', 2)", "Dated"),
    ("('1', 'Earlier', NULL, 1), ('2', 'Later', NULL, 2)", "Later"),
    ("('1', 'Named', '20200101', 1), ('2', ' ^ ', '20240101', 2)", "Me"),
])
def test_name_comes_from_the_newest_study(data_dir, studies, name):
    make_old("INSERT INTO studies (study_uid, patient_name, study_date, imported_at) "
             f"VALUES {studies};")
    db.init()
    assert names() == [name]


def test_name_falls_back_to_me(data_dir):
    make_old(ROWS + "UPDATE studies SET patient_name=NULL;")
    db.init()
    assert names() == ["Me"]


def test_empty_database_gets_no_profile(data_dir):
    db.init()
    assert names() == []
    assert not backup().exists()


@pytest.mark.parametrize("rows", [
    "",
    "INSERT INTO jobs (kind, status) VALUES ('import', 'done');",
    "INSERT INTO profile (key, value) VALUES ('dob', ''), ('sex', '  ');",
])
def test_old_database_with_nothing_worth_keeping_gets_no_profile(data_dir, rows):
    make_old(rows)
    db.init()
    assert names() == []
    assert all(r["profile_id"] is None for r in db.rows("SELECT profile_id FROM jobs"))


@pytest.mark.parametrize("rows", [
    "INSERT INTO reports (title) VALUES ('r');",
    "INSERT INTO compare_sets (region) VALUES ('head');",
    "INSERT INTO chat_messages (conv_id, role) VALUES (1, 'user');",
])
def test_data_without_scans_gets_a_profile(data_dir, rows):
    make_old(rows)
    db.init()
    assert names() == ["Me"]


def test_health_info_without_scans_is_kept(data_dir):
    make_old("INSERT INTO profile (key, value) VALUES ('allergies', 'penicillin');")
    db.init()
    assert names() == ["Me"]
    assert store.get_info(db.one("SELECT id FROM profiles")["id"])["allergies"] == "penicillin"


def test_backup_is_a_working_copy_of_the_old_file(old_db):
    before = dump()
    db.init()
    assert dump(backup()) == before
    assert "profiles" not in dump(backup())
    assert not list(old_db.glob("*.tmp"))


def test_failure_leaves_the_old_database(old_db, monkeypatch):
    before = dump()
    real = migrate._drop_old_profile

    def fail(c):
        real(c)
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(migrate, "_drop_old_profile", fail)
    with pytest.raises(migrate.UpgradeFailed) as e:
        db.init()
    assert str(backup()) in str(e.value) and "unchanged" in str(e.value)
    assert "disk I/O error" in str(e.value)
    assert dump() == before
    monkeypatch.setattr(migrate, "_drop_old_profile", real)
    db.init()
    assert names() == ["Jane Doe"]
    assert dump(backup()) == before


def test_second_start_changes_nothing(old_db):
    db.init()
    after, copy = dump(), backup().read_bytes()
    os.utime(backup(), (1, 1))
    db.init()
    assert dump() == after
    assert backup().read_bytes() == copy and backup().stat().st_mtime == 1


@pytest.mark.parametrize("earlier_copy", [None, b"an earlier copy"])
def test_backup_failure_stops_the_upgrade(old_db, monkeypatch, earlier_copy):
    if earlier_copy:
        backup().write_bytes(earlier_copy)
    before = dump()

    def fail(source, target):
        Path(target).write_bytes(b"half a copy")
        raise OSError("No space left on device")

    monkeypatch.setattr(migrate, "_copy", fail)
    with pytest.raises(migrate.UpgradeFailed) as e:
        db.init()
    msg = str(e.value)
    assert "safety copy" in msg and "unchanged" in msg and "No space left" in msg
    assert migrate.BACKUP_NAME not in msg
    assert dump() == before
    assert (backup().read_bytes() if backup().exists() else None) == earlier_copy
    assert not list(old_db.glob("*.tmp"))


def test_leftover_partial_copy_does_not_block(old_db):
    (old_db / (migrate.BACKUP_NAME + ".tmp")).write_bytes(b"cut off by a power failure" * 100)
    before = dump()
    db.init()
    assert dump(backup()) == before


def test_second_process_finds_the_upgrade_done(old_db, monkeypatch):
    """Both saw an old database; the one that waited must not redo it or overwrite the copy."""
    before = dump()
    real = migrate._begin

    def other_process_goes_first(c):
        monkeypatch.setattr(migrate, "_begin", real)
        migrate.run()
        real(c)

    monkeypatch.setattr(migrate, "_begin", other_process_goes_first)
    db.init()
    assert names() == ["Jane Doe"]
    assert dump(backup()) == before


def test_store(data_dir):
    db.init()
    a = store.create_profile("Ann", None, {"dob": "1990-01-01"})
    b = store.create_profile("Ben", 5)
    assert store.get_profile(b)["name"] == "Ben" and store.get_profile(b)["creator_login_id"] == 5
    assert store.get_profile(99) is None
    store.set_info(b, {"sex": "male"})
    assert store.get_info(a) == {**{k: "" for k in db.PROFILE_KEYS}, "dob": "1990-01-01"}
    assert store.get_info(b)["sex"] == "male" and store.get_info(b)["dob"] == ""


def test_start_stops_with_the_message(data_dir, monkeypatch, capsys):
    import run

    def fail():
        raise migrate.UpgradeFailed("MedVault couldn't upgrade your database.")

    monkeypatch.setattr(db, "init", fail)
    with pytest.raises(SystemExit) as e:
        run.main()
    assert e.value.code == 1
    assert "couldn't upgrade your database" in capsys.readouterr().out
