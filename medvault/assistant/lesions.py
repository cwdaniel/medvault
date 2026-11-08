"""Find abnormalities with TotalSegmentator's free lesion tasks and save each blob as a grown-
volume measurement (kind volume_grow, with its mask), so it is drawn in colour everywhere, has
a volume and widths, and joins the over-time chain like any grown shape.

Tasks by scan type (TotalSegmentator 2.18, no licence needed):
  CT: lung_nodules, kidney_cysts, liver_lesions, cerebral_bleed, pleural_pericard_effusion
  MR: liver_lesions_mr
Brain MRI, spine MRI and X-rays have no finder: tasks_for() returns [] and the tool says so.
"""
import logging
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

import nibabel as nib
import numpy as np
from scipy import ndimage

from .. import config, db, volume3d
from ..measure import store
from ..measure.api import PALETTE, _save_mask
from ..measure.volume import widths_mm
from . import catalog

log = logging.getLogger("medvault.assistant.lesions")

MIN_ML = 0.05
TIMEOUT_S = 20 * 60

# task -> {mask file stem written by TotalSegmentator: class name shown to people}
CT_TASKS = {
    "lung_nodules": {"lung_nodules": "Lung nodule"},
    "kidney_cysts": {"kidney_cyst_left": "Left kidney cyst", "kidney_cyst_right": "Right kidney cyst"},
    "liver_lesions": {"liver_lesions": "Liver lesion"},
    "cerebral_bleed": {"intracerebral_hemorrhage": "Brain bleed"},
    "pleural_pericard_effusion": {"pleural_effusion": "Pleural effusion",
                                  "pericardial_effusion": "Pericardial effusion"},
}
MR_TASKS = {"liver_lesions_mr": {"liver_lesions": "Liver lesion"}}
ALL_TASKS = {**CT_TASKS, **MR_TASKS}
TASK_WORDS = {"lung_nodules": "lung nodules", "kidney_cysts": "kidney cysts", "liver_lesions": "liver lesions",
              "cerebral_bleed": "brain bleeds", "pleural_pericard_effusion": "fluid around the lungs and heart",
              "liver_lesions_mr": "liver lesions"}

_lock = threading.Lock()


def source_of(task):
    return f"totalseg:{task}"


def tasks_for(row, structures=None):
    """The tasks worth running on this scan, from its modality, body part and (when mapped)
    the organs on its organ map. [] = no finder for this kind of scan."""
    mod = (row.get("modality") or "").upper()
    part = (row.get("body_part") or "").lower()
    names = " ".join((s.get("raw") or s.get("name") or "").lower() for s in (structures or [])
                     if s.get("map") == "organs")
    if mod == "MR":
        return ["liver_lesions_mr"] if ("liver" in names or any(w in part for w in ("abdomen", "liver"))) else []
    if mod != "CT":
        return []
    out = []
    has = lambda *ws: any(w in names or w in part for w in ws)  # noqa: E731
    if has("lung", "chest", "thorax"):
        out += ["lung_nodules", "pleural_pericard_effusion"]
    if has("kidney", "liver", "abdomen", "pelvis"):
        out += ["kidney_cysts", "liver_lesions"]
    if has("brain", "head", "skull"):
        out.append("cerebral_bleed")
    if not out and not names and not part:
        out = list(CT_TASKS)
    return out


def run_task(nii_path, task, out_dir):
    """TotalSegmentator -ta <task> on one NIfTI into out_dir (one mask file per class)."""
    if shutil.which(config.TOTALSEG_CMD) is None:
        raise RuntimeError("TotalSegmentator is not installed (see README step 4).")
    cmd = [config.TOTALSEG_CMD, "-i", str(nii_path), "-o", str(out_dir), "-ta", task]
    with _lock:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0:
        raise RuntimeError("TotalSegmentator failed: " + (proc.stderr or proc.stdout)[-600:])


def components(mask, vox_ml):
    """Connected blobs of a binary mask, largest first, each at least MIN_ML: [(bool mask, voxels)]."""
    lab, n = ndimage.label(mask, structure=ndimage.generate_binary_structure(3, 1))
    if n == 0:
        return []
    counts = np.bincount(lab.ravel())[1:]
    order = np.argsort(-counts, kind="stable")
    out = []
    for k in order:
        c = int(counts[k])
        if c * vox_ml < MIN_ML:
            break
        out.append((lab == k + 1, c))
    return out


