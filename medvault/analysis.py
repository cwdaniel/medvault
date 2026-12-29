"""The AI pipeline.

For every series:
  * vision model (MedGemma via Ollama) reads a handful of representative images
    and notes anything that looks abnormal ("FLAG: yes/no")
  * CT stacks also go through TotalSegmentator: organ/bone/vessel maps, volumes,
    left-right asymmetry checks and a coloured overlay for the viewer
  * one MR series per study (mr_auto_pick; any other on request) goes through
    TotalSegmentator's total_mr task: brain / spinal cord / vertebrae / organ labels for the 3D
    view and their volumes (no 2D overlay)
Then a text model writes one plain-language summary per study.
"""
import json
import logging
import re
import shutil
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from . import config, db, gpu, imaging, ollama_client, pains, places, stack, volume3d
from .importer import _safe
from .profiles import store as profile_store
from .records import context as record_context, journey, pictures

log = logging.getLogger("medvault.analysis")

SYSTEM = (
    "You are a careful radiology assistant helping a patient review their own imaging "
    "before discussing it with their doctor. You are not making a diagnosis. Describe what "
    "you see in plain language, be specific about location, and say clearly when something "
    "looks normal. Never invent findings you cannot see; if the image quality or a single "
    "slice is not enough to judge, say so."
)

# Paired structures where a big left/right difference is worth a look.
PAIR_CHECK = {"kidney", "adrenal_gland", "iliopsoas", "gluteus_maximus", "gluteus_medius",
              "femur", "hip", "autochthon", "lung_upper_lobe", "common_carotid_artery",
              "iliac_artery", "iliac_vena", "humerus", "scapula", "clavicula"}
ASYM_RATIO = 1.35


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _study_context(study, series):
    parts = [f"Study: {study.get('description') or 'unknown'}",
             f"Series: {series.get('description') or 'unknown'}",
             f"Modality: {series.get('modality')}"]
    if series.get("body_part"):
        parts.append(f"Body part: {series['body_part']}")
    return "; ".join(parts)


def _kind_hint(study, series):
    text = f"{study.get('description','')} {series.get('description','')} {series.get('body_part','')}".lower()
    mod = (series.get("modality") or "").upper()
    if "esoph" in text or "swallow" in text or mod in ("RF", "XA"):
        return ("This is a fluoroscopic barium swallow (esophagram) frame. Comment on the "
                "contour of the esophagus, any narrowing, outpouching (diverticulum), filling "
                "defect, hiatal hernia or abnormal flow of contrast that is visible in this frame.")
    if "spine" in text or "c-spine" in text or "cervical" in text:
        return ("This is a cervical spine X-ray. Comment on alignment, vertebral body height, "
                "disc space narrowing, bone spurs (osteophytes), and anything that looks like "
                "a fracture or soft-tissue swelling.")
    if mod == "MR" and ("brain" in text or "head" in text):
        return ("This is a brain MRI slice. Note the sequence if you can tell (T1, T2, FLAIR, "
                "DWI). Comment on symmetry, ventricles, white matter bright spots, masses, "
                "bleeding, or areas of abnormal signal.")
    if mod == "CT" and ("pelv" in text):
        return ("This is a CT slice of the pelvis. Comment on bladder, bowel, reproductive "
                "organs, bones, lymph nodes and any fluid, mass or abnormal enhancement.")
    if mod == "CT":
        return ("This is a CT slice of the abdomen. Comment on liver, gallbladder, pancreas, "
                "spleen, kidneys, adrenal glands, bowel, vessels, bones and any fluid, mass, "
                "stone or abnormal enhancement visible on this slice.")
    return "Comment on anything that looks abnormal or worth a closer look."


FLAG_RE = re.compile(r"FLAG\s*:\s*(yes|no)", re.I)

# Where on the image a finding is. The UI (index.html, parseNote) parses the same syntax and
# draws the boxes; keep the two in step if you change it.
BOX_FORMAT = ("BOX: [x1, y1, x2, y2] — the rectangle around that spot on a 0-1000 scale, "
              "where 0,0 is the top-left corner of the image and 1000,1000 the bottom-right")
BOX_RE = re.compile(r"\s*BOX\s*:?\s*\[[^\]]*\]", re.I)


def _flag(text):
    m = FLAG_RE.search(text or "")
    return (m.group(1).lower() == "yes") if m else None


def strip_boxes(text):
    return BOX_RE.sub("", text or "")


REPEAT_NOTE = "(The AI started repeating itself here — the repeats were removed.)"


