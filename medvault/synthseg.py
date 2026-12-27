"""Detailed brain-structure map (FreeSurfer SynthSeg) for the 3D view.

SynthSeg runs in a local Docker service (docker/synthseg, `docker compose up -d synthseg`, published on
127.0.0.1:8771 only - the scan never leaves this PC). See docker/synthseg/server.py for the
protocol: POST /segment with the .nii.gz body returns a zip with seg.nii.gz + vol.csv.

Files, under results/<_safe(uid)>/ next to volume.nii.gz:
  * synthseg_labels.nii.gz - one integer per region (see ids below) ON THE SERVED
                             volume.nii.gz GRID (same size, origin, spacing, direction)
  * synthseg_labels.json   - {"<id>": "<plain name>"} for the ids present in that map
  * synthseg_volumes.json  - {"structures": [...], "lobes": [...], "csv": {...}, "source"}
  * synthseg_meta.json     - {"stamp": volume.json stamp the labels were made from, "version"}

Geometry: the input is exactly the served volume.nii.gz (volume3d.ensure_volume). SynthSeg
returns its labels at 1 mm isotropic in the input's PHYSICAL space (its own grid, possibly
cropped / reoriented). We resample that map onto the volume.nii.gz grid in physical space -
identity transform, nearest neighbour (labels are never blended) - and check the result has
exactly the reference geometry before writing it. Volumes are measured on SynthSeg's own 1 mm
map, before resampling, so a coarse MR grid doesn't distort them.

Label ids in synthseg_labels.nii.gz:
  * FreeSurfer ids are kept for the non-cortical structures (FreeSurferColorLUT.txt numbers:
    4 = Left lateral ventricle, 10 = Left thalamus, 16 = Brainstem, ...).
  * With --parc SynthSeg splits the cortex into the 68 Desikan-Killiany parcels
    (1001-1035 left, 2001-2035 right). The 3D view wants one region per lobe, so those are
    grouped into lobes per hemisphere: 101-106 left, 201-206 right
    (frontal, parietal, temporal, occipital, cingulate, insula) - DK_LOBE below.
  * Without --parc the cortex stays 3 / 42 (Left / Right cerebral cortex).
Colours (colors()): FreeSurfer's standard LUT colours for the FreeSurfer ids (what any
FreeSurfer viewer shows), one fixed colour per lobe; they are NOT analysis.label_palette,
because these ids are a different numbering from TotalSegmentator's labels.nii.gz.
"""
import csv
import io
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
import zipfile

import numpy as np

from . import config, db, volume3d
from .importer import _safe

log = logging.getLogger("medvault.synthseg")

SOURCE = "SynthSeg (FreeSurfer 8.2)"
START_MSG = "Start the SynthSeg service: docker compose up -d synthseg"

# ---------------------------------------------------------------------------
# names, lobes, colours
# ---------------------------------------------------------------------------

# SynthSeg 2.0 output labels (FreeSurfer LUT ids) -> plain name, group, LUT colour.
# Source: FreeSurfer's FreeSurferColorLUT.txt and the SynthSeg label list
# (https://surfer.nmr.mgh.harvard.edu/fswiki/SynthSeg).
_FLUID, _DEEP, _WM, _CTX, _CB, _STEM = ("fluid space (CSF)", "deep grey matter", "white matter",
                                        "cortex", "cerebellum", "brainstem")
_SIDED = {  # left id: (name without side, group, colour); right id = FreeSurfer's counterpart
    2: ("cerebral white matter", _WM, (245, 245, 245)),
    3: ("cerebral cortex", _CTX, (205, 62, 78)),
    4: ("lateral ventricle", _FLUID, (120, 18, 134)),
    5: ("inferior lateral ventricle", _FLUID, (196, 58, 250)),
    7: ("cerebellum white matter", _CB, (220, 248, 164)),
    8: ("cerebellum cortex", _CB, (230, 148, 34)),
    10: ("thalamus", _DEEP, (0, 118, 14)),
    11: ("caudate", _DEEP, (122, 186, 220)),
    12: ("putamen", _DEEP, (236, 13, 176)),
    13: ("pallidum", _DEEP, (12, 48, 255)),
    17: ("hippocampus", _DEEP, (220, 216, 20)),
    18: ("amygdala", _DEEP, (103, 255, 255)),
    26: ("accumbens", _DEEP, (255, 165, 0)),
    28: ("ventral diencephalon", _DEEP, (165, 42, 42)),
}
_RIGHT_OF = {2: 41, 3: 42, 4: 43, 5: 44, 7: 46, 8: 47, 10: 49, 11: 50, 12: 51, 13: 52,
             17: 53, 18: 54, 26: 58, 28: 60}
