#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Exposure hold: one level for a take whose camera changed its exposure while filming.

Sony cameras write gain (dB), shutter and, with an electronic lens, the iris for every frame (rtmd, ingest/probe.py).
When one of them moves inside a take (the operator rides the gain, auto ISO reacts to a pan into a brighter view) the
picture jumps by exactly that many stops. The hold undoes it from the record itself, frame-accurately:

  level(t) = gain_db(t) / 6.0206 + log2(shutter_s(t)) - 2 log2(f_number(t))       [stops; f-number only when recorded]
  e(t)     = reference - level(t)                                                     [stops of exposure added]

The reference is the level the take spends most of its time at (the later one on a tie), so a take that changed for a
moment keeps its main part as shot. The track is a step function with one point on each side of every change (the
camera moves its gain in 1 dB steps over a few frames, so following the record is as smooth as the camera was).

Stored in the grade dict as `exposure_hold` (colorsci ignores it: META_KEYS):
  {"v": 1, "on": true, "t": [s ...], "e": [stops ...], "reference": stops, "changes": [{"t": s, "stops": d}, ...],
   "basis": "gain" | "gain, shutter" | ...}
NOT SHIPPED FROM THE RECORD ALONE (item 16): the record's f-number is rounded to 1/3-stop names and a hold built from it
puts a jump into the picture at every rounding flip. Ingest ships exposuretrack.track (record + every frame measured,
format v2, one point per frame); hold_track here is its input and its comparison.
fastexport renders a hold on the native engine as an exact per-frame gain (fastexport [exactgain]); on the ffmpeg chain
as its per-frame grade track (`to_nodes`: one LUT per 0.5 stop, mixed per frame, at most 8; black and flare scaled with
the hold, as they are light through the lens); grade.py measures a held take through it (`e_at`).

  exposurehold.py selftest
"""
import math

import numpy as np

DB_PER_STOP = 20.0 * math.log10(2.0)      # 6.0206 dB of gain = one stop
MIN_STEP = 0.15                           # stops: smaller level differences are not a change (1 dB = 0.166 stop)
NODE_SPACING = 0.5                        # stops between two exposure nodes of the exporter's track (mixing two LUT
                                          # outputs half a stop apart stays within about 1 % of the exact grade)
MAX_NODES = 8


def clean_series(series):
    """rtmd series -> the same with nulls dropped and repeats merged. Libraries made before probe.rtmd_series stopped
    writing them carry a null for every packet that does not repeat the tags (about 28 of 29 per frame)."""
    out = {}
    for k, s in (series or {}).items():
        v = []
        for f, x in s or []:
            if x is None:
                continue
            if k == 'gain_db' and isinstance(x, (int, float)) and x > 327.67:
                x = round(float(x) - 655.36, 2)      # a signed gain read unsigned (ingest/probe.py signed_gain)
            if not v or v[-1][1] != x:
                v.append([f, x])
        out[k] = v
    return out


def changed_keys(series):
    """The settings that really changed during the clip (nulls are not changes)."""
    return sorted(k for k, s in clean_series(series).items() if len(s) > 1 and k != 'focus_raw')


def _step_values(s, frames_of_packet, nfr, default=None):
    """run-length series [[packet, value]] -> one value per video frame"""
    out = [default] * nfr
    if not s:
        return out
    marks = sorted((int(round(frames_of_packet(p))), v) for p, v in s)
    cur = marks[0][1]
    j = 0
    for i in range(nfr):
        while j < len(marks) and marks[j][0] <= i:
            cur = marks[j][1]
            j += 1
        out[i] = cur
    return out


def frame_levels(series, packets, duration_s, fps):
    """Per video frame: the camera's exposure level in stops (gain + shutter + iris), and the keys that moved."""
    s = clean_series(series)
    nfr = max(1, int(round(duration_s * fps)))
    ppf = float(packets) / max(nfr, 1) if packets else 1.0
    fop = lambda p: p / ppf                        # noqa: E731 - packet index -> frame index
    gain = _step_values(s.get('gain_db'), fop, nfr)
    sh = _step_values(s.get('shutter_s'), fop, nfr)
    fn = _step_values(s.get('f_number'), fop, nfr)
    lev = np.zeros(nfr)
    used = []
    for name, vals, f in (('gain', gain, lambda v: v / DB_PER_STOP), ('shutter', sh, lambda v: math.log2(v)),
                          ('iris', fn, lambda v: -2.0 * math.log2(v))):
        good = lambda v: isinstance(v, (int, float)) and (name == 'gain' or v > 0)      # noqa: E731
        ok = [v for v in vals if good(v)]
        if not ok:
            continue
        x = np.array([f(v if good(v) else ok[0]) for v in vals])
        if np.ptp(x) > 1e-6:
            used.append(name)
        lev += x
    return lev, used


