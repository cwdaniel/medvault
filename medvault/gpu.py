"""Sharing the GPU (and CPU) with the rest of the PC.

The graphics card is not MedVault's alone: the desktop, browsers, games and other AI programs
use it too, and on Windows running out of GPU memory doesn't fail cleanly - the driver swaps to
system RAM and the whole PC stutters. So before TotalSegmentator starts, MedVault
  1. unloads the Ollama models it loaded itself (never other programs' models),
  2. waits until enough GPU memory is free (another program may be using it), and
  3. runs it with a capped number of CPU threads (config.THREADS),
one TotalSegmentator at a time across the whole app.
"""
import logging
import os
import subprocess
import threading
import time

from . import config, ollama_client

log = logging.getLogger("medvault.gpu")

_lock = threading.Lock()      # one TotalSegmentator at a time (AI job and Assistant alike)
_POLL_S = 5
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class GpuBusy(RuntimeError):
    pass


def free_mb():
    """Free memory (MB) on the first GPU, or None when it can't be read (no NVIDIA GPU)."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10, creationflags=_NO_WINDOW).stdout
        return int(out.strip().splitlines()[0].strip())
    except Exception:
        return None


def wait_for_room(need_mb, progress=None, sleep=time.sleep, now=time.monotonic, limit_s=None):
    """Return once at least need_mb of GPU memory is free (at once if the GPU can't be read).
    While waiting, say so through progress(frac, message); after limit_s raise GpuBusy."""
    limit_s = config.GPU_WAIT_S if limit_s is None else limit_s
    start = now()
    while True:
        free = free_mb()
        if free is None or free >= need_mb:
            return
        if now() - start >= limit_s:
            raise GpuBusy(f"The GPU stayed busy for {limit_s // 60} min ({free / 1000:.1f} GB free, "
                          f"{need_mb / 1000:.1f} GB needed). Close the program using it and run again.")
        if progress:
            progress(0.1, f"Waiting for the GPU — another program is using it "
                          f"({free / 1000:.1f} GB free, {need_mb / 1000:.1f} GB needed)")
        sleep(_POLL_S)


def room_for_model(model, progress=None):
    """Before an Ollama model is loaded: wait until it fits on the GPU next to other programs
    (no wait when it is already loaded or its size is unknown)."""
    need = ollama_client.model_vram_mb(model)
    if need > 0:
        wait_for_room(need, progress)


def thread_env():
    """The environment for a heavy child process, with its CPU threads capped."""
    n = str(config.THREADS)
    env = dict(os.environ)
    for k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS",
              "nnUNet_def_n_proc"):
        env[k] = n
    return env


def run_totalseg(args, progress=None, timeout=None):
    """TotalSegmentator with `args`, politely: see the module docstring. Returns the
    CompletedProcess (check returncode)."""
    n = str(config.THREADS)
    cmd = [config.TOTALSEG_CMD, *args, "-nr", n, "-ns", n]
    with _lock:
        ollama_client.unload_ours()
        wait_for_room(config.GPU_NEED_MB, progress)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=thread_env(),
                              creationflags=_NO_WINDOW)
