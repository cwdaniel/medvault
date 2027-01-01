"""A stack of slices as one 3D image, with every slice where its own header puts it.

SimpleITK's series reader stacks slices straight. On a CT taken with the gantry tilted each slice also sits a
little to the side of the one before, so the reader's image leans and is too tall by 1 / cos(tilt). read() moves
such slices back to their place, by whole pixels: every value stays as it was measured, a slice is at most half a
pixel off, and as_images() can undo it exactly. The image gets wider by as much as the slices move, so nothing is
cut off. A stack that isn't tilted comes back just as the reader made it."""
import numpy as np
import pydicom
import SimpleITK as sitk

TILT_MM = 1.0       # less than this from the first to the last slice is rounding in the headers
_TAGS = ["ImagePositionPatient", "ImageOrientationPatient", "PixelSpacing", "Rows", "Columns"]


def _head(path):
    return pydicom.dcmread(str(path), stop_before_pixels=True, force=True, specific_tags=_TAGS)


def _sideways(heads):
    """(pixels each slice sits to the side of the first, x and y; mm above it), or None if the stack isn't tilted."""
    try:
        iop = np.array([[float(v) for v in h.ImageOrientationPatient] for h in heads])
        ipp = np.array([[float(v) for v in h.ImagePositionPatient] for h in heads])
        dy, dx = (float(v) for v in heads[0].PixelSpacing)
    except (AttributeError, TypeError, ValueError):
        return None
    if len(heads) < 2 or iop.shape[1:] != (6,) or ipp.shape[1:] != (3,) or np.abs(iop - iop[0]).max() > 1e-3:
        return None
    row, col, step = iop[0][:3], iop[0][3:], ipp - ipp[0]
    side = np.stack([step @ row, step @ col], axis=1)
    px = np.round(side / [dx, dy]).astype(int)
    if np.abs(side).max() < TILT_MM or not px.any():
        return None
    return px, step @ np.cross(row, col)


def moves(files):
    """(pixels read() moves each slice by, x and y and never negative; mm between slices), or None if not tilted."""
    found = _sideways([_head(f) for f in files])
    if found is None or found[1][-1] <= 0:
        return None
    px, up = found
    return px - px.min(axis=0), float(up[-1]) / (len(files) - 1)


def tilted(files):
    """(columns, rows) of the images if the stack is tilted, else None. Reads only two headers."""
    if len(files) < 2:
        return None
    heads = [_head(files[0]), _head(files[-1])]
    return (int(heads[0].Columns), int(heads[0].Rows)) if _sideways(heads) else None


def read(files):
    """The image of these files, which have to be in order along the slice normal."""
    reader = sitk.ImageSeriesReader()
    reader.SetFileNames([str(f) for f in files])
    img = reader.Execute()
    moved = moves(files) if img.GetDimension() == 3 and img.GetNumberOfComponentsPerPixel() == 1 else None
    if moved is None:
        return img
    px, gap = moved
    a = sitk.GetArrayFromImage(img)     # z, y, x
    n, rows, cols = a.shape
    wide, high = px.max(axis=0)
    out = np.full((n, rows + high, cols + wide), a.min(), a.dtype)
    for k, (x, y) in enumerate(px):
        out[k, y:y + rows, x:x + cols] = a[k]
    placed = sitk.GetImageFromArray(out)
    sx, sy, _ = img.GetSpacing()
    d = np.array(img.GetDirection()).reshape(3, 3)
    placed.SetSpacing((sx, sy, gap))
    placed.SetDirection(img.GetDirection())
    placed.SetOrigin([float(v) for v in np.array(img.GetOrigin()) - d[:, 0] * px[0][0] * sx - d[:, 1] * px[0][1] * sy])
    return placed


def as_images(a, moved):
    """An array (z, y, x) on the grid of read(files), slice by slice as the images themselves are. moved: moves(files)."""
    if moved is None:
        return a
    px, _ = moved
    wide, high = px.max(axis=0)
    rows, cols = a.shape[1] - high, a.shape[2] - wide
    return np.stack([a[k, y:y + rows, x:x + cols] for k, (x, y) in enumerate(px)])
