"""Tag snapshots for the PDF: the image a tag is on (or the nearest image of another date that
shows the mapped tag) windowed like the tag was created, with its outline / cut / point drawn in
the tag colour over a dark halo, plus orientation letters. Also the labelled structure at the
tag's point (labels.nii.gz from the 3D pipeline) for "Inside: ...".
"""
import io
import json
import logging
import threading
from collections import OrderedDict

import numpy as np
import SimpleITK as sitk
from PIL import Image, ImageDraw

from .. import imaging, volume3d
from ..compare import pairing, render as compare_render
from . import geometry, images

log = logging.getLogger("medvault.tags.render")

DEFAULT_COLOR = "#ef4444"
HALO = (0, 0, 0)
MAX_UPSCALE = 4.0

_lock = threading.Lock()
_labels = OrderedDict()  # (path, mtime_ns) -> (sitk image, {value: name})


def _rgb(color):
    c = str(color or "")
    if len(c) == 7 and c[0] == "#":
        try:
            return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))
        except ValueError:
            pass
    return tuple(int(DEFAULT_COLOR[i:i + 2], 16) for i in (1, 3, 5))


# ---- which image ---------------------------------------------------------------------------

def _pixel_display(tag):
    return {"mode": "full", "points": tag.get("pixel_outline") or [], "segments": [],
            "point": tag.get("pixel_point"), "dist_mm": None}


def _focus_rank(d):
    return (0 if d["mode"] in ("full", "intersection") else 1, d["dist_mm"] or 0.0)


def _own_index(geo, uid):
    """Viewer index of the image the tag was drawn on, when uid is the tag's own series and the
    tag remembers its SOP/frame (2D-drawn tags); else None."""
    if uid != geo.get("series_uid") or not geo.get("sop_instance_uid"):
        return None
    return images.index_of(uid, geo.get("sop_instance_uid"), geo.get("frame"))


def pick_image(geo, uid, require_on_image=False):
    """(image index, display) of the series image that best shows the tag-like dict geo (a tag,
    or a mapped copy with point_lps / outline_lps / plane_normal), or None.

    Several images can share a position (DWI b-values, echoes, phases): on the tag's own series
    the image it was drawn on wins among equally good ones. require_on_image skips "chip"
    displays (a point up to 10 mm off the image) — for a mapped spot that means the other scan
    doesn't reach it, and showing its nearest slice would mislead."""
    if geo.get("point_lps") is None:
        if geo.get("pixel_point") is None:
            return None
        i = images.index_of(uid, geo.get("sop_instance_uid"), geo.get("frame"))
        return None if i is None else (i, _pixel_display(geo))
    own = _own_index(geo, uid)
    best = None
    for i, g in enumerate(images.geoms(uid)):
        if g is None:
            continue
        d = geometry.display_on_image(geo, g)
        if d["mode"] == "none" or (require_on_image and d["mode"] == "chip"):
            continue
        f, dist = _focus_rank(d)
        rank = (f, dist, 0 if i == own else 1, i)
        if best is None or rank < best[0]:
            best = (rank, i, d)
    return None if best is None else (best[1], best[2])


def _letters(uid, i):
    g = geometry.image_geometry(uid, i)
    if g is None:
        return compare_render._patient_orientation(uid)
    d = np.column_stack([g["row"], g["col"], g["normal"]]).reshape(-1)
    return compare_render.letters_from_direction(d)


# ---- drawing -------------------------------------------------------------------------------

def _draw(img, display, color, scale):
    w, h = img.size
    lw = max(2, round(max(w, h) / 320))
    draw = ImageDraw.Draw(img)

    def xy(p):
        return ((p[0] + 0.5) * scale, (p[1] + 0.5) * scale)

    shapes = []
    pts = [xy(p) for p in display.get("points") or []]
    if len(pts) >= 2:
        shapes.append(("line", pts + [pts[0]]))
    for a, b in display.get("segments") or []:
        shapes.append(("line", [xy(a), xy(b)]))
    if display.get("point") is not None:
        shapes.append(("ring", xy(display["point"])))
    for halo in (True, False):
        for kind, v in shapes:
            fill, width = (HALO, lw + 4) if halo else (color, lw)
            if kind == "line":
                draw.line(v, fill=fill, width=width, joint="curve")
            else:
                r = lw * 4
                draw.ellipse([v[0] - r, v[1] - r, v[0] + r, v[1] + r], outline=fill, width=width)
                if not halo:
                    draw.ellipse([v[0] - lw, v[1] - lw, v[0] + lw, v[1] + lw], fill=fill)
    return img


def tag_snapshot(tag, series_uid=None, mapped=None, max_size=1024):
    """PNG bytes of the tag drawn on its image. With series_uid (another series), the tag's
    position there comes from `mapped` (mapping.map_tag's result; computed when omitted).
    Raises ValueError when no image of the series shows the tag."""
    uid = series_uid or tag["series_uid"]
    geo = tag
    if uid != tag["series_uid"]:
        if mapped is None:
            from . import mapping
            mapped = mapping.map_tag(tag, uid)
        if not mapped:
            raise ValueError("this tag is not shown on that series")
        geo = {**tag, "point_lps": mapped["point_lps"], "outline_lps": mapped["outline_lps"],
               "plane_normal": mapped.get("plane_normal")}
    # another date: only an image that really contains the mapped spot (not its nearest slice)
    hit = pick_image(geo, uid, require_on_image=uid != tag["series_uid"])
    if hit is None:
        raise ValueError("no image of that series shows this tag")
    i, display = hit
    png = imaging.render(uid, i, tag.get("preset") or "auto", None, "PNG",
                         tag.get("wc"), tag.get("ww"))
    img = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = img.size
    scale = min(max_size / max(w, h), MAX_UPSCALE)
    if abs(scale - 1) > 1e-6:
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.BICUBIC)
    _draw(img, display, _rgb(tag.get("color")), scale)
    compare_render.draw_markers(img, _letters(uid, i))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def scanner(uid):
    try:
        return pairing.scanner_label(imaging.get_index(uid).first)
    except Exception:
        return ""


# ---- nearby structure ----------------------------------------------------------------------

def _load_labels(uid):
    lp, jp = volume3d.labels_path(uid), volume3d.labels_json_path(uid)
    try:
        key = (str(lp), lp.stat().st_mtime_ns, jp.stat().st_mtime_ns)
    except OSError:
        return None
    with _lock:
        hit = _labels.get(key)
    if hit is None:
        img = sitk.ReadImage(str(lp))
        names = {int(k): str(v) for k, v in json.loads(jp.read_text(encoding="utf-8")).items()}
        hit = (img, names)
        with _lock:
            _labels[key] = hit
            while len(_labels) > 2:
                _labels.popitem(last=False)
    return hit


def nearby_structure(tag):
    """Name of the labelled structure at the tag's point (LPS), or None when there is no label
    map, the point is outside it / on background, or anything fails."""
    try:
        if not tag or tag.get("point_lps") is None:
            return None
        loaded = _load_labels(tag["series_uid"])
        if loaded is None:
            return None
        img, names = loaded
        p = [float(v) for v in tag["point_lps"]]
        idx = img.TransformPhysicalPointToIndex(p)
        if any(i < 0 or i >= n for i, n in zip(idx, img.GetSize())):
            return None
        v = int(img.GetPixel(*[int(i) for i in idx]))
        name = names.get(v) if v else None
        return name.replace("_", " ") if name else None
    except Exception:
        log.warning("nearby structure lookup failed", exc_info=True)
        return None
