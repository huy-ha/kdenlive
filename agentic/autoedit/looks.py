#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Creative looks as data, applied on top of a finished technical grade.

A look is a JSON dict of operations that always run in this fixed order (see LOOKS.md for every parameter):

    1. tone          contrast about a pivot, mid-tone lift, black level, white ceiling with a soft shoulder
    2. tint          OkLab offset as a function of luminance (e.g. warm highlights, olive shadows)
    3. hue_curves    hue-vs-hue, hue-vs-saturation, hue-vs-luminance over the OkLCh hue (periodic, overshoot-free)
    4. convergence   pull hue ranges towards one target hue (a list of zones)
    5. saturation    saturation vs luminance and saturation vs saturation (vibrance)
    6. skin          limit how far 1..5 may move colours inside a skin qualifier, optionally ease skin to a target hue
    then the overall strength blends the whole result with the input (in OkLab).
    spatial          glow / halation and grain: NOT done by apply_look; filtergraph() returns the ffmpeg snippet.

apply_look(rgb, look) maps LINEAR Rec.709 display light (1.0 = display white) to linear Rec.709 display light. It is
pure, per pixel and vectorised, so it can be baked into a 3D LUT. Only numpy (and PIL for the command line).

Command line:
    looks.py list
    looks.py validate LOOK...
    looks.py apply IMAGE --look X [--strength S] --out Y [--grades grades.json --clip C0077 [--squeeze 1.6]]
    looks.py chart --look X --out PNG