def clean_repeats(text):
    """Drop lines the model already wrote. Small models sometimes loop on one sentence until
    they hit the length limit; this keeps the useful first part. Safe to run more than once."""
    if not text:
        return text
    from difflib import SequenceMatcher
    lines = text.split("\n")
    flag_line = next((l for l in reversed(lines) if FLAG_RE.search(l)), None)
    seen, out, keys, pos, dropped = set(), [], [], [], 0
    # A real report may list 3-4 similar lines ("The liver appears normal." "The spleen appears
    # normal."); a stuck model writes dozens ("...how far", "...how high"). LOOP_RUN sits between.
    LOOP_RUN, KEEP = 7, 3
    run = 0  # how many lines in a row were near-copies of the line before
    for line in lines:
        key = re.sub(r"^[\s*\-•\d.)]+", "", BOX_RE.sub("", line)).strip().lower()
        if len(key) >= 12:
            # exact repeat, or the cut-off start of a line we already have
            if key in seen or any(s.startswith(key) for s in seen):
                dropped += 1
                continue
            similar = bool(keys) and SequenceMatcher(None, keys[-1], key).ratio() > 0.72
            run = run + 1 if similar else 0
            if run >= LOOP_RUN:
                # stuck on a template: keep the first few lines of the run, drop the rest of the reply
                out = out[:pos[len(keys) - run + KEEP]]
                dropped += run
                break
            seen.add(key)
            keys.append(key)
            pos.append(len(out))
        out.append(line)
    text = "\n".join(out).rstrip()
    if dropped and flag_line and flag_line not in text:
        text += "\n" + flag_line.strip()
    if dropped >= 2 and REPEAT_NOTE not in text:
        text += "\n" + REPEAT_NOTE
    return text


# ---------------------------------------------------------------------------
# patient background (from the DICOM headers + what the user typed in)
# ---------------------------------------------------------------------------

def _date(s):
    from datetime import date
    s = re.sub(r"\D", "", s or "")
    try:
        return date(int(s[:4]), int(s[4:6]), int(s[6:8])) if len(s) >= 8 else None
    except ValueError:
        return None


def _age_at(study, profile):
    born, when = _date(profile.get("dob") or (study or {}).get("patient_birth")), _date((study or {}).get("study_date"))
    if born and when:
        return when.year - born.year - ((when.month, when.day) < (born.month, born.day))
    m = re.match(r"0*(\d+)\s*([YMWD])", (study or {}).get("patient_age") or "")
    if m and m.group(2) == "Y":
        return int(m.group(1))
    if born and not study:
        from datetime import date
        t = date.today()
        return t.year - born.year - ((t.month, t.day) < (born.month, born.day))
    return None


