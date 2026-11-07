"""A measurement drawn on the 2D image it lies on (for the PDF when there is no capture):
the image windowed automatically, the lines / outline / seed in the measurement colour over a
dark halo (tags.render drawing), plus orientation letters."""
import io

from PIL import Image

from .. import imaging
from ..compare import render as compare_render
from ..tags import images, render as tag_render
from . import api, compute

_LINES = {"ruler": [(0, 1)], "diameters": [(0, 1), (2, 3)], "angle": [(0, 1), (1, 2)]}


def _drawing(kind, display):
    """tag_render._draw input from a "full" display: segments for line kinds, the outline for
    areas, the seed ring for a grown volume."""
    pts = display.get("points") or []
    if kind in _LINES:
        return {"points": [], "segments": [[pts[a], pts[b]] for a, b in _LINES[kind]],
                "point": None}
    if kind == "volume_grow":
        return {"points": [], "segments": [], "point": display.get("point")}
    return {"points": pts, "segments": [], "point": None}


def pick_image(m):
    """(image index, display) of the image the measurement lies on in full, or None (a 3D-only
    measurement, or its image is gone)."""
    uid = m["series_uid"]
    if m.get("points_lps") is None:
        i = images.index_of(uid, m.get("sop_instance_uid"), m.get("frame"))
        if i is None:
            return None
        return i, {"mode": "full", "points": m.get("pixel_points") or [], "point": None}
    best = None
    for i, g in enumerate(images.geoms(uid)):
        if g is None:
            continue
        d = api._display(m, uid, i, g)
        if not d or d["mode"] != "full":
            continue
        if m["kind"] == "volume_grow" and d.get("point") is None:
            continue
        rank = (d.get("dist_mm") or 0.0, i)
        if best is None or rank < best[0]:
            best = (rank, i, d)
    return None if best is None else (best[1], best[2])


def measurement_snapshot(m, max_size=1024):
    """PNG bytes of the measurement on its image; ValueError when it lies on no image plane."""
    if m["kind"] not in (*compute.KINDS, *compute.VOLUME_KINDS):
        raise ValueError("unknown measurement kind")
    hit = pick_image(m)
    if hit is None:
        raise ValueError("this measurement does not lie on one image")
    i, display = hit
    uid = m["series_uid"]
    png = imaging.render(uid, i, "auto", None, "PNG")
    img = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = img.size
    scale = min(max_size / max(w, h), tag_render.MAX_UPSCALE)
    if abs(scale - 1) > 1e-6:
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BICUBIC)
    tag_render._draw(img, _drawing(m["kind"], display), tag_render._rgb(m.get("color")), scale)
    compare_render.draw_markers(img, tag_render._letters(uid, i))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()

