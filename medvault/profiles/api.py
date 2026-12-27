"""FastAPI router for /api/me and /api/profiles: the people somebody can open, and adding, renaming,
sharing, handing over and deleting them. Who may do what is decided in store.py and guard.py."""
import re
from datetime import date

from fastapi import APIRouter, Body, Depends, HTTPException

from .. import config
from . import access, move, store
from .access import Viewer
from .guard import NotFound, creator_only, viewer

MAX_NAME = 80


def _only_with_login():
    """Without login there is nobody to share with."""
    if not config.LOGIN:
        raise NotFound()


router = APIRouter(prefix="/api")
sharing = APIRouter(prefix="/api/profiles/{pid}", dependencies=[Depends(_only_with_login)])


@router.get("/me")
def me(v: Viewer = Depends(viewer)):
    return {"login": config.LOGIN, "username": store.username_of(v), "server_owner": access.is_server_owner(v),
            "profiles": store.open_to(v)}


def _text(value):
    """What was typed, without the spaces around it, and without half characters, which can't be
    stored (no browser sends them)."""
    return value.encode("utf-8", "ignore").decode().strip() if isinstance(value, str) else ""


def _name(body):
    name = _text(body.get("name"))
    if not name:
        raise HTTPException(400, "Type a name")
    if len(name) > MAX_NAME:
        raise HTTPException(400, f"That name is too long ({MAX_NAME} characters at most)")
    return name


def _dob(body):
    """"1954-03-02", as the page's date field sends it, or nothing."""
    dob = body.get("dob")
    if dob in (None, ""):
        return ""
    try:
        if re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", dob):
            return date.fromisoformat(dob).isoformat()
    except (TypeError, ValueError):
        pass
    raise HTTPException(400, "That isn't a date of birth")


def _sex(body):
    """One line of text, in the person's own words, or nothing."""
    sex = body.get("sex")
    if sex is not None and not isinstance(sex, str) or len(_text(sex).splitlines()) > 1:
        raise HTTPException(400, "Sex has to be a short text, such as male or female")
    return _text(sex)


@router.post("/profiles")
def add(body: dict = Body(...), v: Viewer = Depends(viewer)):
    return {"id": store.create_profile(_name(body), v.login_id, {"dob": _dob(body), "sex": _sex(body)})}


@router.put("/profiles/{pid}")
def rename(pid: int, body: dict = Body(...)):
    if not store.rename(pid, _name(body)):
        raise NotFound()
    return {"ok": True}


@router.delete("/profiles/{pid}")
def delete(pid: int, body: dict = Body(default={}), v: Viewer = Depends(viewer)):
    def check(c):
        creator_only(v, pid, c)
        name, typed = c.execute("SELECT name FROM profiles WHERE id=?", (pid,)).fetchone()[0], body.get("name")
        if not typed or typed != name:
            raise HTTPException(400, "Type the name exactly as it is shown to delete this person")
    move.delete_profile(pid, check)
    return {"ok": True}


@sharing.get("/shares")
def shares(pid: int, v: Viewer = Depends(viewer)):
    return store.list_shares(v, pid)


@sharing.post("/shares")
def share(pid: int, body: dict = Body(...), v: Viewer = Depends(viewer)):
    return store.add_share(v, pid, _text(body.get("username")))


@sharing.delete("/shares/{share_id}")
def unshare(pid: int, share_id: int, v: Viewer = Depends(viewer)):
    store.remove_share(v, pid, share_id)
    return {"ok": True}


@sharing.post("/hand-over")
def hand_over(pid: int, body: dict = Body(...), v: Viewer = Depends(viewer)):
    store.hand_over(v, pid, body.get("share_id"))
    return {"ok": True}


@sharing.post("/leave")
def leave(pid: int, v: Viewer = Depends(viewer)):
    store.leave(v, pid)
    return {"ok": True}
