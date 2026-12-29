"""MedVault on the home network without Keycloak, as start.bat runs it: phones and other computers at home open it with
one password for everybody. The PC it runs on needs none."""
import asyncio
import base64
import functools
import hashlib
import hmac
import html
import ipaddress
import os
import re
import secrets
import socket
import subprocess
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import config, db

router = APIRouter()

COOKIE = "mv_home"
REMEMBER_S = 30 * 24 * 3600
LOCAL = ("localhost", "127.0.0.1", "[::1]")
_one_guess = asyncio.Lock()     # a wrong password costs a second, one after another


def on():
    """Whether other devices are answered at all."""
    return not config.LOGIN and config.home_network()


@functools.cache
def _secret():
    """Made once for this MedVault and kept in its database."""
    kept = db.setting("home_secret")
    if not kept:
        kept = secrets.token_urlsafe(32)
        db.set_setting("home_secret", kept)
    return kept.encode()


def _made_from(text):
    return hmac.new(_secret(), text.encode(), hashlib.sha256)


def password():
    """The one from config.env, else one MedVault made up."""
    if config.HOME_PASSWORD:
        return config.HOME_PASSWORD
    p = base64.b32encode(_made_from("password").digest()).decode().lower()
    return f"{p[:5]}-{p[5:10]}"


def _cookie():
    """What a device keeps after the right password. Another password makes all of them worthless."""
    return _made_from(f"device:{password()}").hexdigest()


# ---- who is asking ---------------------------------------------------------------------------------------

def asked_for(request):
    """The name in the browser's address bar, or None."""
    hosts = request.headers.getlist("host")
    a = config.address(f"http://{hosts[0]}") if len(hosts) == 1 else None
    return a[1] if a else None


def _from(request):
    try:
        return ipaddress.ip_address(request.client.host)
    except (AttributeError, ValueError):
        return None


def this_pc(request):
    """A browser on this PC, at MedVault's own address: a website can point its own name at 127.0.0.1."""
    ip = _from(request)
    return bool(ip and ip.is_loopback) and asked_for(request) in LOCAL


def knows_it(request):
    return this_pc(request) or hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), _cookie().encode())


def check(request):
    """Raises unless this device may go on."""
    _at_home(request)
    if not knows_it(request):
        raise HTTPException(401, "Type the password first")


def _at_home(request):
    ip = _from(request)
    if not ip or not ip.is_private:
        raise HTTPException(403, "MedVault only answers devices on the home network")


# ---- the page that asks ----------------------------------------------------------------------------------

def on_this_site(path):
    """Where to go after signing in: only ever a page of MedVault."""
    return path if re.fullmatch(r"/(?![/\\])[^\\\x00-\x1f]*", path or "") else "/"


PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MedVault</title>
<style>
  body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; background: #0a0a0a; color: #fafafa; font: 16px/1.5 system-ui, sans-serif }}
  form {{ box-sizing: border-box; width: min(24rem, calc(100vw - 2rem)); display: grid; gap: .75rem; padding: 1.5rem; background: #171717; border: 1px solid #2e2e2e; border-radius: .875rem }}
  h1 {{ margin: 0; font-size: 1.25rem }} h1 span {{ color: #5db0f0 }}
  p {{ margin: 0; color: #a1a1a1; font-size: .875rem }} p.wrong {{ color: #ff8a8a }}
  input, button {{ box-sizing: border-box; width: 100%; padding: .625rem .75rem; border-radius: .5rem; font: inherit }}
  input {{ background: transparent; color: inherit; border: 1px solid #525252 }}
  button {{ border: 0; background: #e5e5e5; color: #171717; font-weight: 500; cursor: pointer }}
  input:focus-visible, button:focus-visible {{ outline: 3px solid #5db0f0; outline-offset: 1px }}
</style>
<form method="post" action="{action}">
  <h1>Med<span>Vault</span></h1>
  <label for="password">Password for this home</label>
  <input id="password" name="password" type="password" autocomplete="current-password" autocapitalize="none" required autofocus>
  {wrong}<button>Open MedVault</button>
  <p>It's in the window MedVault runs in, on the PC it runs on.</p>
</form>
</html>
"""


def page(request, then="/", wrong=False):
    """Asks for the password, or goes on where none is needed."""
    if not on():
        return RedirectResponse("/", 303)
    _at_home(request)
    if not wrong and knows_it(request):
        return RedirectResponse(on_this_site(then), 303)
    return HTMLResponse(PAGE.format(
        action=html.escape("/login?" + urlencode({"next": on_this_site(then)})),
        wrong='<p class="wrong" role="alert">That isn\'t the password. Try again.</p>\n  ' if wrong else ""), 403 if wrong else 200)


@router.post("/login")
async def sign_in(request: Request, next: str = "/"):
    if not on():
        raise HTTPException(404, "Not found")
    _at_home(request)
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > 5000:
            raise HTTPException(413, "Too long")
    typed = parse_qs(body.decode("utf-8", "replace")).get("password", [""])[0].strip()
    async with _one_guess:
        if not hmac.compare_digest(typed.encode("utf-8", "replace"), password().encode()):
            await asyncio.sleep(1)
            return page(request, next, wrong=True)
    r = RedirectResponse(on_this_site(next), 303)
    r.set_cookie(COOKIE, _cookie(), max_age=REMEMBER_S, httponly=True, samesite="lax", secure=request.url.scheme == "https")
    return r


# ---- where to find it ------------------------------------------------------------------------------------

def addresses():
    """This PC's addresses at home, without those of a VPN, Docker or WSL. Takes a few seconds on Windows."""
    found = []
    if os.name == "nt":
        try:
            found = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Get-NetAdapter -Physical | Where-Object Status -eq Up | "
                 "Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | ForEach-Object IPAddress"],
                capture_output=True, text=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW).stdout.split()
        except (OSError, subprocess.SubprocessError):
            pass
    return [a for a in found if not a.startswith("169.254.")] or [socket.gethostname()]
