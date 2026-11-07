"""Smoothed per-structure triangle meshes for the fly-through 3D view.

One mesh per label of a label map, built from the label NIfTI that the 3D viewer already serves:
  * "body"  - TotalSegmentator's merged labels.nii.gz (volume3d), names from labels.json,
              colours from analysis.label_colors (the 2D overlay's colours);
  * "brain" - SynthSeg's synthseg_labels.nii.gz (synthseg), names/colours from synthseg.
Both are on the grid of the served volume, so the meshes line up with it.

Pipeline per label (labels with fewer than MIN_VOXELS voxels are skipped):
  1. skimage marching_cubes(mask, 0.5, spacing=voxel_mm) on the label's padded bounding box;
  2. voxel -> DICOM LPS mm with the image geometry (SimpleITK reads the NIfTI's RAS affine and
     hands back LPS origin/direction, the same conversion the rest of MedVault uses);
  3. Taubin smoothing (lambda 0.5, mu -0.53, 10 iterations) - smooths the voxel staircase
     without shrinking the shape the way plain Laplacian smoothing does;
  4. vertex-clustering decimation to <= MAX_TRIS_LABEL triangles per label and
     <= MAX_TRIS_TOTAL in all.
Triangles wind counter-clockwise seen from outside (outward normals) in LPS, and therefore
also in three.js RAS world space (flipping x and y keeps the handedness).

Cache, in volume3d._dir(uid), regenerable and versioned:
  * meshes-{map}-v{MESH_VERSION}.bin  - little-endian; per label its float32 xyz positions
    (LPS mm), then its uint32 triangle indices (0-based within that label's vertices);
  * meshes-{map}-v{MESH_VERSION}.json - {"version", "map", "stamp", "units", "build_id", "triangles",
    "bin_bytes", "labels": [{"id", "name", "color": [r, g, b], "v_offset", "v_count",
    "i_offset", "i_count", "volume_ml"}]}. v_offset/i_offset are BYTE offsets into the .bin,
    v_count is the number of vertices (3 floats each), i_count the number of indices
    (3 per triangle). volume_ml is the voxel count x voxel volume (not the mesh volume).
The cache is current while its stamp equals [mtime_ns, size] of the label NIfTI followed by
those of its names JSON. build_id is a hash of the .bin's bytes: the client fetches
meshes/{map}.bin?v=<build_id> (the route answers 409 if a rebuild replaced it meanwhile, so the
offsets never get applied to the wrong bytes) and the .bin is also sent with ETag "<build_id>".
"""
import json
import logging
import threading
import time

import numpy as np

from . import synthseg, volume3d

log = logging.getLogger("medvault.meshes")

MESH_VERSION = 1
MAPS = ("body", "brain")
MIN_VOXELS = 20
MAX_TRIS_LABEL = 30_000
MAX_TRIS_TOTAL = 600_000
TAUBIN_LAMBDA, TAUBIN_MU, TAUBIN_ITER = 0.5, -0.53, 10


class MeshUnavailable(Exception):
    """No label map to build meshes from (message says why)."""


# ---------------------------------------------------------------------------
# files and cache state
# ---------------------------------------------------------------------------

def _check_map(label_map):
    if label_map not in MAPS:
        raise MeshUnavailable(f"unknown structure map {label_map!r}")


def source_paths(uid, label_map):
    """(label NIfTI, label-names JSON) of the map."""
    _check_map(label_map)
    if label_map == "body":
        return volume3d.labels_path(uid), volume3d.labels_json_path(uid)
    return synthseg.labels_path(uid), synthseg.labels_json_path(uid)


def bin_path(uid, label_map):
    return volume3d._dir(uid) / f"meshes-{label_map}-v{MESH_VERSION}.bin"


def index_path(uid, label_map):
    return volume3d._dir(uid) / f"meshes-{label_map}-v{MESH_VERSION}.json"


def _stamp(path):
    st = path.stat()
    return [st.st_mtime_ns, st.st_size]


