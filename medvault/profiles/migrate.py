"""Upgrade a database from before profiles: all of it becomes one profile's.

It holds someone's medical history and can't be made again, so the file is copied first and
everything happens in one transaction: it completes, or the database stays as it was.
"""
import logging
import os
import sqlite3
from contextlib import closing

from .. import config, db
from . import store

BACKUP_NAME = "medvault-before-profiles.db"
# Columns the existing tables gain (db.SCHEMA has them for new databases).
NEW_COLS = {
    "studies": ("profile_id INTEGER", "dicom_uid TEXT"),
    "series": ("dicom_uid TEXT",),
    "reports": ("profile_id INTEGER",),
    "compare_sets": ("profile_id INTEGER",),
    "jobs": ("profile_id INTEGER", "study_uid TEXT", "question TEXT"),
}

log = logging.getLogger(__name__)


class UpgradeFailed(RuntimeError):
    """The database is as it was; the message says why and where the copy is."""


def run():
    with closing(sqlite3.connect(config.DB_PATH, timeout=30, isolation_level=None)) as c:
        if not _is_old(c):
            return
        backup = config.DB_PATH.parent / BACKUP_NAME
        copied = False
        try:
            _begin(c)
            # another MedVault may have upgraded it while this one waited for the lock
            if not _is_old(c):
                return
            _back_up(backup)
            copied = True
            _upgrade(c)
            c.execute("COMMIT")
        except Exception as e:
            # closing the connection rolls back whatever was not committed
            raise UpgradeFailed(_failure(e, backup if copied else None)) from e
    log.info("Database upgraded for profiles; the old one is kept at %s", backup)


def _failure(error, backup):
    if backup:
        return ("MedVault couldn't upgrade your database. Your database is unchanged, and a copy "
                f"of it is at {backup}\nThe problem was: {error}")
    return ("MedVault couldn't make a safety copy of your database, so it didn't upgrade it. "
            "Your database is unchanged. Check that the disk has free space and that no other "
            f"program is using the data folder, then start MedVault again.\nThe problem was: {error}")


def _is_old(c):
    have = _columns(c, "studies")
    return bool(have) and "profile_id" not in have


def _columns(c, table):
    return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}


def _begin(c):
    c.execute("BEGIN IMMEDIATE")


def _back_up(backup):
    """Only a finished copy ever takes the backup's name."""
    part = backup.with_name(backup.name + ".tmp")
    part.unlink(missing_ok=True)   # cut off last time: SQLite won't write over half a file
    try:
        _copy(config.DB_PATH, part)
        os.replace(part, backup)
    finally:
        part.unlink(missing_ok=True)


def _copy(source, target):
    with closing(sqlite3.connect(source, timeout=30)) as src, \
            closing(sqlite3.connect(target)) as dst:
        src.backup(dst)


def _upgrade(c):
    # columns first: db.SCHEMA indexes profile_id, which old tables don't have yet
    for table, cols in NEW_COLS.items():
        have = _columns(c, table)
        for col in cols:
            if have and col.split()[0] not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
    # one statement at a time: executescript would commit the transaction
    statement = ""
    for line in db.SCHEMA.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            c.execute(statement)
            statement = ""
    db.add_columns(c)

    c.execute("UPDATE studies SET dicom_uid=study_uid")
    c.execute("UPDATE series SET dicom_uid=series_uid")
    has_old_info = bool(_columns(c, "profile"))
    if _has_records(c, has_old_info):
        _move_into_one_profile(c, has_old_info)
    if has_old_info:
        _drop_old_profile(c)


def _has_records(c, has_old_info):
    """Whether there is anything a profile should hold. Leftover jobs alone are not."""
    if any(c.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()
           for t in ("studies", "reports", "compare_sets", "chat_messages")):
        return True
    return has_old_info and any(str(v or "").strip()
                                for (v,) in c.execute("SELECT value FROM profile"))


def _move_into_one_profile(c, has_old_info):
    newest = c.execute("SELECT patient_name FROM studies ORDER BY COALESCE(study_date, '') DESC, "
                       "imported_at DESC LIMIT 1").fetchone()
    name = " ".join(str((newest and newest[0]) or "").replace("^", " ").split())
    pid = store.insert_profile(c, name or "Me", None)
    for table in ("studies", "reports", "compare_sets", "jobs"):
        c.execute(f"UPDATE {table} SET profile_id=?", (pid,))
    c.execute("INSERT INTO chats (id, profile_id, created_at) "
              "SELECT conv_id, ?, MIN(created_at) FROM chat_messages "
              "WHERE conv_id IS NOT NULL GROUP BY conv_id", (pid,))
    if has_old_info:
        c.execute("INSERT INTO profile_info (profile_id, key, value) "
                  "SELECT ?, key, value FROM profile", (pid,))


def _drop_old_profile(c):
    c.execute("DROP TABLE profile")