_MIDLINE = {
    14: ("3rd ventricle", _FLUID, (204, 182, 142)),
    15: ("4th ventricle", _FLUID, (42, 204, 164)),
    16: ("Brainstem", _STEM, (119, 159, 176)),
    24: ("CSF (fluid around the brain)", _FLUID, (60, 60, 60)),
}

FS_LABELS = {}  # id -> (name, group, colour)
for _l, (_n, _g, _c) in _SIDED.items():
    FS_LABELS[_l] = (f"Left {_n}", _g, _c)
    FS_LABELS[_RIGHT_OF[_l]] = (f"Right {_n}", _g, _c)
FS_LABELS.update(_MIDLINE)

LOBES = ("frontal", "parietal", "temporal", "occipital", "cingulate", "insula")
_LOBE_NAME = {"frontal": "frontal lobe", "parietal": "parietal lobe", "temporal": "temporal lobe",
              "occipital": "occipital lobe", "cingulate": "cingulate gyrus", "insula": "insula"}
_LOBE_COLOUR = {"frontal": (220, 90, 80), "parietal": (90, 160, 220), "temporal": (110, 190, 90),
                "occipital": (230, 190, 60), "cingulate": (200, 120, 210), "insula": (240, 140, 60)}
LEFT_LOBE_BASE, RIGHT_LOBE_BASE = 101, 201

# Desikan-Killiany parcel (FreeSurfer id = 1000 + n left, 2000 + n right) -> lobe.
# Grouping as in FreeSurfer's lobe mapping, https://surfer.nmr.mgh.harvard.edu/fswiki/CorticalParcellation
# (and `mri_annotation2label --lobesStrict`): cingulate and insula kept as their own regions;
# parahippocampal / entorhinal / temporal pole in the temporal lobe. Paracentral spans the
# frontal and parietal lobes (it holds the ends of the pre- and postcentral gyri); like that
# mapping it is counted as frontal here.
# Parcel numbers and names from FreeSurferColorLUT.txt (ctx-lh-*). n = 4 (corpus callosum) is
# not a cortical parcel and SynthSeg never outputs it.
DK_LOBE = {
    1: ("bankssts", "temporal"),
    2: ("caudalanteriorcingulate", "cingulate"),
    3: ("caudalmiddlefrontal", "frontal"),
    5: ("cuneus", "occipital"),
    6: ("entorhinal", "temporal"),
    7: ("fusiform", "temporal"),
    8: ("inferiorparietal", "parietal"),
    9: ("inferiortemporal", "temporal"),
    10: ("isthmuscingulate", "cingulate"),
    11: ("lateraloccipital", "occipital"),
    12: ("lateralorbitofrontal", "frontal"),
    13: ("lingual", "occipital"),
    14: ("medialorbitofrontal", "frontal"),
    15: ("middletemporal", "temporal"),
    16: ("parahippocampal", "temporal"),
    17: ("paracentral", "frontal"),
    18: ("parsopercularis", "frontal"),
    19: ("parsorbitalis", "frontal"),
    20: ("parstriangularis", "frontal"),
    21: ("pericalcarine", "occipital"),
    22: ("postcentral", "parietal"),
    23: ("posteriorcingulate", "cingulate"),
    24: ("precentral", "frontal"),
    25: ("precuneus", "parietal"),
    26: ("rostralanteriorcingulate", "cingulate"),
    27: ("rostralmiddlefrontal", "frontal"),
    28: ("superiorfrontal", "frontal"),
    29: ("superiorparietal", "parietal"),
    30: ("superiortemporal", "temporal"),
    31: ("supramarginal", "parietal"),
    32: ("frontalpole", "frontal"),
    33: ("temporalpole", "temporal"),
    34: ("transversetemporal", "temporal"),
    35: ("insula", "insula"),
}