"""
import argparse
import copy
import glob
import json
import math
import os
import sys

import numpy as np

LOOK_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'looks')

# ---------------------------------------------------------------------------------------------------------------------
# OkLab (Ottosson 2020) on linear Rec.709 / sRGB primaries, D65

_M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929],
                [0.2119034982, 0.6806995451, 0.1073969566],
                [0.0883024619, 0.2817188376, 0.6299787005]])
_M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468],
                [1.9779984951, -2.4285922050, 0.4505937099],
                [0.0259040371, 0.7827717662, -0.8086757660]])
_M1I = np.linalg.inv(_M1)
_M2I = np.linalg.inv(_M2)


def linear709_to_oklab(rgb):
    return np.cbrt(np.asarray(rgb, dtype=np.float64) @ _M1.T) @ _M2.T


def oklab_to_linear709(lab):
    return ((np.asarray(lab, dtype=np.float64) @ _M2I.T) ** 3) @ _M1I.T


# neutral-equivalent display code value <-> OkLab L (for a neutral, L = cbrt(Y) and code = Y ** (1 / 2.4))
def _l_to_code(L):
    return np.sign(L) * np.abs(L) ** (3.0 / 2.4)


def _code_to_l(v):
    return np.sign(v) * np.abs(v) ** (2.4 / 3.0)


def _smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _wrap(d):
    """Signed hue difference in degrees, -180..180."""
    return (d + 180.0) % 360.0 - 180.0


# ---------------------------------------------------------------------------------------------------------------------
# interpolation: monotone cubic Hermite (Fritsch-Carlson PCHIP). It never overshoots the control points, so a curve
# whose points are all >= 1 never dips below 1, and a monotone hue map stays monotone.


def _pchip_slopes(x, y):
    h = np.diff(x)
    d = np.diff(y) / h
    m = np.zeros_like(y)
    for k in range(1, len(x) - 1):
        if d[k - 1] * d[k] > 0:
            w1, w2 = 2 * h[k] + h[k - 1], h[k] + 2 * h[k - 1]
            m[k] = (w1 + w2) / (w1 / d[k - 1] + w2 / d[k])
    if len(x) > 1:
        m[0], m[-1] = d[0] if len(x) > 2 else d[0], d[-1]
        if len(x) > 2:  # one-sided three-point ends, limited (Fritsch-Butland)
            for i, (a, b, ha, hb) in ((0, (d[0], d[1], h[0], h[1])), (-1, (d[-1], d[-2], h[-1], h[-2]))):
                e = ((2 * ha + hb) * a - ha * b) / (ha + hb)
                if e * a <= 0:
                    e = 0.0
                elif a * b < 0 and abs(e) > abs(3 * a):
                    e = 3 * a
                m[i] = e
    return m


def pchip(xk, yk, x):
    """Monotone cubic through (xk, yk), constant outside [xk[0], xk[-1]]."""
    xk = np.asarray(xk, dtype=np.float64)
    yk = np.asarray(yk, dtype=np.float64)
    x = np.asarray(x, dtype=np.float64)
    if len(xk) == 1:
        return np.full_like(x, yk[0])
    m = _pchip_slopes(xk, yk)
    xc = np.clip(x, xk[0], xk[-1])
    i = np.clip(np.searchsorted(xk, xc, side='right') - 1, 0, len(xk) - 2)
    h = xk[i + 1] - xk[i]
    t = (xc - xk[i]) / h
    t2, t3 = t * t, t * t * t
    return ((2 * t3 - 3 * t2 + 1) * yk[i] + (t3 - 2 * t2 + t) * h * m[i] + (-2 * t3 + 3 * t2) * yk[i + 1]
            + (t3 - t2) * h * m[i + 1])


def periodic_pchip(points, x, period=360.0):
    """Periodic monotone cubic through [[hue, value], ...] (hues in degrees), evaluated at x."""
    pts = sorted((float(p[0]) % period, float(p[1])) for p in points)
    if len(pts) == 1:
        return np.full_like(np.asarray(x, dtype=np.float64), pts[0][1])
    xs = np.array([p[0] for p in pts])
    ys = np.array([p[1] for p in pts])
    xe = np.concatenate([xs - period, xs, xs + period])  # three copies make the slopes at the seam periodic
    ye = np.concatenate([ys, ys, ys])
    return pchip(xe, ye, np.asarray(x, dtype=np.float64) % period)


# ---------------------------------------------------------------------------------------------------------------------
# the look schema and its validation

SCHEMA = {  # op -> {param: (min, max)}; lists of control points are checked separately
    'tone': {'strength': (0, 1.5), 'contrast': (0.5, 2.0), 'pivot': (0.2, 0.7), 'black': (0.0, 0.12), 'ceiling': (0.7, 1.0),
             'softness': (0.0, 1.0), 'mid_lift': (-0.15, 0.15)},
    'tint': {'strength': (0, 1.5)},
    'hue_curves': {'strength': (0, 1.5)},
    'saturation': {'strength': (0, 1.5)},
    'skin': {'strength': (0, 1.0), 'hue': (0, 360), 'width': (5, 90), 'chroma_min': (0.0, 0.1), 'chroma_max': (0.05, 0.4),
             'limit': (0.0, 0.2), 'limit_l': (0.0, 0.3), 'target_hue': (0, 360), 'ease': (0.0, 1.0)},
    'convergence_zone': {'strength': (0, 1.0), 'center': (0, 360), 'width': (5, 120), 'target': (0, 360)},
    'glow': {'amount': (0, 1.0), 'threshold': (0.3, 1.0), 'radius': (0.5, 100.0), 'tint': (0, 2.0)},
    'grain': {'amount': (0, 0.2), 'size': (0.5, 4.0)},
}
OP_KEYS = {'tone', 'tint', 'hue_curves', 'convergence', 'saturation', 'skin', 'spatial'}
TOP_KEYS = {'name', 'description', 'version', 'strength', 'notes'} | OP_KEYS
REF_KEYS = {'name', 'file', 'strength'}   # a grade's look REFERENCE: {'name' or 'file', 'strength'}

TONE_DEFAULT = {'strength': 1.0, 'contrast': 1.0, 'pivot': 0.42, 'black': 0.0, 'ceiling': 1.0, 'softness': 0.0, 'mid_lift': 0.0}
SKIN_DEFAULT = {'strength': 1.0, 'hue': 52.0, 'width': 28.0, 'chroma_min': 0.02, 'chroma_max': 0.18, 'limit': 0.02, 'limit_l': 0.1,
                'target_hue': 52.0, 'ease': 0.0}
GLOW_DEFAULT = {'amount': 0.0, 'threshold': 0.8, 'radius': 12.0, 'tint': [1.0, 0.85, 0.7]}
GRAIN_DEFAULT = {'amount': 0.0, 'size': 1.0}


class LookError(ValueError):
    pass


def _num(path, v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise LookError('%s: expected a number, got %r' % (path, v))
    if not lo <= v <= hi:
        raise LookError('%s = %g is out of range [%g, %g]' % (path, v, lo, hi))


def _params(path, d, schema, extra=()):
    if not isinstance(d, dict):
        raise LookError('%s: expected an object' % path)
    for k, v in d.items():
        if k in schema:
            _num('%s.%s' % (path, k), v, *schema[k])
        elif k not in extra:
            raise LookError('%s: unknown parameter %r (known: %s)' % (path, k, ', '.join(sorted(set(schema) | set(extra)))))


def _points(path, pts, xr, yr, periodic=False, min_n=1):
    if not isinstance(pts, list) or len(pts) < min_n:
        raise LookError('%s: expected a list of at least %d [x, y] control points' % (path, min_n))
    xs = []
    for i, p in enumerate(pts):
        if not (isinstance(p, list) and len(p) == 2):
            raise LookError('%s[%d]: expected [x, y], got %r' % (path, i, p))
        _num('%s[%d].x' % (path, i), p[0], *xr)
        _num('%s[%d].y' % (path, i), p[1], *yr)
        xs.append(p[0] % 360.0 if periodic else p[0])
    if len(set(xs)) != len(xs):
        raise LookError('%s: two control points share the same x' % path)
    if not periodic and xs != sorted(xs):
        raise LookError('%s: control points must be sorted by x' % path)


def _check_chroma_monotone(sat):
    """Output chroma C * (1 + K (g m(C) - 1)) must rise strictly with C for every luminance gain g the vs_lum curve
    can give (PCHIP does not overshoot, and the derivative is linear in g, so the extremes suffice), at the largest
    effective strength K = 1.5 x saturation.strength (1.5 = the largest allowed overall strength)."""
    K = 1.5 * sat.get('strength', 1.0)
    gl = [p[1] for p in sat.get('vs_lum', [])] or [1.0]
    C = np.linspace(0.0, 0.4, 4001)
    if 'vs_sat' in sat:
        pts = sat['vs_sat']
        m = pchip([p[0] for p in pts], [p[1] for p in pts], C)
    else:
        m = np.ones_like(C)
    for g in (min(gl), max(gl)):
        out = C * (1.0 + K * (g * m - 1.0))
        if np.min(np.diff(out)) <= 0:
            i = int(np.argmin(np.diff(out)))
            raise LookError('saturation folds chroma (at luminance gain %.2f and up to 1.5x strength, output chroma falls '
                            'from %.4f at C %.3f as C rises: more saturated colours would come out less saturated): '
                            'make vs_sat fall more gently or lower saturation.strength' % (g, out[i], C[i]))


def lint(look):
    """Non-fatal warnings about a valid look (things that are legal but rarely intended)."""
    w = []
    sat = look.get('saturation') or {}
    if any(p[1] < 0.2 for p in sat.get('vs_lum', [])):
        w.append('saturation.vs_lum has gains below 0.2: those lightness ranges go nearly monochrome')
    t = dict(TONE_DEFAULT, **look.get('tone', {}))
    if 'tone' in look and t['ceiling'] < 0.85:
        w.append('tone.ceiling %.2f: display white will land at %.0f %%, a visibly dim picture' % (t['ceiling'], t['ceiling'] * 100))
    return w


def is_reference(look):
    """True for a grade's look reference {'name' or 'file', 'strength'} (no operations of its own)."""
    return isinstance(look, dict) and ('name' in look or 'file' in look) and not (set(look) & OP_KEYS) \
        and set(look) <= REF_KEYS | {'version', 'description', 'notes'}


_CACHE = {}


