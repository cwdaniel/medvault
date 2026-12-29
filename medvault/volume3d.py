"""3D data for the interactive viewer: one NIfTI volume per series and, for analysed CT or a
segmented MR, one merged TotalSegmentator label map that lines up with it voxel for voxel.

Files, all under results/<_safe(uid)>/:
  * ct.nii.gz      - CT only: the exact TotalSegmentator input written by analysis._to_nifti
                     (stack.read, GDCM file order). Never rewritten here unless it is missing
                     while masks exist, or leans because it was made of a tilted scan before
                     stack.read (then it is regenerated with the same code).
  * volume.nii.gz  - every other eligible stack (MR, or CT never sent to TotalSegmentator),
                     written from compare.volume.load_volume (position-sorted, geometry-checked).
  * labels.nii.gz  - one label map merged from seg/*.nii.gz; 0 = background. CT masks come
                     from `TotalSegmentator -i ct.nii.gz`, MR masks from
                     `TotalSegmentator -i volume.nii.gz -ta total_mr` (analysis.totalseg_mr_series).
  * labels.json    - {"<label number>": "<structure name>"} for the non-empty masks.
  * labels.failed.json - refusal marker (mask signature + reason); no rebuild while it matches.
  * volume.json    - cache key of volume.nii.gz: [.dcm count, newest .dcm mtime_ns].
Every file is written to a temp name and os.replace'd under a per-series lock, which
analysis.totalseg_series also holds while it clears labels and rewrites ct.nii.gz.

Geometry (a flipped or mirrored label map would mislead the patient):
  * The volume served for a CT with ct.nii.gz IS ct.nii.gz (volume_path points at it; nothing is
    copied). TotalSegmentator writes its masks on the grid of its input, so the labels share the
    volume's grid by construction - same size, origin, spacing and direction, voxel for voxel.
    A volume rebuilt with load_volume would coincide in physical space but not necessarily by
    voxel index (GDCM's file order / direction vs ours), so for CT with labels the ct.nii.gz
    geometry is ALWAYS the one served, and a CT with masks but no ct.nii.gz gets ct.nii.gz
    regenerated via analysis._to_nifti rather than a load_volume volume.
  * MR: the TotalSegmentator input IS the served volume.nii.gz, so the same argument holds
    with volume.nii.gz as the reference grid (reference_path()).
  * build_labels copies the geometry from the reference (ct.nii.gz for CT, volume.nii.gz for
    MR) and refuses (raises) if any mask's size,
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
import time
from pathlib import Path

import numpy as np
import pydicom

from . import config, db, imaging, removal, stack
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


def labels_failed_path(uid):
    """Marker left when build_labels refused: {"masks": [[name, mtime_ns, size], ...],
    "reason": str}. While the masks are unchanged, no rebuild is attempted."""
    return _dir(uid) / "labels.failed.json"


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


def _is_mr(row):
    return (row.get("modality") or "").upper() == "MR"


def flags(series_row):
    """has_3d / has_labels / can_segment for the series endpoint. Cheap: no volume is built.
    can_segment: an MR stack with no structure labels yet that TotalSegmentator (total_mr)
    could map (POST /api/series/{uid}/segment)."""
    import shutil
    has_3d = eligible(series_row)
    uid = series_row["series_uid"]
    has_labels = bool(has_3d and (labels_path(uid).exists() or _masks(uid))
                      and _refusal(uid) is None)
    can_segment = bool(has_3d and _is_mr(series_row) and not has_labels
                       and shutil.which(config.TOTALSEG_CMD) is not None)
    return {"has_3d": has_3d, "has_labels": has_labels, "can_segment": can_segment}


# ---------------------------------------------------------------------------
# volume
# ---------------------------------------------------------------------------

_locks = {}
_locks_guard = threading.Lock()


def lock(uid):
    """Per-series lock (re-entrant) around every write of ct.nii.gz / volume / labels."""
    with _locks_guard:
        return _locks.setdefault(uid, threading.RLock())


def _series_stamp(row):
    """[number of .dcm files, newest mtime_ns]: the volume cache key."""
    n, newest = 0, 0
    for p in Path(row["path"]).glob("*.dcm"):
        try:
            newest = max(newest, p.stat().st_mtime_ns)
            n += 1
        except OSError:
            pass
    return [n, newest]


def _cast(img):
    """int16 when every voxel is a whole number in int16 range (CT/MR after rescale usually
    are), else float32."""
    import SimpleITK as sitk
    a = sitk.GetArrayViewFromImage(img)
    if a.size and np.isfinite(a).all() and a.min() >= -32768 and a.max() <= 32767 \
            and np.array_equal(a, np.round(a)):
        return sitk.Cast(img, sitk.sitkInt16)
    return sitk.Cast(img, sitk.sitkFloat32)


def replace_file(tmp, out):
    """os.replace, retried once: on Windows the target may be open for a moment (being served)."""
    try:
        os.replace(tmp, out)
    except PermissionError:
        time.sleep(0.5)
        os.replace(tmp, out)


def write_atomic(write, out):
    """write(tmp_path) next to out, then move it into place, so no half-written file is ever
    served; the temp file is removed if anything fails."""
    tag = f".partial{threading.get_ident()}"
    if out.name.endswith(".nii.gz"):
        tmp = out.with_name(out.name[: -len(".nii.gz")] + tag + ".nii.gz")
    else:  # any other file (e.g. the mesh .bin/.json): never let tmp == out
        tmp = out.with_name(out.stem + tag + out.suffix)
    try:
        write(tmp)
        replace_file(tmp, out)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return out


def _write_atomic(img, out):
    import SimpleITK as sitk
    return write_atomic(lambda t: sitk.WriteImage(img, str(t), True), out)


def write_ct(uid):
    """(Re)write ct.nii.gz with analysis._to_nifti (the TotalSegmentator input recipe, GDCM
    order), atomically and under the series lock. Returns _to_nifti's slice-order file list."""
    from . import analysis
    order = []
    with lock(uid):
        write_atomic(lambda t: order.extend(analysis._to_nifti(uid, t)), ct_path(uid))
    return order


