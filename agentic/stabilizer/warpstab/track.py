"""Stage 1: tracking. Contrast normalisation for flat S-Log3, noise-adaptive denoise, bucketed Shi-Tomasi
corners, forward-backward pyramidal LK, and a per-frame motion-blur measure."""
from __future__ import annotations

import cv2
import numpy as np
from scipy.ndimage import median_filter


def prep_frames(Y):
    """Contrast stretch (one percentile pair per clip) + noise-adaptive Gaussian + CLAHE.
    Returns (frames, noise, sigma, sharpness[T]). Sharpness = Laplacian energy of the stretched frame before
    denoising (used for the blur weights)."""
    idx = np.linspace(0, len(Y) - 1, min(12, len(Y))).astype(int)
    samp = Y[idx].astype(np.float32)
    lo, hi = np.percentile(samp, 0.5), np.percentile(samp, 99.5)
    if hi - lo < 16:
        lo, hi = (lo + hi) / 2 - 8, (lo + hi) / 2 + 8
    g = np.clip((samp - lo) * 255 / (hi - lo), 0, 255)
    hp = g - np.stack([cv2.blur(x, (3, 3)) for x in g])
    noise = float(1.4826 * np.median(np.abs(hp)))
    sigma = 1.0 if noise < 3 else (1.6 if noise < 6 else 2.2)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    out = np.empty_like(Y)
    sharp = np.zeros(len(Y))
    lut = np.clip((np.arange(256) - lo) * 255.0 / (hi - lo), 0, 255).astype(np.uint8)
    for i, f in enumerate(Y):
        s = cv2.LUT(f, lut)
        # sharpness on a lightly pre-smoothed frame so that sensor noise does not count as detail
        lap = cv2.Laplacian(cv2.GaussianBlur(s, (0, 0), 0.8), cv2.CV_32F, ksize=3)
        sharp[i] = float(np.mean(lap * lap))
        f = cv2.GaussianBlur(s, (0, 0), sigma)
        out[i] = clahe.apply(f)
    return out, noise, sigma, sharp


def blur_weights(sharp, win=25):
    """Relative sharpness r_t = sharpness / running median (+-12 frames); weight 1 for sharp frames, falling to
    0.25 for frames with less than half the local sharpness (motion blur at 1/30 s)."""
    if len(sharp) < 3:
        return np.ones(len(sharp)), np.ones(len(sharp))
    med = median_filter(sharp, size=min(win, len(sharp) | 1), mode="nearest")
    r = np.sqrt(sharp / np.maximum(med, 1e-9))
    w = np.clip((r - 0.55) / (0.85 - 0.55), 0.0, 1.0)
    return 0.25 + 0.75 * w, r


def detect(g, cell=32, per_cell=3, min_dist=6):
    h, w = g.shape
    resp = cv2.cornerMinEigenVal(g, 5, ksize=3)
    k = 2 * min_dist + 1
    cand = (resp >= cv2.dilate(resp, np.ones((k, k), np.uint8))) & (resp > 1e-5)
    m = 12
    cand[:m] = cand[-m:] = False
    cand[:, :m] = cand[:, -m:] = False
    ys, xs = np.nonzero(cand)
    if len(xs) == 0:
        return np.zeros((0, 2), np.float32)
    r = resp[ys, xs]
    ncx = (w + cell - 1) // cell
    ci = (ys // cell) * ncx + xs // cell
    order = np.lexsort((-r, ci))
    ci_s, r_s = ci[order], r[order]
    n = len(order)
    first = np.r_[True, ci_s[1:] != ci_s[:-1]]
    start = np.maximum.accumulate(np.where(first, np.arange(n), 0))
    rank = np.arange(n) - start
    keep = (rank < per_cell) & (r_s >= 0.03 * r_s[start])
    sel = order[keep]
    return np.stack([xs[sel], ys[sel]], 1).astype(np.float32)


LK = dict(winSize=(21, 21), maxLevel=4, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
          minEigThreshold=1e-4)


def track_pair(g0, g1, init_shift=None):
    p0 = detect(g0)
    if len(p0) < 4:
        return p0, p0
    q = p0.reshape(-1, 1, 2)
    if init_shift is not None:
        guess = (q + init_shift.reshape(1, 1, 2)).astype(np.float32)
        p1, s1, _ = cv2.calcOpticalFlowPyrLK(g0, g1, q, guess, flags=cv2.OPTFLOW_USE_INITIAL_FLOW, **LK)
    else:
        p1, s1, _ = cv2.calcOpticalFlowPyrLK(g0, g1, q, None, **LK)
    pb, s2, _ = cv2.calcOpticalFlowPyrLK(g1, g0, p1, q.copy(), flags=cv2.OPTFLOW_USE_INITIAL_FLOW, **LK)
    fb = np.linalg.norm(pb.reshape(-1, 2) - p0, axis=1)
    p1 = p1.reshape(-1, 2)
    h, w = g0.shape
    ok = (s1.ravel() == 1) & (s2.ravel() == 1) & (fb < 0.8)
    ok &= (p1[:, 0] > 1) & (p1[:, 0] < w - 2) & (p1[:, 1] > 1) & (p1[:, 1] < h - 2)
    return p0[ok], p1[ok]


def vertex_texture(G, nvx, nvy, n_samples=12):
    """Clip-level saliency per mesh vertex: mean gradient magnitude in the vertex neighbourhood (subspace /
    content-preserving warp: textured regions should keep their shape best). Returns weights ~ 0.5..2."""
    idx = np.linspace(0, len(G) - 1, min(n_samples, len(G))).astype(int)
    acc = None
    for i in idx:
        g = G[i].astype(np.float32)
        m = cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1))
        m = cv2.resize(m, (nvx, nvy), interpolation=cv2.INTER_AREA)
        acc = m if acc is None else acc + m
    acc /= max(acc.mean(), 1e-9)
    return np.clip(0.5 + 0.5 * acc, 0.5, 2.0)
