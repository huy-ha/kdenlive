#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Footage checks: small, independent checks that look at the shots of a cut and speak up quietly (README 18).

    checks.py run --film FILM.json --cache DIR --out OUT.json [--kinds match,shake,...] [--budget S]
    checks.py selftest

The editor (src/agent/checks.cpp) writes FILM.json (the shots of the open cut, in cut order) and keeps the ledger
(declined findings, preferences); this program only measures and proposes. It is pure with respect to the film: it
reads the footage READ ONLY, writes only into --cache, and returns findings.

FILM.json: {"fps": 25, "shots": [{"key": "12", "clipId": 12, "audioClipId": 13, "binId": "4", "label": "the swing",
            "path": "/abs/file.mov", "in_s": 0.0, "out_s": 6.2, "section": "3", "sectionName": "Picnic",
            "order": 0, "gainDb": 0.0, "grade": {...} | null, "width": 1920, "height": 1080, "srcFps": 25}]}

A check has one shape (CHECKS below): kind, what it looks at (needs: picture / motion / sound), its cost (cheap runs
in every pass; costly only when the pass has budget left, from cached measurements), and a function
check(shots, measures, ctx) -> [finding]. A finding:
  {id, kind, fingerprint, sentence, where, section, shots: [{clipId, binId, label}], confidence 0..1,
   numbers: {...}, evidence: {kind: "cut" | "motion" | "levels" | "frames", before, after, gif, rows},
   fix: {label, steps: [{tool, args}], undo: [{tool, args}]} | null}
fix.steps are tool calls run as ONE step of the artist's undo (setup.steps); fix.undo is the compensating operation
used when the fix was applied by itself ("Always do this").
"""
import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import colorsci as cs  # noqa: E402
import wbsteady  # noqa: E402  (the steady white balance, measured as the viewer shows it)

VERSION = 3
FFMPEG = os.environ.get('KDL_FFMPEG') or next((p for p in (os.path.expanduser('~/CraftRoot/bin/ffmpeg'), '/opt/homebrew/bin/ffmpeg')
                                               if os.path.exists(p)), 'ffmpeg')
MELT = os.environ.get('KDL_MELT') or os.path.expanduser('~/CraftRoot/bin/melt')

# ---- thresholds (the reasons are in README 18.3) -------------------------------------------------------------------
# match within a section: white balance in temp / tint steps of colorsci (one step = 0.002 u'v', about two MacAdam
# ellipses): two neutrals cut against each other read as different from about 2 steps; past 12 steps the light itself
# changed (a window, a lamp), which is not ours to "fix"
WB_NOTICE, WB_DELIBERATE = 2.0, 12.0
# exposure in stops: 0.2 st is visible at a cut on skin and grey; past 1.0 st it is a different light (or intended)
EXP_NOTICE, EXP_DELIBERATE = 0.2, 1.0
NEUTRAL_MIN_COVER = 0.02          # share of the picture that must be near-neutral to measure balance at all
# shake: jitter = camera path minus its 0.5 s smoothing, RMS in % of the frame width
SHAKE_STEADY, SHAKE_LIGHT_MAX = 0.08, 0.8   # below: steady (tripod, gimbal); above: too shaky for a light steadying
SHAKE_CROP_MAX = 6.0              # a light steadying may cost at most this much of the frame (% zoom)
# sound: the cut's level is the median of its shots (after their gains); apart = 3 LU or more
LEVEL_APART, LEVEL_JUMP, SILENT_LUFS = 3.0, 6.0, -45.0
TRUE_PEAK_CEIL = -1.0
# focus: the centre's detail (high / low frequency energy) against the section's sharpest shot
SOFT_RATIO, SOFT_SHARE = 0.55, 0.7
# clipping the base grade could recover (graded shots only: the camera's log file still holds the detail)
# (the grade engine rolls highlights off softly: its display never reaches 1.0; above 0.975 texture is flattened)
CLIP_DISP, CLIP_SHARE, CRUSH_DISP, CRUSH_SHARE = 0.975, 0.006, 0.012, 0.03


# [skin at the top] (item 42/43) unclipped camera values that a grade or look takes to within NEAR_WHITE_GAP of the
# file's own white. The white is measured, not assumed: the finished file's top is the headroom ceiling of a clipped
# neutral through the same grade (0.969-0.979 on real files), never 1.0 (a threshold tuned on a numpy preview, >= 0.97,
# counted nothing on real stills).
NEAR_WHITE_GAP = 0.03       # display code
UNCLIPPED_MARGIN = 0.077    # camera code under the clip (one stop) below which a value is 'unclipped'
NEAR_WHITE_SHARE = 0.04     # share of the sampled picture that makes it a warning (lamp-lit rooms under a clear look:
                            # 2 %; the look that put a face at the file's white: 8.5 %, C0102)


def file_white(grade, head=True):
    """The display code a clipped neutral reaches in the finished file (headroom applied) under this grade."""
    import render as R
    cc = float((grade or {}).get('clip_code', cs.DEFAULT_GRADE['clip_code']))
    w = np.clip(cs.grade_transform(np.full((1, 3), max(cc, 0.95)), grade), 0, 1)
    return float(R.headroom(w, head).max())


def near_white(code, grade, hold_e=None, head=True):
    """Unclipped camera values (largest channel at least UNCLIPPED_MARGIN under the clip) that the grade (look
    included) takes to within NEAR_WHITE_GAP of the file's white. code: (n, 3) camera samples; hold_e: per-sample
    exposure hold (stops) or None. Returns {'share', 'white', 'stops_under_clip' (median of those values), 'warn'}."""
    import render as R
    code = np.asarray(code, float).reshape(-1, 3)
    cc = float((grade or {}).get('clip_code', cs.DEFAULT_GRADE['clip_code']))
    unclipped = code.max(-1) < cc - UNCLIPPED_MARGIN
    if hold_e is not None and np.ptp(hold_e) > 1e-4:
        out = np.zeros_like(code)
        he = np.asarray(hold_e, float)
        for e in np.unique(np.round(he, 2)):
            m = np.round(he, 2) == e
            g = dict(grade, exposure=float(grade.get('exposure', 0.0)) + float(e))
            out[m] = cs.grade_transform(code[m], g)
    else:
        out = cs.grade_transform(code, grade)
    disp = R.headroom(np.clip(out, 0, 1), head)
    white = file_white(grade, head)
    top = unclipped & (disp.max(-1) >= white - NEAR_WHITE_GAP)
    share = float(top.mean())
    under = float(np.median((cc - code[top].max(-1)) / cs.SLOG3_STOP)) if top.any() else None
    warn = None
    if share >= NEAR_WHITE_SHARE:
        warn = ('%.1f %% of the picture is taken to within %d %% of white although the camera holds it %.1f stops under '
                'its clip (skin or a lit surface may look burnt)' % (share * 100, round(NEAR_WHITE_GAP * 100), under))
    return {'share': round(share, 5), 'white': round(white, 4), 'stops_under_clip': None if under is None else round(under, 2), 'warn': warn}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def _sha(*parts):
    return hashlib.sha1('|'.join(str(p) for p in parts).encode()).hexdigest()[:16]


def media_key(s):
    try:
        st = os.stat(s['path'])
        ident = (st.st_size, int(st.st_mtime))
    except OSError:
        ident = (0, 0)
    return _sha(s['path'], ident, round(float(s['in_s']), 3), round(float(s['out_s']), 3), VERSION)


# ---- decoding -------------------------------------------------------------------------------------------------------

def decode(path, start, dur, width, fps=None, grey=False, max_frames=None):
    """Frames of path[start, start+dur) at `width` (aspect kept, even height) as uint8 (n, h, w[, 3])."""
    vf = ['scale=%d:-2:flags=area' % width]
    if fps:
        vf.insert(0, 'fps=%g' % fps)
    cmd = [FFMPEG, '-nostdin', '-loglevel', 'error', '-ss', '%.3f' % start, '-t', '%.3f' % max(dur, 0.05), '-noautorotate', '-i', path,
           '-an', '-vf', ','.join(vf), '-f', 'rawvideo', '-pix_fmt', 'gray' if grey else 'rgb24']
    if max_frames:
        cmd += ['-frames:v', str(max_frames)]
    cmd.append('-')
    probe = subprocess.run([FFMPEG, '-nostdin', '-loglevel', 'error', '-ss', '%.3f' % start, '-noautorotate', '-i', path, '-an', '-vf',
                            'scale=%d:-2:flags=area' % width, '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                           capture_output=True)
    n1 = len(probe.stdout)
    if n1 == 0:
        return np.zeros((0, 2, width) if grey else (0, 2, width, 3), np.uint8)
    h = n1 // width
    raw = subprocess.run(cmd, capture_output=True).stdout
    c = 1 if grey else 3
    n = len(raw) // (h * width * c)
    a = np.frombuffer(raw[:n * h * width * c], np.uint8)
    return a.reshape((n, h, width) if grey else (n, h, width, c))


def save_png(path, rgb):
    from PIL import Image
    Image.fromarray(np.clip(np.asarray(rgb), 0, 255).astype(np.uint8)).save(path)
    return path


# ---- measurements (cached per shot range) ---------------------------------------------------------------------------

M709 = cs.rgb_to_xyz_matrix(((0.64, 0.33), (0.30, 0.60), (0.15, 0.06)))


def display_of(code, grade):
    """Display code values of camera code values under the shot's current grade (None: the file is display-referred)."""
    if not grade:
        return code
    return np.clip(cs.grade_transform(code, grade), 0.0, 1.0)