def patient_context(pid, study=None, full=True):
    """Background text about person `pid` for prompts. `full=False` = just age/sex/reason (for
    per-image reads)."""
    if not isinstance(pid, int):   # a caller that left the person out must not get blanks quietly
        raise TypeError("patient_context needs the profile's id")
    p = profile_store.get_info(pid)
    sex = p.get("sex") or {"M": "male", "F": "female"}.get(((study or {}).get("patient_sex") or "").upper(), "")
    age = _age_at(study, p)
    who = " ".join(x for x in (f"{age}-year-old" if age is not None else "", sex) if x)
    lines = [f"Patient: {who}" + (" at the time of this exam" if study and age is not None else "")] if who else []
    if full:
        for k, label in (("conditions", "Medical history / conditions"), ("medications", "Medications"),
                         ("allergies", "Allergies"), ("surgeries", "Past surgeries / procedures"),
                         ("family", "Family history"), ("other", "Other notes from the patient")):
            if p.get(k):
                lines.append(f"{label}: {p[k]}")
        if hurts := pains.current(pid):
            lines.append("Where it hurts now, as they marked it on a body: " + " | ".join(p["text"] for p in hurts))
    if study and study.get("reason"):
        lines.append(f"Reason for this exam / symptoms: {study['reason']}")
    if study and full and study.get("clinical_notes"):
        lines.append(f"Doctor's or radiologist's notes for this exam: {study['clinical_notes'][:4000]}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# vision pass
# ---------------------------------------------------------------------------

def vision_series(series_uid, progress=None, n_images=None, *, profile_id):
    series, study = db.scan_of(profile_id, series_uid)
    idx = imaging.complete_index(series_uid)
    total = len(idx)
    if total == 0:
        return
    # X-rays have few images: read them all (up to 12). Stacks/cines: sample.
    k = n_images or (min(total, 12) if total <= 12 else config.AUTO_SLICES_PER_SERIES)
    picks = imaging.pick_slices(total, k)
    preset = imaging.default_preset(series)
    db.clear_findings(series_uid, ["vision"], profile_id=profile_id)
    ctx = _study_context(study, series)
    hint = _kind_hint(study, series)
    bg = patient_context(profile_id, study, full=False)
    bg = (f"{bg}\n(Background only — report what you can actually see on this image.)\n") if bg else ""
    first = idx
    for n, pick in enumerate(picks):
        if progress:
            progress(n / len(picks), f"MedGemma reading image {pick + 1}/{len(first)} of {series['description']}")
        idx = imaging.complete_index(series_uid)    # with images that came in meanwhile, this one is in another place
        i, total = places.moves(first.entries, idx.entries)(pick), len(idx)
        png = imaging.render(series_uid, i, preset=preset, max_size=896)
        prompt = (f"{ctx}. Image {i + 1} of {total} in this series.\n{bg}{hint}\n\n"
                  "Reply in this format:\n"
                  "SEEN: one line on what anatomy/view this is.\n"
                  "FINDINGS: short bullet list of anything abnormal or worth a closer look, "
                  "with location (or 'Nothing clearly abnormal on this image'). End each bullet "
                  f"with {BOX_FORMAT}. Leave the BOX off a bullet only if it has no single spot.\n"
                  "FLAG: yes (if anything deserves a closer look) or no\n"
                  "Keep it short: at most 8 bullets, and don't repeat a point.")
        text = clean_repeats(ollama_client.chat(prompt, images=[png], system=SYSTEM, max_tokens=700))
        flag = _flag(text)
        db.add_finding(series["study_uid"], series_uid, "vision", text,
                       title="flag" if flag else ("clear" if flag is False else "unknown"),
                       image_index=i, profile_id=profile_id, now=_where_now(idx))


def ask_image(series_uid, i, question, preset="auto", wc=None, ww=None, *, profile_id):
    series, study = db.scan_of(profile_id, series_uid)
    on_screen, idx = imaging.get_index(series_uid), imaging.complete_index(series_uid)
    i, total = places.moves(on_screen.entries, idx.entries)(i), len(idx)
    png = imaging.render(series_uid, i, preset=preset, max_size=896, wc=wc, ww=ww)
    bg = patient_context(profile_id, study)
    prompt = (f"{_study_context(study, series)}. Image {i + 1} of {total}.\n"
              + (f"{bg}\n" if bg else "") +
              f"{_kind_hint(study, series)}\n\nQuestion from the patient: {question}\n\n"
              f"When you mention a specific spot on the image, put {BOX_FORMAT} right after it.")
    text = clean_repeats(ollama_client.chat(prompt, images=[png], system=SYSTEM, wait=False))
    db.add_finding(series["study_uid"], series_uid, "question", text, title=question, image_index=i,
                   profile_id=profile_id, now=_where_now(idx))
    return text


DOCUMENT_SYSTEM = (
    "You are a careful assistant helping a patient understand the pictures in their own medical documents, such as photos of the "
    "retina, eye scans, heart tracings or ultrasound pictures, before they talk to their doctor. You are not making a diagnosis. Say "
    "first what kind of picture it is and, if it is printed there, of which side. Then describe in plain language what you see and where, "
    "what looks usual, and what a doctor may want to look at more closely. Numbers come only from the printed text. Never invent "
    "findings you cannot see; if a picture is too small or unclear to judge, say so."
)


def ask_document(pid, f, question, page=None):
    """What the picture model sees in one of pid's documents (a row of record_files)."""
    if f["profile_id"] != pid:
        raise ValueError("not this person's document")
    shown, text, total = pictures.of(f, page)
    bg = patient_context(pid)
    prompt = (f"The document '{f['name']}' ({total} page{'' if total == 1 else 's'}). "
              + " ".join(f"Picture {n} is {what}." for n, (what, _) in enumerate(shown, 1)) + "\n"
              + (f"{bg}\n" if bg else "") + (f'What is printed there:\n"""\n{text[:4000]}\n"""\n' if text else "")
              + f"\nQuestion from the patient: {question}")
    return clean_repeats(ollama_client.chat(prompt, images=[png for _, png in shown], system=DOCUMENT_SYSTEM, wait=False))


def _where_now(idx):
    """For db.add_finding: something was found in the series as it was in `idx`. The AI takes its time, and new
    images can have come in meanwhile, so it goes to where its image is by then. OSError if that can't be found out
    just now: nothing is stored."""
    def now(content, image_index):
        try:
            place = places.moves(idx.entries, imaging.complete_index(idx.series_uid).entries)
        except KeyError:        # deleted, so it won't be stored either
            return content, image_index
        return places.organs(content, place) if isinstance(content, dict) else content, place(image_index)
    return now


# ---------------------------------------------------------------------------
# TotalSegmentator pass (CT only)
# ---------------------------------------------------------------------------

def totalseg_available():
    return shutil.which(config.TOTALSEG_CMD) is not None


def _results_dir(series_uid):
    d = config.RESULTS_DIR / _safe(series_uid)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _to_nifti(series_uid, out_path):
    """Write the series as NIfTI (stack.read, so a tilted scan doesn't lean) and return slice-order -> file path."""
    import SimpleITK as sitk
    series = db.one("SELECT * FROM series WHERE series_uid=?", (series_uid,))
    names = sitk.ImageSeriesReader.GetGDCMSeriesFileNames(series["path"])
    if not names:
        raise RuntimeError("No readable CT slices for conversion")
    sitk.WriteImage(stack.read(names), str(out_path))
    return [str(Path(n).resolve()) for n in names]


def totalseg_series(series_uid, progress=None, *, profile_id):
    series, _ = db.scan_of(profile_id, series_uid)
    if (series["modality"] or "").upper() != "CT":
        return
    idx = imaging.complete_index(series_uid)
    if len(idx) < 20 or any(f is not None for _, f in idx.entries):
        return  # scouts / multi-frame: not a real volume
    reason = volume3d.why_not(series)
    if reason:      # its organs would get a wrong size
        db.clear_findings(series_uid, ["totalseg"], profile_id=profile_id)
        db.add_finding(series["study_uid"], series_uid, "totalseg",
                       {"error": f"Organs can't be mapped on this scan: {reason}."}, profile_id=profile_id)
        return
    if not totalseg_available():
        db.clear_findings(series_uid, ["totalseg"], profile_id=profile_id)
        db.add_finding(series["study_uid"], series_uid, "totalseg",
                       {"error": "TotalSegmentator is not installed (run setup.bat again)."},
                       profile_id=profile_id)
        return
    rd = _results_dir(series_uid)
    nii = rd / "ct.nii.gz"
    seg_dir = rd / "seg"
    # ct.nii.gz is about to be rewritten: drop the 3D label map built on the old one, write the
    # new ct.nii.gz atomically, and let TotalSegmentator write to seg.partial so the 3D view
    # never builds labels from a half-written mask set.
    seg_tmp = rd / "seg.partial"
    # GPU first: the old map is only cleared once there is room to make the new one. That can take
    # long, so only then is it asked (by saying what comes next) whether the scan is still theirs.
    with gpu.reserve(progress):
        with volume3d.lock(series_uid):
            if progress:
                progress(0.05, f"Converting {series['description']} for TotalSegmentator")
            volume3d.clear_labels(series_uid)
            order = volume3d.write_ct(series_uid)
            moved = stack.moves(order)      # now: an image can be in use when the organs are done
            for d in (seg_dir, seg_tmp):
                if d.exists():
                    shutil.rmtree(d)
        cmd = [config.TOTALSEG_CMD, "-i", str(nii), "-o", str(seg_tmp), "--statistics"]
        if config.TOTALSEG_FAST:
            cmd.append("--fast")
        if progress:
            progress(0.15, f"TotalSegmentator mapping organs in {series['description']} (first run downloads models)")
        with _masks_into(series_uid, seg_tmp, seg_dir):
            proc = gpu.run_reserved(cmd[1:])
            if proc.returncode != 0:
                raise RuntimeError("TotalSegmentator failed: " + (proc.stderr or proc.stdout)[-800:])
            if progress:
                progress(0.8, "Building overlay and checking volumes")
    stats_path = seg_dir / "statistics.json"
    stats = json.loads(stats_path.read_text()) if stats_path.exists() else {}
    overlay = _build_overlay(seg_dir, rd, order, idx, moved)
    _overlay_cache.pop(series_uid, None)
    result = summarize_stats(stats, overlay.get("slices", {}))
    result["overlay"] = bool(overlay.get("ok"))
    result["modality"], result["intensity_unit"] = "CT", "HU"
    imaging.complete_index(series_uid)      # or it ends here: better the old ones than none
    db.clear_findings(series_uid, ["totalseg"], profile_id=profile_id)
    db.add_finding(series["study_uid"], series_uid, "totalseg", result, profile_id=profile_id, now=_where_now(idx))
    if progress:
        progress(0.9, "Building the 3D structure map")
    try:  # merged label map for the 3D view; never let it break the organ results above
        with volume3d.lock(series_uid):
            volume3d.build_labels(series_uid)
    except Exception:
        _labels_failed(series_uid, profile_id)


def _labels_failed(series_uid, profile_id):
    if db.profile_of_series(series_uid) == profile_id:     # else it's gone, which the job sees for itself
        log.exception("couldn't build 3D labels for %s", series_uid)


@contextmanager
def _masks_into(series_uid, tmp, folder):
    """TotalSegmentator writes into tmp here. That becomes `folder` if all of it went well, and goes if
    not: the folder around it may be somebody else's by then."""
    try:
        yield
        with volume3d.lock(series_uid):
            tmp.rename(folder)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# TotalSegmentator on MR (total_mr): labels for the 3D view
# ---------------------------------------------------------------------------

# classify() kinds never picked automatically: diffusion / maps / susceptibility
_MR_AUTO_SKIP = {"adc", "dwi", "swi"}
# series classify() could not name (kind None) are last-resort candidates unless the
# description says they are not an anatomical stack
_MR_NOT_ANATOMY = re.compile(r"localiz|localis|scout|survey|calibrat|paperwork|protocol|recon|"
                             r"_mpr(?!age)|(?<![a-z0-9])b0(?![a-z0-9])", re.I)
# names of 3D anatomical acquisitions that often lack "t1" in the description
_MR_3D_NAME = re.compile(r"(?<![a-z])(bravo|spgr|fspgr|vibe|cube|space|tfe|mprage|3d)", re.I)


def mr_not_structural(row, study, head):
    """(classify() info, True when this MR series is not a structural anatomical stack):
    diffusion / ADC / SWI, or an unnamed series that is a localizer, reconstruction, b0 or a
    DERIVED / SECONDARY image. Shared by mr_auto_pick and brain detail (synthseg.why_not)."""
    from .compare.pairing import classify
    info = classify(row, study, head)
    if info.kind in _MR_AUTO_SKIP:
        return info, True
    if info.kind is None:
        image_type = [str(v).upper() for v in (getattr(head, "ImageType", None) or [])]
        if (_MR_NOT_ANATOMY.search(row.get("description") or "")
                or "DERIVED" in image_type or "SECONDARY" in image_type):
            return info, True
    return info, False


def _mr_candidate(row, study):
    """Sort key for mr_auto_pick (smaller = better), or None if the series is not a candidate."""
    if (row.get("modality") or "").upper() != "MR" or not volume3d.eligible(row):
        return None
    try:
        idx = imaging.get_index(row["series_uid"])
        head = idx.first
    except Exception:
        return None
    info, skip = mr_not_structural(row, study, head)
    if skip:
        return None
    desc = row.get("description") or ""
    n = len(idx.entries)

    def num(v, default):
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    thick = abs(num(getattr(head, "SliceThickness", None), 99.0))
    try:
        px = [float(v) for v in head.PixelSpacing]
    except Exception:
        px = [1.0, 1.0]
    voxel = px[0] * px[1] * abs(num(getattr(head, "SpacingBetweenSlices", None), thick))
    num_ = row.get("series_number")
    num_ = num_ if num_ is not None else 10**9
    # 1) a 3D T1, 2) a 3D-named anatomical stack, 3) other known kinds, 4) unnamed leftovers;
    # then before contrast, thinnest slices / most slices / smallest voxels
    if info.kind == "t1_3d":
        return (0, info.contrast, thick, -n, voxel, num_)
    tier = 1 if _MR_3D_NAME.search(desc) else 3 if info.kind is None else 2
    return (tier, info.contrast, -n, voxel, thick, num_)


def mr_auto_pick(study_uid):
    """The one MR series of a study segmented automatically: the best 3D-capable anatomical
    stack - a 3D T1 (thinnest, then most slices) if there is one, else the eligible MR series
    with the most slices and smallest voxels; pre-contrast preferred. Diffusion, ADC, SWI,
    scouts and derived reformats are never picked. None when no series qualifies."""
    study = db.one("SELECT * FROM studies WHERE study_uid=?", (study_uid,)) or {}
    best = None
    for row in db.rows("SELECT * FROM series WHERE study_uid=? AND hidden=0 AND UPPER(modality)='MR'",
                       (study_uid,)):
        key = _mr_candidate(row, study)
        if key is not None and (best is None or key < best[0]):
            best = (key, row["series_uid"])
    return best[1] if best else None


HIDDEN_REASON = "This series is hidden — unhide it first"


def can_segment_mr(row):
    """None if totalseg_mr_series can run on this series, else a plain-language reason."""
    if not row:
        return "series not found"
    if (row.get("modality") or "").upper() != "MR":
        return f"structure mapping on demand is for MR series (this series is {row.get('modality') or 'unknown'})"
    if row.get("hidden"):
        return HIDDEN_REASON
    reason = volume3d.why_not(row)
    if reason:
        return reason
    if not totalseg_available():
        return "TotalSegmentator is not installed (run setup.bat again)"
    return None


def mr_labels_current(series_uid):
    """True when the series already has a usable structure map: labels exist, no refusal
    marker, they are on the served volume's grid and the volume's DICOM stamp is unchanged."""
    return volume3d.labels_current(series_uid)


def totalseg_mr_series(series_uid, progress=None, *, profile_id):
    """TotalSegmentator `-ta total_mr` on the exact volume.nii.gz the 3D view serves, so the
    masks (seg/) and the merged labels.nii.gz share its grid by construction. Writes a "totalseg"
    finding (modality MR, intensity_unit "signal", overlay false). Returns True if it ran."""
    series, _ = db.scan_of(profile_id, series_uid)
    if (series["modality"] or "").upper() != "MR" or not volume3d.eligible(series):
        return False
    if not totalseg_available():
        db.clear_findings(series_uid, ["totalseg"], profile_id=profile_id)
        db.add_finding(series["study_uid"], series_uid, "totalseg",
                       {"error": "TotalSegmentator is not installed (run setup.bat again).",
                        "modality": "MR"}, profile_id=profile_id)
        return False
    rd = _results_dir(series_uid)
    seg_dir, seg_tmp = rd / "seg", rd / "seg.partial"
    # GPU first, and then the question whether the scan is still theirs, as in totalseg_series
    with gpu.reserve(progress):
        with volume3d.lock(series_uid):
            if progress:
                progress(0.05, f"Preparing {series['description']} for structure mapping")
            volume3d.clear_labels(series_uid)
            vol = volume3d.ensure_volume(series_uid)
            for d in (seg_dir, seg_tmp):
                if d.exists():
                    shutil.rmtree(d)
        cmd = [config.TOTALSEG_CMD, "-i", str(vol), "-o", str(seg_tmp), "-ta", "total_mr", "--statistics"]
        if config.TOTALSEG_FAST:
            cmd.append("--fast")
        if progress:
            progress(0.15, f"TotalSegmentator mapping structures in {series['description']} "
                           "(first run downloads the MR models)")
        with _masks_into(series_uid, seg_tmp, seg_dir):
            proc = gpu.run_reserved(cmd[1:])
            if proc.returncode != 0:
                raise RuntimeError("TotalSegmentator (MR) failed: " + (proc.stderr or proc.stdout)[-800:])
            if progress:
                progress(0.85, "Building the 3D structure map")
    stats_path = seg_dir / "statistics.json"
    stats = json.loads(stats_path.read_text()) if stats_path.exists() else {}
    result = summarize_stats(stats, {}, expected=())
    result.update({"overlay": False, "modality": "MR", "intensity_unit": "signal"})
    mapping = None
    try:
        with volume3d.lock(series_uid):
            mapping = volume3d.build_labels(series_uid)
    except Exception:
        _labels_failed(series_uid, profile_id)
    if mapping:
        # found, but cut off by the edge of the scan: TotalSegmentator reports volume 0 for
        # those (a partial volume would mislead), so they are in 3D but not in "structures"
        result["at_edge"] = sorted(n for n in mapping.values() if stats and
                                   not float((stats.get(n) or {}).get("volume", 0) or 0))
    else:
        result["at_edge"] = []
    db.clear_findings(series_uid, ["totalseg"], profile_id=profile_id)
    db.add_finding(series["study_uid"], series_uid, "totalseg", result, profile_id=profile_id)
    return True


_CT_EXPECTED = ("kidney_left", "kidney_right", "spleen", "liver", "gallbladder")


def summarize_stats(stats, slices, expected=_CT_EXPECTED):
    structures = []
    for name, s in stats.items():
        vol_ml = float(s.get("volume", 0) or 0) / 1000.0
        if vol_ml <= 0.05:
            continue
        structures.append({"name": name, "volume_ml": round(vol_ml, 1),
                           "mean_hu": round(float(s.get("intensity", 0) or 0), 1),
                           "slice": slices.get(name)})
    structures.sort(key=lambda x: x["name"])
    by = {s["name"]: s for s in structures}
    flags = []
    for s in structures:
        n = s["name"]
        if not n.endswith("_left"):
            continue
        base = n[: -len("_left")]
        r = by.get(base + "_right")
        if not r or base not in PAIR_CHECK:
            continue
        a, b = s["volume_ml"], r["volume_ml"]
        if min(a, b) < 1:
            continue
        ratio = max(a, b) / min(a, b)
        if ratio >= ASYM_RATIO:
            bigger = "left" if a > b else "right"
            flags.append({
                "structure": base, "ratio": round(ratio, 2), "left_ml": a, "right_ml": b,
                "slice": s.get("slice") or r.get("slice"),
                "note": f"{base.replace('_', ' ')}: {bigger} side is {ratio:.1f}× the other "
                        f"({a} vs {b} mL). Can be real, or just cut off at the scan edge."})
    present = {s["name"] for s in structures}
    missing = [m for m in expected if m not in present and stats]
    return {"structures": structures, "flags": flags, "not_found": missing}


def _build_overlay(seg_dir, rd, order, idx, moved=None):
    """Combine the per-structure masks into one label volume aligned with our slice order. moved: stack.moves(order)."""
    try:
        import SimpleITK as sitk
    except ImportError:
        return {"ok": False}
    masks = sorted(seg_dir.glob("*.nii.gz"))
    if not masks:
        return {"ok": False}
    labels, names, slices = None, [], {}
    for lab, m in enumerate(masks, start=1):
        arr = sitk.GetArrayFromImage(sitk.ReadImage(str(m)))  # z, y, x
        if not arr.any():
            continue
        if labels is None:
            labels = np.zeros(arr.shape, dtype=np.uint8 if len(masks) < 255 else np.uint16)
        name = m.name[: -len(".nii.gz")]
        labels[arr > 0] = lab
        names.append((lab, name))
        per_z = arr.reshape(arr.shape[0], -1).sum(1)
        slices[name] = int(np.argmax(per_z))  # z index (NIfTI order) — remapped below
    if labels is None:
        return {"ok": False}
    # map NIfTI z -> our viewer index via file paths
    path_to_view = {str(Path(p).resolve()): i for i, (p, _) in enumerate(idx.entries)}
    z_to_view = [path_to_view.get(p, -1) for p in order]
    if len(z_to_view) != labels.shape[0] or min(z_to_view) < 0:
        log.warning("Overlay alignment failed; skipping overlay")
        return {"ok": False, "slices": {}}
    labels = stack.as_images(labels, moved)
    view_labels = np.zeros_like(labels)
    for z, v in enumerate(z_to_view):
        view_labels[v] = labels[z]
    slices = {k: z_to_view[z] for k, z in slices.items()}
    np.savez_compressed(rd / "overlay.npz", labels=view_labels,
                        names=np.array([f"{l}:{n}" for l, n in names]))
    return {"ok": True, "slices": slices}


def label_palette(max_id):
    """RGB per organ label number (row = label id; row 0 = background, unused).

    The one source of organ colours: the 2D overlay PNGs and the 3D viewer
    (/api/series/{uid}/labels-colors.json) both use it, and label numbers mean the same structure
    in overlay.npz and labels.nii.gz, so an organ has the same colour in 2D and 3D. The rows are a
    fixed seeded sequence, so a given id gets the same colour whatever max_id is."""
    rng = np.random.default_rng(7)
    return rng.integers(60, 255, size=(int(max_id) + 1, 3), dtype=np.uint8)


def label_colors(ids):
    """{"<id>": [r, g, b]} for the given label numbers (see label_palette)."""
    ids = sorted({int(i) for i in ids if int(i) > 0})
    if not ids:
        return {}
    pal = label_palette(ids[-1])
    return {str(i): [int(c) for c in pal[i]] for i in ids}


_overlay_cache = {}


def has_overlay(series_uid):
    """Its layers are the images there were when it was made. With others in between, the organs would be drawn
    on the wrong ones, so until the next organ map there is none."""
    try:
        with zipfile.ZipFile(volume3d._dir(series_uid) / "overlay.npz") as z, z.open("labels.npy") as f:
            np.lib.format.read_magic(f)
            layers = np.lib.format.read_array_header_1_0(f)[0][0]      # only the size, not all of it
    except FileNotFoundError:
        return False
    return layers == len(imaging.get_index(series_uid))


def _overlay(series_uid):
    p = volume3d._dir(series_uid) / "overlay.npz"      # looking for it makes no folder
    if not has_overlay(series_uid):
        return None
    if series_uid not in _overlay_cache:
        _overlay_cache.clear()
        d = np.load(p)
        names = dict(s.split(":", 1) for s in d["names"])
        pal = label_palette(int(d["labels"].max()))
        _overlay_cache[series_uid] = (d["labels"], names, pal)
    return _overlay_cache[series_uid]


def overlay_png(series_uid, i):
    import io
    from PIL import Image
    ov = _overlay(series_uid)
    if ov is None:
        return None
    lab, _, pal = ov
    i = max(0, min(i, lab.shape[0] - 1))
    sl = lab[i].astype(np.int32)
    rgba = np.zeros(sl.shape + (4,), np.uint8)
    nz = sl > 0
    rgba[nz, :3] = pal[sl[nz]]
    rgba[nz, 3] = 110
    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, "PNG")
    return buf.getvalue()


