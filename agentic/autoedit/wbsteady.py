#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Steady white balance for auto-white-balance footage (design and measurements: src/agent/README.md section 14).

A camera's white-balance change is one gain per channel: in scene-linear camera RGB it TRANSLATES every pixel's
log-chroma (x = log2 R/G, y = log2 B/G) by the same (dx, dy). A real change of light moves only what that light reaches.
So, per cached frame (one per second):

  step       between consecutive frames, the robust offset of log-chroma over the pixels that show the same surface
             (brightness unchanged: the static part when the camera is locked off), or, when too little of the frame is
             the same (the camera moves), the alignment of the two frames' log-chroma histograms (whole distribution).
  allowed    a Sony camera writes its white balance per frame (rtmd: mode 0x810d, Kelvin 0x810e, 1000 K steps): it says
             THAT the camera moved, but not exactly where (its tag flips up to 100 s from where the picture moved). So: a
             take whose Kelvin never changes holds its white balance (a change of light in it stays); in a take whose
             Kelvin changes, every step is accepted (a slow drift is many small steps), projected on the auto-white-balance
             axis; without metadata only steps above the noise (DEADBAND); with a fixed (not automatic) white balance, never.
  curve      the accepted steps are integrated and lightly smoothed (auto white balance moves slowly; noise is not chased).
  hold       the take holds one white balance: its reference moment is the state it spends most time in (the median),
             the correction is reference - curve.
  match      across the clips of one lighting group (grade.solve's grouping): each clip's reference frame is brought to
             the group's hero with only the two numbers, from the alignment of their log-chroma histograms (shared
             content), clamped to MATCH_MAX; low confidence leaves the clip alone.

The result is a track per clip, stored in the grade dict as `wb_track`:
  {"t": [s ...], "r": [stops ...], "b": [stops ...], "match": [r, b], "ref_s": s, "group": bool, "on": true, "v": 1}
  (group: the reference moment or the match was chosen to agree with the other shots of its light)
r / b are the gains (log2) on the camera's R and B channels at source time t (G unchanged), applied BEFORE the grade's
LUT. In S-Log3 a gain is an offset of the code value (exact above code 0.167, i.e. all but the deepest blacks):
code += STOP_CODE * stops. The application does this with avfilter.colorlevels keyframes in front of the LUT effect,
render.py with the same filter driven by sendcmd, and the cards' and scopes' frames with apply_code(); all the same.

  wbsteady.py selftest            synthetic drift and jumps, a real light change, the cross-clip match