def neutral_uv(disp):
    """u'v' of the near-neutral, mid-luminance part of a display picture, and its share of the picture."""
    lin = cs.bt1886_decode(disp.reshape(-1, 3))
    y = lin @ np.array([0.2126, 0.7152, 0.0722])
    mx, mn = lin.max(1), lin.min(1)
    sat = (mx - mn) / np.maximum(mx, 1e-6)
    sel = (sat < 0.25) & (y > 0.02) & (y < 0.8)
    if sel.mean() < 1e-4:
        return None, 0.0
    xyz = lin[sel].mean(0) @ M709.T
    d = xyz[0] + 15 * xyz[1] + 3 * xyz[2]
    return np.array([4 * xyz[0] / d, 9 * xyz[1] / d]), float(sel.mean())


def picture_stats(disp):
    lin = cs.bt1886_decode(disp)
    y = lin @ np.array([0.2126, 0.7152, 0.0722])
    yc = disp @ np.array([0.2126, 0.7152, 0.0722])
    uv, cover = neutral_uv(disp)
    return {'stops': float(np.log2(max(float(np.median(y)), 1e-5) / 0.18)), 'black': float(np.percentile(yc, 2)),
            'white': float(np.percentile(yc, 98)), 'clip': float((disp.max(-1) >= CLIP_DISP).mean()),
            'crush': float((yc <= CRUSH_DISP).mean()), 'uv': None if uv is None else [float(uv[0]), float(uv[1])], 'cover': cover}


