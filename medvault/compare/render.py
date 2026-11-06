"""PNG rendering of a prepared comparison set (reads the Task 5 cache; never touches sources).

Display orientation: 3D/gridded arrays are canonical [z, y, x]; axial = arr[i],
coronal = flipud(arr[:, i, :]), sagittal = flipud(arr[:, :, i]). 2D stacks and X-rays keep the
reference's native orientation (rows = array rows), as imaging.render does. Every display slice
(both dates, aligned or not) is in the reference's pixel grid, so one pair of orientation letters
(left edge, top edge) describes every pane of a set and plane; side_png / overlay_png draw them
unless markers=False.

`series_uid` may be the set's reference uid or a member (earlier) uid. Each member cache holds its
own copy of the reference arrays, so the reference side is read from `earlier_uid`'s cache
(default: the first ready member)."""
import functools
import io
import json
from pathlib import Path

import numpy as np
import SimpleITK as sitk
from PIL import Image, ImageDraw, ImageFont

from .. import imaging
from . import store
from .prepare import cache_dir
from .register import inplane_slice
from .volume import apply_anchors, build_anchors

_META = {"color": False, "invert": False, "wc": None, "ww": None}


# ---- cache access ------------------------------------------------------------------------------

def _set(set_id):
    s = store.get_set(set_id)
    if not s:
        raise ValueError("comparison set not found")
    return s


def _member(s, uid=None):
    ms = s["members"]
    if uid is not None:
        for m in ms:
            if m["series_uid"] == uid:
                if m["status"] != "ready":
                    raise ValueError("series not prepared for comparison")
                return m
        raise ValueError("series is not part of this comparison")
    for m in ms:
        if m["status"] == "ready":
            return m
    raise ValueError("series not prepared for comparison")


def _member_for(s, series_uid, earlier_uid):
    """The member whose cache serves this request: the earlier series itself, or (for the
    reference) earlier_uid / the first ready member."""
    if series_uid == s["reference_series_uid"]:
        return _member(s, earlier_uid)
    return _member(s, series_uid)


def _load(d, name):
    return np.load(d / name, mmap_mode="r")


def _info(m):
    return m.get("info") or {}


def _clamp(i, n):
    return int(min(max(int(i), 0), max(n - 1, 0)))


def _orient(vol, plane, i):
    """One display slice of a canonical [z,y,x] volume."""
    if vol.ndim == 2:
        return np.asarray(vol)
    if plane in ("axial", "image"):
        return np.asarray(vol[i])
    if plane == "coronal":
        return np.flipud(np.asarray(vol[:, i, :]))
    return np.flipud(np.asarray(vol[:, :, i]))


def _axis_len(vol, plane):
    if vol.ndim == 2:
        return 1
    return vol.shape[{"axial": 0, "coronal": 1, "sagittal": 2}.get(plane, 0)]


def _img(arr, geom):
    im = sitk.GetImageFromArray(np.ascontiguousarray(arr, dtype=np.float32))
    im.SetOrigin(geom["origin"])
    im.SetSpacing(geom["spacing"])
    im.SetDirection(geom["direction"])
    return im


def _apply_match(arr, match):
    """Quantile mapping exactly as volume.match_intensity (same anchors, incl. the global
    min/max outer anchors when match.json has them)."""
    mx, rx = build_anchors(match["moving_quantiles"], match["reference_quantiles"],
                           match.get("moving_range"), match.get("reference_range"))
    return apply_anchors(arr, mx, rx)


@functools.lru_cache(maxsize=4)
def _stack(path, stamp, with_match):
    """(ref image, earlier image [histogram-matched if with_match], transform, slice map) of a 2D
    stack member; keyed on tx.tfm's mtime so a re-prepare invalidates it."""
    d = Path(path)
    ref = _img(np.load(d / "ref_n4.npy"), json.loads((d / "ref_geom.json").read_text()))
    mov_arr = np.load(d / "mov_n4.npy")
    if with_match and (d / "match.json").exists():
        mov_arr = _apply_match(mov_arr, json.loads((d / "match.json").read_text()))
    mov = _img(mov_arr, json.loads((d / "mov_geom.json").read_text()))
    tx = sitk.ReadTransform(str(d / "tx.tfm"))
    sm = json.loads((d / "slice_map.json").read_text())
    return ref, mov, tx, sm


