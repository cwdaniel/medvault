"""Taking a scan, or everything somebody has, out of MedVault: every row and every file.

SQLite removes nothing by itself here (no foreign keys), so each table with something of a person in
it is named below. test_delete_person.py goes through all tables there are and fails for a new one."""
from pathlib import Path

from .. import config, db, removal, uploads
from ..compare import store as compare_store
from ..importer import _safe
from ..measure import store as measure_store
from ..tags import store as tags_store
from ..views import store as views_store


def delete_study(uid):
    """All of it in one transaction, so a failure leaves the scan as it was. Its files go afterwards, and
    then what is left of the text in the database file."""
    with removal.delete() as (c, files):
        files += _delete_study(c, uid)
    db.rewrite()


def delete_profile(pid, check=None):
    """The person and everything of theirs. check(c) is asked first, in the same transaction; if it
    raises, nothing has happened. A job that is still busy with them notices, and stops."""
    with removal.delete() as (c, files):
        if check:
            check(c)

        def theirs(column, table):
            return [r[0] for r in c.execute(f"SELECT {column} FROM {table} WHERE profile_id=?", (pid,))]
        for uid in theirs("study_uid", "studies"):
            files += _delete_study(c, uid)
        for sid in theirs("id", "compare_sets"):     # none, unless a scan of it was gone already
            files += _delete_set(c, sid)
        for table, column, owners in (("report_items", "report_id", "reports"), ("chat_messages", "conv_id", "chats")):
            c.execute(f"DELETE FROM {table} WHERE {column} IN (SELECT id FROM {owners} WHERE profile_id=?)", (pid,))
        files += [uploads.incoming() / bid for bid in theirs("id", "upload_batches")]
        for table in ("reports", "chats", "profile_info", "profile_shares", "jobs", "upload_batches"):
            c.execute(f"DELETE FROM {table} WHERE profile_id=?", (pid,))
        c.execute("DELETE FROM profiles WHERE id=?", (pid,))
    db.rewrite()


def _delete_study(c, uid):
    """Every row about it, on the caller's connection. Returns the files that go with them."""
    files = []
    for sid in compare_store.sets_for_study(c, uid):
        files += _delete_set(c, sid)
    tags_store.delete_tags_for_study(uid, c)
    files += measure_store.delete_for_study(c, uid)
    views_store.delete_views_for_study(c, uid)
    files += views_store.delete_captures_for_study(c, uid)
    for path, series in c.execute("SELECT path, series_uid FROM series WHERE study_uid=?", (uid,)).fetchall():
        if path:     # its results have the same name, except those of a scan from before with an odd one
            files += {str(path), str(config.RESULTS_DIR / Path(path).name), str(config.RESULTS_DIR / _safe(series))}
    for table in ("findings", "series", "studies"):
        c.execute(f"DELETE FROM {table} WHERE study_uid=?", (uid,))
    return files


def _delete_set(c, sid):
    compare_store.delete_set_rows(c, sid)
    return [compare_store.set_folder(sid)]
