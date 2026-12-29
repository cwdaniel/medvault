"""Whose record is this, and may this login use it? Everything that asks goes through here.

The functions take the caller's database connection where there is one: the check in front of every
endpoint (guard.py) does all its asking on a single one."""
from dataclasses import dataclass

from .. import db


@dataclass(frozen=True)
class Viewer:
    """Who is asking: a login, or with login off whoever is at this PC."""
    login_id: int | None
    everyone: bool = False        # only with login off


_BY_STUDY = "SELECT st.profile_id FROM {} r JOIN studies st ON st.study_uid = r.study_uid WHERE r.{}=?"
_PROFILE_OF = {
    "study": "SELECT profile_id FROM studies WHERE study_uid=?",
    "series": _BY_STUDY.format("series", "series_uid"),
    "tag": _BY_STUDY.format("tags", "id"),
    "measurement": _BY_STUDY.format("measurements", "id"),
    "view": _BY_STUDY.format("saved_views", "id"),
    "capture": _BY_STUDY.format("captures", "id"),
    "report": "SELECT profile_id FROM reports WHERE id=?",
    "report_item": "SELECT r.profile_id FROM report_items i JOIN reports r ON r.id = i.report_id WHERE i.id=?",
    "compare_set": "SELECT profile_id FROM compare_sets WHERE id=?",
    "chat": "SELECT profile_id FROM chats WHERE id=?",
    "visit": "SELECT profile_id FROM visits WHERE id=?",
    "pain": "SELECT profile_id FROM pains WHERE id=?",
    "record": "SELECT profile_id FROM records WHERE id=?",
    "record_file": "SELECT profile_id FROM record_files WHERE id=?",
    "mychart_link": "SELECT profile_id FROM mychart_links WHERE id=?",
    "mychart_state": "SELECT profile_id FROM mychart_links WHERE state=?",
    "job": "SELECT profile_id FROM jobs WHERE id=?",
    "upload": "SELECT profile_id FROM upload_batches WHERE id=?",
    "share": "SELECT profile_id FROM profile_shares WHERE id=?",
    "profile": "SELECT id FROM profiles WHERE id=?",
}
_TEXT = ("study", "series", "upload", "mychart_state")     # the rest are numbered


def readings(kind, value):
    """Every id that int(), str(), strip() or the database itself could make of `value`: "7", " 7 ",
    7.0 and "7.0" are all record 7, true is 1, and the number 1.2 finds the study "1.2". Empty when
    it can't be an id of that kind at all."""
    if not isinstance(value, (str, int, float)):
        return []
    if kind in _TEXT:
        ids = (value, str(value), str(value).strip())
        return [i for i in ids if str(i).strip()]
    ids = []
    for number in (int, lambda v: int(float(v))):
        try:
            ids.append(number(value))
        except (ValueError, OverflowError):
            pass
    return ids


def profile_of(kind: str, value, c=None) -> int | None:
    """The person a record belongs to. None if there is no such record, if nobody can be told to own
    it, or if `value` can be read as records of different people."""
    found = set()
    with db.using(c) as c:
        for i in readings(kind, value):
            try:
                row = c.execute(_PROFILE_OF[kind], (i,)).fetchone()
            except (OverflowError, UnicodeEncodeError):
                continue      # not something the database can hold
            if row:
                found.add(row[0])
    return found.pop() if len(found) == 1 else None


def can_open(v: Viewer, pid: int, c=None) -> bool:
    """The person exists, and this login added them or has them shared with it."""
    with db.using(c) as c:
        return bool(c.execute(
            "SELECT 1 FROM profiles p WHERE p.id=? AND (? OR p.creator_login_id=? OR EXISTS "
            "(SELECT 1 FROM profile_shares s WHERE s.profile_id = p.id AND s.login_id=?))",
            (pid, v.everyone, v.login_id, v.login_id)).fetchone())


def is_creator(v: Viewer, pid: int, c=None) -> bool:
    """May share, hand over and delete them. With login off that is whoever is at this PC."""
    with db.using(c) as c:
        return bool(c.execute("SELECT 1 FROM profiles WHERE id=? AND (? OR creator_login_id=?)",
                              (pid, v.everyone, v.login_id)).fetchone())


def is_server_owner(v: Viewer, c=None) -> bool:
    with db.using(c) as c:
        return v.everyone or bool(c.execute("SELECT 1 FROM logins WHERE id=? AND is_owner=1",
                                            (v.login_id,)).fetchone())
