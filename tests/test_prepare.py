import hashlib
import json
import os

import numpy as np
import SimpleITK as sitk

from conftest import phantom, write_series
from medvault import config, db
from medvault.compare import prepare, store
from medvault.compare.volume import load_volume


def _study(mv, tag, date, desc, vol, spacing, series_desc, **kw):
    return write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                        study_desc="MRI BRAIN", series_desc=series_desc, volume=vol,
                        spacing=spacing, **kw)


def _make_set(ref, earlier, seq="x"):
    return store.create_set("brain", ref, earlier, "same", seq)


def test_prepare_3d_pair_ready(mv):
    v = phantom(shape=(48, 48, 48), spacing=(1.5, 1.5, 1.5))
    _study(mv, "R", "20260130", "t1", v, (1.5, 1.5, 1.5), "T1 MPRAGE 3D")
    _study(mv, "E", "20240206", "t1", v, (1.5, 1.5, 1.5), "T1 MPRAGE 3D", origin=(3, -2, 2))
    sid = _make_set("UR", ["UE"])
    prepare.prepare_set(sid)
    s = store.get_set(sid)
    m = s["members"][0]
    assert m["status"] == "ready", m["message"]
    assert s["status"] == "ready"
    assert m["info"]["planes"] == ["axial", "coronal", "sagittal"]
    assert m["info"]["dims"] == "3d"
    print("3d quality", m["info"]["quality"], "coverage", m["info"]["coverage"])
    assert m["info"]["quality"] > 0.9
    assert m["info"]["quality_metric"] == "edge_ncc" and m["info"]["coverage"] > 0.9
    assert store.quality_state(m) == "ok"
    d = prepare.cache_dir(sid, "UE")
    shapes = set()
    for n in ("ref_raw", "ref_norm", "mov_aligned_raw", "mov_aligned_norm",
              "mov_unaligned_raw", "mov_unaligned_norm"):
        a = np.load(d / f"{n}.npy")
        assert a.dtype == np.float32
        shapes.add(a.shape)
    assert len(shapes) == 1
    assert (d / "tx.tfm").exists() and (d / "ref_mask.npy").exists()
    assert m["info"]["n"]["axial"] == list(shapes)[0][0]


def test_prepare_2d_stack_writes_slice_map(mv):
    ref = phantom(shape=(24, 64, 64), spacing=(4, 1.5, 1.5))
    earlier = phantom(shape=(19, 64, 64), spacing=(5, 1.5, 1.5))
    _study(mv, "R", "20260130", "t", ref, (4, 1.5, 1.5), "FLAIR_TRA")
    _study(mv, "E", "20240206", "t", earlier, (5, 1.5, 1.5), "AX FLAIR")
    sid = _make_set("UR", ["UE"])
    prepare.prepare_set(sid)
    m = store.get_set(sid)["members"][0]
    assert m["status"] == "ready", m["message"]
    d = prepare.cache_dir(sid, "UE")
    sm = json.loads((d / "slice_map.json").read_text())
    assert len(sm) == 24
    assert m["info"]["planes"] == ["axial"] and m["info"]["n"] == {"axial": 24}
    assert m["info"]["dims"] == "2d"
    mq = json.loads((d / "match.json").read_text())
    assert len(mq["moving_quantiles"]) == 15 and len(mq["reference_quantiles"]) == 15
    for f in ("ref_n4.npy", "mov_n4.npy", "ref_geom.json", "mov_geom.json", "tx.tfm", "ref_mask.npy"):
        assert (d / f).exists()
    assert set(json.loads((d / "ref_geom.json").read_text())) == {"origin", "spacing", "direction", "size"}
    print("2d quality", m["info"]["quality"])


def test_adc_not_normalised(mv):
    v = phantom(shape=(24, 64, 64), spacing=(4, 1.5, 1.5))
    _study(mv, "R", "20260130", "t", v, (4, 1.5, 1.5), "ADC")
    _study(mv, "E", "20240206", "t", v * 1.0, (4, 1.5, 1.5), "ADC")
    sid = _make_set("UR", ["UE"])
    prepare.prepare_set(sid)
    m = store.get_set(sid)["members"][0]
    assert m["status"] == "ready", m["message"]
    d = prepare.cache_dir(sid, "UE")
    raw = sitk.GetArrayFromImage(load_volume("UE")).astype(np.float32)
    assert np.array_equal(np.load(d / "mov_n4.npy"), raw)
    assert not (d / "match.json").exists()


