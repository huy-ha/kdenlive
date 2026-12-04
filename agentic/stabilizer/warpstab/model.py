"""Stage 2: motion model. Global homography (two-hypothesis MAGSAC, background chosen by spatial coverage) plus
MeshFlow residual vertex motion, with a per-frame model ladder mesh -> homography -> similarity -> translation
-> none, an Occam test, temporal hysteresis and cross-faded mesh weights."""
from __future__ import annotations

import time

import cv2
import numpy as np
from scipy.ndimage import median_filter, minimum_filter1d, gaussian_filter1d

from .common import GX, GY, NVX, NVY, LEVEL_NAMES, apply_h, log, ranges, vertex_grid
from .track import track_pair

import os
GLOBAL_MODEL = os.environ.get("WS_GLOBAL", "affine")   # affine (default) | homography
OCCAM_SHARE = 0.97      # global-l1: similarity inliers >= 97 % of homography inliers -> similarity suffices
HYSTERESIS = 25         # frames: median filter on the model level (no flicker between models)


def coverage(pts, W, H, n=6):
    """Spatial coverage of a point set: distinct cells of an n x n grid, border cells count double."""
    if len(pts) == 0:
        return 0.0
    cx = np.clip((pts[:, 0] / W * n).astype(int), 0, n - 1)
    cy = np.clip((pts[:, 1] / H * n).astype(int), 0, n - 1)
    cells = set(zip(cx.tolist(), cy.tolist()))
    return float(sum(2.0 if (x in (0, n - 1) or y in (0, n - 1)) else 1.0 for x, y in cells))


def fit_global(d0, d1, W, H, prev_motion, thr):
    """Two-hypothesis robust global model: pick the background by spatial coverage (dominant foreground).
    The global model is a 6-dof AFFINE (MAGSAC) by default: per frame pair it captures translation, rotation,
    zoom and the rolling-shutter shear / stretch, and unlike a homography its corners cannot swing by tens of
    pixels on low-inlier pairs (the perspective terms made the analysis depend on the decode resolution, see
    CHANGELOG v6). Local perspective / parallax is left to the MeshFlow residual."""
    hyps = []
    rest = np.ones(len(d0), bool)
    for _ in range(2):
        idx = np.nonzero(rest)[0]
        if len(idx) < 16:
            break
        try:
            if GLOBAL_MODEL == "homography":
                Hm, m = cv2.findHomography(d0[idx], d1[idx], cv2.USAC_MAGSAC, thr, maxIters=2000, confidence=0.995)
            else:
                Am, m = cv2.estimateAffine2D(d0[idx], d1[idx], method=cv2.USAC_MAGSAC, ransacReprojThreshold=thr,
                                             maxIters=2000, confidence=0.995)
                Hm = None if Am is None else np.vstack([Am, [0, 0, 1.0]])
        except cv2.error:
            Hm, m = None, None
        if Hm is None or m is None or not np.all(np.isfinite(Hm)):
            break
        inl = np.zeros(len(d0), bool)
        inl[idx[m.ravel() > 0]] = True
        if inl.sum() < 12:
            break
        hyps.append((Hm, inl))
        rest &= ~inl
        if rest.sum() < 0.3 * len(d0):
            break
    if not hyps:
        return None, None, "none"
    if len(hyps) == 1:
        return hyps[0][0], hyps[0][1], "single"
    sc = []
    corners = np.array([[0, 0], [W, 0], [W, H], [0, H]], float)
    for Hm, inl in hyps:
        cov = coverage(d0[inl], W, H)
        mot = apply_h(Hm, corners) - corners
        dev = np.abs(mot - prev_motion).mean() if prev_motion is not None else 0.0
        sc.append((cov, dev))
    (c0, e0), (c1, e1) = sc
    pick = 0
    if c1 > 1.25 * c0:
        pick = 1
    elif c1 > 0.8 * c0 and e1 < 0.5 * e0:
        pick = 1
    return hyps[pick][0], hyps[pick][1], ("second" if pick else "first")


