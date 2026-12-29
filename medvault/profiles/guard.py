"""The one check in front of every endpoint: who is asking, from where, and about whose records.

It looks at every id in a request (address, query, body) before the endpoint does. An id of somebody
else's and one that doesn't exist get the same answer, so the difference tells nobody anything.
A new endpoint is behind it without doing anything; the sets below are the exceptions."""
import re

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .. import config, db
from ..auth import home, sessions
from . import access
from .access import Viewer

# Anybody may ask these, signed in or not.
PUBLIC_ROUTES = {("GET", "/"), ("GET", "/api/health"), ("GET", "/login"), ("POST", "/login"), ("GET", "/auth/medvault/callback"),
                 ("GET", "/mychart/callback"),      # only sends the browser on; /api/mychart/finish does the rest
                 ("GET", "/auth/{path:path}"), ("POST", "/auth/{path:path}")}
# These need a login but no profile, and nothing in the request is checked: they say nothing about any
# person, or (/api/me) only about those the login may open. /api/folders shows folders on the server, and
# only to its owner (app.py).
SIGNED_IN_ONLY = {("GET", "/api/status"), ("GET", "/api/assistant/status"),
                  ("GET", "/api/uploads/rules"), ("GET", "/api/folders"),
                  ("GET", "/api/me"), ("POST", "/api/profiles"),
                  ("POST", "/api/sign-out")}
# These may name records of several people at once; each of those people is still checked.
MULTI_PROFILE = {("POST", "/api/imports/{job_id}/answer"), ("POST", "/api/studies/{uid}/move")}
# The body is a file, which goes to disk piece by piece and is never read here.
FILE_BODIES = {("PUT", "/api/uploads/{bid}/files"), ("POST", "/api/captures"), ("POST", "/api/records/files")}

# What the names in a request stand for (kinds of access.profile_of). In the address, where "uid" is a
# study under /api/studies/ and a series everywhere else:
PATH = {"conv_id": "chat", "set_id": "compare_set", "rid": "report", "iid": "report_item",
        "mid": "measurement", "tag_id": "tag", "vid": "view", "cid": "capture", "bid": "upload",
        "job_id": "job", "visit_id": "visit", "pain_id": "pain", "record_id": "record", "file_id": "record_file",
        "link_id": "mychart_link", "pid": "profile", "share_id": "share"}
# In the query, at the top of a JSON body, and in the body's "context" (what is on screen):
FIELDS = {"study_uid": "study", "series_uid": "series", "series": "series", "earlier": "series",
          "reference_series_uid": "series", "target_series_uid": "series", "series_uids": "series",
          "earlier_series_uids": "series", "set_id": "compare_set", "tag_id": "tag",
          "measurement_id": "measurement", "view_id": "view", "capture_id": "capture",
          "conv_id": "chat", "item_ids": "report_item", "share_id": "share"}
# Names that mean something at one address only.
ROUTE_FIELDS = {"/api/tags/order": {"ids": "tag"}, "/api/imports/{job_id}/answer": {"answers": "profile"},
                "/api/studies/{uid}/move": {"profile_id": "profile"}, "/api/mychart/finish": {"state": "mychart_state"},
                "/api/records/questions": {"record_ids": "record"},
                "/api/records/news/seen": {"record_ids": "record"}, "/api/records/journey/asks": {"record": "record"}}

# 18 digits is the most that still fits in the database's integers
_ID = re.compile(r"[0-9]{1,18}")


class NotFound(HTTPException):
    def __init__(self):
        super().__init__(404, "Not found")


def not_found(*_):
    """The one answer for "it doesn't exist" and "it isn't yours" (also the app's handler for
    NotFound)."""
    return JSONResponse({"detail": "Not found", "error": "Not found"}, 404)


def found(x):
    """x, or the same answer if it is None: what this was about has been deleted since the check."""
    if x is None:
        raise NotFound()
    return x


async def check(request: Request) -> None:
    """Runs before every endpoint; raises unless the request may go on."""
    route = (request.method, request.scope["route"].path)
    if route in PUBLIC_ROUTES:
        return
    if not config.LOGIN:
        if home.on():
            home.check(request)
        else:
            _refuse_other_hosts(request)
        request.state.viewer = Viewer(None, everyone=True)
        if route in SIGNED_IN_ONLY:
            return _refuse_other_sites(request)
    ids = _ids(request, None if route in FILE_BODIES else await _json(request))

    def decide():
        with db.conn() as c:
            if config.LOGIN:
                request.state.viewer = _signed_in(request, c)
            _refuse_other_sites(request)
            if route not in SIGNED_IN_ONLY:
                request.state.profile = _whose(request, ids, route in MULTI_PROFILE, c)
    await run_in_threadpool(decide)     # not on the server's own thread, which has to stay free