def resolve_look(look):
    """(look dict with operations, overall strength). Accepts a full look dict, or a grade's reference
    {'name' or 'file', 'strength'} which is loaded (cached by path and modification time)."""
    if look is None:
        return {}, 0.0
    if is_reference(look):
        key = look.get('file') or look['name']
        full = load_look(key)
        s = look.get('strength', 1.0)
        _num('look.strength', s, 0, 1.5)
        # the look's own overall strength (a look offered held back, e.g. looks.match_photo at 55 %) scales with the
        # reference's: a reference at 1.0 to a look kept at 0.55 applies it at 0.55, never at full strength
        return full, float(min(1.5, float(s) * float(full.get('strength', 1.0))))
    return look, float(look.get('strength', 1.0))


def validate(look):
    """Raise LookError with a clear message if the look is malformed or would fold / break the picture."""
    if not isinstance(look, dict):
        raise LookError('a look must be a JSON object')
    if look.get('type') == 'recipe':
        # [recipe] the artist's photo recipe (recipe.py): its own controls, plus glow / grain / local highlights
        import recipe as rc
        try:
            rc.validate(look)
        except rc.RecipeError as e:
            raise LookError(str(e))
        sp = {k: v for k, v in (look.get('spatial') or {}).items() if k != 'local_highlights'}
        if sp:
            validate({'spatial': sp})
        return look
    if 'type' in look:
        raise LookError('unknown look type %r (known: recipe)' % (look['type'],))
    for k in look:
        if k not in TOP_KEYS:
            raise LookError('unknown top-level key %r (known: %s)' % (k, ', '.join(sorted(TOP_KEYS))))
    if 'strength' in look:
        _num('strength', look['strength'], 0, 1.5)
    if 'tone' in look:
        _params('tone', look['tone'], SCHEMA['tone'])
    if 'tint' in look:
        t = look['tint']
        _params('tint', t, SCHEMA['tint'], extra=('points',))
        pts = t.get('points', [])
        if not isinstance(pts, list) or not pts:
            raise LookError('tint.points: expected a list of {"at", "hue", "chroma"}')
        last = -1
        for i, p in enumerate(pts):
            if not isinstance(p, dict) or set(p) != {'at', 'hue', 'chroma'}:
                raise LookError('tint.points[%d]: expected {"at": code 0..1, "hue": deg, "chroma": 0..0.05}' % i)
            _num('tint.points[%d].at' % i, p['at'], 0, 1)
            _num('tint.points[%d].hue' % i, p['hue'], 0, 360)
            _num('tint.points[%d].chroma' % i, p['chroma'], 0, 0.05)
            if p['at'] <= last:
                raise LookError('tint.points must be sorted by strictly increasing "at"')
            last = p['at']
    if 'hue_curves' in look:
        h = look['hue_curves']
        _params('hue_curves', h, SCHEMA['hue_curves'], extra=('hue_hue', 'hue_sat', 'hue_lum'))
        if 'hue_hue' in h:
            _points('hue_curves.hue_hue', h['hue_hue'], (0, 360), (-45, 45), periodic=True)
        if 'hue_sat' in h:
            _points('hue_curves.hue_sat', h['hue_sat'], (0, 360), (0, 2), periodic=True)
        if 'hue_lum' in h:
            _points('hue_curves.hue_lum', h['hue_lum'], (0, 360), (-0.1, 0.1), periodic=True)
    if 'convergence' in look:
        if not isinstance(look['convergence'], list):
            raise LookError('convergence: expected a list of zones')
        for i, z in enumerate(look['convergence']):
            _params('convergence[%d]' % i, z, SCHEMA['convergence_zone'], extra=('name',))
            for k in ('center', 'width', 'target'):
                if k not in z:
                    raise LookError('convergence[%d]: missing %r' % (i, k))
            if abs(_wrap(z['target'] - z['center'])) > z['width']:
                raise LookError('convergence[%d]: target %g lies outside the zone %g +- %g' % (i, z['target'], z['center'], z['width']))
    if 'saturation' in look:
        s = look['saturation']
        _params('saturation', s, SCHEMA['saturation'], extra=('vs_lum', 'vs_sat'))
        if 'vs_lum' in s:
            _points('saturation.vs_lum', s['vs_lum'], (0, 1), (0, 2))
        if 'vs_sat' in s:
            _points('saturation.vs_sat', s['vs_sat'], (0, 0.4), (0, 2))
        _check_chroma_monotone(s)
    if 'skin' in look:
        _params('skin', look['skin'], SCHEMA['skin'])
        sk = dict(SKIN_DEFAULT, **look['skin'])
        if sk['chroma_min'] >= sk['chroma_max']:
            raise LookError('skin: chroma_min must be below chroma_max')
    if 'spatial' in look:
        sp = look['spatial']
        if not isinstance(sp, dict) or set(sp) - {'glow', 'grain'}:
            raise LookError('spatial: expected an object with optional "glow" and "grain"')
        if 'glow' in sp:
            g = sp['glow']
            _params('spatial.glow', g, {k: v for k, v in SCHEMA['glow'].items() if k != 'tint'}, extra=('tint',))
            tint = g.get('tint', GLOW_DEFAULT['tint'])
            if not (isinstance(tint, list) and len(tint) == 3):
                raise LookError('spatial.glow.tint: expected [r, g, b] multipliers')
            for i, c in enumerate(tint):
                _num('spatial.glow.tint[%d]' % i, c, *SCHEMA['glow']['tint'])
        if 'grain' in sp:
            _params('spatial.grain', sp['grain'], SCHEMA['grain'], extra=('asked',))
    # hue maps must stay monotone (no folding of the hue circle)
    hues = np.arange(0.0, 360.0, 0.1)
    for name, f in (('hue_curves.hue_hue', _hue_hue_map(look, 1.0)), ('convergence', _convergence_map(look, 1.0))):
        if f is None:
            continue
        mapped = np.unwrap(np.radians(hues + f(hues)))
        if np.min(np.diff(mapped)) <= 0:
            raise LookError('%s folds the hue circle (the mapped hue is not monotone): use smaller shifts or a wider zone' % name)
    return look


