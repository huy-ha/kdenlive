"""Stage 4 - trajectory smoothing (native: ``PathSmoother``).

Two smoothers, both zero-phase (no lag), both monotone in the Smoothness control.

1. Global camera path (similarity parameters s_t = (tx, ty, a, b)), ``qp_path``:

       min_p  sum_k pw_k [ sum_t w_t (p_tk - s_tk)^2 + lam2 |D2 p_k|^2 + lam1 |D1 p_k|^2 ] + 100 sum slack
       s.t.   for every frame t and every corner w of the output window shrunk by z_t:
              the pull-back w - S~_t(w) + S_t(w) lies inside the source frame (+ slack >= 0).

   D1, D2 are first / second temporal differences. With omega = 2 pi f_c / fps,
   lam2 = omega^-4 and lam1 = 0.02 omega^-2, the unconstrained solution is a zero-phase
   2nd-order low-pass with cut-off f_c = 2^(-Smoothness/50) Hz (1 Hz at 0, 0.5 Hz at 50, 0.25 Hz at 100);
   the D2 penalty passes constant-velocity pans without lag. The inclusion constraints are
   linear in p to first order (the error is quadratic in the correction, ~0.1 % of the frame; the
   framing stage does the exact check). w_t = 1/(1 + 2(1 - blur_t)): motion-blurred frames are smoothed
   through. The scale parameter a is not free: it is pinned to its unconstrained low-pass
   (``lowpass_scale``) so the constraints can never be met by zooming inside the warp (no zoom breathing).
   Solved with HiGHS (convex QP) inside an active-set loop that only adds the rows of violating frames.

   Zoom budget ("Crop Less <-> Smooth More", ``global_path``): z_t comes from a ladder of budgets
   1.02 ... Maximum Scale; the smallest budget whose 2-8 Hz corner jitter is within
   tol = (1 - v/100)^2 max(0.2, 0.2 J_raw) px of the jitter at Maximum Scale is chosen (bisection).

   Result = No Motion: f_c -> 0.02 Hz and lam1 = lam2, which drives the path to a constant (locked-off
   camera) wherever the crop constraints allow it.

2. Local residual R_t(v), ``smooth_residual``: per vertex, fixed 1 Hz cut-off whatever the Smoothness
   (removes 2-8 Hz rolling-shutter jello and parallax wobble, never "corrects" slow perspective change),
   with spatial coherence mu = 2 between 4-neighbour vertices:

       E = sum_t |X - R|^2 + lam2 |D2 X|^2 + lam1 |D1 X|^2 + mu sum_{i~j} |(X_i - R_i) - (X_j - R_j)|^2

   solved by block-Jacobi over vertices with an exact banded (pentadiagonal) temporal solve.
   Clip ends are mirrored (odd reflection) so they are not pinned to the raw path.

``l1_path`` (Grundmann et al. 2011 L1-optimal path, LP) is kept as an alternative (WS_PATH=l1); it is not
used by default.
"""
from __future__ import annotations

import math
import os

import numpy as np
from scipy import sparse
from scipy.linalg import solveh_banded
from scipy.optimize import linprog
from scipy.signal import butter, filtfilt

from .common import NVX, NVY, log

RESIDUAL_CUTOFF_HZ = float(os.environ.get("WS_RCUT", "1.0"))
PATH_SOLVER = os.environ.get("WS_PATH", "qp")
NO_MOTION_CUTOFF_HZ = 0.02


def residual_cutoff_hz():
    """The local (non-similarity) residual is only high-passed at a FIXED 1 Hz, whatever the Smoothness:
    it removes rolling-shutter jello and parallax wobble (2-8 Hz) but never 'corrects' slow perspective or
    parallax changes, which would only cost distortion and zoom. Smoothness acts on the camera path."""
    return RESIDUAL_CUTOFF_HZ


def path_cutoff_hz(s):
    """Smoothness 0..100 -> camera-path low-pass cut-off: 1 Hz at 0, 0.5 Hz at 50 (= the old prototype's 25),
    0.25 Hz at 100. Strictly monotone."""
    return 2.0 ** (-float(np.clip(s, 0, 100)) / 50.0)


