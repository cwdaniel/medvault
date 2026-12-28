"""MedVault settings. Override any of these with environment variables
(set them in config.env next to start.bat)."""
import ipaddress
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


def _env(name, default):
    return os.environ.get(name, default)


def _list_env(value):
    """"a, b,,c" -> ["a", "b", "c"]: comma lists work the same on Windows and Linux."""
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _number(value):
    """A whole number, or 0 when it isn't one (check_login_settings says so)."""
    return int(value) if re.fullmatch("[0-9]{1,6}", value) else 0


def _secret(value, file):
    """The secret itself, or what the file named for it holds; "" when there is neither."""
    if value or not file:
        return value
    try:
        return Path(file).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return ""


def _threads(value, cpus):
    """CPU threads MedVault's heavy steps may use: MEDVAULT_THREADS, else half the CPUs (min 1),
    so the rest of the PC stays responsive while a scan is mapped."""
    try:
        n = int((value or "").strip())
        if n > 0:
            return n
    except ValueError:
        pass
    return max(1, (cpus or 1) // 2)


def _ollama_urls():
    return [u.rstrip("/") for u in _list_env(_env("OLLAMA_URL", "http://127.0.0.1:11434"))]         or ["http://127.0.0.1:11434"]


# Where everything is stored: imported DICOMs, the database, AI outputs.
DATA_DIR = Path(_env("MEDVAULT_DATA", r"C:\MedVault")).expanduser()
LIBRARY_DIR = DATA_DIR / "library"      # organised copies: <study>/<series>/<instance>.dcm
RESULTS_DIR = DATA_DIR / "results"      # TotalSegmentator output etc.
DB_PATH = DATA_DIR / "medvault.db"

# Dashboard address. 127.0.0.1 = only this PC can open it. 0.0.0.0 (what start.bat sets) = every device at home,
# with a password (auth/home.py).
HOST = _env("MEDVAULT_HOST", "127.0.0.1")
# That password. Empty = MedVault makes one up and shows it in its window.
HOME_PASSWORD = _env("MEDVAULT_HOME_PASSWORD", "").strip()
PORT = int(_env("MEDVAULT_PORT", "8765"))
# Login: people sign in with Keycloak and see only the profiles that are theirs or shared with them.
# "1" or "0". Anything else counts as on here, and check_login_settings refuses to start with it.
LOGIN = _env("MEDVAULT_LOGIN", "0") != "0"
# The address people open MedVault at. Has to be https, except on this PC itself.
PUBLIC_URL = _env("MEDVAULT_PUBLIC_URL", f"http://127.0.0.1:{PORT}").rstrip("/")
# Keycloak as this server reaches it (in Docker not the address the browser uses).
KEYCLOAK_URL = _env("MEDVAULT_KEYCLOAK_URL", "").rstrip("/")
CLIENT_SECRET = _secret(_env("MEDVAULT_CLIENT_SECRET", ""), _env("MEDVAULT_CLIENT_SECRET_FILE", ""))
# Signed out after this long without use, and after this long in any case (at most 24 hours).
SESSION_IDLE_MIN = _number(_env("MEDVAULT_SESSION_IDLE_MIN", "120"))
SESSION_MAX_HOURS = _number(_env("MEDVAULT_SESSION_MAX_HOURS", "12"))
# MyChart: MedVault's own IDs at Epic, one for real hospitals and one for Epic's test hospital. Normally empty: the setup
# in the app (Health records, Connect MyChart) keeps them in the database. What is set here comes first.
EPIC_CLIENT_ID = _env("MEDVAULT_EPIC_CLIENT_ID", "").strip()
EPIC_SANDBOX_CLIENT_ID = _env("MEDVAULT_EPIC_SANDBOX_CLIENT_ID", "").strip()
# Open the dashboard in a browser on start (off in Docker: there is no browser in a container).
OPEN_BROWSER = _env("MEDVAULT_OPEN_BROWSER", "1") == "1"
# Folders the Import dialog's Browse list starts from (comma list). Empty = this PC's drives.
# Docker sets /import (the drop folder); everything else comes in by browser upload.
BROWSE_ROOTS = _list_env(_env("MEDVAULT_BROWSE_ROOTS", ""))

# Ollama
# One URL, or a comma list tried in order (Docker: the in-compose Ollama, then the one on the
# host); the first that answers is used (ollama_client.base_url).
OLLAMA_URLS = _ollama_urls()
OLLAMA_URL = OLLAMA_URLS[0]
# Model that reads images. Must support vision. If your medgemma:27b tag is
# text-only, the dashboard tells you and you can switch this to medgemma:4b.
VISION_MODEL = _env("MEDVAULT_VISION_MODEL", "medgemma:27b")
# Model that writes the combined study summary from the per-image notes.
TEXT_MODEL = _env("MEDVAULT_TEXT_MODEL", "medgemma:27b")
# Model behind the Assistant (tool calling): must have Ollama's "tools" capability. If it isn't
# installed, the first installed model that has it is used (see ollama_client.tool_model).
TOOL_MODEL = _env("MEDVAULT_TOOL_MODEL", "qwen3.6:35b")
# Let a thinking model think before it picks tools (better tool choice; a few seconds per turn
# on a fast GPU). Set MEDVAULT_TOOL_THINK=0 for a quicker, less careful assistant.
TOOL_THINK = _env("MEDVAULT_TOOL_THINK", "1") == "1"
OLLAMA_TIMEOUT = int(_env("MEDVAULT_OLLAMA_TIMEOUT", "600"))
# How long Ollama keeps a model in GPU memory after MedVault last used it ("30s", "5m", "0").
# Short: the GPU is shared with the rest of the PC. MedVault also unloads its own models before
# TotalSegmentator runs (ollama_client.unload_ours).
OLLAMA_KEEP_ALIVE = _env("MEDVAULT_OLLAMA_KEEP_ALIVE", "30s")

# Sharing the PC. CPU threads for TotalSegmentator (and the default for SynthSeg's service).
THREADS = _threads(_env("MEDVAULT_THREADS", ""), os.cpu_count())
# GPU memory (MB) TotalSegmentator needs free before it starts; while other programs hold more,
# MedVault waits (shown in Activity) for up to GPU_WAIT_S, then gives up on that step.
GPU_NEED_MB = int(_env("MEDVAULT_GPU_NEED_MB", "6000"))
GPU_WAIT_S = int(_env("MEDVAULT_GPU_WAIT_MIN", "30")) * 60

# How many images per series get sent to the vision model automatically.
AUTO_SLICES_PER_SERIES = int(_env("MEDVAULT_AUTO_SLICES", "6"))

# Run AI automatically as soon as an import finishes.
AUTO_ANALYZE = _env("MEDVAULT_AUTO_ANALYZE", "1") == "1"

# TotalSegmentator
TOTALSEG_CMD = _env("MEDVAULT_TOTALSEG_CMD", "TotalSegmentator")
TOTALSEG_FAST = _env("MEDVAULT_TOTALSEG_FAST", "0") == "1"

# SynthSeg (FreeSurfer) brain-structure service started with `docker compose up -d synthseg` (or as part of the full Docker stack).
# Local only: the compose file publishes it on 127.0.0.1.
SYNTHSEG_URL = _env("MEDVAULT_SYNTHSEG_URL", "http://127.0.0.1:8771").rstrip("/")
# Seconds to wait for one brain (CPU: a few minutes; the service itself stops at 3600 s)
SYNTHSEG_TIMEOUT = int(_env("MEDVAULT_SYNTHSEG_TIMEOUT", "3900"))
# CPU threads per brain; 0 = the service decides (SYNTHSEG_THREADS, default half the cores)
SYNTHSEG_THREADS = int(_env("MEDVAULT_SYNTHSEG_THREADS", "0"))


class SettingsError(Exception):
    """MedVault can't start with these settings; the message says which one to change."""


_ADDRESS = re.compile(r"(https?)://(\[[0-9a-f:.]+\]|[a-z0-9.-]+)(?::([0-9]{1,5}))?", re.I | re.A)


def address(url):
    """(scheme, host name, port) of a web address such as https://medvault.example:8443, or None
    for anything that isn't exactly that: a path, a user name, no scheme."""
    m = _ADDRESS.fullmatch(url)
    if not m:
        return None
    scheme = m[1].lower()
    return scheme, m[2].lower(), int(m[3] or (443 if scheme == "https" else 80))


def _only_this_pc(host):
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def home_network():
    """Whether it listens to more than this PC. In Docker it has to listen on everything, and compose decides who
    can reach it."""
    return not _only_this_pc(HOST) and _env("MEDVAULT_IN_DOCKER", "") != "1"


def _web_address(url):
    try:
        return urlsplit(url).scheme in ("http", "https") and bool(urlsplit(url).hostname)
    except ValueError:
        return False


def check_login_settings():
    """Raise SettingsError rather than start with less protection than the settings ask for."""
    login = _env("MEDVAULT_LOGIN", "0")
    if login not in ("0", "1"):
        raise SettingsError(f'MEDVAULT_LOGIN is "{login}". Set it to 1 (people sign in) or 0 (no login).')
    if not LOGIN:
        if home_network() and HOME_PASSWORD and len(HOME_PASSWORD) < 8:
            raise SettingsError("MEDVAULT_HOME_PASSWORD is too short: other devices open every record with it. Use at "
                                "least 8 characters, or leave it empty and MedVault makes one up.")
        return
    problems = []
    if not _web_address(KEYCLOAK_URL):
        problems.append("Set MEDVAULT_KEYCLOAK_URL to the address of Keycloak, such as "
                        "http://127.0.0.1:8780/auth.")
    if not CLIENT_SECRET:
        file = _env("MEDVAULT_CLIENT_SECRET_FILE", "")
        problems.append(f"The file named by MEDVAULT_CLIENT_SECRET_FILE ({file}) is missing or empty."
                        if file else "Set MEDVAULT_CLIENT_SECRET to the secret Keycloak has for MedVault.")
    public = address(PUBLIC_URL)
    if not public or (public[0] != "https" and public[1] not in ("127.0.0.1", "localhost")):
        problems.append(f'MEDVAULT_PUBLIC_URL is "{PUBLIC_URL}". It has to be the https address people open, '
                        "such as https://medvault.example, with nothing after it. Only on this PC itself "
                        "may it be http://127.0.0.1 or http://localhost.")
    if not SESSION_IDLE_MIN:
        problems.append("Set MEDVAULT_SESSION_IDLE_MIN to a whole number of minutes.")
    if not 1 <= SESSION_MAX_HOURS <= 24:
        problems.append("Set MEDVAULT_SESSION_MAX_HOURS to a whole number of hours from 1 to 24.")
    if problems:
        raise SettingsError("Login is on (MEDVAULT_LOGIN=1), but its settings aren't right:\n  - "
                            + "\n  - ".join(problems))


def ensure_dirs():
    for d in (DATA_DIR, LIBRARY_DIR, RESULTS_DIR):
        d.mkdir(parents=True, exist_ok=True)