# ---------------------------------------------------------------------------------------------------------------------
# operations. Each takes OkLab (..., 3) and returns OkLab; strength 0 returns the input exactly.


def tone_curve(v, t):
    """Display code value (neutral-equivalent) -> display code value. Monotone, continuous, C1 except at v = 0."""
    p = t['pivot']
    vp = np.maximum(v, 0.0)
    out = p * (vp / p) ** t['contrast'] + np.minimum(v, 0.0)        # contrast about the pivot (0 stays 0)
    lift = 4.0 * out * (1.0 - out) * t['mid_lift']                    # mid-tone lift, zero at 0 and 1
    out = out + np.where((out > 0) & (out < 1), lift, 0.0)
    out = t['black'] + (1.0 - t['black']) * out                      # black level (lifted blacks)
    c, s = t['ceiling'], t['softness']
    w = _pre_shoulder_white(t)                                        # where display white is before the shoulder
    if w > c:                                                          # shoulder: exponential roll, white lands at c
        k = min(c * (1.0 - s * 0.5), c - 1e-4)                        # knee: softness 1 starts the roll at half the ceiling
        D = _shoulder_scale(w - k, c - k)
        out = np.where(out > k, k + D * (1.0 - np.exp(-(out - k) / D)), out)
    return out


def _pre_shoulder_white(t):
    p = t['pivot']
    w = p * (1.0 / p) ** t['contrast']
    if 0 < w < 1:
        w = w + 4.0 * w * (1.0 - w) * t['mid_lift']
    return t['black'] + (1.0 - t['black']) * w


def _shoulder_scale(u, target):
    """D with D (1 - exp(-u / D)) = target (0 < target < u): the shoulder k + D (1 - exp(-(x - k) / D)) has slope 1 at
    the knee k and passes exactly through (k + u, k + target). LHS rises with D from 0 to u; bisection."""
    lo, hi = 1e-9, 1.0
    while hi * (1.0 - math.exp(-u / hi)) < target:
        hi *= 2.0
        if hi > 1e9:
            return hi
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        if mid * (1.0 - math.exp(-u / mid)) < target:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def op_tone(lab, t, strength):
    L = lab[..., 0]
    v = _l_to_code(L)
    v2 = tone_curve(v, t)
    L2 = _code_to_l(v2)
    # chroma follows lightness when it drops (contrast crush), but is not boosted when blacks are lifted
    r = np.clip((L2 + 0.02) / (np.maximum(L, 0.0) + 0.02), 0.0, 1.0)
    out = np.stack([L2, lab[..., 1] * r, lab[..., 2] * r], -1)
    return lab + strength * (out - lab)


def op_tint(lab, tint, strength):
    pts = tint['points']
    at = np.array([p['at'] for p in pts])
    da = np.array([p['chroma'] * math.cos(math.radians(p['hue'])) for p in pts])
    db = np.array([p['chroma'] * math.sin(math.radians(p['hue'])) for p in pts])
    v = np.clip(_l_to_code(lab[..., 0]), 0.0, 1.0)
    out = lab.copy()
    out[..., 1] += strength * pchip(at, da, v)
    out[..., 2] += strength * pchip(at, db, v)
    return out


def _lch(lab):
    C = np.hypot(lab[..., 1], lab[..., 2])
    h = np.degrees(np.arctan2(lab[..., 2], lab[..., 1])) % 360.0
    return lab[..., 0], C, h


def _from_lch(L, C, h):
    hr = np.radians(h)
    return np.stack([L, C * np.cos(hr), C * np.sin(hr)], -1)


CHROMA_RAMP = 0.02   # hue-dependent operations fade in between C = 0 and this (the hue of a near-neutral is noise)


def _hue_hue_map(look, s):
    pts = look.get('hue_curves', {}).get('hue_hue')
    if not pts:
        return None
    k = s * look['hue_curves'].get('strength', 1.0)
    return lambda h: k * periodic_pchip(pts, h)


def _convergence_map(look, s):
    zones = look.get('convergence') or []
    if not zones:
        return None

    def f(h):
        h2 = np.asarray(h, dtype=np.float64)
        for z in zones:
            d = _wrap(h2 - z['center']) / z['width']
            w = np.where(np.abs(d) < 1.0, np.cos(np.clip(d, -1, 1) * math.pi / 2) ** 2, 0.0)  # raised cosine window
            h2 = h2 + s * z.get('strength', 1.0) * w * _wrap(z['target'] - h2)
        return _wrap(h2 - h)
    return f


def op_hue_curves(lab, hc, strength):
    L, C, h = _lch(lab)
    wc = _smoothstep(0.0, CHROMA_RAMP, C)
    k = strength * hc.get('strength', 1.0)
    if 'hue_hue' in hc:
        h = h + k * wc * periodic_pchip(hc['hue_hue'], h)
    if 'hue_sat' in hc:
        C = C * (1.0 + k * wc * (periodic_pchip(hc['hue_sat'], h) - 1.0))
    if 'hue_lum' in hc:
        L = L + k * wc * periodic_pchip(hc['hue_lum'], h)
    return _from_lch(L, C, h)


def op_convergence(lab, zones, strength):
    L, C, h = _lch(lab)
    wc = _smoothstep(0.0, CHROMA_RAMP, C)
    f = _convergence_map({'convergence': zones}, strength)
    return _from_lch(L, C, h + wc * f(h))


def op_saturation(lab, sat, strength):
    L, C, h = _lch(lab)
    k = strength * sat.get('strength', 1.0)
    m = np.ones_like(C)
    if 'vs_lum' in sat:
        pts = sat['vs_lum']
        m = m * pchip([p[0] for p in pts], [p[1] for p in pts], np.clip(_l_to_code(L), 0, 1))
    if 'vs_sat' in sat:
        pts = sat['vs_sat']
        m = m * pchip([p[0] for p in pts], [p[1] for p in pts], C)
    return _from_lch(L, C * (1.0 + k * (m - 1.0)), h)