def l1_params(s, fps):
    """Smoothness -> (proximity weight lambda, anchor low-pass sigma in frames). Both move monotonically:
    higher smoothness = weaker pull towards a wider low-pass of the raw path."""
    sf = float(np.clip(s, 0, 100)) / 100.0
    lam = float(os.environ.get("WS_LAM", "10")) * 10 ** (-1.2 * sf)
    sigma = fps * (0.15 + 0.85 * sf)       # 0.15 s at 0, 0.57 s at 50, 1.0 s at 100
    return lam, sigma


def lowpass_scale(a_raw, wt, lam2, lam1):
    """Unconstrained quadratic low-pass of the scale parameter. The scale of the correction is pinned to it
    in the constrained path solves, so the crop constraints can never be met by zooming the picture inside
    the warp (that would be zoom breathing); framing zoom is one constant for the clip."""
    n = len(a_raw)
    if n < 4:
        return a_raw.copy()
    D1 = sparse.diags([-np.ones(n - 1), np.ones(n - 1)], [0, 1], shape=(n - 1, n))
    D2 = sparse.diags([np.ones(n - 2), -2 * np.ones(n - 2), np.ones(n - 2)], [0, 1, 2], shape=(n - 2, n))
    M = (sparse.diags(wt) + lam2 * (D2.T @ D2) + lam1 * (D1.T @ D1)).tocsc()
    from scipy.sparse.linalg import spsolve
    return spsolve(M, wt * a_raw)


def _inclusion_rows(Ssim, aspect, zt, k=4):
    """Linearised crop-window inclusion constraints (see l1_path): rows (t, coef[4], rhs) with coef.p <= rhs."""
    hx, hy = aspect / 2, 0.5
    out = []
    for t in range(len(Ssim)):
        Sm = Ssim[t]
        for (wx, wy) in np.array([[-hx, -hy], [hx, -hy], [hx, hy], [-hx, hy]]) / zt[t]:
            sx = Sm[0, 0] * wx + Sm[0, 1] * wy + Sm[0, 2]
            sy = Sm[1, 0] * wx + Sm[1, 1] * wy + Sm[1, 2]
            # only the frame edge on the corner's own side can bind (8 rows per frame instead of 16)
            for coef, s0, lim, sgn in ((np.array([-1.0, 0.0, -wx, wy]), sx, hx, np.sign(wx)),
                                       (np.array([0.0, -1.0, -wy, -wx]), sy, hy, np.sign(wy))):
                out.append((t, sgn * coef, lim - sgn * s0))
    return out


def qp_path(s_raw, Ssim, aspect, zt, wt, s, fps, pw=(1.0, 1.0, 4.0, 4.0), no_motion=False):
    """Active-set wrapper around _qp_solve: start with the constraints of no frame, add the rows of every frame
    whose linearised inclusion is violated (plus +-6 neighbours) and re-solve, until nothing is violated
    (at most 8 rounds; the last round uses every row). Same optimum as the full QP, 5-20x faster."""
    n = len(s_raw)
    rows_all = _inclusion_rows(Ssim, aspect, zt)
    R_t = np.array([r[0] for r in rows_all])
    R_c = np.array([r[1] for r in rows_all])
    R_b = np.array([r[2] for r in rows_all])
    active = np.zeros(n, bool)
    info = None
    for it in range(8):
        sel = active[R_t] if it < 7 else np.ones(len(rows_all), bool)
        rows = [rows_all[i] for i in np.nonzero(sel)[0]]
        p, info = _qp_solve(s_raw, rows, wt, s, fps, pw, no_motion)
        if p is None:
            return None, None
        viol = (R_c * p[R_t]).sum(1) - R_b
        bad = np.unique(R_t[viol > 1e-7])
        bad = bad[~active[bad]]
        if len(bad) == 0:
            break
        for t in bad:
            active[max(0, t - 6):t + 7] = True
    info = dict(info, active_frames=int(active.sum()), rounds=it + 1)
    return p, info