def lobe_id(side, lobe):
    return (LEFT_LOBE_BASE if side == "left" else RIGHT_LOBE_BASE) + LOBES.index(lobe)


LABELS = dict(FS_LABELS)  # output id -> (name, group, colour)
for _lobe in LOBES:
    for _side in ("left", "right"):
        LABELS[lobe_id(_side, _lobe)] = (f"{_side.title()} {_LOBE_NAME[_lobe]}", "cortex lobe",
                                         _LOBE_COLOUR[_lobe])
LOBE_IDS = {i for i in LABELS if i >= LEFT_LOBE_BASE}


def _lut():
    """FreeSurfer id -> our id (0 = dropped), as an array indexed by FreeSurfer id."""
    lut = np.zeros(2036, np.uint8)
    for i in FS_LABELS:
        lut[i] = i
    for hemi, side, ctx in ((1000, "left", 3), (2000, "right", 42)):
        for n in range(0, 36):  # parcels outside the DK table: plain cortex of that side
            lut[hemi + n] = ctx
        for n, (_, lobe) in DK_LOBE.items():
            lut[hemi + n] = lobe_id(side, lobe)
    return lut


LUT = _lut()


def remap(arr):
    """FreeSurfer label array -> our ids (uint8). Unknown ids become 0 (logged)."""
    a = np.asarray(arr).astype(np.int64)
    bad = (a < 0) | (a >= LUT.size)
    out = LUT[np.where(bad, 0, a)]
    unknown = np.unique(a[(bad | (out == 0)) & (a != 0)])
    if unknown.size:
        log.warning("SynthSeg ids not mapped (dropped): %s", unknown[:20].tolist())
    return out


def names(ids):
    return {str(int(i)): LABELS[int(i)][0] for i in sorted(set(int(x) for x in ids)) if int(i) in LABELS}


def colors(ids):
    """{"<id>": [r, g, b]} for the given ids (FreeSurfer LUT colours; one colour per lobe)."""
    return {str(int(i)): list(LABELS[int(i)][2]) for i in sorted(set(int(x) for x in ids))
            if int(i) in LABELS}


# ---------------------------------------------------------------------------
# files
# ---------------------------------------------------------------------------

def _dir(uid):
    return config.RESULTS_DIR / _safe(uid)


def labels_path(uid):
    return _dir(uid) / "synthseg_labels.nii.gz"


def labels_json_path(uid):
    return _dir(uid) / "synthseg_labels.json"


def volumes_path(uid):
    return _dir(uid) / "synthseg_volumes.json"


def meta_path(uid):
    return _dir(uid) / "synthseg_meta.json"


def _volume_stamp(uid):
    try:
        return json.loads((_dir(uid) / "volume.json").read_text())
    except (OSError, ValueError):
        return None


def has_labels(uid):
    return labels_path(uid).exists() and labels_json_path(uid).exists()


def labels_current(uid):
    """True when the brain map exists, was made from the volume.nii.gz that is served now (its
    stamp), that volume still matches the DICOMs, and the map is on its grid. Builds nothing."""
    row = db.one("SELECT * FROM series WHERE series_uid=?", (uid,))
    if not row or not has_labels(uid):
        return False
    try:
        vol = _dir(uid) / "volume.nii.gz"
        stamp = _volume_stamp(uid)
        if not vol.exists() or stamp is None or stamp != volume3d._series_stamp(row):
            return False
        if json.loads(meta_path(uid).read_text()).get("stamp") != stamp:
            return False
        return volume3d._same_grid(volume3d._info(labels_path(uid)), volume3d._info(vol))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# eligibility + service
# ---------------------------------------------------------------------------

_BRAIN = re.compile(r"brain|head|cerebr|neuro|cran|skull", re.I)


def is_brain(row):
    """A brain study: the study description, body part or series description says brain/head,
    or TotalSegmentator's total_mr map of this series contains "brain"."""
    study = db.one("SELECT description FROM studies WHERE study_uid=?", (row.get("study_uid"),)) or {}
    for text in (study.get("description"), row.get("body_part"), row.get("description")):
        if text and _BRAIN.search(text):
            return True
    try:
        return "brain" in json.loads(volume3d.labels_json_path(row["series_uid"]).read_text()).values()
    except (OSError, ValueError):
        return False