def skin_weight(lab, sk):
    """Soft skin qualifier 0..1 over OkLCh hue and chroma."""
    _, C, h = _lch(lab)
    d = np.abs(_wrap(h - sk['hue'])) / sk['width']
    wh = np.where(d < 1.0, np.cos(np.clip(d, 0, 1) * math.pi / 2) ** 2, 0.0)
    lo, hi = sk['chroma_min'], sk['chroma_max']
    soft = 0.25 * (hi - lo)
    wcr = _smoothstep(lo - soft * 0.5, lo + soft * 0.5, C) * (1.0 - _smoothstep(hi - soft, hi + soft, C))
    return wh * wcr


def _soft_limit(delta, m):
    """Scale displacement vectors so that their length approaches m smoothly (about unchanged when much shorter)."""
    if m <= 0:
        return delta * 0.0
    mag = np.sqrt(np.sum(delta * delta, -1, keepdims=True))
    return delta * (1.0 + (mag / m) ** 4) ** -0.25   # ~1 well below m, |result| -> m for large moves; smooth


def op_skin(before, after, sk, strength):
    """Limit the colour (a, b) displacement before -> after inside the skin qualifier to about sk['limit'] and the
    lightness displacement to sk['limit_l'], both with a soft knee; then ease skin hue towards target_hue."""
    w = strength * skin_weight(before, sk)[..., None]
    delta = after - before
    lim = np.concatenate([_soft_limit(delta[..., :1], sk['limit_l']), _soft_limit(delta[..., 1:], sk['limit'])], -1)
    out = before + delta * (1 - w) + lim * w
    if sk['ease'] > 0:
        L, C, h = _lch(out)
        h = h + w[..., 0] * sk['ease'] * _wrap(sk['target_hue'] - h)
        out = _from_lch(L, C, h)
    return out


def apply_look(rgb, look, strength=None):
    """Linear Rec.709 display light (..., 3) -> linear Rec.709 display light.

    `look` is a full look dict, or a grade's reference {'name' or 'file', 'strength'} (as colorsci passes it), which is
    loaded from looks/ (or the file) and applied at the reference's strength. `strength` (0..1.5) overrides both."""
    look, s = resolve_look(look)
    if strength is not None:
        _num('strength', strength, 0, 1.5)
        s = float(strength)
    rgb = np.asarray(rgb, dtype=np.float64)
    if look.get('type') == 'recipe':
        raise LookError('a recipe look develops scene light: use it as a grade\'s look (colorsci), not on display light')
    if s == 0.0 or not (set(look) & OP_KEYS):
        return rgb.copy()
    before = linear709_to_oklab(rgb)
    lab = before
    if 'tone' in look:
        t = dict(TONE_DEFAULT, **look['tone'])
        lab = op_tone(lab, t, t['strength'])
    toned = lab                       # skin protection limits what happens AFTER the tone curve: skin follows the tone
    if 'tint' in look:
        lab = op_tint(lab, look['tint'], look['tint'].get('strength', 1.0))
    if 'hue_curves' in look:
        lab = op_hue_curves(lab, look['hue_curves'], 1.0)
    if look.get('convergence'):
        lab = op_convergence(lab, look['convergence'], 1.0)
    if 'saturation' in look:
        lab = op_saturation(lab, look['saturation'], 1.0)
    if 'skin' in look:
        sk = dict(SKIN_DEFAULT, **look['skin'])
        lab = op_skin(toned, lab, sk, sk['strength'])
    lab = before + s * (lab - before)
    return oklab_to_linear709(lab)


# ---------------------------------------------------------------------------------------------------------------------
# spatial operations as an ffmpeg filter-graph snippet


_TAG = 0

# std(noise) / std(gblur(noise)) for ffmpeg 7.1 gblur at sigma (measured on a flat grey 1080p frame; see LOOKS.md)
GRAIN_BLUR_TABLE = [(0.0, 1.0), (0.5, 1.467), (0.6, 1.654), (0.8, 2.090), (1.0, 2.583), (1.2, 3.108), (1.5, 3.925),
                    (2.0, 5.300), (2.5, 6.654), (3.0, 7.972), (4.0, 10.500)]


def _grain_blur_gain(sigma):
    if GRAIN_BLUR_TABLE:
        xs, ys = zip(*GRAIN_BLUR_TABLE)
        return float(np.interp(sigma, xs, ys))
    return max(1.0, 2.0 * math.sqrt(math.pi) * sigma)


