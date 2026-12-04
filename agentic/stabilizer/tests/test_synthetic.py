"""Synthetic tests with known ground truth (no private footage). Run with ../run_tests.sh."""
from __future__ import annotations

import os

import numpy as np
import pytest

import synth
from warpstab import pipeline, warpfile
from warpstab.cli import do_render
from warpstab.params import Params
from warpstab.videoio import probe

T = 96


def _run(tmp, name, cam, **kw):
    """Render the synthetic clip, analyse + solve + render (CPU renderer: deterministic, no GPU needed)."""
    src = str(tmp / f"{name}.mp4")
    synth.render(src, synth.texture(), cam)
    info = probe(src)
    A = pipeline.analyse(src, info, 1.0, {})
    p = Params(**kw).validate()
    R = pipeline.solve(A, p, {})
    wf = str(tmp / f"{name}.wsw")
    warpfile.write_warp(wf, R, A, p.to_dict(), warpfile.source_key(src, info), p.framing)
    out = str(tmp / f"{name}_stab.mp4")
    do_render(src, wf, out, "cpu", {})
    return src, wf, out, R


@pytest.fixture(scope="module")
def pan_clip(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("pan")
    smooth, jit = synth.trajectory(T, pan_px=3.0, jitter_px=6.0, jitter_deg=0.3)
    return (*_run(tmp, "pan", smooth + jit), smooth, jit)


def test_removes_injected_jitter(pan_clip):
    src, _, out, R, smooth, jit = pan_clip
    m_in = synth.measured_path(synth.read_gray(src))
    m_out = synth.measured_path(synth.read_gray(out))
    # the measurement itself recovers the injected jitter (sanity of the ground truth)
    rec = synth.highpass(m_in)[8:-8, :2]
    assert np.sqrt((rec ** 2).mean()) > 2.0
    j_in = np.sqrt((synth.highpass(m_in)[8:-8, :2] ** 2).sum(1).mean())
    j_out = np.sqrt((synth.highpass(m_out)[8:-8, :2] ** 2).sum(1).mean())
    r_in = np.sqrt((synth.highpass(m_in)[8:-8, 2] ** 2).mean())
    r_out = np.sqrt((synth.highpass(m_out)[8:-8, 2] ** 2).mean())
    print(f"translation jitter {j_in:.2f} -> {j_out:.2f} px, rotation {r_in:.3f} -> {r_out:.3f} deg")
    assert j_out < 0.15 * j_in
    assert r_out < 0.3 * r_in


def test_preserves_injected_pan(pan_clip):
    src, _, out, R, smooth, jit = pan_clip
    m_out = synth.measured_path(synth.read_gray(out))
    v = np.polyfit(np.arange(T)[8:-8], m_out[8:-8, 0], 1)[0]     # px/frame in the output (zoomed by S)
    print(f"pan speed in output {v:.3f} px/frame, expected {3.0 * R['S']:.3f} (S={R['S']:.3f})")
    assert abs(v / (3.0 * R["S"]) - 1) < 0.05
    assert abs(np.polyfit(np.arange(T)[8:-8], m_out[8:-8, 1], 1)[0]) < 0.1


def test_respects_max_scale_and_no_undefined_pixels(tmp_path):
    smooth, jit = synth.trajectory(T, pan_px=0.0, jitter_px=40.0, jitter_deg=1.5, seed=5)
    src, wf, out, R = _run(tmp_path, "big", smooth + jit, max_scale=1.1)
    h, a = warpfile.read_warp(wf)
    assert float(a["scale"].max()) <= 1.1 + 1e-6
    assert float(a["required"].max()) <= 1.1 + 1e-3
    frames = synth.read_gray(out)
    # texture is never darker than 40: any pixel near black is undefined (outside the source)
    dark = (frames < 20).mean(axis=(1, 2))
    print(f"S={R['S']:.3f}, worst frame dark fraction {dark.max():.5f}")
    assert dark.max() == 0.0


def test_warpfile_roundtrip_other_resolution(pan_clip, tmp_path):
    src, wf, out, R, *_ = pan_clip
    h, a = warpfile.read_warp(wf)
    # exact container round trip
    wf2 = str(tmp_path / "copy.wsw")
    warpfile.write(wf2, {k: v for k, v in h.items() if k != "arrays"}, a)
    h2, a2 = warpfile.read_warp(wf2)
    assert h2 == h and all(np.array_equal(a[k], a2[k]) for k in a)
    np.testing.assert_allclose(a["U"], R["Un"], atol=1e-6)
    # the same warp applied to a half-resolution copy equals the downscaled full-resolution result
    import subprocess
    small = str(tmp_path / "small.mp4")
    subprocess.run([synth.FFMPEG, "-v", "error", "-y", "-i", src, "-vf", "scale=480:270:flags=area", "-c:v",
                    "libx264", "-crf", "8", "-g", "12", "-bf", "0", small], check=True)
    out_small = str(tmp_path / "small_stab.mp4")
    do_render(small, wf, out_small, "cpu", {})
    ref = synth.read_gray(out).astype(np.float32)
    ref = np.stack([__import__("cv2").resize(f, (480, 270), interpolation=3) for f in ref])
    got = synth.read_gray(out_small).astype(np.float32)
    c = np.s_[:, 10:-10, 10:-10]
    mse = ((ref[c] - got[c]) ** 2).mean()
    psnr = 10 * np.log10(255 ** 2 / mse)
    print(f"half-resolution re-application PSNR {psnr:.1f} dB")
    assert psnr > 30


def test_rejects_corrupt_file(tmp_path):
    p = tmp_path / "bad.wsw"
    p.write_bytes(b"NOTAWARP" + b"\0" * 32)
    with pytest.raises(ValueError):
        warpfile.read_warp(str(p))


def test_params_validation():
    with pytest.raises(ValueError):
        Params(method="bogus").validate()
    assert Params(max_scale=9).validate().max_scale == 1.6


@pytest.fixture(scope="module")
def slow_pan_analysis(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("slow")
    smooth, jit = synth.trajectory(T, pan_px=1.0, jitter_px=5.0, jitter_deg=0.3, seed=7)
    src = str(tmp / "slow.mp4")
    synth.render(src, synth.texture(seed=3), smooth + jit)
    info = probe(src)
    return src, pipeline.analyse(src, info, 1.0, {})


@pytest.mark.parametrize("kw", [dict(method="position"), dict(method="similarity"), dict(method="perspective"),
                                dict(method="mesh", rolling_shutter="off"), dict(framing="stabilize_only"),
                                dict(framing="crop"), dict(result="no_motion")])
def test_all_controls_give_valid_warps(slow_pan_analysis, kw):
    src, A = slow_pan_analysis
    R = pipeline.solve(A, Params(**kw).validate(), {})
    assert np.all(np.isfinite(R["Un"])) and R["Un"].shape == (T, 17, 17, 2)
    assert 1.0 <= R["S"] <= 1.5 + 1e-6
    if kw.get("framing") in ("stabilize_only", "crop"):
        assert R["S"] == 1.0
    if kw.get("method") == "position":       # rotation / scale are left as shot: correction is a pure translation
        d = R["Un"] - R["Un"][:, :1, :1]
        assert np.abs(d).max() < 1e-9


def test_no_motion_locks_the_camera(slow_pan_analysis):
    """Result = No Motion removes the (slow, 1 px/frame) pan too; Smooth Motion keeps it."""
    _, A = slow_pan_analysis
    v = {}
    for res in ("smooth", "no_motion"):
        R = pipeline.solve(A, Params(result=res).validate(), {})
        v[res] = np.polyfit(np.arange(T), R["sim_smooth"][:, 0] * A["ah"], 1)[0]
    print(f"path speed (analysis px/frame): smooth {v['smooth']:.3f}, no_motion {v['no_motion']:.3f}")
    assert abs(abs(v["smooth"]) - 1.0) < 0.1
    assert abs(v["no_motion"]) < 0.25