def overlay_label_at(series_uid, i, x, y):
    ov = _overlay(series_uid)
    if ov is None:
        return None
    lab, names, _ = ov
    i = max(0, min(i, lab.shape[0] - 1))
    if not (0 <= y < lab.shape[1] and 0 <= x < lab.shape[2]):
        return None
    v = int(lab[i, y, x])
    return names.get(str(v)) if v else None


def flagged_structure_boxes(series_uid, i):
    """Boxes (fractions of image width/height) around TotalSegmentator-flagged structures on slice i."""
    f = db.one("SELECT content FROM findings WHERE series_uid=? AND kind='totalseg'", (series_uid,))
    try:
        flags = json.loads(f["content"]).get("flags", []) if f else []
    except Exception:
        flags = []
    ov = _overlay(series_uid) if flags else None
    if ov is None:
        return []
    lab, names, _ = ov
    sl = lab[max(0, min(i, lab.shape[0] - 1))]
    h, w = sl.shape
    out = []
    for fl in flags:
        base = fl.get("structure", "")
        for v, n in names.items():
            if n not in (base, base + "_left", base + "_right"):
                continue
            ys, xs = np.nonzero(sl == int(v))
            if ys.size < 10:  # not (really) on this slice
                continue
            out.append({"label": n.replace("_", " "), "note": fl.get("note", ""),
                        "box": [float(xs.min() / w), float(ys.min() / h),
                                float((xs.max() + 1) / w), float((ys.max() + 1) / h)]})
    return out


