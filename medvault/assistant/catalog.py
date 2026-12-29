"""What the assistant can see: the scans in the library, the structures mapped on a scan (the
TotalSegmentator organ map and the SynthSeg brain map), a forgiving name lookup, and a
structure's size measured on its label map. Read-only; nothing here writes."""
import json
import re

import nibabel as nib
import numpy as np

from .. import db, synthseg, volume3d
from ..measure.api import fmt_date  # noqa: F401  (re-exported: the tools format dates with it)
from ..measure.volume import widths_mm


def _series_rows(study_uid=None):
    sql = ("SELECT s.*, st.study_date, st.description AS study_description FROM series s "
           "JOIN studies st USING(study_uid) WHERE s.hidden=0 AND COALESCE(s.num_files, 0) > 0")
    args = ()
    if study_uid:
        sql += " AND s.study_uid=?"
        args = (study_uid,)
    return db.rows(sql + " ORDER BY s.series_number", args)


def maps_of(uid):
    """Which structure maps this scan has: "organs" (TotalSegmentator), "brain" (SynthSeg)."""
    out = []
    try:
        if (volume3d.labels_json_path(uid).exists() and volume3d.labels_path(uid).exists()
                and not volume3d.labels_failed_path(uid).exists()):
            out.append("organs")
    except OSError:
        pass
    if synthseg.has_labels(uid):
        out.append("brain")
    return out


def _has_3d(row):
    try:
        return bool(volume3d.eligible(row))
    except Exception:
        return False


def _series_item(row, open_uid=None):
    uid = row["series_uid"]
    return {"series_uid": uid, "description": row.get("description") or "(no description)",
            "modality": row.get("modality"), "images": int(row.get("num_files") or 0),
            "has_3d": _has_3d(row), "maps": maps_of(uid), "open": uid == open_uid}


def list_scans(pid, open_uid=None):
    """Person pid's studies, newest first, with their visible series. `open_uid` marks the scan on
    screen."""
    studies = db.rows("SELECT * FROM studies WHERE profile_id=? ORDER BY study_date DESC, imported_at DESC",
                      (pid,))
    out = []
    for st in studies:
        rows = _series_rows(st["study_uid"])
        if not rows:
            continue
        out.append({"study_uid": st["study_uid"], "date": fmt_date(st.get("study_date")),
                    "description": st.get("description") or "", "modality": st.get("modalities") or "",
                    "series": [_series_item(r, open_uid) for r in rows]})
    return out


def key_of(pid, uid):
    """Our key of the series that is meant: that key itself, or the identifier the disc has for it. None if
    person pid has no such series, or has it more than once."""
    if not isinstance(uid, str):
        return None
    keys = [r["series_uid"] for r in db.rows(
        "SELECT s.series_uid FROM series s JOIN studies st USING(study_uid) WHERE st.profile_id=? AND "
        "(s.series_uid=? OR s.dicom_uid=?)", (pid, uid, uid))]
    return uid if uid in keys else keys[0] if len(keys) == 1 else None


def scan_summary(pid, uid):
    """One of person pid's series, or None (no such series, or somebody else's)."""
    if not isinstance(uid, str):
        return None
    row = db.one("SELECT s.*, st.study_date, st.description AS study_description FROM series s "
                 "JOIN studies st USING(study_uid) WHERE s.series_uid=? AND st.profile_id=?", (uid, pid))
    if not row:
        return None
    item = _series_item(row)
    item.update({"study_uid": row["study_uid"], "date": fmt_date(row.get("study_date")),
                 "study_description": row.get("study_description") or "",
                 "body_part": row.get("body_part") or ""})
    return item


# ---------------------------------------------------------------------------
# structures
# ---------------------------------------------------------------------------

def pretty(raw):
    """TotalSegmentator's names for people: kidney_left -> Left kidney (mirrors show-only.ts)."""
    s = str(raw).replace("_", " ").strip()
    m = re.fullmatch(r"(.*?)\s+(left|right)", s, re.I)
    if m:
        s = f"{m.group(2).capitalize()} {m.group(1)}"
    return s[:1].upper() + s[1:]


def _organ_volumes(uid):
    row = db.one("SELECT content FROM findings WHERE series_uid=? AND kind='totalseg' "
                 "ORDER BY created_at DESC LIMIT 1", (uid,))
    if not row:
        return {}
    try:
        c = json.loads(row["content"])
    except (TypeError, ValueError):
        return {}
    return {s["name"]: s.get("volume_ml") for s in c.get("structures") or [] if isinstance(s, dict)}


