"""Files to delete once the database no longer refers to them.

A delete notes its files in the same transaction that removes their rows, and they are removed
after the commit. So a delete that fails leaves both as they were, and one cut off half way (the
app is closed, Windows has a file locked) is finished later instead of leaving images of a
deleted scan on disk with nothing pointing at them.
"""
import logging
import shutil
import time
from pathlib import Path

from . import config, db

log = logging.getLogger("medvault.removal")


def mark(c, paths):
    """Note paths for removal, on the caller's connection so it commits (or not) with the rows."""
    c.executemany("INSERT OR IGNORE INTO removals (path, created_at) VALUES (?,?)",
                  [(str(p), time.time()) for p in paths])


def finish():
    """Remove what has been noted. A path stays noted until it is really gone."""
    for row in db.rows("SELECT path FROM removals"):
        try:
            _finish_one(row["path"])
        except Exception:
            log.exception("couldn't remove %s", row["path"])


def _finish_one(noted):
    path = Path(noted)
    target = path.resolve()   # ".." and links followed, so neither can lead out of our folders
    folders = [d.resolve() for d in (config.DATA_DIR, config.LIBRARY_DIR, config.RESULTS_DIR)]
    if target in folders or not any(d in target.parents for d in folders):
        log.warning("not removing %s: it is not inside MedVault's folders", noted)
        return
    if target not in _in_use():
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
        if path.exists():
            return   # something in it is still locked: next time
    db.execute("DELETE FROM removals WHERE path=?", (noted,))


def _in_use():
    """The folders of the scans that are there now: the same disc imported again goes to the same
    place, and its files are not the ones that were deleted."""
    used = set()
    for row in db.rows("SELECT path FROM series WHERE path <> ''"):
        folder = Path(row["path"])
        used |= {folder.resolve(), (config.RESULTS_DIR / folder.name).resolve()}
    return used
