#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The exposure hold from the picture: the camera's record says WHERE and roughly HOW MUCH, every frame says HOW.

Why (colourist, December 2026, 47 takes on an auto iris): the record's f-number is the true aperture ROUNDED to 1/3-stop
names and leads the picture by a frame; the iris itself moves smoothly. A hold from the record alone (exposurehold.
hold_track) therefore PUTS a 0.3-0.4 stop jump into the picture at every rounding flip (largest 3-frame step on the
exporter's output, as shot / record hold / this track: C0089 0.02 / 0.41 / 0.01, C0049 0.47 / 0.35 / 0.04).

  measure()   every frame decoded once at 96x54 (S-Log3 -> scene linear): step[i] = median over pixels of
              log2(L[i] / L[i-1]) over pixels neither near black nor near the sensor clip in both frames (the clip level
              follows the camera gain: under the base ISO it is lower, item 23), plus the same step in the darkest and
              the brightest fifth of the picture (dstep, bstep_hi: a veil lifts the dark end more than the bright end,
              an exposure change scales both alike) and per-channel steps (rstep, bstep).
  solve()     per take: the smoothest level path that moves as the picture measured it within ACT frames of a record
              change and never leaves a +-BAND-stop band around the record (bounded least squares, one unknown per
              frame). e = reference - level. An optional `follow` (0..1, the artist's choice; default 0 = full hold)
              gives back that share of the slow part of a real change of light, never a step.
  check       the largest 3-frame step of the held picture (measured step + track step) against as shot, inside the
              windows where the record moved; a track that makes it worse by more than CHECK_SLACK is not shipped.
  events      measured steps with no record change near them: classified 'light' (a veil switching: sun into the lens)
              or 'exposure' (everything scaled) or 'scene' (no clear signature); reported, never held.

Track (stored as the grade's `exposure_hold`, read by exposurehold.e_at / to_nodes, fastexport as an exact per-frame
gain): {"v": 2, "on": true, "t": [one per frame], "e": [...], "reference", "range", "changes", "basis":
"camera record + measured per-frame steps", "check": {"as_shot_max3", "held_max3", "record_only_max3"}, "events": [...]}

  exposuretrack.py selftest
  exposuretrack.py measure FILE OUT.npz [--clip CODE]
"""
import json
import math
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import exposurehold as EH  # noqa: E402

WD, HD = 96, 54
CLIP16 = 0.870          # S-Log3 code of the sensor clip at or above the base ISO, 16-bit decode, luma (FX3 family)
CLIP_MARGIN = 0.03      # pixels this close to the clip (any channel) do not measure a step
DARK_LIN = 0.004        # nor do pixels darker than this (scene linear luminance)
PAD = 8                 # frames around a record change that count as 'the camera moved'
ACT = 30                # frames around a record change where the level follows the measured steps
BAND = 0.2              # stops: the level never leaves the record by more (1/3-stop rounding + a frame of lead)
LEAD = 1                # the record leads the picture by this many frames
W_OUT = 0.02            # weight of 'no change' outside the active stretches
MISS = 0.10             # stops in 3 frames: a measured step with no record change near it is an event
CHECK_SLACK = 0.10      # stops: a track may not add more than this to the largest 3-frame step inside its windows
SIGMA_S = 1.0           # seconds: the slow part of a change (follow)
VEIL_RATIO = 1.8        # dark-end step / bright-end step above which an event is a veil (light), not exposure
EXPOSURE_RATIO = 1.35   # ... below which (and above 1 / it) it is a scaling of everything (exposure)


def slog3_to_linear(x):
    x = np.asarray(x, np.float64)
    hi = (10.0 ** ((x * 1023.0 - 420.0) / 261.5)) * 0.19 - 0.01
    lo = (x * 1023.0 - 95.0) * 0.01125 / (171.2102946929 - 95.0)
    return np.where(x >= 171.2102946929 / 1023.0, hi, lo)


def clip_threshold(min_gain_db=None, clip16=CLIP16):
    """Code above which a pixel is (near) clipped: lower under the base ISO (negative gain)."""
    below = 0.0
    if min_gain_db is not None:
        g = float(min_gain_db)
        if g > 327.67:
            g -= 655.36
        below = max(0.0, -g) / EH.DB_PER_STOP
    return clip16 - below * (261.5 * math.log10(2.0) / 1023.0) - CLIP_MARGIN


def measure_frames(frames_code, clip_code=CLIP16 - CLIP_MARGIN):
    """frames_code: iterable of (N, 3) S-Log3 code arrays (0..1). Returns the per-frame series (dict of arrays)."""
    lw = np.array([.2126, .7152, .0722])
    prev = None
    out = {k: [] for k in ('step', 'med', 'dstep', 'hstep', 'rstep', 'bstep')}
    for code in frames_code:
        lin = np.maximum(slog3_to_linear(code), 1e-5)
        L = lin @ lw
        ok = (code.max(1) < clip_code) & (L > DARK_LIN)
        lg = np.log2(L)
        out['med'].append(float(np.median(lg)))
        if prev is None:
            for k in ('step', 'dstep', 'hstep', 'rstep', 'bstep'):
                out[k].append(0.0)
        else:
            m = ok & prev[1]
            if m.sum() < 200:
                m = np.ones_like(ok)
            d = lg[m] - prev[0][m]
            out['step'].append(float(np.median(d)))
            pl = prev[0][m]
            lo, hi = np.percentile(pl, 20), np.percentile(pl, 80)
            out['dstep'].append(float(np.median(d[pl <= lo])) if (pl <= lo).any() else 0.0)
            out['hstep'].append(float(np.median(d[pl >= hi])) if (pl >= hi).any() else 0.0)
            c = np.log2(lin[m]) - prev[2][m]
            out['rstep'].append(float(np.median(c[:, 0] - c[:, 1])))
            out['bstep'].append(float(np.median(c[:, 2] - c[:, 1])))
        prev = (lg, ok, np.log2(lin))
    return {k: np.array(v) for k, v in out.items()}


def measure_file(ffmpeg, src, out_npz=None, clip_code=None, hw=True, timeout=3600):
    """Decode every frame of src at 96x54 (area scaling, 16-bit RGB) and measure it. Cached in out_npz."""
    if out_npz and os.path.exists(out_npz):
        z = np.load(out_npz)
        return {k: z[k] for k in z.files}
    sz = WD * HD * 6
    cmd = [ffmpeg, '-v', 'error', '-nostdin'] + (['-hwaccel', 'videotoolbox'] if hw else []) + \
          ['-noautorotate', '-i', src, '-an', '-sn', '-dn', '-vf', 'scale=%d:%d:flags=area,format=rgb48le' % (WD, HD), '-f', 'rawvideo', '-']
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)

    def frames():
        while True:
            b = p.stdout.read(sz)
            if len(b) < sz:
                return
            yield np.frombuffer(b, '<u2').reshape(-1, 3).astype(np.float64) / 65535.0
    try:
        M = measure_frames(frames(), clip_code if clip_code is not None else CLIP16 - CLIP_MARGIN)
    finally:
        p.stdout.close()
        p.wait(timeout=60)
    if p.returncode != 0 and hw:
        return measure_file(ffmpeg, src, out_npz, clip_code, hw=False, timeout=timeout)
    if p.returncode != 0 or len(M['step']) < 2:
        raise RuntimeError('per-frame measurement failed (%s frames)' % len(M['step']))
    if out_npz:
        os.makedirs(os.path.dirname(out_npz) or '.', exist_ok=True)
        tmp = out_npz + '.part.npz'
        np.savez(tmp, **M)
        os.replace(tmp, out_npz)
    return M


def roll3(x):
    return np.convolve(x, np.ones(3), mode='same')


def gauss(x, sig):
    if sig <= 0:
        return x
    r = int(4 * sig) + 1
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sig) ** 2)
    k /= k.sum()
    return np.convolve(np.pad(x, r, mode='edge'), k, mode='valid')


def _windows(mask):
    wins, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            wins.append((i, j))
            i = j
        else:
            i += 1
    return wins


def reference_level(L):
    """The level the take spends most time at (the later one on a tie), as exposurehold.hold_track."""
    q = np.round(L / 0.01) * 0.01
    vals, cnt = np.unique(q, return_counts=True)
    best = max(range(len(vals)), key=lambda i: (cnt[i], np.flatnonzero(q == vals[i]).max()))
    return q == vals[best]


def classify(M, k, fps):
    """An unrecorded measured step around frame k: 'light' (a veil: the dark end rises / falls much more than the
    bright end, e.g. the sun entering the lens), 'exposure' (everything scaled alike) or 'scene'."""
    a, b = max(1, k - 3), min(len(M['step']), k + 4)
    d = float(np.sum(M['dstep'][a:b]))
    h = float(np.sum(M['hstep'][a:b]))
    s = float(np.sum(M['step'][a:b]))
    if abs(h) < 0.03 and abs(d) >= 0.08:
        kind = 'light'
    elif abs(d) >= 0.05 and np.sign(d) == np.sign(h) and abs(d) / max(abs(h), 1e-6) >= VEIL_RATIO:
        kind = 'light'
    elif np.sign(d) == np.sign(h) and abs(h) >= 0.03 and 1 / EXPOSURE_RATIO <= abs(d) / max(abs(h), 1e-6) <= EXPOSURE_RATIO:
        kind = 'exposure'
    else:
        kind = 'scene'
    return {'kind': kind, 'dark_end': round(d, 3), 'bright_end': round(h, 3), 'median': round(s, 3)}


def solve(lev, M, fps, follow=0.0):
    """lev: the record's level per frame (exposurehold.frame_levels); M: measure() output. Returns a dict with the
    track e (per frame), the smooth level Lm, the reference, windows, events and the check numbers."""
    s = np.asarray(M['step'], float).copy()
    nfr = min(len(lev), len(s))
    L = np.asarray(lev, float)[:nfr]
    s = s[:nfr]
    s[0] = 0.0
    d = np.diff(L, prepend=L[0])
    ev = np.flatnonzero(np.abs(d) > 1e-6)
    inwin = np.zeros(nfr, bool)
    for k in ev:
        inwin[max(1, k - PAD):min(nfr, k + PAD + 1)] = True
    wins = _windows(inwin)
    Ls = np.concatenate([np.full(LEAD, L[0]), L[:nfr - LEAD]])
    if len(ev):
        from scipy.optimize import lsq_linear
        from scipy.sparse import diags
        act = np.zeros(nfr, bool)
        for k in ev:
            act[max(1, k - ACT):min(nfr, k + ACT + 1)] = True
        w = np.where(act, 1.0, W_OUT)[1:]
        tgt = np.where(act, s, 0.0)[1:]
        sw = np.sqrt(w)
        A = diags([-sw, sw], [0, 1], shape=(nfr - 1, nfr)).tocsr()
        lo = np.minimum(Ls, np.roll(Ls, 1)) - BAND
        hi = np.maximum(Ls, np.roll(Ls, 1)) + BAND
        lo[0], hi[0] = Ls[0] - BAND, Ls[0] + BAND
        Lm = lsq_linear(A, sw * tgt, bounds=(lo, hi), method='trf', tol=1e-10, lsmr_tol='auto', max_iter=200).x
    else:
        Lm = Ls.copy()
    main = reference_level(L)
    ref = float(np.median(Lm[np.roll(main, LEAD)]))
    e = ref - Lm
    if follow:
        e = e + float(follow) * gauss(Lm - ref, SIGMA_S * fps)
    # the record-only hold for comparison (exposurehold.hold_track's step function)
    refr = float(np.median(L[main]))
    e_rec = refr - L
    res = s + np.diff(e, prepend=e[0])
    res_rec = s + np.diff(e_rec, prepend=e_rec[0])
    r3, r3rec, s3 = roll3(res), roll3(res_rec), roll3(s)
    sel = inwin if inwin.any() else np.ones(nfr, bool)
    chk = {'as_shot_max3': round(float(np.abs(s3[sel]).max()), 3), 'held_max3': round(float(np.abs(r3[sel]).max()), 3),
           'record_only_max3': round(float(np.abs(r3rec[sel]).max()), 3)}
    events = find_events(M, fps, ~inwin)
    return {'e': e, 'Lm': Lm, 'L': L, 'ref': ref, 'windows': wins, 'events': events, 'check': chk, 'res': res, 's': s}


def find_events(M, fps, where=None):
    """Measured steps (|3-frame sum| >= MISS) outside the record's windows (where: bool mask; None = everywhere),
    merged within 12 frames, each classified (classify)."""
    s = np.asarray(M['step'], float).copy()
    s[0] = 0.0
    s3 = roll3(s)
    where = np.ones(len(s), bool) if where is None else where[:len(s)]
    events = []
    idx = np.flatnonzero(where & (np.abs(s3[:len(where)]) >= MISS))
    for k in idx:
        if events and k - events[-1]['frame'] < 12:
            if abs(s3[k]) > abs(events[-1]['step3']):
                events[-1].update(frame=int(k), t=round(float(k / fps), 2), step3=round(float(s3[k]), 3))
            continue
        events.append({'frame': int(k), 't': round(float(k / fps), 2), 'step3': round(float(s3[k]), 3)})
    for m in events:
        k = m['frame']
        m['net_20_frames'] = round(float(s[max(0, k - 10):k + 11].sum()), 3)
        m.update(classify(M, k, fps))
    return events


def check_ok(chk):
    """The rule that would have caught item 16: the held picture's largest 3-frame step may not exceed as shot by more
    than CHECK_SLACK inside the windows where the record moved."""
    return chk['held_max3'] <= chk['as_shot_max3'] + CHECK_SLACK


def track(series, packets, duration_s, fps, M, follow=0.0, min_step=EH.MIN_STEP):
    """The shipped exposure hold of a take: None when the record never moved (or the picture-based track is not
    better than as shot). The record-only hold is never returned."""
    rec = EH.hold_track(series, packets, duration_s, fps, min_step=min_step)
    if rec is None:
        return None, {'reason': 'the camera record did not move'}
    lev, used = EH.frame_levels(series, packets, duration_s, fps)
    S = solve(lev, M, fps, follow=follow)
    e = S['e']
    info = {'check': S['check'], 'events': S['events']}
    if not check_ok(S['check']):
        info['reason'] = 'refused: the held picture would step %.2f stop in 3 frames against %.2f as shot' % (
            S['check']['held_max3'], S['check']['as_shot_max3'])
        return None, info
    if float(np.ptp(e)) < 0.02:
        info['reason'] = 'the picture did not change (the record moved by rounding only)'
        return None, info
    n = len(e)
    out = {'v': 2, 'on': True, 't': [round(i / float(fps), 5) for i in range(n)], 'e': [round(float(x), 4) for x in e],
           'reference': round(S['ref'], 4), 'range': [round(float(e.min()), 3), round(float(e.max()), 3)],
           'changes': rec.get('changes', []), 'basis': 'camera record + measured per-frame steps (%s)' % ', '.join(used),
           'follow': float(follow), 'check': S['check'],
           'events': [ev for ev in S['events'] if ev['kind'] != 'scene'][:50]}
    return out, info


def output_steps(ffmpeg, path, gamma=2.4):
    """Per-frame steps (stops) of a FINISHED file (display code -> light by the display gamma), measured as measure():
    for the check on the exporter's output (largest 3-frame step against as shot)."""
    sz = WD * HD * 6
    p = subprocess.Popen([ffmpeg, '-v', 'error', '-nostdin', '-i', path, '-an', '-vf', 'scale=%d:%d:flags=area,format=rgb48le' % (WD, HD),
                          '-f', 'rawvideo', '-'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    prev, steps = None, []
    while True:
        b = p.stdout.read(sz)
        if len(b) < sz:
            break
        c = np.frombuffer(b, '<u2').reshape(-1, 3).astype(np.float64) / 65535.0
        L = (c ** gamma) @ np.array([.2126, .7152, .0722])
        ok = (c.max(1) < 0.93) & (L > 0.002)
        lg = np.log2(np.maximum(L, 1e-6))
        if prev is None:
            steps.append(0.0)
        else:
            m = ok & prev[1]
            steps.append(float(np.median(lg[m] - prev[0][m])) if m.sum() >= 200 else 0.0)
        prev = (lg, ok)
    p.wait()
    return np.array(steps)


def max3(steps):
    s = np.asarray(steps, float)
    return float(np.abs(roll3(s)[1:-1]).max()) if len(s) > 3 else 0.0


# ------------------------------------------------------------------------------------------------------------ tests
def synth(nfr=600, fps=59.94, seed=1):
    """A synthetic take: a textured scene, an iris that drifts smoothly by 0.3 stop around 1/3-stop rounding (the
    record flips f/1.4 <-> f/1.6), a real 1.5-stop exposure ramp at frame 300, a veil (flare) switching on at 450."""
    rng = np.random.default_rng(seed)
    base = np.exp(rng.normal(-2.2, 1.2, (WD * HD, 1))) * np.array([[1.0, 1.0, 1.0]]) * rng.uniform(0.7, 1.3, (WD * HD, 3))
    t = np.arange(nfr)
    true_iris = 0.15 * np.sin(t / 70.0)                                    # stops, smooth
    ramp = np.clip((t - 300) / 20.0, 0, 1) * -1.5                          # the camera closes 1.5 stops over 20 frames
    true = true_iris + ramp
    veil = np.where(t >= 450, 0.02, 0.0)
    frames = [slog3_inv(base * 2.0 ** true[i] + veil[i]) for i in range(nfr)]
    # the record: true exposure rounded to 1/3 stop, one frame early
    rounded = np.round(true / (1 / 3.0)) * (1 / 3.0)
    rec = np.concatenate([rounded[1:], rounded[-1:]])
    return frames, rec, true


def slog3_inv(y):
    y = np.asarray(y, np.float64)
    hi = (420.0 + np.log10(np.maximum(y + 0.01, 1e-12) / 0.19) * 261.5) / 1023.0
    lo = (y * (171.2102946929 - 95.0) / 0.01125 + 95.0) / 1023.0
    return np.clip(np.where(y >= 0.01125, hi, lo), 0, 1)


def selftest():
    fps = 59.94
    frames, rec, true = synth(fps=fps)
    M = measure_frames(frames)
    S = solve(rec, M, fps)
    c = S['check']
    assert c['record_only_max3'] > 0.25, c                  # the record hold jumps at every rounding flip
    assert c['held_max3'] < 0.12, c                         # the picture-based track does not
    assert check_ok(c) and not check_ok(dict(c, held_max3=c['record_only_max3'], as_shot_max3=0.05))
    # the real 1.5-stop move is held: the picture is at the same level before and after it (within the band)
    flat = true + S['e']
    assert abs(flat[340] - flat[280]) < 0.2, (flat[280], flat[340])
    kinds = [(ev['frame'], ev['kind']) for ev in S['events']]
    assert any(abs(f - 450) <= 3 and k == 'light' for f, k in kinds), kinds
    print('exposuretrack selftest ok', c, kinds)


if __name__ == '__main__':
    if sys.argv[1:2] == ['selftest']:
        selftest()
    elif sys.argv[1:2] == ['measure']:
        clip = float(sys.argv[sys.argv.index('--clip') + 1]) if '--clip' in sys.argv else None
        M = measure_file(os.environ.get('FFMPEG', 'ffmpeg'), sys.argv[2], sys.argv[3], clip_code=clip)
        print(json.dumps({'frames': len(M['step'])}))
