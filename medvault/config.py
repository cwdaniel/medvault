"""MedVault settings. Override any of these with environment variables
(set them in config.env next to start.bat)."""
import os
from pathlib import Path


def _env(name, default):
    return os.environ.get(name, default)


def _list_env(value):
    """"a, b,,c" -> ["a", "b", "c"]: comma lists work the same on Windows and Linux."""
    return [v.strip() for v in (value or "").split(",") if v.strip()]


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

# Dashboard address. 127.0.0.1 = only this PC can open it (keep it that way).
HOST = _env("MEDVAULT_HOST", "127.0.0.1")
PORT = int(_env("MEDVAULT_PORT", "8765"))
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


def ensure_dirs():
    for d in (DATA_DIR, LIBRARY_DIR, RESULTS_DIR):
        d.mkdir(parents=True, exist_ok=True)
