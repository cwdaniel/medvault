"""SQL for the measurements table (positions in DICOM LPS mm, or pixels on geometry-less images)."""
import json
import time

from .. import config, db

JSON_FIELDS = ("points_lps", "plane_normal", "pixel_points", "values_json", "precision_json")
FIELDS = {"study_uid", "series_uid", "kind", "label", "color", "points_lps", "plane_normal",
          "sop_instance_uid", "frame", "pixel_points", "values_json", "precision_json", "note",
          "source_measurement_id", "approximate", "position", "created_at", "updated_at"}


def _check(fields):
    bad = set(fields) - FIELDS
    if bad:
        raise ValueError(f"unknown field(s): {', '.join(sorted(bad))}")


def _enc(fields):
    f = dict(fields)
    for k in JSON_FIELDS:
        if k in f and f[k] is not None and not isinstance(f[k], str):
            f[k] = json.dumps(f[k])
    return f


def _dec(row):
    if row is None:
        return None
    for k in JSON_FIELDS:
        v = row.get(k)
        try:
            row[k] = json.loads(v) if v else None
        except ValueError:
            row[k] = None
    row["values"], row["precision"] = row.pop("values_json"), row.pop("precision_json")
    return row


def create(**fields):
    """Insert a measurement; returns its id, or None (nothing stored) if the study has been
    deleted. position defaults to the end of that person's order."""
    _check(fields)
    f = _enc(fields)
    now = time.time()
    f.setdefault("created_at", now)
    f.setdefault("updated_at", f["created_at"])
    if f.get("position") is None:
        f["position"] = db.one(
            "SELECT COALESCE(MAX(m.position), -1) + 1 AS p FROM measurements m "
            "LEFT JOIN studies s ON s.study_uid = m.study_uid "
            "WHERE s.profile_id IS (SELECT profile_id FROM studies WHERE study_uid=?)",
            (f.get("study_uid"),))["p"]
    cols = list(f)
    with db.conn() as c:   # one statement, so a delete can't slip in between check and insert
        cur = c.execute(
            f"INSERT INTO measurements ({', '.join(cols)}) SELECT {', '.join('?' * len(cols))} "
            "WHERE EXISTS (SELECT 1 FROM studies WHERE study_uid=?)",
            [*[f[c] for c in cols], f.get("study_uid")])
        return cur.lastrowid if cur.rowcount else None


def get(mid):
    return _dec(db.one("SELECT * FROM measurements WHERE id=?", (mid,)))


def list_for_profile(pid):
    return [_dec(r) for r in db.rows(
        "SELECT m.* FROM measurements m JOIN studies s ON s.study_uid = m.study_uid "
        "WHERE s.profile_id=? ORDER BY m.position, m.id", (pid,))]


def list_for_study(study_uid):
    return [_dec(r) for r in db.rows(
        "SELECT * FROM measurements WHERE study_uid=? ORDER BY position, id", (study_uid,))]


def list_for_series(series_uid):
    return [_dec(r) for r in db.rows(
        "SELECT * FROM measurements WHERE series_uid=? ORDER BY position, id", (series_uid,))]


def update(mid, **fields):
    _check(fields)
    if not fields:
        return
    f = _enc(fields)
    f.setdefault("updated_at", time.time())
    cols = list(f)
    db.execute("UPDATE measurements SET " + ", ".join(f"{c}=?" for c in cols) + " WHERE id=?",
               (*[f[c] for c in cols], mid))


def count(pid):
    return db.one("SELECT COUNT(*) AS n FROM measurements m JOIN studies s "
                  "ON s.study_uid = m.study_uid WHERE s.profile_id=?", (pid,))["n"]


def mask_path(mid):
    """Where a grown volume's mask is kept (compact, regenerable from the seed + tolerance)."""
    return config.DATA_DIR / "measure_masks" / f"{int(mid)}.npz"


def drop_mask(mid):
    try:
        mask_path(mid).unlink()
    except OSError:
        pass


def _repoint_children(c, mid):
    """Children of a deleted row now come from its source, so A -> B -> C stays one chain when B
    goes (their stored approximate flag is unchanged)."""
    row = c.execute("SELECT source_measurement_id FROM measurements WHERE id=?",
                    (mid,)).fetchone()
    src = row[0] if row else None
    c.execute("UPDATE measurements SET source_measurement_id=? WHERE source_measurement_id=?",
              (src, mid))


def delete(mid):
    with db.conn() as c:
        _repoint_children(c, mid)
        c.execute("DELETE FROM measurements WHERE id=?", (mid,))
    drop_mask(mid)


def children(mid):
    """Ids of the measurements re-measured from this one ("same spot on another date")."""
    return [r["id"] for r in db.rows(
        "SELECT id FROM measurements WHERE source_measurement_id=? ORDER BY id", (mid,))]


def delete_for_study(study_uid):
    """Delete every measurement of the study (and grown masks); returns how many went."""
    ids = [r["id"] for r in db.rows("SELECT id FROM measurements WHERE study_uid=?",
                                    (study_uid,))]
    with db.conn() as c:
        for mid in ids:  # one at a time: each reads its (possibly re-pointed) source fresh
            _repoint_children(c, mid)
            c.execute("DELETE FROM measurements WHERE id=?", (mid,))
        n = len(ids)
    for mid in ids:
        drop_mask(mid)
    return n
