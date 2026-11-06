"""3D data for the interactive viewer: one NIfTI volume per series and, for analysed CT, one
merged TotalSegmentator label map that lines up with it voxel for voxel.

Files, all under results/<_safe(uid)>/:
  * ct.nii.gz      - CT only: the exact TotalSegmentator input written by analysis._to_nifti
                     (SimpleITK ImageSeriesReader, GDCM file order). Never rewritten here unless
                     it is missing while masks exist (then it is regenerated with the same code).
  * volume.nii.gz  - every other eligible stack (MR, or CT never sent to TotalSegmentator),
                     written from compare.volume.load_volume (position-sorted, geometry-checked).
  * labels.nii.gz  - one label map merged from seg/*.nii.gz; 0 = background.
  * labels.json    - {"<label number>": "<structure name>"} for the non-empty masks.

Geometry (a flipped or mirrored label map would mislead the patient):
  * The volume served for a CT with ct.nii.gz IS ct.nii.gz (volume_path points at it; nothing is
    copied). TotalSegmentator writes its masks on the grid of its input, so the labels share the
    volume's grid by construction - same size, origin, spacing and direction, voxel for voxel.
    A volume rebuilt with load_volume would coincide in physical space but not necessarily by
    voxel index (GDCM's file order / direction vs ours), so for CT with labels the ct.nii.gz
    geometry is ALWAYS the one served, and a CT with masks but no ct.nii.gz gets ct.nii.gz
    regenerated via analysis._to_nifti rather than a load_volume volume.
  * build_labels copies the geometry from ct.nii.gz and refuses (raises) if any mask's size,
    origin, spacing or direction differs from it beyond float rounding - it never resamples or
    guesses.
  * Label numbers follow the sorted mask filenames exactly like analysis._build_overlay (empty
    masks still use up their number), overlaps: later masks win - so a number means the same
    structure in the 2D overlay and in 3D. overlay.npz itself is not used or changed here.
  * Coordinates are SimpleITK's LPS (+x = patient left, +y = posterior, +z = superior); NIfTI
    files store RAS affines and both SimpleITK and NiiVue convert consistently.
"""
import json
import logging
import os
import sys
import threading
from pathlib import Path

import numpy as np
import pydicom

from . import config, db, imaging
from .importer import _safe

log = logging.getLogger("medvault.volume3d")

MIN_SLICES = 20
VOLUME_MODALITIES = {"CT", "MR"}


class VolumeUnavailable(Exception):
    """This series has no 3D volume (message says why, in plain words)."""


def _dir(uid):
    return config.RESULTS_DIR / _safe(uid)


def ct_path(uid):
    return _dir(uid) / "ct.nii.gz"


def labels_path(uid):
    return _dir(uid) / "labels.nii.gz"


def labels_json_path(uid):
    return _dir(uid) / "labels.json"


def _row(uid):
    return db.one("SELECT * FROM series WHERE series_uid=?", (uid,))


def _is_ct(row):
    return (row.get("modality") or "").upper() == "CT"


def volume_path(uid):
    """Where the served volume lives: ct.nii.gz for a CT that has one (the TotalSegmentator
    input, which the labels are aligned to), else volume.nii.gz. The file may not exist yet."""
    row = _row(uid)
    if row and _is_ct(row) and ct_path(uid).exists():
        return ct_path(uid)
    return _dir(uid) / "volume.nii.gz"


def _masks(uid):
    seg = _dir(uid) / "seg"
    return sorted(seg.glob("*.nii.gz")) if seg.is_dir() else []


# ---------------------------------------------------------------------------
# eligibility (header-only, cached)
# ---------------------------------------------------------------------------

_elig_cache = {}
_elig_lock = threading.Lock()


def _dir_stamp(row):
    try:
        return Path(row["path"]).stat().st_mtime
    except OSError:
        return None


def why_not(series_row):
    """None if the series can be shown in 3D, else a plain-language reason."""
    if not series_row:
        return "series not found"
    mod = (series_row.get("modality") or "").upper()
    if mod not in VOLUME_MODALITIES:
        return f"3D view needs a CT or MR slice stack (this series is {mod or 'unknown'})"
    uid = series_row["series_uid"]
    try:
        idx = imaging.get_index(uid)
    except Exception as e:
        return f"series could not be read: {e}"
    key = (len(idx.entries), _dir_stamp(series_row))
    with _elig_lock:
        hit = _elig_cache.get(uid)
        if hit and hit[0] == key:
            return hit[1]
    reason = _check_stack(idx)
    with _elig_lock:
        _elig_cache[uid] = (key, reason)
    return reason


