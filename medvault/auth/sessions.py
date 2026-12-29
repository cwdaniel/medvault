"""Who is signed in. The browser holds a random value in a cookie; the database holds its
fingerprint, so a copy of the database can't be used to sign in. The value is never logged."""
import hashlib
import secrets
import sqlite3
import time

from .. import config, db

COOKIE = "mv_session"
NOTE_USE_S = 60      # when a session was last used is written at most this often


def _hash(cookie):
    return hashlib.sha256(cookie.encode("utf-8", "surrogatepass")).hexdigest()


def create(login_id: int, refresh_token="", id_token="") -> str:
    """Sign a login in. Returns the cookie's value: this is the only time it is known here."""
    cookie = secrets.token_urlsafe(32)
    now = time.time()
    db.execute("INSERT INTO sessions (id_hash, login_id, created_at, last_used_at, checked_at, "
               "refresh_token, id_token) VALUES (?,?,?,?,?,?,?)",
               (_hash(cookie), login_id, now, now, now, refresh_token, id_token))
    return cookie


def find(cookie: str | None, *, background: bool, c=None) -> dict | None:
    """The session of this cookie, or None when it is unknown or has run out (then it is deleted).
    background: the page asked by itself, which doesn't count as somebody using it."""
    if not cookie:
        return None
    with db.using(c) as c:
        row = c.execute("SELECT * FROM sessions WHERE id_hash=?", (_hash(cookie),)).fetchone()
        if not row:
            return None
        now = time.time()
        if (now - row["last_used_at"] > config.SESSION_IDLE_MIN * 60
                or now - row["created_at"] > config.SESSION_MAX_HOURS * 3600):
            _write_soon(c, "DELETE FROM sessions WHERE id_hash=?", (row["id_hash"],))
            return None
        if not background and now - row["last_used_at"] >= NOTE_USE_S:
            _write_soon(c, "UPDATE sessions SET last_used_at=? WHERE id_hash=?", (now, row["id_hash"]))
        return dict(row)


def _write_soon(c, sql, args):
    """Write now, unless somebody else is storing something big: then the next request does it. A
    page full of pictures shouldn't wait for either."""
    c.execute("PRAGMA busy_timeout=500")
    try:
        c.execute(sql, args)
        c.commit()
    except sqlite3.OperationalError:
        c.rollback()
    finally:
        c.execute(f"PRAGMA busy_timeout={db.WAIT_S * 1000}")


def end(cookie: str) -> None:
    db.execute("DELETE FROM sessions WHERE id_hash=?", (_hash(cookie),))