def viewer(request: Request) -> Viewer:
    """Who is asking."""
    v = getattr(request.state, "viewer", None)
    if v is None:
        raise HTTPException(401, "Sign in first")
    return v


def creator_only(v: Viewer, pid: int, c) -> None:
    """For what somebody the person is only shared with may not do. Ask on the connection that makes
    the change, inside its transaction: they may have been handed over or deleted since the check."""
    if not access.can_open(v, pid, c):
        raise NotFound()
    if not access.is_creator(v, pid, c):
        raise HTTPException(403, "Only the person who added this profile can do that")


def current_profile(request: Request) -> int:
    """The person this request is about, already checked: whoever its records belong to, else the
    one in X-Profile. That header is sent on every call rather than remembered here, which is what
    keeps two tabs apart; there is no profile to fall back to."""
    pid = getattr(request.state, "profile", None)
    if pid is None:
        raise _nobody_named()
    return pid


def _nobody_named():
    return HTTPException(400, "Say which person this is for")


# ---- who, and from where -------------------------------------------------------------------------

def _signed_in(request, c):
    session = sessions.find(request.cookies.get(sessions.COOKIE),
                            background=request.headers.get("x-background") == "1", c=c)
    if not session:
        raise HTTPException(401, "Sign in first")
    return Viewer(session["login_id"])


def _refuse_other_hosts(request):
    """Without login only this PC is answered. A website can point its own name at 127.0.0.1 and have
    a browser here ask on its behalf; the name it asked for gives that away."""
    if home.asked_for(request) not in home.LOCAL:
        raise HTTPException(421, "Without login, MedVault only answers at localhost or 127.0.0.1")


def _refuse_other_sites(request):
    """Another website may not have the browser change anything here."""
    if request.method in ("GET", "HEAD"):
        return
    public = config.address(config.PUBLIC_URL)
    ours = home.LOCAL if not home.on() or home.this_pc(request) else (home.asked_for(request),)
    for origin in request.headers.getlist("origin"):
        came_from = config.address(origin)
        if not came_from or (came_from != public if config.LOGIN else came_from[1] not in ours):
            raise HTTPException(403, "That came from another website")
    if "cross-site" in request.headers.getlist("sec-fetch-site"):
        raise HTTPException(403, "That came from another website")


# ---- about whose records -------------------------------------------------------------------------

async def _json(request):
    """The body as the endpoint will see it (parsed once, for both), or None if it isn't JSON.
    What the request calls it doesn't matter: what can be read as JSON is looked at."""
    try:
        return await request.json()
    except (ValueError, RecursionError):
        return None


def _ids(request, body):
    """Every value in the request that stands for a record, as (kind, value). What can't be an id is
    left out, for the endpoint to say what's wrong, but not in the address: that always names one."""
    path = request.scope["route"].path
    kinds = {**PATH, "uid": "study" if path.startswith("/api/studies/") else "series"}
    address = [(kinds[name], value) for name, value in request.path_params.items() if name in kinds]
    fields = {**FIELDS, **ROUTE_FIELDS.get(path, {})}
    found = [(fields[name], value) for name, value in request.query_params.multi_items() if name in fields]
    if isinstance(body, dict):
        for part in (body, body.get("context")):
            if isinstance(part, dict):
                found += [(kind, value) for name, kind in fields.items() if name in part
                          for value in _values(part[name])]
    return address + [(kind, value) for kind, value in found if access.readings(kind, value)]


def _values(tree):
    """Every string and number in it, however deep, the names in objects included: an endpoint that
    expects one id, or a list, may be sent anything."""
    todo = [tree]
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            todo += [*x.keys(), *x.values()]
        elif isinstance(x, list):
            todo += x
        elif x is not None:
            yield x


def _whose(request, ids, several, c):
    """The person this is about. Every record named has to belong to somebody this viewer may open,
    to one person only (unless `several`), and to the one in X-Profile if that is sent."""
    asked = _asked_for(request)
    people = {access.profile_of(kind, value, c) for kind, value in ids}
    if not people and not asked:
        raise _nobody_named()
    if asked is not None:
        people.add(asked)
    if None in people or (len(people) > 1 and not several):
        raise NotFound()
    if not all(access.can_open(viewer(request), pid, c) for pid in people):
        raise NotFound()
    return asked or (people.pop() if len(people) == 1 else None)


def _asked_for(request):
    """X-Profile: None when it isn't sent, 0 (nobody) when it isn't one person's number."""
    sent = request.headers.getlist("x-profile")
    if not sent:
        return None
    return int(sent[0]) if len(sent) == 1 and _ID.fullmatch(sent[0]) else 0
