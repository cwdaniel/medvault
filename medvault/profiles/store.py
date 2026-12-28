"""Profiles, each one's health info, and the logins that may open them."""
import time
from contextlib import contextmanager

from fastapi import HTTPException

from .. import db
from . import access, guard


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


def rename(pid, name):
    """False if they have been deleted."""
    with db.conn() as c:
        return c.execute("UPDATE profiles SET name=? WHERE id=?", (name, pid)).rowcount > 0


def get_info(pid):
    info = {k: "" for k in db.PROFILE_KEYS}
    info.update({r["key"]: r["value"] or "" for r in
                 db.rows("SELECT key, value FROM profile_info WHERE profile_id=?", (pid,))})
    return info


def set_info(pid, values):
    """False (nothing stored) if they have been deleted."""
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")     # so a delete can't slip in between the check and the rows
        if not db.profile_exists(pid, c):
            return False
        _write_info(c, pid, values)
    return True


def somebody_else(pid, name, birth):
    """Records say who they are about. The question to ask before they go to this person, or None if it is them."""
    born = get_info(pid)["dob"]
    person = (get_profile(pid) or {}).get("name") or ""
    same = birth == born if born and birth else any(w in name.lower().replace(",", " ").split() for w in person.lower().split())
    if same or not name:
        return None
    return (f"These records are about {name}{f', born {birth}' if birth else ''}. "
            f"Add them to the records of {person or 'this person'}?")


def fill_in_birth_date(pid, dob):
    """Unless they have one. One statement, so nothing typed in at this moment is lost."""
    db.execute("INSERT INTO profile_info(profile_id, key, value) SELECT id, 'dob', ? FROM profiles WHERE id=? "
               "ON CONFLICT(profile_id, key) DO UPDATE SET value=excluded.value "
               "WHERE TRIM(COALESCE(profile_info.value, ''))=''", (dob, pid))


# ---- who may open them ---------------------------------------------------------------------------

def open_to(v):
    """Everybody this viewer may open, as the page lists them."""
    out = []
    with db.conn() as c:
        for p in c.execute(
                "SELECT p.id, p.name, p.reassigned_at, l.username AS creator, i.value AS dob FROM profiles p "
                "LEFT JOIN logins l ON l.id = p.creator_login_id "
                "LEFT JOIN profile_info i ON i.profile_id = p.id AND i.key='dob' ORDER BY p.id").fetchall():
            if access.can_open(v, p["id"], c):
                mine = access.is_creator(v, p["id"], c)
                out.append({"id": p["id"], "name": p["name"], "dob": p["dob"] or "", "mine": mine,
                            "shared_by": None if mine else p["creator"], "reassigned_at": p["reassigned_at"]})
    return out


def tidy(username):
    """How usernames are stored and compared: Keycloak keeps them in lower case."""
    return str(username or "").strip().lower()


def username_of(v):
    return (db.one("SELECT username FROM logins WHERE id=?", (v.login_id,)) or {}).get("username")


@contextmanager
def _by_creator(v, pid):
    """A change only the creator may make, on one connection and in one transaction."""
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        guard.creator_only(v, pid, c)
        yield c


def _share(c, pid, share_id):
    """The share, if it is one of this person's."""
    return guard.found(c.execute("SELECT * FROM profile_shares WHERE id=? AND profile_id=?",
                                 (share_id, pid)).fetchone())


def list_shares(v, pid):
    """A share in effect goes by what its login is called now."""
    with db.conn() as c:
        guard.creator_only(v, pid, c)
        return [{"id": s["id"], "username": s["now"] or s["username"], "waiting": s["login_id"] is None}
                for s in c.execute("SELECT s.*, l.username AS now FROM profile_shares s LEFT JOIN logins l "
                                   "ON l.id = s.login_id WHERE s.profile_id=? ORDER BY s.id", (pid,))]