"""
import json
import math
import os
import sys

import numpy as np

STOP_CODE = 261.5 / 1023.0 * math.log10(2.0)     # S-Log3 code per stop: 0.07695
DEADBAND = 0.006          # log2 units per second: a step smaller than this is noise when there is no metadata
WINDOW_S = None           # seconds around a Kelvin change where steps are allowed; None: anywhere in a take whose Kelvin
                          # tag changes at all. Measured on the piano takes: the auto white balance is a slow servo and
                          # its 1000 K tag flips up to 100 s away from where the picture moved (README section 14)
AWB_AXIS = (1.0, -1.64)   # direction of an auto-white-balance move in S-Gamut3(.Cine) log-chroma (Planckian 4000-6000 K)
MATCH_MAX = 0.35          # cross-clip match clamp (stops per channel)
MATCH_MIN_CONF = 0.35     # histogram alignment confidence below which a clip is left alone
SAME_SHARE = 0.15         # share of the frame that must show the same surface for the per-pixel step
TRACK_TOL = 0.002         # keyframes are dropped while linear interpolation stays within this (stops)
HX = np.arange(-2.5, 2.5 + 1e-9, 0.02)
HY = np.arange(-3.0, 2.0 + 1e-9, 0.02)


def slog3_to_lin(c):
    c = np.asarray(c, np.float64)
    return np.where(c >= 171.2102946929 / 1023, (10 ** ((c * 1023 - 420) / 261.5)) * 0.19 - 0.01,
                    (c * 1023 - 95) * 0.01125 / (171.2102946929 - 95))


def features(code, block=4):
    """code: HxWx3 S-Log3 code values 0..1. Returns (x, y, l, ok) on a block-averaged grid."""
    a = np.asarray(code, np.float64)
    h, w = a.shape[:2]
    h, w = h // block * block, w // block * block
    a = a[:h, :w].reshape(h // block, block, w // block, block, 3).mean((1, 3))
    lin = slog3_to_lin(a)
    ok = (a.max(-1) < 0.85) & (lin.min(-1) > 0.006)
    with np.errstate(all='ignore'):
        x = np.log2(np.maximum(lin[..., 0], 1e-6) / np.maximum(lin[..., 1], 1e-6))
        y = np.log2(np.maximum(lin[..., 2], 1e-6) / np.maximum(lin[..., 1], 1e-6))
        lum = np.log2(np.maximum(lin[..., 1], 1e-6))
    return x, y, lum, ok


def load_code(path):
    from PIL import Image
    return np.asarray(Image.open(path).convert('RGB'), np.float64) / 255.0


def _hist(f):
    x, y, lum, ok = f
    if ok.sum() < 50:
        return None
    wgt = np.clip(2.0 ** lum[ok], 0, 4)                      # brighter pixels carry the white balance more reliably
    h, _, _ = np.histogram2d(x[ok], y[ok], bins=[HX, HY], weights=wgt)
    from scipy.ndimage import gaussian_filter
    h = gaussian_filter(h, 1.5)
    s = h.sum()
    return h / s if s > 0 else None


def hist_offset(fa, fb, search=0.5):
    """Translation (dx, dy) of b's log-chroma distribution against a's, and a confidence 0..1 (the normalised
    correlation peak). FFT cross-correlation, sub-bin by a parabola."""
    ha, hb = _hist(fa), _hist(fb)
    if ha is None or hb is None:
        return 0.0, 0.0, 0.0
    A = np.fft.rfft2(ha, s=(ha.shape[0] * 2, ha.shape[1] * 2))
    B = np.fft.rfft2(hb, s=(ha.shape[0] * 2, ha.shape[1] * 2))
    cc = np.fft.irfft2(np.conj(A) * B, s=(ha.shape[0] * 2, ha.shape[1] * 2))
    cc = np.fft.fftshift(cc)
    cy, cx = cc.shape[0] // 2, cc.shape[1] // 2
    r = int(round(search / 0.02))
    win = cc[cy - r:cy + r + 1, cx - r:cx + r + 1]
    i, j = np.unravel_index(np.argmax(win), win.shape)

    def sub(v, k):
        if 0 < k < len(v) - 1:
            d = v[k - 1] - 2 * v[k] + v[k + 1]
            return 0.5 * (v[k - 1] - v[k + 1]) / d if d < 0 else 0.0
        return 0.0
    di = i - r + sub(win[:, j], i)
    dj = j - r + sub(win[i, :], j)
    conf = float(win[i, j] / max(math.sqrt((ha * ha).sum() * (hb * hb).sum()), 1e-12))
    return float(di * 0.02), float(dj * 0.02), conf


def pixel_offset(fa, fb):
    """Per-pixel offset over the pixels that show the same surface (brightness unchanged). (dx, dy, share)."""
    xa, ya, la, oka = fa
    xb, yb, lb, okb = fb
    ok = oka & okb
    if ok.sum() < 200:
        return 0.0, 0.0, 0.0
    dl = lb - la
    m = ok & (np.abs(dl - np.median(dl[ok])) < 0.08)
    if m.sum() < 200:
        return 0.0, 0.0, float(m.mean())
    dx, dy = (xb - xa)[m], (yb - ya)[m]
    x0, y0 = np.median(dx), np.median(dy)
    k = (np.abs(dx - x0) < 0.05) & (np.abs(dy - y0) < 0.08)
    if k.sum() < 100:
        return float(x0), float(y0), float(m.mean())
    return float(dx[k].mean()), float(dy[k].mean()), float(m.mean())


def neutral_centre(f):
    """Mean log-chroma of the bright near-neutral surfaces of a frame (None when there are too few)."""
    x, y, lum, ok = f
    m = ok & (lum > np.log2(0.3)) & (np.abs(x) < 0.35) & (np.abs(y) < 0.5)
    if m.sum() < 100:
        return None
    return float(np.median(x[m])), float(np.median(y[m]))


def frame_step(fa, fb):
    dx, dy, share = pixel_offset(fa, fb)
    if share >= SAME_SHARE:
        return dx, dy, share, 'same surface'
    hx, hy, conf = hist_offset(fa, fb, search=0.25)
    return hx, hy, conf, 'distribution'


def kelvin_changes(series, rate):
    """rtmd series {wb_kelvin: [[packet, K], ...], wb_mode: ...} -> (auto: bool|None, [times s of Kelvin changes]).
    rate: rtmd packets per second (a Sony file carries about 29 packets per video frame: packets / duration)."""
    if not series:
        return None, None
    modes = [v for _, v in series.get('wb_mode') or [] if v is not None]
    auto = None if not modes else any(str(m).lower().startswith('auto') for m in modes)
    kel = [(f, k) for f, k in series.get('wb_kelvin') or [] if k is not None]
    changes = [f / float(rate) for (f, k), (_, k0) in zip(kel[1:], kel[:-1]) if k != k0]
    return auto, changes


def kelvin_at(series, rate, t):
    """The Kelvin value the camera recorded at source time t (None without metadata)."""
    if not series:
        return None
    v = None
    for f, k in series.get('wb_kelvin') or []:
        if k is None:
            continue
        if f / float(rate) > t + 1e-6 and v is not None:
            break
        v = k
    return v


def _smooth(v, sigma=1.0):
    if len(v) < 3:
        return v
    from scipy.ndimage import gaussian_filter1d
    return gaussian_filter1d(v, sigma, mode='nearest')


LAGS = ((1, 1.0), (4, 2.0))   # (frames apart, weight): a slow drift moves less than one 8-bit step per second; four
                              # seconds apart it is measurable, one second apart keeps the jumps sharp


def measure_track(feats, times, auto=None, changes=None):
    """feats: per-frame features; times: their source times (s). auto: the camera's white balance was automatic (None:
    unknown); changes: Kelvin change times from the metadata (None: no metadata). Returns {t, sx, sy, how, accepted}.

    Each pair of frames LAGS apart gives an equation s[j] - s[i] = step (projected on the auto-white-balance axis) when
    the camera may have moved between them, or = 0 when it may not (held); the curve is their least-squares solution
    with s[0] = 0, then lightly smoothed."""
    n = len(feats)
    how = ['ref'] + ['held'] * (n - 1)
    if auto is False or n < 2:
        return {'t': list(times), 'sx': [0.0] * n, 'sy': [0.0] * n, 'how': how, 'accepted': 0}
    ax, ay = AWB_AXIS
    rows, vals, wts = [], [], []
    acc = 0
    same1 = [False] * n          # same1[j]: frames j-1 and j show the same surfaces (the camera did not move between)
    step1 = [(0.0, 0.0)] * n
    for lag, w in LAGS:
        for j in range(lag, n):
            i = j - lag
            if lag > 1 and changes is None and not all(same1[i + 1:j + 1]):
                # without the camera's word, a long baseline only across a stretch where the camera stayed put frame to
                # frame: across a pan a few pixels of new content can match old ones in brightness by chance and pose
                # as a same-surface step (with metadata the steps are gated by it, as before)
                continue
            dx, dy, q, h = frame_step(feats[i], feats[j])
            if lag == 1:
                same1[j] = h == 'same surface'
                step1[j] = (dx, dy)
            elif h == 'same surface' and changes is None:
                # ... and it must agree with the frame-to-frame steps it spans (a drift adds up; a chance match does not)
                sx_, sy_ = sum(step1[k][0] for k in range(i + 1, j + 1)), sum(step1[k][1] for k in range(i + 1, j + 1))
                if math.hypot(dx - sx_, dy - sy_) > 0.02 + 0.3 * math.hypot(dx, dy):
                    continue
            t = 0.5 * (times[i] + times[j])
            if changes is not None and not changes:
                ok = False                                   # the camera recorded one white balance all through the take
            elif changes:
                # the camera moved somewhere in this take: every step counts (a slow drift is many small ones)
                ok = not WINDOW_S or any(abs(t - c) <= WINDOW_S + lag for c in changes)
            else:
                # no metadata: only steps measured on the same surfaces (the camera locked off over this pair). Across a
                # moving camera the whole-distribution alignment reads new content as a white-balance move (a hand-held
                # take on a fixed preset gave a 0.2 / 0.34 stop curve): never accepted without the camera's word
                ok = math.hypot(dx, dy) > DEADBAND * lag and h == 'same surface'
            ok = ok and q > 0.1
            k = (dx * ax + dy * ay) / (ax * ax + ay * ay) if ok else 0.0
            if lag > 1 and (h != 'same surface' or not ok):
                # the long baseline only where the same surfaces are in both frames (a locked-off camera): across a
                # moving camera the content changes too much in four seconds (measured on the piano takes)
                continue
            rows.append((i, j))
            vals.append(k)
            wts.append(w)
            if lag == 1:
                how[j] = h if ok else 'held'
                acc += bool(ok)
    A = np.zeros((len(rows) + 1, n))
    for r, (i, j) in enumerate(rows):
        A[r, i], A[r, j] = -wts[r], wts[r]
    A[-1, 0] = 10.0                                          # s[0] = 0
    bvec = np.array([v * w for v, w in zip(vals, wts)] + [0.0])
    s = np.linalg.lstsq(A, bvec, rcond=None)[0]
    s = _smooth(s - s[0])
    return {'t': list(times), 'sx': (s * ax).tolist(), 'sy': (s * ay).tolist(), 'how': how, 'accepted': acc}


def reference_index(m):
    """The take's reference moment: the one chosen to agree with its group's hero (group_reference) when there is one,
    else the frame nearest the state it holds longest (the median of the curve)."""
    if m.get('ref_i') is not None:
        return int(m['ref_i'])
    sx, sy = np.asarray(m['sx']), np.asarray(m['sy'])
    if not len(sx):
        return 0
    mx, my = np.median(sx), np.median(sy)
    return int(np.argmin(np.hypot(sx - mx, sy - my)))


GROUP_MIN_CONF = 0.12      # histogram alignment confidence below which a sampled frame does not vote
GROUP_SAMPLES = 24


def group_reference(m, feats, hero_feat, nh=None):
    """Across the shots of one light, the take holds the state of its OWN camera that sits closest to the group's hero
    (README section 14). Only states the camera really had in this take can be chosen, so nothing is invented: a take
    whose white balance never moved keeps its median. Each sampled frame i votes with its histogram offset to the hero's
    reference frame along the auto-white-balance axis (k_i) plus its own curve (p_i): holding the reference r leaves
    k_i - (p_r - p_i), so the best p_r is the weighted median of k_i + p_i, clamped to the take's states.
    Returns (index or None, detail)."""
    ax, ay = AWB_AXIS
    n2 = ax * ax + ay * ay
    p = (np.asarray(m['sx']) * ax + np.asarray(m['sy']) * ay) / n2
    if len(p) < 2 or np.ptp(p) < 0.02:
        return None, 'held as shot'
    idx = np.unique(np.linspace(0, len(p) - 1, min(GROUP_SAMPLES, len(p))).round().astype(int))
    votes, wts = [], []
    # the instrument: the bright near-neutral surfaces (a white wall, a sheet) where both have them; else the whole
    # log-chroma distribution. Either way only the component along the auto-white-balance axis counts.
    if nh is None:
        nh = neutral_centre(hero_feat)
    how = 'neutral surfaces'
    if nh is not None:
        for i in idx:
            nc = neutral_centre(feats[i])
            if nc is not None:
                votes.append(((nh[0] - nc[0]) * ax + (nh[1] - nc[1]) * ay) / n2 + p[i])
                wts.append(1.0)
    if len(votes) < max(3, len(idx) // 4):
        votes, wts, how = [], [], 'shared content'
        for i in idx:
            dx, dy, conf = hist_offset(feats[i], hero_feat, search=0.6)
            if conf < GROUP_MIN_CONF:
                continue
            votes.append((dx * ax + dy * ay) / n2 + p[i])
            wts.append(conf)
    if len(votes) < max(3, len(idx) // 4):
        return None, 'too little shared with the hero'
    o = np.argsort(votes)
    cw = np.cumsum(np.asarray(wts)[o])
    target = float(np.asarray(votes)[o][np.searchsorted(cw, cw[-1] / 2)])
    target = float(np.clip(target, p.min(), p.max()))
    return int(np.argmin(np.abs(p - target))), '%s: state %+.3f of %+.3f..%+.3f' % (how, target, p.min(), p.max())


def thin(t, r, b, tol=TRACK_TOL):
    """Keyframes: keep a point while dropping it would move the linear interpolation by more than tol."""
    t, r, b = list(t), list(r), list(b)
    if len(t) <= 2:
        return t, r, b
    keep = [0]
    for i in range(1, len(t) - 1):
        j = keep[-1]
        ok = True
        for k in range(j + 1, i + 2):
            if k >= len(t):
                break
            for v in (r, b):
                f = (t[k] - t[j]) / max(t[i + 1] - t[j], 1e-9)
                if abs(v[j] + f * (v[i + 1] - v[j]) - v[k]) > tol:
                    ok = False
        if not ok:
            keep.append(i)
    keep.append(len(t) - 1)
    return [t[i] for i in keep], [r[i] for i in keep], [b[i] for i in keep]


def make_track(m, match=(0.0, 0.0)):
    ri = reference_index(m)
    sx, sy = np.asarray(m['sx']), np.asarray(m['sy'])
    r = (sx[ri] - sx) + match[0]
    b = (sy[ri] - sy) + match[1]
    t, r, b = thin(m['t'], [round(float(v), 4) for v in r], [round(float(v), 4) for v in b])
    return {'v': 1, 'on': True, 't': [round(float(v), 3) for v in t], 'r': r, 'b': b,
            'match': [round(float(match[0]), 4), round(float(match[1]), 4)], 'ref_s': round(float(m['t'][ri]), 3),
            'group': bool(m.get('ref_i') is not None or abs(match[0]) + abs(match[1]) > 0.005)}


def track_at(track, t):
    """(r, b) stops at source time t (linear between keyframes, held outside)."""
    if not track or not track.get('on', True) or not track.get('t'):
        return 0.0, 0.0
    return float(np.interp(t, track['t'], track['r'])), float(np.interp(t, track['t'], track['b']))


def apply_code(code, track, t):
    """The correction on S-Log3 code values (what avfilter.colorlevels does in front of the LUT)."""
    r, b = track_at(track, t)
    if r == 0.0 and b == 0.0:
        return code
    out = np.array(code, np.float64, copy=True)
    out[..., 0] = np.clip(out[..., 0] + STOP_CODE * r, 0.0, 1.0)
    out[..., 2] = np.clip(out[..., 2] + STOP_CODE * b, 0.0, 1.0)
    return out


def levels_params(d):
    """colorlevels parameters (imin, imax, omin, omax) for a code offset d: out = in + d, never outside 0..1."""
    return (max(0.0, -d), 1.0 - max(0.0, d), max(0.0, d), 1.0 - max(0.0, -d))


def sendcmd_script(track, start_s, end_s, step=0.25, name='wbsteady'):
    """An ffmpeg sendcmd script driving colorlevels@NAME for the source range start_s..end_s (output time 0 at start_s)."""
    lines = []
    t = start_s
    while t <= end_s + 1e-9:
        r, b = track_at(track, t)
        cmds = []
        for ch, st in (('r', r), ('b', b)):
            imin, imax, omin, omax = levels_params(STOP_CODE * st)
            cmds += ['colorlevels@%s %simin %.6f' % (name, ch, imin), 'colorlevels@%s %simax %.6f' % (name, ch, imax),
                     'colorlevels@%s %somin %.6f' % (name, ch, omin), 'colorlevels@%s %somax %.6f' % (name, ch, omax)]
        lines.append('%.3f %s;' % (t - start_s, ', '.join(cmds)))
        t += step
    return '\n'.join(lines) + '\n'


def levels_filter(track, t, name='wbsteady'):
    """A static ffmpeg colorlevels filter with the correction at source time t (a still)."""
    r, b = track_at(track, t)
    o = []
    for ch, st in (('r', r), ('b', b)):
        imin, imax, omin, omax = levels_params(STOP_CODE * st)
        o += ['%simin=%.6f' % (ch, imin), '%simax=%.6f' % (ch, imax), '%somin=%.6f' % (ch, omin), '%somax=%.6f' % (ch, omax)]
    return 'colorlevels@%s=%s' % (name, ':'.join(o))


def is_active(track):
    return bool(track and track.get('on', True) and track.get('t') and
                (max(map(abs, track['r'])) > 1e-4 or max(map(abs, track['b'])) > 1e-4))


# ---------------------------------------------------------------------------------------------------- library level

def _clip_frames(root, c):
    fr = c.get('frames') or {}
    d = os.path.join(root, fr.get('dir', ''))
    if not fr.get('dir') or not os.path.isdir(d):
        return [], []
    names = sorted(n for n in os.listdir(d) if n.endswith('.jpg'))
    step = float(fr.get('step_s') or 1.0)
    # the moment each cached frame shows (ingest/media.py log_frame_times); a library made before those times were
    # exact keeps the old reading (i x step, one step early), as its frames' measurements were made with it
    times = fr.get('times') if fr.get('times_basis') == 'frame' else None
    if times and len(times) >= len(names):
        return [os.path.join(d, n) for n in names], [float(t) for t in times[:len(names)]]
    return [os.path.join(d, n) for n in names], [i * step for i in range(len(names))]


def _rtmd(root, c):
    r = (c.get('analysis') or {}).get('rtmd') or {}
    p = os.path.join(root, r['path']) if r.get('path') else None
    if not p or not os.path.exists(p):
        return None
    try:
        d = json.load(open(p))
    except (OSError, ValueError):
        return None
    dur = float(c['facts'].get('duration_s') or 0)
    if not d.get('packets') or dur <= 0:
        return None
    return d.get('series'), d['packets'] / dur


def solve_library(lib, root, groups, log=None):
    """lib: library dict; groups: [[clip ids of a lighting group, hero first]]. Returns {clip: track} for clips whose
    track does something, and a report (list of lines). Only S-Log3 clips with cached frames are considered."""
    clips = {c['id']: c for c in lib.get('clips', []) if 'facts' in c}
    report, tracks, feats_ref = [], {}, {}
    meas, feats_all = {}, {}
    skipped = []
    for cid, c in clips.items():
        if c['facts'].get('log', {}).get('gamma') != 'S-Log3':
            skipped.append(cid)        # S-Log2 / HLG / Rec.709: left as shot, and said so (README section 14)
            continue
        paths, times = _clip_frames(root, c)
        if not paths:
            continue
        settings = (c['facts'].get('camera') or {}).get('settings') or {}
        rt = _rtmd(root, c)
        auto, changes = kelvin_changes(*rt) if rt else (None, None)
        if auto is None and settings.get('wb_mode'):
            auto = str(settings['wb_mode']).lower().startswith('auto')
        feats = [features(load_code(p)) for p in paths]
        m = measure_track(feats, times, auto, changes)
        m['kelvin_ref'] = kelvin_at(rt[0], rt[1], m['t'][reference_index(m)]) if rt else None
        m['rt'] = rt
        meas[cid] = m
        feats_all[cid] = feats
        feats_ref[cid] = feats[reference_index(m)]
        report.append('%s: %d frames, %d steps accepted (%s), curve x %+.3f..%+.3f y %+.3f..%+.3f' % (
            cid, len(paths), m['accepted'], 'metadata' if changes is not None else 'no metadata' if auto is not False else 'fixed WB',
            min(m['sx']), max(m['sx']), min(m['sy']), max(m['sy'])))
    match = {}
    for g in groups:
        g = [c for c in g if c in meas]
        if len(g) < 2:
            continue
        hero = max(g, key=lambda c: len(meas[c]['t']))    # the group's hero: its longest shot (most of the film's time)
        # the group's white: the median of the bright near-neutral surfaces of every shot's own moment (most shots of
        # one light never moved: they carry the consensus, one drifting hero does not decide alone)
        ncs = [neutral_centre(feats_ref[c]) for c in g]
        ncs = [v for v in ncs if v is not None]
        nh = (float(np.median([v[0] for v in ncs])), float(np.median([v[1] for v in ncs]))) if len(ncs) >= 2 else None
        for cid in g:
            # first, the moment each take holds: the state of its own camera that agrees with the group
            old_ri = reference_index(meas[cid])
            ri, why = group_reference(meas[cid], feats_all[cid], feats_ref[hero], nh)
            if cid == hero and nh is None:
                ri = None
            if ri is not None and ri != old_ri:
                # the check (never the driver): the bright near-neutral surfaces must not move further from the group's
                nh = nh if nh is not None else neutral_centre(feats_ref[hero])
                no, nn = neutral_centre(feats_all[cid][old_ri]), neutral_centre(feats_all[cid][ri])
                if why.startswith('shared') and nh is not None and no is not None and nn is not None and \
                        math.hypot(nn[0] - nh[0], nn[1] - nh[1]) > math.hypot(no[0] - nh[0], no[1] - nh[1]) + 0.01:
                    report.append('%s: holds its own median moment (the neutral check disagrees with %s)' % (cid, why))
                else:
                    meas[cid]['ref_i'] = ri
                    feats_ref[cid] = feats_all[cid][ri]
                    rt = meas[cid].get('rt')
                    meas[cid]['kelvin_ref'] = kelvin_at(rt[0], rt[1], meas[cid]['t'][ri]) if rt else None
                    report.append('%s: holds the moment at %.0f s, closest to %s (%s)' % (cid, meas[cid]['t'][ri], hero, why))
        for cid in g:
            if cid == hero:
                continue
            kc, kh = meas[cid].get('kelvin_ref'), meas[hero].get('kelvin_ref')
            if kc is not None and kh is not None and kc == kh:
                # the camera recorded the same white balance at both reference moments: what differs is the scene
                continue
            dx, dy, conf = hist_offset(feats_ref[cid], feats_ref[hero], search=MATCH_MAX + 0.1)
            if conf < MATCH_MIN_CONF:
                report.append('%s: left alone against %s (shared content too small, %.2f)' % (cid, hero, conf))
                continue
            # dx, dy: how far the hero's distribution sits from this clip's: move this clip by the same, along the
            # auto-white-balance axis (what is across it is the scene), clamped
            ax, ay = AWB_AXIS
            k = (dx * ax + dy * ay) / (ax * ax + ay * ay)
            mv = (float(np.clip(k * ax, -MATCH_MAX, MATCH_MAX)), float(np.clip(k * ay, -MATCH_MAX, MATCH_MAX)))
            # the check (never the driver): the bright near-neutral surfaces of the two reference frames must not move
            # further apart
            nc, nh = neutral_centre(feats_ref[cid]), neutral_centre(feats_ref[hero])
            if nc is not None and nh is not None:
                before = math.hypot(nc[0] - nh[0], nc[1] - nh[1])
                after = math.hypot(nc[0] + mv[0] - nh[0], nc[1] + mv[1] - nh[1])
                if after > before + 0.01:
                    report.append('%s: left alone against %s (the neutral check disagrees: %.3f -> %.3f)' % (cid, hero, before, after))
                    continue
            match[cid] = mv
            report.append('%s -> %s: %+.3f %+.3f (confidence %.2f)' % (cid, hero, match[cid][0], match[cid][1], conf))
    for cid, m in meas.items():
        tr = make_track(m, match.get(cid, (0.0, 0.0)))
        if is_active(tr):
            tracks[cid] = tr
    if skipped:
        report.append('left as shot (not S-Log3): %s' % ', '.join(sorted(skipped)))
    return tracks, report


def groups_from_solver(grade_mod, clip_ids):
    """Lighting groups from grade.solve's last evidence: [[ids]] (hero: the first, i.e. the longest clip is not known
    here; the solver's group order is kept, so the hero is the group's first clip)."""
    ev = (getattr(grade_mod.solve, 'last', None) or {}).get('evidence') or {}
    by = {}
    for cid in clip_ids:
        # one light environment (grade.py light_environments: the camera's white-balance setting and the measured
        # chroma of the lit surfaces); older evidence has only the lighting group
        g = (ev.get(cid) or {}).get('environment') or (ev.get(cid) or {}).get('lighting_group')
        if g:
            by.setdefault(g, []).append(cid)
    return [sorted(v) for _, v in sorted(by.items())]


# ---------------------------------------------------------------------------------------------------- self-test

def _synthetic_scene(seed, h=180, w=320):
    """Scene-linear camera RGB reflectances x light: a few patches, some texture, grey card."""
    rng = np.random.default_rng(seed)
    img = np.zeros((h, w, 3))
    cols = rng.uniform(0.04, 0.7, (12, 3))
    cols[0] = [0.18, 0.18, 0.18]
    for i in range(12):
        y0, x0 = (i // 4) * (h // 3), (i % 4) * (w // 4)
        img[y0:y0 + h // 3, x0:x0 + w // 4] = cols[i]
    img *= 1.0 + 0.15 * rng.standard_normal((h, w, 1)).clip(-2, 2)
    return np.clip(img, 0.005, 3.0)


def lin_to_slog3(x):
    x = np.asarray(x, np.float64)
    return np.where(x >= 0.01125, (420 + np.log10((x + 0.01) / 0.19) * 261.5) / 1023, (x * (171.2102946929 - 95) / 0.01125 + 95) / 1023)


def synth_take(n=40, drift=None, light=None, seed=1, noise=0.003):
    """Frames (S-Log3 code) of a locked-off take; drift(t) -> (dx, dy) camera WB offset (log2), light(t, img) -> img."""
    rng = np.random.default_rng(seed + 100)
    base = _synthetic_scene(seed)
    out = []
    for t in range(n):
        img = base.copy()
        if light:
            img = light(t, img)
        dx, dy = drift(t) if drift else (0.0, 0.0)
        img[..., 0] *= 2.0 ** dx
        img[..., 2] *= 2.0 ** dy
        code = lin_to_slog3(img) + noise * rng.standard_normal(img.shape)
        out.append(np.clip(code, 0, 1))
    return out


def selftest():
    fails = []

    def check(cond, what, detail=''):
        print(('PASS ' if cond else 'FAIL ') + what + ('  -- ' + str(detail) if detail != '' else ''))
        if not cond:
            fails.append(what)

    # 1. a drift and a jump inside a take, with metadata telling where the camera moved
    def drift(t):
        if t < 10:
            return 0.0, 0.0
        if t < 15:                                  # slow AWB transition 10..15 s
            f = (t - 10) / 5.0
            return 0.12 * f, -0.20 * f
        if t < 28:
            return 0.12, -0.20
        return 0.12 - 0.08, -0.20 + 0.13            # a jump at 28 s
    fr = synth_take(40, drift)
    feats = [features(f) for f in fr]
    times = list(range(40))
    m = measure_track(feats, times, auto=True, changes=[12.0, 28.0])
    tr = make_track(m)
    true = np.array([drift(t) for t in times])
    ref = true[reference_index(m)]
    err = []
    for t in times:
        r, b = track_at(tr, t)
        err.append(max(abs((true[t][0] + r) - ref[0]), abs((true[t][1] + b) - ref[1])))
    err = np.array(err)
    check(np.percentile(err, 90) < 0.02 and err.max() < 0.06, 'drift and jump held to the reference (p90 < 0.02, max < 0.06 log2)',
          'p90 %.4f max %.4f, %d keyframes' % (np.percentile(err, 90), err.max(), len(tr['t'])))
    # same without metadata (deadband)
    m2 = measure_track(feats, times, auto=None, changes=None)
    tr2 = make_track(m2)
    err2 = np.array([max(abs(true[t][0] + track_at(tr2, t)[0] - true[reference_index(m2)][0]),
                         abs(true[t][1] + track_at(tr2, t)[1] - true[reference_index(m2)][1])) for t in times])
    check(np.percentile(err2, 90) < 0.03, 'without metadata the drift is still held (p90 < 0.03)', 'p90 %.4f max %.4f' % (np.percentile(err2, 90), err2.max()))

    # 2. a real light change (a lamp warming 35 % of the frame) is left alone
    def lamp(t, img):
        if t >= 20:
            k = min(1.0, (t - 20) / 4.0)
            img[:, :110, 0] *= 2.0 ** (0.4 * k)
            img[:, :110, 2] *= 2.0 ** (-0.5 * k)
        return img
    fr = synth_take(36, None, lamp, seed=3)
    m3 = measure_track([features(f) for f in fr], list(range(36)), auto=True, changes=None)
    tr3 = make_track(m3)
    worst = max(max(abs(v) for v in tr3['r']), max(abs(v) for v in tr3['b']))
    check(worst < 0.02, 'a lamp reaching part of the frame is not corrected (|correction| < 0.02)', '%.4f' % worst)
    # a sunset over the whole frame with metadata saying the camera did not move: left alone
    def sunset(t, img):
        img[..., 0] *= 2.0 ** (0.01 * t)
        img[..., 2] *= 2.0 ** (-0.015 * t)
        return img
    fr = synth_take(36, None, sunset, seed=4)
    m4 = measure_track([features(f) for f in fr], list(range(36)), auto=True, changes=[])
    check(not is_active(make_track(m4)), 'a whole-frame change of light while the camera held its white balance stays')
    # fixed white balance: nothing
    m5 = measure_track([features(f) for f in synth_take(10, drift)], list(range(10)), auto=False)
    check(not is_active(make_track(m5)), 'a fixed white balance gets no track')

    # 3. cross-clip: the same scene framed differently, the camera 0.15 / -0.22 apart
    a = synth_take(1, seed=5)[0]
    bimg = _synthetic_scene(5)[:, ::-1] * 1.3
    bimg[..., 0] *= 2.0 ** 0.15
    bimg[..., 2] *= 2.0 ** -0.22
    b = lin_to_slog3(bimg)
    dx, dy, conf = hist_offset(features(b), features(a), search=MATCH_MAX + 0.1)
    check(abs(dx + 0.15) < 0.02 and abs(dy - 0.22) < 0.02 and conf > MATCH_MIN_CONF, 'cross-clip match recovers -0.15 / +0.22 within 0.02',
          '%+.3f %+.3f conf %.2f' % (dx, dy, conf))

    # 3b. across the shots of one light (framed differently, each with a white surface): a take whose camera sat
    # +0.12 / -0.20 off the group for most of its length and settled to the group's white at 26 s holds the settled
    # moment (the group's), not its own median
    def white(t, img):
        img[:60, :80] *= 3.3                    # the grey card lit up to a bright white surface
        return img

    def late(t):
        return (0.12, -0.20) if t < 26 else (0.0, 0.0)
    others = [features(synth_take(1, None, white, seed=sd)[0]) for sd in (11, 12, 13)]
    fc = [features(f) for f in synth_take(40, late, white, seed=14)]
    mc = measure_track(fc, list(range(40)), auto=True, changes=[26.0])
    ncs = [neutral_centre(f) for f in others]
    nh = (float(np.median([v[0] for v in ncs])), float(np.median([v[1] for v in ncs])))
    ri, why = group_reference(mc, fc, others[0], nh)
    med = late(reference_index(mc))
    held = late(ri) if ri is not None else (9, 9)
    check(ri is not None and math.hypot(*held) < 0.03 and math.hypot(*med) > 0.1,
          'across shots of one light a take holds the moment that agrees with the group (not its own median)',
          'chosen %s at %s s: camera %+.2f %+.2f; median moment would be %+.2f %+.2f' % (why, ri, held[0], held[1], med[0], med[1]))
    # a take that never moved keeps its moment (nothing is invented)
    fs = [features(f) for f in synth_take(12, lambda t: (0.12, -0.20), white, seed=15)]
    ms = measure_track(fs, list(range(12)), auto=True, changes=[])
    check(group_reference(ms, fs, others[0], nh)[0] is None, 'a take whose camera never moved is not pulled to the group')

    # 3b. a hand-held pan over changing content, white balance never moved, no metadata: content is not white balance
    rng = np.random.default_rng(21)
    wide = np.concatenate([_synthetic_scene(s_) * rng.uniform(0.6, 1.6, 3) for s_ in (31, 32, 33, 34)], axis=1)
    pan = [np.clip(lin_to_slog3(wide[:, int(t * 26):int(t * 26) + 320]), 0, 1) for t in range(36)]
    mp = measure_track([features(f) for f in pan], list(range(36)), auto=True, changes=None)
    rng_p = max(np.ptp(mp['sx']), np.ptp(mp['sy']))
    a_, b_ = _synthetic_scene(41), _synthetic_scene(42) * np.array((1.3, 1.0, 0.7))
    wide = np.concatenate([a_, b_, a_[:, ::-1]], axis=1)
    for sp in (24, 40):            # a fast pan across a warmer wall: chance matches four frames apart
        pan = [np.clip(lin_to_slog3(wide[:, int(t * sp):int(t * sp) + 320]), 0, 1) for t in range(int((wide.shape[1] - 320) / sp))]
        mp = measure_track([features(f) for f in pan], list(range(len(pan))), auto=True, changes=None)
        rng_p = max(rng_p, np.ptp(mp['sx']), np.ptp(mp['sy']))
    check(rng_p < 0.03, 'a moving camera without metadata: new content is not read as white-balance drift (< 0.03)', '%.3f' % rng_p)

    # 4. the code offset is a gain in linear light
    lin = np.array([[0.3, 0.18, 0.9]])          # the +0.01 of S-Log3 makes it inexact in deep shadows only
    c0 = lin_to_slog3(lin)
    c1 = apply_code(c0, {'t': [0], 'r': [0.5], 'b': [-0.25], 'on': True}, 0)
    g = slog3_to_lin(c1) / lin
    check(abs(math.log2(g[0, 0]) - 0.5) < 0.03 and abs(math.log2(g[0, 2]) + 0.25) < 0.01 and abs(g[0, 1] - 1) < 1e-9,
          'the code offset is the gain in linear light', g.round(4).tolist())
    p = levels_params(0.03)
    check(abs((0.5 - p[0]) / (p[1] - p[0]) * (p[3] - p[2]) + p[2] - 0.53) < 1e-9, 'colorlevels parameters give out = in + d')
    print('%d failed' % len(fails))
    return 1 if fails else 0


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'selftest':
        sys.exit(selftest())
    print(__doc__)
