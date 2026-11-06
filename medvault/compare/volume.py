"""Series -> sitk.Image, head mask, N4 bias correction, masked quantile intensity matching."""
from pathlib import Path

import numpy as np
import pydicom
import SimpleITK as sitk

from .. import imaging


class GeometryError(Exception):
    """The series has missing or inconsistent geometry and cannot be used as a volume."""


def _desc(idx):
    first = idx.first
    d = str(getattr(first, "SeriesDescription", "") or "") if first is not None else ""
    return d or idx.series_uid


def _pixel_spacing(ds):
    for key in ("PixelSpacing", "ImagerPixelSpacing"):
        v = ds.get(key)
        if v is not None and len(v) >= 2:
            try:
                r, c = float(v[0]), float(v[1])
                if r > 0 and c > 0:
                    return r, c
            except (TypeError, ValueError):
                pass
    return 1.0, 1.0


def load_volume(series_uid: str) -> sitk.Image:
    idx = imaging.get_index(series_uid)
    name = _desc(idx)
    paths = []
    for p, frame in idx.entries:
        if frame is not None:
            raise GeometryError("multi-frame series are not supported for comparison")
        if p not in paths:
            paths.append(p)
    if not paths:
        raise GeometryError(f"Series '{name}' has no readable images")

    if len(paths) == 1:
        ds = pydicom.dcmread(str(paths[0]), force=True)
        if "ImagePositionPatient" not in ds and ds.get("Modality") in ("CR", "DX", "XA", "RF", "MG"):
            arr, meta = imaging._load_file(str(paths[0]))
            if meta["color"] or arr.ndim != 2:
                raise GeometryError(f"Series '{name}' is not a greyscale image")
            arr = arr.astype(np.float32)
            if meta["invert"]:  # MONOCHROME1: make bright = dense, like MONOCHROME2
                arr = float(arr.max() + arr.min()) - arr
            img = sitk.GetImageFromArray(arr)
            r, c = _pixel_spacing(ds)
            img.SetSpacing((c, r))
            return img

    heads = [pydicom.dcmread(str(p), stop_before_pixels=True, force=True) for p in paths]
    if any(int(h.get("NumberOfFrames", 1) or 1) > 1 for h in heads):
        raise GeometryError("multi-frame series are not supported for comparison")
    try:
        iop = [float(x) for x in heads[0].ImageOrientationPatient]
        normal = np.cross(iop[:3], iop[3:])
        pos = [float(np.dot(normal, [float(x) for x in h.ImagePositionPatient])) for h in heads]
    except Exception:
        raise GeometryError(f"Series '{name}' is missing slice position or orientation tags")
    order = np.argsort(pos, kind="stable")
    pos = np.asarray(pos)[order]
    paths = [paths[i] for i in order]
    if len(paths) > 1:
        gaps = np.diff(pos)
        if np.any(gaps <= 1e-6):
            raise GeometryError(f"Series '{name}' has duplicate or non-monotonic slice positions")
        if gaps.max() - gaps.min() > 0.10 * gaps.mean():
            raise GeometryError(f"Series '{name}' has uneven slice spacing")

    reader = sitk.ImageSeriesReader()
    reader.SetFileNames([str(p) for p in paths])
    try:
        img = reader.Execute()
    except Exception as e:
        raise GeometryError(f"Series '{name}' could not be read: {e}")
    return sitk.Cast(img, sitk.sitkFloat32)


def head_mask(img: sitk.Image) -> sitk.Image:
    arr0 = sitk.GetArrayViewFromImage(img)
    if arr0.size == 0 or float(arr0.max()) == float(arr0.min()):
        raise GeometryError("no head/body region found (image is empty or constant)")
    smooth = sitk.DiscreteGaussian(sitk.Cast(img, sitk.sitkFloat32), 1.0)  # 1 voxel sigma; safe for thin axes
    m = sitk.OtsuThreshold(smooth, 0, 1)  # inside=0, outside=1 default -> choose bright as 1
    m = sitk.Cast(m, sitk.sitkUInt8)
    cc = sitk.RelabelComponent(sitk.ConnectedComponent(m))
    m = sitk.Cast(cc == 1, sitk.sitkUInt8)
    if img.GetDimension() == 3:
        arr = sitk.GetArrayFromImage(m)
        for k in range(arr.shape[0]):
            arr[k] = sitk.GetArrayFromImage(sitk.BinaryFillhole(sitk.GetImageFromArray(arr[k])))
        out = sitk.GetImageFromArray(arr)
    else:
        out = sitk.BinaryFillhole(m)
    out = sitk.Cast(out, sitk.sitkUInt8)
    if not np.any(sitk.GetArrayViewFromImage(out)):
        raise GeometryError("no head/body region found")
    out.CopyInformation(img)
    return out


def n4(img: sitk.Image, mask: sitk.Image) -> sitk.Image:
    img = sitk.Cast(img, sitk.sitkFloat32)
    f = 4 if img.GetDimension() == 3 else 2
    # never shrink an axis below 4 voxels (and never beyond its size)
    factors = [max(1, min(f, int(n) // 4)) for n in img.GetSize()]
    small = sitk.Shrink(img, factors)
    small_mask = sitk.Shrink(sitk.Cast(mask, sitk.sitkUInt8), factors)
    corr = sitk.N4BiasFieldCorrectionImageFilter()
    corr.SetMaximumNumberOfIterations([50, 50, 30])
    corr.Execute(small, small_mask)
    log_bias = corr.GetLogBiasFieldAsImage(img)
    return sitk.Cast(img / sitk.Exp(log_bias), sitk.sitkFloat32)


def match_intensity(moving_arr, moving_mask, ref_arr, ref_mask):
    q = np.linspace(1, 99, 15)
    mv = np.asarray(moving_arr, np.float32)
    ra = np.asarray(ref_arr)
    mm, rm = np.asarray(moving_mask) > 0, np.asarray(ref_mask) > 0
    if mv.shape != mm.shape or ra.shape != rm.shape:
        raise ValueError("match_intensity: array and mask shapes differ")
    if not mm.any() or not rm.any():
        raise ValueError("match_intensity: empty mask, nothing to match")
    mq = np.percentile(mv[mm], q)
    rq = np.percentile(ra[rm], q)
    mq, uniq = np.unique(mq, return_index=True)  # np.interp needs increasing x
    rq = rq[uniq]
    return np.interp(mv, mq, rq).astype(np.float32)
