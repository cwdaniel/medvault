"""Per-image facts of a series shared by the tags API and the snapshot renderer."""
import os
from functools import lru_cache

import pydicom

from .. import imaging
from . import geometry


class Bad(Exception):
    """A request problem: str(e) is the message, status the HTTP code."""
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


@lru_cache(maxsize=4096)
def _file_facts(path_str, mtime_ns):
    ds = pydicom.dcmread(path_str, stop_before_pixels=True, force=True)
    return str(ds.get("SOPInstanceUID") or ""), int(ds.Rows), int(ds.Columns)


def entry(uid, i):
    """(sop_instance_uid, frame, rows, cols) of the viewer's image i of the series."""
    idx = imaging.get_index(uid)
    if isinstance(i, bool) or not isinstance(i, int) or i < 0 or i >= len(idx.entries):
        raise Bad("no such image in this series")
    path, frame = idx.entries[i]
    try:
        sop, rows, cols = _file_facts(str(path), os.stat(path).st_mtime_ns)
    except Exception:
        raise Bad("this image could not be read")
    return sop or None, frame, rows, cols


def index_of(uid, sop, frame):
    """Viewer index of the image with this SOP Instance UID and frame, or None."""
    for i in range(len(imaging.get_index(uid).entries)):
        try:
            s, f, _, _ = entry(uid, i)
        except Bad:
            continue
        if s == sop and f == frame:
            return i
    return None


def geoms(uid):
    return [geometry.image_geometry(uid, i) for i in range(len(imaging.get_index(uid).entries))]
