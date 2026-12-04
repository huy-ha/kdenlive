"""Stage 5 - warp solve on the mesh (native: ``MeshWarpSolver``).

Input: the similarity correction Usim_t(v) = S~_t(v) - S_t(v) and the local correction
E_t(v) = R~_t(v) - R_t(v) at the 17 x 17 vertices (display px).

ASAP rigidity (content-preserving / subspace-style regularisation, Liu et al. 2009 / 2011):
    E' = argmin_X  sum_v w_v |X_v - E_v|^2 + alpha sum_quads |(I - Pi_q) X_q|^2
where X_q stacks the 4 corner displacements of quad q (8-vector) and Pi_q projects onto the 4-dim space of
similarity displacements of that quad, so the second term penalises every non-similar deformation of a
cell. w_v = clip-level texture saliency (0.5..2), alpha = 5. The normal matrix (W + alpha L) is the same for
all frames: one sparse LU, every frame a right-hand side.

Distortion floor: per frame t, find beta_t in [0, 1] (bisection) such that
    U_t = Usim_t + E'_t - (1 - beta_t) N_t
keeps sigma_min / sigma_max of the Jacobian of the homography fitted to the whole vertex map >= 0.965 and
every quad's affine sigma ratio >= 0.90, where N_t is the anisotropic (stretch + skew) part of the best
affine fit of E'_t (the rolling-shutter shear correction). If removing all of N_t is not enough, E'_t is
scaled down too. beta is eroded and Gaussian-smoothed over time (no pops).

Rolling shutter = off removes N_t entirely (beta = 0): only translation-like local correction is kept.
"""
from __future__ import annotations

import cv2
import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu
from scipy.ndimage import minimum_filter1d, gaussian_filter1d

from .common import GX, GY, NVX, NVY, log, ranges, vertex_grid


def asap_operator(Wd, Hd):
    """Sparse L = sum_q G_q^T (I - Pi_q) G_q over the 16x16 quads (unknowns: x,y per vertex, display px)."""
    V = vertex_grid(Wd, Hd)
    rows, cols, vals = [], [], []
    nvar = NVY * NVX * 2
    for j in range(GY):
        for i in range(GX):
            ids = [(j, i), (j, i + 1), (j + 1, i + 1), (j + 1, i)]
            P = np.array([V[a, b] for a, b in ids])
            P = P - P.mean(0)
            B = np.zeros((8, 4))
            B[0::2, 0] = 1
            B[1::2, 1] = 1
            B[0::2, 2] = P[:, 0]
            B[1::2, 2] = P[:, 1]
            B[0::2, 3] = -P[:, 1]
            B[1::2, 3] = P[:, 0]
            Pi = B @ np.linalg.pinv(B)
            M = np.eye(8) - Pi
            M = M.T @ M
            idx = []
            for a, b in ids:
                k = (a * NVX + b) * 2
                idx += [k, k + 1]
            for r in range(8):
                for c in range(8):
                    rows.append(idx[r])
                    cols.append(idx[c])
                    vals.append(M[r, c])
    return sparse.csr_matrix((vals, (rows, cols)), shape=(nvar, nvar))


def asap_solve(E, weights, alpha, Wd, Hd):
    """E (T,NVY,NVX,2) display px -> rigidified E'. One factorisation, all frames as right-hand sides."""
    T = len(E)
    if T == 0 or alpha <= 0:
        return E.copy()
    L = asap_operator(Wd, Hd)
    w = np.repeat(weights.reshape(-1), 2)
    A = (sparse.diags(w) + alpha * L).tocsc()
    lu = splu(A)
    rhs = (E.reshape(T, -1) * w[None]).T
    sol = lu.solve(np.ascontiguousarray(rhs))
    return sol.T.reshape(E.shape)


def _sv_ratio(J):
    s = np.linalg.svd(J, compute_uv=False)
    return float(s[1] / s[0]) if s[0] > 0 else 0.0


