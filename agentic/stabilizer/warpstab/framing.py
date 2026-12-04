"""Stage 6 - framing (native: ``Framing``).

A warp maps input point p (normalised, 0..1) to output  o = c + S (p + U_t(p) - c),  c = (0.5, 0.5),
where U_t is the piecewise-linear mesh displacement and S the clip zoom.

``required_scale``: the smallest zoom z_t such that a centred, frame-shaped window of size 1/z_t stays
inside the warped image, evaluated on 64 samples per edge of the warped frame boundary
(Chebyshev distance to the centre): z_t = 1 / min_samples (2 max(|x - 0.5|, |y - 0.5|)).

``clamp_updates`` (Maximum Scale): on frames with z_t > Smax the whole correction is scaled by
alpha_t in [0, 1] (bisection, z(alpha U) <= Smax), then alpha is eroded (13 frames) and smoothed
(Gaussian sigma 3) so it cannot pop. Guarantees no undefined pixels in crop-and-auto-scale.

``choose_scale``: Framing modes
  * stabilize_only     S = 1, moving black borders;
  * crop               S = 1, everything outside the common window 1/max(z) masked;
  * crop_autoscale     S = min(max_t z_t * 1.002, Smax) (one constant zoom per clip, no breathing);
  * synthesize_edges   S = 1, borders filled from +-12 stabilised neighbours, then inpainting.
"""
from __future__ import annotations

import numpy as np
from scipy.ndimage import minimum_filter1d, gaussian_filter1d

from .common import log, ranges, vertex_grid


def boundary_samples(Un):
    T = Un.shape[0]
    Vn = vertex_grid(1.0, 1.0)
    out = Vn[None] + Un
    ring = np.concatenate([out[:, 0, :, :], out[:, :, -1, :], out[:, -1, ::-1, :], out[:, ::-1, 0, :]], 1)
    nxt = np.roll(ring, -1, axis=1)
    fr = np.linspace(0, 1, 4, endpoint=False)
    pts = ring[:, :, None, :] * (1 - fr[None, None, :, None]) + nxt[:, :, None, :] * fr[None, None, :, None]
    return pts.reshape(T, -1, 2)


def required_scale(Un):
    """Zoom per frame so that a centred, frame-shaped window stays inside the warped image (Chebyshev)."""
    if len(Un) == 0:
        return np.ones(0)
    pts = boundary_samples(Un)
    cheb = np.maximum(np.abs(pts[..., 0] - 0.5), np.abs(pts[..., 1] - 0.5)) * 2.0
    k = np.clip(cheb.min(1), 1e-3, 1.0)
    return 1.0 / k


def clamp_updates(Un, smax):
    """Hard guarantee: scale U toward 0 (the original framing) on frames that still need more than smax;
    the factor is eroded + smoothed over time so it cannot pop."""
    T = len(Un)
    alpha_need = np.ones(T)
    s = required_scale(Un)
    for t in np.nonzero(s > smax)[0]:
        lo, hi = 0.0, 1.0
        for _ in range(20):
            m = (lo + hi) / 2
            if required_scale(Un[t:t + 1] * m)[0] <= smax:
                lo = m
            else:
                hi = m
        alpha_need[t] = lo
    if (alpha_need < 1).any():
        a = minimum_filter1d(alpha_need, 13, mode="nearest")
        a = gaussian_filter1d(a, 3, mode="nearest")
        a = np.minimum(a, alpha_need)
        log(f"max-scale clamp: corrections reduced on {int((a < 0.999).sum())} frames "
            f"({ranges(np.nonzero(a < 0.999)[0])}), min factor {a.min():.2f}")
        Un = Un * a[:, None, None, None]
    return Un


def choose_scale(req, framing, max_scale):
    """(clip zoom S, crop window size crop_k) for a framing mode, from the per-frame required zoom."""
    zmax = float(min(req.max() * 1.002, max_scale)) if len(req) else 1.0
    S = zmax if framing == "crop_autoscale" else 1.0
    return S, 1.0 / zmax