def hold_track(series, packets, duration_s, fps, min_step=MIN_STEP):
    """The exposure hold of one take from its rtmd series, or None when the camera's exposure never moved."""
    lev, used = frame_levels(series, packets, duration_s, fps)
    if not used or float(np.ptp(lev)) < min_step:
        return None
    q = np.round(lev / 0.01) * 0.01
    vals, counts = np.unique(q, return_counts=True)
    best = max(range(len(vals)), key=lambda i: (counts[i], np.flatnonzero(q == vals[i]).max()))
    ref = float(np.median(lev[q == vals[best]]))
    e = ref - lev
    n = len(e)
    keep = [0]
    for i in range(1, n):
        if abs(e[i] - e[i - 1]) > 1e-6:
            if keep[-1] != i - 1:
                keep.append(i - 1)
            keep.append(i)
    if keep[-1] != n - 1:
        keep.append(n - 1)
    t = [round(i / float(fps), 5) for i in keep]
    ev = [round(float(e[i]), 4) for i in keep]
    # the changes as the artist would hear them: steps less than a second apart are one passage (the camera ramps its
    # gain in 1 dB steps); a passage that ends where it began is not reported
    idx = np.flatnonzero(np.abs(np.diff(lev)) > 1e-6) + 1
    changes = []
    if len(idx):
        groups = [[int(idx[0])]]
        for i in idx[1:]:
            if i - groups[-1][-1] > fps:
                groups.append([])
            groups[-1].append(int(i))
        for g in groups:
            d = float(lev[g[-1]] - lev[g[0] - 1])
            if abs(d) >= min_step:
                changes.append({'t': round(g[0] / float(fps), 2), 'until': round(g[-1] / float(fps), 2), 'stops': round(d, 2)})
    return {'v': 1, 'on': True, 't': t, 'e': ev, 'reference': round(ref, 4), 'changes': changes, 'basis': ', '.join(used),
            'range': [round(float(e.min()), 3), round(float(e.max()), 3)]}


def is_active(track):
    return bool(track and track.get('on', True) and track.get('e') and max(abs(float(x)) for x in track['e']) > 1e-4)


def e_at(track, t):
    """Stops of exposure the hold adds at source time t (scalar or array)."""
    if not is_active(track):
        return np.zeros_like(np.asarray(t, float)) if np.ndim(t) else 0.0
    v = np.interp(np.asarray(t, float), np.asarray(track['t'], float), np.asarray(track['e'], float))
    return v if np.ndim(t) else float(v)


