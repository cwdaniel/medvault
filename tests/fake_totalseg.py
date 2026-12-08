"""Stand-in for the TotalSegmentator CLI in tests: `fake_totalseg.py -i ct.nii.gz -o seg/ [...]`
(CT task) or `fake_totalseg.py -i volume.nii.gz -o seg/ -ta total_mr [...]` (MR task).

Like the real tool it reads the input with nibabel and writes one uint8 mask per structure on
the input's own affine (seg/<name>.nii.gz) plus statistics.json. It "recognises" organs purely
by intensity - each synthetic organ in test_volume3d has its own HU value - so where a label
ends up depends only on where the organ is in the CT, never on assumptions about orientation.
With `-ta total_mr` it does the same with MR "signal" values (test_mr_seg's phantom: brain 800,
spinal cord 1200, vertebrae 1500; discs absent). Like the real tool's --statistics, a mask that
touches the edge of the volume gets volume 0 / intensity 0 (not measured).
"""
import argparse
import json
from pathlib import Path

import nibabel as nib
import numpy as np

ORGANS = {"liver": 60.0, "spleen": 45.0, "kidney_right": 150.0, "kidney_left": 170.0,
          "gallbladder": 999.0}  # gallbladder: not in the phantom -> empty mask, like the real tool
MR_STRUCTURES = {"brain": 800.0, "spinal_cord": 1200.0, "vertebrae": 1500.0,
                 "intervertebral_discs": 999.0}


# the lesion tasks (assistant.lesions): every voxel painted LESION_VALUE in the input is "found";
# the first class file gets them, the other class files are empty (like a clean organ)
LESION_VALUE = -42.0
LESION_TASKS = {"lung_nodules": ["lung_nodules"], "kidney_cysts": ["kidney_cyst_left", "kidney_cyst_right"],
                "liver_lesions": ["liver_lesions"], "liver_lesions_mr": ["liver_lesions"],
                "cerebral_bleed": ["intracerebral_hemorrhage"],
                "pleural_pericard_effusion": ["pleural_effusion", "pericardial_effusion"]}


def lesions(a):
    img = nib.load(a.i)
    data = np.asarray(img.dataobj, dtype=np.float32)
    out = Path(a.o)
    out.mkdir(parents=True, exist_ok=True)
    for k, stem in enumerate(LESION_TASKS[a.task]):
        m = (np.abs(data - LESION_VALUE) < 0.5).astype(np.uint8) if k == 0 else np.zeros(data.shape, np.uint8)
        mi = nib.Nifti1Image(m, img.affine, img.header)
        mi.set_data_dtype(np.uint8)
        nib.save(mi, str(out / f"{stem}.nii.gz"))
    (out / "args.json").write_text(json.dumps({"task": a.task}))


def _touches_border(m):
    return bool(m[0].any() or m[-1].any() or m[:, 0].any() or m[:, -1].any()
                or m[:, :, 0].any() or m[:, :, -1].any())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-i", required=True)
    ap.add_argument("-o", required=True)
    ap.add_argument("--statistics", action="store_true")
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("-ta", "--task", default="total")
    ap.add_argument("-nr", "--nr_thr_resamp", type=int, default=1)
    ap.add_argument("-ns", "--nr_thr_saving", type=int, default=6)
    a = ap.parse_args()
    if a.task in LESION_TASKS:
        return lesions(a)
    if a.task not in ("total", "total_mr"):
        raise SystemExit(f"fake TotalSegmentator: unknown task {a.task}")
    table = MR_STRUCTURES if a.task == "total_mr" else ORGANS
    tol = 50.0 if a.task == "total_mr" else 3.0
    img = nib.load(a.i)
    data = np.asarray(img.dataobj, dtype=np.float32)
    out = Path(a.o)
    out.mkdir(parents=True, exist_ok=True)
    vox_ml = float(abs(np.linalg.det(img.affine[:3, :3]))) / 1000.0
    stats = {}
    for name, hu in table.items():
        m = (np.abs(data - hu) < tol).astype(np.uint8)
        mi = nib.Nifti1Image(m, img.affine, img.header)
        mi.set_data_dtype(np.uint8)
        nib.save(mi, str(out / f"{name}.nii.gz"))
        if a.task == "total_mr" and _touches_border(m):
            stats[name] = {"volume": 0.0, "intensity": 0.0}
            continue
        stats[name] = {"volume": float(m.sum()) * vox_ml * 1000.0,
                       "intensity": float(data[m > 0].mean()) if m.any() else 0.0}
    (out / "args.json").write_text(json.dumps({"task": a.task, "fast": a.fast}))
    if a.statistics:
        (out / "statistics.json").write_text(json.dumps(stats))


if __name__ == "__main__":
    main()
