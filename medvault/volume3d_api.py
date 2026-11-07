"""FastAPI router for the 3D viewer's data: /api/series/{uid}/volume.nii.gz, labels.nii.gz,
labels.json, and the SynthSeg brain map (synthseg-labels.nii.gz / .json / -colors.json,
synthseg-volumes.json). See volume3d and synthseg for the geometry rules.

The .nii.gz files are sent as plain application/octet-stream with no Content-Encoding: the
browser must hand the raw gzip bytes to NiiVue, which decompresses them itself. (A
"Content-Encoding: gzip" would make the browser inflate them first and NiiVue would then
misread the file.) There is no gzip middleware on the app; keep it that way for these routes.
"""
import logging

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from . import analysis, db, synthseg, volume3d

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

_HEADERS = {"Cache-Control": "no-store"}


def _err(msg, status=404):
    return JSONResponse({"error": msg}, status, headers=_HEADERS)


def _nifti(path):
    # media_type given explicitly, so Starlette never guesses from the .gz suffix
    return FileResponse(path, media_type="application/octet-stream", headers=dict(_HEADERS))


@router.get("/series/{uid}/volume.nii.gz")
def volume(uid: str):
    try:
        return _nifti(volume3d.ensure_volume(uid))
    except volume3d.VolumeUnavailable as e:
        return _err(f"No 3D volume for this series: {e}")
    except Exception as e:
        log.exception("3D volume build failed for %s", uid)
        return _err(f"The 3D volume could not be built: {e}")


def _labels(uid):
    try:
        return volume3d.ensure_labels(uid), None
    except volume3d.LabelsRefused as e:
        return None, _err(f"Organ labels unavailable: {e}")
    except Exception as e:
        log.exception("3D labels failed for %s", uid)
        return None, _err(f"The organ labels could not be built: {e}")


@router.get("/series/{uid}/labels.nii.gz")
def labels(uid: str):
    got, err = _labels(uid)
    if err:
        return err
    if not got:
        return _err("No structure labels for this series (only analysed CT scans and MRIs with mapped structures have them)")
    return _nifti(got[0])


@router.get("/series/{uid}/labels.json")
def labels_json(uid: str):
    got, err = _labels(uid)
    if err:
        return err
    if not got:
        return _err("No structure labels for this series (only analysed CT scans and MRIs with mapped structures have them)")
    return JSONResponse(got[1], headers=_HEADERS)


@router.get("/series/{uid}/labels-colors.json")
def labels_colors(uid: str):
    """{"<id>": [r, g, b]} for the ids in labels.json - the same colours as the 2D organ overlay."""
    got, err = _labels(uid)
    if err:
        return err
    if not got:
        return _err("No structure labels for this series (only analysed CT scans and MRIs with mapped structures have them)")
    return JSONResponse(analysis.label_colors(got[1].keys()), headers=_HEADERS)


# ---------------------------------------------------------------------------
# SynthSeg brain detail (medvault/synthseg.py): its own label numbering, same headers
# ---------------------------------------------------------------------------

_NO_BRAIN = "No brain detail for this series (run Brain detail / Run AI on a brain MRI first)"


def _brain(uid):
    """(labels path, mapping) or (None, error response)."""
    row = db.one("SELECT * FROM series WHERE series_uid=?", (uid,))
    if not row or not volume3d.eligible(row) or not synthseg.has_labels(uid):
        return None, _err(_NO_BRAIN)
    if not synthseg.labels_current(uid):
        return None, _err("The brain detail is out of date (the scan's 3D volume changed); "
                          "run Brain detail again")
    try:
        import json
        return (synthseg.labels_path(uid),
                json.loads(synthseg.labels_json_path(uid).read_text())), None
    except Exception as e:
        log.exception("brain detail unreadable for %s", uid)
        return None, _err(f"The brain detail could not be read: {e}")


@router.get("/series/{uid}/synthseg-labels.nii.gz")
def synthseg_labels(uid: str):
    got, err = _brain(uid)
    return err or _nifti(got[0])


@router.get("/series/{uid}/synthseg-labels.json")
def synthseg_labels_json(uid: str):
    got, err = _brain(uid)
    return err or JSONResponse(got[1], headers=_HEADERS)


@router.get("/series/{uid}/synthseg-labels-colors.json")
def synthseg_labels_colors(uid: str):
    """{"<id>": [r, g, b]}: FreeSurfer LUT colours, one colour per lobe (see synthseg)."""
    got, err = _brain(uid)
    return err or JSONResponse(synthseg.colors(got[1].keys()), headers=_HEADERS)


@router.get("/series/{uid}/synthseg-volumes.json")
def synthseg_volumes(uid: str):
    got, err = _brain(uid)
    if err:
        return err
    import json
    try:
        return JSONResponse(json.loads(synthseg.volumes_path(uid).read_text()), headers=_HEADERS)
    except (OSError, ValueError):
        return _err(_NO_BRAIN)
