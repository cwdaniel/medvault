import io
import json

import numpy as np
import pytest
from PIL import Image

from conftest import phantom, write_series
from helpers import add_scans
from medvault.compare import prepare, render, store


def _study(mv, tag, date, vol, spacing, series_desc, **kw):
    return write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                        study_desc="MRI BRAIN", series_desc=series_desc, volume=vol,
                        spacing=spacing, **kw)


def _ready(mv, ref, earlier, rsp, esp, desc, **kw):
    _study(mv, "R", "20260130", ref, rsp, desc)
    _study(mv, "E", "20240206", earlier, esp, desc, **kw)
    sid = store.create_set("brain", "UR", ["UE"], "same", "x")
    prepare.prepare_set(sid)
    assert store.get_set(sid)["members"][0]["status"] == "ready"
    return sid


@pytest.fixture
def pair3d(mv):
    v = phantom(shape=(40, 40, 40), spacing=(1.5, 1.5, 1.5))
    return _ready(mv, v, v, (1.5, 1.5, 1.5), (1.5, 1.5, 1.5), "T1 MPRAGE 3D")


@pytest.fixture
def stack2d(mv):
    ref = phantom(shape=(24, 64, 64), spacing=(4, 1.5, 1.5))
    earlier = phantom(shape=(19, 64, 64), spacing=(5, 1.5, 1.5))
    return _ready(mv, ref, earlier, (4, 1.5, 1.5), (5, 1.5, 1.5), "FLAIR_TRA")


def _dec(b):
    return Image.open(io.BytesIO(b))


def test_side_png_shapes_match(pair3d):
    a = _dec(render.side_png(pair3d, "UR", "axial", 20, True, True, earlier_uid="UE"))
    b = _dec(render.side_png(pair3d, "UE", "axial", 20, True, True))
    assert a.size == b.size
    for p in ("coronal", "sagittal"):
        assert _dec(render.side_png(pair3d, "UR", p, 10, True, True)).size == \
            _dec(render.side_png(pair3d, "UE", p, 10, True, True)).size


@pytest.fixture
def pair3d_scaled(mv):
    v = phantom(shape=(40, 40, 40), spacing=(1.5, 1.5, 1.5))
    return _ready(mv, v, v * 1.7, (1.5, 1.5, 1.5), (1.5, 1.5, 1.5), "T1 MPRAGE 3D")


def test_raw_mode_each_pane_has_own_window(pair3d_scaled):
    sid = pair3d_scaled
    shared = render.shared_window(sid, "UE", "axial", 20, False)
    ref_w = render.pane_window(sid, "UR", "axial", 20, True, False, earlier_uid="UE")
    old_w = render.pane_window(sid, "UE", "axial", 20, True, False)
    assert ref_w == pytest.approx(shared)
    assert old_w[1] == pytest.approx(1.7 * shared[1], rel=0.05)  # the earlier pane's own range
    assert old_w != pytest.approx(shared, rel=0.05)
    # so the raw earlier pane is not blown out: both panes look alike in brightness
    a = np.array(_dec(render.side_png(sid, "UR", "axial", 20, True, False, earlier_uid="UE")), float)
    b = np.array(_dec(render.side_png(sid, "UE", "axial", 20, True, False)), float)
    assert abs(a.mean() - b.mean()) < 5
    # normalized=1 is unchanged: both panes use the shared (reference) window
    norm = render.shared_window(sid, "UE", "axial", 20, True)
    assert render.pane_window(sid, "UE", "axial", 20, True, True) == pytest.approx(norm)
    # an explicit window always wins
    assert render.pane_window(sid, "UE", "axial", 20, True, False, 100.0, 50.0) == (100.0, 50.0)


def test_bad_plane_raises(stack2d):
    with pytest.raises(ValueError):
        render.side_array(stack2d, "UE", "sagittal", 5)
    with pytest.raises(ValueError):
        render.side_png(stack2d, "UR", "coronal", 5, True, True)


def test_index_clamped(pair3d):
    a = render.side_array(pair3d, "UE", "axial", 10_000)
    b = render.side_array(pair3d, "UE", "axial", -5)
    assert a.shape == b.shape and a.dtype == np.float32


