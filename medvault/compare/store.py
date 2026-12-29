"""SQL for compare_sets / compare_members / compare_findings / reports / report_items."""
import json
import time

from .. import config, db, removal

MEMBER_FIELDS = {"status", "message", "auto_quality", "user_quality", "info"}
REPORT_FIELDS = {"title", "appointment"}
ITEM_FIELDS = {"set_id", "earlier_series_uids", "plane", "image_index", "mode", "alpha",
               "aligned", "normalized", "wc", "ww", "ai_text", "note", "position", "kind", "tag_id",
               "measurement_id", "view_id", "capture_id"}


def _check(fields, allowed):
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"unknown field(s): {', '.join(sorted(bad))}")


def _enc(fields):
    """JSON-encode the structured columns (info, earlier_series_uids)."""
    f = dict(fields)
    for k in ("info", "earlier_series_uids"):
        if k in f and not isinstance(f[k], str) and f[k] is not None:
            f[k] = json.dumps(f[k])
    return f


def _dec(row, key):
    if row.get(key):
        try:
            row[key] = json.loads(row[key])
        except ValueError:
            row[key] = None
    else:
        row[key] = None
    return row


def _update(table, where_sql, where_args, fields):
    if not fields:
        return
    cols = list(fields)
    db.execute(f"UPDATE {table} SET " + ", ".join(f"{c}=?" for c in cols) + f" WHERE {where_sql}",
               (*[fields[c] for c in cols], *where_args))


# ---- compare sets -----------------------------------------------------------

def create_set(region, reference_uid, earlier_uids, kind, seq):
    """The comparison belongs to the reference series' person; ValueError if another series
    in it is somebody else's. None (nothing stored) if one of the scans has been deleted."""
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")     # so a delete can't slip in between the check and the rows
        pid, *others = (db.profile_of_series(u, c) for u in (reference_uid, *earlier_uids))
        if None in (pid, *others):
            return None
        if set(others) - {pid}:
            raise ValueError("These scans belong to different people, so they can't be compared")
        sid = db.insert_for_profile("compare_sets", {
            "region": region, "seq": seq, "kind": kind, "reference_series_uid": reference_uid,
            "status": "queued", "created_at": time.time(), "profile_id": pid}, c)
        if sid is None:
            return None
        c.executemany("INSERT INTO compare_members (set_id, series_uid, status) VALUES (?,?,'queued')",
                      [(sid, uid) for uid in earlier_uids])
    return sid


def _members(set_id):
    out = [_dec(m, "info") for m in db.rows(
        "SELECT * FROM compare_members WHERE set_id=? ORDER BY rowid", (set_id,))]
    for m in out:
        info = m.get("info")
        if isinstance(info, dict) and info.get("dims") and not info.get("mov_label"):
            # prepared before info carried the older series' own description: look it up
            row = db.one("SELECT description FROM series WHERE series_uid=?", (m["series_uid"],))
            info["mov_label"] = (row or {}).get("description") or m["series_uid"]
    return out


def get_set(set_id):
    s = db.one("SELECT * FROM compare_sets WHERE id=?", (set_id,))
    if not s:
        return None
    s["members"] = _members(set_id)
    return s


def list_sets(pid):
    out = db.rows("SELECT * FROM compare_sets WHERE profile_id=? ORDER BY id DESC", (pid,))
    for s in out:
        s["members"] = _members(s["id"])
    return out


def set_folder(set_id):
    return config.RESULTS_DIR / "compare" / str(set_id)


def delete_set_rows(c, set_id):
    c.execute("DELETE FROM compare_members WHERE set_id=?", (set_id,))
    c.execute("DELETE FROM compare_findings WHERE set_id=?", (set_id,))
    c.execute("DELETE FROM compare_sets WHERE id=?", (set_id,))


def delete_set(set_id):
    with removal.delete() as (c, files):   # all at once: a note arriving from the AI can't land in between
        delete_set_rows(c, set_id)
        files.append(set_folder(set_id))