def filtergraph(look, width, height, strength=None):
    """ffmpeg snippet for the look's spatial operations (glow / halation, grain), or '' if there are none.

    Insert it in render.py's per-segment chain directly AFTER 'lut3d=...' (frames are gbrp16le, Rec.709 code values,
    full range) and BEFORE the 'scale=out_color_matrix=bt709:out_range=tv' conversion. The snippet starts and ends with
    a ',' so it can be spliced in verbatim: '...lut3d=file=X:interp=tetrahedral' + snippet + 'scale=...'. Radii and
    grain size are given for a 1080-line picture and scale with `height`. Uses no labels outside its own (prefixed
    with a per-call unique tag), so several segments can each carry one."""
    look, s = resolve_look(look)
    look = honour_preferences(look)
    if strength is not None:
        _num('strength', strength, 0, 1.5)
        s = float(strength)
    sp = look.get('spatial') or {}
    try:  # [filmmemory] the artist's "no added grain" is honoured by every render (filmmemory.py)
        import filmmemory
        sp = filmmemory.honour_spatial(sp)
    except ImportError:
        pass
    glow = dict(GLOW_DEFAULT, **sp.get('glow', {}))
    grain = dict(GRAIN_DEFAULT, **{k: v for k, v in sp.get('grain', {}).items() if k != 'asked'})
    k = height / 1080.0
    global _TAG
    _TAG += 1
    tag = 'lk%d' % _TAG
    parts = []
    # where the look (colour part) puts display white, per channel, in 16-bit codes: the spatial steps never push a
    # pixel above it (a warm white ceiling keeps its colour; pixels the LUT already put higher are not raised further)
    if look.get('type') == 'recipe':
        cm = np.full(3, 65535.0)      # [recipe] its white is the display's: the guard only keeps glow / grain legal
    else:
        cm = np.clip(encode(apply_look(np.ones((1, 3)), look, s))[0], 0.0, 1.0) * 65535.0
    if glow['amount'] * s > 0:
        thr = glow['threshold']
        tr, tg, tb = glow['tint']
        # bright-pass on code values (soft knee: (v - thr) / (1 - thr), linear), blur, tint, screen
        bp = "lutrgb=r='min(max(val/maxval-%.4f,0)/%.4f,1)*maxval':g='min(max(val/maxval-%.4f,0)/%.4f,1)*maxval':" \
             "b='min(max(val/maxval-%.4f,0)/%.4f,1)*maxval'" % ((thr, 1 - thr) * 3)
        amt = min(glow['amount'] * s, 1.0)
        parts.append("split[%sa][%sb];[%sb]%s,gblur=sigma=%.2f:steps=3,colorchannelmixer=rr=%.3f:gg=%.3f:bb=%.3f[%sg];"
                     "[%sa][%sg]blend=all_mode=screen:all_opacity=%.4f"
                     % (tag, tag, tag, bp, glow['radius'] * k, tr, tg, tb, tag, tag, tag, amt))
    if grain['amount'] * s > 0:
        # monochrome grain: a mid-grey layer with identical noise in R, G and B (same seed), softened to the grain
        # size, mixed in with grain-merge (A + B - 0.5). Amplitude compensated for the blur.
        sz = grain['size'] * k
        sigma = 0.5 * sz
        blur = ',gblur=sigma=%.2f' % sigma if sz > 1.01 else ''
        # keep the grain's visible strength independent of resolution: a Gaussian blur of white noise divides its
        # standard deviation by about GRAIN_BLUR_GAIN(sigma) (measured on ffmpeg's gblur); below 1 px grain size the
        # noise cannot be finer than a pixel, so it is weakened by sqrt(sz) instead (measured: same std over the same
        # screen footprint as at 1080p / 2160p)
        amp = grain['amount'] * s * (_grain_blur_gain(sigma) if blur else math.sqrt(min(sz, 1.0)))
        strength_i = int(round(min(100, amp * 100 / 0.2 * 0.5 + 0.5)))
        parts.append('split[%sc][%sd];[%sd]format=gray,lut=c0=128,noise=c0s=%d:c0f=t%s,'
                     'scale=in_range=pc:out_range=pc,format=gbrp16le[%sn];'
                     '[%sc][%sn]blend=all_mode=grainmerge:all_opacity=1'
                     % (tag, tag, tag, strength_i, blur, tag, tag, tag))
    if not parts:
        return ''
    # ceiling guard: out = min(spatial result, max(pre-spatial picture, W)) per channel. Glow and grain may approach
    # but never pass the look's white W (a warm white keeps its colour); pixels the LUT already put above W are never
    # raised further. Built from lutrgb (a 64K table) and the built-in darken blend: cheap even at 4K (a per-pixel
    # blend expression was tried and was far too slow).
    lim = "lutrgb=r='max(val,%d)':g='max(val,%d)':b='max(val,%d)'" % tuple(int(round(c)) for c in cm)
    return (',split[%sp][%sq];[%sq]%s[%sl];[%sp]' % (tag, tag, tag, lim, tag, tag) + ','.join(parts) +
            '[%sx];[%sx][%sl]blend=all_mode=darken,' % (tag, tag, tag))


# ---------------------------------------------------------------------------------------------------------------------
# loading


def list_looks():
    return sorted(os.path.splitext(os.path.basename(p))[0] for p in glob.glob(os.path.join(LOOK_DIR, '*.json')))


def options(base=None, strengths=(0.5, 1.0)):
    """Look options for the artist: each shipped look (except neutral) on top of `base` (a grade dict), as grade
    references at the given strengths: [{'id', 'name', 'grade'}]."""
    base = dict(base or {})
    out = []
    for name in list_looks():
        if name == 'neutral':
            continue
        for s in strengths:
            out.append({'id': 'look:%s@%g' % (name, s), 'name': '%s %d %%' % (name.replace('-', ' ').capitalize(), round(s * 100)),
                        'grade': dict(base, look={'name': name, 'strength': s})})
    return out


def load_look(name_or_path):
    if not isinstance(name_or_path, str):
        raise LookError('load_look: expected a look name or a path, got %r' % (name_or_path,))
    p = name_or_path
    if not os.path.exists(p):
        p = os.path.join(LOOK_DIR, name_or_path if name_or_path.endswith('.json') else name_or_path + '.json')
    if not os.path.exists(p):
        raise LookError('no look %r (available: %s)' % (name_or_path, ', '.join(list_looks())))
    key = (os.path.abspath(p), os.stat(p).st_mtime_ns)
    if key not in _CACHE:
        with open(p) as f:
            try:
                look = json.load(f)
            except json.JSONDecodeError as e:
                raise LookError('%s: not valid JSON (%s)' % (p, e))
        _CACHE[key] = validate(look)
    return honour_preferences(copy.deepcopy(_CACHE[key]))


def honour_preferences(look):
    """[recipe] The artist's standing preferences (artistprefs.py) applied to a look as it is offered and rendered:
    with "no added grain" on, a look's grain is left out unless the artist asked for grain on this look
    (spatial.grain.asked). Returns the look (a copy when something was left out)."""
    sp = (look or {}).get('spatial') if isinstance(look, dict) else None
    if not sp or 'grain' not in sp or (sp.get('grain') or {}).get('asked'):
        return look
    try:
        import artistprefs
        if not artistprefs.is_on('no_added_grain'):
            return look
    except ImportError:
        return look
    out = copy.deepcopy(look)
    out['spatial'].pop('grain', None)
    if not out['spatial']:
        out.pop('spatial')
    return out


