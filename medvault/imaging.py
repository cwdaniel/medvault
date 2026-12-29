"""Turns a DICOM series into viewable PNG images.

A "series" becomes an ordered list of 2D images:
  * CT/MR stacks: one image per slice, sorted along the scan direction
  * X-rays: one image per file
  * Fluoroscopy (esophagram) cine loops: one image per frame
"""
import io
import logging
import threading
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

import numpy as np
import pydicom
from PIL import Image

from . import db

log = logging.getLogger("medvault.imaging")

try:  # pydicom 3
    from pydicom.pixels import apply_modality_lut
except ImportError:  # pydicom 2
    from pydicom.pixel_data_handlers.util import apply_modality_lut

# name -> (center, width). None = automatic.
PRESETS = {
    "auto": None,
    "soft": (40, 400),       # abdomen / pelvis soft tissue
    "liver": (60, 160),
    "bone": (400, 1800),
    "lung": (-600, 1500),
    "brain": (40, 80),
}

_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Series index (headers only, cached)
# ---------------------------------------------------------------------------

# In one file. The longest scans have some ten thousand; a damaged number can be anything.
MAX_FRAMES = 100_000


def _frames(ds):
    """How many images are in a file. A number that can't be right counts as 1."""
    try:
        n = int(ds.get("NumberOfFrames", 1) or 1)
    except Exception:
        return 1
    return n if 1 <= n <= MAX_FRAMES else 1


def read_headers(paths, in_use=None):
    """[(path, header)] of these images, without files that are none (any more). OSError if one can't be read just
    now, because a virus scanner or a backup has it open: without it, every image after it would be in another
    place. With a list for `in_use` those errors go in there, and the rest is still returned."""
    headers = []
    for p in paths:
        try:
            headers.append((p, pydicom.dcmread(str(p), stop_before_pixels=True, force=True)))
        except OSError as e:
            if type(e) is OSError and e.errno is None:
                continue        # pydicom's own, about a file that is cut short
            if in_use is None:
                raise
            in_use.append(e)
        except Exception:
            continue
    return headers


class SeriesIndex:
    def __init__(self, series_uid):
        s = db.one("SELECT * FROM series WHERE series_uid=?", (series_uid,))
        if not s:
            raise KeyError(series_uid)
        self.series_uid = series_uid
        self.dicom_uid = s["dicom_uid"]
        self.modality = s["modality"]
        self.in_use = []        # why some images are left out, if they are (see complete_index)
        self.entries, self.first = self.order(read_headers(Path(s["path"]).glob("*.dcm"), self.in_use))

    @classmethod
    def order(cls, headers):
        """The images of read_headers in the order they are shown, as [(path, frame_or_None)], and the first one's
        header. They needn't be in one folder yet: of a file only its name counts."""
        entries, heads = [], sorted(headers, key=lambda t: Path(t[0].name))
        heads.sort(key=lambda t: cls._sort_key(t[1], heads[0][1] if heads else None))
        for p, ds in heads:
            n = _frames(ds)
            if n > 1:
                entries.extend((p, f) for f in range(n))
            else:
                entries.append((p, None))
        return entries, heads[0][1] if heads else None

    @staticmethod
    def _sort_key(ds, ref):
        try:
            iop = [float(x) for x in ref.ImageOrientationPatient]
            normal = np.cross(iop[:3], iop[3:])
            pos = [float(x) for x in ds.ImagePositionPatient]
            return (0, float(np.dot(normal, pos)), int(ds.get("InstanceNumber", 0) or 0))
        except Exception:
            pass
        try:
            return (1, int(ds.get("InstanceNumber", 0) or 0), 0)
        except Exception:
            return (2, 0, 0)

    def __len__(self):
        return len(self.entries)


_index_cache = OrderedDict()
_forgotten = {}     # series_uid -> how many times


def get_index(series_uid):
    while True:
        with _lock:
            if series_uid in _index_cache:
                _index_cache.move_to_end(series_uid)
                return _index_cache[series_uid]
            before = _forgotten.get(series_uid)
        idx = SeriesIndex(series_uid)
        with _lock:
            if _forgotten.get(series_uid) != before:
                continue        # images came in while this was reading: some may be missing
            _index_cache[series_uid] = idx
            while len(_index_cache) > 20:
                _index_cache.popitem(last=False)
        return idx


def complete_index(series_uid):
    """The index with all of the images, for what is stored by an image's place. OSError if one can't be read just
    now. To look at a series the others are enough, so get_index goes without."""
    if get_index(series_uid).in_use:
        forget(series_uid)      # that was then
    idx = get_index(series_uid)
    if idx.in_use:
        raise OSError("One of the images can't be read just now. Try again later.") from idx.in_use[0]
    return idx


def forget(series_uid):
    """It has other images than before: read it again."""
    with _lock:
        _index_cache.pop(series_uid, None)
        _forgotten[series_uid] = _forgotten.get(series_uid, 0) + 1


