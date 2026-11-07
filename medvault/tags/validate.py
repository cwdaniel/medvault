"""Request validation and response helpers shared by the tags and measure APIs."""
import math
import re

import numpy as np
from fastapi.responses import JSONResponse

from . import geometry
from .images import Bad as _Bad

MAX_RAW_OUTLINE = 2000
MAX_TITLE = 120
MAX_TEXT = 4000
_HEX = re.compile(r"#[0-9a-fA-F]{6}")
_NO_STORE = {"Cache-Control": "no-store"}


def _err(msg, status=400):
    return JSONResponse({"error": msg}, status, headers=_NO_STORE)


def _ok(obj):
    return JSONResponse(obj, headers=_NO_STORE)


def _guard(fn):
    try:
        return _ok(fn())
    except _Bad as e:
        return _err(str(e), e.status)
    except ValueError as e:
        return _err(str(e), 400)


def _num(v, what):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise _Bad(f"{what} must be numbers")
    return float(v)


def _vec(v, n, what):
    if not isinstance(v, (list, tuple)) or len(v) != n:
        raise _Bad(f"{what} must be a list of {n} numbers")
    return [_num(x, what) for x in v]


def _outline(v, n, what):
    if v is None or v == []:
        return None
    if not isinstance(v, list):
        raise _Bad(f"{what} must be a list of points")
    if len(v) > MAX_RAW_OUTLINE:
        raise _Bad(f"The outline has too many points (at most {MAX_RAW_OUTLINE})")
    pts = [_vec(p, n, what) for p in v]
    if len(pts) < 3:
        raise _Bad("An outline needs at least three points")
    return pts


def _inside(x, y, rows, cols):
    return -0.5 <= x <= cols - 0.5 and -0.5 <= y <= rows - 0.5


def _nearest_image(geoms, p):
    """(i, x, y, dist) of the geometric image whose plane is nearest to LPS point p."""
    best = None
    for i, g in enumerate(geoms):
        if g is None:
            continue
        d = float(np.dot(np.asarray(p) - np.asarray(g["origin"]), g["normal"]))
        if best is None or abs(d) < abs(best[3]):
            best = (i, *geometry.lps_to_pixel(g, p)[:2], d)
    return best


def _check_in_volume(geoms, p):
    hit = _nearest_image(geoms, p)
    if hit is None:
        raise _Bad("This series has no 3D position information")
    i, x, y, d = hit
    g = geoms[i]
    if abs(d) > g["half_tol"] * 1.01 + 1e-3 or not _inside(x, y, g["rows"], g["cols"]):
        raise _Bad("That spot is outside this scan")


def _check_all_in_volume(geoms, pts):
    """_check_in_volume for many points at once: the plane distances of every point to every
    image are one matrix product, so a few thousand outline points cost milliseconds rather
    than a Python loop over every slice per point."""
    idx = [i for i, g in enumerate(geoms) if g is not None]
    if not idx:
        raise _Bad("This series has no 3D position information")
    if not pts:
        return
    P = np.asarray(pts, float)
    O = np.asarray([geoms[i]["origin"] for i in idx], float)
    N = np.asarray([geoms[i]["normal"] for i in idx], float)
    d = np.einsum("pk,nk->pn", P, N) - np.einsum("nk,nk->n", O, N)[None, :]
    best = np.argmin(np.abs(d), axis=1)
    for k, j in enumerate(best):
        g = geoms[idx[j]]
        x, y = geometry.lps_to_pixel(g, pts[k])[:2]
        if abs(d[k, j]) > g["half_tol"] * 1.01 + 1e-3 or not _inside(x, y, g["rows"], g["cols"]):
            raise _Bad("That spot is outside this scan")


def _opt_text(body, key):
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise _Bad(f"{key} must be text")
    v = v.strip()
    limit = MAX_TITLE if key == "title" else MAX_TEXT
    if len(v) > limit:
        raise _Bad(f"{key} is too long (at most {limit} characters)")
    return v


def _color(body):
    """#rrggbb from the body (400 when malformed); None when absent."""
    v = _opt_text(body, "color")
    if v is None:
        return None
    if not _HEX.fullmatch(v):
        raise _Bad("color must be like #ff0000")
    return v.lower()
