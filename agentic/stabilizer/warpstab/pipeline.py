"""Orchestration: analyse (decode -> track -> model, saved as the analysis side-car) and solve
(paths -> smooth -> warp solve -> framing). Native equivalents: ``StabilizeAnalysisTask`` (background job)
and ``StabilizeSolver`` (cheap, re-run whenever a control changes; no re-tracking)."""
from __future__ import annotations

import os
import time

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter1d, maximum_filter1d

from . import framing, model, paths, smooth, track, warpsolve
from .common import NVX, NVY, log, ranges, vertex_grid
from .videoio import analysis_size, read_luma

ASAP_ALPHA = float(os.environ.get("WS_ASAP", "5"))


def analyse(inp, info, squeeze, timers):
    """Expensive pass (once per clip): decode a 960-wide luma proxy, track, fit per-pair motion models."""
    aw, ah = analysis_size(info)
    a = time.perf_counter()
    Y = read_luma(inp, aw, ah)
    timers["decode_analysis"] = time.perf_counter() - a
    a = time.perf_counter()
    G, noise, sig, sharp = track.prep_frames(Y)
    del Y
    texw = track.vertex_texture(G, NVX, NVY)
    timers["prep"] = time.perf_counter() - a
    T = len(G)
    log(f"input {info['w']}x{info['h']} {T} frames @ {info['fps']:.3f}; analysis {aw}x{ah} (always 960 wide), "
        f"squeeze {squeeze}; noise {noise:.1f} -> denoise sigma {sig}")
    glob, resid, level, stats = model.estimate_motion(G, squeeze, timers)
    del G
    bw, rel = track.blur_weights(sharp)
    nb = int((bw < 0.9).sum())
    if nb:
        log(f"motion blur: {nb} frames below 0.9 blur weight ({ranges(np.nonzero(bw < 0.9)[0])})")
    return dict(glob=glob, resid=resid, level=level, blur=bw, rel_sharp=rel, texw=texw, aw=aw, ah=ah,
                squeeze=squeeze, fps=info["fps"], noise=noise, stats=stats)


def _perspective_only(E, Wd, Hd):
    """Method = Perspective: replace each frame's local correction by the single homography that best fits it."""
    V = vertex_grid(Wd, Hd).reshape(-1, 2)
    out = np.zeros_like(E)
    for t in range(len(E)):
        Hm, _ = cv2.findHomography(V, V + E[t].reshape(-1, 2), 0)
        if Hm is not None and np.all(np.isfinite(Hm)):
            q = np.c_[V, np.ones(len(V))] @ Hm.T
            out[t] = (q[:, :2] / q[:, 2:3] - V).reshape(E[t].shape)
    return out