def _check_stack(idx):
    if any(f is not None for _, f in idx.entries):
        return "multi-frame series (a cine loop or a single-file stack) can't be shown in 3D"
    paths = [p for p, _ in idx.entries]
    if len(paths) < MIN_SLICES:
        return f"only {len(paths)} images; the 3D view needs a stack of at least {MIN_SLICES} slices"
    try:
        heads = [pydicom.dcmread(str(p), stop_before_pixels=True, force=True) for p in paths]
    except Exception as e:
        return f"series could not be read: {e}"
    try:
        iops = np.array([[float(x) for x in h.ImageOrientationPatient] for h in heads])
        ipps = np.array([[float(x) for x in h.ImagePositionPatient] for h in heads])
        dims = {(int(h.Rows), int(h.Columns)) for h in heads}
    except Exception:
        return "slices are missing position/orientation tags, so their 3D layout is unknown"
    if len(dims) != 1:
        return "slices have different sizes"
    if np.abs(iops - iops[0]).max() > 1e-3:
        return "slices are not all in the same orientation"
    normal = np.cross(iops[0][:3], iops[0][3:])
    pos = np.sort(ipps @ normal)
    gaps = np.diff(pos)
    if np.any(gaps <= 1e-6):
        return "series has duplicate slice positions (several stacks mixed together?)"
    if gaps.max() - gaps.min() > 0.10 * gaps.mean():
        return "slice spacing is uneven, so the 3D shape would be distorted"
    return None


def eligible(series_row) -> bool:
    return why_not(series_row) is None


def flags(series_row):
    """has_3d / has_labels for the series endpoint. Cheap: no volume is built."""
    has_3d = eligible(series_row)
    uid = series_row["series_uid"]
    has_labels = bool(has_3d and _is_ct(series_row)
                      and (labels_path(uid).exists() or _masks(uid)))
    return {"has_3d": has_3d, "has_labels": has_labels}


# ---------------------------------------------------------------------------
# volume
# ---------------------------------------------------------------------------

_locks = {}
_locks_guard = threading.Lock()


def _lock(uid):
    with _locks_guard:
        return _locks.setdefault(uid, threading.Lock())


def _series_mtime(row):
    newest = 0.0
    for p in Path(row["path"]).glob("*.dcm"):
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return newest


def _cast(img):
    """int16 when every voxel is a whole number in int16 range (CT/MR after rescale usually
    are), else float32."""
    import SimpleITK as sitk
    a = sitk.GetArrayViewFromImage(img)
    if a.size and np.isfinite(a).all() and a.min() >= -32768 and a.max() <= 32767 \
            and np.array_equal(a, np.round(a)):
        return sitk.Cast(img, sitk.sitkInt16)
    return sitk.Cast(img, sitk.sitkFloat32)


def _write_atomic(img, out):
    """Write a .nii.gz next to out, then move it into place (no half-written file is served)."""
    import SimpleITK as sitk
    tmp = out.with_name(out.name.replace(".nii.gz", f".partial{threading.get_ident()}.nii.gz"))
    sitk.WriteImage(img, str(tmp), True)
    os.replace(tmp, out)


def _regenerate_ct(uid):
    """Rewrite ct.nii.gz exactly as the TotalSegmentator step did (same function)."""
    from . import analysis
    out = ct_path(uid)
    tmp = out.with_name("ct.partial.nii.gz")
    analysis._to_nifti(uid, tmp)
    os.replace(tmp, out)
    return out


def ensure_volume(uid) -> Path:
    """Path of the volume NIfTI, building it if needed. Raises VolumeUnavailable."""
    row = _row(uid)
    reason = why_not(row)
    if reason:
        raise VolumeUnavailable(reason)
    _dir(uid).mkdir(parents=True, exist_ok=True)
    with _lock(uid):
        if _is_ct(row):
            if ct_path(uid).exists():
                return ct_path(uid)
            if _masks(uid):  # labels exist on the ct.nii.gz grid: serve that grid, nothing else
                try:
                    return _regenerate_ct(uid)
                except Exception as e:
                    raise VolumeUnavailable(f"the CT volume could not be rebuilt: {e}")
        out = _dir(uid) / "volume.nii.gz"
        if out.exists() and out.stat().st_mtime >= _series_mtime(row):
            return out
        from .compare.volume import GeometryError, load_volume
        try:
            img = load_volume(uid)
        except GeometryError as e:
            raise VolumeUnavailable(str(e))
        if img.GetDimension() != 3:
            raise VolumeUnavailable("this series is a single image, not a 3D stack")
        _write_atomic(_cast(img), out)
        return out