def meshflow_residual(d0, d1, Hm, W, H):
    """MeshFlow motion propagation of residual motion (after the global homography) to mesh vertices.
    Local outlier rejection: 4x4 sub-image homography RANSAC. f1 = median of features in the 3x3-cell ellipse
    around each vertex, f2 = 3x3 spatial median. Returns (residual[NVY,NVX,2], vertex coverage)."""
    r = d1 - apply_h(Hm, d0)
    keep = np.linalg.norm(r, axis=1) < 0.02 * W
    sx = np.clip((d0[:, 0] / W * 4).astype(int), 0, 3)
    sy = np.clip((d0[:, 1] / H * 4).astype(int), 0, 3)
    thr_local = 1.5 * W / 960.0
    for by in range(4):
        for bx in range(4):
            idx = np.nonzero(keep & (sx == bx) & (sy == by))[0]
            if len(idx) >= 10:
                try:
                    _, m = cv2.findHomography(d0[idx], d1[idx], cv2.RANSAC, thr_local)
                except cv2.error:
                    m = None
                if m is not None:
                    keep[idx[m.ravel() == 0]] = False
            else:
                keep[idx[np.linalg.norm(r[idx], axis=1) > thr_local]] = False
    p, rr = d0[keep], r[keep]
    V = vertex_grid(W, H).reshape(-1, 2)
    cw, ch = W / GX, H / GY
    res = np.zeros((len(V), 2))
    has = np.zeros(len(V), bool)
    if len(p):
        dx = (V[:, None, 0] - p[None, :, 0]) / (1.5 * cw)
        dy = (V[:, None, 1] - p[None, :, 1]) / (1.5 * ch)
        inside = dx * dx + dy * dy <= 1.0
        for i in np.nonzero(inside.sum(1) >= 2)[0]:
            res[i] = np.median(rr[inside[i]], axis=0)
            has[i] = True
    res = res.reshape(NVY, NVX, 2)
    res[..., 0] = median_filter(res[..., 0], 3, mode="nearest")
    res[..., 1] = median_filter(res[..., 1], 3, mode="nearest")
    mag = np.linalg.norm(res, axis=-1, keepdims=True)
    cap = 0.012 * W
    res *= np.minimum(1.0, cap / np.maximum(mag, 1e-9))
    return res, float(has.mean())


def estimate_motion(G, squeeze, timers):
    """Per frame pair t -> t+1: global part g[t] and mesh residual res[t] (NVY,NVX,2, display px), level."""
    T, h, w = G.shape
    W, H = w * squeeze, float(h)
    V = vertex_grid(W, H)
    glob = np.zeros((max(T - 1, 0), NVY, NVX, 2))
    resid = np.zeros_like(glob)
    level = np.zeros(max(T - 1, 0), int)
    sim_alt = [None] * max(T - 1, 0)     # similarity motion kept for the hysteresis demotion
    stats = []
    prev = None
    thr = 1.5 * W / 960.0
    t_tr = t_mo = 0.0
    corners = np.array([[0, 0], [W, 0], [W, H], [0, H]], float)
    for t in range(T - 1):
        a = time.perf_counter()
        init = None
        if prev is not None:
            init = (prev.mean(0) / np.array([squeeze, 1.0])).astype(np.float32)
        p0, p1 = track_pair(G[t], G[t + 1], init)
        b = time.perf_counter()
        t_tr += b - a
        d0 = p0.astype(np.float64) * [squeeze, 1.0]
        d1 = p1.astype(np.float64) * [squeeze, 1.0]
        n = len(d0)
        lev, Hm, inl, which, vcov, occ = 0, None, None, "-", 0.0, None
        if n >= 20:
            Hm, inl, which = fit_global(d0, d1, W, H, prev, thr)
        ninl = int(inl.sum()) if inl is not None else 0
        cov = coverage(d0[inl], W, H) if inl is not None else 0.0
        if Hm is not None and ninl >= 40 and cov >= 10:
            A, _ = cv2.estimateAffinePartial2D(d0[inl], d1[inl], method=cv2.LMEDS)
            if A is not None:
                S3 = np.vstack([A, [0, 0, 1]])
                sim_alt[t] = S3
                dd = np.abs(apply_h(Hm, corners) - apply_h(S3, corners)).max()
                ps = apply_h(S3, d0[inl])
                occ = float((np.linalg.norm(ps - d1[inl], axis=1) < thr).mean())
                if dd > 0.05 * W:          # patent sanity rule: homography and similarity disagree
                    lev, Hm = 2, S3
                    log(f"frame {t}: homography/similarity disagree by {dd:.1f} px -> similarity")
                else:
                    lev = 3
            else:
                lev = 3
        if lev == 0 and n >= 12:
            try:
                A, m = cv2.estimateAffinePartial2D(d0, d1, method=cv2.RANSAC, ransacReprojThreshold=thr * 1.5)
            except cv2.error:
                A, m = None, None
            if A is not None and m is not None and m.sum() >= 10:
                lev, Hm, inl = 2, np.vstack([A, [0, 0, 1]]), m.ravel() > 0
        if lev == 0 and n >= 4:
            tr = np.median(d1 - d0, axis=0)
            lev, Hm = 1, np.array([[1, 0, tr[0]], [0, 1, tr[1]], [0, 0, 1.0]])
        if lev >= 1:
            glob[t] = apply_h(Hm, V.reshape(-1, 2)).reshape(V.shape) - V
            if lev == 3:
                res, vcov = meshflow_residual(d0[inl], d1[inl], Hm, W, H)
                if vcov >= 0.35:
                    lev = 4
                    resid[t] = res
                elif occ is not None and occ >= OCCAM_SHARE and sim_alt[t] is not None:
                    # Occam: no mesh and the similarity explains (almost) everything -> similarity
                    lev = 2
                    glob[t] = apply_h(sim_alt[t], V.reshape(-1, 2)).reshape(V.shape) - V
        level[t] = lev
        if lev:
            prev = (glob[t] + resid[t])[[0, 0, -1, -1], [0, -1, -1, 0]]
        stats.append(dict(n=n, inliers=ninl, coverage=cov, vcov=round(vcov, 2), hyp=which,
                          occam=None if occ is None else round(occ, 3)))
        t_mo += time.perf_counter() - b
    timers["track"] = t_tr
    timers["motion"] = t_mo
    level = hysteresis(level, glob, sim_alt, V)
    fill_gaps(glob, resid, level)
    return glob, resid, level, stats


