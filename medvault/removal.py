"""Files to delete once the database no longer refers to them.

A delete notes its files in the same transaction that removes their rows, and they are removed
after the commit. So a delete that fails leaves both as they were, and one cut off half way (the
app is closed, Windows has a file locked) is finished later instead of leaving images of a
deleted scan on disk with nothing pointing at them.

A disc says itself what its scans are called, and their folders are named after that. So a noted path
is never taken at its word: only what MedVault makes, where it makes it, is removed.
"""
import logging
import re
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

from . import config, db

log = logging.getLogger("medvault.removal")


@contextmanager
def delete():
    """One delete, as (connection, list): remove the rows on the connection, and add the files that
    go with them to the list. If that fails, nothing has happened. Once it is stored it has worked,
    also when a file can't go yet: that one stays noted."""
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")   # nothing gets saved about it while it is going
        files = []
        yield c, files
        noted = mark(c, files)
    try:
        finish(noted)
    except Exception:
        log.exception("couldn't remove the files of a delete; they go at the next start")


def mark(c, paths):
    """Note paths for removal, on the caller's connection so it commits (or not) with the rows.
    Returns the notes, for finish(). A path that is noted already gets a new note: whoever made the
    old one leaves it to us."""
    now = time.time()
    noted = [(str(p), now) for p in paths]
    c.executemany("INSERT OR REPLACE INTO removals (path, created_at) VALUES (?,?)", noted)
    return noted


def keep(c, path):
    """Take a note back, on the caller's connection: its folder is part of the library from now on."""
    c.execute("DELETE FROM removals WHERE path=?", (str(path),))


def finish(noted=None):
    """Remove the files of these notes. At the start of the app: of all there are. Not later, because
    an old one's disc may be being imported again. A path stays noted until it is really gone."""
    try:
        there = [(r["path"], r["created_at"]) for r in db.rows("SELECT path, created_at FROM removals")]
    except Exception:       # what this cleans up after is over by now, and ended as it did
        log.exception("couldn't look up what to remove; it goes at the next start")
        return
    if noted is not None:       # an import has noted every image it adds, and taken most of that back by now
        still = set(there)
        there = [note for note in noted if note in still]
    places = {}
    for path, created_at in there:
        try:
            _finish_one(path, created_at, places)
        except Exception:
            log.exception("couldn't remove %s", path)


def _where(path):
    """Where it really is, ".." and links followed. If it goes while Windows is being asked, the answer
    starts with \\\\?\\ and matches nothing; asked again, it is the plain one."""
    target = path.resolve()
    return path.resolve() if str(target).startswith("\\\\?\\") else target


def _is_ours(target):
    """Is this one of the things a delete may take: the images of one series, a single one (left over from an
    import that wasn't finished), what was made from them, one comparison, one picture, one measurement's mask,
    one upload or one document. Never a folder that holds those of everybody. In big or small letters, which is the same
    place in Windows."""
    data = config.DATA_DIR
    for folder, names in ((config.LIBRARY_DIR, r"[^/]+/[^/]+(/[^/]+\.dcm)?"),
                          (config.RESULTS_DIR, r"(?!compare$)[^/]+"),
                          (config.RESULTS_DIR / "compare", r"[0-9]+"),
                          (data / "captures", r"[0-9]+\.png"),
                          (data / "measure_masks", r"[0-9]+\.npz"),
                          (data / "incoming", r"[0-9a-f]{32}"),
                          (data / "records", r"[0-9]+\.[a-z0-9]+")):
        folder = _where(folder)
        if folder in target.parents and re.fullmatch(names, target.relative_to(folder).as_posix(), re.I):
            return True
    return False


def _finish_one(noted, created_at, places):
    if not db.one("SELECT 1 x FROM removals WHERE path=? AND created_at=?", (noted, created_at)):
        return   # done already, or noted again by a later delete, which sees to it itself
    path = Path(noted)
    target = _where(path)     # so neither ".." nor a link can lead somewhere else
    if not _is_ours(target):
        log.warning("not removing %s: it isn't one of the files or folders MedVault makes", noted)
        return
    if path.is_dir():
        in_use, has_inside = _in_use(target, places)
        if has_inside and not in_use:
            log.warning("not removing %s: the folder of a scan in use is inside it", noted)
            return
        if not in_use:
            shutil.rmtree(path, ignore_errors=True)
            if path.exists():
                return   # something in it is still locked: next time
    else:
        path.unlink(missing_ok=True)
    if target.parent.parent == _where(config.LIBRARY_DIR):
        _drop_if_empty(target.parent)
    db.execute("DELETE FROM removals WHERE path=? AND created_at=?", (noted, created_at))


def _drop_if_empty(study_folder):
    """A scan's images are in library/<study>/<series>. With the last series gone the study's folder is
    empty, but its name still says that there was one."""
    try:
        study_folder.rmdir()      # which only works on an empty one
    except OSError:
        pass


def _in_use(target, places):
    """(is it a folder of a scan that is there now, is such a folder inside it). The same disc
    imported again goes to the same place, and its files are not the ones that were deleted.

    The scans are read again for every path, as one can come back while the others go. Where their
    folders really are takes much longer to find out, so `places` remembers that."""
    in_use = has_inside = False
    for row in db.rows("SELECT path FROM series WHERE path <> ''"):
        if row["path"] not in places:
            folder = Path(row["path"])
            both = {_where(folder), _where(config.RESULTS_DIR / folder.name)}
            places[row["path"]] = both, {p for f in both for p in f.parents}
        both, above = places[row["path"]]
        in_use = in_use or target in both
        has_inside = has_inside or target in above
    return in_use, has_inside
