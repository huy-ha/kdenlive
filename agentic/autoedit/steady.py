#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Steadying set by the crop the artist allows (SESSION-2026-12-07-ASKS M).

Why here (agentic/autoedit) and not in agentic/stabilizer: this is the chat's FAST planning layer. It runs on the scrub
proxy with numpy only (the editor's colour-engine Python, no OpenCV), measures a global camera path (shift x / y and
roll) for a whole 17-minute take in well under a minute, and solves "the strongest smoothing whose crop stays inside X"
in milliseconds for any X. The reference warp stabiliser (agentic/stabilizer, mesh warp, rolling shutter) stays the
full-quality renderer; the transform track written here is what the exporter consumes (format below).

survey(src)              whole take on the proxy: shake per second by kind (fast tremor vs deliberate moves), shares of
                         steady / mild / shaky / heavy seconds, a verdict (good candidate / marginal / too shaky), the
                         crop each kind of passage needs, and the camera path + edge profiles cached for plan / marks.
plan(src, max_crop)      the strongest smoothing whose kept frame stays inside max_crop % (linear, per side together:
                         3 % = the kept frame is 97 % of the width and of the height), giving way locally where one
                         moment would break the budget (less correction for those seconds, eased in and out), never a
                         border, never more crop for the whole take; a floatiness guard; the transform track, the crop
                         actually used, the places it gave way, shake before / after, and the moments where the lost
                         margin holds something that matters.