def prefilter(look, grade, width, height):
    """[recipe] ffmpeg graph piece for the look's spatial stage BEFORE the grade LUT (the photo recipe's local
    Highlights, recipe.prefilter), or ''. Splice it in front of 'lut3d=file=' (render.picture_chain(pre=...))."""
    if look is None:
        return ''
    full, s = resolve_look(look)
    if full.get('type') != 'recipe':
        return ''
    import recipe as rc
    return rc.prefilter(dict(full, strength=s), grade or {}, width, height)


def bake_look_lut(look, size=33, strength=None):
    """The look alone as a display-referred table (Rec.709 code in -> Rec.709 code out): a numpy array (size^3, 3), red
    fastest (the .cube order); for tests and previews. Use size 65 whenever a look is folded into a render LUT."""
    grid = np.linspace(0.0, 1.0, size)
    b, g, r = np.meshgrid(grid, grid, grid, indexing='ij')
    code = np.stack([r.ravel(), g.ravel(), b.ravel()], 1)
    return encode(apply_look(code ** 2.4, look, strength))


def encode(display_linear):
    """Preview encode: soft gamut compression into Rec.709 (as the engine does), then BT.1886."""
    import colorsci as cs
    return cs.bt1886_encode(cs.gamut_compress(display_linear, cs.REC709_THRESHOLD, cs.REC709_LIMIT))


# ---------------------------------------------------------------------------------------------------------------------
# chart


def hue_lightness_chart(w=720, h=240, chroma=0.11):
    """Display-linear test chart: OkLCh hue across, OkLab L down (0.95..0.25) at fixed chroma, and a grey ramp below."""
    hue = np.linspace(0, 360, w, endpoint=False)
    L = np.linspace(0.95, 0.25, h)
    hh, LL = np.meshgrid(hue, L)
    rgb = oklab_to_linear709(_from_lch(LL, np.full_like(LL, chroma), hh))
    ramp = np.repeat(np.linspace(0, 1, w)[None, :] ** 2.4, 30, 0)[..., None].repeat(3, -1)
    return np.concatenate([rgb, ramp], 0)


def draw_chart(look, out, strength=None):
    from PIL import Image, ImageDraw
    W = 1500
    img = Image.new('RGB', (W, 830), (28, 28, 30))
    d = ImageDraw.Draw(img)
    d.text((20, 10), 'look: %s  (strength %.2f)  %s' % (look.get('name', '?'), float(look.get('strength', 1.0) if strength is None
                                                                                       else strength), look.get('description', '')[:140]), fill=(230, 230, 230))

    def panel(x0, y0, pw, ph, title, xr, yr, curves, ref=None, bg=None):
        if bg is not None:
            img.paste(Image.fromarray(bg).resize((pw, ph)), (x0, y0))
        d.rectangle([x0, y0, x0 + pw, y0 + ph], outline=(120, 120, 120))
        d.text((x0, y0 - 14), title, fill=(220, 220, 220))
        X = lambda x: x0 + (x - xr[0]) / (xr[1] - xr[0]) * pw
        Y = lambda y: y0 + ph - (y - yr[0]) / (yr[1] - yr[0]) * ph
        if ref is not None:
            d.line([(X(xr[0]), Y(ref)), (X(xr[1]), Y(ref))], fill=(90, 90, 90))
        for xs, ys, col in curves:
            d.line([(X(a), Y(b)) for a, b in zip(xs, ys)], fill=col, width=2)
        d.text((x0 + 2, y0 + ph + 2), '%g' % xr[0], fill=(150, 150, 150))
        d.text((x0 + pw - 30, y0 + ph + 2), '%g' % xr[1], fill=(150, 150, 150))
        d.text((x0 - 34, y0), '%g' % yr[1], fill=(150, 150, 150))
        d.text((x0 - 34, y0 + ph - 10), '%g' % yr[0], fill=(150, 150, 150))

    s = float(look.get('strength', 1.0) if strength is None else strength)
    # 1 tone curve on neutrals: what the whole look does to a grey ramp (code in -> code out)
    v = np.linspace(0, 1, 256)
    grey = np.stack([v ** 2.4] * 3, -1)
    outg = apply_look(grey, look, s)
    y_out = np.clip(outg @ np.array([0.2126, 0.7152, 0.0722]), 0, None) ** (1 / 2.4)
    d.text((60, 365), 'display white -> %.1f %%   black -> %.1f %%  (luma code)' % (y_out[-1] * 100, y_out[0] * 100), fill=(230, 230, 230))
    panel(60, 50, 300, 300, 'neutral ramp: luma code in -> out', (0, 1), (0, 1),
          [(v, v, (90, 90, 90)), (v, y_out, (240, 240, 240))])
    # 2 tint by luminance: OkLab a / b of the output of a grey ramp
    lab = linear709_to_oklab(outg)
    panel(430, 50, 300, 300, 'neutral ramp: OkLab a (red) / b (yellow) x100', (0, 1), (-3, 3),
          [(v, lab[:, 1] * 100, (230, 90, 90)), (v, lab[:, 2] * 100, (230, 210, 60))], ref=0)
    # 3 output grey ramp as swatches
    ramp_img = (np.clip(encode(outg), 0, 1) * 255).astype(np.uint8)[None].repeat(40, 0)
    ramp_in = (np.clip(grey ** (1 / 2.4), 0, 1) * 255).astype(np.uint8)[None].repeat(40, 0)
    d.text((800, 36), 'grey ramp before / after (tint shows here)', fill=(220, 220, 220))
    img.paste(Image.fromarray(ramp_in).resize((640, 40)), (800, 50))
    img.paste(Image.fromarray(ramp_img).resize((640, 40)), (800, 95))
    # 4 hue curves measured on the chart's mid row (L 0.7, C 0.11): hue shift, chroma ratio, L shift
    hues = np.linspace(0, 360, 361)
    lab_in = _from_lch(np.full(361, 0.7), np.full(361, 0.11), hues)
    lab_o = linear709_to_oklab(apply_look(oklab_to_linear709(lab_in), look, s))
    _, Co, ho = _lch(lab_o)
    strip = (np.clip(encode(oklab_to_linear709(lab_in)), 0, 1) * 255).astype(np.uint8)[None].repeat(8, 0)
    for i, (title, ys, ref, floor, unit) in enumerate((
            ('hue shift (deg) vs hue, L .7 C .11', _wrap(ho - hues), 0.0, 2.0, 'deg'),
            ('chroma ratio vs hue', Co / 0.11, 1.0, 0.05, 'x'),
            ('OkLab L shift x100 vs hue', (lab_o[:, 0] - 0.7) * 100, 0.0, 0.5, 'L x100'))):
        x0, y0 = [(800, 170), (800, 290), (800, 410)][i]
        # axes scaled to the curve (x1.3, with a floor) so that small, real shifts stay readable
        dev = ys - ref
        span = max(float(np.max(np.abs(dev))) * 1.3, floor)
        jmin, jmax = int(np.argmin(dev)), int(np.argmax(dev))
        title = '%s   [min %+.3g %s at %d deg, max %+.3g %s at %d deg]' % (
            title, dev[jmin], unit, hues[jmin], dev[jmax], unit, hues[jmax])
        panel(x0, y0, 640, 90, title, (0, 360), (round(ref - span, 3), round(ref + span, 3)),
              [(hues, ys, (240, 240, 240))], ref=ref)
        img.paste(Image.fromarray(strip).resize((640, 6)), (x0, y0 + 91))
    # 5 before / after hue-by-lightness chart
    chart = hue_lightness_chart()
    before = (np.clip(encode(chart), 0, 1) * 255).astype(np.uint8)
    after = (np.clip(encode(apply_look(chart, look, s)), 0, 1) * 255).astype(np.uint8)
    d.text((60, 520), 'before: OkLCh hue across (0..360), lightness down, C 0.11; grey ramp below', fill=(220, 220, 220))
    img.paste(Image.fromarray(before), (60, 535))
    d.text((780, 520), 'after', fill=(220, 220, 220))
    img.paste(Image.fromarray(after), (780, 535))
    if 'skin' in look:
        sk = dict(SKIN_DEFAULT, **look['skin'])
        for x in (sk['hue'] - sk['width'], sk['hue'] + sk['width']):
            for x0 in (60, 780):
                xx = x0 + (x % 360) / 360 * 720
                d.line([(xx, 535), (xx, 540)], fill=(255, 255, 255), width=2)
        d.text((60, 810), 'white ticks: skin qualifier hue range', fill=(170, 170, 170))
    img.save(out)