BUSY = ("queued", "preparing")


def mark_queued(set_id):
    """The set and every member wait for the compare worker (set as soon as a job is queued)."""
    db.execute("UPDATE compare_sets SET status='queued', message=NULL WHERE id=?", (set_id,))
    db.execute("UPDATE compare_members SET status='queued', message=NULL WHERE set_id=?", (set_id,))


def update_set(set_id, **fields):
    _check(fields, {"status", "message", "region", "seq", "kind"})
    _update("compare_sets", "id=?", (set_id,), fields)


def update_member(set_id, series_uid, **fields):
    _check(fields, MEMBER_FIELDS)
    _update("compare_members", "set_id=? AND series_uid=?", (set_id, series_uid), _enc(fields))


def sets_for_study(c, study_uid):
    """Ids of sets whose reference or any member series belongs to the study."""
    return [r["id"] for r in c.execute(
        "SELECT DISTINCT s.id FROM compare_sets s "
        "LEFT JOIN compare_members m ON m.set_id = s.id "
        "WHERE s.reference_series_uid IN (SELECT series_uid FROM series WHERE study_uid=?) "
        "OR m.series_uid IN (SELECT series_uid FROM series WHERE study_uid=?) "
        "ORDER BY s.id", (study_uid, study_uid)).fetchall()]


def add_compare_finding(set_id, earlier_uid, plane, index, text):
    """Returns its id, or None (nothing stored) if the comparison has been deleted."""
    with db.conn() as c:
        cur = c.execute(
            "INSERT INTO compare_findings (set_id, earlier_series_uid, plane, image_index, content, "
            "created_at) SELECT ?,?,?,?,?,? WHERE EXISTS (SELECT 1 FROM compare_sets WHERE id=?)",
            (set_id, earlier_uid, plane, index, text, time.time(), set_id))
        return cur.lastrowid if cur.rowcount else None


# ---- reports ----------------------------------------------------------------

def create_report(pid, title):
    """None (nothing stored) if the person has been deleted."""
    now = time.time()
    return db.insert_for_profile("reports", {"title": title, "created_at": now, "updated_at": now,
                                             "profile_id": pid})


def _items(report_id):
    return [_dec(i, "earlier_series_uids") for i in db.rows(
        "SELECT * FROM report_items WHERE report_id=? ORDER BY position, id", (report_id,))]


def get_report(report_id):
    r = db.one("SELECT * FROM reports WHERE id=?", (report_id,))
    if not r:
        return None
    r["items"] = _items(report_id)
    return r


def list_reports(pid):
    return db.rows("SELECT r.*, (SELECT COUNT(*) FROM report_items i WHERE i.report_id=r.id) "
                   "AS n_items FROM reports r WHERE r.profile_id=? "
                   "ORDER BY r.updated_at DESC, r.id DESC", (pid,))


def _touch(report_id):
    db.execute("UPDATE reports SET updated_at=? WHERE id=?", (time.time(), report_id))


def update_report(report_id, **fields):
    _check(fields, REPORT_FIELDS)
    _update("reports", "id=?", (report_id,), fields)
    _touch(report_id)


def delete_report(report_id):
    db.execute("DELETE FROM report_items WHERE report_id=?", (report_id,))
    db.execute("DELETE FROM reports WHERE id=?", (report_id,))


# the report item fields that name a record which belongs to a person through its study
_STUDY_LINKS = (("tag_id", "tags"), ("measurement_id", "measurements"),
                ("view_id", "saved_views"), ("capture_id", "captures"))