def _source_stamp(uid, label_map):
    """[nii mtime_ns, nii size, names-json mtime_ns, names-json size]: a new label map OR new
    names (and so colours) both invalidate the cache."""
    lab, names = source_paths(uid, label_map)
    return _stamp(lab) + _stamp(names)


def _current_stamp(uid, label_map):
    try:
        return _source_stamp(uid, label_map)
    except OSError:
        return None


def cached(uid, label_map):
    """The index dict if the cache is current for the label file as it is now, else None."""
    stamp = _current_stamp(uid, label_map)
    if stamp is None:
        return None
    try:
        idx = json.loads(index_path(uid, label_map).read_text())
        if (idx.get("version") == MESH_VERSION and idx.get("map") == label_map
                and idx.get("stamp") == stamp
                and bin_path(uid, label_map).stat().st_size == idx.get("bin_bytes")):
            return idx
    except (OSError, ValueError):
        pass
    return None


# (uid, map) -> (label stamp, message) of the last failed build; cleared when the labels change
_failed = {}
_build_locks = {}
_guard = threading.Lock()


def failed(uid, label_map):
    """The error of the last failed build while the label file is unchanged, else None."""
    with _guard:
        hit = _failed.get((uid, label_map))
    if hit and hit[0] == _current_stamp(uid, label_map):
        return hit[1]
    return None


def _build_lock(uid, label_map):
    with _guard:
        return _build_locks.setdefault((uid, label_map), threading.Lock())


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------

def _taubin(v, f, lam=TAUBIN_LAMBDA, mu=TAUBIN_MU, iterations=TAUBIN_ITER):
    """Taubin lambda/mu smoothing with uniform (umbrella) weights."""
    from scipy import sparse
    n = len(v)
    i = np.concatenate([f[:, 0], f[:, 1], f[:, 2], f[:, 1], f[:, 2], f[:, 0]])
    j = np.concatenate([f[:, 1], f[:, 2], f[:, 0], f[:, 0], f[:, 1], f[:, 2]])
    a = sparse.csr_matrix((np.ones(len(i)), (i, j)), shape=(n, n))
    a.data[:] = 1.0  # an edge shared by two triangles counts once
    deg = np.asarray(a.sum(axis=1)).ravel()
    deg[deg == 0] = 1.0
    w = sparse.diags(1.0 / deg) @ a
    for _ in range(iterations):
        v = v + lam * (w @ v - v)
        v = v + mu * (w @ v - v)
    return v


def _area(v, f):
    return 0.5 * np.linalg.norm(np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]]), axis=1).sum()


def _cluster_once(v, f, h):
    lo = v.min(axis=0)
    k = np.floor((v - lo) / h).astype(np.int64)
    dims = k.max(axis=0) + 1
    key = (k[:, 0] * dims[1] + k[:, 1]) * dims[2] + k[:, 2]
    uniq, inv = np.unique(key, return_inverse=True)
    inv = inv.ravel()
    cnt = np.bincount(inv, minlength=len(uniq)).astype(np.float64)
    nv = np.stack([np.bincount(inv, weights=v[:, d], minlength=len(uniq)) for d in range(3)], 1)
    nv /= cnt[:, None]
    ff = inv[f]
    ff = ff[(ff[:, 0] != ff[:, 1]) & (ff[:, 1] != ff[:, 2]) & (ff[:, 0] != ff[:, 2])]
    if len(ff):
        _, first = np.unique(np.sort(ff, axis=1), axis=0, return_index=True)
        ff = ff[np.sort(first)]
    used, ff_new = np.unique(ff, return_inverse=True)
    return nv[used], ff_new.reshape(-1, 3)


def _decimate(v, f, budget):
    """Vertex clustering on a cubic grid, coarsened until there are <= budget triangles."""
    if len(f) <= budget:
        return v, f
    budget = max(int(budget), 1)
    # a closed surface clustered at cell size h keeps roughly 2 * area / h^2 triangles
    h = max(np.sqrt(2.0 * _area(v, f) / budget), 1e-3)
    # always ends: once h exceeds the mesh's size every vertex falls in one cell (0 triangles)
    while True:
        nv, nf = _cluster_once(v, f, h)
        if len(nf) <= budget:
            return nv, nf
        h *= 1.15


