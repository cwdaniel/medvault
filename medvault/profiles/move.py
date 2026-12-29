"""Giving a scan to somebody else, and taking a scan, or everything somebody has, out of MedVault: every
row and every file.

SQLite removes nothing by itself here (no foreign keys), so each table with something of a person in
it is named below. test_delete_person.py goes through all tables there are and fails for a new one."""
from pathlib import Path

from .. import config, db, removal, uploads
from ..compare import store as compare_store
from ..importer import _safe
from ..measure import store as measure_store
from ..records import store as record_store
from ..tags import store as tags_store
from ..views import store as views_store


def delete_study(uid):
    """All of it in one transaction, so a failure leaves the scan as it was. Its files go afterwards, and
    then what is left of the text in the database file."""
    with removal.delete() as (c, files):
        files += _delete_study(c, uid)
    db.rewrite()


def move_study(uid, pid):
    """The scan is `pid`'s from now on, with its tags, measurements and organ maps. What the AI wrote about
    it goes, because it had the other person's health info in mind, and so do comparisons with the other
    person's scans, and its places in their reports. False if they have this scan already."""
    with removal.delete() as (c, files):
        if c.execute("SELECT 1 FROM studies a JOIN studies b ON a.dicom_uid = b.dicom_uid "
                     "WHERE a.study_uid=? AND b.study_uid<>? AND b.profile_id=?", (uid, uid, pid)).fetchone():
            return False
        for sid in compare_store.sets_for_study(c, uid):
            c.execute("DELETE FROM report_items WHERE set_id=?", (sid,))
            files += _delete_set(c, sid)
        for column, table in (("tag_id", "tags"), ("measurement_id", "measurements"), ("view_id", "saved_views"),
                              ("capture_id", "captures")):
            c.execute(f"DELETE FROM report_items WHERE {column} IN (SELECT id FROM {table} WHERE study_uid=?)", (uid,))
        # a measurement followed over time: from here on on its own
        c.execute("UPDATE measurements SET source_measurement_id=NULL WHERE study_uid=? OR source_measurement_id IN "
                  "(SELECT id FROM measurements WHERE study_uid=?)", (uid, uid))
        c.execute("DELETE FROM findings WHERE study_uid=? AND kind IN ('vision', 'summary', 'question')", (uid,))
        c.execute("UPDATE studies SET profile_id=?, summary=NULL WHERE study_uid=?", (pid, uid))
    return True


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
        files += record_store.delete_for_profile(c, pid)
        for table in ("reports", "chats", "visits", "pains", "profile_info", "profile_shares", "jobs", "upload_batches"):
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