# ---------------------------------------------------------------------------
# labels
# ---------------------------------------------------------------------------

def _info(path):
    import SimpleITK as sitk
    r = sitk.ImageFileReader()
    r.SetFileName(str(path))
    r.ReadImageInformation()
    return {"size": tuple(r.GetSize()), "origin": np.array(r.GetOrigin()),
            "spacing": np.array(r.GetSpacing()), "direction": np.array(r.GetDirection())}


def _same_grid(a, b):
    return (a["size"] == b["size"]
            and np.allclose(a["spacing"], b["spacing"], rtol=1e-4, atol=1e-4)
            and np.allclose(a["direction"], b["direction"], atol=1e-4)
            and np.allclose(a["origin"], b["origin"], atol=max(1e-3, 0.01 * float(a["spacing"].min()))))


def build_labels(uid):
    """Merge results/<safe>/seg/*.nii.gz into labels.nii.gz + labels.json on the ct.nii.gz grid.
    Returns {"<n>": name} (non-empty masks only), or None when there are no masks."""
    import SimpleITK as sitk
    masks = _masks(uid)
    if not masks:
        return None
    with _lock(uid):
        ref = ct_path(uid)
        if not ref.exists():
            _regenerate_ct(uid)
        g = _info(ref)
        if len(g["size"]) != 3:
            raise ValueError("CT volume is not 3D")
        labels = np.zeros(g["size"][::-1], np.uint8 if len(masks) <= 255 else np.uint16)
        mapping = {}
        for lab, m in enumerate(masks, start=1):
            mi = _info(m)
            if not _same_grid(mi, g):
                raise ValueError(f"mask {m.name} is not on the CT grid (size/origin/spacing/"
                                 "direction differ); refusing to build a misaligned label map")
            arr = sitk.GetArrayFromImage(sitk.ReadImage(str(m)))  # z, y, x like labels (a copy: a
            # view of a temporary image would point at freed memory)
            if arr.shape != labels.shape:
                raise ValueError(f"mask {m.name} has shape {arr.shape}, CT has {labels.shape}")
            sel = arr > 0
            if not sel.any():
                continue
            labels[sel] = lab
            mapping[str(lab)] = m.name[: -len(".nii.gz")]
        img = sitk.GetImageFromArray(labels)
        img.SetOrigin(tuple(g["origin"]))
        img.SetSpacing(tuple(g["spacing"]))
        img.SetDirection(tuple(g["direction"]))
        _write_atomic(img, labels_path(uid))
        tmp = labels_json_path(uid).with_suffix(".partial")
        tmp.write_text(json.dumps(mapping, indent=1))
        os.replace(tmp, labels_json_path(uid))
    return mapping


def ensure_labels(uid):
    """(labels.nii.gz path, mapping) or None. Builds from the masks on first use."""
    row = _row(uid)
    if not row or not _is_ct(row) or not eligible(row):
        return None
    if not labels_path(uid).exists() or not labels_json_path(uid).exists():
        if build_labels(uid) is None:
            return None
    return labels_path(uid), json.loads(labels_json_path(uid).read_text())


def backfill():
    """Build labels for analysed CT series that predate the 3D view."""
    built, failed, needs = [], [], []
    for row in db.rows("SELECT * FROM series WHERE UPPER(modality)='CT'"):
        uid = row["series_uid"]
        if _masks(uid):
            if not labels_path(uid).exists():
                try:
                    build_labels(uid)
                    built.append(uid)
                except Exception:
                    log.exception("couldn't build 3D labels for %s", uid)
                    failed.append(uid)
        elif db.one("SELECT 1 x FROM findings WHERE series_uid=? AND kind='totalseg'", (uid,)):
            needs.append(uid)
    return {"built": built, "failed": failed, "needs_reanalysis": needs}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["backfill"]:
        print("usage: python -m medvault.volume3d backfill")
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    db.init()
    r = backfill()
    print(f"3D labels built for {len(r['built'])} series"
          + (f", failed for {len(r['failed'])}" if r["failed"] else ""))
    for uid in r["built"]:
        print(f"  built: {uid}")
    for uid in r["failed"]:
        print(f"  FAILED (see log): {uid}")
    if r["needs_reanalysis"]:
        print(f"{len(r['needs_reanalysis'])} CT series have organ results but no masks on disk; "
              "re-run TotalSegmentator on them to get 3D labels:")
        for uid in r["needs_reanalysis"]:
            print(f"  {uid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