def test_overlay_alpha_extremes(pair3d):
    wc, ww = render.shared_window(pair3d, "UE", "axial", 20, True)
    new = np.array(_dec(render.side_png(pair3d, "UR", "axial", 20, True, True, wc, ww,
                                        earlier_uid="UE")))
    old = np.array(_dec(render.side_png(pair3d, "UE", "axial", 20, True, True, wc, ww)))
    assert np.array_equal(np.array(_dec(render.overlay_png(pair3d, "UE", "axial", 20, 0.0, wc, ww))), new)
    assert np.array_equal(np.array(_dec(render.overlay_png(pair3d, "UE", "axial", 20, 1.0, wc, ww))), old)


def test_diff_zero_for_identical(pair3d):
    # make the aligned earlier volume identical to the reference
    d = prepare.cache_dir(pair3d, "UE")
    np.save(d / "mov_aligned_norm.npy", np.load(d / "ref_norm.npy"))
    img = np.array(_dec(render.diff_png(pair3d, "UE", "axial", 20)))
    mask = np.load(d / "ref_mask.npy")[20] > 0
    assert mask.any() and img.shape[2] == 4
    assert (img[..., :3][mask] >= 247).all()
    assert (img[..., 3][mask] == 0).all() and (img[..., 3][~mask] == 0).all()


def test_matched_background_stays_dark_2d(stack2d):
    # render's match.json path keeps the earlier background at the reference background (~0)
    d = prepare.cache_dir(stack2d, "UE")
    mq = json.loads((d / "match.json").read_text())
    assert {"moving_range", "reference_range"} <= set(mq)
    shown = render.side_array(stack2d, "UE", "axial", 12, aligned=True, normalized=True)
    ref = render.side_array(stack2d, "UR", "axial", 12)
    mask = np.load(d / "ref_mask.npy")[12] > 0
    corner = np.zeros_like(mask)
    corner[:4, :4] = True  # well outside the head
    assert not (mask & corner).any()
    assert np.abs(shown[corner]).max() <= np.abs(ref[corner]).max() + 0.01 * np.abs(ref).max()


def test_slice_info_2d(stack2d):
    sm = json.loads((prepare.cache_dir(stack2d, "UE") / "slice_map.json").read_text())
    for k in (0, 7, 23):
        info = render.slice_info(stack2d, "UE", "axial", k)
        assert isinstance(info["warn"], bool)
        assert info["earlier_index"] == sm[k]["earlier_index"]
        assert info["warn"] == sm[k]["warn"]
    assert render.slice_info(stack2d, "UE", "axial", 999)["earlier_index"] == sm[-1]["earlier_index"]


def test_2d_side_and_diff_render(stack2d):
    ref = render.side_array(stack2d, "UR", "axial", 12)
    mov = render.side_array(stack2d, "UE", "axial", 12)
    assert ref.shape == mov.shape == (64, 64)
    render.side_array(stack2d, "UE", "axial", 12, aligned=False, normalized=False)
    assert _dec(render.diff_png(stack2d, "UE", "axial", 12)).size == (64, 64)
    assert _dec(render.side_png(stack2d, "UE", "axial", 12, True, True, max_size=32)).size[0] <= 32


def test_3d_orientation(pair3d):
    d = prepare.cache_dir(pair3d, "UE")
    vol = np.load(d / "ref_norm.npy")
    assert np.array_equal(render.side_array(pair3d, "UR", "coronal", 7, earlier_uid="UE"),
                          np.flipud(vol[:, 7, :]))
    assert np.array_equal(render.side_array(pair3d, "UR", "sagittal", 7), np.flipud(vol[:, :, 7]))


# ---- ADC units, sigma, readiness, X-ray ------------------------------------------------------

def _fake_adc(mv, scale, delta_mm2s, tag="A"):
    """A hand-built ready ADC set as prepare caches it (x10^-6 mm2/s, i.e. scale=1e6): reference
    0.8e-3 mm2/s, earlier lower by delta (mm2/s)."""
    uid_r, uid_e = f"R{tag}", f"E{tag}"
    add_scans(uid_r, uid_e)
    sid = store.create_set("brain", uid_r, [uid_e], "adc", "ADC")
    shape = (6, 8, 8)
    d = prepare.cache_dir(sid, uid_e)
    d.mkdir(parents=True)
    ref = np.full(shape, 0.8e-3 * scale, np.float32)
    old = ref - np.float32(delta_mm2s * scale)
    mask = np.zeros(shape, np.uint8)
    mask[:, 2:6, 2:6] = 1
    for n, a in (("ref_raw", ref), ("ref_norm", ref), ("mov_aligned_raw", old),
                 ("mov_aligned_norm", old), ("mov_unaligned_raw", old),
                 ("mov_unaligned_norm", old), ("ref_mask", mask)):
        np.save(d / f"{n}.npy", a)
    store.update_member(sid, uid_e, status="ready", info={
        "dims": "3d", "planes": ["axial", "coronal", "sagittal"], "n": {"axial": 6},
        "adc_units": {"ref": "1e-6", "mov": "1e-6"}})
    return sid, uid_e, mask


