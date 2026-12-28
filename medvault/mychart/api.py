"""Connecting a person to their MyChart.

  GET    /api/mychart                   the connections, and whether this server is registered with Epic
  GET    /api/mychart/setup             registering MedVault with Epic: the IDs, and whether Epic knows them yet
  PUT    /api/mychart/setup             {sandbox} or {production}: the ID Epic gave
  GET    /api/mychart/hospitals?q=      by name
  POST   /api/mychart/connect           {hospital, zone}: the address of the hospital's sign-in page, or {waiting: true} if it doesn't
                                        know MedVault yet: then it is watched, and turns "ready" in the connections
  GET    /mychart/callback              where the hospital sends the browser; it goes on to the dashboard
  POST   /api/mychart/finish            {state, code}: what came back with it
  POST   /api/mychart/{link_id}/fetch   look for something new; also the yes to "these are X's records"
  GET    /api/mychart/{link_id}/fhir/{path}      anything the hospital shares, straight from its server (README: Build on it)
  DELETE /api/mychart/{link_id}?records=true    forget it; and what came from it"""
import logging
import random
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import requests
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from .. import config, db
from ..profiles import access
from ..profiles.guard import Viewer, current_profile, found, viewer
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
    return {"ready": bool(epic.own_id("production")), "trying": bool(epic.own_id("sandbox")),
            "paste": not epic.can_return(), "return_url": epic.return_url(), "links": sync.listed(pid)}


# ---- registering with Epic, once for this server --------------------------------------------------

def _server_owner(v: Viewer = Depends(viewer)):
    if not access.is_server_owner(v):
        raise HTTPException(403, "Only whoever runs this server can register it with Epic")


@router.get("/api/mychart/setup", dependencies=[Depends(_server_owner)])
def setup():
    """The IDs, and what the hospitals' servers say about them: Epic takes hours to a day or two to tell them all."""
    out = {which: {"id": epic.own_id(which), "fixed": bool(epic.from_settings(which)), "known": None}
           for which in ("sandbox", "production")}
    if out["sandbox"]["id"]:
        out["sandbox"]["known"] = epic.knows(epic.SANDBOX["base"])
    if out["production"]["id"]:
        real = [h["base"] for h in _ask(epic.hospitals) if h["id"] != "sandbox"]
        with ThreadPoolExecutor(5) as pool:
            said = [x for x in pool.map(epic.knows, random.sample(real, min(5, len(real)))) if x != "unsure"]
        out["production"].update(asked=len(said), yes=said.count("yes"),
                                 known=next((x for x in ("address", "yes", "no") if x in said), "unsure"))
    return out


@router.put("/api/mychart/setup", dependencies=[Depends(_server_owner)])
def save_setup(body: dict = Body(...)):
    for which in ("sandbox", "production"):
        if which not in body:
            continue
        value = body[which].strip().lower() if isinstance(body[which], str) else None
        if value is None or (value and not re.fullmatch("[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", value)):
            raise HTTPException(400, "That isn't an ID from Epic. It looks like d45049c3-3441-40ef-ab4d-b9cd86a17225.")
        if epic.from_settings(which):
            raise HTTPException(400, "This ID is set in MedVault's settings file (.env or config.env). Change it there.")
        if value and value == epic.own_id("production" if which == "sandbox" else "sandbox"):
            raise HTTPException(400, "That's the other ID. Epic shows two: one for the sandbox and one for production.")
        if which == "production" and value != epic.own_id(which):
            sync.start_over()
        epic.keep_id(which, value)
    return {"ok": True}


# ---- connecting ----------------------------------------------------------------------------------

@router.get("/api/mychart/hospitals")
def hospitals(q: str = ""):
    words = q.lower().split()
    hits = [h for h in _ask(epic.hospitals) if all(w in h["name"].lower() for w in words)]
    return {"hospitals": [{"id": h["id"], "name": h["name"]} for h in hits[:40]], "more": max(0, len(hits) - 40)}


@router.post("/api/mychart/connect")
def connect(body: dict = Body(...), pid: int = Depends(current_profile)):
    hospital = next((h for h in _ask(epic.hospitals) if body.get("hospital") in (h["id"], h["base"])), None)
    if not hospital:
        raise HTTPException(400, "Pick a hospital from the list")
    known = epic.knows(hospital["base"])        # better said here than by an error on the hospital's page
    if known == "no":
        found(sync.wait_for(pid, hospital))
        return {"waiting": True}
    if known == "address":
        raise HTTPException(409, f"Epic has another return address for this MedVault. It has to be exactly {epic.return_url()}")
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
    elif link["status"] == "waiting":
        sync.look_for(link_id)
    else:
        raise HTTPException(409, "It's fetching already" if link["status"] == "fetching" else "Connect again first")
    return {"ok": True}


DIRECTORY = {"Practitioner", "PractitionerRole", "Location", "Organization", "Medication"}      # of the hospital, not of a patient


@router.get("/api/mychart/{link_id}/fhir/{path:path}")
def live(link_id: int, path: str, request: Request):
    """What the hospital answers right now, for whatever people build themselves: "Goal" is a list of all of this
    person's, "Practitioner/abc" is one thing, "Patient" is the person. It only reads, and only at this hospital."""
    asked = re.fullmatch(r"([A-Za-z]+)(/[A-Za-z0-9][A-Za-z0-9.-]*)?", path)
    if not asked:
        raise HTTPException(400, "Ask for something like Goal, Observation?category=laboratory or Practitioner/{id}")
    link = found(db.one("SELECT * FROM mychart_links WHERE id=?", (link_id,)))
    if not link["patient"] or link["status"] == "asking":
        raise HTTPException(409, "Connect this hospital first")
    server, kind = epic.Server(link), asked[1]
    if kind == "Binary" and asked[2]:
        return Response(_ask(lambda: server.document(path)), media_type="application/octet-stream", headers={"Content-Disposition": "attachment"})
    if asked[2] or kind == "Patient":
        return _ask(lambda: server.read(path if asked[2] else f"Patient/{server.patient}"))
    ask = {k: v for k, v in request.query_params.items() if k not in ("self", "kind")}
    return _ask(lambda: server.search(kind, **({"patient": None} if kind in DIRECTORY else {}), **ask))


@router.delete("/api/mychart/{link_id}")
def remove(link_id: int, records: bool = False):
    sync.remove(link_id, records)
    return {"ok": True}