# ---------------------------------------------------------------------------------------------------------------------
# command line


def _load_picture(path, grades=None, clip=None, squeeze=1.0, aspect=16 / 9):
    """Display-linear picture: a Rec.709 image as is, or an S-Log3 frame through a grade, de-squeezed like render.py."""
    from PIL import Image
    im = Image.open(path).convert('RGB')
    if squeeze != 1.0:
        w, h = im.size
        if w * squeeze / h > aspect:
            cw = int(round(h * aspect / squeeze / 2)) * 2
            im = im.crop(((w - cw) // 2, 0, (w - cw) // 2 + cw, h))
        im = im.resize((int(round(h * aspect)), h), Image.LANCZOS)
    code = np.asarray(im, dtype=np.float64) / 255.0
    import colorsci as cs
    if grades:
        with open(grades) as f:
            g = json.load(f)
        g = g.get('grades', g)[clip]
        code = cs.grade_transform(code.reshape(-1, 3), g).reshape(code.shape)
    return cs.bt1886_decode(code)


def main(argv=None):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('list')
    v = sub.add_parser('validate')
    v.add_argument('looks', nargs='+')
    a = sub.add_parser('apply')
    a.add_argument('image')
    a.add_argument('--look', required=True)
    a.add_argument('--strength', type=float)
    a.add_argument('--out', required=True)
    a.add_argument('--grades', help='grades.json: treat IMAGE as an S-Log3 frame and grade it first')
    a.add_argument('--clip', help='grade id in --grades')
    a.add_argument('--squeeze', type=float, default=1.0, help='anamorphic squeeze to undo (1.6 for the anamorphic clips)')
    a.add_argument('--side-by-side', action='store_true', help='write before | after')
    c = sub.add_parser('chart')
    c.add_argument('--look', required=True)
    c.add_argument('--strength', type=float)
    c.add_argument('--out', required=True)
    g = sub.add_parser('filtergraph')
    g.add_argument('--look', required=True)
    g.add_argument('--width', type=int, default=3840)
    g.add_argument('--height', type=int, default=2160)
    args = ap.parse_args(argv)
    if args.cmd == 'apply' and args.grades and not args.clip:
        a.error('--grades needs --clip (the grade id to use)')
    for k in ('strength',):
        if getattr(args, k, None) is not None and not 0 <= args.strength <= 1.5:
            ap.error('--strength %g is out of range [0, 1.5]' % args.strength)
    try:
        if args.cmd == 'list':
            for n in list_looks():
                lk = load_look(n)
                print('%-16s %s' % (n, lk.get('description', '')))
        elif args.cmd == 'validate':
            for p in args.looks:
                lk = load_look(p)
                print('ok', p)
                for w in lint(lk):
                    print('  warning:', w)
        elif args.cmd == 'apply':
            from PIL import Image
            look = load_look(args.look)
            lin = _load_picture(args.image, args.grades, args.clip, args.squeeze)
            out = encode(apply_look(lin, look, args.strength))
            if args.side_by_side:
                out = np.concatenate([encode(lin), out], 1)
            Image.fromarray((np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8)).save(args.out)
            print(args.out)
        elif args.cmd == 'chart':
            draw_chart(load_look(args.look), args.out, args.strength)
            print(args.out)
        elif args.cmd == 'filtergraph':
            print(filtergraph(load_look(args.look), args.width, args.height))
    except LookError as e:
        sys.exit('look error: %s' % e)
    except (OSError, KeyError) as e:
        sys.exit('error: %s' % (e if not isinstance(e, KeyError) else 'no grade %s in %s' % (e, args.grades)))


if __name__ == '__main__':
    main()
