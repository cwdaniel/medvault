"""Connecting a person to their MyChart.

  GET    /api/mychart                   the connections, and whether this server is registered with Epic
  GET    /api/mychart/hospitals?q=      by name
  POST   /api/mychart/connect           {hospital, zone}: the address of the hospital's sign-in page
  GET    /mychart/callback              where the hospital sends the browser; it goes on to the dashboard
  POST   /api/mychart/finish            {state, code}: what came back with it
  POST   /api/mychart/{link_id}/fetch   look for something new; also the yes to "these are X's records"
  DELETE /api/mychart/{link_id}?records=true    forget it; and what came from it"""
import logging
import secrets
from urllib.parse import urlencode

import requests
from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import RedirectResponse

from .. import config, db
from ..profiles.guard import current_profile, found
from . import epic, sync

log = logging.getLogger("medvault.mychart")
router = APIRouter()


def _ask(what):
    """What the hospital's server says, or why not."""
    try:
        return what()
    except epic.Refused as e:
        raise HTTPException(502, str(e)) from e
    except requests.RequestException as e:
        log.warning("a hospital isn't answering: %s", type(e).__name__)
        raise HTTPException(502, "The hospital's server isn't answering. Try again in a moment.") from e


@router.get("/api/mychart")
def connections(pid: int = Depends(current_profile)):
    return {"ready": epic.ready(), "paste": not epic.can_return(), "return_url": epic.return_url(), "links": sync.listed(pid)}


@router.get("/api/mychart/hospitals")
def hospitals(q: str = ""):
    words = q.lower().split()
    hits = [h for h in _ask(epic.hospitals) if all(w in h["name"].lower() for w in words)]
    return {"hospitals": [{"id": h["id"], "name": h["name"]} for h in hits[:40]], "more": max(0, len(hits) - 40)}


@router.post("/api/mychart/connect")
def connect(body: dict = Body(...), pid: int = Depends(current_profile)):
    hospital = next((h for h in _ask(epic.hospitals) if h["id"] == body.get("hospital")), None)
    if not hospital:
        raise HTTPException(400, "Pick a hospital from the list")
    state, verifier, zone = secrets.token_urlsafe(24), secrets.token_urlsafe(48), body.get("zone")
    url, token_url = _ask(lambda: epic.sign_in(hospital["base"], state, verifier))
    found(sync.begin(pid, hospital, zone[:60] if isinstance(zone, str) else "", state, verifier, token_url))
    return {"url": url}


@router.get("/mychart/callback")
def callback(code: str = "", state: str = "", error: str = ""):
    """After the #, so that it doesn't end up in any server's log."""
    return RedirectResponse(f"{config.PUBLIC_URL}/#mychart?{urlencode({'code': code, 'state': state, 'error': error})}", 303)


@router.post("/api/mychart/finish")
def finish(body: dict = Body(...)):
    state, code = body.get("state"), body.get("code")
    if not isinstance(state, str) or not isinstance(code, str) or not code:
        raise HTTPException(400, "That isn't the address the hospital's page ended at")
    link, question = _ask(lambda: sync.finish(state, code))
    return {"person": link["profile_id"], "hospital": link["hospital"], "question": question}


@router.post("/api/mychart/{link_id}/fetch")
def fetch(link_id: int):
    link = found(db.one("SELECT status FROM mychart_links WHERE id=?", (link_id,)))
    if link["status"] == "asking":
        sync.confirm(link_id)
    elif link["status"] in ("done", "error"):
        sync.enqueue(link_id)
    else:
        raise HTTPException(409, "It's fetching already" if link["status"] == "fetching" else "Connect again first")
    return {"ok": True}


@router.delete("/api/mychart/{link_id}")
def remove(link_id: int, records: bool = False):
    sync.remove(link_id, records)
    return {"ok": True}