def test_prepare_marks_error_on_missing_geometry(mv):
    v = phantom(shape=(24, 64, 64), spacing=(4, 1.5, 1.5))
    _study(mv, "R", "20260130", "t", v, (4, 1.5, 1.5), "FLAIR_TRA")
    _study(mv, "E", "20240206", "t", v, (4, 1.5, 1.5), "AX FLAIR OLD",
           extra={"ImagePositionPatient": None})
    sid = _make_set("UR", ["UE"])
    prepare.prepare_set(sid)
    s = store.get_set(sid)
    assert s["members"][0]["status"] == "error"
    assert "AX FLAIR OLD" in s["members"][0]["message"]
    assert s["status"] == "error"


def _xray(mv, tag, date, img):
    return write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                        study_desc="CHEST", series_desc="CHEST PA", volume=img[None],
                        spacing=(1, 1, 1), modality="CR", extra={"ViewPosition": "PA"})


def test_prepare_xray_set_three_dates(mv):
    base = phantom(shape=(40, 128, 128), spacing=(4, 1, 1))[20]
    im = sitk.GetImageFromArray(base.astype(np.float32))
    c = im.TransformContinuousIndexToPhysicalPoint([63.5, 63.5])
    t = sitk.Similarity2DTransform(1.0, np.deg2rad(3), (6.0, 6.0), c)
    moved = sitk.GetArrayFromImage(sitk.Resample(im, im, t, sitk.sitkLinear, 0.0))
    t2 = sitk.Similarity2DTransform(1.0, np.deg2rad(-3), (-6.0, 6.0), c)
    moved2 = sitk.GetArrayFromImage(sitk.Resample(im, im, t2, sitk.sitkLinear, 0.0))
    _xray(mv, "R", "20260130", base)
    _xray(mv, "E1", "20250101", moved)
    _xray(mv, "E2", "20240101", moved2)
    sid = store.create_set("chest", "UR", ["UE1", "UE2"], "same", "CHEST PA")
    prepare.prepare_set(sid)
    s = store.get_set(sid)
    assert s["status"] == "ready"
    for m in s["members"]:
        assert m["status"] == "ready", m["message"]
        assert m["info"]["dims"] == "xr" and m["info"]["planes"] == ["image"]
        print("xr quality", m["info"]["quality"])
        assert m["info"]["quality"] > 0.8


def test_source_dicoms_untouched(mv):
    v = phantom(shape=(24, 64, 64), spacing=(4, 1.5, 1.5))
    _study(mv, "R", "20260130", "t", v, (4, 1.5, 1.5), "FLAIR_TRA")
    _study(mv, "E", "20240206", "t", v, (4, 1.5, 1.5), "AX FLAIR")

    def snap():
        out = {}
        for p in config.LIBRARY_DIR.rglob("*"):
            if p.is_file():
                out[str(p)] = (os.stat(p).st_mtime_ns, hashlib.sha1(p.read_bytes()).hexdigest())
        return out
    before = snap()
    sid = _make_set("UR", ["UE"])
    prepare.prepare_set(sid)
    assert before and snap() == before


def test_reference_bias_corrected_once_per_set(mv, monkeypatch):
    v = phantom(shape=(16, 48, 48), spacing=(4, 2, 2))
    _study(mv, "R", "20260130", "t", v, (4, 2, 2), "FLAIR_TRA")
    for i in range(3):
        _study(mv, f"E{i}", f"2024010{i + 1}", "t", v, (4, 2, 2), f"AX FLAIR {i}")
    calls = []
    real = prepare.n4
    monkeypatch.setattr(prepare, "n4", lambda img, mask: (calls.append(1), real(img, mask))[1])
    sid = _make_set("UR", ["UE0", "UE1", "UE2"])
    prepare.prepare_set(sid)
    assert all(m["status"] == "ready" for m in store.get_set(sid)["members"])
    assert len(calls) == 1 + 3  # reference once, then one per earlier scan