def _stack_ctx(d, with_match):
    return _stack(str(d), (d / "tx.tfm").stat().st_mtime_ns, with_match)


# ---- slices ------------------------------------------------------------------------------------

def _ref_slice(d, m, plane, i, normalized):
    if _info(m).get("dims") == "2d":
        return np.asarray(_load(d, "ref_n4.npy")[i]).astype(np.float32)
    vol = _load(d, "ref_norm.npy" if normalized else "ref_raw.npy")
    return _orient(vol, plane, i).astype(np.float32)


def _mask_slice(d, m, plane, i):
    mk = _load(d, "ref_mask.npy")
    if _info(m).get("dims") == "2d":
        return np.asarray(mk[i]) > 0
    return _orient(mk, plane, i) > 0


def _earlier_slice(d, m, plane, i, aligned, normalized):
    if _info(m).get("dims") == "2d":
        ref, mov, tx, sm = _stack_ctx(d, bool(normalized))
        return inplane_slice(ref, mov, tx, i, sm[i]["earlier_index"], aligned)
    name = f"mov_{'aligned' if aligned else 'unaligned'}_{'norm' if normalized else 'raw'}.npy"
    return _orient(_load(d, name), plane, i).astype(np.float32)


def _resolve(set_id, member, plane, index):
    """(cache dir, clamped index) for a member; ValueError if the plane isn't available."""
    info = _info(member)
    if _set(set_id)["kind"] == "adc" and "adc_units" not in info:
        raise ValueError("this ADC comparison was prepared by an older MedVault that did not "
                         "unify ADC units; prepare it again")
    if plane not in (info.get("planes") or []):
        raise ValueError(f"plane {plane!r} is not available for this series")
    d = cache_dir(set_id, member["series_uid"], info)
    if info.get("dims") == "2d":
        n = int((info.get("n") or {}).get(plane, 1))
    else:
        n = _axis_len(_load(d, "ref_mask.npy"), plane)
    return d, _clamp(index, n)


def side_array(set_id, series_uid, plane, index, aligned=True, normalized=True, *, earlier_uid=None):
    """2D float32 display slice. series_uid == the set's reference -> the reference slice (read
    from earlier_uid's cache); otherwise that earlier member's slice, aligned or not, brightness
    matched or not. For 2D stacks `normalized=False` means no histogram matching only (the N4 bias
    correction stays, since only bias-corrected arrays are cached); 3D/X-ray use the raw arrays."""
    s = _set(set_id)
    m = _member_for(s, series_uid, earlier_uid)
    d, i = _resolve(set_id, m, plane, index)
    if series_uid == s["reference_series_uid"]:
        return _ref_slice(d, m, plane, i, normalized)
    return _earlier_slice(d, m, plane, i, aligned, normalized)


# ---- windows and PNGs --------------------------------------------------------------------------

ADC_WINDOW = (0.0, 2000.0)  # x10^-6 mm2/s (prepare stores all ADC in this unit); standard brain range


def shared_window(set_id, earlier_uid, plane, index, normalized) -> tuple:
    """(center, width) shared by both sides: 0.5-99.5 percentile of the reference slice inside its
    mask. ADC: the fixed 0..2000 x10^-6 mm2/s (0-2.0 x10^-3 mm2/s)."""
    s = _set(set_id)
    m = _member(s, earlier_uid)
    d, i = _resolve(set_id, m, plane, index)
    if s["kind"] == "adc":
        lo, hi = ADC_WINDOW
    else:
        ref = _ref_slice(d, m, plane, i, normalized)
        mask = _mask_slice(d, m, plane, i)
        lo, hi = np.percentile(ref[mask] if mask.any() else ref.ravel(), (0.5, 99.5))
    return float((lo + hi) / 2), float(max(hi - lo, 1e-6))


