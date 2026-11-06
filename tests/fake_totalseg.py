"""Stand-in for the TotalSegmentator CLI in tests: `fake_totalseg.py -i ct.nii.gz -o seg/ [...]`.

Like the real tool it reads the input with nibabel and writes one uint8 mask per structure on
the input's own affine (seg/<name>.nii.gz) plus statistics.json. It "recognises" organs purely
by intensity - each synthetic organ in test_volume3d has its own HU value - so where a label
ends up depends only on where the organ is in the CT, never on assumptions about orientation.
"""
import argparse
import json
from pathlib import Path

import nibabel as nib
import numpy as np

ORGANS = {"liver": 60.0, "spleen": 45.0, "kidney_right": 150.0, "kidney_left": 170.0,
          "gallbladder": 999.0}  # gallbladder: not in the phantom -> empty mask, like the real tool


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-i", required=True)
    ap.add_argument("-o", required=True)
    ap.add_argument("--statistics", action="store_true")
    ap.add_argument("--fast", action="store_true")
    a = ap.parse_args()
    img = nib.load(a.i)
    data = np.asarray(img.dataobj, dtype=np.float32)
    out = Path(a.o)
    out.mkdir(parents=True, exist_ok=True)
    vox_ml = float(abs(np.linalg.det(img.affine[:3, :3]))) / 1000.0
    stats = {}
    for name, hu in ORGANS.items():
        m = (np.abs(data - hu) < 3.0).astype(np.uint8)
        mi = nib.Nifti1Image(m, img.affine, img.header)
        mi.set_data_dtype(np.uint8)
        nib.save(mi, str(out / f"{name}.nii.gz"))
        stats[name] = {"volume": float(m.sum()) * vox_ml * 1000.0,
                       "intensity": float(data[m > 0].mean()) if m.any() else 0.0}
    if a.statistics:
        (out / "statistics.json").write_text(json.dumps(stats))


if __name__ == "__main__":
    main()