def _regenerate_ct(uid):
    write_ct(uid)
    return ct_path(uid)


def _leans(uid, path):
    """True for a tilted scan's volume from before stack.read: it is no wider than the images."""
    if not path.exists():
        return False
    size = stack.tilted([p for p, _ in imaging.get_index(uid).entries])
    return size is not None and tuple(_info(path)["size"][:2]) == size


def clear_labels(uid):
    """Drop labels.nii.gz / labels.json / the refusal marker (before ct.nii.gz is rewritten)."""
    with lock(uid):
        for p in (labels_path(uid), labels_json_path(uid), labels_failed_path(uid)):
            try:
                p.unlink()
            except FileNotFoundError:
                pass


def ensure_volume(uid) -> Path:
    """Path of the volume NIfTI, building it if needed. Raises VolumeUnavailable."""
    row = _row(uid)
    reason = why_not(row)
    if reason:
        raise VolumeUnavailable(reason)
    try:
        path = _ensure_volume(uid, row)
        if _row(uid):
            return path
    except Exception:
        if _row(uid):
            raise
    discard([uid])     # deleted while its volume was being made, so that has to go as well
    raise VolumeUnavailable("the scan was deleted")


def discard(uids):
    """Remove what was made for scans that were deleted meanwhile."""
    with removal.delete() as (_, files):
        files += [_dir(uid) for uid in uids]


def _ensure_volume(uid, row):
    _dir(uid).mkdir(parents=True, exist_ok=True)
    with lock(uid):
        if _is_ct(row):
            leans = _leans(uid, ct_path(uid))
            if ct_path(uid).exists() and not leans:
                return ct_path(uid)
            if leans or _masks(uid):  # labels exist on the ct.nii.gz grid: serve that grid, nothing else
                try:
                    return _regenerate_ct(uid)
                except Exception as e:
                    raise VolumeUnavailable(f"the CT volume could not be rebuilt: {e}")
        out = _dir(uid) / "volume.nii.gz"
        meta = _dir(uid) / "volume.json"
        stamp = _series_stamp(row)
        try:
            if out.exists() and json.loads(meta.read_text()) == stamp and not _leans(uid, out):
                return out
        except (OSError, ValueError):
            pass
        from .compare.volume import GeometryError, load_volume
        try:
            img = load_volume(uid)
        except GeometryError as e:
            raise VolumeUnavailable(str(e))
        if img.GetDimension() != 3:
            raise VolumeUnavailable("this series is a single image, not a 3D stack")
        _write_atomic(_cast(img), out)
        meta.write_text(json.dumps(stamp))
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


class LabelsRefused(Exception):
    """The masks don't fit the volume's grid; the label map was not (and will not be) built."""


def reference_path(uid, row=None):
    """The grid the labels must be on, making sure it exists: ct.nii.gz for CT (regenerated
    with the TotalSegmentator recipe if missing), the served volume.nii.gz for MR (built or
    refreshed by ensure_volume). Call under lock(uid)."""
    row = row or _row(uid)
    if _is_ct(row):
        if not ct_path(uid).exists():
            _regenerate_ct(uid)
        return ct_path(uid)
    return ensure_volume(uid)


def _mask_signature(masks):
    out = []
    for m in masks:
        st = m.stat()
        out.append([m.name, st.st_mtime_ns, st.st_size])
    return out


def _refusal(uid, masks=None):
    """The stored refusal reason if the marker matches the current masks, else None."""
    p = labels_failed_path(uid)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text())
        if d.get("masks") == _mask_signature(_masks(uid) if masks is None else masks):
            return d.get("reason") or "the structure masks don't fit the volume"
    except (OSError, ValueError):
        pass
    return None


