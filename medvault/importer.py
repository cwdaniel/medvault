"""Finds DICOM files anywhere under a folder (a CD, USB stick or a normal folder),
copies them into the MedVault library and records them in the database.

Imaging CDs ship with a viewer program, autorun files, DLLs and so on. We ignore
all of that and only keep files that actually parse as DICOM images."""
import hashlib
import logging
import os
import re
import shutil
from pathlib import Path

import pydicom
from pydicom.errors import InvalidDicomError

from . import config, db, removal

log = logging.getLogger("medvault.import")

# Extensions that are never DICOM — skipping them makes CD scans much faster.
SKIP_EXT = {
    ".exe", ".dll", ".ini", ".inf", ".txt", ".htm", ".html", ".css", ".js", ".xml",
    ".pdf", ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".ico", ".cab", ".msi", ".bat",
    ".cmd", ".sys", ".ocx", ".chm", ".hlp", ".jar", ".class", ".config", ".manifest",
    ".json", ".zip", ".pak", ".dat", ".lic", ".sh", ".app", ".dylib", ".so", ".mp4",
    ".avi", ".wav", ".ttf", ".otf", ".swf", ".rtf", ".doc", ".docx", ".log", ".cfg",
}
SKIP_NAMES = {"dicomdir", "autorun.inf", "thumbs.db", "desktop.ini"}
SKIP_DIRS = {"viewer", "program files", "system volume information", "$recycle.bin",
             "bin", "lib", "jre", "java", "plugins", "help", "doc", "docs", "redist"}
# Smaller files are never images (the browser upload skips them too: uploads.rules)
MIN_BYTES = 256


def _safe(s, n=40):
    s = re.sub(r"[^A-Za-z0-9._-]", "_", str(s or "unknown"))
    if len(s) > n:  # long UIDs: keep it unique but short enough for Windows' 260-char path limit
        s = s[:24] + "_" + hashlib.sha1(s.encode()).hexdigest()[:12]
    return s


def _str(ds, tag, default=""):
    v = ds.get(tag, default)
    return str(v).strip() if v is not None else default


def candidate_files(root):
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS]
        for name in filenames:
            low = name.lower()
            if low in SKIP_NAMES:
                continue
            ext = os.path.splitext(low)[1]
            if ext in SKIP_EXT:
                continue
            p = Path(dirpath) / name
            try:
                if p.stat().st_size < MIN_BYTES:
                    continue
            except OSError:
                continue
            yield p


def read_header(path):
    try:
        ds = pydicom.dcmread(str(path), stop_before_pixels=True, force=True)
    except (InvalidDicomError, Exception):
        return None
    if "SOPInstanceUID" not in ds or "SeriesInstanceUID" not in ds:
        return None
    if "StudyInstanceUID" not in ds:
        return None
    # Skip structured reports / presentation states / key-object notes: no pixels.
    if _str(ds, "Modality") in ("SR", "PR", "KO", "REG", "DOC"):
        return None
    return ds


def _demographics(ds):
    return {"patient_age": _str(ds, "PatientAge") or None,
            "patient_sex": _str(ds, "PatientSex") or None,
            "patient_birth": _str(ds, "PatientBirthDate") or None}


def backfill_demographics():
    """Studies imported before age/sex were recorded: read them from one stored file."""
    for s in db.rows("SELECT study_uid FROM studies WHERE patient_sex IS NULL AND patient_age IS NULL"):
        se = db.one("SELECT path FROM series WHERE study_uid=? LIMIT 1", (s["study_uid"],))
        f = next(Path(se["path"]).glob("*.dcm"), None) if se else None
        if f is None:
            continue
        try:
            d = _demographics(pydicom.dcmread(str(f), stop_before_pixels=True, force=True))
        except Exception:
            continue
        db.execute("UPDATE studies SET patient_age=?, patient_sex=?, patient_birth=? WHERE study_uid=?",
                   (d["patient_age"], d["patient_sex"], d["patient_birth"], s["study_uid"]))


class PersonDeleted(Exception):
    """The person the scans were for has been deleted."""


def import_folder(root, source_label=None, progress=None, *, profile_id):
    """Import every DICOM under `root` into that person's records. Returns {study_uid: n_files}.

    `progress(done, total, message)` is called as it goes. PersonDeleted if they are deleted
    meanwhile: then nothing of it stays."""
    folders = {}      # series -> where its images go
    try:
        return _import(root, source_label, progress, profile_id, folders)
    except Exception:       # whatever it says: copying into a folder that is going fails as well
        if db.profile_exists(profile_id):
            raise
        with removal.delete() as (_, files):     # what was copied since, and is in no table
            files += folders.values()
        raise PersonDeleted() from None


def _import(root, source_label, progress, profile_id, folders):
    root = Path(root)
    source_label = source_label or str(root)
    files = list(candidate_files(root))
    total = len(files)
    log.info("Scanning %s: %d candidate files", root, total)
    imported = {}
    left_out = set()
    for i, f in enumerate(files):
        if i % 25 == 0:
            if not db.profile_exists(profile_id):
                raise PersonDeleted()
            if progress:
                progress(i, total, f"Scanning {f.name}")
        ds = read_header(f)
        if ds is None:
            continue
        study_uid = _str(ds, "StudyInstanceUID")
        series_uid = _str(ds, "SeriesInstanceUID")
        sop_uid = _str(ds, "SOPInstanceUID")
        modality = _str(ds, "Modality", "OT")

        # A series has one line in the database and that points to one folder. Its images in a second
        # one, under another study, would be found by nobody, and stay when both studies are deleted.
        there = db.one("SELECT study_uid FROM series WHERE series_uid=?", (series_uid,))
        if there and there["study_uid"] != study_uid:
            if series_uid not in left_out:
                left_out.add(series_uid)
                log.warning("Leaving out series %s of study %s: there is a series with that number in study %s",
                            series_uid, study_uid, there["study_uid"])
            continue

        dest_dir = config.LIBRARY_DIR / _safe(study_uid) / _safe(series_uid)
        dest = dest_dir / (_safe(sop_uid) + ".dcm")
        folders[series_uid] = dest_dir
        if not dest.exists():
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, dest)

        stored = db.upsert_study(
            study_uid,
            profile_id=profile_id,
            patient_name=_str(ds, "PatientName").replace("^", " ").strip(),
            patient_id=_str(ds, "PatientID"),
            study_date=_str(ds, "StudyDate"),
            description=_str(ds, "StudyDescription"),
            modalities=modality,
            source=source_label,
            **_demographics(ds),
        )
        sn = ds.get("SeriesNumber")
        stored = stored and db.upsert_series(
            series_uid, study_uid, dest_dir,
            modality=modality,
            description=_str(ds, "SeriesDescription") or f"Series {sn or ''}".strip(),
            body_part=_str(ds, "BodyPartExamined"),
            series_number=int(sn) if sn not in (None, "") else None,
        )
        if not stored and not db.profile_exists(profile_id):
            raise PersonDeleted()
        imported[study_uid] = imported.get(study_uid, 0) + 1

    for series_uid, d in folders.items():
        db.set_series_count(series_uid, len(list(Path(d).glob("*.dcm"))))
    if progress:
        progress(total, total, f"Imported {sum(imported.values())} images "
                               f"from {len(imported)} studies")
    return imported