def solve(A, p, timers):
    """p: params.Params. Returns dict with Un (T,NVY,NVX,2 normalised), S, crop_k, required and paths."""
    level, glob, resid = A["level"], A["glob"], A["resid"]
    T = len(level) + 1
    Wd, Hd = A["aw"] * A["squeeze"], float(A["ah"])
    fps = A["fps"]
    V = vertex_grid(Wd, Hd)
    zero = np.zeros((T, NVY, NVX, 2))
    if T < 8:
        log(f"clip too short ({T} frames): no stabilisation (identity warp)")
        return dict(Un=zero, S=1.0, crop_k=1.0, required=np.ones(T), P=zero + V[None] / [Wd, Hd],
                    info={"short": True}, budget=1.0)
    a = time.perf_counter()
    local = p.method in ("mesh", "perspective")
    bw = A["blur"]
    mw = model.mesh_weight(level, np.minimum(bw[:-1], bw[1:]))
    model.log_levels(level)
    mot = glob + (mw[:, None, None, None] * resid if local else 0.0)
    C = np.zeros((T, NVY, NVX, 2))
    C[1:] = np.cumsum(mot, 0)
    Cg = np.zeros_like(C)
    Cg[1:] = np.cumsum(glob, 0)
    Ssim, c, R = paths.decompose(V[None] + C, Wd, Hd, V[None] + Cg)
    timers["paths"] = time.perf_counter() - a

    # ---- local residual: fixed 1 Hz low-pass, then ASAP rigidity
    a = time.perf_counter()
    if local:
        Rs = smooth.smooth_residual(R, fps)
        E = Rs - R
        E = warpsolve.asap_solve(E, A["texw"], ASAP_ALPHA, Wd, Hd) if p.method == "mesh" else _perspective_only(E, Wd, Hd)
        if p.rolling_shutter == "off":
            E = np.stack([E[t] - warpsolve.nonsimilar_affine(E[t], V) for t in range(T)])
    else:
        Rs, E = R, np.zeros_like(R)
    ring = np.concatenate([E[:, 0], E[:, -1], E[:, :, 0], E[:, :, -1]], 1)
    e_n = np.abs(ring).max(axis=(1, 2)) / Hd
    e_n = gaussian_filter1d(maximum_filter1d(e_n, 25, mode="nearest"), 4, mode="nearest")
    timers["smooth_local"] = time.perf_counter() - a

    # ---- global similarity path: constrained zero-phase QP with automatic zoom budget
    a = time.perf_counter()
    lam, sig = smooth.l1_params(p.smoothness, fps)
    anchor = paths.gauss_smooth(c, sig)
    lamt = lam * (1.0 + 2.0 * (1.0 - bw))
    wt = 1.0 / (1.0 + 2.0 * (1.0 - bw))
    pth, info, budget = smooth.global_path(c, Ssim, Wd / Hd, e_n, lamt, anchor, wt, p, Hd, fps)
    if pth is None:
        log("falling back to a Gaussian similarity path (max-scale clamp still applies)")
        pth = paths.gauss_smooth(c, sig * 1.5)
        info = {"fallback": "gaussian"}
    else:
        log(f"{smooth.PATH_SOLVER} path: zoom budget {budget:.3f}, {info}")
    if p.method == "position":
        pth = pth.copy()
        pth[:, 2:4] = c[:, 2:4]            # rotation and scale left as shot
    Vn = paths.to_norm_pts(V, Wd, Hd).reshape(-1, 2)
    Vh = np.c_[Vn, np.ones(len(Vn))]
    Usim = np.zeros((T, NVY, NVX, 2))
    for t in range(T):
        d = Vh @ (paths.sim_mat(pth[t]) - Ssim[t]).T
        Usim[t] = (d[:, :2] * Hd).reshape(NVY, NVX, 2)
    timers["smooth_global"] = time.perf_counter() - a

    # ---- warp solve (distortion floor) and framing
    a = time.perf_counter()
    if local:
        Ef, beta, beta_all, dist0 = warpsolve.distortion_floor(Usim, E, Wd, Hd, p.distortion_floor)
    else:
        Ef, beta, beta_all, dist0 = E, np.ones(T), np.ones(T), np.ones(T)
    U = Usim + Ef
    Un = U / np.array([Wd, Hd])
    if not np.all(np.isfinite(Un)):
        log("non-finite warp: falling back to identity")
        Un = np.zeros_like(Un)
    if p.framing in ("crop", "crop_autoscale"):
        Un = framing.clamp_updates(Un, p.max_scale)
    req = framing.required_scale(Un)
    S, crop_k = framing.choose_scale(req, p.framing, p.max_scale)
    timers["warp_solve"] = time.perf_counter() - a
    log(f"framing {p.framing}: clip scale {S:.3f} (required: median {np.median(req):.3f}, max {req.max():.3f}; "
        f"budget {budget:.3f}, cap {p.max_scale})")
    P = (V[None] + C + Un * np.array([Wd, Hd])) / np.array([Wd, Hd])
    return dict(Un=Un, S=S, crop_k=crop_k, required=req, beta=beta, dist_before=dist0, mesh_weight=mw,
                P=P, sim_raw=c, sim_smooth=pth, info=info, budget=budget)
