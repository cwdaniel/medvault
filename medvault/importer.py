"""Finds DICOM files anywhere under a folder (a CD, USB stick or a normal folder),
copies them into the MedVault library and records them in the database.

Imaging CDs ship with a viewer program, autorun files, DLLs and so on. We ignore
all of that and only keep files that actually parse as DICOM images."""
import hashlib
import logging
import os
import re
import secrets
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

import pydicom
from pydicom.errors import InvalidDicomError

from . import config, db, imaging, places, removal
from .profiles.disc import Patient, birth_date, fullest, one_name, one_spelling, same_name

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


# Folders of our own, next to which (or instead of which) a scan's could end up
_OURS = {"compare", "captures", "incoming", "measure_masks"}


def _safe(s, n=40):
    """The name of a file or folder for this identifier. Files are found through it, so an identifier
    keeps the name it has always had, unless that leads somewhere else: "..", "a." (Windows drops the dot)
    or a name of ours."""
    s = re.sub(r"[^A-Za-z0-9._-]", "_", str(s or "unknown"))
    # long UIDs: keep it unique but short enough for Windows' 260-char path limit
    if len(s) > n or s.endswith(".") or s.lower() in _OURS:
        s = s[:24] + "_" + hashlib.sha1(s.encode()).hexdigest()[:12]
    return s


def new_key(dicom_uid: str) -> str:
    """The key of a new study or series: the disc's identifier and something that is only this copy's, so
    no two people, and no copy deleted before, ever share a key or a folder. It is part of addresses, so
    what a real identifier never has in it is left out (the disc's own is stored next to it)."""
    if not re.fullmatch(r"[A-Za-z0-9._-]{0,64}", dicom_uid):
        dicom_uid = _safe(dicom_uid)
    return f"{dicom_uid}-{secrets.token_hex(4)}"


# Longer than anything a disc may have here (a name: three times 64 characters)
MAX_TEXT = 300


def _whole(ds, tag, default=""):
    """What the disc says. Not half a character, which some old character sets can give: no page can be sent
    with it (as in profiles.api)."""
    v = ds.get(tag, default)
    return str(v).encode("utf-8", "ignore").decode().strip() if v is not None else default


def _str(ds, tag, default=""):
    """Text for people. A damaged or made up disc can have megabytes of it."""
    return _whole(ds, tag, default)[:MAX_TEXT].strip()


def _uid(ds, tag):
    """An identifier. Two that are only different at the end stay two."""
    uid = _whole(ds, tag)
    return uid if len(uid) <= MAX_TEXT else f"{uid[:200]}_{hashlib.sha1(uid.encode()).hexdigest()}"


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
    """The person the import was for has been deleted."""


class FolderChanged(Exception):
    """Another disc is in the drive by now, or a file is gone."""

    def __init__(self):
        super().__init__("The folder changed since MedVault read it. Import it again.")


# ---- what is on a disc ----------------------------------------------------------------------

class ScanFile(NamedTuple):
    """An image on a disc, with the disc's own identifiers, and the patient as it says itself."""
    path: Path
    study: str
    series: str
    image: str
    patient: Patient


def _identity(ds):
    """All of a ScanFile but its path."""
    name = " ".join(_str(ds, "PatientName").replace("^", " ").split())
    return (_uid(ds, "StudyInstanceUID"), _uid(ds, "SeriesInstanceUID"), _uid(ds, "SOPInstanceUID"),
            Patient(name if re.search(r"\w", name) else "", birth_date(_str(ds, "PatientBirthDate"))))


def read_folder(root, progress=None) -> dict[Patient, list[ScanFile]]:
    """The images under `root`, by patient (see _by_patient). Only reads their headers, and stores nothing.
    `progress(done, total, message)` is called as it goes."""
    files = list(candidate_files(root))
    log.info("Reading %d files", len(files))      # not from where: folders are often called after the patient
    scans = []
    for i, path in enumerate(files):
        if progress and i % 25 == 0:     # without the file's name, which can be a patient's
            progress(i, len(files), f"Reading file {i + 1} of {len(files)}")
        ds = read_header(path)
        if ds is not None:
            scans.append(ScanFile(path, *_identity(ds)))
    return _by_patient(scans)


