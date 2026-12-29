"""Epic, the system behind MyChart: signing in at a hospital, and asking its server for somebody's records.

The password is typed on the hospital's own page; MedVault never sees it. What MedVault gets is permission to read,
for as long as was chosen there. To use it later without another sign-in, it makes a key for that one
connection and registers it with the hospital ("Offline Access for Native and Browser-Based Applications" in
https://fhir.epic.com/Documentation?docId=oauth2)."""
import base64
import hashlib
import json
import logging
import re
import threading
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from .. import config, db

log = logging.getLogger("medvault.mychart")

HOSPITALS = "https://open.epic.com/Endpoints/R4"
SANDBOX = {"id": "sandbox", "name": "Epic's test hospital (made-up patients)",
           "base": "https://fhir.epic.com/interconnect-fhir-oauth/api/FHIR/R4"}
TIMEOUT_S = 60
KEY_ID = "medvault"


class Refused(Exception):
    """The hospital's server said no. The message is for people, `why` (what the server said about it) for the log."""

    def __init__(self, message, why=""):
        super().__init__(message)
        self.why = why


def reason(e):
    """What went wrong, for the log: never a name or a number of somebody's."""
    return f"{e} {e.why}".strip() if isinstance(e, Refused) else type(e).__name__


class SignInAgain(Refused):
    """The permission has run out or was taken away."""


def from_settings(which):
    """The ID in .env or config.env, which the app can't change."""
    return config.EPIC_SANDBOX_CLIENT_ID if which == "sandbox" else config.EPIC_CLIENT_ID


def own_id(which):
    """MedVault's own ID at Epic: "sandbox" for its test hospital, "production" for the real ones. "" without one."""
    return from_settings(which) or db.setting(f"epic_{which}_id")


def keep_id(which, value):
    db.set_setting(f"epic_{which}_id", value)


def client_id(base):
    return own_id("sandbox" if base == SANDBOX["base"] else "production")


def can_return():
    """Whether the hospital can send the browser back by itself: Epic only does that to an https address."""
    return config.PUBLIC_URL.startswith("https://")


def return_url():
    """Where the browser goes after signing in. It has to be registered with Epic, letter by letter. Without https
    it is a page that doesn't open, and its address gets pasted into MedVault."""
    if can_return():
        return f"{config.PUBLIC_URL}/mychart/callback"
    return f"https://localhost:{config.address(config.PUBLIC_URL)[2]}/mychart/callback"


# ---- the hospitals -------------------------------------------------------------------------------

_list, _list_lock = {"at": 0.0, "hospitals": []}, threading.Lock()


def hospitals():
    """[{id, name, base}] of everybody on Epic's public list, which is read once a day."""
    with _list_lock:
        if time.time() - _list["at"] > 86400:
            try:
                r = requests.get(HOSPITALS, timeout=TIMEOUT_S)
                r.raise_for_status()
                entries = [e["resource"] for e in r.json()["entry"]]
            except (requests.RequestException, ValueError, KeyError) as e:
                log.warning("couldn't read Epic's list of hospitals: %s", type(e).__name__)
                raise Refused("Epic's list of hospitals can't be reached right now. Try again in a moment.") from e
            _list["hospitals"] = sorted(
                ({"id": x["id"], "name": x["name"], "base": x["address"].rstrip("/")} for x in entries
                 if x.get("name") and x.get("address", "").lower().startswith("https://")), key=lambda h: h["name"].lower())
            _list["at"] = time.time()
        found = list(_list["hospitals"])
    return ([SANDBOX] if own_id("sandbox") else []) + (found if own_id("production") else [])


# ---- signing in ----------------------------------------------------------------------------------

def _answer(r):
    """JSON with its numbers as they are written: 5.90 stays 5.90."""
    try:
        got = json.loads(r.content, parse_float=str)
    except ValueError as e:
        raise Refused("The hospital's server gave an answer MedVault can't read") from e
    if not isinstance(got, dict):
        raise Refused("The hospital's server gave an answer MedVault can't read")
    return got


def sign_in(base, state, verifier, timeout=TIMEOUT_S):
    """(the address of the hospital's sign-in page, the address to get tokens from)"""
    r = requests.get(f"{base}/.well-known/smart-configuration", headers={"Accept": "application/json"}, timeout=timeout)
    if not r.ok:
        raise Refused("This hospital's server doesn't offer signing in right now")
    smart = _answer(r)
    page, tokens = smart.get("authorization_endpoint") or "", smart.get("token_endpoint") or ""
    if not page.startswith("https://") or not tokens.startswith("https://"):
        raise Refused("This hospital's server doesn't offer signing in")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return f"{page}{'&' if '?' in page else '?'}" + urlencode({
        "response_type": "code", "client_id": client_id(base), "redirect_uri": return_url(), "state": state,
        "scope": "openid fhirUser", "aud": base, "code_challenge": challenge, "code_challenge_method": "S256"}), tokens


