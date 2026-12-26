"""Profiles and each one's health info."""
import time

from .. import db


def insert_profile(c, name, creator_login_id):
    """On the caller's connection, so the database upgrade can do it inside its transaction."""
    return c.execute("INSERT INTO profiles (name, creator_login_id, created_at) VALUES (?,?,?)",
                     (name, creator_login_id, time.time())).lastrowid


def _write_info(c, pid, values):
    for k in db.PROFILE_KEYS:
        if k in values:
            c.execute("INSERT INTO profile_info(profile_id, key, value) VALUES (?, ?, ?) "
                      "ON CONFLICT(profile_id, key) DO UPDATE SET value=excluded.value",
                      (pid, k, str(values[k] or "").strip()))


def create_profile(name, creator_login_id, info=None):
    with db.conn() as c:
        pid = insert_profile(c, name, creator_login_id)
        _write_info(c, pid, info or {})
    return pid


def get_profile(pid):
    return db.one("SELECT * FROM profiles WHERE id=?", (pid,))


def get_info(pid):
    info = {k: "" for k in db.PROFILE_KEYS}
    info.update({r["key"]: r["value"] or "" for r in
                 db.rows("SELECT key, value FROM profile_info WHERE profile_id=?", (pid,))})
    return info


def set_info(pid, values):
    with db.conn() as c:
        _write_info(c, pid, values)
