"""Per-member preparation pipeline and cache layout for a comparison set.

Cache: RESULTS_DIR/compare/<set_id>/<safe series uid>~<version>/ (see the files written by the
_prep_* functions). Each preparation writes a new version into a temporary sibling dir, renames it
into place and only then records its name in the member's info["cache"]; renderers read whatever
info names, so they never see a half-written cache. Old versions are removed when possible (on
Windows a version an in-flight request still has memory-mapped can't be deleted; it is retried on
the next preparation and removed with the set). Caches from before versioning live at
<safe series uid>/ with no info["cache"]. Source DICOMs are only ever read."""
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path

import numpy as np
import SimpleITK as sitk

from .. import config, db, imaging, removal
from ..importer import _safe
from . import pairing, store
from .register import canonical_grid, coverage, edge_quality, map_slices, register, resample
from .volume import (MATCH_QUANTILES, GeometryError, head_mask, load_volume, match_intensity,
                     n4, to_um2_per_s)

log = logging.getLogger("medvault.compare.prepare")

_EXPECTED = (GeometryError, ValueError, RuntimeError)
_QUANTILES = MATCH_QUANTILES


class SetDeleted(Exception):
    """The comparison set was deleted while it was being prepared."""


def _base_dir(set_id, series_uid) -> Path:
    return config.RESULTS_DIR / "compare" / str(set_id) / _safe(series_uid)


def cache_dir(set_id, series_uid, info=None) -> Path:
    """The member's current cache dir (info: the member's info dict; looked up when omitted)."""
    if info is None:
        row = db.one("SELECT info FROM compare_members WHERE set_id=? AND series_uid=?",
                     (set_id, series_uid))
        try:
            info = json.loads(row["info"]) if row and row.get("info") else {}
        except ValueError:
            info = {}
    base = _base_dir(set_id, series_uid)
    name = (info or {}).get("cache") if isinstance(info, dict) else None
    if isinstance(name, str) and re.fullmatch(re.escape(base.name) + r"~[0-9a-f]+", name):
        return base.parent / name
    return base


def _alive(set_id):
    if store.get_set(set_id) is None:
        raise SetDeleted(set_id)


def _prune(base: Path, keep: str):
    """Remove this member's other cache versions, the pre-versioning dir and stale temp dirs."""
    if not base.parent.exists():
        return
    for p in base.parent.iterdir():
        if p.name == keep:
            continue
        if (p.name == base.name or p.name.startswith(base.name + "~")
                or p.name.startswith(f".tmp~{base.name}~")):
            shutil.rmtree(p, ignore_errors=True)


# ---- helpers ---------------------------------------------------------------------------------

def _date(v):
    d = re.sub(r"\D", "", str(v or ""))
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) >= 8 else str(v or "")


def _series_context(uid):
    """(series row, study row, first header, display description, YYYY-MM-DD date)."""
    s = db.one("SELECT * FROM series WHERE series_uid=?", (uid,)) or {}
    st = db.one("SELECT * FROM studies WHERE study_uid=?", (s.get("study_uid"),)) or {}
    try:
        header = imaging.get_index(uid).first
    except Exception:
        header = None
    return s, st, header, (s.get("description") or s.get("dicom_uid") or uid), _date(st.get("study_date"))


def _geom_json(img):
    return {"origin": list(img.GetOrigin()), "spacing": list(img.GetSpacing()),
            "direction": list(img.GetDirection()), "size": list(img.GetSize())}


def _arr(img):
    return sitk.GetArrayFromImage(img).astype(np.float32, copy=False)


def _nearest(mask, grid, tx=None):
    tx = tx or sitk.Transform(mask.GetDimension(), sitk.sitkIdentity)
    return sitk.Resample(sitk.Cast(mask, sitk.sitkUInt8), grid, tx, sitk.sitkNearestNeighbor,
                         0, sitk.sitkUInt8)


def _translation_only(tx, ref):
    """Translation that moves the reference centre exactly where tx moves it (no rotation)."""
    c = ref.TransformContinuousIndexToPhysicalPoint([(n - 1) / 2 for n in ref.GetSize()])
    q = tx.TransformPoint(c)
    return sitk.TranslationTransform(ref.GetDimension(), [float(a - b) for a, b in zip(q, c)])


def _save(d, name, arr):
    np.save(d / name, np.asarray(arr, np.float32))


class _Ref:
    """The reference volume with its head mask and bias-corrected copy, computed once per set."""

    def __init__(self, img, quantitative):
        self.mask = head_mask(img)
        self.adc_units = None
        if quantitative:  # ADC: unify the stored units to x10^-6 mm2/s before anything is cached
            img, self.adc_units = to_um2_per_s(img, self.mask)
            log.info("ADC units of the reference: x%s mm2/s", self.adc_units)
        self.img = img
        self.corrected = img if quantitative else n4(img, self.mask)


