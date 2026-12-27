"""Signing in and out with Keycloak. The browser only knows MedVault's own address: Keycloak's sign-in pages
are passed through under /auth, and nothing else of Keycloak is."""
import base64
import hashlib
import html
import json
import logging
import re
import secrets
from urllib.parse import quote, urlencode

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from .. import config
from . import sessions

log = logging.getLogger("medvault.auth")
router = APIRouter()

REALM = "realms/medvault"
OIDC = f"{REALM}/protocol/openid-connect"
STARTED = "mv_sign_in"      # cookie of a sign-in that isn't finished yet
TIMEOUT_S = 15
# What a browser needs for signing in. Not the admin screens: those are only on this PC, at Keycloak's own port.
PASSED_ON = re.compile(rf"{OIDC}/auth|{REALM}/login-actions/[\w./-]+|resources/[\w./@-]+")
HEADERS = ("accept", "accept-language", "content-type", "origin", "referer", "user-agent")
MAX_FORM = 100_000


def _callback():
    return f"{config.PUBLIC_URL}/auth/medvault/callback"


def _on_this_site(path):
    """Where to go after signing in: only ever a page of MedVault."""
    return path if re.fullmatch(r"/(?![/\\])[^\\\x00-\x1f]*", path or "") else "/"


def _login_on():
    if not config.LOGIN:
        raise HTTPException(404, "Not found")


def _sorry(text, status):
    return HTMLResponse('<!doctype html><html lang="en"><meta charset="utf-8"><title>MedVault</title>'
                        '<body style="background:#0a0a0a;color:#fafafa;font-family:system-ui;padding:2rem">'
                        f'<p>{html.escape(text)}</p><p><a style="color:#5db0f0" href="/login">Sign in</a></p></html>', status)


@router.get("/login")
def login(next: str = "/"):
    if not config.LOGIN:
        return RedirectResponse("/", 303)
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    r = RedirectResponse(f"{config.PUBLIC_URL}/auth/{OIDC}/auth?" + urlencode({
        "client_id": "medvault", "response_type": "code", "scope": "openid", "state": state,
        "redirect_uri": _callback(), "code_challenge": challenge, "code_challenge_method": "S256"}), 303)
    started = base64.urlsafe_b64encode(json.dumps([state, verifier, _on_this_site(next)]).encode()).decode()
    r.set_cookie(STARTED, started, max_age=1800, path="/auth", httponly=True, samesite="lax", secure=_https())
    return r


def _https():
    return config.PUBLIC_URL.startswith("https:")


@router.get("/auth/medvault/callback")
def callback(request: Request, code: str = "", state: str = ""):
    """Keycloak sends the browser back here with a code, which MedVault trades for who it is."""
    _login_on()
    try:
        expected, verifier, then = json.loads(base64.urlsafe_b64decode(request.cookies.get(STARTED, "")))
    except (ValueError, TypeError):
        expected = None
    if not code or not expected or not secrets.compare_digest(expected.encode(), state.encode()):
        return _sorry("That sign-in has expired. Please sign in again.", 400)
    try:
        refresh_token, who = _who(code, verifier)
    except requests.RequestException as e:
        log.warning("sign-in failed: %s", type(e).__name__)
        if isinstance(e, requests.HTTPError) and e.response is not None and e.response.status_code < 500:
            return _sorry("That sign-in has expired. Please sign in again.", 400)
        return _sorry("The login service isn't answering. Try again in a moment.", 503)
    from ..profiles import store       # it needs this package itself
    session = sessions.create(store.sign_in(who["sub"], who.get("preferred_username") or ""), refresh_token)
    r = RedirectResponse(config.PUBLIC_URL + then, 303)
    r.delete_cookie(STARTED, path="/auth")
    r.set_cookie(sessions.COOKIE, session, max_age=config.SESSION_MAX_HOURS * 3600, httponly=True,
                 samesite="lax", secure=_https())
    return r


def _who(code, verifier):
    """(refresh token, what Keycloak says about who signed in). Asked of Keycloak directly."""
    r = requests.post(f"{config.KEYCLOAK_URL}/{OIDC}/token", timeout=TIMEOUT_S, data={
        "grant_type": "authorization_code", "code": code, "code_verifier": verifier, "redirect_uri": _callback(),
        "client_id": "medvault", "client_secret": config.CLIENT_SECRET})
    r.raise_for_status()
    tokens = r.json()
    who = requests.get(f"{config.KEYCLOAK_URL}/{OIDC}/userinfo", timeout=TIMEOUT_S,
                       headers={"Authorization": f"Bearer {tokens['access_token']}"})
    who.raise_for_status()
    return tokens.get("refresh_token", ""), who.json()


@router.post("/api/sign-out")
def sign_out(request: Request):
    cookie = request.cookies.get(sessions.COOKIE)
    session = sessions.find(cookie, background=True)
    if session:
        sessions.end(cookie)
        try:
            requests.post(f"{config.KEYCLOAK_URL}/{OIDC}/logout", timeout=TIMEOUT_S, data={
                "client_id": "medvault", "client_secret": config.CLIENT_SECRET,
                "refresh_token": session["refresh_token"]}).raise_for_status()
        except requests.RequestException as e:      # signed out here all the same
            log.warning("couldn't sign out of Keycloak: %s", type(e).__name__)
    r = Response('{"ok": true}', media_type="application/json", headers={"Clear-Site-Data": '"cache"'})
    r.delete_cookie(sessions.COOKIE)
    return r


@router.api_route("/auth/{path:path}", methods=["GET", "POST"])
async def pages(path: str, request: Request):
    """Keycloak's sign-in pages, as they are."""
    _login_on()
    if not PASSED_ON.fullmatch(path) or ".." in path or "//" in path:
        raise HTTPException(404, "Not found")
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > MAX_FORM:
            raise HTTPException(413, "That's too much for a sign-in form")
    scheme, host, port = config.address(config.PUBLIC_URL)
    headers = {name: request.headers[name] for name in HEADERS if name in request.headers}
    headers |= {"Accept-Encoding": "identity", "X-Forwarded-Proto": scheme, "X-Forwarded-Host": host,
                "X-Forwarded-Port": str(port), "X-Forwarded-For": request.client.host if request.client else "",
                "Cookie": "; ".join(f"{k}={v}" for k, v in request.cookies.items()
                                    if k not in (sessions.COOKIE, STARTED))}
    url = f"{config.KEYCLOAK_URL}/{quote(path)}" + (f"?{request.url.query}" if request.url.query else "")
    try:
        got = await run_in_threadpool(lambda: requests.request(
            request.method, url, headers=headers, data=body, allow_redirects=False, timeout=TIMEOUT_S))
    except requests.RequestException as e:
        log.warning("Keycloak isn't answering: %s", type(e).__name__)
        return _sorry("The login service isn't answering. Try again in a moment.", 503)
    r = Response(got.content, got.status_code)
    for name in ("Content-Type", "Location", "Cache-Control", "ETag", "Content-Security-Policy", "Referrer-Policy",
                 "X-Content-Type-Options", "X-Frame-Options", "Strict-Transport-Security"):
        if name in got.headers:
            r.headers[name] = got.headers[name]
    for cookie in got.raw.headers.getlist("Set-Cookie"):
        r.headers.append("Set-Cookie", cookie)
    return r