def flags(uid):
    """The organ pass's left/right asymmetry notes, in plain words."""
    row = db.one("SELECT content FROM findings WHERE series_uid=? AND kind='totalseg' "
                 "ORDER BY created_at DESC LIMIT 1", (uid,))
    if not row:
        return []
    try:
        c = json.loads(row["content"])
    except (TypeError, ValueError):
        return []
    return [f["note"] for f in c.get("flags") or [] if isinstance(f, dict) and f.get("note")]


def structures(uid):
    """[{id, name, map, volume_ml}] for every structure on the scan's maps (brain first)."""
    out = []
    maps = maps_of(uid)
    if "brain" in maps:
        try:
            v = json.loads(synthseg.volumes_path(uid).read_text())
        except (OSError, ValueError):
            v = {}
        for item in (v.get("structures") or []) + (v.get("lobes") or []):
            out.append({"id": int(item["id"]), "name": item["name"], "map": "brain",
                        "volume_ml": item.get("volume_ml")})
        if not out:  # no volumes file: names only
            try:
                names = json.loads(synthseg.labels_json_path(uid).read_text())
            except (OSError, ValueError):
                names = {}
            out.extend({"id": int(k), "name": n, "map": "brain", "volume_ml": None} for k, n in names.items())
    if "organs" in maps:
        try:
            names = json.loads(volume3d.labels_json_path(uid).read_text())
        except (OSError, ValueError):
            names = {}
        vols = _organ_volumes(uid)
        for k, raw in names.items():
            out.append({"id": int(k), "name": pretty(raw), "map": "organs", "raw": raw,
                        "volume_ml": vols.get(raw)})
    return out


def _norm(s):
    w = re.sub(r"[^a-z0-9]+", " ", str(s).lower()).split()
    # "hippocampus left" == "left hippocampus"
    side = [x for x in w if x in ("left", "right")]
    rest = [x for x in w if x not in ("left", "right")]
    return " ".join(side + rest)


def match_structure(uid, name, items=None):
    """(hit, candidates): the structure called `name` on this scan's maps. Exact (normalised)
    name wins; one structure containing the words wins; several -> (None, them); none -> (None, [])."""
    items = structures(uid) if items is None else items
    q = _norm(name)
    if not q:
        return None, []
    exact = [s for s in items if _norm(s["name"]) == q]
    if len(exact) == 1:
        return exact[0], []
    if len(exact) > 1:
        return None, exact
    qw = q.split()
    partial = [s for s in items if all(w in _norm(s["name"]).split() or w in _norm(s["name"]) for w in qw)]
    if len(partial) == 1:
        return partial[0], []
    return None, partial


def _label_image(uid, which):
    path = synthseg.labels_path(uid) if which == "brain" else volume3d.labels_path(uid)
    return nib.load(str(path))


def structure_metrics(uid, s):
    """{volume_ml, axes_mm, centre_lps, voxels} of structure `s` ({id, map}) on its label map."""
    img = _label_image(uid, s["map"])
    arr = np.asarray(img.dataobj)
    ii, jj, kk = np.nonzero(arr == int(s["id"]))
    n = int(len(ii))
    if n == 0:
        return {"volume_ml": 0.0, "axes_mm": [0.0, 0.0, 0.0], "centre_lps": None, "voxels": 0}
    aff = np.asarray(img.affine, float)
    vox_ml = float(abs(np.linalg.det(aff[:3, :3]))) / 1000.0
    zooms = [float(z) for z in img.header.get_zooms()[:3]]
    c = aff @ np.array([ii.mean(), jj.mean(), kk.mean(), 1.0])
    return {"volume_ml": round(n * vox_ml, 2), "axes_mm": widths_mm(ii, jj, kk, zooms),
            "centre_lps": [round(-float(c[0]), 2), round(-float(c[1]), 2), round(float(c[2]), 2)],
            "voxels": n}


def fmt_ml(v):
    if v is None:
        return "volume unknown"
    v = float(v)
    return f"{v:.2f} mL" if v < 1 else f"{v:.1f} mL"


def fmt_axes(a):
    return " × ".join(f"{float(x):.0f}" for x in a) + " mm" if a else ""
