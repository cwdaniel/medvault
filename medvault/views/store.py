"""SQL for saved_views (cameras in DICOM LPS mm) and captures (PNG files under the data dir)."""
import json
import time

from .. import config, db

VIEW_JSON = ("camera_json", "layout_json", "state_json")
VIEW_FIELDS = {"study_uid", "series_uid", "name", *VIEW_JSON, "created_at", "updated_at"}
CAPTURE_FIELDS = {"study_uid", "series_uid", "view_id", "measurement_id", "approximate", "path",
                  "width", "height", "created_at"}


def _check(fields, allowed):
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"unknown field(s): {', '.join(sorted(bad))}")


def _insert(table, f):
    cols = list(f)
    return db.execute(f"INSERT INTO {table} ({', '.join(cols)}) "
                      f"VALUES ({', '.join('?' * len(cols))})", [f[c] for c in cols])


# ---- saved views ---------------------------------------------------------------------------

def _enc(fields):
    f = dict(fields)
    for k in VIEW_JSON:
        if k in f and f[k] is not None and not isinstance(f[k], str):
            f[k] = json.dumps(f[k])
    return f


def _dec(row):
    if row is None:
        return None
    for k in VIEW_JSON:
        v = row.pop(k, None)
        try:
            row[k[:-5]] = json.loads(v) if v else None
        except ValueError:
            row[k[:-5]] = None
    return row


def create_view(**fields):
    _check(fields, VIEW_FIELDS)
    f = _enc(fields)
    f.setdefault("created_at", time.time())
    f.setdefault("updated_at", f["created_at"])
    return _insert("saved_views", f)


def get_view(vid):
    return _dec(db.one("SELECT * FROM saved_views WHERE id=?", (vid,)))


def list_views(pid, study_uid=None, series_uid=None):
    sql = "SELECT v.* FROM saved_views v JOIN studies s ON s.study_uid = v.study_uid"
    where, args = ["s.profile_id=?"], [pid]
    if study_uid is not None:
        where.append("v.study_uid=?")
        args.append(study_uid)
    if series_uid is not None:
        where.append("v.series_uid=?")
        args.append(series_uid)
    return [_dec(r) for r in db.rows(f"{sql} WHERE {' AND '.join(where)} ORDER BY v.id", args)]


def update_view(vid, **fields):
    _check(fields, VIEW_FIELDS)
    if not fields:
        return
    f = _enc(fields)
    f.setdefault("updated_at", time.time())
    cols = list(f)
    db.execute("UPDATE saved_views SET " + ", ".join(f"{c}=?" for c in cols) + " WHERE id=?",
               (*[f[c] for c in cols], vid))


def delete_view(vid):
    db.execute("DELETE FROM saved_views WHERE id=?", (vid,))


def delete_views_for_study(study_uid):
    with db.conn() as c:
        return c.execute("DELETE FROM saved_views WHERE study_uid=?", (study_uid,)).rowcount


# ---- captures ------------------------------------------------------------------------------

def capture_file(cid):
    """The PNG of capture cid (always derived from the id, never from user input)."""
    return config.DATA_DIR / "captures" / f"{int(cid)}.png"


def create_capture(**fields):
    _check(fields, CAPTURE_FIELDS)
    f = dict(fields)
    f.setdefault("created_at", time.time())
    return _insert("captures", f)


def update_capture(cid, **fields):
    _check(fields, CAPTURE_FIELDS)
    cols = list(fields)
    if cols:
        db.execute("UPDATE captures SET " + ", ".join(f"{c}=?" for c in cols) + " WHERE id=?",
                   (*[fields[c] for c in cols], cid))


def get_capture(cid):
    return db.one("SELECT * FROM captures WHERE id=?", (cid,))


def list_captures(pid, study_uid=None):
    sql = ("SELECT c.* FROM captures c JOIN studies s ON s.study_uid = c.study_uid "
           "WHERE s.profile_id=?")
    args = [pid]
    if study_uid is not None:
        sql += " AND c.study_uid=?"
        args.append(study_uid)
    return db.rows(sql + " ORDER BY c.id", args)


def _unlink(cid):
    try:
        capture_file(cid).unlink()
    except OSError:
        pass


def delete_capture(cid):
    db.execute("DELETE FROM captures WHERE id=?", (cid,))
    _unlink(cid)


def delete_captures_for_study(study_uid):
    """Delete the study's captures and their files; returns how many went."""
    ids = [r["id"] for r in db.rows("SELECT id FROM captures WHERE study_uid=?", (study_uid,))]
    with db.conn() as c:
        n = c.execute("DELETE FROM captures WHERE study_uid=?", (study_uid,)).rowcount
    for cid in ids:
        _unlink(cid)
    return n
