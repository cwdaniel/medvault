"""Folder browsing for the Import dialog: the user points MedVault at a folder on this PC.

Read-only: lists drives / sub-folders and says which look like they hold DICOM files, so a
copied CD can be found without typing a path. Nothing here opens or imports the files."""
import os
import string
import sys
from pathlib import Path

from . import config

# how many directory entries to look at when deciding whether a folder "looks like DICOM"
_PEEK = 60
# how many files to count in the current folder before saying "500+"
_COUNT_MAX = 500
_DICOM_EXT = {".dcm", ".dic", ".dicom", ".ima"}


def _is_dicom_name(name):
    """A file that is probably DICOM: .dcm-like extension, DICOMDIR, or no extension at all
    (most imaging CDs name files like IM000012 with no extension)."""
    if name.upper() == "DICOMDIR":
        return True
    root, ext = os.path.splitext(name)
    if ext.lower() in _DICOM_EXT:
        return True
    return ext == "" and not name.startswith(".")


def _hidden(name):
    return name.startswith((".", "$")) or name.lower() in ("system volume information", "$recycle.bin")


def roots():
    """Top-level places to start browsing: MEDVAULT_BROWSE_ROOTS when set (Docker: /import),
    else drive letters on Windows, / and home elsewhere."""
    if config.BROWSE_ROOTS:
        return [{"name": r, "path": r, "dicom": False} for r in config.BROWSE_ROOTS if os.path.isdir(r)]
    out = []
    if sys.platform == "win32":
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                out.append({"name": root, "path": root, "dicom": False})
    else:
        out.append({"name": "/", "path": "/", "dicom": False})
        home = str(Path.home())
        out.append({"name": home, "path": home, "dicom": False})
    return out


def looks_dicom(path):
    """True if a quick look at the first entries of this folder finds a DICOM-looking file."""
    try:
        with os.scandir(path) as it:
            for n, e in enumerate(it):
                if n >= _PEEK:
                    break
                try:
                    if e.is_file(follow_symlinks=False) and _is_dicom_name(e.name):
                        return True
                except OSError:
                    continue
    except OSError:
        pass
    return False


def list_folder(path):
    """Contents of one folder for the browser.

    path "" or None -> the roots. Returns {path, parent, folders: [{name, path, dicom}],
    dicom_files, dicomdir, error}. `dicom_files` counts DICOM-looking files directly in the
    folder (capped at _COUNT_MAX); `error` is a short sentence when the folder can't be read."""
    path = (path or "").strip().strip('"')
    if not path:
        return {"path": "", "parent": None, "folders": roots(), "dicom_files": 0, "dicomdir": False, "error": None}
    p = Path(path)
    if not p.is_dir():
        return {"path": path, "parent": None, "folders": [], "dicom_files": 0, "dicomdir": False,
                "error": "That folder doesn't exist"}
    parent = str(p.parent) if p.parent != p else ""
    folders, n_files, dicomdir, error = [], 0, False, None
    try:
        with os.scandir(p) as it:
            for e in it:
                if _hidden(e.name):
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        folders.append({"name": e.name, "path": str(Path(e.path)), "dicom": looks_dicom(e.path)})
                    elif e.is_file(follow_symlinks=False) and _is_dicom_name(e.name):
                        if e.name.upper() == "DICOMDIR":
                            dicomdir = True
                        if n_files < _COUNT_MAX:
                            n_files += 1
                except OSError:
                    continue
    except PermissionError:
        error = "Windows won't let MedVault read that folder"
    except OSError as ex:
        error = f"Couldn't read that folder ({ex.__class__.__name__})"
    folders.sort(key=lambda f: f["name"].lower())
    return {"path": str(p), "parent": parent, "folders": folders, "dicom_files": n_files,
            "dicomdir": dicomdir, "error": error}