def _qp_solve(s_raw, rows, wt, s, fps, pw=(1.0, 1.0, 4.0, 4.0), no_motion=False):
    """Quadratic camera-path smoothing with HARD (linear) crop-window constraints, solved by HiGHS QP:
        min sum_k pw_k [ sum_t w_t (p_tk - c_tk)^2 + lam2 |D2 p_k|^2 + lam1 |D1 p_k|^2 ] + penalty * sum slack
        s.t. linearised inclusion of the output window (shrunk by zt[t]) in the source frame (+ slack >= 0).
    The scale parameter is not a variable: it is the unconstrained low-pass (lowpass_scale), so the
    constraints cannot be met by zooming inside the warp. Without active constraints this is the zero-phase
    low-pass of the raw path with cut-off path_cutoff_hz(s) (the second-difference penalty passes
    constant-velocity moves without lag); where the crop budget would be exceeded the constraints bend the
    path just enough. Monotone in s, no outer re-weighting loop. The objective is divided by lam2 so that the
    slack penalty dominates at every smoothness."""
    import highspy
    n = len(s_raw)
    fc = NO_MOTION_CUTOFF_HZ if no_motion else path_cutoff_hz(s)
    om = 2 * math.pi * fc / fps
    lam2 = om ** -4
    lam1 = lam2 if no_motion else 0.02 * om ** -2
    a_fix = lowpass_scale(s_raw[:, 2], wt, lam2, lam1)
    free = [0, 1, 3]                       # tx, ty, b
    k = len(free)
    np_ = n * k
    m = len(rows)
    nv = np_ + m
    D1 = sparse.diags([-np.ones(n - 1), np.ones(n - 1)], [0, 1], shape=(n - 1, n))
    D2 = sparse.diags([np.ones(n - 2), -2 * np.ones(n - 2), np.ones(n - 2)], [0, 1, 2], shape=(n - 2, n))
    Hb = (sparse.diags(wt / lam2) + (D2.T @ D2) + (lam1 / lam2) * (D1.T @ D1)).tocsr()
    P = sparse.block_diag([2 * pw[j] * Hb for j in free]).tocsr()       # index jj*n + t
    perm = np.array([jj * n + t for t in range(n) for jj in range(k)])  # -> t*k + jj
    Pi = P[perm][:, perm]
    lin = np.zeros(nv)
    for jj, j in enumerate(free):
        lin[np.arange(n) * k + jj] = -2 * pw[j] * wt / lam2 * s_raw[:, j]
    lin[np_:] = 1e2
    Q = sparse.block_diag([Pi, sparse.csr_matrix((m, m))]).tocsc()
    Ql = sparse.tril(Q).tocsc()
    ii, jjs, vv, ub = [], [], [], []
    for r, (t, coef, rhs) in enumerate(rows):
        ii += [r] * (k + 1)
        jjs += list(t * k + np.arange(k)) + [np_ + r]
        vv += [coef[j] for j in free] + [-1.0]
        ub.append(rhs - coef[2] * a_fix[t])
    A = sparse.csc_matrix((vv, (ii, jjs)), shape=(m, nv))
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.setOptionValue("threads", 1)
    inf = highspy.kHighsInf
    lp = highspy.HighsLp()
    lp.num_col_ = nv
    lp.num_row_ = m
    lp.col_cost_ = lin
    lp.col_lower_ = np.r_[np.full(np_, -inf), np.zeros(m)]
    lp.col_upper_ = np.full(nv, inf)
    lp.row_lower_ = np.full(m, -inf)
    lp.row_upper_ = np.array(ub)
    lp.a_matrix_.format_ = highspy.MatrixFormat.kColwise
    lp.a_matrix_.start_ = A.indptr
    lp.a_matrix_.index_ = A.indices
    lp.a_matrix_.value_ = A.data
    hs = highspy.HighsHessian()
    hs.dim_ = nv
    hs.format_ = highspy.HessianFormat.kTriangular
    hs.start_ = Ql.indptr
    hs.index_ = Ql.indices
    hs.value_ = Ql.data
    model = highspy.HighsModel()
    model.lp_ = lp
    model.hessian_ = hs
    h.passModel(model)
    h.run()
    st = h.getModelStatus()
    if st != highspy.HighsModelStatus.kOptimal:
        log(f"QP path: HiGHS status {h.modelStatusToString(st)}")
        return None, None
    x = np.array(h.getSolution().col_value)
    viol = x[np_:]
    vt = np.zeros(n)
    for r, (t, _, _) in enumerate(rows):
        vt[t] = max(vt[t], viol[r])
    p = np.zeros((n, 4))
    p[:, free] = x[:np_].reshape(n, k)
    p[:, 2] = a_fix
    return p, dict(cutoff_hz=round(fc, 3), inclusion_violation_max=round(float(viol.max()) if m else 0.0, 6),
                   frames_violating=int((vt > 1e-6).sum()))


