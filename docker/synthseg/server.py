"""Tiny local HTTP wrapper around FreeSurfer's mri_synthseg (runs inside the container).

Python standard library only, so it runs on FreeSurfer's bundled interpreter (fspython) with
nothing installed. MedVault (medvault/synthseg.py) is the only client.

Protocol (all on 127.0.0.1:8771 - docker-compose.yml publishes the port on localhost only):

  GET  /health
       200 {"ok": true, "version": "<FreeSurfer build stamp>", "synthseg": "<path>",
            "threads": N, "busy": false, "license": true|false}
       "ok" is false (still 200) when mri_synthseg can't be found in the image.

  POST /segment?threads=N[&robust=1][&parc=1]
       body: the raw bytes of one .nii.gz scan (Content-Type application/octet-stream).
       runs   mri_synthseg --i in.nii.gz --o seg.nii.gz --vol vol.csv --threads N --cpu
              [--parc] [--robust]            (parc and robust default to on)
       200 application/zip with
             seg.nii.gz  - the label map (FreeSurfer label ids, 1 mm, same physical space as
                           the input; NOT the input's grid - the client resamples)
             vol.csv     - mri_synthseg's volumes table (mm3)
             log.txt     - mri_synthseg's stdout + stderr
       400 {"error"} empty / not gzip body, bad parameter
       409 {"error"} another scan is being segmented (one job at a time)
       500 {"error", "log"} mri_synthseg failed / produced no output
       504 {"error"} mri_synthseg took longer than SYNTHSEG_TIMEOUT seconds (killed)

Every job works in its own temporary folder, deleted afterwards whatever happens; nothing is
kept in the container. Settings (environment): SYNTHSEG_THREADS (default: all CPUs),
SYNTHSEG_TIMEOUT (default 3600 s), SYNTHSEG_PORT (8771), SYNTHSEG_HOST (0.0.0.0 inside the
container; the compose file is what keeps it on localhost), SYNTHSEG_CMD (mri_synthseg),
SYNTHSEG_MAX_MB (upload limit, default 1024), FS_LICENSE (optional, see README).
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HOST = os.environ.get("SYNTHSEG_HOST", "0.0.0.0")
PORT = int(os.environ.get("SYNTHSEG_PORT", "8771"))
CMD = os.environ.get("SYNTHSEG_CMD", "mri_synthseg")
TIMEOUT = int(os.environ.get("SYNTHSEG_TIMEOUT", "3600"))
MAX_BYTES = int(os.environ.get("SYNTHSEG_MAX_MB", "1024")) * 1024 * 1024


def _default_threads():
    v = (os.environ.get("SYNTHSEG_THREADS") or "").strip()
    try:
        n = int(v)
        if n > 0:
            return n
    except ValueError:
        pass
    return os.cpu_count() or 1


THREADS = _default_threads()
_job = threading.Lock()


def _cmd_path():
    if os.path.isfile(CMD):
        return CMD
    found = shutil.which(CMD)
    if found:
        return found
    home = os.environ.get("FREESURFER_HOME") or "/usr/local/freesurfer"
    p = os.path.join(home, "bin", CMD)
    return p if os.path.isfile(p) else None


def _version():
    home = os.environ.get("FREESURFER_HOME") or "/usr/local/freesurfer"
    for name in ("build-stamp.txt", "VERSION"):
        try:
            with open(os.path.join(home, name)) as f:
                return f.read().strip()
        except OSError:
            pass
    return os.environ.get("FS_VERSION", "unknown")


def _flag(q, name, default):
    v = (q.get(name) or [None])[0]
    if v is None or v == "":
        return default
    if v.lower() in ("1", "true", "yes", "on"):
        return True
    if v.lower() in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be 0 or 1")


def run_job(data, threads, parc=True, robust=True):
    """(status, content_type, body bytes). Caller holds _job."""
    cmd = _cmd_path()
    if not cmd:
        return 500, "application/json", json.dumps({"error": "mri_synthseg not found in the image"}).encode()
    work = tempfile.mkdtemp(prefix="synthseg-")
    try:
        inp, out, vol = (os.path.join(work, n) for n in ("in.nii.gz", "seg.nii.gz", "vol.csv"))
        with open(inp, "wb") as f:
            f.write(data)
        args = [cmd, "--i", inp, "--o", out, "--vol", vol, "--threads", str(threads), "--cpu"]
        if parc:
            args.append("--parc")
        if robust:
            args.append("--robust")
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT, cwd=work)
        except subprocess.TimeoutExpired:
            return 504, "application/json", json.dumps(
                {"error": f"mri_synthseg took longer than {TIMEOUT} s and was stopped"}).encode()
        log = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode != 0 or not os.path.isfile(out):
            return 500, "application/json", json.dumps(
                {"error": f"mri_synthseg failed (exit code {proc.returncode})",
                 "log": log[-4000:]}).encode()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:  # .nii.gz is already compressed
            z.write(out, "seg.nii.gz")
            if os.path.isfile(vol):
                z.write(vol, "vol.csv")
            z.writestr("log.txt", log)
        return 200, "application/zip", buf.getvalue()
    finally:
        shutil.rmtree(work, ignore_errors=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "MedVaultSynthSeg/1"

    def _send(self, status, ctype, body):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, obj):
        self._send(status, "application/json", json.dumps(obj).encode())

    def do_GET(self):
        if urlparse(self.path).path != "/health":
            return self._json(404, {"error": "not found"})
        lic = os.environ.get("FS_LICENSE") or ""
        self._json(200, {"ok": _cmd_path() is not None, "version": _version(),
                         "synthseg": _cmd_path(), "threads": THREADS, "busy": _job.locked(),
                         "license": bool(lic and os.path.isfile(lic))})

    def do_POST(self):
        u = urlparse(self.path)
        if u.path != "/segment":
            return self._json(404, {"error": "not found"})
        q = parse_qs(u.query)
        try:
            threads = int((q.get("threads") or [THREADS])[0] or THREADS)
            if threads < 1:
                raise ValueError("threads must be at least 1")
            parc, robust = _flag(q, "parc", True), _flag(q, "robust", True)
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError as e:
            return self._json(400, {"error": f"bad request: {e}"})
        if n <= 0:
            return self._json(400, {"error": "send the scan as a .nii.gz request body"})
        if n > MAX_BYTES:
            return self._json(400, {"error": "scan too large"})
        data = self.rfile.read(n)
        if data[:2] != b"\x1f\x8b":
            return self._json(400, {"error": "the body is not a .nii.gz (gzip) file"})
        if not _job.acquire(blocking=False):
            return self._json(409, {"error": "SynthSeg is busy with another scan; try again later"})
        try:
            status, ctype, body = run_job(data, threads, parc, robust)
        except Exception as e:  # never leave the client without an answer
            status, ctype, body = 500, "application/json", json.dumps({"error": str(e)}).encode()
        finally:
            _job.release()
        self._send(status, ctype, body)

    def log_message(self, fmt, *args):  # no file names / patient data in logs, just the line
        sys.stderr.write("synthseg: " + (fmt % args) + "\n")


def main():
    srv = ThreadingHTTPServer((HOST, PORT), Handler)  # /health answers while a job runs
    sys.stderr.write(f"synthseg: listening on {HOST}:{PORT}, {THREADS} threads, cmd {_cmd_path()}\n")
    srv.serve_forever()


if __name__ == "__main__":
    main()
