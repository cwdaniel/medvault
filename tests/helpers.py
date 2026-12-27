"""Synthetic phantoms and a DICOM series writer shared by the compare tests."""
import numpy as np
import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.valuerep import format_number_as_ds
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from medvault import config, db
from medvault.importer import _safe


def _ds(v):
    """Format a number as a DICOM DS string (max 16 chars)."""
    return format_number_as_ds(float(v))


def phantom(shape=(40, 96, 96), spacing=(4.0, 1.0, 1.0), seed=0):
    """Ellipsoid 'head' (800) with two inner ellipsoids (300, 1200) and three small blobs.
    Array order (z, y, x). Deterministic for a given seed."""
    nz, ny, nx = shape
    sz, sy, sx = spacing
    z, y, x = np.meshgrid((np.arange(nz) - (nz - 1) / 2) * sz,
                          (np.arange(ny) - (ny - 1) / 2) * sy,
                          (np.arange(nx) - (nx - 1) / 2) * sx, indexing="ij")
    ez, ey, ex = nz * sz / 2, ny * sy / 2, nx * sx / 2

    def ell(cz, cy, cx, rz, ry, rx):
        return (((z - cz * ez) / (rz * ez)) ** 2 + ((y - cy * ey) / (ry * ey)) ** 2
                + ((x - cx * ex) / (rx * ex)) ** 2) <= 1.0

    vol = np.zeros(shape, np.float32)
    vol[ell(0, 0, 0, 0.85, 0.85, 0.75)] = 800
    vol[ell(0, -0.15, -0.25, 0.4, 0.35, 0.25)] = 300
    vol[ell(0.1, 0.2, 0.3, 0.35, 0.3, 0.22)] = 1200
    rng = np.random.default_rng(seed)
    for _ in range(3):
        c = rng.uniform(-0.35, 0.35, 3)
        r = rng.uniform(0.07, 0.12, 3)
        vol[ell(c[0], c[1], c[2], r[0], r[1], r[2])] = 1500
    return vol


def write_series(mv, *, study_uid, series_uid, study_date, study_desc, series_desc, volume,
                 spacing, origin=(0, 0, 0), direction=None, modality="MR",
                 manufacturer="Siemens", model="Aera", field=1.5, tr=None, te=None,
                 contrast=None, extra=None, profile_id=1):
    """Write one single-frame DICOM per z slice into the library and register it in the db.

    volume is (z, y, x) (a 2D array is treated as one slice); spacing is (sz, sy, sx) in mm;
    direction is a 3x3 matrix whose columns are the row direction, column direction and slice
    normal (default identity). A 2D X-ray is volume shape (1, H, W) with modality "CR": no
    orientation/position tags are written, only PixelSpacing.
    extra: {keyword: value}; a value of None deletes that tag. Returns series_uid."""
    vol = np.asarray(volume, np.float32)
    if vol.ndim == 2:
        vol = vol[None]
    nz, ny, nx = vol.shape
    sz, sy, sx = (float(v) for v in spacing)
    d = np.eye(3) if direction is None else np.asarray(direction, float)
    rowdir, coldir, normal = d[:, 0], d[:, 1], d[:, 2]
    origin = np.asarray(origin, float)
    lo, hi = float(vol.min()), float(vol.max())
    slope = float(_ds((hi - lo) / 65535.0 or 1.0))
    lo = float(_ds(lo))  # use the values exactly as stored in the DS fields
    arr = np.clip(np.round((vol - lo) / slope), 0, 65535).astype(np.uint16)
    xray = modality in ("CR", "DX") and nz == 1

    sdir = config.LIBRARY_DIR / _safe(study_uid) / _safe(series_uid)
    sdir.mkdir(parents=True, exist_ok=True)
    for k in range(nz):
        sop = generate_uid()
        meta = FileMetaDataset()
        meta.MediaStorageSOPClassUID = (pydicom.uid.MRImageStorage if modality == "MR"
                                        else pydicom.uid.CTImageStorage if modality == "CT"
                                        else pydicom.uid.SecondaryCaptureImageStorage)
        meta.MediaStorageSOPInstanceUID = sop
        meta.TransferSyntaxUID = ExplicitVRLittleEndian
        meta.ImplementationClassUID = pydicom.uid.PYDICOM_IMPLEMENTATION_UID
        path = sdir / f"{k:04d}.dcm"
        ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
        ds.SOPClassUID, ds.SOPInstanceUID = meta.MediaStorageSOPClassUID, sop
        ds.PatientName, ds.PatientID = "Test^Phantom", "PH001"
        ds.StudyInstanceUID, ds.SeriesInstanceUID = study_uid, series_uid
        ds.StudyDate, ds.StudyDescription = study_date, study_desc
        ds.SeriesDescription, ds.Modality = series_desc, modality
        ds.Manufacturer, ds.ManufacturerModelName = manufacturer, model
        ds.MagneticFieldStrength = _ds(field)
        ds.InstanceNumber = k + 1
        if tr is not None:
            ds.RepetitionTime = _ds(tr)
        if te is not None:
            ds.EchoTime = _ds(te)
        if contrast:
            ds.ContrastBolusAgent = contrast
        ds.Rows, ds.Columns = ny, nx
        ds.PixelSpacing = [_ds(sy), _ds(sx)]
        ds.SliceThickness = _ds(sz)
        if not xray:
            ds.ImageOrientationPatient = [_ds(v) for v in (*rowdir, *coldir)]
            ds.ImagePositionPatient = [_ds(v) for v in origin + k * sz * normal]
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.BitsAllocated = ds.BitsStored = 16
        ds.HighBit = 15
        ds.PixelRepresentation = 0
        ds.RescaleSlope, ds.RescaleIntercept = _ds(slope), _ds(lo)
        ds.PixelData = arr[k].tobytes()
        for key, val in (extra or {}).items():
            if val is None:
                if hasattr(ds, key):
                    delattr(ds, key)
            else:
                setattr(ds, key, val)
        ds.save_as(str(path), enforce_file_format=True)

    db.upsert_study(study_uid, profile_id=profile_id, patient_name="Test Phantom", patient_id="PH001",
                    study_date=study_date, description=study_desc, modalities=modality)
    db.upsert_series(series_uid, study_uid, sdir, modality=modality, description=series_desc,
                     series_number=1)
    db.set_series_count(series_uid, nz)
    return series_uid


def add_scans(*series_uids):
    """Scans without images, a study each: a comparison is only stored for scans that are there."""
    for uid in series_uids:
        db.upsert_study(f"study of {uid}", profile_id=1)
        db.upsert_series(uid, f"study of {uid}", "")