# ---------------------------------------------------------------------------
# Pixel loading (small LRU — CT stacks can be hundreds of MB)
# ---------------------------------------------------------------------------

@lru_cache(maxsize=96)
def _load_file(path_str):
    ds = pydicom.dcmread(path_str, force=True)
    arr = ds.pixel_array
    color = int(ds.get("SamplesPerPixel", 1) or 1) == 3
    if not color:
        try:
            arr = apply_modality_lut(arr, ds)
        except Exception:
            pass
    arr = np.asarray(arr)
    meta = {
        "color": color,
        "invert": str(ds.get("PhotometricInterpretation", "")) == "MONOCHROME1",
        "wc": _first(ds.get("WindowCenter")),
        "ww": _first(ds.get("WindowWidth")),
        "frames": int(ds.get("NumberOfFrames", 1) or 1),
    }
    return arr, meta


def _first(v):
    if v is None:
        return None
    try:
        return float(v[0]) if hasattr(v, "__len__") and not isinstance(v, (str, bytes)) else float(v)
    except Exception:
        return None


def get_image(series_uid, i):
    """Return (2D float array or HxWx3 uint8, meta) for image i of a series."""
    idx = get_index(series_uid)
    if not idx.entries:
        raise IndexError("series has no images")
    i = max(0, min(i, len(idx.entries) - 1))
    path, frame = idx.entries[i]
    arr, meta = _load_file(str(path))
    if frame is not None and meta["frames"] > 1:
        arr = arr[frame]
    return arr, meta


def _window(arr, meta, preset, wc=None, ww=None):
    if meta["color"]:
        return np.asarray(arr, dtype=np.uint8)
    a = arr.astype(np.float32)
    win = (wc, ww) if (wc is not None and ww) else PRESETS.get(preset)
    if win is None:
        if meta["wc"] is not None and meta["ww"] and preset == "auto":
            c, w = meta["wc"], meta["ww"]
        else:
            lo, hi = np.percentile(a, (0.5, 99.5))
            c, w = (lo + hi) / 2, max(hi - lo, 1)
    else:
        c, w = win
    lo, hi = c - w / 2, c + w / 2
    out = np.clip((a - lo) / max(hi - lo, 1e-6), 0, 1) * 255
    out = out.astype(np.uint8)
    if meta["invert"]:
        out = 255 - out
    return out


def render(series_uid, i, preset="auto", max_size=None, fmt="PNG", wc=None, ww=None):
    arr, meta = get_image(series_uid, i)
    img = Image.fromarray(_window(arr, meta, preset, wc, ww))
    if max_size:
        img.thumbnail((max_size, max_size))
    buf = io.BytesIO()
    if fmt == "JPEG":
        img.convert("RGB").save(buf, "JPEG", quality=85)
    else:
        img.save(buf, "PNG", optimize=False)
    return buf.getvalue()


def window_for(series_uid, i, preset):
    """The (center, width) a preset resolves to on this image, for manual adjusting."""
    arr, meta = get_image(series_uid, i)
    if meta["color"]:
        return None
    win = PRESETS.get(preset)
    if win:
        return win
    if preset == "auto" and meta["wc"] is not None and meta["ww"]:
        return meta["wc"], meta["ww"]
    lo, hi = np.percentile(arr.astype(np.float32), (0.5, 99.5))
    return float((lo + hi) / 2), float(max(hi - lo, 1))


def default_preset(series):
    """Pick a sensible window for a series based on modality/description."""
    mod = (series.get("modality") or "").upper()
    desc = ((series.get("description") or "") + " " + (series.get("body_part") or "")).lower()
    if mod == "CT":
        if "lung" in desc or ("chest" in desc and "abd" not in desc):
            return "lung"
        if "bone" in desc:
            return "bone"
        if "head" in desc or "brain" in desc:
            return "brain"
        return "soft"
    return "auto"


def series_info(series_uid):
    idx = get_index(series_uid)
    ds = idx.first
    info = {"count": len(idx.entries)}
    if ds is not None:
        for k in ("SliceThickness", "PixelSpacing", "Manufacturer", "ManufacturerModelName",
                  "ContrastBolusAgent", "MagneticFieldStrength", "ProtocolName",
                  "ScanningSequence", "SequenceName", "EchoTime", "RepetitionTime"):
            v = ds.get(k)
            if v not in (None, ""):
                info[k] = str(v)
    return info


def pick_slices(n_total, k):
    """Evenly spaced indices, skipping the very ends (usually empty/partial)."""
    if n_total <= k:
        return list(range(n_total))
    lo, hi = int(n_total * 0.1), int(n_total * 0.9)
    if hi - lo < k:
        lo, hi = 0, n_total - 1
    return sorted(set(int(round(x)) for x in np.linspace(lo, hi, k)))