def why_not(row):
    """None if SynthSeg can run on this series (service aside), else a plain-language reason."""
    if not row:
        return "series not found"
    if (row.get("modality") or "").upper() != "MR":
        return f"brain detail is for brain MRI (this series is {row.get('modality') or 'unknown'})"
    if row.get("hidden"):
        return "This series is hidden — unhide it first"
    reason = volume3d.why_not(row)
    if reason:
        return reason
    if not is_brain(row):
        return "this doesn't look like a brain/head scan"
    if not is_structural(row):
        return NOT_STRUCTURAL
    return None


NOT_STRUCTURAL = ("brain detail needs a structural scan (T1, T2 or FLAIR); diffusion and map "
                  "series give unreliable structure maps")


def is_structural(row):
    """Not diffusion / ADC / SWI / derived (analysis.mr_not_structural, as mr_auto_pick)."""
    from . import analysis, imaging
    study = db.one("SELECT * FROM studies WHERE study_uid=?", (row.get("study_uid"),)) or {}
    try:
        head = imaging.get_index(row["series_uid"]).first
    except Exception:
        return False
    return not analysis.mr_not_structural(row, study, head)[1]


_avail = {}
_avail_lock = threading.Lock()
_AVAIL_TTL = 5.0


def reset_cache():
    with _avail_lock:
        _avail.clear()


def health(timeout=2.0):
    """The service's /health JSON, or None when it is not running / not answering."""
    try:
        with urllib.request.urlopen(config.SYNTHSEG_URL + "/health", timeout=timeout) as r:
            d = json.loads(r.read().decode() or "{}")
            return d if isinstance(d, dict) else None
    except Exception:
        return None


def available(fresh=True) -> bool:
    """GET /health answers {"ok": true} within 2 s. fresh=False may reuse an answer up to 5 s
    old (for the series page, which asks often)."""
    url = config.SYNTHSEG_URL
    now = time.monotonic()
    if not fresh:
        with _avail_lock:
            hit = _avail.get(url)
            if hit and now - hit[0] < _AVAIL_TTL:
                return hit[1]
    ok = bool((health() or {}).get("ok"))
    with _avail_lock:
        _avail[url] = (now, ok)
    return ok


def flags(row):
    """has_brain_detail / can_brain_detail / brain_detail_eligible for GET /api/series/{uid}.
    eligible = a brain MR without a current map, whether or not the service is up (the 3D view
    then still offers the button; POST answers 503 with START_MSG while the service is down)."""
    uid = row["series_uid"]
    # out of date (the volume changed) counts as not done, so it can be run again
    has = has_labels(uid) and volume3d.eligible(row) and labels_current(uid)
    eligible = bool(not has and why_not(row) is None)
    can = bool(eligible and available(fresh=False))
    return {"has_brain_detail": bool(has), "can_brain_detail": can, "brain_detail_eligible": eligible}


class SynthSegError(RuntimeError):
    """The service is down or failed; the message is shown to the patient."""


def _post(data):
    url = config.SYNTHSEG_URL + "/segment?parc=1&robust=1"
    if config.SYNTHSEG_THREADS > 0:  # else the service's SYNTHSEG_THREADS (default: half the CPUs)
        url += f"&threads={config.SYNTHSEG_THREADS}"
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=config.SYNTHSEG_TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("error") or str(e)
        except Exception:
            msg = str(e)
        raise SynthSegError(f"SynthSeg: {msg}")
    except (urllib.error.URLError, OSError) as e:
        raise SynthSegError(f"SynthSeg service not reachable ({e}). {START_MSG}")


def _parse_csv(text):
    """mri_synthseg's --vol table (header row + one row per scan) -> {column: mm3}."""
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 2:
        return {}
    out = {}
    for k, v in zip(rows[0], rows[1]):
        try:
            out[k.strip()] = float(v)
        except ValueError:
            pass
    return out


def measure(arr, voxel_mm3):
    """Volumes (mL) of our ids in a remapped array -> (structures, lobes) lists."""
    ids, counts = np.unique(arr, return_counts=True)
    structures, lobes = [], []
    for i, c in zip(ids.tolist(), counts.tolist()):
        if i == 0 or i not in LABELS:
            continue
        name, group, _ = LABELS[i]
        item = {"id": i, "name": name, "group": group, "volume_ml": round(c * voxel_mm3 / 1000.0, 2)}
        (lobes if i in LOBE_IDS else structures).append(item)
    return structures, lobes