def test_adc_window_is_fixed(mv):
    sid, ue, _ = _fake_adc(mv, 1.0e6, 0.0)
    for normalized in (True, False):
        assert render.shared_window(sid, ue, "axial", 3, normalized) == (1000.0, 2000.0)
        assert render.pane_window(sid, ue, "axial", 3, True, normalized) == (1000.0, 2000.0)


def test_adc_cache_from_before_unit_fix_is_refused(mv):
    # an ADC member prepared before units were unified may mix x10^-3 and x10^-6 values
    sid, ue, _ = _fake_adc(mv, 1.0e6, 0.0)
    store.update_member(sid, ue, info={"dims": "3d", "planes": ["axial"], "n": {"axial": 6}})
    with pytest.raises(ValueError, match="prepare"):
        render.diff_png(sid, ue, "axial", 3)
    with pytest.raises(ValueError, match="prepare"):
        render.side_png(sid, ue, "axial", 3, True, True)


@pytest.mark.parametrize("scale", [1.0e6])
def test_adc_diff_scale_and_clip(mv, scale):
    # newer - older = +0.5e-3 mm2/s -> t = +0.5 -> rgb (255, 156, 156)
    sid, ue, mask = _fake_adc(mv, scale, 0.5e-3)
    img = np.array(_dec(render.diff_png(sid, ue, "axial", 3)))
    m = mask[3] > 0
    assert (img[..., 0][m] == 255).all()
    assert (np.abs(img[..., 1][m].astype(int) - 156) <= 1).all()
    assert (img[..., 3][~m] == 0).all()
    # dead-zone below |t| = 0.1, then linear: round(255 * 0.85 * (0.5 - 0.1) / 0.9) = 96
    assert (np.abs(img[..., 3][m].astype(int) - 96) <= 1).all()
    # +2e-3 clips at t = +1.0 -> g = 56 ; -2e-3 -> blue side, red channel 56
    sid2, ue2, _ = _fake_adc(mv, scale, 2.0e-3, "B")
    hi = np.array(_dec(render.diff_png(sid2, ue2, "axial", 3)))[..., :3][m]
    assert (np.abs(hi[:, 1].astype(int) - 56) <= 1).all()
    sid3, ue3, _ = _fake_adc(mv, scale, -2.0e-3, "C")
    lo = np.array(_dec(render.diff_png(sid3, ue3, "axial", 3)))[..., :3][m]
    assert (np.abs(lo[:, 0].astype(int) - 56) <= 1).all()


@pytest.mark.parametrize("delta, alpha", [(0.05e-3, 0), (0.0999e-3, 0), (0.1e-3, 0),
                                          (0.55e-3, 108), (1.0e-3, 217), (1.5e-3, 217)])
def test_diff_alpha_dead_zone(mv, delta, alpha):
    # tiny differences (|t| < 0.1) are fully transparent: no faint wash over all tissue
    sid, ue, mask = _fake_adc(mv, 1.0e6, delta)
    img = np.array(_dec(render.diff_png(sid, ue, "axial", 3)))
    assert (np.abs(img[..., 3][mask[3] > 0].astype(int) - alpha) <= 1).all()


def test_diff_sigma_is_volume_wide(pair3d):
    s = store.get_set(pair3d)
    m = s["members"][0]
    d = prepare.cache_dir(pair3d, "UE")
    sig = render._sigma(d, m)
    vol, mask = np.load(d / "ref_norm.npy"), np.load(d / "ref_mask.npy") > 0
    assert sig == pytest.approx(float(np.std(vol[mask])), rel=1e-5)
    # slices with different local contrast still share the one scale
    assert np.std(vol[5][mask[5]]) != pytest.approx(np.std(vol[20][mask[20]]), rel=1e-3)
    assert render._sigma(d, m) == sig