def _bias_corrected(img, mask, quantitative):
    """n4-corrected image; quantitative maps (ADC) stay raw."""
    return img if quantitative else n4(img, mask)


# ---- 3D pairs and X-rays (resampled onto the reference grid) ---------------------------------

def _prep_gridded(d, ref, mov, ref_mask, mov_mask, tx, quantitative, xray, ref_n):
    grid = ref if xray else canonical_grid(ref)
    rm = sitk.GetArrayFromImage(_nearest(ref_mask, grid)) > 0
    mov_n = _bias_corrected(mov, mov_mask, quantitative)
    tx_t = _translation_only(tx, ref)

    ref_raw = _arr(resample(ref, grid))
    ref_norm = _arr(resample(ref_n, grid))
    out = {"ref_raw": ref_raw, "ref_norm": ref_norm}
    for name, t in (("aligned", tx), ("unaligned", tx_t)):
        out[f"mov_{name}_raw"] = _arr(resample(mov, grid, t))
        warped = _arr(resample(mov_n, grid, t))
        if quantitative:
            out[f"mov_{name}_norm"] = warped
        else:
            mm = sitk.GetArrayFromImage(_nearest(mov_mask, grid, t)) > 0
            out[f"mov_{name}_norm"] = match_intensity(warped, mm, ref_norm, rm)
    for k, a in out.items():
        _save(d, k + ".npy", a)
    _save(d, "ref_mask.npy", rm.astype(np.uint8))
    quality = edge_quality(ref_norm, out["mov_aligned_norm"], rm, grid.GetSpacing(),
                           valid=coverage(mov, grid, tx))  # (score, coverage)
    if xray:
        (d / "ref_geom.json").write_text(json.dumps(_geom_json(ref)))
        (d / "mov_geom.json").write_text(json.dumps(_geom_json(mov)))
        return quality, "xr", ["image"], {"image": 1}
    planes = ["axial", "coronal", "sagittal"]
    return quality, "3d", planes, dict(zip(planes, ref_raw.shape))


# ---- 2D stacks (native grids, never interpolated through-plane) ------------------------------

def _prep_stack(d, ref, mov, ref_mask, mov_mask, tx, quantitative, plane, ref_n):
    ref_arr = _arr(ref_n)
    mov_arr = _arr(_bias_corrected(mov, mov_mask, quantitative))
    rm = sitk.GetArrayFromImage(ref_mask) > 0
    mm = sitk.GetArrayFromImage(mov_mask) > 0
    _save(d, "ref_n4.npy", ref_arr)
    _save(d, "mov_n4.npy", mov_arr)
    _save(d, "ref_mask.npy", rm.astype(np.uint8))
    (d / "ref_geom.json").write_text(json.dumps(_geom_json(ref)))
    (d / "mov_geom.json").write_text(json.dumps(_geom_json(mov)))
    rows = map_slices(ref, mov, tx, rm, aligned=True)
    (d / "slice_map.json").write_text(json.dumps(rows))
    if quantitative:
        shown = mov_arr
    else:
        (d / "match.json").write_text(json.dumps({
            "moving_quantiles": [float(v) for v in np.percentile(mov_arr[mm], _QUANTILES)],
            "reference_quantiles": [float(v) for v in np.percentile(ref_arr[rm], _QUANTILES)],
            "moving_range": [float(mov_arr.min()), float(mov_arr.max())],
            "reference_range": [float(ref_arr.min()), float(ref_arr.max())]}))
        shown = match_intensity(mov_arr, mm, ref_arr, rm)
    # quality only (never displayed): linear full resample of the normalised earlier volume
    shown_img = sitk.GetImageFromArray(shown)
    shown_img.CopyInformation(mov)
    quality = edge_quality(ref_arr, _arr(resample(shown_img, ref, tx)), rm, ref.GetSpacing(),
                           inplane=True, valid=coverage(mov, ref, tx))  # (score, coverage)
    return quality, "2d", [plane], {plane: ref.GetSize()[2]}


# ---- public API ------------------------------------------------------------------------------