def _check_owner(report_id, fields):
    """ValueError when a field would put somebody else's record into the report. Records that
    don't exist are left alone: they show as deleted."""
    report = db.one("SELECT profile_id FROM reports WHERE id=?", (report_id,))
    if not report:
        return
    owners = {db.profile_of_series(u) for u in fields.get("earlier_series_uids") or []}
    if fields.get("set_id") is not None:
        s = db.one("SELECT profile_id FROM compare_sets WHERE id=?", (fields["set_id"],))
        owners.add((s or {}).get("profile_id"))
    for key, table in _STUDY_LINKS:
        if fields.get(key) is not None:
            row = db.one(f"SELECT study_uid FROM {table} WHERE id=?", (fields[key],))
            owners.add(db.profile_of_study((row or {}).get("study_uid")))
    if owners - {None, report["profile_id"]}:
        raise ValueError("That belongs to someone else, so it can't go in this report")


def add_item(report_id, **fields):
    """None (nothing stored) if the report has been deleted."""
    _check(fields, ITEM_FIELDS)
    _check_owner(report_id, fields)
    f = _enc(fields)
    if f.get("position") is None:
        f["position"] = (db.one("SELECT COALESCE(MAX(position), -1) + 1 AS p FROM report_items "
                                "WHERE report_id=?", (report_id,)) or {"p": 0})["p"]
    f["report_id"] = report_id
    iid = db.insert_while("reports", "id", report_id, "report_items", f)
    _touch(report_id)
    return iid


def update_item(item_id, **fields):
    _check(fields, ITEM_FIELDS)
    it = db.one("SELECT report_id FROM report_items WHERE id=?", (item_id,))
    if it:
        _check_owner(it["report_id"], fields)
    _update("report_items", "id=?", (item_id,), _enc(fields))
    if it:
        _touch(it["report_id"])


def delete_item(item_id):
    it = db.one("SELECT report_id FROM report_items WHERE id=?", (item_id,))
    db.execute("DELETE FROM report_items WHERE id=?", (item_id,))
    if it:
        _touch(it["report_id"])


def reorder_items(report_id, item_ids):
    with db.conn() as c:
        for pos, iid in enumerate(item_ids):
            c.execute("UPDATE report_items SET position=? WHERE id=? AND report_id=?",
                      (pos, iid, report_id))
    _touch(report_id)


# Alignment quality (register.edge_ncc: NCC of gradient-magnitude images inside the eroded
# reference mask) below this reads "alignment may be off". Calibrated 2026-11-06 on the patient's
# real pairs: registered T1 3D 0.594, FLAIR 0.601, dADC 0.598, chest PA 0.614; the same pairs with
# an extra 6 mm shift or 5 deg rotation scored 0.12-0.49. Midpoint of the 0.49..0.59 gap.
QUALITY_THRESHOLD = 0.54
QUALITY_METRIC = "edge_ncc"  # info["quality_metric"] written by prepare; anything else is stale
# Below this fraction of the (eroded) reference head covered by the older scan, a high score only
# describes a sliver, so the pair reads "may be off" whatever the score.
COVERAGE_FLOOR = 0.5


def quality_note(member):
    """Why the automatic quality can't be trusted (None when it can, or the user flagged it)."""
    if member.get("user_quality") or member.get("auto_quality") is None:
        return None
    info = member.get("info") or {}
    if info.get("quality_metric") != QUALITY_METRIC:
        return ("Prepared by an older version of MedVault; prepare this comparison again to "
                "check the alignment.")
    if float(info.get("coverage") or 0.0) < COVERAGE_FLOOR:
        return ("The older scan covers less than half of the newer one, so the alignment "
                "cannot be confirmed.")
    return None


def quality_state(member):
    """'good'/'off' when the user flagged it; else 'may_be_off' when the member was prepared with
    an older metric, when the older scan covers less than COVERAGE_FLOOR of the reference head,
    or when the score is below QUALITY_THRESHOLD; else 'ok' (also before preparation)."""
    uq = member.get("user_quality")
    if uq:
        return uq
    aq = member.get("auto_quality")
    if aq is None:
        return "ok"
    if quality_note(member):
        return "may_be_off"
    return "may_be_off" if aq < QUALITY_THRESHOLD else "ok"