def _banded(T, lam2, lam1):
    ab = np.zeros((3, T))
    d0 = np.zeros(T)
    d1 = np.zeros(T - 1)
    d2 = np.zeros(max(T - 2, 0))
    coef = np.array([1.0, -2.0, 1.0])
    for r in range(T - 2):
        for a in range(3):
            d0[r + a] += lam2 * coef[a] ** 2
            for b in range(a + 1, 3):
                v = lam2 * coef[a] * coef[b]
                if b - a == 1:
                    d1[r + a] += v
                else:
                    d2[r + a] += v
    for r in range(T - 1):
        d0[r] += lam1
        d0[r + 1] += lam1
        d1[r] -= lam1
    ab[2] = d0
    ab[1, 1:] = d1
    if T > 2:
        ab[0, 2:] = d2
    return ab


def smooth_residual(R, fps, mu=2.0, iters=25, wdata=None):
    """Low-pass of the per-vertex residual profiles R (T,NVY,NVX,2):
    E = sum_t w_t|X-R|^2 + lam2|D2 X|^2 + lam1|D1 X|^2 + mu sum_{i~j}|(X_i-R_i)-(X_j-R_j)|^2,
    block-Jacobi over vertices with an exact banded temporal solve per block. Clip ends are mirrored (odd
    reflection, bundled-paths) so the ends are not pinned to the raw path."""
    T = R.shape[0]
    if T < 4:
        return R.copy()
    fc = residual_cutoff_hz()
    om = 2 * math.pi * fc / fps
    lam2 = om ** -4
    lam1 = 0.02 * om ** -2
    pad = int(min(T - 1, max(8, round(1.5 / fc * fps / 2))))
    Rp = np.concatenate([2 * R[0] - R[pad:0:-1], R, 2 * R[-1] - R[-2:-pad - 2:-1]], 0)
    Tp = len(Rp)
    w = np.ones(Tp) if wdata is None else np.concatenate([np.full(pad, wdata[0]), wdata, np.full(pad, wdata[-1])])
    Cf = Rp.reshape(Tp, -1, 2)
    N = Cf.shape[1]
    nb = np.full((N, 4), -1)
    deg = np.zeros(N, int)
    for j in range(NVY):
        for i in range(NVX):
            kk = j * NVX + i
            for dj, di in ((0, 1), (1, 0), (0, -1), (-1, 0)):
                jj, ii = j + dj, i + di
                if 0 <= jj < NVY and 0 <= ii < NVX:
                    nb[kk, deg[kk]] = jj * NVX + ii
                    deg[kk] += 1
    Qab = _banded(Tp, lam2, lam1)

    def qmul(X):
        Y = np.zeros_like(X)
        D2 = X[:-2] - 2 * X[1:-1] + X[2:]
        Y[:-2] += lam2 * D2
        Y[1:-1] -= 2 * lam2 * D2
        Y[2:] += lam2 * D2
        D1 = X[1:] - X[:-1]
        Y[:-1] -= lam1 * D1
        Y[1:] += lam1 * D1
        return Y

    QC = -qmul(Cf.reshape(Tp, -1)).reshape(Tp, N, 2)
    mats = {}
    for d in np.unique(deg):
        ab = Qab.copy()
        ab[2] += w + mu * d
        mats[d] = ab
    U = np.zeros_like(Cf)
    for _ in range(iters if mu > 0 else 1):
        Upad = np.concatenate([U, np.zeros((Tp, 1, 2))], 1)
        S = Upad[:, nb, :].sum(2)
        Rr = QC + mu * S
        Un = np.empty_like(U)
        for d, ab in mats.items():
            ks = np.nonzero(deg == d)[0]
            Un[:, ks, :] = solveh_banded(ab, Rr[:, ks, :].reshape(Tp, -1)).reshape(Tp, len(ks), 2)
        done = np.abs(Un - U).max() < 1e-3
        U = Un
        if done:
            break
    X = (Cf + U).reshape(Rp.shape)
    return X[pad:pad + T]