def prepare_member(set_id, series_uid, progress=None, _ref=None):
    """Prepare one earlier series against the set's reference. Idempotent (a new cache version
    replaces the old). Raises on failure; prepare_set turns that into a member error, except
    SetDeleted (the set was deleted meanwhile: nothing is written)."""
    st = store.get_set(set_id)
    if st is None:
        raise SetDeleted(set_id)
    ref_uid = st["reference_series_uid"]
    rs, rstudy, rhead, rdesc, rdate = _series_context(ref_uid)
    _, _, mhead, mdesc, mdate = _series_context(series_uid)
    store.update_member(set_id, series_uid, status="preparing", message=None)
    if progress:
        progress(0.0, f"Aligning {mdesc} ({mdate}) to {rdesc} ({rdate})")

    rinfo = pairing.classify(rs, rstudy, rhead)
    xray = (rs.get("modality") or "").upper() in ("CR", "DX")
    quantitative = rinfo.quantitative or st["kind"] == "adc"
    if _ref is None:
        _ref = _Ref(load_volume(ref_uid), quantitative)
    ref, ref_mask = _ref.img, _ref.mask
    mov = load_volume(series_uid)
    mov_mask = head_mask(mov)
    mov_units = None
    if quantitative:
        mov, mov_units = to_um2_per_s(mov, mov_mask)
        log.info("ADC units of %s (%s): x%s mm2/s", mdesc, mdate, mov_units)
    tx = register(ref, mov, ref_mask, mov_mask)
    _alive(set_id)  # deleted while aligning: write nothing

    base = _base_dir(set_id, series_uid)
    version = f"{base.name}~{time.time_ns():x}"
    tmp = base.parent / f".tmp~{version}"
    tmp.mkdir(parents=True)
    try:
        sitk.WriteTransform(tx, str(tmp / "tx.tfm"))
        if xray or rinfo.is_3d:
            quality, dims, planes, n = _prep_gridded(tmp, ref, mov, ref_mask, mov_mask, tx,
                                                     quantitative, xray, _ref.corrected)
        else:
            quality, dims, planes, n = _prep_stack(tmp, ref, mov, ref_mask, mov_mask, tx,
                                                   quantitative, rinfo.plane or "axial",
                                                   _ref.corrected)
        _alive(set_id)
        os.replace(tmp, base.parent / version)  # a fresh name: never blocked by open files
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    quality, cov = quality
    info = {"dims": dims, "planes": planes, "n": n, "quality": float(quality),
            "quality_metric": store.QUALITY_METRIC, "coverage": float(cov),
            "ref_scanner": pairing.scanner_label(rhead), "mov_scanner": pairing.scanner_label(mhead),
            "ref_date": rdate, "mov_date": mdate, "seq_label": rdesc, "mov_label": mdesc,
            "cache": version}
    if quantitative:  # unit each series was stored in; the cache is x10^-6 mm2/s for both
        info["adc_units"] = {"ref": _ref.adc_units, "mov": mov_units}
    store.update_member(set_id, series_uid, status="ready", message=None,
                        auto_quality=float(quality), info=info)
    _prune(base, keep=version)
    if store.get_set(set_id) is None:  # deleted between the last check and now: clean up
        shutil.rmtree(base.parent, ignore_errors=True)
        raise SetDeleted(set_id)
    if progress:
        progress(1.0, f"Aligned {mdesc} ({mdate})")


def prepare_set(set_id, progress=None) -> None:
    """Prepare every member; never raises."""
    try:
        s = store.get_set(set_id)
        if not s:
            return
        store.update_set(set_id, status="preparing", message=None)
        members = s["members"]
        n = max(len(members), 1)
        ref = None
        ref_err = None
        try:
            rs, rstudy, rhead = _series_context(s["reference_series_uid"])[:3]
            ref = _Ref(load_volume(s["reference_series_uid"]),
                       pairing.classify(rs, rstudy, rhead).quantitative or s["kind"] == "adc")
        except _EXPECTED as e:
            rdesc = _series_context(s["reference_series_uid"])[3]
            ref_err = str(e) if rdesc in str(e) else f"{rdesc}: {e}"
        errors = []
        ready = 0
        for k, m in enumerate(members):
            uid = m["series_uid"]
            desc = _series_context(uid)[3]

            def prog(frac, msg, k=k):
                if progress:
                    progress((k + frac) / n, msg)
            try:
                _alive(set_id)
                if ref_err:
                    raise GeometryError(ref_err)
                prepare_member(set_id, uid, prog, _ref=ref)
                ready += 1
            except SetDeleted:
                raise
            except _EXPECTED as e:
                _alive(set_id)      # reading scans that are going fails as well
                msg = str(e) if desc in str(e) else f"{desc}: {e}"
                log.warning("compare member %s failed: %s", uid, msg)
                store.update_member(set_id, uid, status="error", message=msg)
                errors.append(msg)
            except Exception as e:  # anything unexpected must still not escape
                _alive(set_id)
                log.exception("compare member %s crashed", uid)
                msg = f"{desc}: unexpected error ({e})"
                store.update_member(set_id, uid, status="error", message=msg)
                errors.append(msg)
        if ready:
            store.update_set(set_id, status="ready",
                             message="; ".join(errors)[:500] if errors else None)
        else:
            store.update_set(set_id, status="error",
                             message="; ".join(errors)[:500] or "Nothing to compare")
    except Exception as e:
        if store.get_set(set_id) is None:
            log.info("comparison %s was deleted while it was being prepared", set_id)
            with removal.delete() as (_, files):
                files.append(store.set_folder(set_id))
            return
        log.exception("prepare_set failed")
        try:
            store.update_set(set_id, status="error", message=f"Preparation failed: {e}")
        except Exception:
            pass