@functools.lru_cache(maxsize=16)
def _sigma_cached(path, stamp, dims):
    d = Path(path)
    vol = _load(d, "ref_n4.npy" if dims == "2d" else "ref_norm.npy")
    mask = _load(d, "ref_mask.npy") > 0
    sel = np.asarray(vol)[mask] if mask.any() else np.asarray(vol).ravel()
    sigma = float(np.std(sel))
    return sigma if sigma > 1e-6 else 1.0


def _sigma(d, m):
    """Std of the reference over its whole head mask (volume-wide, constant while scrolling)."""
    return _sigma_cached(str(d), (d / "ref_mask.npy").stat().st_mtime_ns, _info(m).get("dims"))


def _gray(arr, wc, ww):
    return imaging._window(arr, _META, "auto", wc, ww)


# ---- orientation letters -----------------------------------------------------------------------

_AXIS_LETTERS = (("R", "L"), ("A", "P"), ("I", "S"))  # LPS: (negative, positive) per x, y, z
# canonical 1 mm LPS grid (3D pairs): axial = arr[i]; coronal/sagittal are flipped up-down
_CANONICAL = {"axial": ("R", "A"), "coronal": ("R", "S"), "sagittal": ("A", "S")}
# PatientOrientation letter -> the letter of the opposite edge (H = head / S, F = feet / I)
_OPPOSITE = {"L": "R", "R": "L", "A": "P", "P": "A", "H": "I", "F": "S"}


def _toward(vec, sign=1.0):
    """LPS letter of the dominant axis of sign*vec (+x L / -x R, +y P / -y A, +z S / -z I)."""
    v = sign * np.asarray(vec, float)
    a = int(np.argmax(np.abs(v)))
    return _AXIS_LETTERS[a][1 if v[a] > 0 else 0]


def letters_from_direction(direction):
    """(left, top) letters of an image whose array columns run along direction column 0 and rows
    along column 1 (sitk row-major 3x3 direction): each edge shows where the opposite way points."""
    d = np.asarray(direction, float).reshape(3, 3)
    return _toward(d[:, 0], -1.0), _toward(d[:, 1], -1.0)


def _patient_orientation(series_uid):
    """(left, top) from an X-ray's PatientOrientation (row direction, column direction): the left
    edge is opposite the row direction, the top edge opposite the column direction."""
    try:
        po = getattr(imaging.get_index(series_uid).first, "PatientOrientation", None)
        row, col = str(po[0]).strip().upper(), str(po[1]).strip().upper()
        return _OPPOSITE[row[0]], _OPPOSITE[col[0]]
    except Exception:
        return None


def orientation_letters(set_id, plane, earlier_uid=None):
    """(left, top) letters of this set's display in `plane`, or None when the geometry doesn't say
    (an X-ray without PatientOrientation)."""
    s = _set(set_id)
    m = _member(s, earlier_uid)
    info = _info(m)
    if info.get("dims") == "3d":
        return _CANONICAL.get(plane)
    d, _ = _resolve(set_id, m, plane, 0)
    try:
        direction = json.loads((d / "ref_geom.json").read_text())["direction"]
    except (OSError, ValueError, KeyError):
        direction = None
    if direction is not None and len(direction) == 9:
        return letters_from_direction(direction)
    return _patient_orientation(s["reference_series_uid"])  # 2D X-ray: no direction cosines