def test_adc_units_unified_to_um2_per_s(mv):
    # Philips-style dADC stored in x10^-3 mm2/s (~0.3-1.5) vs Siemens ADC in x10^-6 mm2/s (300-1500)
    from medvault.compare import render
    ph = phantom(shape=(24, 64, 64), spacing=(4, 1.5, 1.5))
    v = np.where(ph > 0, ph + 800, 0).astype(np.float32)  # 1100..2300 x10^-6 mm2/s
    _study(mv, "R", "20260130", "t", v * 1.0e-3, (4, 1.5, 1.5), "dADC")
    _study(mv, "E", "20240206", "t", v, (4, 1.5, 1.5), "AX DIFFUSION_ADC")
    sid = store.create_set("brain", "UR", ["UE"], "adc", "dADC")
    prepare.prepare_set(sid)
    m = store.get_set(sid)["members"][0]
    assert m["status"] == "ready", m["message"]
    assert m["info"]["adc_units"] == {"ref": "1e-3", "mov": "1e-6"}
    d = prepare.cache_dir(sid, "UE")
    ref, mov = np.load(d / "ref_n4.npy"), np.load(d / "mov_n4.npy")
    tissue = v > 0
    for a in (ref, mov):
        assert abs(np.median(a[tissue]) - np.median(v[tissue])) / np.median(v[tissue]) < 0.01
        assert abs(a[tissue].max() - v.max()) / v.max() < 0.01
    # both panes use the same fixed window and are visibly not black
    k = 12
    w_ref = render.pane_window(sid, "UR", "axial", k, True, True, earlier_uid="UE")
    w_old = render.pane_window(sid, "UE", "axial", k, True, True)
    assert w_ref == w_old == (1000.0, 2000.0)
    import io
    from PIL import Image
    mask = np.load(d / "ref_mask.npy")[k] > 0
    for png in (render.side_png(sid, "UR", "axial", k, True, True, earlier_uid="UE"),
                render.side_png(sid, "UE", "axial", k, True, True)):
        g = np.array(Image.open(io.BytesIO(png)), float)
        assert g[mask].mean() > 20
    # identical tissue -> the difference map is (almost) fully transparent
    diff = np.array(Image.open(io.BytesIO(render.diff_png(sid, "UE", "axial", k))))
    assert (diff[..., 3][mask] == 0).mean() > 0.95



def _small_pair(mv):
    v = phantom(shape=(24, 32, 32), spacing=(4, 1.5, 1.5))
    _study(mv, "R", "20260130", "f", v, (4, 1.5, 1.5), "FLAIR_TRA")
    _study(mv, "E", "20240206", "f", v, (4, 1.5, 1.5), "AX FLAIR")
    return _make_set("UR", ["UE"])


def test_member_info_has_both_series_labels(mv):
    sid = _small_pair(mv)
    prepare.prepare_set(sid)
    info = store.get_set(sid)["members"][0]["info"]
    assert info["seq_label"] == "FLAIR_TRA" and info["mov_label"] == "AX FLAIR"
    # a cache prepared before mov_label existed: looked up from the series table
    store.update_member(sid, "UE", info={k: v for k, v in info.items() if k != "mov_label"})
    assert store.get_set(sid)["members"][0]["info"]["mov_label"] == "AX FLAIR"


def test_reprepare_writes_new_version_and_prunes_old(mv):
    sid = _small_pair(mv)
    prepare.prepare_set(sid)
    first = prepare.cache_dir(sid, "UE")
    prepare.prepare_set(sid)
    second = prepare.cache_dir(sid, "UE")
    assert first != second and second.exists() and not first.exists()
    assert (second / "slice_map.json").exists()
    assert [p.name for p in second.parent.iterdir()] == [second.name]  # no temp dirs left


def test_set_deleted_mid_prepare_leaves_nothing(mv, monkeypatch):
    from medvault import jobs
    sid = _small_pair(mv)
    real = prepare.register

    def register_then_delete(*a, **k):
        tx = real(*a, **k)
        store.delete_set(sid)  # the user deletes the comparison while it is aligning
        return tx
    monkeypatch.setattr(prepare, "register", register_then_delete)
    jid = db.new_job("compare", "x", "Waiting to align", profile_id=1)
    jobs.run_compare(jid, sid)  # must not raise
    assert store.get_set(sid) is None
    assert not (config.RESULTS_DIR / "compare" / str(sid)).exists()
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    assert job["status"] == "done" and "deleted" in job["message"]
    assert db.rows("SELECT * FROM compare_members WHERE set_id=?", (sid,)) == []