# ---------------------------------------------------------------------------
# study summary
# ---------------------------------------------------------------------------

def summarize_study(study_uid, progress=None, *, profile_id):
    study = db.study_of(profile_id, study_uid)
    series = {s["series_uid"]: s for s in db.rows("SELECT * FROM series WHERE study_uid=?", (study_uid,))}
    notes = []
    for f in db.rows("SELECT * FROM findings WHERE study_uid=? AND kind IN ('vision','totalseg') "
                     "ORDER BY series_uid, image_index", (study_uid,)):
        s = series.get(f["series_uid"], {})
        label = s.get("description") or "series"
        if f["kind"] == "vision":
            notes.append(f"[{label}, image {(f['image_index'] or 0) + 1}] "
                         f"{strip_boxes(clean_repeats(f['content'])).replace(REPEAT_NOTE, '')}")
        else:
            try:
                r = json.loads(f["content"])
            except Exception:
                continue
            for fl in r.get("flags", []):
                notes.append(f"[{label}, organ measurement] {fl['note']}")
            if r.get("not_found"):
                notes.append(f"[{label}, organ measurement] Not detected by segmentation: "
                             f"{', '.join(r['not_found'])} (may be removed, outside the scan, or a miss).")
    if not notes:
        return
    if progress:
        progress(0.9, "Writing study summary")
    bg = patient_context(profile_id, study)
    prompt = (
        f"Study: {study.get('description')} ({study.get('study_date')}).\n"
        + (f"{bg}\nUse this background to judge what matters, but only report what the notes support.\n\n"
           if bg else "") +
        "Below are automated notes from an AI that looked at individual images, plus organ "
        "measurements. The image-level AI often over-calls things, so weigh consistency across "
        "images.\n\n" + "\n".join(notes)[:24000] + "\n\n"
        "Write for the patient, in plain language:\n"
        "1. Overview (2-3 sentences).\n"
        "2. 'Worth asking your doctor about': bullet list, each with where it was seen "
        "(series + image number) and why. Only include things with real support in the notes.\n"
        "3. 'Looked normal': short list.\n"
        "4. One sentence reminding them this is AI output and the radiologist's report is the reference."
    )
    text = clean_repeats(ollama_client.chat(prompt, model=config.TEXT_MODEL, system=SYSTEM,
                                            max_tokens=1500, num_ctx=16384))
    db.store_summary(study_uid, text, profile_id=profile_id)