trial(src, budgets)      before / after at full quality through the exporter itself (10-bit, the export's own warp): the
                         worst and a typical passage, the original next to the steadied picture at each budget, labelled
                         in the picture: the exporter's files, a side-by-side MP4 and a still per passage. Nothing is
                         rendered by plan.

Units. Analysis on frames ANALYSIS_W wide. Path: per frame (tx, ty, roll): the position of the picture content relative
to frame 0, tx as a part of the width, ty of the height, roll in radians (clockwise on screen, y down).

Shake classes per second (tremor = RMS of the path minus its 0.25 s smoothing, in % of the frame width, the same measure
family as checks.py's shake check): steady < 0.08 (checks.SHAKE_STEADY), mild < 0.25, shaky < 0.6, heavy >= 0.6.
Deliberate move: the 1 s smoothed path moving faster than 1 % of the width per second.
Verdict: already steady (leave it) if at least 85 % of the seconds are steady and at most 15 % shaky or heavy; too
shaky if heavy > 25 % or shaky + heavy > 50 %; good candidate if heavy <= 5 % and shaky + heavy <= 20 %; otherwise
marginal. plan() adds what the crop buys at the asked budget: gain (share of tremor removed) and budgetVerdict
(worth it >= 30 %, a small gain >= 12 %, no measurable gain).

TRANSFORM TRACK (".kdsteady.json", version 1) - the exporter's input:
  {"format": "kdenlive-steady-track", "version": 1,
   "source": {"path", "size", "mtime", "frames", "fps", "width", "height"},   the original, frame n = original frame n
   "maxCrop": X, "cropUsed": U, "sigma": frames, "fields": ["cx", "cy", "angle", "k"],
   "frames": [[cx, cy, angle, k], ...]   one per original frame, in order}
  For output pixel (u, v) in [0, 1]^2 (same frame size and aspect as the source) the source pixel is
      (cx * W, cy * H) + R(angle) . ((u - 0.5) * k * W, (v - 0.5) * k * H),   R(a) = [[cos a, -sin a], [sin a, cos a]]
  i.e. the kept rectangle has its centre at (cx, cy) (parts of the source size), is rotated by angle (radians, clockwise
  on screen, y down), and is k (= 1 - cropUsed / 100) of the source width and height. It lies inside the source for
  every frame (no border). Scaling it to the output is the exporter's single resample.

CLI:  steady.py survey SRC [--cache DIR]
      steady.py plan SRC --max-crop X [--cache DIR] [--track OUT.kdsteady.json]
      steady.py trial SRC --out DIR [--budgets 1,2,4,6] [--cache DIR]
      steady.py selftest
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scrubproxy  # noqa: E402


def _userhome(p):
    """[testhome] ~ under a test instance's own home (CFFIXED_USER_HOME, agentic/run-dev.sh), else the user's: a test
    never writes the real stores (only Apple's frameworks honour CFFIXED_USER_HOME by themselves)"""
    h = os.environ.get('CFFIXED_USER_HOME')
    return os.path.join(h, p[2:]) if h and p.startswith('~/') else os.path.expanduser(p)

ANALYSIS_W = 256
VERSION = 2                                  # 2: the survey also fits the rolling-shutter read-out ([steadyrender])
STEADY, MILD, SHAKY = 0.08, 0.25, 0.6        # tremor RMS % of width per second: class edges
MOVE_PCT_S = 1.0                             # deliberate move: smoothed path speed above this (% width / s)
SIGMAS_S = (0.04, 0.08, 0.12, 0.17, 0.25, 0.33, 0.5, 0.67, 0.83, 1.0, 1.33)   # smoothing ladder (Gaussian sigma, s)
GIVE_WAY_SHARE = 0.2                         # at most this share of frames may give way at the chosen level
PROFILE_STEP = 2                             # edge / skin profiles every N frames


def default_cache():
    return os.path.join(_userhome('~/Library/Caches/kdenlive'), 'agentic', 'steady')


def _key(src):
    s = os.stat(src)
    return hashlib.sha1(('%s|%d|%d|steady%d' % (os.path.abspath(src), s.st_size, int(s.st_mtime), VERSION)).encode()).hexdigest()[:20]


# ---------------------------------------------------------------------------------------------------------------------
# reading frames

def _frames(path, w, h, start=None, dur=None, hw=True):
    """Yields RGB uint8 frames (h, w, 3) of PATH, every frame, in order."""
    cmd = [scrubproxy.FFMPEG, '-nostdin', '-hide_banner', '-loglevel', 'error']
    if hw:
        cmd += ['-hwaccel', 'videotoolbox']
    if start is not None:
        cmd += ['-ss', '%.3f' % start]
    cmd += ['-i', path]
    if dur is not None:
        cmd += ['-t', '%.3f' % dur]
    cmd += ['-map', '0:v:0', '-vf', 'scale=%d:%d:flags=area' % (w, h), '-fps_mode', 'passthrough', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-']
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=w * h * 3 * 32)
    n = w * h * 3
    try:
        while True:
            b = p.stdout.read(n)
            if len(b) < n:
                break
            yield np.frombuffer(b, np.uint8).reshape(h, w, 3)
    finally:
        p.stdout.close()
        p.wait()


def _source_for_analysis(src, proxy_cache=None, make_proxy=True):
    """The scrub proxy if one exists (or can be made), else the original. PROXY_CACHE: scrubproxy's cache
    (KDL_SCRUB_CACHE, else scrubproxy.default_cache())."""
    d = proxy_cache or os.environ.get('KDL_SCRUB_CACHE') or scrubproxy.default_cache()
    try:
        j = scrubproxy.info(src, d)
        if j is None and make_proxy:
            j = scrubproxy.ensure(src, d)
        if j:
            return os.path.join(d, j['file']), j
    except Exception as e:  # a proxy that cannot be made: read the original
        print('steady: proxy not available (%s); reading the original' % e, file=sys.stderr)
    return src, None


# ---------------------------------------------------------------------------------------------------------------------
# motion: phase correlation, whole frame + 2 x 2 blocks (shift and roll)

def _hann(h, w):
    return (np.hanning(h)[:, None] * np.hanning(w)[None, :]).astype(np.float32)


def _peaks(a, b):
    """Shift of b relative to a for stacks (n, h, w) by phase correlation; returns (dx, dy, strength)."""
    A = np.fft.rfft2(a)
    B = np.fft.rfft2(b)
    R = B * np.conj(A)
    R /= np.maximum(np.abs(R), 1e-9)
    r = np.fft.irfft2(R, s=a.shape[-2:])
    n, h, w = r.shape
    flat = r.reshape(n, -1)
    i = np.argmax(flat, axis=1)
    py, px = i // w, i % w
    idx = np.arange(n)

    def sub(c, cm, cp):
        # phase correlation peaks are sinc-shaped: the closed form of Foroosh et al. (2002), d = n / (n + c) towards the
        # larger neighbour n, is unbiased where a parabola pulls small shifts towards whole pixels
        n = np.maximum(cm, cp)
        s = np.where(cp >= cm, 1.0, -1.0)
        return np.where((n > 0) & (c > 0), s * n / np.maximum(n + c, 1e-9), 0.0)
    c = r[idx, py, px]
    ox = sub(c, r[idx, py, (px - 1) % w], r[idx, py, (px + 1) % w])
    oy = sub(c, r[idx, (py - 1) % h, px], r[idx, (py + 1) % h, px])
    dx = np.where(px > w // 2, px - w, px) + ox
    dy = np.where(py > h // 2, py - h, py) + oy
    return dx, dy, c


def _skin(rgb):
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    sat = (mx - mn) / np.maximum(mx, 1e-4)
    hue = (g - b) / np.maximum(mx - mn, 1e-4) * 60.0
    return (r >= g) & (g >= b) & (hue > 8) & (hue < 45) & (sat > 0.08) & (sat < 0.6) & (mx > 0.2) & (mx < 0.97)


def _batches(path, w, h, batch, hw=True):
    """Yields uint8 RGB batches (n, h, w, 3) of every frame of PATH."""
    cmd = [scrubproxy.FFMPEG, '-nostdin', '-hide_banner', '-loglevel', 'error']
    if hw:
        cmd += ['-hwaccel', 'videotoolbox']
    cmd += ['-i', path, '-map', '0:v:0', '-vf', 'scale=%d:%d:flags=area' % (w, h), '-fps_mode', 'passthrough',
            '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-']
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=w * h * 3 * batch)
    n = w * h * 3
    try:
        while True:
            b = p.stdout.read(n * batch)
            k = len(b) // n
            if k == 0:
                break
            yield np.frombuffer(b[:k * n], np.uint8).reshape(k, h, w, 3)
            if k < batch:
                break
    finally:
        p.stdout.close()
        p.wait()


def _measure_batch(frames, prev, win, bwin, w, h, start):
    """Motion of every frame of FRAMES against its predecessor (PREV = the frame before the batch, or None) and the
    edge / skin profiles of the frames whose index (START + i) is a multiple of PROFILE_STEP."""
    bh, bw = h // 2, w // 2
    lum = np.array([0.2126, 0.7152, 0.0722], np.float32) / 255.0
    g = np.einsum('nhwc,c->nhw', frames, lum, dtype=np.float32)
    if prev is not None:
        g = np.concatenate([np.einsum('hwc,c->hw', prev, lum, dtype=np.float32)[None], g])
    out = np.zeros((0, 5))
    if len(g) >= 2:
        gm = g - g.mean(axis=(1, 2), keepdims=True)
        a, b = gm[:-1], gm[1:]
        dx, dy, s = _peaks(a * win, b * win)
        blocks = []
        for (y0, x0) in ((0, 0), (0, bw), (bh, 0), (bh, bw)):
            blocks.append(_peaks(a[:, y0:y0 + bh, x0:x0 + bw] * bwin, b[:, y0:y0 + bh, x0:x0 + bw] * bwin))
        (dtl, ytl, _), (dtr, ytr, _), (dbl, ybl, _), (dbr, ybr, _) = blocks
        # roll (clockwise, y down): the right side moves down, the bottom moves left
        r1 = ((ytr + ybr) - (ytl + ybl)) / 2.0 / (w / 2.0)
        r2 = -((dbl + dbr) - (dtl + dtr)) / 2.0 / (h / 2.0)
        roll = np.where(np.abs(r1 - r2) > 0.02, 0.0, 0.5 * (r1 + r2))
        # the camera's shift: the median of the whole frame and the four blocks (a moving subject in one block, or a
        # periodic pattern that fools one estimate, does not move the camera)
        mx = np.median(np.stack([dx, dtl, dtr, dbl, dbr]), axis=0)
        my = np.median(np.stack([dy, ytl, ytr, ybl, ybr]), axis=0)
        bad = s < 0.04
        # [steadyrender] rolling shutter: the bottom half's horizontal shift minus the top half's, without the part a
        # roll explains (r1, from the vertical shifts of the left / right halves): part of the width
        skew = ((dbl + dbr) - (dtl + dtr)) / 2.0 + r1 * (h / 2.0)
        # the same four blocks' mean sideways shift: the read-out is fitted against the speed measured by the blocks
        # that measure the lean, so what the windowed blocks under-read is under-read in both and cancels in the ratio
        # (README 32.5: 0.58 -> 0.60 at full size; a flat top half still under-reads the lean)
        bmx = (dtl + dtr + dbl + dbr) / 4.0
        out = np.stack([np.where(bad, 0, mx / w), np.where(bad, 0, my / h), np.where(bad, 0, roll), np.where(bad, 0, skew / w),
                        np.where(bad, 0, bmx / w)], axis=1)
    sel = [i for i in range(len(frames)) if (start + i) % PROFILE_STEP == 0]
    gp = g[-len(frames):][sel]
    e = np.abs(np.diff(gp, axis=2, append=gp[:, :, -1:])) + np.abs(np.diff(gp, axis=1, append=gp[:, -1:, :]))
    sk = _skin(frames[sel].astype(np.float32) / 255.0)
    prof = (e.sum(1), e.sum(2), sk.sum(1), sk.sum(2))
    return out, prof


def measure(path, fps, w=ANALYSIS_W, h=None, hw=True, batch=96, workers=4):
    """Camera path and edge / skin profiles of every frame of PATH (batches measured on WORKERS threads: numpy's FFT
    releases the interpreter lock)."""
    from concurrent.futures import ThreadPoolExecutor
    if h is None:
        h = 144
    win = _hann(h, w)
    bwin = _hann(h // 2, w // 2)
    futs = []
    prev = None
    start = 0
    with ThreadPoolExecutor(workers) as ex:
        for fr in _batches(path, w, h, batch, hw):
            futs.append(ex.submit(_measure_batch, fr, prev, win, bwin, w, h, start))
            prev = fr[-1].copy()
            start += len(fr)
        res = [f.result() for f in futs]
    mot = np.concatenate([r[0] for r in res]) if res else np.zeros((0, 5))
    path_ = np.concatenate([np.zeros((1, 3)), np.cumsum(mot[:, :3], axis=0)])
    prof_skew = np.concatenate([[0.0], mot[:, 3]]) if len(mot) else np.zeros(1)
    prof_bx = np.concatenate([[0.0], np.cumsum(mot[:, 4])]) if len(mot) else np.zeros(1)
    cat = lambda i, c: np.concatenate([r[1][i] for r in res]).astype(np.float16) if res else np.zeros((0, c), np.float16)
    prof = {'cols': cat(0, w), 'rows': cat(1, h), 'skinCols': cat(2, w), 'skinRows': cat(3, h), 'skew': prof_skew, 'blockX': prof_bx}
    return path_.astype(np.float64), prof, (w, h)


# ---------------------------------------------------------------------------------------------------------------------
# smoothing and the crop solve

def gauss(x, sigma):
    """Zero-phase Gaussian smoothing along axis 0 with reflected ends; sigma in frames."""
    if sigma <= 0.3:
        return x.copy()
    r = int(3 * sigma + 1)
    t = np.arange(-r, r + 1)
    k = np.exp(-0.5 * (t / sigma) ** 2)
    k /= k.sum()
    pad = np.pad(x, ((r, r),) + ((0, 0),) * (x.ndim - 1), mode='reflect' if len(x) > r else 'edge')
    if x.ndim == 1:
        return np.convolve(pad, k, mode='valid')
    return np.stack([np.convolve(pad[:, i], k, mode='valid') for i in range(x.shape[1])], axis=1)


def bounds(D, k, aspect):
    """How far the correction D = (dx, dy, da) may move the kept frame of size k before it leaves the source.
    Returns the excess per axis (>0 = a border would show)."""
    c, s = np.abs(np.cos(D[:, 2])), np.abs(np.sin(D[:, 2]))
    hx = 0.5 * k * c + 0.5 * k * s / aspect          # half extent of the rotated kept frame, part of the width
    hy = 0.5 * k * c + 0.5 * k * s * aspect          # part of the height
    ex = np.abs(D[:, 0]) - (0.5 - hx)
    ey = np.abs(D[:, 1]) - (0.5 - hy)
    return ex, ey


def crop_needed(D, aspect):
    """Smallest crop (%) per frame that contains correction D without a border (bisection free, closed form on axes)."""
    c, s = np.abs(np.cos(D[:, 2])), np.abs(np.sin(D[:, 2]))
    kx = (0.5 - np.abs(D[:, 0])) / np.maximum(0.5 * c + 0.5 * s / aspect, 1e-9)
    ky = (0.5 - np.abs(D[:, 1])) / np.maximum(0.5 * c + 0.5 * s * aspect, 1e-9)
    k = np.minimum(np.minimum(kx, ky), 1.0)
    return (1.0 - k) * 100.0


# [steadyrender] rolling shutter. A CMOS sensor reads its rows one after the other: when the camera moves sideways
# during the read-out, row y sees the scene a little later, so the picture leans (shear). With the read-out time T (part
# of a frame) and the picture's sideways speed v (part of the width per frame), row y is shifted by v T (y / H - 0.5);
# from one frame to the next the bottom half moves T / 2 (v(t) - v(t-1)) more than the top half (v: velocity()). readout() fits T to
# exactly that (least squares over the take), and uses it only when the fit is clear (correlation >= RS_MIN_R, enough
# sideways acceleration, 0.05 < T < 1.2): otherwise no correction (a wrong T adds lean instead of removing it).
RS_MIN_R = 0.5
RS_MIN_ACC = 2e-6      # mean squared acceleration (part of the width per frame^2) needed to fit T at all, AT RS_REF_FPS:
RS_REF_FPS = 24000 / 1001.0   # the same sideways movement has fps^4 times less squared acceleration per frame^2 at a
                              # higher rate (59.94p: 39x less), so the threshold is scaled by (RS_REF_FPS / fps)^4; unscaled,
                              # no 59.94p take ever reached it ("not enough sideways movement", 47 of 47 takes, hand-held
                              # walks included: item 20)


def velocity(x):
    """Per-frame speed of a path (its derivative at each frame), spectrally (exact for band-limited motion: a finite
    difference is half a frame late and under-reads fast tremor); the linear trend is removed first and mirrored ends
    avoid wrap-around."""
    x = np.asarray(x, np.float64)
    n = len(x)
    if n < 3:
        return np.zeros(n)
    t = np.arange(n)
    lin = np.polyfit(t, x, 1)
    r = x - np.polyval(lin, t)
    r = np.concatenate([r, r[::-1]])
    N = len(r)
    w = 2 * np.pi * np.fft.rfftfreq(N)
    return np.fft.irfft(1j * w * np.fft.rfft(r), N)[:n] + lin[0]


def readout(P, skew, block_x=None, fps=RS_REF_FPS):
    """The read-out time T (part of a frame) from the lean (SKEW) against the sideways acceleration: of BLOCK_X (the
    path of the four blocks that measure the lean, the same under-reading in both) when given, else of the camera path."""
    skew = np.asarray(skew, np.float64)
    x = np.asarray(block_x if block_x is not None and len(block_x) >= len(P) else P[:, 0], np.float64)
    n = min(len(P), len(skew), len(x))
    if n < 12:
        return {'readout': 0.0, 'r': 0.0, 'used': False, 'why': 'too short'}
    v = velocity(x[:n])
    a = np.diff(v, prepend=v[0])[3:n - 3]
    q = skew[3:n - 3]
    m = np.isfinite(q) & np.isfinite(a)
    a, q = a[m], q[m]
    sa = float(np.mean(a * a)) if len(a) else 0.0
    if sa < RS_MIN_ACC * (RS_REF_FPS / float(fps or RS_REF_FPS)) ** 4:
        return {'readout': 0.0, 'r': 0.0, 'used': False, 'why': 'not enough sideways movement to measure it'}
    T = float(2.0 * np.sum(q * a) / np.sum(a * a))
    r = float(np.corrcoef(q, a)[0, 1]) if np.std(q) > 0 else 0.0
    used = bool(r >= RS_MIN_R and 0.05 < T < 1.2)
    return {'readout': round(T, 4), 'r': round(r, 3), 'used': used,
            'why': 'measured' if used else 'no clear rolling-shutter lean (fit r %.2f, read-out %.2f frame)' % (r, T)}


def eased_crop(need, fps, max_crop):
    """Eased zoom: per frame crop that follows what the correction needs, slowly (the envelope of the need over 1.5 s
    each side, smoothed by 0.5 s), never less than this frame needs and never more than max_crop: calm passages keep more
    of the frame, the budget is the same."""
    need = np.asarray(need, np.float64)
    n = len(need)
    if n == 0:
        return need
    r = max(1, int(round(1.5 * fps)))
    pad = np.pad(need, r, mode='edge')
    from numpy.lib.stride_tricks import sliding_window_view
    env = sliding_window_view(pad, 2 * r + 1).max(axis=1)
    sm = gauss(env, 0.5 * fps)
    return np.clip(np.maximum(sm, need), 0.0, max_crop)


def _fit_rs(fr, aspect):
    """Shrink each frame's rolling-shutter shear until the kept frame lies inside the source (corners, as the
    exporter maps them)."""
    W, H = aspect, 1.0

    def excess(f):
        worst = np.full(len(f), -np.inf)
        for u in (0.0, 1.0):
            for v in (0.0, 1.0):
                dx, dy = (u - 0.5) * f[:, 3] * W, (v - 0.5) * f[:, 3] * H
                c, s = np.cos(f[:, 2]), np.sin(f[:, 2])
                sx = f[:, 0] * W + c * dx - s * dy
                sy = f[:, 1] * H + s * dx + c * dy
                sx = sx + f[:, 4] * (sy / H - 0.5) * W
                worst = np.maximum(worst, np.max(np.stack([-sx, sx - W, -sy, sy - H]), axis=0))
        return worst
    lo = np.zeros(len(fr))
    hi = np.ones(len(fr))
    base = fr[:, 4].copy()
    ok = excess(fr) <= 0
    for _ in range(24):
        mid = np.where(ok, 1.0, (lo + hi) / 2)
        g = fr.copy()
        g[:, 4] = base * mid
        e = excess(g) <= 0
        lo = np.where(e, mid, lo)
        hi = np.where(e, hi, mid)
    fr[:, 4] = np.where(ok, base, base * lo)
    return fr


class Planner:
    """The camera path, smoothed once at every level of the ladder; solve(X) is cheap for any X."""

    def __init__(self, path, fps, aspect, motion_share=0.0):
        self.P = np.asarray(path, np.float64)
        self.fps = float(fps)
        self.aspect = float(aspect)
        self.n = len(self.P)
        self.sigmas = [s * self.fps for s in SIGMAS_S]
        self.S = [gauss(self.P, s) for s in self.sigmas]
        self.trend = gauss(self.P, self.fps * 1.0)
        # floatiness guard: smoothing never longer than 1 s, 0.5 s when deliberate moves are frequent (> 30 % of the
        # take); and never smoothing that drifts more than 1.5 % of the width away from the 1 s trend (a slow pan swims)
        self.motion_share = motion_share
        cap_s = 0.5 if motion_share > 0.3 else 1.0
        ok = []
        for s, S in zip(SIGMAS_S, self.S):
            drift = np.max(np.abs(S[:, 0] - self.trend[:, 0])) if self.n else 0
            if s <= cap_s + 1e-9 and (drift <= 0.015 or s <= 0.17):
                ok.append(True)
            else:
                ok.append(False)
        self.allowed = ok
        self.need = [crop_needed(S - self.P, aspect) for S in self.S]

    def solve(self, max_crop):
        X = max(0.0, float(max_crop))
        k = 1.0 - X / 100.0
        if X <= 0.0 or self.n < 3:
            D = np.zeros_like(self.P)
            return self._result(X, 0, D, np.zeros(self.n, bool))
        # the strongest allowed level at which at most GIVE_WAY_SHARE of the frames break the budget
        best = 0
        for i in range(len(self.sigmas)):
            if not self.allowed[i]:
                continue
            if np.mean(self.need[i] > X) <= GIVE_WAY_SHARE:
                best = i
        D0 = self.S[best] - self.P
        D = D0.copy()
        # give way where the budget breaks: remove the excess with an eased (smoothed) correction, repeat
        ease = max(1.0, self.fps * 0.25)
        for _ in range(40):
            ex, ey = bounds(D, k, self.aspect)
            if ex.max(initial=-1) <= 1e-6 and ey.max(initial=-1) <= 1e-6:
                break
            E = np.zeros_like(D)
            E[:, 0] = np.sign(D[:, 0]) * np.maximum(ex, 0)
            E[:, 1] = np.sign(D[:, 1]) * np.maximum(ey, 0)
            # the roll correction gives way in proportion where the shift alone cannot
            over = np.maximum(ex, 0) + np.maximum(ey, 0)
            E[:, 2] = np.where(over > 0, D[:, 2] * np.minimum(1.0, over * 20.0), 0)
            Es = gauss(E, ease) * 1.6
            Es = np.where(np.abs(Es) > np.abs(E), Es, E)  # at least the excess itself
            D = D - Es
            # never over-correct past zero (giving way means less correction, not opposite correction)
            D = np.where(np.sign(D) != np.sign(D0), 0, D)
        # guarantee: no border, whatever is left
        ex, ey = bounds(D, k, self.aspect)
        if ex.max(initial=-1) > 0 or ey.max(initial=-1) > 0:
            c, s = np.abs(np.cos(D[:, 2])), np.abs(np.sin(D[:, 2]))
            lx = np.maximum(0.5 - (0.5 * k * c + 0.5 * k * s / self.aspect), 0)
            ly = np.maximum(0.5 - (0.5 * k * c + 0.5 * k * s * self.aspect), 0)
            D[:, 0] = np.clip(D[:, 0], -lx, lx)
            D[:, 1] = np.clip(D[:, 1], -ly, ly)
        gave = np.linalg.norm((D - D0)[:, :2], axis=1) > 0.0005
        return self._result(X, best, D, gave)

    def _result(self, X, level, D, gave):
        used = float(np.max(crop_needed(D, self.aspect))) if self.n else 0.0
        out = self.P + D
        jb = jitter_pct(self.P, self.fps, self.aspect)
        ja = jitter_pct(out, self.fps, self.aspect)
        ranges = []
        i = 0
        while i < self.n:
            if gave[i]:
                j = i
                while j + 1 < self.n and gave[j + 1]:
                    j += 1
                ranges.append([round(i / self.fps, 2), round((j + 1) / self.fps, 2)])
                i = j + 1
            else:
                i += 1
        return {'maxCrop': X, 'cropUsed': round(min(used, X), 3), 'level': level,
                'sigmaS': SIGMAS_S[level] if X > 0 else 0.0, 'D': D, 'gaveWay': ranges,
                'gaveWayShare': round(float(np.mean(gave)), 4) if self.n else 0.0,
                'shakeBefore': round(jb, 4), 'shakeAfter': round(ja, 4)}

    def track(self, res, zoom='fixed', rs=0.0):
        """Per frame [cx, cy, angle, k] (see the module docstring); with rs (the read-out time, part of a frame) a fifth
        column, the rolling-shutter shear. zoom 'fixed': k = 1 - maxCrop / 100 throughout; 'eased': k follows what the
        correction needs, slowly (eased_crop), within the same maxCrop."""
        D = res['D']
        if zoom == 'eased' and res['maxCrop'] > 0:
            k = 1.0 - eased_crop(crop_needed(D, self.aspect), self.fps, res['maxCrop']) / 100.0
        else:
            k = np.full(len(D), 1.0 - res['maxCrop'] / 100.0)
        tr = np.stack([0.5 - D[:, 0], 0.5 - D[:, 1], -D[:, 2], k], axis=1)
        if rs and res['maxCrop'] > 0:
            v = velocity(self.P[:, 0])
            tr = _fit_rs(np.concatenate([tr, (rs * v)[:, None]], axis=1), self.aspect)
        return tr


def jitter_pct(P, fps, aspect):
    """Tremor RMS in % of the width: the path minus its 0.25 s smoothing (x, and y in width units)."""
    if len(P) < 3:
        return 0.0
    hp = P - gauss(P, fps * 0.25)
    return float(np.sqrt(np.mean(hp[:, 0] ** 2 + (hp[:, 1] / aspect) ** 2)) * 100.0)


# ---------------------------------------------------------------------------------------------------------------------
# survey

def _per_second(P, fps, aspect):
    hp = P - gauss(P, fps * 0.25)
    tr = gauss(P, fps * 1.0)
    v = np.gradient(tr[:, 0]) * fps * 100.0, np.gradient(tr[:, 1]) * fps * 100.0 / aspect
    speed = np.hypot(*v)
    secs = int(np.ceil(len(P) / fps))
    out = []
    for s in range(secs):
        a, b = int(round(s * fps)), min(len(P), int(round((s + 1) * fps)))
        if b <= a:
            break
        seg = hp[a:b]
        trem = float(np.sqrt(np.mean(seg[:, 0] ** 2 + (seg[:, 1] / aspect) ** 2)) * 100.0)
        roll = float(np.sqrt(np.mean(seg[:, 2] ** 2)) * 180 / np.pi)
        mv = float(np.mean(speed[a:b]))
        cls = 'steady' if trem < STEADY else 'mild' if trem < MILD else 'shaky' if trem < SHAKY else 'heavy'
        out.append({'t': s, 'tremor': round(trem, 4), 'rollDeg': round(roll, 4), 'move': round(mv, 3),
                    'deliberate': mv > MOVE_PCT_S, 'class': cls})
    return out


LEAVE_STEADY_SHARE = 0.85   # 'already steady': at least this share of seconds steady ...
LEAVE_ROUGH_MAX = 0.15      # ... at most this share shaky or heavy (a bump or two is not worth a crop for the whole take)


def verdict_of(share, secs=None):
    """The survey's verdict: 'already steady' (leave it: no crop is worth it; C0089, C0090, C0080: locked off, 87-94 %
    steady seconds), else good candidate / marginal / too shaky as before. What a crop will gain is plan()'s 'gain'."""
    heavy, rough = share['heavy'], share['shaky'] + share['heavy']
    if share['steady'] >= LEAVE_STEADY_SHARE and rough <= LEAVE_ROUGH_MAX:
        return 'already steady'
    if secs:
        med = float(np.median([x['tremor'] for x in secs]))
        if med < STEADY and rough <= LEAVE_ROUGH_MAX:
            return 'already steady'
    return 'too shaky' if heavy > 0.25 or rough > 0.5 else 'good candidate' if heavy <= 0.05 and rough <= 0.2 else 'marginal'


GAIN_WORTH, GAIN_SMALL = 0.3, 0.12   # plan: tremor falls by at least this share -> 'worth it' / 'a small gain'


def gain_words(before, after, crop):
    """What a crop buys, in one verdict usable at any budget (item 20: 'too shaky' for 20 takes at 4 % was no guidance)."""
    g = 1.0 - after / before if before > 0 else 0.0
    v = 'worth it' if g >= GAIN_WORTH else 'a small gain' if g >= GAIN_SMALL else 'no measurable gain'
    return {'gain': round(g, 3), 'budgetVerdict': v,
            'budgetWords': '%s at %.1f %% crop: the shake falls by %d %%' % (v[0].upper() + v[1:], crop, round(100 * g))}


def _paths(cache, key):
    d = os.path.join(cache, key)
    return d, os.path.join(d, 'survey.json'), os.path.join(d, 'path.f64'), os.path.join(d, 'profiles.f16')


def survey(src, cache=None, force=False, hw=True, proxy_cache=None):
    cache = cache or os.environ.get('KDL_STEADY_CACHE') or default_cache()
    key = _key(src)
    d, sj, pf, prf = _paths(cache, key)
    if not force and os.path.exists(sj) and os.path.exists(pf):
        with open(sj) as f:
            j = json.load(f)
        if j.get('share'):
            j['verdict'] = verdict_of(j['share'], j.get('seconds'))     # caches made before 'already steady'
        return j
    t0 = time.time()
    pr = scrubproxy.probe(src)
    fps = pr['fps']
    path_in, proxy = _source_for_analysis(src, proxy_cache)
    t1 = time.time()
    aw = ANALYSIS_W
    ah = int(round(aw * (pr['height'] or 9) / (pr['width'] or 16) / 2)) * 2
    P, prof, (w, h) = measure(path_in, fps, aw, ah, hw=hw)
    t2 = time.time()
    rsh = readout(P, prof['skew'], prof.get('blockX'), fps)
    if rsh['used']:
        # the roll was measured as the mean of two estimates, one of which (the bottom half's sideways shift) also sees
        # the rolling-shutter lean: take that share out, or the plan would turn half the lean into a roll correction
        # and the shear correction would then overdo it (measured: lean left 0.097 % instead of 0.04 %)
        dth = np.diff(P[:, 2], prepend=0.0)
        sk = np.asarray(prof['skew'], np.float64)[:len(P)]
        P[:, 2] = np.cumsum(np.where(dth != 0, dth + sk * (w / h), 0.0))
    aspect = (pr['width'] or 16) / (pr['height'] or 9)
    secs = _per_second(P, fps, aspect)
    n = max(1, len(secs))
    share = {c: round(sum(1 for s in secs if s['class'] == c) / n, 4) for c in ('steady', 'mild', 'shaky', 'heavy')}
    moving = round(sum(1 for s in secs if s['deliberate']) / n, 4)
    verdict = verdict_of(share, secs)
    pl = Planner(P, fps, aspect, moving)
    # crop each kind of passage needs at the middle smoothing level (0.33 s)
    mid = SIGMAS_S.index(0.33)
    need = pl.need[mid]
    by_kind = {}
    for c in ('mild', 'shaky', 'heavy'):
        fr = [i for s in secs if s['class'] == c for i in range(int(round(s['t'] * fps)), min(len(P), int(round((s['t'] + 1) * fps))))]
        if fr:
            by_kind[c] = round(float(np.percentile(need[fr], 95)), 2)
    os.makedirs(d, exist_ok=True)
    P.astype('<f8').tofile(pf)
    # raw little-endian float16, in this order: cols (m x w), rows (m x h), skinCols (m x w), skinRows (m x h)
    with open(prf + '.tmp', 'wb') as f:
        for k in ('cols', 'rows', 'skinCols', 'skinRows'):
            f.write(np.ascontiguousarray(prof[k], '<f2').tobytes())
    os.replace(prf + '.tmp', prf)
    j = {'version': VERSION, 'source': os.path.abspath(src), 'key': key, 'fps': fps, 'frames': int(len(P)),
         'width': pr['width'], 'height': pr['height'], 'aspect': aspect, 'analysis': [w, h],
         'proxy': proxy['file'] if proxy else None, 'seconds': secs, 'share': share, 'deliberateShare': moving,
         'verdict': verdict, 'rollingShutter': rsh, 'tremorRmsPct': round(jitter_pct(P, fps, aspect), 4), 'cropByKind': by_kind,
         'profileStep': PROFILE_STEP, 'profileShape': [int(prof['cols'].shape[0]), int(w), int(h)], 'pathFile': os.path.basename(pf), 'profileFile': os.path.basename(prf),
         'timing': {'proxyS': round(t1 - t0, 2), 'measureS': round(t2 - t1, 2), 'totalS': round(time.time() - t0, 2)},
         'marksBasis': 'detail (edge density) and skin-coloured pixels in the margin the crop removes; no subject tracking'}
    with open(sj + '.tmp', 'w') as f:
        json.dump(j, f)
    os.replace(sj + '.tmp', sj)
    return j


def load(src, cache=None):
    cache = cache or os.environ.get('KDL_STEADY_CACHE') or default_cache()
    sv = survey(src, cache)
    if sv.get('share'):
        sv['verdict'] = verdict_of(sv['share'], sv.get('seconds'))
    d, _, pf, prf = _paths(cache, sv['key'])
    P = np.fromfile(pf, '<f8').reshape(-1, 3)
    m, w, h = sv['profileShape']
    raw = np.fromfile(prf, '<f2')
    prof, o = {}, 0
    for k, c in (('cols', w), ('rows', h), ('skinCols', w), ('skinRows', h)):
        prof[k] = raw[o:o + m * c].reshape(m, c)
        o += m * c
    sv['dir'] = d
    return sv, P, prof


# ---------------------------------------------------------------------------------------------------------------------
# marks: where the margin this crop removes holds something that matters

def marks(sv, prof, res, k=None, limit=40):
    """Moments where the lost margin holds detail or skin-coloured pixels. Axis-aligned estimate of the kept window."""
    D = res['D']
    X = res['maxCrop']
    if X <= 0:
        return []
    k = 1.0 - X / 100.0 if k is None else k
    step = sv.get('profileStep', PROFILE_STEP)
    cols = prof['cols'].astype(np.float32)
    rows = prof['rows'].astype(np.float32)
    scol = prof['skinCols'].astype(np.float32)
    srow = prof['skinRows'].astype(np.float32)
    m, w = cols.shape
    h = rows.shape[1]
    idx = np.minimum(np.arange(m) * step, len(D) - 1)
    cx = 0.5 - D[idx, 0]
    cy = 0.5 - D[idx, 1]
    x0 = np.clip(((cx - k / 2) * w).astype(int), 0, w)
    x1 = np.clip(np.ceil((cx + k / 2) * w).astype(int), 0, w)
    y0 = np.clip(((cy - k / 2) * h).astype(int), 0, h)
    y1 = np.clip(np.ceil((cy + k / 2) * h).astype(int), 0, h)
    cc = np.concatenate([np.zeros((m, 1), np.float32), np.cumsum(cols, 1)], 1)
    rr = np.concatenate([np.zeros((m, 1), np.float32), np.cumsum(rows, 1)], 1)
    sc = np.concatenate([np.zeros((m, 1), np.float32), np.cumsum(scol, 1)], 1)
    sr = np.concatenate([np.zeros((m, 1), np.float32), np.cumsum(srow, 1)], 1)
    ar = np.arange(m)
    lostE = (cc[ar, x0] + cc[ar, -1] - cc[ar, x1]) + (rr[ar, y0] + rr[ar, -1] - rr[ar, y1])
    lostA = (x0 + (w - x1)) * h + (y0 + (h - y1)) * w
    dens = lostE / np.maximum(lostA, 1)
    frame_dens = cc[:, -1] / (w * h)
    ref = float(np.median(frame_dens)) + 1e-6
    lostSkin = (sc[ar, x0] + sc[ar, -1] - sc[ar, x1]) + (sr[ar, y0] + sr[ar, -1] - sr[ar, y1])
    skin_share = lostSkin / (w * h)
    score = np.where(dens > 1.6 * ref, dens / ref, 0) + np.where(skin_share > 0.002, 1 + skin_share * 200, 0)
    hit = score > 0
    fps = sv['fps']
    out = []
    i = 0
    while i < m:
        if hit[i]:
            j = i
            while j + 1 < m and (hit[j + 1] or (j + 2 < m and hit[j + 2])):
                j += 1
            seg = slice(i, j + 1)
            best = i + int(np.argmax(score[seg]))
            why = 'skin-coloured pixels at the edge' if skin_share[best] > 0.002 else 'detail at the edge'
            out.append({'t': round(idx[best] / fps, 2), 'from': round(idx[i] / fps, 2), 'to': round(idx[j] / fps, 2),
                        'score': round(float(score[best]), 2), 'why': why})
            i = j + 1
        else:
            i += 1
    out.sort(key=lambda r: -r['score'])
    out = sorted(out[:limit], key=lambda r: r['t'])
    return out


def plan(src, max_crop, cache=None, track_out=None, zoom='fixed'):
    t0 = time.time()
    sv, P, prof = load(src, cache)
    t1 = time.time()
    pl = Planner(P, sv['fps'], sv['aspect'], sv.get('deliberateShare', 0))
    t2 = time.time()
    res = pl.solve(max_crop)
    t3 = time.time()
    mk = marks(sv, prof, res)
    need = crop_needed(res['D'], sv['aspect'])
    worst = int(np.argmax(need)) if len(need) else 0
    # a typical moment: the frame whose needed crop is closest to the median among the steadied frames
    med = float(np.median(need)) if len(need) else 0
    typical = int(np.argmin(np.abs(need - med))) if len(need) else 0
    out = {k: v for k, v in res.items() if k != 'D'}
    out.update({'source': sv['source'], 'fps': sv['fps'], 'frames': sv['frames'], 'marks': mk,
                'worst': {'t': round(worst / sv['fps'], 2), 'crop': round(float(need[worst]), 2)} if len(need) else None,
                'typical': {'t': round(typical / sv['fps'], 2), 'crop': round(float(need[typical]), 2)} if len(need) else None,
                'timing': {'loadMs': round((t1 - t0) * 1e3, 1), 'ladderMs': round((t2 - t1) * 1e3, 1), 'solveMs': round((t3 - t2) * 1e3, 1)},
                'marksBasis': sv.get('marksBasis')})
    rsh = sv.get('rollingShutter') or {'used': False, 'why': 'not measured (survey older than the rolling-shutter fit)'}
    out['rollingShutter'] = rsh
    out.update(gain_words(res['shakeBefore'], res['shakeAfter'], res['cropUsed']))
    v = verdict_of(sv['share'], sv.get('seconds'))
    if v == 'already steady':
        # leave it: no crop for a take that does not need one (the locked-off takes lost 4 % for nothing)
        out['leave'] = True
        out['budgetWords'] = 'Already steady: best left as it is (no crop)'
    out['zoom'] = zoom
    if zoom == 'eased' and len(need):
        ec = eased_crop(need, sv['fps'], res['maxCrop'])
        out['cropRange'] = [round(float(ec.min()), 2), round(float(ec.max()), 2)]
        out['keptMore'] = round(float(np.mean(res['maxCrop'] - ec)), 2)    # mean crop saved against the fixed crop, %
    if track_out:
        write_track(track_out, sv, pl, res, zoom)
        out['track'] = track_out
    return out


def write_track(path, sv, pl, res, zoom='fixed'):
    rsh = sv.get('rollingShutter') or {}
    rs = rsh.get('readout', 0.0) if rsh.get('used') else 0.0
    tr = pl.track(res, zoom, rs)
    s = os.stat(sv['source'])
    j = {'format': 'kdenlive-steady-track', 'version': 1,
         'source': {'path': sv['source'], 'size': s.st_size, 'mtime': int(s.st_mtime), 'frames': sv['frames'],
                    'fps': sv['fps'], 'width': sv['width'], 'height': sv['height']},
         'maxCrop': res['maxCrop'], 'cropUsed': res['cropUsed'], 'sigma': round(pl.sigmas[res['level']], 3),
         'fields': ['cx', 'cy', 'angle', 'k'] + (['rs'] if tr.shape[1] > 4 else []), 'gaveWay': res['gaveWay'],
         'zoom': zoom, 'rollingShutter': {'readout': rs, 'used': bool(rs)},
         'frames': [[round(float(x), 7) for x in r] for r in tr]}
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(j, f, separators=(',', ':'))
    os.replace(tmp, path)
    return path


# ---------------------------------------------------------------------------------------------------------------------
# trial: passages by kind, several budgets, labelled in the picture

def passages(sv, length=5.0):
    secs = sv['seconds']
    n = len(secs)
    L = max(1, int(length))
    if n <= L:
        return [{'kind': 'whole take', 'from': 0.0, 'to': float(n)}]
    tr = np.array([s['tremor'] for s in secs])
    mv = np.array([1.0 if s['deliberate'] else 0.0 for s in secs])
    small = np.where(tr < SHAKY, tr, 0)            # many small shakes: the mild band
    win = np.ones(L) / L
    cands = [('many small shakes', np.convolve(small, win, 'valid')),
             ('larger shakes', np.convolve(tr, win, 'valid')),
             ('a deliberate move', np.convolve(mv + 0.01 * tr, win, 'valid'))]
    out, used = [], []
    for kind, sc in cands:
        order = np.argsort(-sc)
        for i in order:
            if sc[i] <= 0:
                break
            if all(abs(i - u) >= L for u in used):
                used.append(int(i))
                out.append({'kind': kind, 'from': float(i), 'to': float(i + L), 'score': round(float(sc[i]), 4)})
                break
    return out


def trial_passages(sv, res, need, length=5.0):
    """The worst moment (most crop needed) and a typical one (needed crop nearest the median), LENGTH s around each."""
    fps, n = sv['fps'], sv['frames']
    L = int(round(length * fps))
    out = []
    worst = int(np.argmax(need)) if len(need) else 0
    med = float(np.median(need)) if len(need) else 0.0
    order = np.argsort(np.abs(need - med)) if len(need) else [0]
    typical = next((int(i) for i in order if abs(int(i) - worst) >= L), int(order[0]))
    for kind, c in (('the worst moment', worst), ('a typical moment', typical)):
        a = int(min(max(c - L // 2, 0), max(n - L, 0)))
        out.append({'kind': kind, 'from': round(a / fps, 3), 'to': round(min(a + L, n) / fps, 3), 'at': round(c / fps, 2),
                    'crop': round(float(need[c]), 2) if len(need) else 0.0})
    return out


def self_check(before, afters, fps, aspect, predicted, keeps):
    """The steadying checked on the exporter's own files (item 21): the camera path measured again on each file and its
    BAND-PASSED tremor (jitter_pct: path minus its 0.25 s smoothing) compared. Frame-to-frame differences of the measured
    path are below the measurement's precision at light budgets (the second difference went UP after steadying in all
    five of the colourist's passages although the track was right), so they are not used. A steadied file's tremor is
    in parts of ITS width: times its kept size (k) it is in the original's."""
    def trem(path):
        P, _, _ = measure(path, fps, hw=False)
        return jitter_pct(P, fps, aspect)
    b = trem(before)
    out = {'before': round(b, 4), 'after': [], 'predicted': [round(x, 4) for x in predicted], 'basis': 'band-passed tremor of the measured path (0.25 s)'}
    for f, k in zip(afters, keeps):
        out['after'].append(round(trem(f) * k, 4))
    out['ok'] = all(x < b for x in out['after']) if b > 0 else True
    return out


def trial(src, out_dir, budgets=(3,), cache=None, length=5.0, zoom='fixed', grade=None, width=1920):
    """[steadyrender] Before / after at full quality, through the export path itself (fastexport + the native exporter:
    10-bit, the same warp and resampler as the final export): the worst and a typical passage, the original next to the
    steadied picture at each budget, labelled in the picture. Per passage: before.mov / after-<X>.mov (the exporter's
    own files, HEVC 10-bit) and a side-by-side MP4 + still for the card (a viewing copy)."""
    from PIL import Image, ImageDraw, ImageFont
    import fastexport as fx
    sv, P, prof = load(src, cache)
    pl = Planner(P, sv['fps'], sv['aspect'], sv.get('deliberateShare', 0))
    fps = sv['fps']
    os.makedirs(out_dir, exist_ok=True)
    sols = []
    for X in budgets:
        r = pl.solve(X)
        tp = os.path.join(out_dir, 'trial-%g-%s.kdsteady.json' % (X, zoom))
        write_track(tp, sv, pl, r, zoom)
        sols.append((X, r, tp))
    need = crop_needed(sols[0][1]['D'], sv['aspect'])
    ow = min(width, sv['width'])
    oh = int(round(ow / sv['aspect'] / 2)) * 2
    try:
        font = ImageFont.truetype('/System/Library/Fonts/Helvetica.ttc', max(18, ow // 60))
    except OSError:
        font = ImageFont.load_default()
    results = []
    work = os.path.join(out_dir, 'work')
    for pi, ps in enumerate(trial_passages(sv, sols[0][1], need, length)):
        name = 'passage%d' % (pi + 1)
        a, b = int(round(ps['from'] * fps)), int(round(ps['to'] * fps))
        base = {'ss': ps['from'], 't': ps['to'] - ps['from'], 'cache': False, 'record': False, 'size_book': False, 'work': work}
        if (ow, oh) != (sv['width'], sv['height']):
            base['size'] = (ow, oh)
        files = [os.path.join(out_dir, name + '-before.mov')]
        fx.run(fx.plan_clip(src, grade or {}, None, None, None, base), files[0])
        labels = ['original - shake %.2f %%' % jitter_pct(P[a:b], fps, sv['aspect'])]
        for X, r, tp in sols:
            f = os.path.join(out_dir, '%s-after-%g.mov' % (name, X))
            fx.run(fx.plan_clip(src, grade or {}, None, None, None, dict(base, stab=tp)), f)
            files.append(f)
            used = float(np.max(crop_needed(r['D'][a:b], sv['aspect']))) if b > a else 0
            labels.append('steadied, %g %% allowed - used %.1f %% - shake %.2f %%' % (X, min(used, X), jitter_pct((P + r['D'])[a:b], fps, sv['aspect'])))
        # the labels, drawn into the picture (an overlay image: this ffmpeg has no text filter)
        cols = len(files)
        lab = Image.new('RGBA', (ow * cols, oh), (0, 0, 0, 0))
        dr = ImageDraw.Draw(lab)
        bh = font.size + 14
        for i, t in enumerate(labels):
            dr.rectangle([i * ow, 0, (i + 1) * ow, bh], fill=(0, 0, 0, 200))
            dr.text((i * ow + 10, 6), t, fill=(235, 235, 235, 255), font=font)
        dr.rectangle([0, oh - bh, ow * cols, oh], fill=(0, 0, 0, 200))
        dr.text((10, oh - bh + 6), '%s, %d:%04.1f' % (ps['kind'], int(ps['at'] // 60), ps['at'] % 60), fill=(235, 235, 235, 255), font=font)
        lp = os.path.join(out_dir, name + '-labels.png')
        lab.save(lp)
        mp4 = os.path.join(out_dir, name + '.mp4')
        png = os.path.join(out_dir, name + '.png')
        ins = sum([['-i', f] for f in files], [])
        stack = ''.join('[%d:v]' % i for i in range(cols)) + ('hstack=inputs=%d[s];' % cols if cols > 1 else 'null[s];')
        r = subprocess.run([fx.FFMPEG, '-nostdin', '-y', '-hide_banner', '-loglevel', 'error'] + ins + ['-i', lp, '-filter_complex',
                            stack + '[s][%d:v]overlay=0:0,format=p010le[v]' % cols, '-map', '[v]', '-c:v', 'hevc_videotoolbox', '-profile:v', 'main10',
                            '-q:v', '75', '-tag:v', 'hvc1', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', mp4],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError('trial: side by side failed: ' + r.stderr[-300:])
        subprocess.run([fx.FFMPEG, '-nostdin', '-y', '-hide_banner', '-loglevel', 'error', '-ss', '%.3f' % ((b - a) / fps / 2), '-i', mp4,
                        '-frames:v', '1', png], capture_output=True)
        results.append(dict(ps, video=mp4, still=png, labels=labels, before=files[0], after=files[1:],
                            check=self_check(files[0], files[1:], fps, sv['aspect'],
                                             [jitter_pct((P + r['D'])[a:b], fps, sv['aspect']) for _, r, _ in sols],
                                             [1.0 - min(float(np.max(crop_needed(r['D'][a:b], sv['aspect']))) if b > a else 0, X) / 100.0 for X, r, _ in sols])))
    return {'passages': results, 'budgets': list(budgets), 'zoom': zoom, 'engine': 'native exporter (10-bit, the export path)'}


# ---------------------------------------------------------------------------------------------------------------------

# ---------------------------------------------------------------------------------------------------------------------
# the artist's choice (only the artist's word sets it: the editor's tool steady.use checks that, this only stores it)

def _choices_path(film):
    return os.path.join(film, 'steady', 'choices.json')


def _load_choices(film):
    try:
        with open(_choices_path(film)) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def words_to_crop(words):
    """The artist's words -> a crop in % (None when they say no number and no known phrase)."""
    import re
    w = (words or '').lower()
    m = re.search(r'(\d+(?:[.,]\d+)?)\s*(%|percent|per cent)?', w)
    if m:
        return float(m.group(1).replace(',', '.'))
    for phrase, x in (('barely', 1.0), ('a little', 2.0), ('hardly', 1.0), ('not much', 2.0), ('small', 2.5),
                      ('as much as it needs', 10.0), ('whatever it needs', 10.0), ('as much as', 10.0)):
        if phrase in w:
            return x
    return None


def use(film, src=None, max_crop=None, off=False, words='', default=False, cache=None, zoom='fixed'):
    import artistprefs
    if default:
        e = artistprefs.set_pref('steady_crop', not off, words, max_crop=max_crop)
        return {'default': {'maxCrop': e.get('max_crop'), 'on': e['on'], 'said': e['said']}}
    d = _load_choices(film)
    takes = d.setdefault('takes', {})
    key = os.path.abspath(src)
    entry = {'maxCrop': None if off else max_crop, 'off': bool(off), 'said': str(words)[:300], 'at': time.time()}
    if not off:
        sv, P, prof = load(src, cache)
        pl = Planner(P, sv['fps'], sv['aspect'], sv.get('deliberateShare', 0))
        res = pl.solve(max_crop)
        os.makedirs(os.path.join(film, 'steady'), exist_ok=True)
        tr = os.path.join(film, 'steady', sv['key'] + '.kdsteady.json')
        write_track(tr, sv, pl, res, zoom)
        entry.update(track=tr, zoom=zoom, cropUsed=res['cropUsed'], gaveWay=res['gaveWay'][:20], shakeBefore=res['shakeBefore'], shakeAfter=res['shakeAfter'])
    takes[key] = entry
    os.makedirs(os.path.join(film, 'steady'), exist_ok=True)
    p = _choices_path(film)
    with open(p + '.tmp', 'w') as f:
        json.dump(d, f, indent=1)
    os.replace(p + '.tmp', p)
    return {'take': key, **entry}


def state(film=None, src=None):
    import artistprefs
    pref = artistprefs.load().get('steady_crop') or {}
    out = {'default': {'maxCrop': pref.get('max_crop'), 'on': pref.get('on', False), 'said': pref.get('said', '')} if pref else None}
    if film:
        takes = _load_choices(film).get('takes', {})
        out['takes'] = {k: v for k, v in takes.items() if not src or k == os.path.abspath(src)}
    return out


def selftest():
    """A synthetic path: a slow pan, 4 Hz tremor of 0.3 % width, one jolt of 5 % at 10 s; checks the solver."""
    fps, n, aspect = 24.0, 24 * 30, 16 / 9
    t = np.arange(n) / fps
    rng = np.random.default_rng(1)
    P = np.zeros((n, 3))
    P[:, 0] = 0.002 * t + 0.003 * np.sin(2 * np.pi * 4 * t) + 0.001 * rng.standard_normal(n)
    P[:, 1] = 0.003 * np.sin(2 * np.pi * 3.3 * t + 1)
    P[240:246, 0] += np.linspace(0, 0.05, 6)
    P[246:, 0] += 0.05
    pl = Planner(P, fps, aspect)
    ok = True
    for X in (1, 2, 4, 8):
        t0 = time.time()
        r = pl.solve(X)
        ms = (time.time() - t0) * 1e3
        need = crop_needed(r['D'], aspect)
        border = bool(np.any(need > X + 1e-6))
        print('X=%g used=%.2f sigma=%.2fs before=%.3f after=%.3f gave=%s border=%s %.1f ms' % (
            X, r['cropUsed'], r['sigmaS'], r['shakeBefore'], r['shakeAfter'], r['gaveWay'][:3], border, ms))
        ok = ok and not border and r['shakeAfter'] < r['shakeBefore']
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('survey')
    p.add_argument('src')
    p.add_argument('--cache')
    p.add_argument('--force', action='store_true')
    p = sub.add_parser('plan')
    p.add_argument('src')
    p.add_argument('--max-crop', type=float, required=True)
    p.add_argument('--cache')
    p.add_argument('--track')
    p.add_argument('--zoom', choices=('fixed', 'eased'), default='fixed')
    p = sub.add_parser('trial')
    p.add_argument('src')
    p.add_argument('--out', required=True)
    p.add_argument('--budgets', default='3')
    p.add_argument('--cache')
    p.add_argument('--zoom', choices=('fixed', 'eased'), default='fixed')
    p.add_argument('--grade', help='the shot\'s grade (JSON file); default: the technical neutral')
    sub.add_parser('selftest')
    p = sub.add_parser('use')
    p.add_argument('--film', required=True)
    p.add_argument('--src')
    p.add_argument('--max-crop', type=float)
    p.add_argument('--off', action='store_true')
    p.add_argument('--default', action='store_true')
    p.add_argument('--words', default='')
    p.add_argument('--cache')
    p.add_argument('--zoom', choices=('fixed', 'eased'), default='fixed')
    p = sub.add_parser('state')
    p.add_argument('--film')
    p.add_argument('--src')
    p = sub.add_parser('words')
    p.add_argument('text')
    a = ap.parse_args(argv)
    if a.cmd == 'use':
        json.dump(use(a.film, a.src, a.max_crop, a.off, a.words, a.default, a.cache, a.zoom), sys.stdout)
        print()
        return 0
    if a.cmd == 'state':
        json.dump(state(a.film, a.src), sys.stdout)
        print()
        return 0
    if a.cmd == 'words':
        json.dump({'maxCrop': words_to_crop(a.text)}, sys.stdout)
        print()
        return 0
    if a.cmd == 'selftest':
        return selftest()
    if a.cmd == 'survey':
        r = survey(a.src, a.cache, a.force)
        r = {k: v for k, v in r.items() if k != 'seconds'} | {'secondsCount': len(r['seconds'])}
    elif a.cmd == 'plan':
        r = plan(a.src, a.max_crop, a.cache, a.track, a.zoom)
    else:
        g = json.load(open(a.grade)) if a.grade else None
        r = trial(a.src, a.out, tuple(float(x) for x in a.budgets.split(',')), a.cache, zoom=a.zoom, grade=g)
    json.dump(r, sys.stdout, indent=1)
    print()
    return 0


if __name__ == '__main__':
    sys.exit(main())