def hysteresis(level, glob, sim_alt, V):
    """A pair keeps the homography/mesh only if most of its +-12 neighbours do too (global-l1's 25-frame
    hysteresis), so the model does not flicker. Demoted pairs use their similarity."""
    if len(level) < 3:
        return level
    k = min(HYSTERESIS, len(level) | 1)
    hi = (level >= 3).astype(int)
    hf = median_filter(hi, k, mode="nearest")
    n = 0
    for t in np.nonzero((hi == 1) & (hf == 0))[0]:
        if sim_alt[t] is not None:
            glob[t] = apply_h(sim_alt[t], V.reshape(-1, 2)).reshape(V.shape) - V
            level[t] = 2
            n += 1
    if n:
        log(f"hysteresis: {n} isolated homography/mesh pairs demoted to similarity")
    return level


def fill_gaps(glob, resid, level):
    bad = level == 0
    if not bad.any():
        return
    good = np.nonzero(~bad)[0]
    for t in np.nonzero(bad)[0]:
        if len(good):
            lo = good[good < t]
            hi = good[good > t]
            if len(lo) and len(hi) and hi[0] - lo[-1] <= 8:
                a = (t - lo[-1]) / (hi[0] - lo[-1])
                glob[t] = (1 - a) * glob[lo[-1]] + a * glob[hi[0]]
    log(f"tracking failed on {int(bad.sum())} frame pairs: {ranges(np.nonzero(bad)[0])} "
        "(motion interpolated across gaps <= 8 frames, else assumed still)")


def mesh_weight(level, blur_pair):
    """Fractional warping score for the mesh residual: ramps over ~8 frames around non-mesh stretches
    (cross-fade instead of popping) and is multiplied by the blur weight of the pair (motion-blurred
    frames give unreliable local motion)."""
    if len(level) == 0:
        return np.zeros(0)
    m = (level == 4).astype(float)
    m = minimum_filter1d(m, 9, mode="nearest")
    m = gaussian_filter1d(m, 3, mode="nearest")
    m = np.minimum(m, (level == 4))
    return m * blur_pair


def log_levels(level):
    cnt = {LEVEL_NAMES[k]: int((level == k).sum()) for k in range(5)}
    log(f"motion models per frame pair: {cnt}")
    for k in (0, 1, 2, 3):
        if (level == k).any():
            log(f"  {LEVEL_NAMES[k]} on pairs {ranges(np.nonzero(level == k)[0])}")