def sharpness(grey):
    """High / low frequency energy of the centre half of a grey picture (the subject is usually there)."""
    h, w = grey.shape
    c = grey[h // 4:3 * h // 4, w // 4:3 * w // 4].astype(np.float32) / 255.0
    hf = float(np.mean(np.diff(c, axis=1)[:-1] ** 2 + np.diff(c, axis=0)[:, :-1] ** 2))
    c4 = c[::4, ::4]
    lf = float(np.mean(np.diff(c4, axis=1)[:-1] ** 2 + np.diff(c4, axis=0)[:, :-1] ** 2)) + 1e-6
    return hf / lf


def measure_picture(s, cache):
    dur = max(0.1, s['out_s'] - s['in_s'])
    n = int(min(16, max(4, dur * 2)))
    frames = decode(s['path'], s['in_s'], dur, 320, fps=n / dur, max_frames=n)
    if not len(frames):
        return None
    d = os.path.join(cache, 'frames', media_key(s))
    os.makedirs(d, exist_ok=True)
    first = decode(s['path'], s['in_s'], 0.2, 320, max_frames=1)
    last = decode(s['path'], max(s['in_s'], s['out_s'] - 0.25), 0.25, 320)
    np.save(os.path.join(d, 'first.npy'), first[0] if len(first) else frames[0])
    np.save(os.path.join(d, 'last.npy'), last[-1] if len(last) else frames[-1])
    per = []
    track = (s.get('grade') or {}).get('wb_track')
    for i, f in enumerate(frames):
        code = f.astype(np.float64) / 255.0
        if track:   # the steady white balance (grade.steady) in front of the grade, as the viewer and the export show it
            code = wbsteady.apply_code(code, track, s['in_s'] + (i + 0.5) * dur / max(1, len(frames)))
        hold = (s.get('grade') or {}).get('exposure_hold')
        if hold:    # the exposure hold (grade.hold), likewise: one code offset on R, G and B
            import exposurehold
            code = np.clip(code + wbsteady.STOP_CODE * exposurehold.e_at(hold, s['in_s'] + (i + 0.5) * dur / max(1, len(frames))), 0.0, 1.0)
        st = picture_stats(display_of(code, s.get('grade')))
        grey = (f.astype(np.float32) @ np.array([0.2126, 0.7152, 0.0722], np.float32))
        st['sharp'] = sharpness(grey)
        st['src_max'] = float(np.percentile(code.max(-1), 99.5))
        st['src_black_detail'] = float(np.std(code[code.max(-1) < 0.2])) if (code.max(-1) < 0.2).any() else 0.0
        per.append(st)
    uvs = [p['uv'] for p in per if p['uv'] is not None and p['cover'] >= NEUTRAL_MIN_COVER]
    agg = {k: float(np.median([p[k] for p in per])) for k in ('stops', 'black', 'white', 'clip', 'crush', 'cover', 'src_max')}
    agg['uv'] = np.median(np.array(uvs), 0).tolist() if uvs else None
    agg['uv_spread'] = float(np.max(np.linalg.norm(np.array(uvs) - np.median(np.array(uvs), 0), axis=1)) / cs.WHITE_STEP_UV) if len(uvs) > 1 else 0.0
    agg['sharp'] = [p['sharp'] for p in per]
    agg['clip_frames'] = float(np.mean([p['clip'] >= CLIP_SHARE for p in per]))
    agg['crush_frames'] = float(np.mean([p['crush'] >= CRUSH_SHARE for p in per]))
    agg['frames_dir'] = d
    return agg


def _phase_shift(a, b, win):
    F = np.fft.rfft2(a * win)
    G = np.fft.rfft2(b * win)
    R = F * np.conj(G)
    R /= np.abs(R) + 1e-9
    r = np.fft.irfft2(R, s=a.shape)
    i, j = np.unravel_index(int(np.argmax(r)), r.shape)
    h, w = r.shape

    def sub(c, m, p):
        den = m - 2 * c + p
        return 0.0 if abs(den) < 1e-12 else 0.5 * (m - p) / den
    dy = i + sub(r[i, j], r[(i - 1) % h, j], r[(i + 1) % h, j])
    dx = j + sub(r[i, j], r[i, (j - 1) % w], r[i, (j + 1) % w])
    if dy > h / 2:
        dy -= h
    if dx > w / 2:
        dx -= w
    return dx, dy, float(r[i, j])


def _smooth(x, sigma):
    if sigma < 0.5 or len(x) < 3:
        return x.copy()
    r = int(3 * sigma)
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    # point reflection at both ends keeps a straight path (a pan) straight, so a pan leaves no false jitter at the ends
    if len(x) > r:
        p = np.concatenate([2 * x[0] - x[r:0:-1], x, 2 * x[-1] - x[-2:-r - 2:-1]])
    else:
        p = np.pad(x, r, mode='edge')
    return np.convolve(p, k, mode='valid')


def measure_motion(s, cache):
    """Camera path from phase correlation of consecutive frames (256 px grey, the file's rate up to 30/s, at most 20 s
    of the shot in three windows) -> jitter (path minus its 0.5 s smoothing) and the speed of the smooth path."""
    dur = max(0.1, s['out_s'] - s['in_s'])
    fps = float(min(s.get('srcFps') or 25.0, 30.0))
    windows = [(s['in_s'], dur)] if dur <= 20 else [(s['in_s'] + f * (dur - 6.5), 6.5) for f in (0.05, 0.5, 0.95)]
    W = 256
    jit, speed, series = [], [], []
    for start, d in windows:
        fr = decode(s['path'], start, d, W, fps=fps, grey=True)
        if len(fr) < 6:
            continue
        h, w = fr.shape[1:]
        win = np.outer(np.hanning(h), np.hanning(w))
        dx, dy = [0.0], [0.0]
        for a, b in zip(fr[:-1], fr[1:]):
            x, y, _ = _phase_shift(a.astype(np.float64), b.astype(np.float64), win)
            dx.append(-x)
            dy.append(-y)
        px, py = np.cumsum(dx) * 100.0 / w, np.cumsum(dy) * 100.0 / w       # % of the frame width
        sx, sy = _smooth(px, 0.5 * fps), _smooth(py, 0.5 * fps)
        jx, jy = px - sx, py - sy
        jit.append(np.hypot(jx, jy))
        speed.append(np.hypot(np.diff(sx), np.diff(sy)) * fps)
        series.append({'start': start, 'fps': fps, 'j': np.hypot(jx, jy).tolist(), 'jx': jx.tolist(), 'jy': jy.tolist()})
    if not jit:
        return None
    allj = np.concatenate(jit)
    # the worst two seconds (for the preview)
    best, best_t = -1.0, s['in_s']
    for se in series:
        j = np.array(se['j'])
        n = int(2 * se['fps'])
        for i in range(0, max(1, len(j) - n + 1), max(1, n // 4)):
            v = float(np.sqrt(np.mean(j[i:i + n] ** 2)))
            if v > best:
                best, best_t = v, se['start'] + i / se['fps']
    return {'jitter_rms_pct': float(np.sqrt(np.mean(allj ** 2))), 'jitter_p99_pct': float(np.percentile(allj, 99)),
            'pan_pct_s': float(np.median(np.concatenate(speed))) if speed else 0.0, 'worst_start_s': best_t,
            'worst_rms_pct': best, 'fps': fps}


def measure_sound(s, cache):
    dur = max(0.1, s['out_s'] - s['in_s'])
    cmd = [FFMPEG, '-nostdin', '-hide_banner', '-nostats', '-ss', '%.3f' % s['in_s'], '-t', '%.3f' % dur, '-noautorotate', '-i', s['path'],
           '-vn', '-map', '0:a:0?', '-af', 'ebur128=peak=true:framelog=info', '-f', 'null', '-']
    t = subprocess.run(cmd, capture_output=True).stderr.decode('utf8', 'replace')
    if 'Summary:' not in t:
        return None
    summ = t[t.rfind('Summary:'):]

    def g(p):
        m = re.findall(p, summ)
        try:
            return float(m[-1]) if m else None
        except ValueError:
            return None
    mom = [(-120.0 if m == '-inf' else float(m)) for m in re.findall(r'Parsed_ebur128.* M:\s*(-?[\d.]+|-inf)', t[:len(t) - len(summ)])]
    # clipped runs: three or more samples in a row at full scale (48 kHz mono float)
    raw = subprocess.run([FFMPEG, '-nostdin', '-loglevel', 'error', '-ss', '%.3f' % s['in_s'], '-t', '%.3f' % min(dur, 600), '-noautorotate', '-i', s['path'],
                          '-vn', '-map', '0:a:0?', '-ac', '1', '-ar', '48000', '-f', 'f32le', '-'], capture_output=True).stdout
    x = np.abs(np.frombuffer(raw, np.float32)) if raw else np.zeros(0, np.float32)
    hot = x >= 0.999
    runs = 0
    if hot.any():
        e = np.diff(np.concatenate([[0], hot.astype(np.int8), [0]]))
        st, en = np.where(e == 1)[0], np.where(e == -1)[0]
        runs = int(np.sum((en - st) >= 3))
    edge = lambda v: float(np.median(v)) if len(v) else None   # noqa: E731
    return {'lufs': g(r'I:\s+(-?[\d.]+) LUFS'), 'lra': g(r'LRA:\s+([\d.]+) LU'), 'peak': g(r'Peak:\s+(-?[\d.]+|-inf) dBFS'),
            'clipped_runs': runs, 'head_lufs': edge([m for m in mom[4:14] if m > -70]), 'tail_lufs': edge([m for m in mom[-10:] if m > -70])}


MEASURES = {'picture': measure_picture, 'motion': measure_motion, 'sound': measure_sound,
            'noise': lambda s, cache: measure_noise(s, cache)}   # [denoise] defined below


def measured(s, what, cache, stats):
    # the picture is measured under the shot's grade and steady white balance: a change of either is a new measurement
    gk = _sha(json.dumps(s.get('grade') or {}, sort_keys=True)) if what == 'picture' else ''
    p = os.path.join(cache, 'measure', '%s.%s%s.json' % (media_key(s), what, '.' + gk if gk else ''))
    if os.path.exists(p):
        stats['cached'] += 1
        with open(p) as f:
            return json.load(f)
    t = time.time()
    try:
        v = MEASURES[what](s, cache)
    except Exception as e:  # a shot that cannot be read is skipped, never fatal to the pass
        log('measure %s failed: %s' % (what, e))
        v = None
    stats['measured'] += 1
    stats['seconds'][what] = stats['seconds'].get(what, 0.0) + time.time() - t
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w') as f:
        json.dump(v, f)
    return v


# ---- helpers for findings -----------------------------------------------------------------------------------------

def named(s):
    """The shot as the artist reads it: its caption in quotes, or "shot 3"."""
    lab = s.get('label') or 'a shot'
    return '“%s”' % lab if s.get('captioned') else lab


DONE = {'match': 'Matched %s to the shots around it.', 'shake': 'Steadied %s a little.',
        'levels': 'Evened the sound of %s.', 'clipping': 'Brought back the detail in %s.'}


def cap(t):
    return t[:1].upper() + t[1:]


def shot_ref(s):
    return {'clipId': s['clipId'], 'binId': s['binId'], 'label': s.get('label') or 'a shot'}


def finding(kind, shots, sentence, numbers, confidence, evidence, fix, salt=''):
    keys = sorted(str(s['binId']) + '@%.2f-%.2f' % (s['in_s'], s['out_s']) for s in shots)
    media = sorted(media_key(s) for s in shots)
    return {'id': kind + '-' + _sha(kind, keys, salt)[:10], 'kind': kind, 'fingerprint': _sha(kind, media, salt),
            'sentence': sentence, 'where': shots[0].get('sectionName') or '', 'section': shots[0].get('section'),
            'shots': [shot_ref(s) for s in shots], 'confidence': round(float(confidence), 2),
            'numbers': numbers, 'evidence': evidence, 'fix': fix,
            'done': cap(DONE[kind] % named(shots[-1])) if fix and kind in DONE else ''}


def side_by_side(a, b, gap=4):
    h = min(a.shape[0], b.shape[0])
    a, b = a[:h], b[:h]
    return np.concatenate([a, np.full((h, gap, 3), 18, np.uint8), b], 1)


def display_white_matrix(temp, tint, exposure):
    """The grade engine's white trim (a working-space matrix) expressed on linear Rec.709 display light (the grade of a
    display-referred file, gamma 'Rec.709': colorsci.display_trim_matrix, the one implementation)."""
    return cs.display_trim_matrix(temp, tint, exposure)


def apply_matrix_display(code, m):
    return cs.display_trim(code, m)


def sections(shots):
    out = {}
    for s in shots:
        out.setdefault(s.get('section') or '', []).append(s)
    return out


# ---- the checks -------------------------------------------------------------------------------------------------

def check_match(shots, M, ctx):
    """Inside one section, a shot whose white balance or exposure sits slightly apart from the others (measured on the
    near-neutral parts of the picture, under each shot's current grade), corrected to the section's median."""
    out = []
    for sec, group in sections(shots).items():
        pics = [(s, M[s['key']].get('picture')) for s in group if M[s['key']].get('picture')]
        if len(pics) < 2:
            continue
        for i, (s, p) in enumerate(pics):
            # the section's reference is its median shot (the shot itself included: with three shots the odd one is the
            # one apart); with two shots nobody can tell which is off, so the second is matched to the first
            if len(pics) == 2:
                if i == 0:
                    continue
                others = [pics[0][1]]
            else:
                others = [q for _, q in pics]
            ref_stops = float(np.median([q['stops'] for q in others]))
            d_exp = p['stops'] - ref_stops
            temp = tint = 0.0
            wb_conf = 0.0
            ref_uvs = [q['uv'] for q in others if q['uv'] is not None and q['cover'] >= NEUTRAL_MIN_COVER]
            if p['uv'] is not None and p['cover'] >= NEUTRAL_MIN_COVER and ref_uvs:
                duv = np.array(p['uv']) - np.median(np.array(ref_uvs), 0)
                # steps along / across the daylight locus; the correction is the opposite
                temp = float(duv @ cs.WARM_AXIS) / cs.WHITE_STEP_UV
                tint = float(duv @ cs.MAGENTA_AXIS) / cs.WHITE_STEP_UV
                wb_conf = min(1.0, p['cover'] / 0.1) * (1.0 if p['uv_spread'] < 3 else 0.6)
            wb = math.hypot(temp, tint)
            wb_off = WB_NOTICE <= wb <= WB_DELIBERATE and wb_conf > 0.2
            exp_off = EXP_NOTICE <= abs(d_exp) <= EXP_DELIBERATE
            if abs(d_exp) > EXP_DELIBERATE or wb > WB_DELIBERATE:
                continue        # a different light: deliberate, not a mismatch
            if not (wb_off or exp_off):
                continue
            corr = {'temp': round(-temp, 1) if wb_off else 0.0, 'tint': round(-tint, 1) if wb_off else 0.0,
                    'exposure': round(-d_exp, 2) if exp_off else 0.0}
            # evidence at the cut: the neighbour in the section (the shot before it in the cut, else after) beside it
            pos = group.index(s)
            nb = group[pos - 1] if pos > 0 else group[pos + 1] if pos + 1 < len(group) else None
            ev = {'kind': 'cut'}
            if nb is not None and M[nb['key']].get('picture'):
                a_last = np.load(os.path.join(M[nb['key']]['picture']['frames_dir'], 'last.npy' if pos > 0 else 'first.npy'))
                b_first = np.load(os.path.join(p['frames_dir'], 'first.npy' if pos > 0 else 'last.npy'))
                show = lambda f, sh, g: (display_of(f.astype(np.float64) / 255.0, g) * 255.0 + 0.5).astype(np.uint8)  # noqa: E731
                a_img = show(a_last, nb, nb.get('grade'))
                b_now = show(b_first, s, s.get('grade'))
                if s.get('grade'):
                    g2 = dict(s['grade'])
                    for k in ('temp', 'tint', 'exposure'):
                        g2[k] = float(g2.get(k, 0.0)) + corr[k]
                    b_after = show(b_first, s, g2)
                else:
                    m = display_white_matrix(corr['temp'], corr['tint'], corr['exposure'])
                    b_after = (apply_matrix_display(b_first.astype(np.float64) / 255.0, m) * 255 + 0.5).astype(np.uint8)
                d = os.path.join(ctx['cache'], 'evidence')
                os.makedirs(d, exist_ok=True)
                k = _sha('match', s['key'], corr, VERSION)
                order = (lambda x, y: side_by_side(x, y)) if pos > 0 else (lambda x, y: side_by_side(y, x))
                ev.update({'before': save_png(os.path.join(d, k + '-before.png'), order(a_img, b_now)),
                           'after': save_png(os.path.join(d, k + '-after.png'), order(a_img, b_after)),
                           'neighbour': shot_ref(nb), 'side': 'after' if pos > 0 else 'before'})
            if s.get('grade'):
                steps = [{'tool': 'grade.set', 'args': {'clipIds': [s['clipId']], 'offset': {k: v for k, v in corr.items() if v}, 'label': 'Match a shot'}}]
                undo = [{'tool': 'grade.set', 'args': {'clipIds': [s['clipId']], 'offset': {k: -v for k, v in corr.items() if v}, 'label': 'Match a shot'}}]
            else:
                # a display-referred file: the same grade tool, its grade a white and exposure trim (gamma 'Rec.709');
                # undone by taking that grade away again (README 18.3)
                steps = [{'tool': 'grade.set', 'args': {'clipIds': [s['clipId']], 'grade': {'gamma': 'Rec.709'},
                                                        'offset': {k: v for k, v in corr.items() if v}, 'label': 'Match a shot'}}]
                undo = [{'tool': 'grade.remove', 'args': {'clipIds': [s['clipId']]}}]
            what = []
            if wb_off:
                what.append('a little %s' % ('warmer' if temp > 0 else 'cooler') if abs(temp) >= abs(tint) else
                            'a little %s' % ('pinker' if tint > 0 else 'greener'))
            if exp_off:
                what.append('a touch %s' % ('brighter' if d_exp > 0 else 'darker'))
            sentence = cap('in %s, the picture is %s than in the shots around it.' % (named(s), ' and '.join(what)))
            conf = max(wb_conf if wb_off else 0.0, min(1.0, abs(d_exp) / 0.4) if exp_off else 0.0)
            out.append(finding('match', [s], sentence,
                               {'temp': round(temp, 1), 'tint': round(tint, 1), 'exposure': round(d_exp, 2),
                                'black': round(p['black'] - float(np.median([q['black'] for q in others])), 3),
                                'correction': corr, 'neutralCover': round(p['cover'], 3), 'sectionShots': len(pics)},
                               conf, ev, {'label': 'Match it', 'steps': steps, 'undo': undo}))
    return out


def stabilise_preview(s, mo, ctx, smoothing, zoom):
    """vid.stab analysis of the shot (the stabiliser this editor applies) and a before / after GIF of its worst two
    seconds; returns (trf path, gif path) or (trf, None)."""
    d = os.path.join(ctx['cache'], 'steady', media_key(s))
    os.makedirs(d, exist_ok=True)
    trf = os.path.join(d, 'shot.trf')
    mlt = os.path.join(d, 'shot.mlt')
    env = dict(os.environ)
    root = os.path.dirname(os.path.dirname(MELT))
    if os.path.isdir(os.path.join(root, 'plugins', 'mlt')):
        env.setdefault('MLT_REPOSITORY', os.path.join(root, 'plugins', 'mlt'))
        env.setdefault('MLT_DATA', os.path.join(root, 'share', 'mlt'))
        env.setdefault('MLT_PROFILES_PATH', os.path.join(root, 'share', 'mlt', 'profiles'))
    fps = float(s.get('srcFps') or 25.0)
    fin, fout = int(round(s['in_s'] * fps)), int(round(s['out_s'] * fps)) - 1
    if not os.path.exists(mlt):
        r = subprocess.run([MELT, '-loglevel', 'error', 'avformat:' + s['path'], 'in=%d' % fin, 'out=%d' % fout, '-attach', 'vidstab',
                            'shakiness=4', 'accuracy=8', 'smoothing=%d' % smoothing, 'optzoom=1', 'crop=0', 'filename=' + trf,
                            '-consumer', 'xml:' + mlt, 'all=1'], capture_output=True, env=env, timeout=1800)
        if r.returncode != 0 or not os.path.exists(trf):
            log('vidstab analysis failed: %s' % r.stderr[-300:])
            return None, None
    gif = os.path.join(d, 'preview.gif')
    if not os.path.exists(gif):
        a = int(round((mo['worst_start_s'] - s['in_s']) * fps))
        b = a + int(2 * fps)
        stab = os.path.join(d, 'stab.mp4')
        subprocess.run([MELT, '-loglevel', 'error', mlt, 'in=%d' % a, 'out=%d' % b, '-consumer', 'avformat:' + stab,
                        'vcodec=libx264', 'an=1', 'width=640', 'height=360'], capture_output=True, env=env, timeout=600)
        if os.path.exists(stab):
            subprocess.run([FFMPEG, '-nostdin', '-loglevel', 'error', '-y', '-ss', '%.3f' % mo['worst_start_s'], '-t', '2', '-noautorotate', '-i', s['path'],
                            '-i', stab, '-filter_complex',
                            '[0:v]fps=10,scale=240:-2[a];[1:v]fps=10,scale=240:-2[b];[a][b]hstack=inputs=2,split[x][y];[x]palettegen[p];[y][p]paletteuse',
                            '-loop', '0', gif], capture_output=True, timeout=600)
            os.remove(stab)
    return trf, gif if os.path.exists(gif) else None


def check_shake(shots, M, ctx):
    out = []
    for s in shots:
        mo = M[s['key']].get('motion')
        if not mo:
            continue
        j = mo['jitter_rms_pct']
        if j < SHAKE_STEADY or j > SHAKE_LIGHT_MAX:
            continue
        # crop: the stabiliser zooms so that its largest correction stays inside the frame (both sides)
        crop = round(min(2.2 * mo['jitter_p99_pct'] + 0.5, 20.0), 1)
        if crop > SHAKE_CROP_MAX:
            continue
        smoothing = 12 if j < 0.3 else 18      # frames of the low-pass: gentle, a hand-held feel stays
        ev = {'kind': 'motion', 'worstStart': round(mo['worst_start_s'] - s['in_s'], 2)}
        steps = undo = None
        trf = gif = None
        if ctx.get('costly'):
            trf, gif = stabilise_preview(s, mo, ctx, smoothing, crop)
        if gif:
            ev['gif'] = gif
        if trf:
            steps = [{'tool': 'checks.set_effect', 'args': {'clipId': s['clipId'], 'effect': 'vidstab', 'tag': 'check-steady',
                                                             'params': {'results': trf, 'smoothing': str(smoothing), 'optzoom': '1',
                                                                        'crop': '0', 'shakiness': '4', 'reload': '1'}}}]
            undo = [{'tool': 'checks.remove_effect', 'args': {'clipId': s['clipId'], 'effect': 'vidstab', 'tag': 'check-steady'}}]
        sentence = cap('in %s, the camera has a little hand-held shake; a light steadying would calm it.' % named(s))
        out.append(finding('shake', [s], sentence,
                           {'jitterPct': round(j, 3), 'jitterP99Pct': round(mo['jitter_p99_pct'], 3), 'panPctPerS': round(mo['pan_pct_s'], 2),
                            'cropPct': crop, 'smoothingFrames': smoothing},
                           min(1.0, 0.5 + (j - SHAKE_STEADY) / 0.4), ev,
                           {'label': 'Steady it a little', 'steps': steps, 'undo': undo} if steps else None))
    return out


def check_levels(shots, M, ctx):
    out = []
    snd = [(s, M[s['key']].get('sound')) for s in shots if s.get('audioClipId') is not None and M[s['key']].get('sound')]
    snd = [(s, a) for s, a in snd if a.get('lufs') is not None]
    if not snd:
        return out
    eff = {s['key']: a['lufs'] + float(s.get('gainDb') or 0.0) for s, a in snd if a['lufs'] > SILENT_LUFS}
    if eff:
        median = float(np.median(list(eff.values())))
        for s, a in snd:
            g0 = float(s.get('gainDb') or 0.0)
            if a['lufs'] <= SILENT_LUFS:
                out.append(finding('levels', [s], cap('in %s, there is almost no sound.' % named(s)),
                                   {'lufs': a['lufs'], 'gainDb': g0}, 0.9, {'kind': 'levels', 'rows': [{'label': s.get('label'), 'before': a['lufs'] + g0, 'after': a['lufs'] + g0}]}, None, salt='silent'))
                continue
            if a.get('clipped_runs', 0) >= 3:
                out.append(finding('levels', [s], cap('in %s, the sound is distorted in %d places; changing the level cannot repair that.' % (named(s), a['clipped_runs'])),
                                   {'clippedRuns': a['clipped_runs'], 'peak': a.get('peak')}, 0.8, {'kind': 'levels'}, None, salt='clipped'))
            d = eff[s['key']] - median
            if abs(d) < LEVEL_APART or len(eff) < 2:
                continue
            g1 = round(g0 - d, 1)
            if a.get('peak') is not None and a['peak'] + g1 > TRUE_PEAK_CEIL:
                g1 = round(TRUE_PEAK_CEIL - a['peak'], 1)
            if abs(g1 - g0) < 1.0:
                continue
            sentence = cap('in %s, the sound is %s than in the rest of the cut.' % (named(s), 'louder' if d > 0 else 'quieter'))
            out.append(finding('levels', [s], sentence,
                               {'lufs': round(a['lufs'], 1), 'gainBefore': g0, 'gainAfter': g1, 'cutLevel': round(median, 1),
                                'before': round(a['lufs'] + g0, 1), 'after': round(a['lufs'] + g1, 1)},
                               min(1.0, abs(d) / 6.0), {'kind': 'levels', 'rows': [{'label': s.get('label'), 'before': round(a['lufs'] + g0, 1), 'after': round(a['lufs'] + g1, 1), 'cut': round(median, 1)}]},
                               {'label': 'Even the levels', 'steps': [{'tool': 'audio.set_gain', 'args': {'clipId': s['audioClipId'], 'db': g1}}],
                                'undo': [{'tool': 'audio.set_gain', 'args': {'clipId': s['audioClipId'], 'db': g0}}]}))
        # a jump at a cut between shots whose overall levels agree
        order = [s for s, a in snd]
        for x, y in zip(order[:-1], order[1:]):
            ax, ay = M[x['key']]['sound'], M[y['key']]['sound']
            if ax.get('tail_lufs') is None or ay.get('head_lufs') is None:
                continue
            if abs(eff.get(x['key'], -99) - eff.get(y['key'], 99)) >= LEVEL_APART:
                continue            # already a finding of its own
            jump = (ay['head_lufs'] + float(y.get('gainDb') or 0)) - (ax['tail_lufs'] + float(x.get('gainDb') or 0))
            if abs(jump) >= LEVEL_JUMP:
                out.append(finding('levels', [x, y], 'The sound jumps %s at the cut into %s.' % ('up' if jump > 0 else 'down', named(y)),
                                   {'jumpLu': round(jump, 1)}, min(1.0, abs(jump) / 10.0), {'kind': 'levels'}, None, salt='jump'))
    return out


def check_focus(shots, M, ctx):
    out = []
    for sec, group in sections(shots).items():
        pics = [(s, M[s['key']].get('picture')) for s in group if M[s['key']].get('picture')]
        if len(pics) < 2:
            continue
        best = max(float(np.median(p['sharp'])) for _, p in pics)
        if best <= 0:
            continue
        for s, p in pics:
            mo = M[s['key']].get('motion') or {}
            if mo.get('pan_pct_s', 0) > 8:      # moving fast: blur is motion, not focus
                continue
            share = float(np.mean([v / best < SOFT_RATIO for v in p['sharp']]))
            if share >= SOFT_SHARE:
                out.append(finding('focus', [s], cap('in %s, the subject looks soft for most of the shot.' % named(s)),
                                   {'detailRatio': round(float(np.median(p['sharp'])) / best, 2), 'softShare': round(share, 2)},
                                   min(1.0, share), {'kind': 'frames', 'frame': None}, None))
    return out


def check_clipping(shots, M, ctx):
    out = []
    for s in shots:
        p = M[s['key']].get('picture')
        if not p or not s.get('grade'):
            continue            # a display-referred file holds no more than it shows: nothing to recover
        g = s['grade']
        clip_code = float(g.get('clip_code', 0.875))
        hi = p['clip_frames'] >= 0.5 and p['src_max'] < clip_code - 0.01
        lo = p['crush_frames'] >= 0.5
        first = None
        if not (hi or lo):
            # [skin at the top] nothing clips, but unclipped camera values (a face beside a lamp) reach the file's white
            first = np.load(os.path.join(p['frames_dir'], 'first.npy')).astype(np.float64) / 255.0
            nw = near_white(first.reshape(-1, 3)[::7], g)
            if not nw['warn']:
                continue
            for h in (-0.3, -0.6, -0.9):
                if not near_white(first.reshape(-1, 3)[::7], dict(g, highlights=float(g.get('highlights', 0.0)) + h))['warn']:
                    out.append(finding('clipping', [s], cap('in %s, %s.' % (named(s), nw['warn'])), dict(nw, offset={'highlights': h}), 0.6,
                                       {'kind': 'frames'},
                                       {'label': 'Give it room', 'steps': [{'tool': 'grade.set', 'args': {'clipIds': [s['clipId']], 'offset': {'highlights': h}, 'label': 'Room at the top'}}],
                                        'undo': [{'tool': 'grade.set', 'args': {'clipIds': [s['clipId']], 'offset': {'highlights': -h}, 'label': 'Room at the top'}}]},
                                       salt='nearwhite'))
                    break
            continue
        first = np.load(os.path.join(p['frames_dir'], 'first.npy')).astype(np.float64) / 255.0
        offset = {}
        if hi:
            for h in (-0.3, -0.6, -0.9, -1.2):
                g2 = dict(g, highlights=float(g.get('highlights', 0.0)) + h)
                if picture_stats(display_of(first, g2))['clip'] < CLIP_SHARE / 2:
                    offset['highlights'] = h
                    break
        if lo:
            for sh in (0.2, 0.4, 0.6):
                g2 = dict(g, shadows=float(g.get('shadows', 0.0)) + sh)
                if picture_stats(display_of(first, g2))['crush'] < CRUSH_SHARE / 2:
                    offset['shadows'] = sh
                    break
        if not offset:
            continue
        d = os.path.join(ctx['cache'], 'evidence')
        os.makedirs(d, exist_ok=True)
        g2 = dict(g)
        for k, v in offset.items():
            g2[k] = float(g.get(k, 0.0)) + v
        k = _sha('clip', s['key'], offset)
        ev = {'kind': 'frames', 'before': save_png(os.path.join(d, k + '-before.png'), (display_of(first, g) * 255 + .5).astype(np.uint8)),
              'after': save_png(os.path.join(d, k + '-after.png'), (display_of(first, g2) * 255 + .5).astype(np.uint8))}
        what = ' and '.join((['the brightest parts are blown out'] if 'highlights' in offset else []) + (['the shadows are crushed'] if 'shadows' in offset else []))
        out.append(finding('clipping', [s], cap('in %s, %s, but the camera kept the detail.' % (named(s), what)),
                           {'clipShare': round(p['clip'], 4), 'crushShare': round(p['crush'], 4), 'offset': offset}, 0.7, ev,
                           {'label': 'Bring it back', 'steps': [{'tool': 'grade.set', 'args': {'clipIds': [s['clipId']], 'offset': offset, 'label': 'Bring back detail'}}],
                            'undo': [{'tool': 'grade.set', 'args': {'clipIds': [s['clipId']], 'offset': {k: -v for k, v in offset.items()}, 'label': 'Bring back detail'}}]}))
    return out


# ---- [denoise] a noisy night take: offered (never applied to the picture by itself) --------------------------------
NOISE_TRIAL_FRAMES = 12        # the trial: this many frames exported with and without the clean-up (size and time effect)
NOISE_CROP = (480, 270)        # the before / after: this piece of the frame at actual pixels


def measure_noise(s, cache):
    """the camera noise of the take (noiseprofile, 10-bit codes) and the trial with / without the clean-up"""
    import noiseprofile
    import fastexport as FX
    dur = max(0.2, s['out_s'] - s['in_s'])
    info = FX.probe(s['path'])
    prof = noiseprofile.profile(s['path'], FFMPEG, int(info['width']), int(info['height']), duration=dur, n=3)
    out = {'luma': prof['luma'], 'noisy': bool(prof['luma'][5] >= FX.NOISY_SIGMA)}
    if not out['noisy']:
        return out
    d = os.path.join(cache, 'evidence')
    os.makedirs(d, exist_ok=True)
    k = _sha('noise', media_key(s))
    fps = float(s.get('srcFps') or 25.0)
    t = NOISE_TRIAL_FRAMES / fps
    ss = s['in_s'] + max(0.0, dur / 2 - t / 2)
    work = os.path.join(cache, 'noise-trial')
    o = {'work': work, 'record': False, 'verify': False, 'ss': ss, 't': t, 'speed_book': os.path.join(work, 'book.json')}
    trial = {}
    try:
        for name in ('off', 'medium'):
            pl = FX.plan_clip(s['path'], s.get('grade') or {}, options=dict(o, denoise=name))
            f = os.path.join(work, '%s-%s.mov' % (k, name))
            t0 = time.time()
            FX.run(pl, f)
            trial[name] = {'seconds': time.time() - t0, 'bytes': os.path.getsize(f), 'file': f}
    except Exception as e:  # noqa: BLE001  (no trial: the offer stands on the measured noise alone)
        log('noise trial failed: %r' % e)
        return out
    pics = []
    for name in ('off', 'medium'):
        fr = decode(trial[name]['file'], (NOISE_TRIAL_FRAMES // 2) / fps, 1.0 / fps, int(FX.probe(trial[name]['file'])['width']), max_frames=1)
        os.remove(trial[name]['file'])
        if not len(fr):
            return out
        a = fr[0]
        h, w = a.shape[:2]
        # the darkest busy part of the frame is where the noise shows: pick the crop by low brightness, centre-weighted
        cw, ch = min(NOISE_CROP[0], w), min(NOISE_CROP[1], h)
        pics.append((a, cw, ch))
    a0 = pics[0][0].astype(np.float32).mean(-1)
    cw, ch = pics[0][1], pics[0][2]
    best, pos = None, (0, 0)
    # where noise shows: a dark, plain part of the frame (low brightness, little structure at 8-pixel scale)
    for y in range(0, a0.shape[0] - ch + 1, max(1, ch // 2)):
        for x in range(0, a0.shape[1] - cw + 1, max(1, cw // 2)):
            r = a0[y:y + ch, x:x + cw]
            m = float(r.mean())
            if m < 12 or m > 140:
                continue
            bm = r[:ch // 8 * 8, :cw // 8 * 8].reshape(ch // 8, 8, cw // 8, 8).mean((1, 3))
            sc = float(bm.std()) + abs(m - 50) * 0.05
            if best is None or sc < best:
                best, pos = sc, (x, y)
    x, y = pos
    out['before'] = save_png(os.path.join(d, k + '-noise-before.png'), pics[0][0][y:y + ch, x:x + cw])
    out['after'] = save_png(os.path.join(d, k + '-noise-after.png'), pics[1][0][y:y + ch, x:x + cw])
    out['size_ratio'] = trial['medium']['bytes'] / max(1, trial['off']['bytes'])
    out['time_ratio'] = trial['medium']['seconds'] / max(1e-3, trial['off']['seconds'])
    return out


def check_noise(shots, M, ctx):
    out = []
    for s in shots:
        n = M[s['key']].get('noise')
        if not n or not n.get('noisy'):
            continue
        ev = {'kind': 'frames'}
        bits = []
        if n.get('before'):
            ev.update(before=n['before'], after=n['after'])
            sz = n['size_ratio']
            bits.append('the file comes out %s' % ('about %d %% smaller' % round(100 * (1 - sz)) if sz < 0.97 else
                                                    ('about %d %% bigger' % round(100 * (sz - 1)) if sz > 1.03 else 'about the same size')))
            bits.append('the export takes about %.1f times as long' % n['time_ratio'])
        sentence = cap('%s is a grainy low-light take; I can clean up the noise when it is exported (a little, medium or strong)%s.'
                       % (named(s), (': on the same frame, before and after; ' + ', '.join(bits)) if bits else ''))
        out.append(finding('noise', [s], sentence,
                           {'lumaNoise': round(float(n['luma'][5]), 2), 'sizeRatio': round(n.get('size_ratio', 0), 2),
                            'timeRatio': round(n.get('time_ratio', 0), 2)}, min(1.0, n['luma'][5] / 12.0), ev, None))
    return out


# kind -> (needs, cost, check, default on). Cheap: picture / sound measures at 2 frames per second; costly: the motion
# pass at the file's rate (and the stabiliser's analysis for the shots it flags).
CHECKS = {
    'levels': (('sound',), 'cheap', check_levels),
    'match': (('picture',), 'cheap', check_match),
    'clipping': (('picture',), 'cheap', check_clipping),
    'focus': (('picture',), 'cheap', check_focus),
    'shake': (('motion',), 'costly', check_shake),
    'noise': (('noise',), 'costly', check_noise),
}


def run(film, cache, kinds=None, budget=60.0):
    t0 = time.time()
    shots = sorted(film.get('shots', []), key=lambda s: s.get('order', 0))
    for s in shots:
        s['key'] = str(s.get('key') or s['clipId'])
    kinds = [k for k in (kinds or list(CHECKS)) if k in CHECKS]
    stats = {'measured': 0, 'cached': 0, 'seconds': {}}
    M = {s['key']: {} for s in shots}
    # cheap first
    order = sorted(kinds, key=lambda k: CHECKS[k][1] != 'cheap')
    findings, skipped = [], []
    for k in order:
        needs, cost, fn = CHECKS[k]
        if cost == 'costly' and time.time() - t0 > budget:
            skipped.append(k)
            continue
        for s in shots:
            for what in needs:
                if what not in M[s['key']]:
                    if what == 'sound' and s.get('audioClipId') is None:
                        M[s['key']][what] = None
                        continue
                    M[s['key']][what] = measured(s, what, cache, stats)
        if k == 'focus':
            for s in shots:     # use motion only if it is measured already (never measured for focus alone)
                p = os.path.join(cache, 'measure', '%s.motion.json' % media_key(s))
                if 'motion' not in M[s['key']] and os.path.exists(p):
                    with open(p) as f:
                        M[s['key']]['motion'] = json.load(f)
        findings += fn(shots, M, {'cache': cache, 'costly': time.time() - t0 <= budget})
    return {'findings': findings, 'skipped': skipped, 'stats': dict(stats, total_s=round(time.time() - t0, 2)),
            'measures': M}


# ---- self test (synthetic pictures only) ---------------------------------------------------------------------------

def selftest():
    ok = True
    rng = np.random.default_rng(1)
    a = rng.random((144, 256))
    b = np.roll(np.roll(a, 3, axis=1), -2, axis=0)
    dx, dy, _ = _phase_shift(a, b, np.outer(np.hanning(144), np.hanning(256)))
    ok &= abs(dx + 3) < 0.2 and abs(dy - 2) < 0.2
    print('phase shift', round(dx, 2), round(dy, 2))
    grey = np.full((8, 8, 3), 0.5)
    m = display_white_matrix(4.0, 0.0, 0.0)
    uv0, _ = neutral_uv(grey)
    uv1, _ = neutral_uv(apply_matrix_display(grey, m))
    steps = float((uv1 - uv0) @ cs.WARM_AXIS) / cs.WHITE_STEP_UV
    print('warm 4 steps measured as', round(steps, 2))
    ok &= abs(steps - 4.0) < 0.3
    # clipping the base grade can recover: a log picture whose bright half is blown by its grade (+2.5 stops) while the
    # file stays under the camera's clip code; a display-referred picture (no grade) is never offered
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        code = np.full((180, 320, 3), 0.42)
        code[:, 160:] = 0.78
        path = os.path.join(d, 'log.mov')
        subprocess.run([FFMPEG, '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '320x180', '-r', '10', '-i', '-',
                        '-c:v', 'libx264', '-qp', '0', '-pix_fmt', 'yuv444p', path], input=((code * 255 + .5).astype(np.uint8).tobytes() * 10), check=True)
        grade = {'version': 2, 'gamma': 'S-Log3', 'gamut': 'S-Gamut3.Cine', 'exposure': 2.5}
        shot = {'key': '1', 'clipId': 1, 'binId': '1', 'label': 'the first shot of the film', 'path': path, 'in_s': 0.0, 'out_s': 1.0, 'section': 's', 'grade': grade}
        res = run({'shots': [shot]}, os.path.join(d, 'cache'), ['clipping'])
        cl = res['findings']
        off = cl[0]['fix']['steps'][0]['args']['offset'] if cl else {}
        print('clipping (graded):', [f['sentence'] for f in cl], off)
        ok &= len(cl) == 1 and off.get('highlights', 0) < 0
        shot2 = dict(shot, grade=None, key='2', clipId=2)
        ok &= not run({'shots': [shot2]}, os.path.join(d, 'cache2'), ['clipping'])['findings']
    print('OK' if ok else 'FAIL')
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd')
    r = sub.add_parser('run')
    r.add_argument('--film', required=True)
    r.add_argument('--cache', required=True)
    r.add_argument('--out', required=True)
    r.add_argument('--kinds', default='')
    r.add_argument('--budget', type=float, default=60.0)
    r.add_argument('--hold', type=float, default=0.0)   # tests: a slow pass, to switch films while it runs
    sub.add_parser('selftest')
    a = ap.parse_args()
    if a.cmd == 'selftest':
        return selftest()
    if a.cmd != 'run':
        ap.print_help()
        return 2
    with open(a.film) as f:
        film = json.load(f)
    os.makedirs(a.cache, exist_ok=True)
    if a.hold > 0:
        time.sleep(min(a.hold, 30.0))
    res = run(film, a.cache, [k for k in a.kinds.split(',') if k] or None, a.budget)
    tmp = a.out + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(res, f)
    os.replace(tmp, a.out)
    print(json.dumps({'findings': len(res['findings']), 'stats': res['stats']}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