def segment_series(series_uid, progress=None, *, profile_id):
    """Run SynthSeg on the served volume.nii.gz of one brain MR series and write the brain map
    (see the module doc). Returns False (nothing done) when the series doesn't qualify; raises
    SynthSegError when the service is down or fails."""
    import SimpleITK as sitk
    row, _ = db.scan_of(profile_id, series_uid)
    if why_not(row) is not None:
        return False
    if not available():
        raise SynthSegError(f"The SynthSeg service is not running. {START_MSG}")
    desc = row.get("description") or "this series"
    if progress:
        progress(0.05, f"Preparing {desc} for brain detail (SynthSeg)")
    with volume3d.lock(series_uid):
        vol = volume3d.ensure_volume(series_uid)
        data = vol.read_bytes()
        stamp = _volume_stamp(series_uid)
    if progress:
        progress(0.2, f"SynthSeg mapping brain structures in {desc} (a few minutes on CPU)")
    body = _post(data)
    try:
        z = zipfile.ZipFile(io.BytesIO(body))
        seg_bytes = z.read("seg.nii.gz")
        csv_text = z.read("vol.csv").decode(errors="replace") if "vol.csv" in z.namelist() else ""
    except (zipfile.BadZipFile, KeyError) as e:
        raise SynthSegError(f"SynthSeg returned an unexpected answer: {e}")
    if progress:
        progress(0.85, "Lining the brain map up with the 3D volume")
    rd = _dir(series_uid)
    tmp = rd / f"synthseg_raw.partial{threading.get_ident()}.nii.gz"
    try:
        tmp.write_bytes(seg_bytes)
        seg = sitk.ReadImage(str(tmp))
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    if seg.GetDimension() != 3:
        raise SynthSegError("SynthSeg returned a label map that is not 3D")
    arr = remap(sitk.GetArrayFromImage(seg))
    structures, lobes = measure(arr, float(np.prod(seg.GetSpacing())))
    native = sitk.GetImageFromArray(arr)
    native.CopyInformation(seg)

    g = volume3d._info(vol)
    ref = sitk.Image([int(s) for s in g["size"]], sitk.sitkUInt8)
    ref.SetOrigin(tuple(float(v) for v in g["origin"]))
    ref.SetSpacing(tuple(float(v) for v in g["spacing"]))
    ref.SetDirection(tuple(float(v) for v in g["direction"]))
    # physical space -> volume grid: identity transform, nearest neighbour (no blended labels)
    out = sitk.Resample(native, ref, sitk.Transform(), sitk.sitkNearestNeighbor, 0, sitk.sitkUInt8)
    if not (out.GetSize() == ref.GetSize() and out.GetOrigin() == ref.GetOrigin()
            and out.GetSpacing() == ref.GetSpacing() and out.GetDirection() == ref.GetDirection()):
        raise SynthSegError("the brain map could not be put on the 3D volume's grid")
    present = np.unique(sitk.GetArrayViewFromImage(out))
    mapping = names(i for i in present.tolist() if i)
    volumes = {"structures": structures, "lobes": lobes, "csv": _parse_csv(csv_text),
               "source": SOURCE, "units": "mL (measured on SynthSeg's 1 mm map)"}
    with volume3d.lock(series_uid):
        if progress:
            progress(0.95, "Saving the brain map")
        if _volume_stamp(series_uid) != stamp:
            raise SynthSegError("the 3D volume changed while SynthSeg was running; run it again")
        volume3d.write_atomic(lambda t: sitk.WriteImage(out, str(t), True), labels_path(series_uid))
        for path, obj in ((labels_json_path(series_uid), mapping), (volumes_path(series_uid), volumes),
                          (meta_path(series_uid), {"stamp": stamp, "source": SOURCE})):
            p = path.with_suffix(".partial")
            p.write_text(json.dumps(obj, indent=1))
            volume3d.replace_file(p, path)
    db.clear_findings(series_uid, ["synthseg"], profile_id=profile_id)
    db.add_finding(row["study_uid"], series_uid, "synthseg",
                   {"structures": structures, "lobes": lobes, "source": SOURCE}, profile_id=profile_id)
    return True
