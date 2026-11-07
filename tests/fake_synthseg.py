"""Stand-in for FreeSurfer's mri_synthseg in tests:
`fake_synthseg.py --i in.nii.gz --o seg.nii.gz --vol vol.csv --threads N --cpu [--parc] [--robust]`.

Like the real tool it returns labels at 1 mm isotropic in the input's PHYSICAL space but on
its OWN grid: axis-aligned (identity LPS direction - the test input is sagittal), covering the
input's bounding box. Each structure is an ellipsoid at a fixed LPS position (STRUCTURES), so a
label can only land where test_synthseg expects it if MedVault resamples in physical space.
With --parc the cortex patches carry Desikan-Killiany parcel ids (1000s/2000s); without it
they are plain cortex 3 / 42, like the real tool.
"""
import argparse
import json
import os

import numpy as np
import SimpleITK as sitk

# FreeSurfer id: (centre LPS mm, radii mm). LPS: +x = patient LEFT, +y = posterior, +z = up.
STRUCTURES = {
    4: ((8.0, 0.0, 46.0), (4.0, 10.0, 6.0)),     # Left lateral ventricle
    43: ((-8.0, 0.0, 46.0), (4.0, 10.0, 6.0)),   # Right lateral ventricle
    10: ((7.0, 10.0, 32.0), (4.0, 5.0, 5.0)),    # Left thalamus
    49: ((-7.0, 10.0, 32.0), (4.0, 5.0, 5.0)),   # Right thalamus
    16: ((0.0, 14.0, 20.0), (5.0, 5.0, 6.0)),    # Brainstem
    1028: ((14.0, -20.0, 54.0), (6.0, 6.0, 5.0)),   # ctx-lh-superiorfrontal -> Left frontal
    1003: ((18.0, -14.0, 50.0), (4.0, 4.0, 4.0)),   # ctx-lh-caudalmiddlefrontal -> Left frontal
    1011: ((14.0, 26.0, 40.0), (5.0, 5.0, 5.0)),    # ctx-lh-lateraloccipital -> Left occipital
    2028: ((-14.0, -20.0, 54.0), (6.0, 6.0, 5.0)),  # ctx-rh-superiorfrontal -> Right frontal
    2030: ((-22.0, -4.0, 30.0), (4.0, 6.0, 4.0)),   # ctx-rh-superiortemporal -> Right temporal
}


def label_at(x, y, z, parc=True, grow=0.0):
    """Label array for LPS coordinate arrays (later entries win). grow: mm added to (or, < 0,
    taken from) every radius - the tests' interior / exterior checks."""
    out = np.zeros(np.shape(x), np.int32)
    for fs_id, (c, r) in STRUCTURES.items():
        r = [v + grow for v in r]
        m = (((x - c[0]) / r[0]) ** 2 + ((y - c[1]) / r[1]) ** 2 + ((z - c[2]) / r[2]) ** 2) <= 1
        out[m] = fs_id if parc or fs_id < 1000 else (3 if fs_id < 2000 else 42)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--i", required=True)
    ap.add_argument("--o", required=True)
    ap.add_argument("--vol")
    ap.add_argument("--threads", type=int, default=1)
    ap.add_argument("--cpu", action="store_true")
    ap.add_argument("--parc", action="store_true")
    ap.add_argument("--robust", action="store_true")
    a = ap.parse_args()
    img = sitk.ReadImage(a.i)
    size = img.GetSize()
    corners = np.array([img.TransformContinuousIndexToPhysicalPoint(
        [(-0.5 if b == 0 else s - 0.5) for b, s in zip(bits, size)])
        for bits in np.ndindex(2, 2, 2)])
    lo, hi = corners.min(0), corners.max(0)
    n = np.ceil(hi - lo).astype(int)
    origin = lo + 0.5
    zz, yy, xx = np.meshgrid(*(origin[k] + np.arange(n[k]) for k in (2, 1, 0)), indexing="ij")
    lab = label_at(xx, yy, zz, a.parc)
    out = sitk.GetImageFromArray(lab)
    out.SetOrigin(tuple(origin))
    out.SetSpacing((1.0, 1.0, 1.0))
    sitk.WriteImage(out, a.o, True)
    if a.vol:
        ids, counts = np.unique(lab[lab > 0], return_counts=True)
        with open(a.vol, "w") as f:
            f.write("subject," + ",".join(f"label {i}" for i in ids) + "\n")
            f.write("in.nii.gz," + ",".join(str(float(c)) for c in counts) + "\n")
    log = os.environ.get("FAKE_SYNTHSEG_LOG")
    if log:
        with open(log, "a") as f:
            f.write(json.dumps({"threads": a.threads, "cpu": a.cpu, "parc": a.parc,
                                "robust": a.robust}) + "\n")


if __name__ == "__main__":
    main()