# ---------------------------------------------------------------------------
# general chat ("Ask the AI" — no image needed)
# ---------------------------------------------------------------------------

CHAT_SYSTEM = (
    "You are a knowledgeable, careful medical assistant talking with a patient about their own "
    "health and imaging exams. Explain things in plain language, give balanced information about "
    "what findings or symptoms can mean (common and less common explanations), and suggest good "
    "questions to ask their doctor. You are not their doctor and cannot diagnose; say so when it "
    "matters, and tell them plainly to seek urgent care if something they describe sounds urgent. "
    "If their records are included below, use them, and say which exam you are referring to. "
    "Never invent results that are not in the records."
)


def records_context(pid, max_chars=16000):
    """That person's health info, an overview of their health records, and each of their studies' details
    and AI summary, newest first."""
    parts = []
    bg = patient_context(pid)
    if bg:
        parts.append(bg)
    records = record_context.overview(pid)
    if records:
        parts.append(records)
    if so_far := journey.brief(pid):
        parts.append(so_far)
    info = profile_store.get_info(pid)
    for s in db.rows("SELECT * FROM studies WHERE profile_id=? ORDER BY study_date DESC", (pid,)):
        d = s.get("study_date") or ""
        head = f"--- Exam: {s.get('description') or 'untitled'} on {d[:4]}-{d[4:6]}-{d[6:8]} ({s.get('modalities')})"
        body = [head]
        age = _age_at(s, info)
        if age is not None:
            body.append(f"Age at exam: {age}")
        if s.get("reason"):
            body.append(f"Reason for exam: {s['reason']}")
        if s.get("clinical_notes"):
            body.append(f"Doctor's/radiologist's notes: {s['clinical_notes'][:3000]}")
        if s.get("summary"):
            body.append(f"AI summary of the images:\n{clean_repeats(s['summary'])[:3000]}")
        parts.append("\n".join(body))
    return "\n\n".join(parts)[:max_chars]