def _bbox(img_lps, blob):
    """mask_bbox like measure.volume.grow_image, from a sitk-style (origin, spacing, direction)
    LPS description of the blob's grid. `blob` is (x, y, z) indexed (nibabel order)."""
    xs, ys, zs = np.nonzero(blob)
    b0 = np.array([xs.min(), ys.min(), zs.min()])
    b1 = np.array([xs.max(), ys.max(), zs.max()]) + 1
    crop = np.transpose(blob[b0[0]:b1[0], b0[1]:b1[1], b0[2]:b1[2]], (2, 1, 0)).astype(np.uint8)  # (z, y, x)
    origin, spacing, direction = img_lps
    start_lps = (np.asarray(origin) + np.asarray(direction).reshape(3, 3) @ (b0 * np.asarray(spacing))).tolist()
    return {"start": b0.astype(int).tolist(), "size": (b1 - b0).astype(int).tolist(),
            "origin_lps": [float(v) for v in start_lps], "spacing": [float(v) for v in spacing],
            "direction": [float(v) for v in direction], "order": "zyx"}, crop, (xs, ys, zs)


def _lps_grid(img):
    """(origin_lps, spacing, direction row-major) of a nibabel image, the way sitk describes it."""
    aff = np.asarray(img.affine, float)
    spacing = np.linalg.norm(aff[:3, :3], axis=0)
    direction = aff[:3, :3] / spacing
    flip = np.diag([-1.0, -1.0, 1.0])  # RAS -> LPS
    d_lps = flip @ direction
    o_lps = flip @ aff[:3, 3]
    return o_lps.tolist(), spacing.tolist(), d_lps.ravel().tolist()


def _number_re(cls):
    return re.compile(re.escape(cls) + r" \d+$")


def replace_previous(uid, task):
    """Drop the earlier finds of this task on this scan that still carry their given name."""
    classes = list(ALL_TASKS.get(task, {}).values())
    gone = 0
    for m in store.list_for_series(uid):
        v = m.get("values") or {}
        if v.get("source") != source_of(task):
            continue
        if any(_number_re(c).fullmatch(m.get("label") or "") for c in classes):
            store.delete(m["id"])
            gone += 1
    return gone


def _tolerance(scan, blob):
    vals = scan[blob]
    sd = float(np.std(vals)) if vals.size > 1 else 0.0
    return max(round(2 * sd, 2), 1.0)


def find(uid, task, progress=None):
    """Run `task` on the scan's served volume, save every blob as a measurement; returns the new
    measurements (store rows with mask_bbox in values), largest first."""
    if task not in ALL_TASKS:
        raise ValueError(f"unknown task {task!r}")
    row = db.one("SELECT * FROM series WHERE series_uid=?", (uid,))
    if not row:
        raise ValueError("series not found")
    nii = volume3d.ensure_volume(uid)
    if progress:
        progress(f"TotalSegmentator looking for {TASK_WORDS[task]}")
    with tempfile.TemporaryDirectory(prefix="mv-lesions-") as tmp:
        out = Path(tmp) / "seg"
        run_task(nii, task, out)
        scan_img = nib.load(str(nii))
        scan = np.asarray(scan_img.dataobj, dtype=np.float32)
        grid = _lps_grid(scan_img)
        vox_ml = float(abs(np.linalg.det(np.asarray(scan_img.affine)[:3, :3]))) / 1000.0
        spacing = grid[1]
        found = []
        for stem, cls in ALL_TASKS[task].items():
            p = out / f"{stem}.nii.gz"
            if not p.exists():
                continue
            mimg = nib.load(str(p))
            m = np.asarray(mimg.dataobj) > 0
            if m.shape != scan.shape:
                log.warning("%s mask %s not on the scan grid (%s vs %s)", task, stem, m.shape, scan.shape)
                continue
            for blob, n in components(m, vox_ml):
                found.append((cls, blob, n))
    replace_previous(uid, task)
    found.sort(key=lambda f: -f[2])
    counters = {}
    made = []
    for cls, blob, n in found:
        counters[cls] = counters.get(cls, 0) + 1
        bbox, crop, (xs, ys, zs) = _bbox(grid, blob)
        centre = np.asarray(grid[0]) + np.asarray(grid[2]).reshape(3, 3) @ (
            np.array([xs.mean(), ys.mean(), zs.mean()]) * np.asarray(spacing))
        values = {"volume_ml": round(n * vox_ml, 4), "voxels": int(n), "tolerance": _tolerance(scan, blob),
                  "mask_bbox": bbox, "axes_mm": widths_mm(xs, ys, zs, spacing), "source": source_of(task)}
        edge = blob & ~ndimage.binary_erosion(blob, ndimage.generate_binary_structure(3, 1), border_value=0)
        prec = {"ml": round(float(edge.sum()) * vox_ml * 0.5, 4)}
        mid = store.create(study_uid=row["study_uid"], series_uid=uid, kind="volume_grow",
                           label=f"{cls} {counters[cls]}", color=PALETTE[store.count() % len(PALETTE)],
                           points_lps=[[float(v) for v in centre]], values_json=values, precision_json=prec,
                           note=f"Found by TotalSegmentator ({task})")
        _save_mask(mid, crop)
        made.append(store.get(mid))
    return made