def to_nodes(track, exposure=0.0, flare=0.0, extra=None, spacing=NODE_SPACING, max_nodes=MAX_NODES, black=None):
    """The exporter's per-frame grade track for a hold: {'nodes': [{'exposure': .., 'flare': ..}], 'times', 'pos'}.
    exposure: the grade's own exposure (the nodes carry exposure + e); flare: the grade's flare, which sits in front of
    the exposure, so each node scales it by 2^-e to keep the same veil on screen (black, the per-channel veil, alike).
    extra: overrides for every node."""
    lo, hi = track['range'] if track.get('range') else (min(track['e']), max(track['e']))
    k = int(min(max_nodes, max(2, math.ceil((hi - lo) / spacing - 1e-9) + 1)))
    xs = np.linspace(hi, lo, k) if hi > lo else np.array([hi, hi])
    nodes = []
    for x in xs:
        n = dict(extra or {})
        n['exposure'] = round(float(exposure) + float(x), 4)
        if flare:
            n['flare'] = round(float(flare) * 2.0 ** -float(x), 6)
        if black is not None and any(float(b) for b in black):
            # 'black' is the veil measured in the take's darkest pixels (grade.py), light through the lens: the iris
            # that the hold undoes scaled it too. Unscaled, a 3-stop hold over-subtracts it 8x in the darkened part
            # (C0049: the held picture still fell 1.2 stops on the exporter's output)
            n['black'] = [round(float(b) * 2.0 ** -float(x), 6) for b in black]
        nodes.append(n)
    t = np.asarray(track['t'], float)
    e = np.asarray(track['e'], float)
    pos = (hi - e) / (hi - lo) * (k - 1) if hi > lo else np.zeros_like(e)
    return {'nodes': nodes, 'times': [round(float(x), 5) for x in t], 'pos': [round(float(x), 5) for x in pos]}


def _bracket(xs, e):
    """weights over the node exposures xs (descending) that give exposure e (linear between neighbours, clamped)"""
    w = [0.0] * len(xs)
    if len(xs) == 1:
        w[0] = 1.0
        return w
    e = min(max(e, xs[-1]), xs[0])
    for i in range(len(xs) - 1):
        a, b = xs[i], xs[i + 1]
        if b <= e <= a:
            f = 0.0 if a == b else (a - e) / (a - b)
            w[i], w[i + 1] = 1.0 - f, f
            return w
    w[-1] = 1.0
    return w


def _xs(lo, hi, k):
    return [hi] if k == 1 else [float(v) for v in np.linspace(hi, lo, k)]


def _black(grade):
    b = grade.get('black')
    if b is None:
        return None
    return list(b) if isinstance(b, (list, tuple)) else [b] * 3


def grade_track(grade, spacing=NODE_SPACING, max_nodes=MAX_NODES):
    """The exporter's per-frame grade track for a grade that carries an exposure hold and / or a light change (a take
    that moves into another light: grade['light_change'] = {'fade': [t0, t1], 'after': {grade overrides}}). None when
    neither is active. With a light change: the nodes of both sides (each side's exposures, flare scaled), weights over
    time {'nodes', 'times', 'w'}: the side mix follows a smoothstep over the fade, each side's exposure its hold."""
    hold = grade.get('exposure_hold') if is_active(grade.get('exposure_hold')) else None
    lc = grade.get('light_change')
    lc = lc if lc and lc.get('on', True) and lc.get('after') else None
    e0, f0 = float(grade.get('exposure', 0.0) or 0.0), float(grade.get('flare', 0.0) or 0.0)
    if not lc:
        return to_nodes(hold, e0, f0, spacing=spacing, max_nodes=max_nodes, black=_black(grade)) if hold else None
    ta, tb = (float(v) for v in lc['fade'])
    end = max(hold['t'][-1] if hold else 0.0, tb + 1.0)
    ts = set([0.0, ta, tb, end] + [float(v) for v in np.arange(ta, tb, 0.25)])
    if hold:
        ts |= set(float(v) for v in hold['t'])
    ts = sorted(ts)
    ev = [e_at(hold, t) if hold else 0.0 for t in ts]
    ea = [e for t, e in zip(ts, ev) if t <= tb]
    eb = [e for t, e in zip(ts, ev) if t >= ta]
    ka = max(1, int(math.ceil((max(ea) - min(ea)) / spacing - 1e-9)) + (1 if max(ea) > min(ea) else 0))
    kb = max(1, int(math.ceil((max(eb) - min(eb)) / spacing - 1e-9)) + (1 if max(eb) > min(eb) else 0))
    while ka + kb > max_nodes:
        if ka >= kb:
            ka -= 1
        else:
            kb -= 1
    xa, xb = _xs(min(ea), max(ea), max(ka, 1)), _xs(min(eb), max(eb), max(kb, 1))
    after = dict(lc['after'])
    ea0, fa0 = float(after.get('exposure', e0)), float(after.get('flare', 0.0) or 0.0)
    nodes = []
    b0 = _black(grade)
    for x in xa:
        n = {'exposure': round(e0 + x, 4)}
        if f0:
            n['flare'] = round(f0 * 2.0 ** -x, 6)
        if b0 and any(float(v) for v in b0):
            n['black'] = [round(float(v) * 2.0 ** -x, 6) for v in b0]
        nodes.append(n)
    for x in xb:
        n = dict(after)
        n['exposure'] = round(ea0 + x, 4)
        n['flare'] = round(fa0 * 2.0 ** -x, 6) if fa0 else 0.0
        nodes.append(n)
    w = []
    for t, e in zip(ts, ev):
        m = min(max((t - ta) / max(tb - ta, 1e-6), 0.0), 1.0)
        m = m * m * (3 - 2 * m)
        w.append([round((1 - m) * v, 5) for v in _bracket(xa, e)] + [round(m * v, 5) for v in _bracket(xb, e)])
    return {'nodes': nodes, 'times': [round(t, 5) for t in ts], 'w': w}