def build_labels(uid):
    """Merge results/<safe>/seg/*.nii.gz into labels.nii.gz + labels.json on the reference grid
    (ct.nii.gz for CT, volume.nii.gz for MR). Returns {"<n>": name} (non-empty masks only), or
    None when there are no masks. Raises LabelsRefused (and leaves labels.failed.json) when a
    mask is not on that grid."""
    with lock(uid):
        return _build_labels_locked(uid)


def _build_labels_locked(uid):
    import SimpleITK as sitk
    masks = _masks(uid)
    if not masks:
        return None
    row = _row(uid)
    ref = reference_path(uid, row)
    what = "CT" if _is_ct(row) else "MR"
    g = _info(ref)

    def refuse(msg):
        labels_failed_path(uid).write_text(json.dumps(
            {"masks": _mask_signature(masks), "reason": msg}))
        for p in (labels_path(uid), labels_json_path(uid)):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        raise LabelsRefused(msg)

    if len(g["size"]) != 3:
        refuse(f"the {what} volume is not 3D")
    labels = np.zeros(g["size"][::-1], np.uint8 if len(masks) <= 255 else np.uint16)
    mapping = {}
    for lab, m in enumerate(masks, start=1):
        if not _same_grid(_info(m), g):
            refuse(f"mask {m.name} is not on the {what} grid (size/origin/spacing/direction "
                   "differ); refusing to build a misaligned label map. Analyse the scan again")
        # a copy: a view of a temporary image would point at freed memory
        arr = sitk.GetArrayFromImage(sitk.ReadImage(str(m)))  # z, y, x like labels
        if arr.shape != labels.shape:
            refuse(f"mask {m.name} has shape {arr.shape}, the {what} has {labels.shape}")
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
    replace_file(tmp, labels_json_path(uid))
    try:
        labels_failed_path(uid).unlink()
    except FileNotFoundError:
        pass
    return mapping


def ensure_labels(uid):
    """(labels.nii.gz path, mapping) or None. Builds from the masks on first use and rebuilds
    when the stored labels are not on the current reference grid - ct.nii.gz for CT, the served
    volume.nii.gz for MR (header check, no pixels). Raises LabelsRefused while a refusal marker
    matches the masks."""
    row = _row(uid)
    if not row or not eligible(row):
        return None
    with lock(uid):
        if _is_ct(row) and _leans(uid, ct_path(uid)):
            _regenerate_ct(uid)     # the masks were made on the old one, so they are refused below
        masks = _masks(uid)
        reason = _refusal(uid, masks) if masks else None
        if reason:
            raise LabelsRefused(reason)
        have = labels_path(uid).exists() and labels_json_path(uid).exists()
        if have:
            ref = ct_path(uid) if _is_ct(row) else ensure_volume(uid)
            if not ref.exists() or not _same_grid(_info(labels_path(uid)), _info(ref)):
                log.warning("3D labels for %s don't match %s; rebuilding", uid, ref.name)
                have = False
                if not masks:  # nothing to rebuild from: never serve the stale map
                    clear_labels(uid)
                    return None
        if not have and _build_labels_locked(uid) is None:
            return None
        return labels_path(uid), json.loads(labels_json_path(uid).read_text())


def labels_current(uid):
    """True if labels.nii.gz/json exist, no refusal marker, the labels are on the grid of the
    served volume.nii.gz and that volume's DICOM stamp still matches the series. Read-only:
    builds nothing."""
    row = _row(uid)
    if not row or _is_ct(row):
        return False
    try:
        if labels_failed_path(uid).exists():
            return False
        vol = _dir(uid) / "volume.nii.gz"
        if not (labels_path(uid).exists() and labels_json_path(uid).exists() and vol.exists()):
            return False
        if json.loads((_dir(uid) / "volume.json").read_text()) != _series_stamp(row):
            return False
        return _same_grid(_info(labels_path(uid)), _info(vol))
    except Exception:
        return False


def backfill():
    """Build labels for analysed CT (and segmented MR) series that have masks but no labels."""
    built, failed, needs = [], [], []
    for row in db.rows("SELECT * FROM series WHERE UPPER(modality) IN ('CT', 'MR')"):
        uid = row["series_uid"]
        if _masks(uid):
            if not labels_path(uid).exists() and _refusal(uid) is None:
                try:
                    build_labels(uid)
                    built.append(uid)
                except Exception:
                    log.exception("couldn't build 3D labels for %s", uid)
                    failed.append(uid)
        elif _is_ct(row) and db.one("SELECT 1 x FROM findings WHERE series_uid=? AND kind='totalseg'", (uid,)):
            needs.append(uid)
    return {"built": built, "failed": failed, "needs_reanalysis": needs}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["backfill"]:
        print("usage: python -m medvault.volume3d backfill")
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    db.init(starting=False)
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