class ChatNotFound(ValueError):
    """No such conversation, or it is somebody else's: the same answer for both."""

    def __init__(self):
        super().__init__("Not found")


class ChatLocked(Exception):
    """A scan it talked about has moved to another person, so it can't go on."""

    def __init__(self):
        super().__init__("This conversation is from before a scan was moved. Start a new one.")


def check_chat(pid, conv_id):
    """Raise unless pid may add to conversation conv_id (None = a new one)."""
    if conv_id is None:
        return
    # the number comes from the browser: anything else can't be one of ours
    c = db.chat(conv_id) if isinstance(conv_id, int) and 0 < conv_id < 2 ** 63 else None
    if not c or c["profile_id"] != pid:
        raise ChatNotFound()
    if c["locked_at"] is not None:
        raise ChatLocked()


def chat_reply(pid, conv_id, message, include_records=True):
    """Add the user's message to one of pid's conversations (new one if conv_id is None) and get
    a reply."""
    check_chat(pid, conv_id)
    history = db.rows("SELECT role, content FROM chat_messages WHERE conv_id=? ORDER BY id", (conv_id,))[-20:]
    system = CHAT_SYSTEM
    if include_records:
        rec = records_context(pid)
        if rec:
            system += "\n\nThe patient's records in MedVault:\n" + rec
    text = clean_repeats(ollama_client.chat(message, model=config.TEXT_MODEL, system=system, wait=False,
                                            history=history, temperature=0.4,
                                            max_tokens=1500, num_ctx=16384))
    # saved only once the AI has answered, so a failed request doesn't leave a dangling question
    now = time.time()
    conv_id = db.save_turn(pid, conv_id, [("user", message, now, None),
                                          ("assistant", text, now, None)])
    return conv_id, text