def test_unready_member_raises(mv):
    add_scans("UR", "UE")
    sid = store.create_set("brain", "UR", ["UE"], "same", "x")
    with pytest.raises(ValueError, match="not prepared"):
        render.slice_info(sid, "UE", "axial", 0)
    with pytest.raises(ValueError, match="not prepared"):
        render.side_png(sid, "UR", "axial", 0, True, True)


def test_xray_side_png(mv):
    base = phantom(shape=(40, 96, 96), spacing=(4, 1, 1))[20]
    for tag, date in (("R", "20260130"), ("E", "20240101")):
        write_series(mv, study_uid=f"S{tag}", series_uid=f"U{tag}", study_date=date,
                     study_desc="CHEST", series_desc="CHEST PA", volume=base[None],
                     spacing=(1, 1, 1), modality="CR", extra={"ViewPosition": "PA"})
    sid = store.create_set("chest", "UR", ["UE"], "same", "CHEST PA")
    prepare.prepare_set(sid)
    assert store.get_set(sid)["members"][0]["status"] == "ready"
    a = _dec(render.side_png(sid, "UR", "image", 0, True, True, earlier_uid="UE"))
    b = _dec(render.side_png(sid, "UE", "image", 3, True, True))
    assert a.size == b.size == (96, 96)
    assert render.slice_info(sid, "UE", "image", 0)["warn"] is False
    assert _dec(render.diff_png(sid, "UE", "image", 0)).size == (96, 96)


# ---- orientation letters -----------------------------------------------------------------------

def test_orientation_letters_axial_canonical(pair3d):
    assert render.orientation_letters(pair3d, "axial") == ("R", "A")
    assert render.orientation_letters(pair3d, "coronal") == ("R", "S")
    assert render.orientation_letters(pair3d, "sagittal") == ("A", "S")


def test_orientation_letters_sagittal_stack_direction():
    # sagittal 2D stack: rows run toward P (+y), columns toward I (-z); normal along x
    rowdir, coldir = [0, 1, 0], [0, 0, -1]
    normal = np.cross(rowdir, coldir)
    d = np.column_stack([rowdir, coldir, normal]).ravel().tolist()
    assert render.letters_from_direction(d) == ("A", "S")
    assert render.letters_from_direction(np.eye(3).ravel().tolist()) == ("R", "A")  # axial


def test_orientation_letters_from_2d_stack_geometry(mv):
    rowdir, coldir = np.array([0, 1, 0]), np.array([0, 0, -1])
    direction = np.column_stack([rowdir, coldir, np.cross(rowdir, coldir)])
    v = phantom(shape=(20, 48, 48), spacing=(4, 1.5, 1.5))
    for tag, date in (("R", "20260130"), ("E", "20240206")):
        _study(mv, tag, date, v, (4, 1.5, 1.5), "SAG T2", direction=direction)
    sid = store.create_set("brain", "UR", ["UE"], "same", "x")
    prepare.prepare_set(sid)
    assert store.get_set(sid)["members"][0]["info"]["planes"] == ["sagittal"]
    assert render.orientation_letters(sid, "sagittal") == ("A", "S")


def test_markers_drawn_unless_off(pair3d):
    on = np.array(_dec(render.side_png(pair3d, "UE", "axial", 20, True, True)), float)
    off = np.array(_dec(render.side_png(pair3d, "UE", "axial", 20, True, True, markers=False)), float)
    h, w = on.shape
    changed = np.abs(on - off) > 0
    assert changed[h // 3: 2 * h // 3, : w // 5].any()   # "R" at mid-left
    assert changed[: h // 5, w // 3: 2 * w // 3].any()   # "A" at top-centre
    assert not changed[h // 3: 2 * h // 3, w // 3: 2 * w // 3].any()  # the anatomy is untouched
    assert on[changed].max() > 200 and on[changed].min() < 40  # white letter, dark outline


def test_overlay_respects_raw_flags(pair3d_scaled):
    sid = pair3d_scaled
    raw = render.overlay_png(sid, "UE", "axial", 20, 1.0, aligned=False, normalized=False, markers=False)
    side = render.side_png(sid, "UE", "axial", 20, False, False, markers=False)
    assert np.array_equal(np.array(_dec(raw)), np.array(_dec(side)))