def _by_patient(scans):
    """{Patient: [ScanFile]}. An image that is there twice counts once, and so does a patient whose name is
    written in two ways.

    Some images leave out the name, the birth date or both. Those are the patient's whom the others of their
    study name, so that no study is torn apart. If that could be several, somebody has to say it: they are a
    group of their own, with the study's number. Patient("", "") is left for studies that name nobody."""
    one = one_spelling(f.patient for f in scans)
    named, names, whose, found = {}, {}, {}, {}
    for f in scans:
        named.setdefault(f.study, set()).add(f.patient)
    for study, patients in named.items():
        for said in patients:
            more = [p for p in patients if _says_more(p, said)]
            more = {one[p] for p in more if not any(_says_more(other, p) for other in more)}
            whose[study, said] = one[said]._replace(study=study) if len(more) > 1 else more.pop() if more else one[said]
            names.setdefault(whose[study, said], set()).add(said.name)
    # Some of John A and some of John B can be with John's now, but those are two people: somebody has to say that, too
    for (study, said), patient in whose.items():
        if patient[:2] != one[said][:2] and not one_name(names[patient] - {""}):
            whose[study, said] = one[said]._replace(study=study)
    # those who are named first: that is easier to answer
    for f in sorted(scans, key=lambda f: not any(f.patient)):
        images = found.setdefault(whose[f.study, f.patient], {})
        # of two copies the one that says most, whichever was read first
        images[f[1:4]] = max(images.get(f[1:4], f), f, key=lambda f: (len(f.patient.name), f.patient))
    # and called by their fullest name: an initial can be all that tells twins apart
    return {p._replace(name=fullest((f.patient.name for f in images.values() if one[f.patient] == p._replace(study="")), p.name)):
            list(images.values()) for p, images in found.items()}


def _says_more(p, about):
    """Could p be the patient that `about` is a part of? Then `about` leaves out a name or a birth date that p has."""
    return ((bool(p.name), bool(p.birth)) != (bool(about.name), bool(about.birth)) and about.birth in ("", p.birth)
            and (about.name in ("", p.name) or same_name(about.name, p.name)))


# ---- storing it -----------------------------------------------------------------------------

@dataclass
class _Series:
    dicom_uid: str
    key: str
    folder: Path                    # a new one, for what is copied now
    there: Path | None              # where its images are, if the person has this series already
    old: list = field(default_factory=list)         # and which those are
    files: dict = field(default_factory=dict)       # name in the library -> ScanFile
    copied: list = field(default_factory=list)      # those names, as they are done
    row: dict = field(default_factory=dict)         # what the images say, for its line in the database


@dataclass
class _Study:
    pid: int
    dicom_uid: str
    key: str
    there: bool                     # the person has it already
    series: dict = field(default_factory=dict)      # the disc's identifier -> _Series
    row: dict = field(default_factory=dict)
    modalities: set = field(default_factory=set)


class Stored(NamedTuple):
    added: dict[int, dict[str, int]]     # person -> {our study key: how many images of it are new}
    left_out: int                        # images whose person or study was deleted meanwhile


def store_files(files, pid, source_label, progress=None) -> dict[str, int]:
    """Import these files for one person. Returns {our study key: how many images of it are new}, without
    the studies nothing was missing of. PersonDeleted if they are deleted meanwhile."""
    return store({pid: files}, pid, source_label, progress).added[pid]


def store(wanted, pid, source_label, progress=None) -> Stored:
    """Import files for several people at once, {person: [ScanFile]}. pid is whose import it is: if they are
    deleted meanwhile it ends with PersonDeleted, and nothing of it stays. Of anybody else who is, only
    their part is left out.

    Everything is copied to new folders first, which are noted for removal, and the last step makes them part
    of the library, all in one go. So whatever goes wrong, also if MedVault is closed, no image stays that no
    line in the database points to, and nobody sees half a scan."""
    studies = [s for person, files in wanted.items() for s in _missing(person, files)]
    series = [se for s in studies for se in s.series.values()]
    with db.conn() as c:
        noted = removal.mark(c, [se.folder for se in series] + [se.there / name for se in series if se.there for name in se.files])
    try:
        failed = None
        try:
            _copy_all(studies, progress)
        except FolderChanged:
            raise
        except Exception as e:      # a scratched disc, a full one of ours: what was copied by then can stay
            failed = e
        stored = _take_in(wanted, studies, pid, source_label)
        if failed:
            raise failed
        return stored
    except Exception:       # whatever it says: an upload's own folder goes with the person as well
        if db.profile_exists(pid):
            raise
        raise PersonDeleted() from None
    finally:
        removal.finish(noted)
        for se in series:
            if se.there:        # so nobody goes on with images that were taken back
                imaging.forget(se.key)


def _study_of(pid, dicom_uid, c=None):
    """Our key of the study with this identifier that the person has, or None. Whoever else has it is
    nobody's business."""
    with db.using(c) as c:
        row = c.execute("SELECT study_uid FROM studies WHERE profile_id=? AND dicom_uid=?", (pid, dicom_uid)).fetchone()
    return row and row[0]