def frame_distortion(Ud_t, V):
    """Ud_t (NVY,NVX,2) display px displacement. Returns (global sv ratio of the fitted homography's
    Jacobian at the centre, worst per-quad affine sv ratio)."""
    src = V.reshape(-1, 2)
    dst = src + Ud_t.reshape(-1, 2)
    Hm, _ = cv2.findHomography(src, dst, 0)
    cx, cy = V[NVY // 2, NVX // 2]
    if Hm is None:
        g = 1.0
    else:
        Hm = Hm / Hm[2, 2]
        w = Hm[2, 0] * cx + Hm[2, 1] * cy + 1
        u = Hm[0, 0] * cx + Hm[0, 1] * cy + Hm[0, 2]
        v = Hm[1, 0] * cx + Hm[1, 1] * cy + Hm[1, 2]
        J = np.array([[Hm[0, 0] * w - u * Hm[2, 0], Hm[0, 1] * w - u * Hm[2, 1]],
                      [Hm[1, 0] * w - v * Hm[2, 0], Hm[1, 1] * w - v * Hm[2, 1]]]) / w ** 2
        g = _sv_ratio(J)
    D = V + Ud_t
    dx = D[:-1, 1:] - D[:-1, :-1]
    dy = D[1:, :-1] - D[:-1, :-1]
    cw = V[0, 1, 0] - V[0, 0, 0]
    ch = V[1, 0, 1] - V[0, 0, 1]
    J = np.stack([dx / cw, dy / ch], -1)          # (GY,GX,2,2): columns d/dx, d/dy
    s = np.linalg.svd(J, compute_uv=False)
    q = float((s[..., 1] / np.maximum(s[..., 0], 1e-9)).min())
    return g, q


def nonsimilar_affine(E_t, V):
    """The anisotropic (non-similarity) linear part of a displacement field: fit E(v) = M (v - c) + t by least
    squares, keep N = M - sim(M) (stretch + skew: what the global distortion measures). Returns N (v - c)."""
    P = V.reshape(-1, 2)
    c = P.mean(0)
    X = np.c_[P - c, np.ones(len(P))]
    sol = np.linalg.lstsq(X, E_t.reshape(-1, 2), rcond=None)[0]     # (3,2): rows x, y, 1
    M = sol[:2].T                                                   # E = M @ (v - c) + t
    a, b = (M[0, 0] + M[1, 1]) / 2, (M[1, 0] - M[0, 1]) / 2
    N = M - np.array([[a, -b], [b, a]])
    return ((P - c) @ N.T).reshape(E_t.shape)


def distortion_floor(Usim, E, Wd, Hd, floor=0.95, quad_floor=0.90):
    """Per frame, remove part of the ANISOTROPIC AFFINE component of the local correction E (the part that
    stretches / skews the whole picture, e.g. a rolling-shutter shear correction) until the full map
    Usim + E - (1 - beta) N keeps the distortion floor (global >= 0.95, worst quad >= 0.90). The non-affine
    local part (wobble, parallax) is kept, and so is the similarity part. If removing all of N is not enough,
    the rest of E is scaled down too. beta is eroded and smoothed over time (no pops).
    Returns (beta_aff, beta_all, distortion before)."""
    T = len(E)
    V = vertex_grid(Wd, Hd)
    need_a = np.ones(T)
    need_e = np.ones(T)
    dist0 = np.ones(T)
    Ns = np.zeros_like(E)

    def ok(U):
        g, q = frame_distortion(U, V)
        return g >= floor and q >= quad_floor
    for t in range(T):
        g, q = frame_distortion(Usim[t] + E[t], V)
        dist0[t] = g
        if g >= floor and q >= quad_floor:
            continue
        N = nonsimilar_affine(E[t], V)
        Ns[t] = N
        if ok(Usim[t] + E[t] - N):
            lo, hi = 0.0, 1.0
            for _ in range(12):
                m = (lo + hi) / 2
                lo, hi = (m, hi) if ok(Usim[t] + E[t] - (1 - m) * N) else (lo, m)
            need_a[t] = lo
        else:
            need_a[t] = 0.0
            lo, hi = 0.0, 1.0
            for _ in range(12):
                m = (lo + hi) / 2
                lo, hi = (m, hi) if ok(Usim[t] + m * (E[t] - N)) else (lo, m)
            need_e[t] = lo

    def smooth(need):
        b = minimum_filter1d(need, 9, mode="nearest")
        b = gaussian_filter1d(b, 3, mode="nearest")
        return np.minimum(b, need)
    ba, be = smooth(need_a), smooth(need_e)
    # frames whose neighbours need a reduction get it too (smoothness of beta) -> need N there as well
    for t in np.nonzero((ba < 0.999) & ~Ns.any(axis=(1, 2, 3)))[0]:
        Ns[t] = nonsimilar_affine(E[t], V)
    if (ba < 0.999).any():
        log(f"distortion floor {floor}: anisotropic part of the local correction reduced on "
            f"{int((ba < 0.999).sum())} frames ({ranges(np.nonzero(ba < 0.999)[0])}), min factor {ba.min():.2f}; "
            f"whole local correction reduced on {int((be < 0.999).sum())} frames; worst before {dist0.min():.3f}")
    Eout = be[:, None, None, None] * (E - (1 - ba[:, None, None, None]) * Ns)
    return Eout, ba, be, dist0
