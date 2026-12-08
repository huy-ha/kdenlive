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
trial(src, budgets)      side by side grids on passages chosen by kind of shake, at several crop budgets, labelled in the
                         picture: a short MP4 and a still per passage. Nothing is rendered by plan.

Units. Analysis on frames ANALYSIS_W wide. Path: per frame (tx, ty, roll): the position of the picture content relative
to frame 0, tx as a part of the width, ty of the height, roll in radians (clockwise on screen, y down).

Shake classes per second (tremor = RMS of the path minus its 0.25 s smoothing, in % of the frame width, the same measure
family as checks.py's shake check): steady < 0.08 (checks.SHAKE_STEADY), mild < 0.25, shaky < 0.6, heavy >= 0.6.
Deliberate move: the 1 s smoothed path moving faster than 1 % of the width per second.
Verdict: too shaky if heavy > 25 % or shaky + heavy > 50 %; good candidate if heavy <= 5 % and shaky + heavy <= 20 %;
otherwise marginal.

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

ANALYSIS_W = 256
VERSION = 1
STEADY, MILD, SHAKY = 0.08, 0.25, 0.6        # tremor RMS % of width per second: class edges
MOVE_PCT_S = 1.0                             # deliberate move: smoothed path speed above this (% width / s)
SIGMAS_S = (0.04, 0.08, 0.12, 0.17, 0.25, 0.33, 0.5, 0.67, 0.83, 1.0, 1.33)   # smoothing ladder (Gaussian sigma, s)
GIVE_WAY_SHARE = 0.2                         # at most this share of frames may give way at the chosen level
PROFILE_STEP = 2                             # edge / skin profiles every N frames


def default_cache():
    return os.path.join(os.path.expanduser('~/Library/Caches/kdenlive'), 'agentic', 'steady')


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
    out = np.zeros((0, 3))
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
        out = np.stack([np.where(bad, 0, mx / w), np.where(bad, 0, my / h), np.where(bad, 0, roll)], axis=1)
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
    mot = np.concatenate([r[0] for r in res]) if res else np.zeros((0, 3))
    path_ = np.concatenate([np.zeros((1, 3)), np.cumsum(mot, axis=0)])
    cat = lambda i, c: np.concatenate([r[1][i] for r in res]).astype(np.float16) if res else np.zeros((0, c), np.float16)
    prof = {'cols': cat(0, w), 'rows': cat(1, h), 'skinCols': cat(2, w), 'skinRows': cat(3, h)}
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

    def track(self, res):
        """Per frame [cx, cy, angle, k] (see the module docstring)."""
        D = res['D']
        k = 1.0 - res['maxCrop'] / 100.0
        return np.stack([0.5 - D[:, 0], 0.5 - D[:, 1], -D[:, 2], np.full(len(D), k)], axis=1)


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


def _paths(cache, key):
    d = os.path.join(cache, key)
    return d, os.path.join(d, 'survey.json'), os.path.join(d, 'path.f64'), os.path.join(d, 'profiles.f16')


def survey(src, cache=None, force=False, hw=True, proxy_cache=None):
    cache = cache or os.environ.get('KDL_STEADY_CACHE') or default_cache()
    key = _key(src)
    d, sj, pf, prf = _paths(cache, key)
    if not force and os.path.exists(sj) and os.path.exists(pf):
        with open(sj) as f:
            return json.load(f)
    t0 = time.time()
    pr = scrubproxy.probe(src)
    fps = pr['fps']
    path_in, proxy = _source_for_analysis(src, proxy_cache)
    t1 = time.time()
    aw = ANALYSIS_W
    ah = int(round(aw * (pr['height'] or 9) / (pr['width'] or 16) / 2)) * 2
    P, prof, (w, h) = measure(path_in, fps, aw, ah, hw=hw)
    t2 = time.time()
    aspect = (pr['width'] or 16) / (pr['height'] or 9)
    secs = _per_second(P, fps, aspect)
    n = max(1, len(secs))
    share = {c: round(sum(1 for s in secs if s['class'] == c) / n, 4) for c in ('steady', 'mild', 'shaky', 'heavy')}
    moving = round(sum(1 for s in secs if s['deliberate']) / n, 4)
    heavy, rough = share['heavy'], share['shaky'] + share['heavy']
    verdict = 'too shaky' if heavy > 0.25 or rough > 0.5 else 'good candidate' if heavy <= 0.05 and rough <= 0.2 else 'marginal'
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
         'verdict': verdict, 'tremorRmsPct': round(jitter_pct(P, fps, aspect), 4), 'cropByKind': by_kind,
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


def plan(src, max_crop, cache=None, track_out=None):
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
    if track_out:
        write_track(track_out, sv, pl, res)
        out['track'] = track_out
    return out


def write_track(path, sv, pl, res):
    tr = pl.track(res)
    s = os.stat(sv['source'])
    j = {'format': 'kdenlive-steady-track', 'version': 1,
         'source': {'path': sv['source'], 'size': s.st_size, 'mtime': int(s.st_mtime), 'frames': sv['frames'],
                    'fps': sv['fps'], 'width': sv['width'], 'height': sv['height']},
         'maxCrop': res['maxCrop'], 'cropUsed': res['cropUsed'], 'sigma': round(pl.sigmas[res['level']], 3),
         'fields': ['cx', 'cy', 'angle', 'k'], 'gaveWay': res['gaveWay'],
         'frames': [[round(float(a), 6), round(float(b), 6), round(float(c), 7), round(float(d), 6)] for a, b, c, d in tr]}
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


def _warp(img, cx, cy, ang, k, ow, oh):
    """Bilinear sample of the kept rectangle into (oh, ow)."""
    H, W = img.shape[:2]
    u = (np.arange(ow) + 0.5) / ow - 0.5
    v = (np.arange(oh) + 0.5) / oh - 0.5
    U, V = np.meshgrid(u * k * W, v * k * H)
    c, s = np.cos(ang), np.sin(ang)
    X = cx * W + c * U - s * V - 0.5
    Y = cy * H + s * U + c * V - 0.5
    X = np.clip(X, 0, W - 1.001)
    Y = np.clip(Y, 0, H - 1.001)
    x0 = X.astype(int)
    y0 = Y.astype(int)
    fx = (X - x0)[..., None]
    fy = (Y - y0)[..., None]
    a = img[y0, x0].astype(np.float32)
    b = img[y0, x0 + 1].astype(np.float32)
    c2 = img[y0 + 1, x0].astype(np.float32)
    d = img[y0 + 1, x0 + 1].astype(np.float32)
    return ((a * (1 - fx) + b * fx) * (1 - fy) + (c2 * (1 - fx) + d * fx) * fy).astype(np.uint8)


def trial(src, out_dir, budgets=(1, 2, 4, 6), cache=None, length=5.0, tile_w=480):
    from PIL import Image, ImageDraw, ImageFont
    sv, P, prof = load(src, cache)
    pl = Planner(P, sv['fps'], sv['aspect'], sv.get('deliberateShare', 0))
    fps = sv['fps']
    os.makedirs(out_dir, exist_ok=True)
    path_in, _ = _source_for_analysis(src, None, make_proxy=False)
    tile_h = int(round(tile_w / sv['aspect'] / 2)) * 2
    sols = [(X, pl.solve(X)) for X in budgets]
    tracks = [(X, pl.track(r), r) for X, r in sols]
    try:
        font = ImageFont.truetype('/System/Library/Fonts/Helvetica.ttc', 18)
    except OSError:
        font = ImageFont.load_default()
    results = []
    cols = 3
    tiles = 1 + len(budgets)
    rows = (tiles + cols - 1) // cols
    for pi, ps in enumerate(passages(sv, length)):
        a = int(round(ps['from'] * fps))
        b = min(sv['frames'], int(round(ps['to'] * fps)))
        name = 'passage%d' % (pi + 1)
        mp4 = os.path.join(out_dir, name + '.mp4')
        png = os.path.join(out_dir, name + '.png')
        sw, sh = 960, int(round(960 / sv['aspect'] / 2)) * 2
        enc = subprocess.Popen([scrubproxy.FFMPEG, '-nostdin', '-y', '-hide_banner', '-loglevel', 'error', '-f', 'rawvideo',
                                '-pix_fmt', 'rgb24', '-s', '%dx%d' % (tile_w * cols, tile_h * rows), '-r', str(fps), '-i', '-',
                                '-c:v', 'h264_videotoolbox', '-b:v', '8M', '-pix_fmt', 'yuv420p', mp4], stdin=subprocess.PIPE)
        # the shake left in this passage at each budget
        labels = ['original - shake %.2f %%' % jitter_pct(P[a:b], fps, sv['aspect'])]
        for X, tr, r in tracks:
            left = jitter_pct((P + r['D'])[a:b], fps, sv['aspect'])
            used = float(np.max(crop_needed(r['D'][a:b], sv['aspect']))) if b > a else 0
            labels.append('%g %% allowed - used %.1f %% - shake %.2f %%' % (X, min(used, X), left))
        mid = (a + b) // 2
        for n, f in enumerate(_frames(path_in, sw, sh, start=a / fps, dur=(b - a) / fps)):
            t = a + n
            if t >= b:
                break
            canvas = np.zeros((tile_h * rows, tile_w * cols, 3), np.uint8)
            canvas[0:tile_h, 0:tile_w] = _warp(f, 0.5, 0.5, 0.0, 1.0, tile_w, tile_h)
            for i, (X, tr, r) in enumerate(tracks):
                cx, cy, ang, k = tr[t]
                ti = i + 1
                y, x = (ti // cols) * tile_h, (ti % cols) * tile_w
                canvas[y:y + tile_h, x:x + tile_w] = _warp(f, cx, cy, ang, k, tile_w, tile_h)
            im = Image.fromarray(canvas)
            dr = ImageDraw.Draw(im)
            for ti, lab in enumerate(labels):
                y, x = (ti // cols) * tile_h, (ti % cols) * tile_w
                dr.rectangle([x, y, x + tile_w, y + 26], fill=(0, 0, 0))
                dr.text((x + 8, y + 4), lab, fill=(235, 235, 235), font=font)
            dr.text((8, tile_h * rows - 26), '%s, %d:%04.1f' % (ps['kind'], int(ps['from'] // 60), ps['from'] % 60), fill=(235, 235, 235), font=font)
            enc.stdin.write(np.asarray(im).tobytes())
            if t == mid:
                im.save(png)
        enc.stdin.close()
        enc.wait()
        results.append(dict(ps, video=mp4, still=png, labels=labels))
    return {'passages': results, 'budgets': list(budgets)}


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


def use(film, src=None, max_crop=None, off=False, words='', default=False, cache=None):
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
        write_track(tr, sv, pl, res)
        entry.update(track=tr, cropUsed=res['cropUsed'], gaveWay=res['gaveWay'][:20], shakeBefore=res['shakeBefore'], shakeAfter=res['shakeAfter'])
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
    p = sub.add_parser('trial')
    p.add_argument('src')
    p.add_argument('--out', required=True)
    p.add_argument('--budgets', default='1,2,4,6')
    p.add_argument('--cache')
    sub.add_parser('selftest')
    p = sub.add_parser('use')
    p.add_argument('--film', required=True)
    p.add_argument('--src')
    p.add_argument('--max-crop', type=float)
    p.add_argument('--off', action='store_true')
    p.add_argument('--default', action='store_true')
    p.add_argument('--words', default='')
    p.add_argument('--cache')
    p = sub.add_parser('state')
    p.add_argument('--film')
    p.add_argument('--src')
    p = sub.add_parser('words')
    p.add_argument('text')
    a = ap.parse_args(argv)
    if a.cmd == 'use':
        json.dump(use(a.film, a.src, a.max_crop, a.off, a.words, a.default, a.cache), sys.stdout)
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
        r = plan(a.src, a.max_crop, a.cache, a.track)
    else:
        r = trial(a.src, a.out, tuple(float(x) for x in a.budgets.split(',')), a.cache)
    json.dump(r, sys.stdout, indent=1)
    print()
    return 0


if __name__ == '__main__':
    sys.exit(main())
