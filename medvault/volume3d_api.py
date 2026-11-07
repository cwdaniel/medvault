"""FastAPI router for the 3D viewer's data: /api/series/{uid}/volume.nii.gz, labels.nii.gz,
labels.json. See volume3d for the geometry rules.

The .nii.gz files are sent as plain application/octet-stream with no Content-Encoding: the
browser must hand the raw gzip bytes to NiiVue, which decompresses them itself. (A
"Content-Encoding: gzip" would make the browser inflate them first and NiiVue would then
misread the file.) There is no gzip middleware on the app; keep it that way for these routes.
"""
import logging

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from . import analysis, volume3d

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