def knows(base):
    """Whether a hospital's server knows MedVault's ID, which takes a while after registering: "yes", "no", "address" (yes, but
    Epic was given another return address), or "unsure". It is seen from what its sign-in page does; nobody signs in."""
    try:
        r = requests.get(sign_in(base, "check", "check", 15)[0], timeout=15, allow_redirects=False)
    except (requests.RequestException, Refused):
        return "unsure"
    if 300 <= r.status_code < 400:
        error = parse_qs(urlsplit(r.headers.get("Location", "")).query).get("error")
        return "yes" if not error else "address" if error == ["4"] else "unsure"
    return "no" if "OAuth2 Error" in r.text else "unsure"       # some may say this about a wrong return address too


def trade(token_url, base, code, verifier):
    """The code the browser came back with, for {access_token, patient, expires_in}."""
    r = requests.post(token_url, timeout=TIMEOUT_S, headers={"Accept": "application/json"}, data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": return_url(), "client_id": client_id(base),
        "code_verifier": verifier})
    if not r.ok:
        log.warning("the hospital didn't accept the sign-in: %s", r.status_code)
        raise Refused("The hospital didn't accept that sign-in. Connect again.")
    got = _answer(r)
    if not got.get("access_token") or not got.get("patient"):
        raise Refused("The hospital didn't say whose records these are. Connect again.")
    return got


def register(token_url, base, access_token):
    """(a client id of this connection's own, its private key), or None if the hospital doesn't do that: then the
    records can be read once, now."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    try:
        r = requests.post(f"{token_url.rsplit('/', 1)[0]}/register", timeout=TIMEOUT_S,
                          headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                          json={"software_id": client_id(base), "jwks": {"keys": [
                              {"kty": "RSA", "n": public["n"], "e": public["e"], "kid": KEY_ID}]}})
        own = _answer(r).get("client_id") if r.ok else None
    except (requests.RequestException, Refused):
        own = None
    if not own:
        log.warning("the hospital didn't register this connection; its records can be read once")
        return None
    return own, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()).decode()


def renew(link):
    """A new access token for a connection that has its own key."""
    now = int(time.time())
    proof = jwt.encode({"iss": link["client_id"], "sub": link["client_id"], "aud": link["token_url"], "jti": uuid.uuid4().hex,
                        "iat": now, "nbf": now, "exp": now + 240}, link["private_key"], algorithm="RS384",
                       headers={"kid": KEY_ID})
    r = requests.post(link["token_url"], timeout=TIMEOUT_S, headers={"Accept": "application/json"}, data={
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": proof, "client_id": link["client_id"]})
    if r.status_code in (400, 401, 403):
        raise SignInAgain("MyChart's permission has run out. Connect again to keep it up to date.")
    r.raise_for_status()
    got = _answer(r)
    if not got.get("access_token"):
        raise SignInAgain("MyChart's permission has run out. Connect again to keep it up to date.")
    return got


# ---- asking --------------------------------------------------------------------------------------

def _why(r):
    """The standard sentence that Epic gives with a refusal. Its details aren't taken along: they can have somebody's number in them."""
    try:
        return "; ".join(dict.fromkeys(str(i["details"]["text"])[:200] for i in r.json()["issue"] if (i.get("details") or {}).get("text")))
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""


class Server:
    """One hospital's server, asked on behalf of one connection."""

    def __init__(self, link, token=None):
        self.link, self.base, self.patient = link, link["base"], link["patient"]
        self.keep(token)

    def keep(self, token):
        self.token = token and token["access_token"]
        self.until = time.time() + int(token.get("expires_in") or 300) - 60 if token else 0

    def _at(self, url):
        """Always at the hospital's own address, whatever a link in an answer says: the token goes along."""
        if "://" in url:
            inside = re.search(r"/api/fhir/r4/(.+)", url, re.I)
            if not inside:
                raise Refused("The hospital's server gave a link that leads somewhere else")
            url = inside[1]
        return f"{self.base}/{url.lstrip('/')}"

    def _get(self, url, params=None, accept="application/fhir+json"):
        for wait in (5, 20, None):
            if time.time() > self.until:
                if not self.link["client_id"]:
                    raise SignInAgain("Connect again to get what is new: this hospital only lets MedVault look once.")
                self.keep(renew(self.link))
            r = requests.get(self._at(url), params=params, timeout=TIMEOUT_S,
                             headers={"Authorization": f"Bearer {self.token}", "Accept": accept})
            if r.status_code == 429 and wait:
                time.sleep(wait)
                continue
            if 400 <= r.status_code < 500:
                raise Refused(f"The hospital's server said no ({r.status_code})", _why(r))
            r.raise_for_status()
            return r

    def read(self, url):
        return _answer(self._get(url))

    def search(self, kind, **params):
        """Every `kind` of this patient's, page after page."""
        url, params, out = kind, {"patient": self.patient, **params}, []
        for _ in range(1000):
            page = _answer(self._get(url, params))
            out += [e["resource"] for e in page.get("entry") or [] if (e.get("resource") or {}).get("resourceType") == kind]
            url = next((x.get("url") for x in page.get("link") or [] if x.get("relation") == "next"), None)
            params = None       # they are in the link
            if not url:
                break
        return out

    def document(self, url):
        """The text file behind a note or report."""
        r = self._get(url, accept="text/html, text/plain;q=0.9, */*;q=0.5")
        if "json" in r.headers.get("Content-Type", ""):
            return base64.b64decode(_answer(r).get("data") or "")
        return r.content