def _label_mesh(mask, spacing, origin, direction, start_xyz):
    """Mesh of a boolean (z, y, x) crop whose voxel [0,0,0] is image index start_xyz (x, y, z).
    Returns (vertices LPS mm float64 (n, 3), faces int64 (m, 3)) or None."""
    from skimage.measure import marching_cubes
    padded = np.pad(mask, 1).astype(np.uint8)
    sp_zyx = tuple(float(s) for s in spacing[::-1])
    try:
        verts, faces, _, _ = marching_cubes(padded, 0.5, spacing=sp_zyx, allow_degenerate=False)
    except (ValueError, RuntimeError):
        return None
    if not len(faces):
        return None
    # (z, y, x) mm in the padded crop -> continuous image index (x, y, z) -> LPS
    idx = verts[:, ::-1] / np.asarray(spacing) + (np.asarray(start_xyz) - 1)
    lps = np.asarray(origin) + (idx * np.asarray(spacing)) @ np.asarray(direction).T
    faces = faces.astype(np.int64)
    # Outward normals (counter-clockwise seen from outside): the axis reversal above and a
    # mirrored direction matrix each flip skimage's winding, so check the result directly -
    # the surface of a solid encloses a positive signed volume when it winds outward.
    c = lps.mean(axis=0)
    p = lps - c
    if np.einsum("ij,ij->i", p[faces[:, 0]], np.cross(p[faces[:, 1]], p[faces[:, 2]])).sum() < 0:
        faces = faces[:, [0, 2, 1]]
    return lps, faces


def voxel_counts(arr, ids, boxes):
    """{label id: voxel count}, counted inside each label's find_objects box - no full-volume
    temporary (np.bincount would cast a 512x512x600 uint8 map to a 1.26 GB int64 copy)."""
    out = {}
    for lid in ids:
        box = boxes[lid - 1] if lid - 1 < len(boxes) else None
        out[lid] = 0 if box is None else int(np.count_nonzero(arr[box] == lid))
    return out


def _names_colors(label_map, names):
    if label_map == "body":
        from . import analysis
        return names, analysis.label_colors(names.keys())
    return names, synthseg.colors(names.keys())


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------

def build(series_uid, label_map, progress=None):
    """Build (or reuse) the mesh cache of one label map; returns the .bin path.
    Raises MeshUnavailable when the map's label file is missing."""
    _check_map(label_map)
    with _build_lock(series_uid, label_map):
        if cached(series_uid, label_map):
            return bin_path(series_uid, label_map)
        stamp = None
        try:
            stamp = _current_stamp(series_uid, label_map)
            out = _build(series_uid, label_map, progress)
        except Exception as e:
            with _guard:
                _failed[(series_uid, label_map)] = (stamp, str(e))
            raise
        with _guard:
            _failed.pop((series_uid, label_map), None)
        return out