def draw_markers(img, letters):
    """Draw the (left, top) orientation letters on a PIL image in place: white with a dark
    outline, so they read on black and in greyscale print. Returns the image."""
    if not letters:
        return img
    w, h = img.size
    size = max(10, round(min(w, h) * 0.06))
    font = ImageFont.load_default(size=size)
    draw = ImageDraw.Draw(img)
    if img.mode == "L":
        white, black = 255, 0
    elif img.mode == "RGBA":
        white, black = (255, 255, 255, 255), (0, 0, 0, 255)
    else:
        white, black = (255, 255, 255), (0, 0, 0)
    pad = max(3, size // 3)
    stroke = max(1, size // 7)
    left, top = letters
    draw.text((pad, h / 2), left, font=font, anchor="lm", fill=white, stroke_width=stroke,
              stroke_fill=black)
    draw.text((w / 2, pad), top, font=font, anchor="mt", fill=white, stroke_width=stroke,
              stroke_fill=black)
    return img


def _png(img, max_size=None, letters=None):
    if max_size:
        img.thumbnail((max_size, max_size))
    draw_markers(img, letters)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _own_window(arr, mask):
    """0.5-99.5 percentile window of a pane's own slice over the head region inside its own
    non-zero field of view (resampling pads with 0 outside the scan); falls back to the non-zero
    region, then the whole slice."""
    nz = arr != 0
    vals = arr[mask & nz]
    if vals.size < 16:
        vals = arr[nz] if nz.any() else arr.ravel()
    lo, hi = np.percentile(vals, (0.5, 99.5))
    return float((lo + hi) / 2), float(max(hi - lo, 1e-6))


def _pane_window(s, m, series_uid, arr, plane, index, normalized, wc, ww):
    if wc is not None and ww:
        return wc, ww
    if not normalized and s["kind"] != "adc" and series_uid != s["reference_series_uid"]:
        d, i = _resolve(s["id"], m, plane, index)
        return _own_window(arr, _mask_slice(d, m, plane, i))  # raw: the earlier scan's own range
    # normalized (or ADC, or the reference pane): the reference slice's window, inside its mask
    return shared_window(s["id"], m["series_uid"], plane, index, normalized)


def pane_window(set_id, series_uid, plane, index, aligned, normalized, wc=None, ww=None, *,
                earlier_uid=None) -> tuple:
    """(center, width) side_png uses for this pane. normalized=1 (and ADC): both panes share
    the reference slice's window. normalized=0 without wc/ww: each pane gets its own auto
    window (the reference: its slice inside its mask, i.e. the same as shared_window)."""
    s = _set(set_id)
    m = _member_for(s, series_uid, earlier_uid)
    arr = side_array(set_id, series_uid, plane, index, aligned, normalized,
                     earlier_uid=m["series_uid"])
    return _pane_window(s, m, series_uid, arr, plane, index, normalized, wc, ww)


def side_png(set_id, series_uid, plane, index, aligned, normalized, wc=None, ww=None,
             max_size=None, *, earlier_uid=None, markers=True) -> bytes:
    """Greyscale PNG of one side, windowed as pane_window: with brightness matching on both
    sides use the reference slice's window, so they are directly comparable; in raw mode each
    pane is auto-windowed on its own values. markers: draw the orientation letters."""
    s = _set(set_id)
    m = _member_for(s, series_uid, earlier_uid)
    arr = side_array(set_id, series_uid, plane, index, aligned, normalized,
                     earlier_uid=m["series_uid"])
    wc, ww = _pane_window(s, m, series_uid, arr, plane, index, normalized, wc, ww)
    letters = orientation_letters(set_id, plane, m["series_uid"]) if markers else None
    return _png(Image.fromarray(_gray(arr, wc, ww)), max_size, letters)


# ---- difference, overlay, slice info -----------------------------------------------------------

def _diverging(t):
    """t in [-1, 1] -> RGB uint8: -1 blue, 0 white, +1 red."""
    t = np.clip(t, -1, 1)
    neg, pos = np.clip(-t, 0, 1), np.clip(t, 0, 1)
    r = 255 * (1 - neg * 0.78)
    g = 255 * (1 - neg * 0.5 - pos * 0.78)
    b = 255 * (1 - pos * 0.78 - neg * 0.1)
    return np.stack([r, g, b], -1).round().astype(np.uint8)


DIFF_DEAD_ZONE = 0.1  # |t| below this is fully transparent


def _diff_alpha(t):
    """Opacity of the difference colour: 0 inside the dead-zone |t| < 0.1 (so tiny differences
    don't wash a faint tint over all tissue and unchanged anatomy shows through), then rising
    linearly to 85% at |t| = 1."""
    a = np.abs(np.asarray(t, np.float64))
    ramp = np.minimum(1.0, np.maximum(a - DIFF_DEAD_ZONE, 0.0) / (1.0 - DIFF_DEAD_ZONE))
    return np.where(a < DIFF_DEAD_ZONE, 0.0, np.rint(255 * 0.85 * ramp))


def diff_png(set_id, earlier_uid, plane, index) -> bytes:
    """Signed (newer - older) / sigma of the reference inside its mask, clipped to +-3 (ADC: the
    difference in x10^-3 mm2/s clipped to +-1). Blue = older brighter, red = newer brighter,
    transparent outside the head mask."""
    s = _set(set_id)
    m = _member(s, earlier_uid)
    d, i = _resolve(set_id, m, plane, index)
    new = _ref_slice(d, m, plane, i, True)
    old = _earlier_slice(d, m, plane, i, True, True)
    mask = _mask_slice(d, m, plane, i)
    diff = new.astype(np.float64) - old
    if s["kind"] == "adc":  # x10^-6 -> x10^-3 mm2/s, clipped to +-1.0
        t = np.clip(diff / 1000.0, -1.0, 1.0)
    else:
        t = np.clip(diff / _sigma(d, m), -3, 3) / 3
    alpha = np.where(mask, _diff_alpha(t), 0).astype(np.uint8)
    rgba = np.dstack([_diverging(t), alpha])
    return _png(Image.fromarray(rgba, "RGBA"))


def overlay_png(set_id, earlier_uid, plane, index, alpha, wc=None, ww=None, aligned=True,
                normalized=True, max_size=None, markers=True) -> bytes:
    """Newer image with the older blended on top at `alpha` (greyscale), each date exactly as
    side_png shows it for these aligned / normalized settings (raw mode windows each date on its
    own values, like the side-by-side panes)."""
    s = _set(set_id)
    m = _member(s, earlier_uid)
    ref_uid = s["reference_series_uid"]
    new_a = side_array(set_id, ref_uid, plane, index, aligned, normalized, earlier_uid=earlier_uid)
    old_a = side_array(set_id, earlier_uid, plane, index, aligned, normalized)
    new = _gray(new_a, *_pane_window(s, m, ref_uid, new_a, plane, index, normalized, wc, ww))
    old = _gray(old_a, *_pane_window(s, m, earlier_uid, old_a, plane, index, normalized, wc, ww))
    a = float(min(max(alpha, 0.0), 1.0))
    blend = np.rint(new.astype(np.float32) * (1 - a) + old.astype(np.float32) * a)
    letters = orientation_letters(set_id, plane, earlier_uid) if markers else None
    return _png(Image.fromarray(blend.astype(np.uint8)), max_size, letters)


def slice_info(set_id, earlier_uid, plane, index) -> dict:
    """{earlier_index, offset_mm, warn}; for 2D stacks straight from slice_map.json (warn is True
    for clamped / off-plane slices), for 3D/X-ray the same index with zero offset."""
    m = _member(_set(set_id), earlier_uid)
    d, i = _resolve(set_id, m, plane, index)
    if _info(m).get("dims") == "2d":
        r = json.loads((d / "slice_map.json").read_text())[i]
        return {"earlier_index": int(r["earlier_index"]), "offset_mm": float(r["offset_mm"]),
                "warn": bool(r["warn"])}
    return {"earlier_index": i, "offset_mm": 0, "warn": False}