def _missing(pid, files):
    """What of these files the person doesn't have yet, as [_Study]. An image that is noted for removal is
    left over from an import that wasn't finished, so it isn't there."""
    studies, noted = {}, {r["path"] for r in db.rows("SELECT path FROM removals")}
    for f in files:
        s = studies.get(f.study)
        if s is None:
            key = _study_of(pid, f.study)
            there = key is not None
            s = studies[f.study] = _Study(pid, f.study, key if there else new_key(f.study), there)
        se = s.series.get(f.series)
        if se is None:
            row = db.one("SELECT series_uid, path FROM series WHERE study_uid=? AND dicom_uid=?", (s.key, f.series))
            fresh = new_key(f.series)
            there = row and Path(row["path"])
            se = s.series[f.series] = _Series(
                f.series, row["series_uid"] if row else fresh, config.LIBRARY_DIR / _safe(s.key) / _safe(fresh), there,
                [p for p in there.glob("*.dcm") if str(p) not in noted] if there else [])
        name = _safe(f.image) + ".dcm"
        if not (se.there and (se.there / name).exists() and str(se.there / name) not in noted):
            se.files.setdefault(name, f)
    for s in studies.values():
        s.series = {uid: se for uid, se in s.series.items() if se.files}
    return [s for s in studies.values() if s.series]


def _copy_all(studies, progress):
    total, done = sum(len(se.files) for s in studies for se in s.series.values()), 0
    for s in studies:
        for se in s.series.values():
            se.folder.mkdir(parents=True)
            for name, f in se.files.items():
                if progress and done % 25 == 0:
                    progress(done, total, f"Copying image {done + 1} of {total}")
                _note(s, se, _copy(f, se.folder / name))
                se.copied.append(name)
                done += 1


def _copy(f, dest):
    """Copy one image, and make sure that it is the one that was read before. Returns its header."""
    try:
        shutil.copyfile(f.path, dest)
    except OSError:
        dest.unlink(missing_ok=True)     # half an image
        if not os.path.exists(f.path):
            raise FolderChanged() from None
        raise
    ds = read_header(dest)
    if ds is None or _identity(ds) != f[1:]:
        raise FolderChanged()
    return ds


def _note(s, se, ds):
    """What an image says about its study and series. The first one counts, but age, sex and birth date are
    sometimes only in others."""
    modality = _str(ds, "Modality", "OT")
    s.modalities.add(modality)
    if not s.row:
        s.row = {"patient_name": _str(ds, "PatientName").replace("^", " ").strip(), "patient_id": _str(ds, "PatientID"),
                 "study_date": _str(ds, "StudyDate"), "description": _str(ds, "StudyDescription")}
    for key, value in _demographics(ds).items():
        if s.row.get(key) is None:
            s.row[key] = value
    if not se.row:
        sn = ds.get("SeriesNumber")
        se.row = {"modality": modality, "description": _str(ds, "SeriesDescription") or f"Series {sn or ''}".strip(),
                  "body_part": _str(ds, "BodyPartExamined"), "series_number": int(sn) if sn not in (None, "") else None}


def _take_in(wanted, studies, pid, source_label):
    """Make what was copied part of the library. All in one transaction, so no delete and no move gets in
    between. Of a study that was there and isn't any more, nothing is stored: it was deleted for a reason."""
    left_out, moved, in_use = 0, {}, {}
    for se in (se for s in studies for se in s.series.values() if se.there and se.copied):
        try:
            moved[se.key] = _moves(se)
        except OSError as e:        # which doesn't matter if they are gone because the scan was deleted
            in_use[se.key] = e
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if not db.profile_exists(pid, c):
            raise PersonDeleted()
        added = {person: {} for person in wanted if db.profile_exists(person, c)}
        for s in studies:
            series = [se for se in s.series.values() if se.copied]
            n = sum(len(se.copied) for se in series)
            if s.pid not in added or _study_of(s.pid, s.dicom_uid, c) != (s.key if s.there else None):
                left_out += n
                continue
            if not series:
                continue
            # of a study that is there, this only fills in an age, sex or birth date it doesn't have
            db.upsert_study(s.key, profile_id=s.pid, modalities=",".join(sorted(s.modalities)), source=source_label,
                            dicom_uid=s.dicom_uid, c=c, **s.row)
            for se in series:
                if se.key in in_use:
                    raise in_use[se.key]
                if se.there:
                    _move_images(c, se)
                    places.renumber(c, se.key, moved[se.key])
                    imaging.forget(se.key)      # before anybody can read the notes with their new places
                else:
                    db.upsert_series(se.key, s.key, se.folder, dicom_uid=se.dicom_uid, c=c, **se.row)
                    removal.keep(c, se.folder)
                db.set_series_count(se.key, len(se.old) + len(se.copied), c)
            added[s.pid][s.key] = n
    return Stored(added, left_out)


def _moves(se):
    """Where the images there are go when the new ones come in (places.moves). OSError if one can't be read."""
    order = imaging.SeriesIndex.order
    old, new = imaging.read_headers(se.old), imaging.read_headers(se.folder / name for name in se.copied)
    return places.moves(order(old)[0], order(old + new)[0])


def _move_images(c, se):
    """New images of a series that is there already go to its others. They stay noted for removal until the
    rest is stored as well, so they are never there without being counted."""
    se.there.mkdir(parents=True, exist_ok=True)
    for name in se.copied:
        shutil.move(se.folder / name, se.there / name)
        removal.keep(c, se.there / name)