def _build(uid, label_map, progress):
    import SimpleITK as sitk
    from scipy import ndimage
    t0 = time.time()
    lab_path, names_path = source_paths(uid, label_map)
    with volume3d.lock(uid):
        if not (lab_path.exists() and names_path.exists()):
            raise MeshUnavailable("this series has no structure map of that kind yet")
        stamp = _source_stamp(uid, label_map)
        img = sitk.ReadImage(str(lab_path))
        names = {str(int(k)): v for k, v in json.loads(names_path.read_text()).items()}
    if img.GetDimension() != 3:
        raise MeshUnavailable("the structure map is not 3D")
    spacing = np.array(img.GetSpacing(), float)  # x, y, z
    origin = np.array(img.GetOrigin(), float)
    direction = np.array(img.GetDirection(), float).reshape(3, 3)
    arr = sitk.GetArrayFromImage(img)  # z, y, x (a copy)
    del img  # don't hold the image twice through the build
    if arr.dtype.kind not in "iu":
        arr = np.rint(arr).astype(np.int32)
    if arr.size and arr.min() < 0:
        arr = np.where(arr < 0, 0, arr)
    voxel_ml = float(np.prod(spacing)) / 1000.0
    names, colors = _names_colors(label_map, names)
    wanted = sorted(int(k) for k in names if int(k) > 0)
    boxes = ndimage.find_objects(arr, max_label=max(wanted)) if wanted else []
    counts = voxel_counts(arr, wanted, boxes)
    ids = [lid for lid in wanted if counts[lid] >= MIN_VOXELS]

    meshes = []  # (id, verts, faces)
    for n, lid in enumerate(ids):
        if progress:
            progress(0.9 * n / len(ids), f"Building 3D surface {n + 1} of {len(ids)}: {names[str(lid)]}")
        box = boxes[lid - 1]
        mask = arr[box] == lid
        start_xyz = (box[2].start, box[1].start, box[0].start)
        got = _label_mesh(mask, spacing, origin, direction, start_xyz)
        if got is None:
            continue
        v, f = got
        v = _taubin(v, f)
        v, f = _decimate(v, f, MAX_TRIS_LABEL)
        if len(f):
            meshes.append((lid, v, f))
    del arr

    total = sum(len(f) for _, _, f in meshes)
    if total > MAX_TRIS_TOTAL:  # share the overall budget in proportion to each label's size
        scale = MAX_TRIS_TOTAL / total
        meshes = [(lid, *_decimate(v, f, int(len(f) * scale))) for lid, v, f in meshes]
        meshes = [m for m in meshes if len(m[2])]

    if progress:
        progress(0.95, "Saving the 3D surfaces")
    chunks, labels, offset = [], [], 0
    for lid, v, f in meshes:
        pos = np.ascontiguousarray(v, dtype="<f4").tobytes()
        ind = np.ascontiguousarray(f, dtype="<u4").tobytes()
        c = colors.get(str(lid)) or [200, 200, 200]
        labels.append({"id": lid, "name": names[str(lid)], "color": [int(x) for x in c],
                       "v_offset": offset, "v_count": int(len(v)),
                       "i_offset": offset + len(pos), "i_count": int(f.size),
                       "volume_ml": round(float(counts[lid]) * voxel_ml, 4)})
        chunks += [pos, ind]
        offset += len(pos) + len(ind)
    data = b"".join(chunks)
    import hashlib
    index = {"version": MESH_VERSION, "map": label_map, "stamp": stamp, "units": "LPS mm",
             "build_id": hashlib.sha1(data).hexdigest()[:16],
             "triangles": int(sum(len(f) for _, _, f in meshes)), "bin_bytes": len(data),
             "labels": labels}
    with volume3d.lock(uid):
        if _current_stamp(uid, label_map) != stamp:
            raise RuntimeError("the structure map changed while its 3D surfaces were being built; "
                               "open the view again")
        volume3d.write_atomic(lambda t: t.write_bytes(data), bin_path(uid, label_map))
        volume3d.write_atomic(lambda t: t.write_text(json.dumps(index)), index_path(uid, label_map))
    log.info("meshes %s/%s: %d labels, %d triangles, %.1f MB in %.1fs", uid, label_map,
             len(labels), index["triangles"], len(data) / 1e6, time.time() - t0)
    return bin_path(uid, label_map)


def load(uid, label_map):
    """{label id: (vertices (n, 3) float32 LPS, faces (m, 3) uint32)} from the cache (tests/tools)."""
    idx = cached(uid, label_map)
    if idx is None:
        return None
    data = bin_path(uid, label_map).read_bytes()
    out = {}
    for lab in idx["labels"]:
        v = np.frombuffer(data, "<f4", lab["v_count"] * 3, lab["v_offset"]).reshape(-1, 3)
        f = np.frombuffer(data, "<u4", lab["i_count"], lab["i_offset"]).reshape(-1, 3)
        out[lab["id"]] = (v, f)
    return out