def sentence(n_shots):
    """One sentence for the set-up card, in film words."""
    if not n_shots:
        return ''
    if n_shots == 1:
        return 'Kept the brightness steady in one shot where the camera changed its exposure while filming.'
    return 'Kept the brightness steady in %d shots where the camera changed its exposure while filming.' % n_shots


def selftest():
    fps, dur = 24000 / 1001.0, 20.0
    ppf = 29
    nfr = int(round(dur * fps))
    # gain 20 dB, rises 1 dB per frame to 32 dB at 8 s, shutter fixed; the null-every-other-packet layout of old libraries
    s = {'gain_db': [], 'shutter_s': [[0, 1 / 48.0], [ppf, None]]}
    for i in range(nfr):
        g = 20.0 if i < int(8 * fps) else min(32.0, 20.0 + (i - int(8 * fps) + 1))
        s['gain_db'].append([i * ppf, g])
        s['gain_db'].append([i * ppf + 1, None])
    tr = hold_track(s, nfr * ppf, dur, fps)
    assert tr and tr['basis'] == 'gain', tr
    assert abs(tr['reference'] - (32 / DB_PER_STOP + math.log2(1 / 48.0))) < 0.01, tr['reference']        # 32 dB lasts longer (12 s vs 8 s)
    assert abs(e_at(tr, 2.0) - 12 / DB_PER_STOP) < 0.01 and abs(e_at(tr, 15.0)) < 1e-6
    assert len(tr['changes']) == 1 and abs(tr['changes'][0]['stops'] - 12 / DB_PER_STOP) < 0.01, tr['changes']
    nd = to_nodes(tr, exposure=-0.3, flare=0.01)
    assert 2 <= len(nd['nodes']) <= MAX_NODES and abs(nd['nodes'][-1]['exposure'] + 0.3) < 1e-6
    assert changed_keys(s) == ['gain_db']
    g = {'exposure': 0.1, 'flare': 0.004, 'exposure_hold': tr,
         'light_change': {'fade': [3.0, 6.0], 'after': {'exposure': 0.4, 'neutral': [0.0, 0.1], 'flare': 0.0}}}
    gt = grade_track(g)
    assert len(gt['nodes']) <= MAX_NODES and all(abs(sum(r) - 1) < 1e-3 for r in gt['w'])
    i = gt['times'].index(1.0) if 1.0 in gt['times'] else 0
    assert sum(gt['w'][i][:len(gt['nodes']) // 2]) > 0.99 or gt['w'][0][0] > 0.99
    assert hold_track({'gain_db': [[0, 20.0], [1, None], [29, 20.0]]}, 100 * ppf, 100 / fps, fps) is None
    print('exposurehold selftest ok')


if __name__ == '__main__':
    import sys
    if sys.argv[1:] == ['selftest']:
        selftest()