def add_share(v, pid, username):
    """Share them with whoever has this username. A login that has been here before may open them at
    once, and the share is that login's from then on, whatever it is called later. Otherwise it waits
    for that username's first sign_in."""
    username = tidy(username)
    with _by_creator(v, pid) as c:
        if not username:
            raise HTTPException(400, "Type a username")
        if len(username) > 255:
            raise HTTPException(400, "That username is too long")
        # two of the same name: one of them has a new name by now, and hasn't been back since
        logins = c.execute("SELECT id, username FROM logins ORDER BY last_seen DESC, id DESC")
        login = next((r["id"] for r in logins if tidy(r["username"]) == username), None)
        if login is not None and login == v.login_id:
            raise HTTPException(400, "That's your own username")
        for s in c.execute("SELECT login_id, username FROM profile_shares WHERE profile_id=?", (pid,)):
            same = tidy(s["username"]) == username if s["login_id"] is None else s["login_id"] == login
            if same:
                raise HTTPException(400, "This person is already shared with that username")
        sid = c.execute("INSERT INTO profile_shares (profile_id, login_id, username, created_at) "
                        "VALUES (?,?,?,?)", (pid, login, username, time.time())).lastrowid
    return {"id": sid, "waiting": login is None}


def remove_share(v, pid, share_id):
    with _by_creator(v, pid) as c:
        c.execute("DELETE FROM profile_shares WHERE id=?", (_share(c, pid, share_id)["id"],))


def hand_over(v, pid, share_id):
    """The login with this share becomes the creator, and the one who was gets a share instead."""
    with _by_creator(v, pid) as c:
        if type(share_id) is not int:
            raise HTTPException(400, "Choose who to hand over to")
        share = _share(c, pid, share_id)
        if share["login_id"] is None:
            raise HTTPException(400, "They have to sign in to MedVault first")
        c.execute("DELETE FROM profile_shares WHERE id=?", (share["id"],))
        c.execute("INSERT INTO profile_shares (profile_id, login_id, username, created_at) "
                  "SELECT ?, id, username, ? FROM logins WHERE id=?", (pid, time.time(), v.login_id))
        c.execute("UPDATE profiles SET creator_login_id=? WHERE id=?", (share["login_id"], pid))


def leave(v, pid):
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if access.is_creator(v, pid, c):
            raise HTTPException(400, "Hand this profile over to someone else first")
        if not c.execute("DELETE FROM profile_shares WHERE profile_id=? AND login_id=?",
                         (pid, v.login_id)).rowcount:
            raise guard.NotFound()


def sign_in(sub, username):
    """Somebody has signed in: `sub` is who they are for good, `username` what they are called now.
    Returns the number of their login, which is made the first time.

    The first login of all runs the server, and gets every profile that is nobody's (from before
    there were logins). Shares that were waiting for this username take effect."""
    username, now = tidy(username), time.time()
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")     # of two first sign-ins at once, one is second
        row = c.execute("SELECT id, is_owner FROM logins WHERE sub=?", (sub,)).fetchone()
        if row:
            login, owner = row
            c.execute("UPDATE logins SET username=?, last_seen=? WHERE id=?", (username, now, login))
        else:
            owner = not c.execute("SELECT 1 FROM logins").fetchone()
            login = c.execute("INSERT INTO logins (sub, username, first_seen, last_seen, is_owner) "
                              "VALUES (?,?,?,?,?)", (sub, username, now, now, int(owner))).lastrowid
        if owner:
            c.execute("UPDATE profiles SET creator_login_id=? WHERE creator_login_id IS NULL", (login,))
        if username:
            _start_waiting_shares(c, login, username)
    return login


def _start_waiting_shares(c, login, username):
    for s in c.execute("SELECT * FROM profile_shares WHERE login_id IS NULL").fetchall():
        if tidy(s["username"]) != username:
            continue
        if access.can_open(access.Viewer(login), s["profile_id"], c):    # theirs, or shared with them already
            c.execute("DELETE FROM profile_shares WHERE id=?", (s["id"],))
        else:
            c.execute("UPDATE profile_shares SET login_id=? WHERE id=?", (login, s["id"]))
