"""SQL for the tags table (one row per scan tag; positions in DICOM LPS mm)."""
import json
import time
from contextlib import nullcontext

from .. import db

STATUSES = ("open", "asked", "answered")
JSON_FIELDS = ("plane_normal", "point_lps", "outline_lps", "pixel_point", "pixel_outline")
FIELDS = {"study_uid", "series_uid", "title", "note", "question", "status", "answer", "color",
          "plane_normal", "point_lps", "outline_lps", "sop_instance_uid", "frame",
          "pixel_point", "pixel_outline", "preset", "wc", "ww", "position",
          "created_at", "updated_at"}


def _check(fields):
    bad = set(fields) - FIELDS
    if bad:
        raise ValueError(f"unknown field(s): {', '.join(sorted(bad))}")
    if "status" in fields and fields["status"] not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    if "title" in fields and not str(fields["title"] or "").strip():
        raise ValueError("a tag needs a title")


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
    return row


def create_tag(**fields):
    """Insert a tag; returns its id, or None (nothing stored) if the study has been deleted.
    Needs a title; status defaults to 'open', position to the
    end of that person's order, created_at/updated_at to now."""
    fields.setdefault("status", "open")
    _check(fields)
    if not str(fields.get("title") or "").strip():
        raise ValueError("a tag needs a title")
    f = _enc(fields)
    now = time.time()
    f.setdefault("created_at", now)
    f.setdefault("updated_at", f["created_at"])
    if f.get("position") is None:
        f["position"] = db.one(
            "SELECT COALESCE(MAX(t.position), -1) + 1 AS p FROM tags t "
            "LEFT JOIN studies s ON s.study_uid = t.study_uid "
            "WHERE s.profile_id IS (SELECT profile_id FROM studies WHERE study_uid=?)",
            (f.get("study_uid"),))["p"]
    cols = list(f)
    return db.insert_for_study("tags", f)


def get_tag(tag_id):
    return _dec(db.one("SELECT * FROM tags WHERE id=?", (tag_id,)))


def list_tags(pid, study_uid=None, status=None):
    where, args = ["s.profile_id=?"], [pid]
    if study_uid is not None:
        where.append("t.study_uid=?"); args.append(study_uid)
    if status is not None:
        where.append("t.status=?"); args.append(status)
    sql = ("SELECT t.* FROM tags t JOIN studies s ON s.study_uid = t.study_uid WHERE "
           + " AND ".join(where))
    return [_dec(r) for r in db.rows(sql + " ORDER BY t.position, t.id", args)]


def tags_for_series(series_uid):
    return [_dec(r) for r in db.rows(
        "SELECT * FROM tags WHERE series_uid=? ORDER BY position, id", (series_uid,))]


def update_tag(tag_id, **fields):
    _check(fields)
    if not fields:
        return
    f = _enc(fields)
    f.setdefault("updated_at", time.time())
    cols = list(f)
    db.execute("UPDATE tags SET " + ", ".join(f"{c}=?" for c in cols) + " WHERE id=?",
               (*[f[c] for c in cols], tag_id))


def delete_tag(tag_id):
    db.execute("DELETE FROM tags WHERE id=?", (tag_id,))


def reorder_tags(pid, ids):
    """Put the given tags in this order. They take over the slots they already hold in that
    person's order, so reordering one study's tags leaves every other tag where it was. Their
    positions are then renumbered 0..n-1 (unknown ids and other people's are ignored)."""
    want = [i for i in dict.fromkeys(int(i) for i in ids)]
    all_ids = [t["id"] for t in list_tags(pid)]
    present = set(all_ids)
    want = [i for i in want if i in present]
    chosen = set(want)
    slots = iter(want)
    new = [next(slots) if tid in chosen else tid for tid in all_ids]
    with db.conn() as c:
        for pos, tid in enumerate(new):
            c.execute("UPDATE tags SET position=? WHERE id=?", (pos, tid))


def delete_tags_for_study(study_uid, c=None):
    """Delete every tag of the study (on the caller's connection if given); returns how many
    went."""
    with (nullcontext(c) if c else db.conn()) as c:
        return c.execute("DELETE FROM tags WHERE study_uid=?", (study_uid,)).rowcount