def l1_path(s_raw, Ssim, aspect, zt, lamt, anchor, weights=(10.0, 1.0, 100.0), pw=(1.0, 1.0, 4.0, 4.0)):
    """L1-optimal smoothed FORWARD similarity path (frame-0 grid -> stabilised frame), Grundmann et al. 2011:
    min sum_t w1|D1 p| + w2|D2 p| + w3|D3 p| + lam_t |p - anchor| (per parameter, L1)
    s.t. the output window (shrunk by zt[t]) pulled back through the frame-t warp x -> x + S~_t(x) - S_t(x)
    stays inside the source frame. To first order the pull-back of a window corner w is
    w - S~_t(w) + S_t(w), which is linear in p (the error is quadratic in the correction, ~0.1 % of the frame,
    covered by the final exact mesh check). Inclusion is enforced through slack with a 1e4 penalty, so extreme
    shake never makes the LP infeasible; the reported violation must be ~0."""
    c = s_raw
    n, k = len(c), 4
    nv_p = n * k
    blocks = [nv_p]
    D = []
    for order in (1, 2, 3):
        m = n - order
        if m <= 0:
            D.append(None)
            blocks.append(0)
            continue
        d = sparse.eye(n, format="csr")
        for _ in range(order):
            d = (d[1:] - d[:-1])
        D.append(sparse.kron(d, sparse.eye(k)).tocsr())
        blocks.append(m * k)
    blocks.append(nv_p)
    n_inc = n * 16
    blocks.append(n_inc)
    off = np.concatenate([[0], np.cumsum(blocks)])
    nv = off[-1]
    pwv = np.tile(pw, n)
    cost = np.zeros(nv)
    for i, w in enumerate(weights):
        if blocks[1 + i]:
            cost[off[1 + i]:off[2 + i]] = w * np.tile(pw, blocks[1 + i] // k)
    cost[off[4]:off[5]] = np.repeat(lamt, k) * pwv
    cost[off[5]:off[6]] = 1e4
    rows, rhs = [], []
    for i in range(3):
        if D[i] is None:
            continue
        m = blocks[1 + i]
        E = sparse.eye(m)

        def row(sgn):
            parts = [sgn * D[i]]
            for j in range(1, 6):
                parts.append(-E if j == 1 + i else sparse.csr_matrix((m, blocks[j])))
            return sparse.hstack(parts)
        rows += [row(1), row(-1)]
        rhs += [np.zeros(m), np.zeros(m)]
    cv = anchor.reshape(-1)
    Ip = sparse.eye(nv_p)
    zz = [sparse.csr_matrix((nv_p, blocks[j])) for j in range(6)]
    rows.append(sparse.hstack([Ip, zz[1], zz[2], zz[3], -Ip, zz[5]]))
    rhs.append(cv)
    rows.append(sparse.hstack([-Ip, zz[1], zz[2], zz[3], -Ip, zz[5]]))
    rhs.append(-cv)
    ii, jj, vv, bb = [], [], [], []
    r = 0
    hx, hy = aspect / 2, 0.5
    for t in range(n):
        Sm = Ssim[t]
        for (wx, wy) in np.array([[-hx, -hy], [hx, -hy], [hx, hy], [-hx, hy]]) / zt[t]:
            sx = Sm[0, 0] * wx + Sm[0, 1] * wy + Sm[0, 2]
            sy = Sm[1, 0] * wx + Sm[1, 1] * wy + Sm[1, 2]
            # pulled-back x = -tx - wx a + wy b + sx ;  y = -ty - wy a - wx b + sy
            for coef, s0, lim in ((np.array([-1.0, 0.0, -wx, wy]), sx, hx), (np.array([0.0, -1.0, -wy, -wx]), sy, hy)):
                for sgn in (1.0, -1.0):      # sgn*(coef.p + s0) <= lim  (+ slack)
                    ii += [r] * 5
                    jj += list(t * k + np.arange(4)) + [off[5] + r]
                    vv += list(sgn * coef) + [-1.0]
                    bb.append(lim - sgn * s0)
                    r += 1
    rows.append(sparse.csr_matrix((vv, (ii, jj)), shape=(n_inc, nv)))
    rhs.append(np.array(bb))
    A = sparse.vstack(rows).tocsc()
    b = np.concatenate(rhs)
    bounds = [(None, None)] * nv_p + [(0, None)] * (nv - nv_p)
    fc = 0.5
    om = 2 * math.pi * fc / 23.976
    a_fix = lowpass_scale(c[:, 2], np.ones(n), om ** -4, 0.02 * om ** -2)
    for t in range(n):
        bounds[t * k + 2] = (a_fix[t], a_fix[t])
    try:
        res = linprog(cost, A_ub=A, b_ub=b, bounds=bounds, method="highs")
    except Exception as e:  # noqa: BLE001
        log(f"L1 LP raised {e!r}")
        return None, None
    if res.status != 0 or res.x is None:
        log(f"L1 LP failed ({res.message})")
        return None, None
    x = res.x
    viol = x[off[5]:off[6]].reshape(n, 16).max(1)
    return x[:nv_p].reshape(n, k), dict(objective=round(float(res.fun), 4),
                                        inclusion_violation_max=float(viol.max()),
                                        frames_violating=int((viol > 1e-6).sum()))


def budget_cap(args):
    """Largest zoom the path may use: --max-scale (stabilize_only / synthesize_edges: same, borders show)."""
    return float(args.max_scale)


BUDGETS = (1.02, 1.04, 1.06, 1.08, 1.10, 1.12, 1.15, 1.18, 1.22, 1.26, 1.31, 1.37, 1.44, 1.5, 1.6)


def path_jitter_px(p, Hd, fps, aspect):
    """2-8 Hz RMS of the smoothed similarity path at the frame corners (analysis px)."""
    if len(p) < 16:
        return 0.0
    b, a = butter(2, [2.0 / (fps / 2), min(8.0 / (fps / 2), 0.95)], "band")
    pts = np.array([[-aspect / 2, -0.5], [aspect / 2, -0.5], [aspect / 2, 0.5], [-aspect / 2, 0.5], [0, 0]])
    xy = np.stack([pts[:, 0][None] * (1 + p[:, 2:3]) - pts[:, 1][None] * p[:, 3:4] + p[:, 0:1],
                   pts[:, 0][None] * p[:, 3:4] + pts[:, 1][None] * (1 + p[:, 2:3]) + p[:, 1:2]], -1)
    return float(np.sqrt((filtfilt(b, a, xy, axis=0) ** 2).sum(-1).mean()) * Hd)


def global_path(c, Ssim, aspect, e_n, lamt, anchor, wt, args, Hd, fps):
    """Crop-constrained L1 path with an automatic zoom budget ("Crop Less <-> Smooth More"):
    the smallest budget from a fixed ladder whose path keeps at most tol px more 2-8 Hz jitter than the path
    at the largest allowed budget. tol = 0.6 px (analysis px, 540 high) x (1 - crop_vs_smooth/100)^2:
    0.15 px at the default 50; 100 always takes the maximum. The local-correction border intrusion e_n is
    reserved inside each budget, so the final zoom stays close to the chosen budget."""
    cap = budget_cap(args)
    ladder = [b for b in BUDGETS if b < cap - 1e-6] + [cap]
    cache = {}

    def run(bud):
        if bud not in cache:
            zt = 1.0 / (1.0 / bud + 2.0 * e_n)
            if PATH_SOLVER == "l1":
                p, info = l1_path(c, Ssim, aspect, zt, lamt, anchor)
            else:
                p, info = qp_path(c, Ssim, aspect, zt, wt, args.smoothness, fps, no_motion=getattr(args, 'result', 'smooth') == 'no_motion')
            cache[bud] = (p, info, path_jitter_px(p, Hd, fps, aspect) if p is not None else np.inf)
        return cache[bud]
    p_hi, info_hi, j_hi = run(cap)
    if p_hi is None:
        return None, None, cap
    j_raw = path_jitter_px(c, Hd, fps, aspect)
    tol = (1.0 - float(np.clip(args.crop_vs_smooth, 0, 100)) / 100.0) ** 2 * max(0.2, 0.2 * j_raw)
    lo, hi = 0, len(ladder) - 1          # bisection on the (monotone) ladder
    if getattr(args, 'result', 'smooth') == 'no_motion':
        lo = hi                          # No Motion: lock-off needs the whole budget up to Maximum Scale
    while lo < hi:
        mid = (lo + hi) // 2
        if run(ladder[mid])[2] <= j_hi + tol:
            hi = mid
        else:
            lo = mid + 1
    p, info, j = run(ladder[lo])
    info = dict(info, path_jitter_px=round(j, 3), jitter_at_cap=round(j_hi, 3), tol=round(tol, 3),
                budgets_tried=sorted(round(k, 2) for k in cache))
    return p, info, ladder[lo]
