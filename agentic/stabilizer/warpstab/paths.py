"""Stage 3 - camera paths (native: ``PathModel``).

Chains the per-pair motion into cumulative per-vertex camera paths and splits them into a global
similarity path and a local residual.

Mathematics
-----------
Mesh vertices v_ij = (i W/16, j H/16), i, j = 0..16, in *display* pixels of the analysis proxy
(x de-squeezed by the anamorphic factor). For each frame pair t -> t+1 the model stage gives the
vertex motion m_t(v) = g_t(v) + w_t r_t(v) (global affine part g, MeshFlow residual r, mesh weight w_t).
The cumulative vertex profile (MeshFlow) is

    Q_t(v) = v + sum_{k<t} m_k(v),            Q_0(v) = v.

Per frame a least-squares similarity S_t is fitted (in normalised coordinates
X = (x - W/2)/H, Y = (y - H/2)/H) to the profiles of the *background model only*
(Q^g_t(v) = v + sum g_k(v)), so a subject dragging the local mesh does not move the camera path:

    S_t = argmin_S sum_v |S(v) - Q^g_t(v)|^2,   S(x) = [[1+a, -b], [b, 1+a]] x + (tx, ty),

with parameters s_t = (tx, ty, a, b). The residual (parallax, rolling shutter, lens) is

    R_t(v) = Q_t(v) - S_t(v).

The stabilising correction at vertex v is additive in profile space:
    U_t(v) = (S~_t(v) - S_t(v)) + (R~_t(v) - R_t(v)),
where ~ denotes the smoothed paths (smooth.py). Because everything stays additive, the jitter of the
profile cancels exactly (composing inverses of accumulated similarities does not).
"""
from __future__ import annotations

import numpy as np

def sim_mat(p):
    tx, ty, a, b = p
    return np.array([[1 + a, -b, tx], [b, 1 + a, ty], [0, 0, 1.0]])


def sim_params(M):
    M = M / M[2, 2]
    return np.array([M[0, 2], M[1, 2], M[0, 0] - 1, M[1, 0]])


def fit_similarity(src, dst):
    """Least-squares similarity src -> dst (N,2)."""
    n = len(src)
    A = np.zeros((2 * n, 4))
    A[0::2] = np.c_[np.ones(n), np.zeros(n), src[:, 0], -src[:, 1]]
    A[1::2] = np.c_[np.zeros(n), np.ones(n), src[:, 1], src[:, 0]]
    sol = np.linalg.lstsq(A, dst.reshape(-1), rcond=None)[0]
    tx, ty, a1, b = sol
    return np.array([[a1, -b, tx], [b, a1, ty], [0, 0, 1.0]])


def to_norm_pts(P, Wd, Hd):
    return np.stack([(P[..., 0] - Wd / 2) / Hd, (P[..., 1] - Hd / 2) / Hd], -1)


def from_norm_pts(N, Wd, Hd):
    return np.stack([N[..., 0] * Hd + Wd / 2, N[..., 1] * Hd + Hd / 2], -1)


def decompose(Q, Wd, Hd, Qfit=None):
    """Q[t] (NVY,NVX,2) display px: the MeshFlow vertex profiles (grid + accumulated vertex motion). Returns
    Ssim[t] (similarity fitted to grid -> Q[t], normalised coords), its params s[t] = (tx, ty, a, b) and the
    residual R[t] = Q[t] - Ssim[t](v) in display px. The similarity is fitted to Qfit (the profiles of the
    background-model motion only), so a subject that drags the local mesh does not move the camera path. Everything stays in MeshFlow's additive profile space:
    the correction at vertex v is S~_t(v) - S_t(v) + (R~_t(v) - R_t(v)), so the jitter of the profile
    cancels exactly (composing inverses of accumulated similarities does not, see CHANGELOG v1)."""
    T = len(Q)
    Qfit = Q if Qfit is None else Qfit
    Vn = to_norm_pts(Q[0], Wd, Hd).reshape(-1, 2)
    Ssim = np.zeros((T, 3, 3))
    R = np.zeros_like(Q)
    for t in range(T):
        qn = to_norm_pts(Q[t], Wd, Hd).reshape(-1, 2)
        S = fit_similarity(Vn, to_norm_pts(Qfit[t], Wd, Hd).reshape(-1, 2))
        Ssim[t] = S
        pred = (np.c_[Vn, np.ones(len(Vn))] @ S.T)[:, :2]
        R[t] = from_norm_pts(qn.reshape(Q[t].shape), Wd, Hd) - from_norm_pts(pred.reshape(Q[t].shape), Wd, Hd)
    s = np.array([sim_params(M) for M in Ssim])
    return Ssim, s, R


def gauss_smooth(x, sigma):
    """Gaussian along axis 0, odd-reflected (mirrored) ends: keeps the velocity at the clip ends."""
    if sigma <= 0 or len(x) < 3:
        return x.copy()
    n = len(x)
    r = min(int(3 * sigma) + 1, n - 1)
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    pre = 2 * x[0] - x[r:0:-1]
    post = 2 * x[-1] - x[-2:-r - 2:-1]
    xp = np.concatenate([pre, x, post])
    out = np.zeros_like(x)
    for i, kk in enumerate(k):
        out += kk * xp[i:i + n]
    return out
