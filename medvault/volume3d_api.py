"""FastAPI router for the 3D viewer's data: /api/series/{uid}/volume.nii.gz, labels.nii.gz,
labels.json, and the SynthSeg brain map (synthseg-labels.nii.gz / .json / -colors.json,
synthseg-volumes.json), and the smooth structure meshes of the fly view
(meshes/{body|brain}.json + .bin). See volume3d and synthseg for the geometry rules.

The .nii.gz files are sent as plain application/octet-stream with no Content-Encoding: the
browser must hand the raw gzip bytes to NiiVue, which decompresses them itself. (A
"Content-Encoding: gzip" would make the browser inflate them first and NiiVue would then
misread the file.) There is no gzip middleware on the app; keep it that way for these routes.

The scan files (.nii.gz) and the mesh bytes may be kept by the browser: they carry an ETag (the
file's mtime and size, or the mesh build id) and "Cache-Control: private, no-cache", so the
browser asks again every time and a reopen (or a Fly remount after a lost WebGL context) costs a
304 instead of the whole file again over the tunnel. "private" keeps them out of shared caches.
Every JSON answer and error stays no-store.
"""
import logging

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from . import analysis, db, meshes, synthseg, volume3d
from .profiles.guard import found

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

_HEADERS = {"Cache-Control": "no-store"}
_REVALIDATE = "private, no-cache"


def _err(msg, status=404):
    return JSONResponse({"error": msg}, status, headers=_HEADERS)


def _file_etag(path):
    st = path.stat()
    return f'"{st.st_mtime_ns:x}-{st.st_size:x}"'


def _matches(request, etag):
    got = (request.headers.get("if-none-match") if request is not None else None) or ""
    return any(t.strip().removeprefix("W/") in (etag, "*") for t in got.split(","))


def _cacheable(path, request, etag=None):
    """The file as raw application/octet-stream (media_type given explicitly, so Starlette never
    guesses from the .gz suffix) with an ETag; 304 when the browser already holds this one."""
    etag = etag or _file_etag(path)
    headers = {"Cache-Control": _REVALIDATE, "ETag": etag}
    if _matches(request, etag):
        return Response(status_code=304, headers=headers)
    return FileResponse(path, media_type="application/octet-stream", headers=headers)


def _nifti(path, request=None):
    return _cacheable(path, request)


@router.get("/series/{uid}/volume.nii.gz")
def volume(uid: str, request: Request):
    try:
        return _nifti(volume3d.ensure_volume(uid), request)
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
def labels(uid: str, request: Request):
    got, err = _labels(uid)
    if err:
        return err
    if not got:
        return _err("No structure labels for this series (only analysed CT scans and MRIs with mapped structures have them)")
    return _nifti(got[0], request)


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
def synthseg_labels(uid: str, request: Request):
    got, err = _brain(uid)
    return err or _nifti(got[0], request)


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


# ---------------------------------------------------------------------------
# smooth structure meshes (medvault/meshes.py) for the fly-through view
# ---------------------------------------------------------------------------

def _mesh_source(uid, label_map):
    """None when the map's label file is there and current, else the error response."""
    if label_map == "body":
        got, err = _labels(uid)
        if err:
            return err
        if not got:
            return _err("No structure labels for this series (only analysed CT scans and MRIs with mapped structures have them)")
        return None
    if label_map == "brain":
        return _brain(uid)[1]
    return _err(f"Unknown structure map {label_map!r} (use body or brain)")


@router.get("/series/{uid}/meshes/{label_map}.json")
def meshes_index(uid: str, label_map: str):
    """200 with the mesh index when the cache is current; 202 {"job_id"} while it is built
    (a background job, queued here on first request)."""
    err = _mesh_source(uid, label_map)
    if err:
        return err
    idx = meshes.cached(uid, label_map)
    if idx is not None:
        return JSONResponse(idx, headers=_HEADERS)
    why = meshes.failed(uid, label_map)
    if why:
        return _err(f"The 3D surfaces could not be built: {why}", 500)
    from . import jobs
    return JSONResponse({"job_id": found(jobs.enqueue_meshes(uid, label_map))}, 202, headers=_HEADERS)


@router.get("/series/{uid}/meshes/{label_map}.bin")
def meshes_bin(uid: str, label_map: str, request: Request, v: str | None = None):
    """The mesh bytes. Pass v=<build_id from the .json> so the bytes always match the index
    the client holds: 409 when the surfaces were rebuilt since (fetch the .json again). The
    response carries ETag "<build_id>" too."""
    err = _mesh_source(uid, label_map)
    if err:
        return err
    idx = meshes.cached(uid, label_map)
    if idx is None:
        return _err("The 3D surfaces are not built yet; ask for meshes/" + label_map + ".json first")
    if v is not None and v != idx.get("build_id"):
        return _err("The 3D surfaces were rebuilt; fetch meshes/" + label_map + ".json again", 409)
    return _cacheable(meshes.bin_path(uid, label_map), request, f'"{idx.get("build_id")}"')
