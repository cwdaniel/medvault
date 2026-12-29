"""Classify series (sequence kind, plane, contrast) and propose like-with-like comparison sets."""
import re
from dataclasses import dataclass

from .. import db

KIND_NAMES = {
    "t1_3d": "3D T1", "t1": "T1", "t2": "T2", "t2_fs": "T2 fat-sat", "flair": "FLAIR",
    "stir": "STIR", "dwi": "Diffusion (DWI)", "adc": "ADC map", "swi": "SWI", "gre": "GRE",
    "related": "SWI / GRE", "xr_pa": "Chest X-ray PA", "xr_lat": "Chest X-ray lateral",
    "xr_ap": "Chest X-ray AP",
}
RELATED_LABEL = "related technique, not identical"

_NOT_COMPARABLE = ("scout", "localizer", "localiser", "paperwork", "exam protocol")
_CONTRAST = ("+c", "post", "gad", " c+")
_DWI = ("trace", "diffusion", "dwi", "b1000")


@dataclass
class SeqInfo:
    kind: str | None = None
    plane: str | None = None
    contrast: bool = False
    is_3d: bool = False
    quantitative: bool = False
    region: str | None = None


def _word(pat, s):
    """pat as a token not embedded in a longer run of letters/digits (underscores count as breaks)."""
    return re.search(r"(?<![a-z0-9])" + pat + r"(?![a-z0-9])", s) is not None


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _plane(header):
    iop = getattr(header, "ImageOrientationPatient", None)
    try:
        v = [float(x) for x in iop]
        if len(v) != 6:
            return None
    except (TypeError, ValueError):
        return None
    n = [v[1] * v[5] - v[2] * v[4], v[2] * v[3] - v[0] * v[5], v[0] * v[4] - v[1] * v[3]]
    axis = max(range(3), key=lambda i: abs(n[i]))
    return ("sagittal", "coronal", "axial")[axis]


def _region(study):
    d = ((study or {}).get("description") or "").upper()
    if "BRAIN" in d or "HEAD" in d:
        return "brain"
    if "CERVICAL" in d or "C-SPINE" in d:
        return "cspine"
    if "CHEST" in d:
        return "chest"
    return None


def _xray_kind(desc, header):
    view = str(getattr(header, "ViewPosition", "") or "").strip().upper()
    if view == "PA":
        return "xr_pa"
    if view == "AP":
        return "xr_ap"
    if view in ("LL", "RL", "LAT", "LATERAL"):
        return "xr_lat"
    if _word("pa", desc):
        return "xr_pa"
    if _word("lat(?:eral)?", desc):
        return "xr_lat"
    if _word("ap", desc):
        return "xr_ap"
    return None


def has_contrast(description) -> bool:
    """True when a series description says it was taken after contrast (+C, post, gad)."""
    padded = " " + (description or "").lower() + " "
    return any(k in padded for k in _CONTRAST)


def classify(series, study, header):
    desc = (series.get("description") or "").lower()
    info = SeqInfo(region=_region(study))
    modality = (series.get("modality") or "").upper()
    if modality == "OT" or any(k in desc for k in _NOT_COMPARABLE):
        return info
    if re.search(r"_mpr(?!age)", desc) or "recon" in desc or re.match(r"\s*b0\b", desc):
        return info
    if modality in ("CR", "DX"):
        info.kind = _xray_kind(desc, header)
        return info
    info.contrast = has_contrast(desc)
    info.plane = _plane(header)
    thick = _num(getattr(header, "SliceThickness", None))
    if "adc" in desc:
        info.kind, info.quantitative = "adc", True
    elif any(k in desc for k in _DWI):
        info.kind = "dwi"
    elif "flair" in desc:
        info.kind = "flair"
    elif "stir" in desc:
        info.kind = "stir"
    elif "swi" in desc:
        info.kind = "swi"
    elif _word("gre", desc):
        info.kind = "gre"
    elif _word("t2", desc):
        info.kind = "t2_fs" if _word("fs", desc) else "t2"
    elif _word("t1", desc):
        big = (series.get("num_files") or 0) >= 100
        thin = thick is None or thick <= 1.5  # 3D resampling needs (near-)isotropic slices
        three_d = thin and ("mprage" in desc or _word("3d", desc) or (thick is not None and big))
        info.kind = "t1_3d" if three_d else "t1"
    info.is_3d = info.kind == "t1_3d"
    return info


def scanner_label(header):
    if header is None:
        return ""
    parts = [str(getattr(header, "Manufacturer", "") or "").strip(),
             str(getattr(header, "ManufacturerModelName", "") or "").strip()]
    field = _num(getattr(header, "MagneticFieldStrength", None))
    if field:
        parts.append(f"{field:.1f}T")
    return " ".join(p for p in parts if p)


def _default_header_for(uid):
    from .. import imaging
    return imaging.get_index(uid).first


def _rank(s):
    """Best representative first: most files, then lowest series number, then the disc's own identifier."""
    num = s["series_number"] if s.get("series_number") is not None else 10**9
    return (-(s.get("num_files") or 0), num, s["dicom_uid"], s["series_uid"])


def propose(pid, header_for=None):
    """Return [{region, seq, kind, reference_series_uid, earlier_series_uids, label}] from pid's
    series.
    header_for: optional uid -> header callable."""
    header_for = header_for or _default_header_for
    rows = db.rows(
        "SELECT s.*, st.study_date AS study_date, st.description AS study_description "
        "FROM series s JOIN studies st ON st.study_uid = s.study_uid "
        "WHERE COALESCE(s.hidden, 0) = 0 AND st.profile_id = ?", (pid,))
    groups = {}
    for s in rows:
        if not s.get("study_date"):
            continue
        try:
            header = header_for(s["series_uid"])
        except Exception:
            header = None
        info = classify(s, {"description": s.get("study_description")}, header)
        if info.kind is None or info.region is None:
            continue
        if info.plane is None and not info.is_3d and not info.kind.startswith("xr_"):
            continue  # 2D stacks only pair within a known plane
        kind = "related" if info.kind in ("swi", "gre") else info.kind
        key = (info.region, kind, info.contrast, None if info.is_3d else info.plane)
        s = dict(s, _info=info, _thick=_num(getattr(header, "SliceThickness", None)))
        groups.setdefault(key, {}).setdefault(s["study_date"], []).append(s)

    out = []
    for (region, kind, contrast, plane), by_date in sorted(
            groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        if len(by_date) < 2:
            continue
        dates = sorted(by_date)
        ref_cands = sorted(by_date[dates[-1]], key=_rank)
        earlier = [sorted(by_date[d], key=_rank)[0] for d in dates[:-1]]
        ref = ref_cands[0]
        if kind == "related":
            target = earlier[-1]["_thick"]
            if target is not None:
                ref = min(ref_cands, key=lambda c: (
                    abs(c["_thick"] - target) if c["_thick"] is not None else 1e9, _rank(c)))
        label = KIND_NAMES.get(kind, kind)
        if plane:
            label += f" {plane}"
        if contrast:
            label += " (with contrast)"
        if kind == "related":
            label += f" - {RELATED_LABEL}"
        out.append({
            "region": region, "seq": ref.get("description"), "kind": kind,
            "reference_series_uid": ref["series_uid"],
            "earlier_series_uids": [e["series_uid"] for e in earlier],
            "label": label,
        })
    return out
