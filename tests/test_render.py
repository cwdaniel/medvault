import io
import json

import numpy as np
import pytest
from PIL import Image

from conftest import phantom, write_series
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
    v = phantom(shape=(40, 40, 40), spacing=(2, 2, 2))
    return _ready(mv, v, v, (2, 2, 2), (2, 2, 2), "T1 MPRAGE 3D")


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
    assert (img[..., 3][mask] == 255).all() and (img[..., 3][~mask] == 0).all()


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
