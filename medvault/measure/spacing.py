"""What one pixel of a single image means in millimetres.

Precedence: PixelSpacing (tomographic, or calibrated via PixelSpacingCalibrationType) ->
ImagerPixelSpacing / EstimatedRadiographicMagnificationFactor when present -> raw
ImagerPixelSpacing (measured at the detector) -> no scale.
mm_per_px is (row_mm, col_mm): the distance between adjacent rows / adjacent columns.
"""
import math

NOTE_DETECTOR = "measured at the detector — the real size is usually 5–15% smaller"
NOTE_NONE = "no scale on this image"
_TOMO_MODALITIES = {"CT", "MR", "PT", "NM", "US"}
_PROJECTION = {"CR", "DX", "MG", "RF", "XA", "IO", "PX"}


def _pair(v):
    if v is None:
        return None
    try:
        out = [float(x) for x in v]
    except (TypeError, ValueError):
        return None
    if len(out) != 2 or not all(math.isfinite(x) and x > 0 for x in out):
        return None
    return out


def _factor(ds):
    try:
        f = float(ds.get("EstimatedRadiographicMagnificationFactor"))
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def image_scale(ds) -> dict:
    ps = _pair(ds.get("PixelSpacing"))
    ips = _pair(ds.get("ImagerPixelSpacing"))
    if ps:
        mod = str(ds.get("Modality", ""))
        projection = mod in _PROJECTION or (ds.get("ImagePositionPatient") is None
                                            and mod not in _TOMO_MODALITIES)
        if not projection and ds.get("PixelSpacingCalibrationType") is None:
            return {"mm_per_px": (ps[0], ps[1]), "corrected": False, "note": None,
                    "kind": "tomo"}
        # PS3.3 10.7.1.3: on projection images PixelSpacing is calibrated only when a
        # calibration type is given or it differs from the detector's ImagerPixelSpacing.
        # The app states no text for the calibrated case (note stays None).
        if ds.get("PixelSpacingCalibrationType") is not None or ips is None or                 max(abs(a - b) for a, b in zip(ps, ips)) > 1e-6:
            return {"mm_per_px": (ps[0], ps[1]), "corrected": False, "note": None,
                    "kind": "calibrated"}
    if ips:
        f = _factor(ds)
        if f:
            return {"mm_per_px": (ips[0] / f, ips[1] / f), "corrected": True,
                    "note": f"corrected for magnification ×{f:.2f}", "kind": "calibrated"}
        return {"mm_per_px": (ips[0], ips[1]), "corrected": False, "note": NOTE_DETECTOR,
                "kind": "detector"}
    return {"mm_per_px": None, "corrected": False, "note": NOTE_NONE, "kind": "none"}
