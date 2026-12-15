# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Grade engine v2: a pure, per-pixel, vectorised function from camera log code values to display code values, fully
described by one JSON-serialisable grade dict (see GRADE_ENGINE.md for the model, the evidence behind the choices and
porting notes). Only numpy is required.

Signal path implemented by :func:`grade_transform` (layer letters as in GRADE_ENGINE.md):

  A  camera-referred
       S-Log3 code (full range R'G'B', 0..1) -> scene-linear camera RGB (0.18 = 18 % grey)
       -> per-channel black ('black', v1) -> neutral flare offset ('flare', scalar, luminance based, keeps hue)
       -> camera RGB -> working space (linear Rec.2020, D65)
       -> highlight desaturation near sensor clip ('clip_code', 'clip_soft', 'clip_desat'), towards the colour that
          the white balance maps onto grey, so clipped white ends up neutral instead of a tinted plateau
  B  scene-referred (linear Rec.2020)
       white balance ('neutral', CAT16 von Kries) x creative white trims ('temp', 'tint') x exposure
       -> shadow / highlight exposure trims ('shadows', 'highlights', smooth luminance masks)
       -> contrast about 'pivot' -> three-way balance ('balance': shadows / midtones / highlights) -> 'saturation'
  C  display rendering
       gamut compression (ACES RGC style) -> highlight remap so that 'scene_white' reaches 'white_level'
       -> tone scale (ACES 2.0 Daniele curve, mid grey -> 10 %), per channel or on max(RGB) with a path to white
          ('tone_mode', 'shoulder_desat') -> linear Rec.709 display light
  D  display-referred secondaries ('secondaries': qualified corrections in OkLCh)
  E  look hook ('look': looks.apply_look on linear Rec.709 display light)
  F  gamut compression into Rec.709 -> soft peak limit ('peak_knee') -> display encode ('display_gamma', BT.1886 2.4)

Grade dict parameters (unit; neutral value; allowed range). Missing keys take the neutral value. A dict without
"version" (or version 1) is a v1 dict: for it the five defaults introduced in v2 are switched off so it
renders exactly as before (marked [v1: ...]).

  version          int; 2                       1 = v1 dict semantics, 2 = this engine
  gamma            'S-Log3' (only input implemented)
  gamut            'S-Gamut3' | 'S-Gamut3.Cine' | 'Rec.2020' | 'Rec.709'
  -- A --
  black            [r, g, b] scene-linear camera RGB subtracted per channel (v1); [0,0,0]; each -0.05..0.2
                   (per-channel subtraction tints the shadows when the three values differ: prefer 'flare')
  flare            scene-linear luminance subtracted with a soft toe, rgb *= Y / (Y + flare): hue and saturation of
                   every pixel are kept, a neutral stays neutral; 0; 0..0.1
  clip_code        camera code value (0..1) of sensor clip; 0.875 (measured: the cached a6500 S-Log3 frames
                   plateau at 8-bit 224/255 at every ISO from 800 to 25600); 0.5..1
  clip_soft        width of the desaturation ramp below clip_code, in code value; 0.12 (about 1.6 stops, a narrower
                   ramp is not reproduced accurately by a 33^3 LUT); 0.005..0.3
  clip_desat       strength of the blend towards neutral at clip; 1 [v1: 0]; 0..1. The ramp runs on a smooth maximum
                   of the three camera codes (clip_norm, a 24-norm, within 4.5 % of max for one-channel clips); the
                   neutral target has the pixel's luminance, but at least 0.3 x its largest working channel
  -- B --
  exposure         stops; 0; -8..8
  neutral          [log2(R/G), log2(B/G)] in the working space of the colour that should become neutral; [0, 0];
                   each -3..3   (technical white balance, von Kries in CAT16 cone space, luminance preserving)
  temp             creative white trim along the daylight locus, + = warmer; 0; -50..50. Unit: one step moves a
                   neutral by 0.002 in CIE 1976 u'v' (about two MacAdam steps, the threshold at which two neutrals
                   side by side look different; about 3.9 mired at D65). The step is taken at the D65 output white,
                   so it is the same perceptual size in every shot.
  tint             creative white trim across the locus, + = magenta, - = green; 0; -50..50; same unit as temp
  shadows          stops added below mid grey, full effect 3.5 stops under grey (smooth mask); 0; -1.8..1.8
  highlights       stops added above mid grey, full effect 3.5 stops over grey (smooth mask); 0; -1.8..1.8
  contrast         power on luminance about 'pivot' (1 = none); 1; 0.5..2
  pivot            scene-linear luminance that contrast leaves alone; 0.18; 0.02..1
  balance          {'shadows': [temp, tint], 'midtones': [temp, tint], 'highlights': [temp, tint]}, same unit as
                   temp / tint, applied with luminance masks that sum to one (shadows below -0.5 stop, highlights
                   above +0.5 stop, smooth over 3 stops); all zero; each -20..20
  saturation       scene-linear saturation about luminance; 1; 0..2
  -- C --
  scene_white      scene-linear value (after layers A and B) that should reach 'white_level'; 'auto' = the sensor
                   clip (clip_code on all channels) pushed through layers A and B; None = standard ACES curve
                   (r_hit 128, i.e. no remap) ['auto' in v2; v1: None]; None | 'auto' | 0.5..10000
  white_level      display-linear level that scene_white should reach; 0.9 (95.7 % signal); 0.5..0.99. The remap is
                   bounded (HL_MAX_SLOPE 1.5x code slope, HL_SKIN_SHIFT 0.05 stop at scene 0.5): below a scene white of
                   about 3 the level is not fully reached (85 % at W 1.36). Prefer one scene_white per shoot:
                   shared_scene_white(grades)
  hl_knee          stops above mid grey where the highlight remap starts (the solver may raise it in 1/8 stop
                   steps to stay within the bounds); 1.0; 0.5..3
  tone_mode        'channel' (tone scale per RGB channel) | 'norm' (on max(R,G,B), hue preserving); 'norm'
                   [v1: 'channel']. Per channel loses 15-30 % saturation per stop of exposure and skews bright
                   practicals by up to 8 deg hue on the cached frames; norm keeps both (GRADE_ENGINE.md)
  shoulder_desat   'norm' mode only: blend towards neutral (path to white) in the shoulder; 0.6; 0..1
  -- D --
  secondaries      list of qualified corrections, applied in order, each
                     {'name': str, 'qualifier': {...}, 'hue_shift': deg 0, 'chroma_gain': 1 (0..3),
                      'lightness_gain': 1 (0.5..2), 'lightness_offset': 0 (-0.2..0.2), 'strength': 1 (0..1)}
                   qualifier (OkLCh of linear Rec.709 display light):
                     {'hue': deg, 'hue_width': deg full width of the flat top (0..360), 'hue_soft': deg (1..180),
                      'chroma': [lo, hi], 'chroma_soft', 'lightness': [lo, hi], 'lightness_soft', 'invert': bool}
                   see QUALIFIERS for skin (fitted to faces in this footage) / sky / foliage starting points and
                   qualifier_matte() to show a matte

Unknown keys: a key close to a parameter name is an error ('expsure' -> did you mean 'exposure'?), others are
warnings (warnings.warn once); keys starting with '_' and META_KEYS are ignored. prepare_grade() returns a
PreparedGrade: the complete grade as dict items (JSON-serialisable) plus per-grade constants as attributes.
  -- E --
  look             None | {'name' or 'file', 'strength', ...}: passed unchanged to looks.apply_look()
  -- F --
  peak_knee        display-linear level above which max(R,G,B) is compressed softly towards 1 (no hard clip);
                   0.95 [v1: None = hard clip]; None | 0.5..0.99
  display_gamma    display encode exponent (BT.1886 with zero black); 2.4; 1.8..2.8
"""
import copy
import difflib
import importlib
import json
import os
import sys
import warnings

import threading

import numpy as np

# ---------------------------------------------------------------------------------------------------------------------
# camera transfer functions


def slog3_to_linear(x):
    """Sony S-Log3 code value (0..1, i.e. 10-bit code value / 1023) -> scene reflectance (0.18 = 18 % grey).
    From Sony's "Technical Summary for S-Gamut3.Cine/S-Log3 and S-Gamut3/S-Log3"."""
    x = np.asarray(x, dtype=np.float64)
    hi = (10.0 ** ((x * 1023.0 - 420.0) / 261.5)) * (0.18 + 0.01) - 0.01
    lo = (x * 1023.0 - 95.0) * 0.01125000 / (171.2102946929 - 95.0)
    return np.where(x >= 171.2102946929 / 1023.0, hi, lo)


def linear_to_slog3(y):
    y = np.asarray(y, dtype=np.float64)
    hi = (420.0 + np.log10(np.maximum(y + 0.01, 1e-12) / (0.18 + 0.01)) * 261.5) / 1023.0
    lo = (y * (171.2102946929 - 95.0) / 0.01125000 + 95.0) / 1023.0
    return np.where(y >= 0.01125000, hi, lo)


SLOG3_STOP = 261.5 * np.log10(2.0) / 1023.0  # code-value distance of one stop on the logarithmic segment (0.0770)

# ---------------------------------------------------------------------------------------------------------------------
# colour spaces

D65 = (0.3127, 0.3290)
PRIMARIES = {
    'S-Gamut3': ((0.730, 0.280), (0.140, 0.855), (0.100, -0.050)),
    'S-Gamut3.Cine': ((0.766, 0.275), (0.225, 0.800), (0.089, -0.087)),
    'Rec.2020': ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046)),
    'Rec.709': ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060)),
}


def rgb_to_xyz_matrix(primaries, white=D65):
    (xr, yr), (xg, yg), (xb, yb) = primaries
    xw, yw = white
    m = np.array([[xr / yr, xg / yg, xb / yb], [1.0, 1.0, 1.0], [(1 - xr - yr) / yr, (1 - xg - yg) / yg, (1 - xb - yb) / yb]])
    w = np.array([xw / yw, 1.0, (1 - xw - yw) / yw])
    return m * np.linalg.solve(m, w)


def conversion_matrix(src, dst):
    """3x3 matrix taking linear RGB in colour space `src` to linear RGB in `dst` (both D65, no adaptation needed)."""
    return np.linalg.inv(rgb_to_xyz_matrix(PRIMARIES[dst])) @ rgb_to_xyz_matrix(PRIMARIES[src])


WORKING = 'Rec.2020'
M_WORK_TO_XYZ = rgb_to_xyz_matrix(PRIMARIES[WORKING])
M_XYZ_TO_WORK = np.linalg.inv(M_WORK_TO_XYZ)
M_WORK_TO_709 = conversion_matrix(WORKING, 'Rec.709')
LUMA_WORK = M_WORK_TO_XYZ[1]  # luminance weights of the working space
LUMA_709 = rgb_to_xyz_matrix(PRIMARIES['Rec.709'])[1]

M_CAT16 = np.array([[0.401288, 0.650173, -0.051461], [-0.250268, 1.204414, 0.045854], [-0.002079, 0.048952, 0.953127]])


def white_balance_matrix(neutral_rgb):
    """Matrix (working space -> working space) that maps `neutral_rgb` (the working-space RGB of something that should be
    achromatic) onto the grey axis by von Kries scaling in CAT16 cone space, preserving its luminance."""
    neutral_rgb = np.asarray(neutral_rgb, dtype=np.float64)
    lms_src = M_CAT16 @ (M_WORK_TO_XYZ @ neutral_rgb)
    lms_dst = M_CAT16 @ (M_WORK_TO_XYZ @ np.ones(3))
    m = M_XYZ_TO_WORK @ np.linalg.inv(M_CAT16) @ np.diag(lms_dst / lms_src) @ M_CAT16 @ M_WORK_TO_XYZ
    out = m @ neutral_rgb
    return m * (float(LUMA_WORK @ neutral_rgb) / float(LUMA_WORK @ out))


def neutral_from_logchroma(rg, bg):
    """Working-space RGB of a neutral described by log2(R/G) and log2(B/G)."""
    return np.array([2.0 ** rg, 1.0, 2.0 ** bg])


# --- creative white trims: steps along / across the daylight locus in CIE 1976 u'v' --------------------------------

WHITE_STEP_UV = 0.002   # u'v' distance of one temp / tint step


def xy_to_uv(xy):
    x, y = xy[..., 0], xy[..., 1]
    d = -2.0 * x + 12.0 * y + 3.0
    return np.stack([4.0 * x / d, 9.0 * y / d], -1)


def uv_to_xy(uv):
    u, v = uv[..., 0], uv[..., 1]
    d = 6.0 * u - 16.0 * v + 12.0
    return np.stack([9.0 * u / d, 4.0 * v / d], -1)


def daylight_locus_xy(cct):
    """CIE daylight locus chromaticity for a correlated colour temperature in kelvin (4000..25000 K)."""
    t = float(cct)
    if t <= 7000.0:
        x = -4.6070e9 / t ** 3 + 2.9678e6 / t ** 2 + 0.09911e3 / t + 0.244063
    else:
        x = -2.0064e9 / t ** 3 + 1.9018e6 / t ** 2 + 0.24748e3 / t + 0.237040
    return np.array([x, -3.0 * x * x + 2.870 * x - 0.275])


def _locus_axes():
    """Unit vectors in u'v' at D65: along the daylight locus towards warmer (lower CCT) and across it towards magenta."""
    m = 1e6 / 6504.0
    a = xy_to_uv(daylight_locus_xy(1e6 / (m + 1.0)))
    b = xy_to_uv(daylight_locus_xy(1e6 / (m - 1.0)))
    t = (a - b) / np.linalg.norm(a - b)
    return t, np.array([t[1], -t[0]])   # rotate -90 deg: +u' -v' = magenta


WARM_AXIS, MAGENTA_AXIS = _locus_axes()
D65_UV = xy_to_uv(np.array(D65))


def white_shift_matrix(temp, tint):
    """Working-space matrix that moves a D65 neutral by `temp` / `tint` steps (WHITE_STEP_UV each) in u'v' by von Kries
    adaptation in CAT16 cone space, keeping the neutral's luminance. Identity for (0, 0)."""
    if temp == 0.0 and tint == 0.0:
        return np.eye(3)
    uv = D65_UV + WHITE_STEP_UV * (temp * WARM_AXIS + tint * MAGENTA_AXIS)
    x, y = uv_to_xy(uv)
    xyz_dst = np.array([x / y, 1.0, (1.0 - x - y) / y])
    xyz_src = M_WORK_TO_XYZ @ np.ones(3)
    m = M_XYZ_TO_WORK @ np.linalg.inv(M_CAT16) @ np.diag((M_CAT16 @ xyz_dst) / (M_CAT16 @ xyz_src)) @ M_CAT16 @ M_WORK_TO_XYZ
    return m / float(LUMA_WORK @ (m @ np.ones(3)))


# ---------------------------------------------------------------------------------------------------------------------
# gamut compression (parametric distance compression towards the achromatic axis, as in the ACES Reference Gamut Compression)


def _compress_distance(d, threshold, limit, power):
    if limit <= threshold:
        return d
    scale = (limit - threshold) / (((1.0 - threshold) / (limit - threshold)) ** -power - 1.0) ** (1.0 / power)
    nd = np.maximum(d - threshold, 0.0) / scale
    compressed = threshold + scale * nd / (1.0 + nd ** power) ** (1.0 / power)
    return np.where(d < threshold, d, compressed)


def gamut_compress(rgb, threshold=(0.815, 0.803, 0.880), limit=(1.147, 1.264, 1.312), power=1.2):
    """Compress colours whose components fall below zero (outside the RGB gamut) back inside, leaving colours with a
    distance below `threshold` untouched. `limit` is the distance that is mapped exactly onto the gamut boundary."""
    rgb = np.asarray(rgb, dtype=np.float64)
    ach = np.max(rgb, axis=-1, keepdims=True)
    safe = np.where(ach == 0.0, 1.0, np.abs(ach))
    dist = np.where(ach == 0.0, 0.0, (ach - rgb) / safe)
    out = np.empty_like(rgb)
    for c in range(3):
        out[..., c] = _compress_distance(dist[..., c], threshold[c], limit[c], power)
    return ach - out * safe


# distances of the Rec.2020 primaries when expressed in Rec.709: what "just outside" means for the display gamut
REC709_LIMIT = (1.52, 1.08, 1.09)
REC709_THRESHOLD = (0.80, 0.80, 0.80)

# ---------------------------------------------------------------------------------------------------------------------
# tone scale (ACES 2.0 output transform tone curve by Daniele Siragusano), highlight remap, display encoding


def tonescale_params(peak=100.0, g=1.15, c=0.18, c_d=10.013, w_g=0.14, t_1=0.04, r_hit_min=128.0, r_hit_max=896.0, n_r=100.0):
    n = peak
    r_hit = r_hit_min + (r_hit_max - r_hit_min) * (np.log(n / n_r) / np.log(10000.0 / 100.0))
    m_0 = n / n_r
    m_1 = 0.5 * (m_0 + np.sqrt(m_0 * (m_0 + 4.0 * t_1)))
    u = ((r_hit / m_1) / ((r_hit / m_1) + 1.0)) ** g
    m = m_1 / u
    w_i = np.log(n / 100.0) / np.log(2.0)
    c_t = c_d / n_r * (1.0 + w_i * w_g)
    g_ip = 0.5 * (c_t + np.sqrt(c_t * (c_t + 4.0 * t_1)))
    g_ipp2 = -(m_1 * (g_ip / m) ** (1.0 / g)) / ((g_ip / m) ** (1.0 / g) - 1.0)
    w_2 = c / g_ipp2
    s_2 = w_2 * m_1
    u_2 = ((r_hit / m_1) / ((r_hit / m_1) + w_2)) ** g
    m_2 = m_1 / u_2
    limit = float(m_2 * m_2 / (m_2 + t_1))   # value the curve approaches for very bright input (slightly above 1)
    return {'m_2': float(m_2), 's_2': float(s_2), 'g': float(g), 't_1': float(t_1), 'n': float(n), 'n_r': float(n_r), 'limit': limit}


TONESCALE_SDR = tonescale_params()


def tonescale(x, p=TONESCALE_SDR):
    """Scene-linear (0.18 = mid grey) -> display-linear. Mid grey lands on 10 % of peak; the curve is normalised so that
    it approaches exactly 1.0 (no hard clip at the top)."""
    x = np.maximum(np.asarray(x, dtype=np.float64), 0.0)
    f = p['m_2'] * (x / (x + p['s_2'])) ** p['g']
    h = np.maximum(0.0, f * f / (f + p['t_1']))
    return h * p['n_r'] / p['n'] / p['limit']


def highlight_remap(x, knee, ramp, k):
    """Scene-domain highlight expansion applied before the tone scale (layer C1). In stops above mid grey, u = log2(x /
    0.18) - knee, the value is raised by k * h(u) stops with h = 0 below the knee, u^2 / (2 ramp) over the ramp and
    u - ramp / 2 beyond it: identity below the knee, C1, monotonic, unbounded (so the tone scale's own asymptote still
    gives the soft approach to white). k = 0 is the identity."""
    x = np.asarray(x, dtype=np.float64)
    if k <= 0.0:
        return x
    u = np.log2(np.maximum(x, 1e-12) / 0.18) - knee
    h = np.where(u <= 0.0, 0.0, np.where(u < ramp, u * u / (2.0 * ramp), u - 0.5 * ramp))
    return x * 2.0 ** (k * h)


# Limits of the highlight remap (layer C1). The remap may not raise the code-value slope d(code)/d(log2 x) anywhere in
# 0.18 .. 1.5 x scene_white by more than HL_MAX_SLOPE x the standard curve's (8-bit sources band where the slope
# rises), and may not move scene values up to HL_SKIN (bright skin) by more than HL_SKIN_SHIFT stop. When scene_white
# is so low (exposure pulled down by more than about 2 stops) that white_level cannot be reached within these limits,
# the remap stops at the limit and clipped white lands below white_level (but still above the standard curve).
HL_MAX_SLOPE = 1.5
HL_SKIN = 0.5
HL_SKIN_SHIFT = 0.05


def remap_metrics(scene_white, knee, ramp, k, gamma=2.4):
    """(max code-slope ratio against the standard curve over 0.18 .. 1.5 scene_white, shift in stops of scene value
    HL_SKIN, display-linear level reached at scene_white) of a highlight remap."""
    xs = np.geomspace(0.18, 1.5 * max(float(scene_white), 0.4), 241)
    lx = np.log2(xs)
    y = tonescale(highlight_remap(xs, knee, ramp, k)) ** (1.0 / gamma)
    y0 = tonescale(xs) ** (1.0 / gamma)
    ratio = float(np.max(np.gradient(y, lx) / np.gradient(y0, lx)))
    skin = float(np.log2(highlight_remap(np.array(HL_SKIN), knee, ramp, k) / HL_SKIN))
    return ratio, skin, float(tonescale(highlight_remap(np.array(float(scene_white)), knee, ramp, k)))


_REMAP_CACHE = {}


def solve_highlight_remap(scene_white, white_level, knee):
    """Per-grade constants (knee, ramp, k) of highlight_remap so that tonescale(remap(scene_white)) == white_level, within
    the limits HL_MAX_SLOPE and HL_SKIN_SHIFT. The knee may be raised above the grade's 'hl_knee' (in steps of 1/8
    stop) when that lets the remap reach further within the limits; k is then capped by the limits. k = 0 when the
    standard curve already reaches white_level (the remap only ever brightens)."""
    if scene_white is None:
        return float(knee), 0.0, 0.0
    key = (round(float(scene_white), 6), round(float(white_level), 6), round(float(knee), 6))
    if key in _REMAP_CACHE:
        return _REMAP_CACHE[key]
    w0 = float(scene_white)
    if float(tonescale(w0)) >= white_level:
        res = (float(knee), max(np.log2(w0 / 0.18) - knee, 0.5), 0.0)
        _REMAP_CACHE[key] = res
        return res

    def bisect(ok, hi=60.0, n=36):
        lo = 0.0
        for _ in range(n):
            mid = 0.5 * (lo + hi)
            lo, hi = (mid, hi) if ok(mid) else (lo, mid)
        return lo

    best = None
    top = max(float(knee), np.log2(w0 / 0.18) - 0.75)
    for kn in np.arange(float(knee), top + 1e-9, 0.125)[:12]:
        w = max(w0, 0.18 * 2.0 ** (kn + 0.25))
        ramp = max(np.log2(w / 0.18) - kn, 0.5)
        k_t = bisect(lambda k: float(tonescale(highlight_remap(w0, kn, ramp, k))) < white_level)
        k_l = bisect(lambda k: (lambda m: m[0] <= HL_MAX_SLOPE and m[1] <= HL_SKIN_SHIFT)(remap_metrics(w0, kn, ramp, k)), hi=k_t, n=24)
        k = min(k_t, k_l)
        reached = float(tonescale(highlight_remap(w0, kn, ramp, k)))
        if best is None or reached > best[0] + 1e-4:
            best = (reached, (float(kn), float(ramp), float(k)))
        if k >= k_t:
            break
    _REMAP_CACHE[key] = best[1]
    return best[1]


def bt1886_encode(display_linear, gamma=2.4):
    return np.clip(display_linear, 0.0, 1.0) ** (1.0 / gamma)


def bt1886_decode(code, gamma=2.4):
    return np.clip(code, 0.0, 1.0) ** gamma


def soft_peak(rgb, knee):
    """Compress max(R,G,B) above `knee` towards 1 with m' = knee + (1 - knee) t / (1 + t), t = (m - knee) / (1 - knee),
    scaling all three channels by m' / m (hue and saturation kept). C1 at the knee, never reaches 1."""
    if knee is None:
        return rgb
    m = np.max(rgb, axis=-1, keepdims=True)
    t = np.maximum(m - knee, 0.0) / (1.0 - knee)
    mn = knee + (1.0 - knee) * t / (1.0 + t)
    return np.where(m > knee, rgb * (mn / np.where(m > knee, m, 1.0)), rgb)


def _smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


# ---------------------------------------------------------------------------------------------------------------------
# OkLab / OkLCh (Ottosson 2020) on linear Rec.709 display light, for secondaries and perceptual hue

_OK_M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929],
                   [0.2119034982, 0.6806995451, 0.1073969566],
                   [0.0883024619, 0.2817188376, 0.6299787005]])
_OK_M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468],
                   [1.9779984951, -2.4285922050, 0.4505937099],
                   [0.0259040371, 0.7827717662, -0.8086757660]])
_OK_M1I = np.linalg.inv(_OK_M1)
_OK_M2I = np.linalg.inv(_OK_M2)


def linear709_to_oklab(rgb):
    return np.cbrt(np.asarray(rgb, dtype=np.float64) @ _OK_M1.T) @ _OK_M2.T


def oklab_to_linear709(lab):
    return ((np.asarray(lab, dtype=np.float64) @ _OK_M2I.T) ** 3) @ _OK_M1I.T


def oklab_to_lch(lab):
    return lab[..., 0], np.hypot(lab[..., 1], lab[..., 2]), np.degrees(np.arctan2(lab[..., 2], lab[..., 1])) % 360.0


# ---------------------------------------------------------------------------------------------------------------------
# secondaries (layer D)

# Starting points, OkLCh of linear Rec.709 display light. Skin: fitted (round 2) to the central regions of Apple Vision
# face boxes on this footage (17 clips, 57k pixels, demo grades rendered with version 2): face hue median 36 deg,
# interquartile range of clip medians 30-37, chroma median 0.030 (daylight faces 0.02-0.04, warm interiors 0.05-0.07),
# lightness median 0.48. The reflectance-based round-1 preset (hue 55, chroma from 0.03) selected only 46 % of face
# pixels. Round 3 (selectivity, eval3/skin_fit3.py, face vs non-face pixels): narrower hue (34 +-8, soft 15), chroma
# 0.016-0.12, lightness from 0.35. Balanced grades: face 0.65 / non-face 0.10 (round 2: 0.79 / 0.22); with no white
# balance: 0.60 / 0.20 (round 2: 0.71 / 0.30). Softer hue edges keep 65^3 LUTs accurate. Skin and warm walls / wood / sand share hue: a qualifier alone cannot separate them, so use
# it after the primary balance and combine strong corrections with a face window (qualifier_matte(..., window=)).
# Sky 250-260; foliage and grass 125-135 (reference reflectances, not fitted).
QUALIFIERS = {
    'skin': {'hue': 34.0, 'hue_width': 16.0, 'hue_soft': 15.0, 'chroma': [0.016, 0.12], 'chroma_soft': 0.012,
             'lightness': [0.35, 0.92], 'lightness_soft': 0.12, 'invert': False},
    'sky': {'hue': 250.0, 'hue_width': 40.0, 'hue_soft': 25.0, 'chroma': [0.03, 0.30], 'chroma_soft': 0.025,
            'lightness': [0.45, 1.0], 'lightness_soft': 0.12, 'invert': False},
    'foliage': {'hue': 130.0, 'hue_width': 50.0, 'hue_soft': 25.0, 'chroma': [0.03, 0.30], 'chroma_soft': 0.025,
                'lightness': [0.10, 0.90], 'lightness_soft': 0.10, 'invert': False},
}
QUALIFIER_DEFAULT = {'hue': 0.0, 'hue_width': 360.0, 'hue_soft': 20.0, 'chroma': [0.0, 1.0], 'chroma_soft': 0.02,
                     'lightness': [0.0, 1.5], 'lightness_soft': 0.05, 'invert': False}
SECONDARY_DEFAULT = {'name': '', 'qualifier': None, 'hue_shift': 0.0, 'chroma_gain': 1.0, 'lightness_gain': 1.0,
                     'lightness_offset': 0.0, 'strength': 1.0}


def _band(x, lo, hi, soft):
    return _smoothstep(lo - soft, lo, x) * (1.0 - _smoothstep(hi, hi + soft, x)) if soft > 0 else ((x >= lo) & (x <= hi)) * 1.0


def _matte_lch(L, C, h, q):
    q = dict(QUALIFIER_DEFAULT, **(q or {}))
    if q['hue_width'] >= 360.0:
        mh = np.ones_like(h)
    else:
        d = np.abs((h - q['hue'] + 180.0) % 360.0 - 180.0)
        mh = 1.0 - _smoothstep(0.5 * q['hue_width'], 0.5 * q['hue_width'] + q['hue_soft'], d)
    m = mh * _band(C, q['chroma'][0], q['chroma'][1], q['chroma_soft']) * _band(L, q['lightness'][0], q['lightness'][1], q['lightness_soft'])
    return 1.0 - m if q['invert'] else m


def window_matte(shape, boxes, soft=0.25):
    """Soft rectangular window (H x W, 0..1) that is 1 inside any of `boxes` ([x, y, w, h] normalised, origin top
    left, e.g. Apple Vision face boxes) and falls to 0 over `soft` x the box size outside it. Spatial, so it is a
    tool for analysis and masks, not part of the grade dict (a grade must stay a pure per-pixel colour transform)."""
    H, W = shape[:2]
    yy, xx = (np.arange(H) + 0.5)[:, None] / H, (np.arange(W) + 0.5)[None, :] / W
    m = np.zeros((H, W))
    for x, y, w, h in boxes:
        sx, sy = max(soft * w, 1e-6), max(soft * h, 1e-6)
        mx = _smoothstep(x - sx, x, xx) * (1.0 - _smoothstep(x + w, x + w + sx, xx))
        my = _smoothstep(y - sy, y, yy) * (1.0 - _smoothstep(y + h, y + h + sy, yy))
        m = np.maximum(m, mx * my)
    return m


def qualifier_matte(image, qualifier, linear=False, gamma=2.4, window=None):
    """Matte (H x W, 0..1) of a qualifier on a picture. `image` is display code values (Rec.709 / BT.1886) unless
    linear=True (linear Rec.709 display light). `qualifier` is a dict or a QUALIFIERS name. `window`: optional list
    of [x, y, w, h] boxes (normalised); the matte is multiplied by window_matte() of them (image input only)."""
    if isinstance(qualifier, str):
        qualifier = QUALIFIERS[qualifier]
    rgb = np.asarray(image, dtype=np.float64)
    if not linear:
        rgb = bt1886_decode(rgb, gamma)
    m = _matte_lch(*oklab_to_lch(linear709_to_oklab(rgb)), qualifier)
    if window is not None:
        m = m * window_matte(m.shape, window)
    return m


def apply_secondaries(rgb, secondaries):
    """Layer D on linear Rec.709 display light. Each correction qualifies on the result of the previous one."""
    for s in secondaries or ():
        s = dict(SECONDARY_DEFAULT, **s)
        q = QUALIFIERS[s['qualifier']] if isinstance(s['qualifier'], str) else s['qualifier']
        L, C, h = oklab_to_lch(linear709_to_oklab(rgb))
        m = _matte_lch(L, C, h, q) * s['strength']
        L2 = L + m * (L * (s['lightness_gain'] - 1.0) + s['lightness_offset'])
        C2 = C * (1.0 + m * (s['chroma_gain'] - 1.0))
        h2 = np.radians(h + m * s['hue_shift'])
        rgb = oklab_to_linear709(np.stack([L2, C2 * np.cos(h2), C2 * np.sin(h2)], -1))
    return rgb


# ---------------------------------------------------------------------------------------------------------------------
# the grade: parameters, validation, description

GRADE_VERSION = 2

DEFAULT_GRADE = {
    'version': 2,
    'gamma': 'S-Log3',
    'gamut': 'S-Gamut3',
    # A
    'black': [0.0, 0.0, 0.0],
    'flare': 0.0,
    'clip_code': 0.875,
    'clip_soft': 0.12,
    'clip_desat': 1.0,
    # B
    'exposure': 0.0,
    'neutral': [0.0, 0.0],
    'temp': 0.0,
    'tint': 0.0,
    'shadows': 0.0,
    'highlights': 0.0,
    'contrast': 1.0,
    'pivot': 0.18,
    'balance': {'shadows': [0.0, 0.0], 'midtones': [0.0, 0.0], 'highlights': [0.0, 0.0]},
    'saturation': 1.0,
    # C
    'scene_white': 'auto',
    'white_level': 0.9,
    'hl_knee': 1.0,
    'tone_mode': 'norm',
    'shoulder_desat': 0.6,
    # D, E
    'secondaries': [],
    'look': None,
    # F
    'peak_knee': 0.95,
    'display_gamma': 2.4,
}

# technical defaults introduced in v2, switched off for v1 dicts so they render exactly as before
V1_DEFAULTS = {'version': 1, 'clip_desat': 0.0, 'scene_white': None, 'peak_knee': None, 'tone_mode': 'channel'}

# keys that grade files carry as metadata (ignored by the engine)
META_KEYS = {'session', 'own_exposure', 'notes', 'clip', 'id', 'source', 'solver', 'comment', 'stats', 'label', 'skin', 'history', 'wb_track',
             'exposure_hold', 'light_change', 'technical'}

_RANGES = {
    'flare': (0.0, 0.1), 'clip_code': (0.5, 1.0), 'clip_soft': (0.005, 0.3), 'clip_desat': (0.0, 1.0),
    'exposure': (-8.0, 8.0), 'temp': (-50.0, 50.0), 'tint': (-50.0, 50.0), 'shadows': (-1.8, 1.8),
    'highlights': (-1.8, 1.8), 'contrast': (0.5, 2.0), 'pivot': (0.02, 1.0), 'saturation': (0.0, 2.0),
    'white_level': (0.5, 0.99), 'hl_knee': (0.5, 3.0), 'shoulder_desat': (0.0, 1.0), 'display_gamma': (1.8, 2.8),
}


class GradeError(ValueError):
    pass


def _isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v)


def validate_grade(grade, strict=False):
    """Check a grade dict and return (complete grade with defaults filled in, list of warnings). Raises GradeError with
    every problem found. An unknown key that looks like a misspelt parameter ('expsure') is an error; other unknown keys
    are warnings (errors with strict=True); META_KEYS and keys starting with '_' are ignored silently."""
    if not isinstance(grade, dict):
        raise GradeError('a grade must be a dict, got %s' % type(grade).__name__)
    errors, warnings = [], []
    version = grade.get('version', 1)
    if version not in (1, 2):
        errors.append("version: must be 1 or 2, got %r" % (version,))
        version = 2
    g = copy.deepcopy(DEFAULT_GRADE)
    if version == 1:
        g.update(V1_DEFAULTS)
    for k, v in grade.items():
        if k in DEFAULT_GRADE:
            g[k] = copy.deepcopy(v)
        elif k in ('hl_gain', 'hl_end'):
            if (k == 'hl_gain' and v != 0.0) or (k == 'hl_end' and v != 1.0):
                errors.append("%s: the post-tone-scale highlight stretch was removed in v2; use 'scene_white' instead" % k)
        elif k in META_KEYS or k.startswith('_'):
            pass
        else:
            near = difflib.get_close_matches(str(k), list(DEFAULT_GRADE), n=1, cutoff=0.75)
            if near or strict:
                errors.append('unknown key %r%s' % (k, " (did you mean %r?)" % near[0] if near else ''))
            else:
                warnings.append("unknown key %r (ignored; prefix private keys with '_')" % k)
    g['version'] = version
    if g['gamma'] not in ('S-Log3', 'Rec.709'):
        errors.append("gamma: 'S-Log3' (camera log) or 'Rec.709' (a display-referred file: only temp, tint and exposure "
                      "apply, as a white and exposure trim) (got %r)" % (g['gamma'],))
    if g['gamut'] not in PRIMARIES:
        errors.append('gamut: must be one of %s (got %r)' % (sorted(PRIMARIES), g['gamut']))
    for k, (lo, hi) in _RANGES.items():
        v = g[k]
        if not _isnum(v):
            errors.append('%s: must be a number, got %r' % (k, v))
        elif not lo <= v <= hi:
            errors.append('%s: %g is outside %g..%g' % (k, v, lo, hi))

    def vec(k, n, lo, hi, v=None):
        v = g[k] if v is None else v
        if not (isinstance(v, (list, tuple)) and len(v) == n and all(_isnum(x) for x in v)):
            errors.append('%s: must be a list of %d numbers, got %r' % (k, n, v))
            return False
        if any(not lo <= x <= hi for x in v):
            errors.append('%s: values must lie in %g..%g, got %r' % (k, lo, hi, list(v)))
        return True
    vec('black', 3, -0.05, 0.2)
    vec('neutral', 2, -3.0, 3.0)
    if not isinstance(g['balance'], dict):
        errors.append("balance: must be a dict with keys 'shadows', 'midtones', 'highlights'")
    else:
        for z in g['balance']:
            if z not in ('shadows', 'midtones', 'highlights'):
                errors.append("balance: unknown zone %r (use 'shadows', 'midtones', 'highlights')" % z)
        b = {'shadows': [0.0, 0.0], 'midtones': [0.0, 0.0], 'highlights': [0.0, 0.0]}
        b.update(g['balance'])
        for z, v in b.items():
            if z in ('shadows', 'midtones', 'highlights'):
                vec('balance.%s [temp, tint]' % z, 2, -20.0, 20.0, v=v)
        g['balance'] = b
    sw = g['scene_white']
    if not (sw is None or sw == 'auto' or (_isnum(sw) and 0.1 <= sw <= 10000.0)):
        errors.append("scene_white: must be None, 'auto' or a number in 0.1..10000, got %r" % (sw,))
    if g['tone_mode'] not in ('channel', 'norm'):
        errors.append("tone_mode: must be 'channel' or 'norm', got %r" % (g['tone_mode'],))
    pk = g['peak_knee']
    if not (pk is None or (_isnum(pk) and 0.5 <= pk <= 0.99)):
        errors.append('peak_knee: must be None or a number in 0.5..0.99, got %r' % (pk,))
    if not isinstance(g['secondaries'], list):
        errors.append('secondaries: must be a list')
    else:
        for i, s in enumerate(g['secondaries']):
            p = 'secondaries[%d]' % i
            if not isinstance(s, dict):
                errors.append('%s: must be a dict' % p)
                continue
            for k in s:
                if k not in SECONDARY_DEFAULT:
                    errors.append('%s: unknown key %r (allowed: %s)' % (p, k, sorted(SECONDARY_DEFAULT)))
            q = s.get('qualifier')
            if isinstance(q, str):
                if q not in QUALIFIERS:
                    errors.append('%s.qualifier: unknown preset %r (presets: %s)' % (p, q, sorted(QUALIFIERS)))
            elif not isinstance(q, dict):
                errors.append("%s.qualifier: must be a preset name or a dict (e.g. dict(colorsci.QUALIFIERS['skin']))" % p)
            else:
                for k in q:
                    if k not in QUALIFIER_DEFAULT:
                        errors.append('%s.qualifier: unknown key %r (allowed: %s)' % (p, k, sorted(QUALIFIER_DEFAULT)))
                qq = dict(QUALIFIER_DEFAULT, **q)
                for k, lo, hi in (('hue', -360, 720), ('hue_width', 0, 360), ('hue_soft', 1, 180), ('chroma_soft', 0, 0.2), ('lightness_soft', 0, 0.5)):
                    if not _isnum(qq[k]) or not lo <= qq[k] <= hi:
                        errors.append('%s.qualifier.%s: must be a number in %g..%g, got %r' % (p, k, lo, hi, qq[k]))
                for k in ('chroma', 'lightness'):
                    v = qq[k]
                    if not (isinstance(v, (list, tuple)) and len(v) == 2 and all(_isnum(x) for x in v) and v[0] <= v[1]):
                        errors.append('%s.qualifier.%s: must be [lo, hi] with lo <= hi, got %r' % (p, k, v))
            ss = dict(SECONDARY_DEFAULT, **s)
            for k, lo, hi in (('hue_shift', -60, 60), ('chroma_gain', 0, 3), ('lightness_gain', 0.5, 2), ('lightness_offset', -0.2, 0.2), ('strength', 0, 1)):
                if not _isnum(ss[k]) or not lo <= ss[k] <= hi:
                    errors.append('%s.%s: must be a number in %g..%g, got %r' % (p, k, lo, hi, ss[k]))
            try:
                if (ss['hue_shift'] == 0 and ss['chroma_gain'] == 1 and ss['lightness_gain'] == 1 and ss['lightness_offset'] == 0) or ss['strength'] == 0:
                    warnings.append('%s: has no adjustment (hue_shift, chroma_gain, lightness_gain, lightness_offset all neutral or strength 0): it does nothing' % p)
                if isinstance(q, dict):
                    qq = dict(QUALIFIER_DEFAULT, **q)
                    if (not qq['invert'] and qq['hue_width'] >= 360 and qq['chroma'][0] <= 0 and qq['chroma'][1] >= 0.5
                            and qq['lightness'][0] <= 0 and qq['lightness'][1] >= 1.0):
                        warnings.append('%s.qualifier: selects every colour (no hue, chroma or lightness limit): the correction acts on the whole picture' % p)
            except (TypeError, IndexError, KeyError):
                pass
    lk = g['look']
    if lk is not None and not (isinstance(lk, dict) and ('name' in lk or 'file' in lk)):
        errors.append("look: must be None or a dict with 'name' or 'file' (and optional 'strength'), got %r" % (lk,))
    if errors:
        raise GradeError('invalid grade:\n  ' + '\n  '.join(errors))
    return g, warnings


def _auto_scene_white(g):
    """Scene-linear luminance (after layers A and B) of a pixel clipped on all three camera channels."""
    code = np.full((1, 3), g['clip_code'])
    w = apply_scene_grade(camera_to_working(code, g['gamut'], g['black'], g['flare'], g, prepared=True), g, prepared=True)
    return float(np.max(w))


class PreparedGrade(dict):
    """A validated grade with every default filled in (the dict items, JSON-serialisable) plus its per-grade constants
    as attributes (matrices, the solved highlight remap: what a GPU or C++ port uploads as uniforms). Only
    prepare_grade() makes one; a plain dict is never trusted as prepared."""
    m_cam = luma_cam = n_wb = m_main = m_zone = scene_white = remap = None
    warnings = ()


_WARNED = set()


def prepare_grade(grade):
    """Validate the grade and compute its per-grade constants. Returns a PreparedGrade (a dict subclass; json.dumps of
    it gives the complete grade). Unknown keys are reported with warnings.warn (once per key)."""
    if isinstance(grade, PreparedGrade):
        return grade
    gd, warns = validate_grade(grade)
    for w in warns:
        if w not in _WARNED:
            _WARNED.add(w)
            warnings.warn('colorsci grade: ' + w, stacklevel=3)
    g = PreparedGrade(gd)
    g.warnings = tuple(warns)
    g.m_cam = conversion_matrix(g['gamut'], WORKING)
    g.luma_cam = rgb_to_xyz_matrix(PRIMARIES[g['gamut']])[1]
    g.n_wb = neutral_from_logchroma(*g['neutral'])
    g.m_main = white_shift_matrix(g['temp'], g['tint']) @ white_balance_matrix(g.n_wb) * (2.0 ** g['exposure'])
    g.m_zone = [white_shift_matrix(*g['balance'][z]) for z in ('shadows', 'midtones', 'highlights')]
    sw = g['scene_white']
    if sw == 'auto':
        sw = _auto_scene_white(g)
    g.scene_white = sw
    g.remap = solve_highlight_remap(sw, g['white_level'], g['hl_knee'])
    return g


def _prep(grade, prepared):
    return grade if prepared and isinstance(grade, PreparedGrade) else prepare_grade(grade)


def auto_scene_white(grade):
    """The scene white that scene_white 'auto' gives for this grade (sensor clip through layers A and B)."""
    return _auto_scene_white(prepare_grade(dict(grade, scene_white='auto')))


def shared_scene_white(grades, stat='median'):
    """One scene white for a group of grades (a shoot / scene), so that clips cut together share one highlight curve
    and skin and highlights render alike: the 'median' (default), 'min' or 'max' of their auto scene whites. Write the
    result as a number into every grade of the group."""
    v = [auto_scene_white(g) for g in grades]
    return float({'median': np.median, 'min': np.min, 'max': np.max}[stat](v))


def describe_grade(grade):
    """One readable line per layer."""
    g = prepare_grade(grade)
    b = g['balance']
    sw = g.scene_white
    look = g['look']
    reached = float(_tone(np.array(1.0 if sw is None else sw), g))
    sec = ', '.join('%s(%s: hue %+g, chroma x%g, L x%g %+g)' % (s.get('name') or 'sec%d' % i, s['qualifier'] if isinstance(s['qualifier'], str) else 'custom',
                    s.get('hue_shift', 0), s.get('chroma_gain', 1), s.get('lightness_gain', 1), s.get('lightness_offset', 0)) for i, s in enumerate(g['secondaries']))
    return [
        'v%d %s / %s' % (g['version'], g['gamma'], g['gamut']),
        'A camera: black [%s], flare %.4f, clip desat %.2f above code %.3f-%.3f' % (', '.join('%.4f' % v for v in g['black']), g['flare'], g['clip_desat'], g['clip_code'] - g['clip_soft'], g['clip_code']),
        'B scene: exposure %+.2f st, neutral [%+.3f, %+.3f], temp %+.1f tint %+.1f, shadows %+.2f st, highlights %+.2f st, contrast %.2f @ %.3f, saturation %.2f'
        % (g['exposure'], g['neutral'][0], g['neutral'][1], g['temp'], g['tint'], g['shadows'], g['highlights'], g['contrast'], g['pivot'], g['saturation']),
        'B balance: shadows [%+.1f, %+.1f], midtones [%+.1f, %+.1f], highlights [%+.1f, %+.1f] (temp, tint steps)' % tuple(b['shadows'] + b['midtones'] + b['highlights']),
        'C display: tone %s%s, scene white %s -> %.3f target (%.1f %% signal), reached %.3f (%.1f %%), remap k %.3f from %.2f st over grey'
        % (g['tone_mode'], ' (shoulder desat %.2f)' % g['shoulder_desat'] if g['tone_mode'] == 'norm' else '', 'standard (r_hit 128)' if sw is None else '%.3f%s' % (sw, ' (auto)' if g['scene_white'] == 'auto' else ''),
           g['white_level'], 100 * g['white_level'] ** (1 / g['display_gamma']), reached, 100 * reached ** (1 / g['display_gamma']), g.remap[2], g.remap[0]),
        'D secondaries: %s' % (sec or 'none'),
        'E look: %s' % ('none' if look is None else '%s strength %s' % (look.get('name') or look.get('file'), look.get('strength', 1.0))),
        'F encode: peak %s, display gamma %.2f' % ('hard clip' if g['peak_knee'] is None else 'soft from %.2f' % g['peak_knee'], g['display_gamma']),
    ]


# ---------------------------------------------------------------------------------------------------------------------
# the transform


_DESAT_OVERRIDE = threading.local()


class fixed_clip_desat:
    """with fixed_clip_desat(w): camera_to_working uses the weight clip_desat * w for every pixel (this thread only)
    instead of the smoothstep on the code; for tables whose input is not the camera code (fastexport's exact gain)."""
    def __init__(self, w):
        self.w = w

    def __enter__(self):
        self.prev = getattr(_DESAT_OVERRIDE, 'w', None)
        _DESAT_OVERRIDE.w = self.w
        return self

    def __exit__(self, *a):
        _DESAT_OVERRIDE.w = self.prev
        return False


def camera_to_working(code, gamut='S-Gamut3', black=(0.0, 0.0, 0.0), flare=0.0, grade=None, prepared=False):
    """Layer A: camera code values (..., 3) in 0..1 -> scene-linear working-space RGB. With `grade`, also the neutral
    flare offset and the highlight desaturation near sensor clip (which needs the grade's white balance neutral)."""
    code = np.asarray(code, dtype=np.float64)
    lin = slog3_to_linear(code) - np.asarray(black, dtype=np.float64)
    if flare:
        y = lin @ rgb_to_xyz_matrix(PRIMARIES[gamut])[1]
        lin = lin * (np.maximum(y, 0.0) / (np.maximum(y, 0.0) + flare))[..., None]
    work = lin @ conversion_matrix(gamut, WORKING).T
    if grade is not None:
        g = _prep(grade, prepared)
        if g['clip_desat'] > 0.0:
            fw = getattr(_DESAT_OVERRIDE, 'w', None)
            if fw is not None:
                # [exactgain] a table baked for the exporter's per-frame gain: the desaturation weight comes from the
                # camera code BEFORE the gain (computed per pixel on the GPU), so the table is baked at a fixed weight
                w = np.full(np.shape(code)[:-1], g['clip_desat'] * float(fw))
            else:
                w = g['clip_desat'] * _smoothstep(g['clip_code'] - g['clip_soft'], g['clip_code'], clip_norm(code))
            n = g.n_wb
            # brightness of the neutral target: luminance, but at least CLIP_TARGET_MIN x the largest channel, so that a
            # saturated blue (luminance near zero) is not blended towards black (keeps the ramp monotonic)
            y = np.maximum(work @ LUMA_WORK, CLIP_TARGET_MIN * np.max(work, axis=-1))
            target = y[..., None] * (n / float(LUMA_WORK @ n))
            work = work + w[..., None] * (target - work)
    return work


CLIP_NORM_P = 24        # exponent of the smooth maximum that drives the clip desaturation
CLIP_TARGET_MIN = 0.3   # floor of the neutral target's brightness, as a fraction of the largest working channel


def clip_norm(code):
    """Smooth maximum of the camera code values, (mean(c^p))^(1/p) with p = CLIP_NORM_P = 24: equals the value for a
    neutral, is within 4.5 % of the largest channel when only one channel is high (an 8-norm, as in round 1, was
    13 % below, so red-clipped lamps were barely desaturated), and (unlike max) has no crease, which keeps baked LUTs
    accurate."""
    c = np.maximum(code, 0.0) ** CLIP_NORM_P
    return np.mean(c, axis=-1) ** (1.0 / CLIP_NORM_P)


def zone_weights(lum):
    """Shadows / midtones / highlights weights (sum to one) from scene-linear luminance: shadows fade out between 3.5
    and 0.5 stops under mid grey, highlights fade in between 0.5 and 3.5 stops over."""
    st = np.log2(np.maximum(lum, 1e-6) / 0.18)
    ws = 1.0 - _smoothstep(-3.5, -0.5, st)
    wh = _smoothstep(0.5, 3.5, st)
    return ws, 1.0 - ws - wh, wh


def apply_scene_grade(work, grade, prepared=False):
    """Layer B on scene-linear working-space RGB."""
    g = _prep(grade, prepared)
    out = work @ g.m_main.T
    if g['shadows'] != 0.0 or g['highlights'] != 0.0:
        st = np.log2(np.maximum(out @ LUMA_WORK, 1e-6) / 0.18)
        e = 0.0
        if g['shadows'] != 0.0:
            w = np.clip((-0.5 - st) / 3.0, 0.0, 1.0)
            e = e + g['shadows'] * w * w * (3.0 - 2.0 * w)
        if g['highlights'] != 0.0:
            e = e + g['highlights'] * _smoothstep(0.5, 3.5, st)
        out = out * (2.0 ** e)[..., None]
    if g['contrast'] != 1.0:
        lum = np.maximum(out @ LUMA_WORK, 1e-6)[..., None]
        out = out * ((lum / g['pivot']) ** (g['contrast'] - 1.0))
    if any(v != 0.0 for z in g['balance'].values() for v in z):
        ws, wm, wh = zone_weights(out @ LUMA_WORK)
        ms, mm, mh = g.m_zone
        out = ws[..., None] * (out @ ms.T) + wm[..., None] * (out @ mm.T) + wh[..., None] * (out @ mh.T)
    if g['saturation'] != 1.0:
        lum = (out @ LUMA_WORK)[..., None]
        out = lum + (out - lum) * g['saturation']
    return out


def _tone(x, g):
    knee, ramp, k = g.remap
    return tonescale(highlight_remap(x, knee, ramp, k))


def display_render(work, grade=None, prepared=False):
    """Layer C: scene-linear working-space RGB -> linear Rec.709 display light (1.0 = display white)."""
    g = _prep({} if grade is None else grade, prepared)
    rgb = gamut_compress(work)
    if g['tone_mode'] == 'channel':
        rgb = _tone(rgb, g)
    else:
        n = np.max(rgb, axis=-1, keepdims=True)
        tn = _tone(n, g)
        rgb = rgb * (tn / np.where(n > 1e-10, n, 1.0))
        if g['shoulder_desat'] > 0.0:
            s = g['shoulder_desat'] * _smoothstep(0.3, 1.0, tn)
            rgb = rgb + s * (tn - rgb)
    return rgb @ M_WORK_TO_709.T


def load_look_module():
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        return importlib.import_module('looks')
    except ImportError as e:
        raise RuntimeError("the grade has a 'look' entry but looks.py (with apply_look) could not be imported from %s: %s" % (here, e))


def display_finish(rgb, grade, prepared=False):
    """Layers D, E, F: linear Rec.709 display light -> display code values."""
    g = _prep(grade, prepared)
    if g['secondaries']:
        rgb = apply_secondaries(rgb, g['secondaries'])
    if g['look'] is not None:
        rgb = np.asarray(load_look_module().apply_look(rgb, g['look']), dtype=np.float64)
    rgb = gamut_compress(rgb, REC709_THRESHOLD, REC709_LIMIT)
    rgb = soft_peak(rgb, g['peak_knee'])
    return bt1886_encode(rgb, g['display_gamma'])


def display_trim_matrix(temp, tint, exposure):
    """The grade's white trim (temp / tint steps, a working-space matrix) and exposure (stops) on linear Rec.709
    display light: the whole grade of a display-referred file (gamma 'Rec.709')."""
    w = white_shift_matrix(temp, tint)
    return M_WORK_TO_709 @ w @ np.linalg.inv(M_WORK_TO_709) * (2.0 ** exposure)


def display_trim(code, m):
    """Display code values through a display_trim_matrix (BT.1886 decode, matrix, clip, encode)."""
    lin = bt1886_decode(np.asarray(code, dtype=np.float64))
    return np.clip(np.clip(lin @ np.asarray(m).T, 0.0, 1.0) ** (1 / 2.4), 0.0, 1.0)


def grade_stages(code, grade):
    """Intermediate images for analysis tools: 'scene' (working-space Rec.2020 scene-linear after layer B),
    'display_linear' (linear Rec.709 display light after layer C), 'code' (final display code values)."""
    g = prepare_grade(grade)
    if g['gamma'] == 'Rec.709':
        # a display-referred file (README 18): its grade is a white and exposure trim only, nothing else applies
        m = display_trim_matrix(float(g['temp']), float(g['tint']), float(g['exposure']))
        out = display_trim(code, m)
        lin = bt1886_decode(out)
        return {'scene': lin, 'display_linear': lin, 'code': out}
    rl = recipe_look(g['look'])
    if rl is not None:
        # [recipe] the artist's photo recipe replaces layers C-E: it develops the technical base's scene light
        # (recipe.py); its strength mixes with the technical base's own display code
        import recipe as rc
        base = {k: v for k, v in dict(g).items() if k != 'look'}
        tb = prepare_grade(rc.technical_base(base))
        scene = apply_scene_grade(camera_to_working(code, tb['gamut'], tb['black'], tb['flare'], tb, prepared=True), tb, prepared=True)
        lin = rc.develop(scene, rl)
        out = rc.display_code(lin, tb['display_gamma'])
        s = float(rl.get('strength', 1.0))
        if s != 1.0:
            out = np.clip(_mix_code(grade_stages(code, base)['code'], out, s), 0.0, 1.0)
        return {'scene': scene, 'display_linear': lin, 'code': out}
    scene = apply_scene_grade(camera_to_working(code, g['gamut'], g['black'], g['flare'], g, prepared=True), g, prepared=True)
    disp = display_render(scene, g, prepared=True)
    return {'scene': scene, 'display_linear': disp, 'code': display_finish(disp, g, prepared=True)}


def _mix_code(a, b, s):
    return a + s * (b - a)


def recipe_look(look):
    """[recipe] The full recipe look (with the reference's strength) when a grade's look is a recipe look, else None."""
    if look is None:
        return None
    if isinstance(look, dict) and look.get('type') == 'recipe':
        return look
    if isinstance(look, dict) and set(look) <= {'name', 'file', 'strength'}:
        try:
            full, s = load_look_module().resolve_look(look)
        except Exception:  # noqa: BLE001  (the ordinary look path reports a bad reference)
            return None
        if isinstance(full, dict) and full.get('type') == 'recipe':
            return dict(full, strength=s)
    return None


def grade_transform(code, grade):
    """Camera code values (..., 3) -> display code values (..., 3), 0..1."""
    return grade_stages(code, grade)['code']


def bake_lut(grade, size=33):
    """N x N x N table of display code values for a camera-code-value grid (red index varies fastest). 33 for previews,
    65 for final renders."""
    grid = np.linspace(0.0, 1.0, size)
    b, g, r = np.meshgrid(grid, grid, grid, indexing='ij')
    pts = np.stack([r.ravel(), g.ravel(), b.ravel()], 1)
    # [perf] the transform is pointwise: baked in chunks on BAKE_THREADS threads (numpy releases the GIL), bit-identical
    # to one call; 65^3: 0.16-0.19 s -> 0.045-0.055 s on an M3 Max (journal B1). KDL_BAKE_THREADS=1 turns it off.
    n = int(os.environ.get('KDL_BAKE_THREADS', BAKE_THREADS))
    if n <= 1 or len(pts) < 20000:
        return grade_transform(pts, grade)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(n) as ex:
        return np.concatenate(list(ex.map(lambda a: grade_transform(a, grade), np.array_split(pts, n))))


BAKE_THREADS = 6


def write_cube(path, table, size, title='grade', comments=()):
    """Write a .cube file (Resolve / ffmpeg lut3d). `comments` are extra '#' lines, e.g. describe_grade(grade).
    Atomic: written beside it and renamed, so a reader (an export reusing the LUT, a plan run at the same time) never
    sees half a table. A half-written LUT made ffmpeg's lut3d fail with "Error initializing filters / Invalid data
    found when processing input" when a plan was replaced (killed) while baking, or two jobs baked the same grade."""
    import threading
    part = '%s.%d-%d.part' % (path, os.getpid(), threading.get_ident())
    try:
        with open(part, 'w') as f:
            f.write('TITLE "%s"\n' % title.replace('"', "'").replace('\n', ' '))
            for c in comments:
                f.write('# %s\n' % str(c).replace('\n', ' '))
            f.write('LUT_3D_SIZE %d\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n' % size)
            t = np.asarray(table, dtype=np.float64).reshape(-1, 3)
            # [perf] one format operation: the same text as np.savetxt(fmt='%.6f') (checked equal), 2.3x faster
            f.write(('%.6f %.6f %.6f\n' * len(t)) % tuple(t.ravel().tolist()))
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)


def cube_complete(path):
    """True when a .cube file holds its whole table (LUT_3D_SIZE^3 rows of three numbers): a file left half-written by
    an older writer or a killed process is never reused."""
    try:
        size, rows = None, 0
        with open(path) as f:
            for line in f:
                t = line.split()
                if not t or t[0].startswith('#'):
                    continue
                if t[0] == 'LUT_3D_SIZE':
                    size = int(t[1])
                elif t[0][0] in '-.0123456789':
                    if len(t) != 3:
                        return False
                    rows += 1
        return size is not None and rows == size ** 3
    except (OSError, ValueError, IndexError):
        return False


def apply_lut(code, table, size):
    """Trilinear lookup of `code` (..., 3) in a baked table; used for tests (rendering uses ffmpeg's tetrahedral lut3d)."""
    t = table.reshape(size, size, size, 3)  # indexed [b, g, r]
    p = np.clip(np.asarray(code, dtype=np.float64), 0.0, 1.0) * (size - 1)
    i0 = np.minimum(np.floor(p).astype(int), size - 2)
    f = p - i0
    r0, g0, b0 = i0[..., 0], i0[..., 1], i0[..., 2]
    fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]
    c = lambda db, dg, dr: t[b0 + db, g0 + dg, r0 + dr]
    c00 = c(0, 0, 0) * (1 - fr) + c(0, 0, 1) * fr
    c01 = c(0, 1, 0) * (1 - fr) + c(0, 1, 1) * fr
    c10 = c(1, 0, 0) * (1 - fr) + c(1, 0, 1) * fr
    c11 = c(1, 1, 0) * (1 - fr) + c(1, 1, 1) * fr
    return (c00 * (1 - fg) + c01 * fg) * (1 - fb) + (c10 * (1 - fg) + c11 * fg) * fb


def apply_lut_tetrahedral(code, table, size):
    """Tetrahedral lookup (what ffmpeg lut3d interp=tetrahedral and GPUs with a hand-written lookup do)."""
    t = table.reshape(size, size, size, 3)
    p = np.clip(np.asarray(code, dtype=np.float64), 0.0, 1.0) * (size - 1)
    i0 = np.minimum(np.floor(p).astype(int), size - 2)
    f = p - i0
    r, g, b = i0[..., 0], i0[..., 1], i0[..., 2]
    fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]
    c = lambda dr, dg, db: t[b + db, g + dg, r + dr]
    c000, c111 = c(0, 0, 0), c(1, 1, 1)
    out = np.zeros(p.shape, dtype=np.float64)
    cases = [((fr > fg) & (fg > fb), (1, 0, 0), (1, 1, 0), fr, fg, fb),
             ((fr > fb) & (fb >= fg), (1, 0, 0), (1, 0, 1), fr, fb, fg),
             ((fb >= fr) & (fr > fg), (0, 0, 1), (1, 0, 1), fb, fr, fg),
             ((fg >= fr) & (fr > fb), (0, 1, 0), (1, 1, 0), fg, fr, fb),
             ((fg > fb) & (fb >= fr), (0, 1, 0), (0, 1, 1), fg, fb, fr)]
    done = np.zeros(p.shape[:-1], dtype=bool)
    for cond, a, bb, x, y, z in cases:
        cond = cond[..., 0] & ~done
        v = (1 - x) * c000 + (x - y) * c(*a) + (y - z) * c(*bb) + z * c111
        out[cond] = v[cond]
        done |= cond
    a, bb, x, y, z = (0, 0, 1), (0, 1, 1), fb, fg, fr   # remaining: fb >= fg >= fr
    v = (1 - x) * c000 + (x - y) * c(*a) + (y - z) * c(*bb) + z * c111
    out[~done] = v[~done]
    return out


def rec709_code_to_lab(code, gamma=2.4):
    """Rec.709 / BT.1886 code values -> CIELAB (D65 white), for perceptual error figures."""
    xyz = bt1886_decode(code, gamma) @ rgb_to_xyz_matrix(PRIMARIES['Rec.709']).T
    white = rgb_to_xyz_matrix(PRIMARIES['Rec.709']) @ np.ones(3)
    t = xyz / white
    f = np.where(t > (6 / 29) ** 3, np.cbrt(t), t / (3 * (6 / 29) ** 2) + 4 / 29)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def code_to_uv(code, gamma=2.4):
    """Display code values -> CIE 1976 u'v' of the displayed colour."""
    xyz = bt1886_decode(code, gamma) @ rgb_to_xyz_matrix(PRIMARIES['Rec.709']).T
    s = np.sum(xyz, -1, keepdims=True)
    return xy_to_uv((xyz / s)[..., :2])


def load_grades(path):
    """Read a grades file ({"version": 2, "grades": {...}}) and validate every grade; returns the dict of grades."""
    with open(path) as f:
        data = json.load(f)
    grades = data.get('grades', data)
    for k, v in grades.items():
        try:
            validate_grade(v)
        except GradeError as e:
            raise GradeError('%s: grade %s: %s' % (path, k, e))
    return grades


# ---------------------------------------------------------------------------------------------------------------------
# self-test


def _v1_reference(code, grade):
    """The v1 transform exactly as committed (1497dda459), kept here only to prove v1 compatibility."""
    g = {'black': [0.0, 0.0, 0.0], 'exposure': 0.0, 'neutral': [0.0, 0.0], 'contrast': 1.0, 'shadows': 0.0, 'saturation': 1.0, 'gamut': 'S-Gamut3'}
    g.update({k: v for k, v in grade.items() if k in g})
    lin = slog3_to_linear(code) - np.asarray(g['black'])
    out = lin @ conversion_matrix(g['gamut'], WORKING).T
    out = out @ (white_balance_matrix(neutral_from_logchroma(*g['neutral'])) * (2.0 ** g['exposure'])).T
    if g['shadows'] != 0.0:
        st = np.log2(np.maximum(out @ LUMA_WORK, 1e-6) / 0.18)
        w = np.clip((-0.5 - st) / 3.0, 0.0, 1.0)
        out = out * (2.0 ** (g['shadows'] * w * w * (3.0 - 2.0 * w)))[..., None]
    if g['contrast'] != 1.0:
        lum = np.maximum(out @ LUMA_WORK, 1e-6)[..., None]
        out = out * ((lum / 0.18) ** (g['contrast'] - 1.0))
    if g['saturation'] != 1.0:
        lum = (out @ LUMA_WORK)[..., None]
        out = lum + (out - lum) * g['saturation']
    rgb = tonescale(gamut_compress(out)) @ M_WORK_TO_709.T
    return bt1886_encode(gamut_compress(rgb, REC709_THRESHOLD, REC709_LIMIT))


def _realistic_codes(n, seed=1):
    rng = np.random.default_rng(seed)
    base = rng.uniform(0.12, 0.85, (n, 1))
    return np.clip(base + rng.uniform(-0.12, 0.12, (n, 3)), 0.0, 1.0)


def self_test():
    """Numerical checks. Returns a list of (name, ok, detail)."""
    out = []
    add = lambda name, ok, detail='': out.append((name, bool(ok), detail))
    # --- references
    for cv, ref in ((420, 0.18), (598, 0.90), (95, 0.0)):
        v = float(slog3_to_linear(cv / 1023.0))
        add('slog3 CV%d -> %.2f' % (cv, ref), abs(v - ref) < 2e-3, '%.5f' % v)
    x = np.linspace(0.0, 1.0, 1001)
    rt = np.max(np.abs(linear_to_slog3(slog3_to_linear(x)) - x))
    add('slog3 round trip', rt < 1e-9, '%.2e' % rt)
    m = conversion_matrix('S-Gamut3', 'Rec.709')
    ref = np.array([[1.8779, -0.7942, -0.0837], [-0.1768, 1.3510, -0.1742], [-0.0262, -0.1484, 1.1746]])
    add('S-Gamut3 -> Rec.709 matrix', float(np.max(np.abs(m - ref))) < 6e-4, '%.1e' % float(np.max(np.abs(m - ref))))
    add('matrix rows sum to 1 (white preserved)', float(np.max(np.abs(m.sum(1) - 1))) < 1e-9)
    add('tonescale(0.18) = 0.100', abs(float(tonescale(0.18)) - 0.10013 / TONESCALE_SDR['limit']) < 5e-4, '%.5f' % float(tonescale(0.18)))
    t = tonescale(np.geomspace(1e-4, 200, 2000))
    add('tonescale monotonic and never above 1', np.all(np.diff(t) >= 0) and float(tonescale(1e9)) <= 1.0 + 1e-9, '%.4f' % float(t.max()))
    n = neutral_from_logchroma(0.2, -0.15)
    o = white_balance_matrix(n) @ n
    add('white balance neutralises', float(np.max(np.abs(o / o[1] - 1))) < 1e-9 and abs(float(LUMA_WORK @ o) - float(LUMA_WORK @ n)) < 1e-9)
    inside = np.array([[0.5, 0.4, 0.3], [0.2, 0.2, 0.2]])
    add('gamut compression leaves in-gamut colours alone', float(np.max(np.abs(gamut_compress(inside) - inside))) < 1e-12)
    edge = np.array([[1.0, 1.0 - 1.147, 1.0], [1.0, 1.0, 1.0 - 1.312]])
    add('gamut compression maps the limit onto the boundary', float(np.min(gamut_compress(edge))) > -1e-9, '%.2e' % float(np.min(gamut_compress(edge))))
    lab = linear709_to_oklab(np.array([1.0, 1.0, 1.0]))
    add('OkLab white = (1, 0, 0)', abs(lab[0] - 1) < 1e-6 and abs(lab[1]) < 1e-6 and abs(lab[2]) < 1e-6, '%s' % np.round(lab, 7))
    rgb = np.random.default_rng(3).uniform(0, 1, (1000, 3))
    add('OkLab round trip', float(np.max(np.abs(oklab_to_linear709(linear709_to_oklab(rgb)) - rgb))) < 1e-9)

    # --- v1 compatibility: v1 dicts (no 'version') give the v1 picture
    code = _realistic_codes(20000, 5)
    wild = np.random.default_rng(6).uniform(0.0, 1.0, (20000, 3))
    allc = np.concatenate([code, wild, np.full((50, 3), np.linspace(0, 1, 50)[:, None])])
    worst = 0.0
    for gr in ({}, {'exposure': -1.3, 'neutral': [0.05, -0.04], 'black': [0.02, 0.023, 0.022]},
               {'exposure': 0.7, 'contrast': 1.15, 'shadows': 0.3, 'saturation': 0.9, 'gamut': 'S-Gamut3.Cine', 'session': 2, 'notes': ['x']}):
        worst = max(worst, float(np.max(np.abs(grade_transform(allc, gr) - _v1_reference(allc, gr)))))
    add('v1 dicts render as before (max code-value difference)', worst < 0.002, '%.2e' % worst)

    # --- monotonic and neutral through every layer at neutral settings and with every layer active
    grey = np.linspace(0.0, 1.0, 2001)[:, None].repeat(3, 1)
    busy = {'version': 2, 'exposure': -2.2, 'flare': 0.01, 'shadows': 0.4, 'highlights': -0.5, 'contrast': 1.2, 'pivot': 0.2,
            'saturation': 1.1, 'tone_mode': 'norm', 'peak_knee': 0.9}
    for name, gr in (('v2 defaults', {'version': 2}), ('v2 every neutral-safe layer active', busy), ('v2 channel mode, exposure -2.5', {'version': 2, 'exposure': -2.5})):
        st = grade_stages(grey, gr)
        o = st['code']
        dev = max(float(np.max(np.abs(st['scene'] / np.maximum(st['scene'][:, 1:2], 1e-12) - 1)[grey[:, 0] > 0.2])),
                  float(np.max(np.abs(o - o[:, 1:2]))))
        add('neutral axis stays neutral (%s)' % name, dev < 1e-6, '%.1e' % dev)
        add('grey ramp monotonic (%s)' % name, np.all(np.diff(o[:, 1]) >= -1e-12), 'min step %.1e' % float(np.min(np.diff(o[:, 1]))))
    # with WB neutral set, the colour the WB maps to grey must stay grey through the clip desaturation
    nn = neutral_from_logchroma(0.3, -0.4)
    cam = (nn / float(LUMA_WORK @ nn)) @ np.linalg.inv(conversion_matrix('S-Gamut3', WORKING)).T
    ramp = linear_to_slog3(np.geomspace(0.01, 30, 400)[:, None] * cam[None, :])
    o = grade_transform(ramp, {'version': 2, 'neutral': [0.3, -0.4]})
    add('scene neutral -> display grey at every level incl. clip', float(np.max(np.abs(o - o[:, 1:2]))) < 1e-6, '%.1e' % float(np.max(np.abs(o - o[:, 1:2]))))

    # --- each control moves the picture in the documented direction by the documented amount
    mid = np.full((1, 3), 420 / 1023.0)  # 18 % grey
    sc = lambda gr, c=mid: grade_stages(c, dict(gr, version=2))['scene']
    suv = lambda work: xy_to_uv((lambda xyz: xyz[..., :2] / np.sum(xyz, -1, keepdims=True))(work @ M_WORK_TO_XYZ.T))
    e = float(np.log2(sc({'exposure': 1.0})[0, 1] / sc({})[0, 1]))
    add('exposure +1 = +1.000 stop scene-linear', abs(e - 1) < 1e-9, '%.6f' % e)
    for k, v, ref_uv_dir in (('temp', 5.0, WARM_AXIS), ('tint', -5.0, -MAGENTA_AXIS)):
        d = suv(sc({k: v}))[0] - suv(sc({}))[0]
        dd = code_to_uv(grade_transform(mid, {'version': 2, k: v}))[0] - code_to_uv(grade_transform(mid, {'version': 2}))[0]
        along = float(d @ ref_uv_dir) / WHITE_STEP_UV
        across = float(np.abs(d @ np.array([ref_uv_dir[1], -ref_uv_dir[0]]))) / WHITE_STEP_UV
        add('%s %+g moves grey %g steps the documented way (scene-linear u\'v\')' % (k, v, abs(v)), abs(along - abs(v)) < 0.02 and across < 0.02,
            'along %.3f across %.3f steps; on the display %.2f steps (mid-tone contrast of the tone scale)' % (along, across, float(np.linalg.norm(dd)) / WHITE_STEP_UV))
    g0 = grade_stages(mid, {'version': 2})['code']
    g1 = grade_stages(mid, {'version': 2, 'temp': 1.0})['code']
    lum_shift = float(abs((bt1886_decode(g1) @ LUMA_709)[0] / (bt1886_decode(g0) @ LUMA_709)[0] - 1))
    add('temp keeps the luminance of grey (< 0.5 %)', lum_shift < 5e-3, '%.2e' % lum_shift)
    for k, sign, at in (('shadows', 1, -4.0), ('highlights', 1, 4.0)):
        c = linear_to_slog3(np.full((1, 3), 0.18 * 2 ** at))
        d = float(np.log2(sc({k: 0.5}, c)[0, 1] / sc({}, c)[0, 1]))
        dm = float(np.log2(sc({k: 0.5})[0, 1] / sc({})[0, 1]))
        add('%s +0.5 lifts %+g stops by 0.5 and leaves grey' % (k, at), abs(d - 0.5) < 1e-6 and abs(dm) < 1e-9, '%.4f / %.1e' % (d, dm))
    c = linear_to_slog3(np.full((1, 3), 0.72))
    d = float(np.log2(sc({'contrast': 1.5, 'pivot': 0.36}, c)[0, 1] / sc({}, c)[0, 1]))
    dp = float(np.log2(sc({'contrast': 1.5, 'pivot': 0.36}, linear_to_slog3(np.full((1, 3), 0.36)))[0, 1] / 0.36))
    add('contrast 1.5 about 0.36: 0.36 fixed, one stop above moves +0.5 st', abs(d - 0.5) < 1e-6 and abs(dp) < 1e-6, '%.4f / %.1e' % (d, dp))
    fl = float(sc({'flare': 0.01}, linear_to_slog3(np.full((1, 3), 0.18)))[0, 1])
    add('flare 0.01 takes 0.18 to 0.18 - 0.01 x 0.18/0.19', abs(fl - 0.18 * 0.18 / 0.19) < 1e-6, '%.5f' % fl)
    tinted = linear_to_slog3(np.array([[0.006, 0.004, 0.003], [0.6, 0.4, 0.3]]))
    s0, s1 = sc({}, tinted), sc({'flare': 0.005}, tinted)
    hue_keep = float(np.max(np.abs(s1 / s1[:, 1:2] - s0 / s0[:, 1:2])))
    add('neutral flare keeps channel ratios (no shadow tint)', hue_keep < 1e-9, '%.1e' % hue_keep)
    for z, at in (('shadows', -5.0), ('midtones', 0.0), ('highlights', 5.0)):
        c = linear_to_slog3(np.full((1, 3), 0.18 * 2 ** at))
        gr = {'balance': {z: [4.0, 0.0]}}
        uv = suv(sc(gr, c))[0] - suv(sc({}, c))[0]
        others = [suv(sc(gr, linear_to_slog3(np.full((1, 3), 0.18 * 2 ** a))))[0] - suv(sc({}, linear_to_slog3(np.full((1, 3), 0.18 * 2 ** a))))[0]
                  for a in (-5.0, 0.0, 5.0) if a != at]
        add('balance %s +4 temp warms its zone 4 steps, others untouched' % z, abs(float(uv @ WARM_AXIS) / WHITE_STEP_UV - 4) < 0.1 and max(float(np.linalg.norm(o)) for o in others) < 1e-4,
            '%.3f steps; others %.1e' % (float(uv @ WARM_AXIS) / WHITE_STEP_UV, max(float(np.linalg.norm(o)) for o in others)))
    ws, wm, wh = zone_weights(np.geomspace(1e-4, 100, 500))
    add('zone weights sum to one', float(np.max(np.abs(ws + wm + wh - 1))) < 1e-12)
    col = linear_to_slog3(np.array([[0.30, 0.18, 0.10]]))
    a, b = sc({}, col)[0], sc({'saturation': 1.5}, col)[0]
    la = float(LUMA_WORK @ a)
    add('saturation 1.5 scales distance from luminance by 1.5', np.allclose(b - la, 1.5 * (a - la)) and abs(float(LUMA_WORK @ b) - la) < 1e-12)

    # --- layer C: scene white, clip desaturation, tone modes, peak
    clipw = np.full((1, 3), 0.875)
    for ex, lim in ((-2.5, 0.93), (-1.0, 0.95), (0.0, 0.95)):
        v2 = float(grade_transform(clipw, {'version': 2, 'exposure': ex})[0, 1])
        v1 = float(grade_transform(clipw, {'exposure': ex})[0, 1])
        add('scene_white auto: clipped white at exposure %+.1f reaches >= %.0f %% signal' % (ex, 100 * lim), v2 >= lim, 'v2 %.1f %% (v1 %.1f %%)' % (100 * v2, 100 * v1))
    xs = np.geomspace(1e-3, 300, 4000)
    lx = np.log2(xs)
    for sw in (1.36, 1.6, 2.2, 3.0, 4.0, 12.0):
        gg = prepare_grade({'version': 2, 'scene_white': sw})
        y, y0 = _tone(xs, gg), tonescale(xs)
        ident = float(np.max(np.abs(y[xs <= 0.18 * 2] - y0[xs <= 0.18 * 2])))
        skin = (xs >= 0.2) & (xs <= 0.5)
        sk = float(np.max(np.abs(np.log2(highlight_remap(xs[skin], *gg.remap) / xs[skin]))))
        band = (xs >= 0.18) & (xs <= 1.5 * sw)
        ratio = float(np.max(np.gradient(y ** (1 / 2.4), lx)[band] / np.gradient(y0 ** (1 / 2.4), lx)[band]))
        reached = float(_tone(np.array(sw), gg))
        ok = (np.all(np.diff(y) > 0) and ident == 0.0 and sk < 0.1 and ratio < HL_MAX_SLOPE + 0.02 and reached >= float(tonescale(sw)) - 1e-12
              and (reached > 0.9 - 1e-6 or sw < 3.0))
        add('scene_white %.2f: monotonic, identity to 1 st over grey, skin 0.2-0.5 moves < 0.1 st, slope rise <= %.1fx, white_level reached from W 3'
            % (sw, HL_MAX_SLOPE), ok, 'skin %.3f st, slope x%.3f, white %.1f %% signal (standard %.1f %%), knee %.2f st' % (sk, ratio, 100 * reached ** (1 / 2.4), 100 * float(tonescale(sw)) ** (1 / 2.4), gg.remap[0]))
    grs = [{'version': 2, 'exposure': e} for e in (-2.6, -2.0, -1.2)]
    ssw = shared_scene_white(grs)
    add('shared_scene_white: median of the auto scene whites', abs(ssw - auto_scene_white(grs[1])) < 1e-12, '%.3f' % ssw)
    tinted_clip = np.array([[0.875, 0.875, 0.875], [0.90, 0.88, 0.86]])
    o1 = grade_transform(tinted_clip, {'version': 2, 'neutral': [0.35, -0.5]})
    o0 = grade_transform(tinted_clip, {'neutral': [0.35, -0.5]})
    add('clip desaturation: clipped white is neutral after white balance', float(np.ptp(o1, axis=1).max()) < 1e-6, 'v2 spread %.1e (v1 %.3f)' % (float(np.ptp(o1, axis=1).max()), float(np.ptp(o0, axis=1).max())))
    below = linear_to_slog3(np.array([[0.30, 0.18, 0.10]]))
    add('clip desaturation leaves colours well below clip alone', float(np.max(np.abs(sc({}, below) - sc({'clip_desat': 0.0}, below)))) == 0.0)
    sat = np.array([[0.9, 0.2, 0.1], [0.2, 0.9, 0.15], [0.1, 0.3, 0.95], [0.8, 0.8, 0.1]])
    hd = []
    for ex in (-2.0, 0.0, 2.0, 4.0):
        st = grade_stages(linear_to_slog3(sat * 2 ** ex / 4), {'version': 2, 'tone_mode': 'norm', 'shoulder_desat': 0.0, 'peak_knee': None})
        sl = st['scene'] @ M_WORK_TO_709.T
        h_in = oklab_to_lch(linear709_to_oklab(np.maximum(sl, 0)))[2]
        h_out = oklab_to_lch(linear709_to_oklab(np.maximum(st['display_linear'], 0)))[2]
        hd.append(float(np.max(np.abs((h_out - h_in + 180) % 360 - 180))))
    add("tone_mode 'norm' keeps hue (shoulder_desat 0)", max(hd) < 0.5, 'max hue change %.3f deg' % max(hd))
    big = np.array([[1.4, 0.95, 0.2], [0.99, 0.99, 0.99], [5.0, 5.0, 5.0]])
    sp = soft_peak(big, 0.9)
    add('soft peak: below 1, monotonic, keeps ratios', float(sp.max()) < 1.0 and np.allclose(sp[0] / sp[0, 0], big[0] / big[0, 0]) and sp[2, 0] > sp[1, 0])

    # --- layer D: secondaries
    skin = oklab_to_linear709(np.array([[0.62, 0.05 * np.cos(np.radians(36.0)), 0.05 * np.sin(np.radians(36.0))]]))
    q = qualifier_matte(skin, 'skin', linear=True)
    sky_px = np.array([[0.2, 0.35, 0.7]])
    add('skin qualifier selects skin, not sky', float(q[0]) > 0.99 and float(qualifier_matte(sky_px, 'skin', linear=True)[0]) < 0.01,
        'skin %.3f sky %.3f' % (float(q[0]), float(qualifier_matte(sky_px, 'skin', linear=True)[0])))
    cube = np.stack(np.meshgrid(*[np.linspace(0, 1, 24)] * 3, indexing='ij'), -1).reshape(-1, 3)
    fp = float(np.mean(qualifier_matte(cube, 'skin') > 0.5))
    add('skin qualifier is selective: under 3 % of a uniform Rec.709 code cube selected', fp < 0.03, '%.2f %%' % (100 * fp))
    wm = qualifier_matte(np.full((10, 20, 3), 0.6), {'chroma': [0.0, 1.0]}, window=[[0.25, 0.2, 0.5, 0.6]])
    add('qualifier window: 1 inside the box, 0 far outside', wm[5, 10] == 1.0 and wm[0, 0] == 0.0)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        pw = prepare_grade({'version': 2, 'secondaries': [{'qualifier': {}}]}).warnings
    add('a secondary with no adjustment and an everything qualifier is warned about', len([w for w in pw if 'secondaries[0]' in w]) == 2, '; '.join(pw))
    lab0 = oklab_to_lch(linear709_to_oklab(skin))
    sec = [{'qualifier': 'skin', 'hue_shift': 5.0, 'chroma_gain': 0.8, 'lightness_gain': 1.1, 'lightness_offset': 0.0}]
    lab1 = oklab_to_lch(linear709_to_oklab(apply_secondaries(skin, sec)))
    add('secondary on skin: hue +5 deg, chroma x0.8, lightness x1.1', abs(float(lab1[2][0] - lab0[2][0]) - 5) < 1e-6 and abs(float(lab1[1][0] / lab0[1][0]) - 0.8) < 1e-6 and abs(float(lab1[0][0] / lab0[0][0]) - 1.1) < 1e-6,
        'dh %.4f, C x%.4f, L x%.4f' % (float(lab1[2][0] - lab0[2][0]), float(lab1[1][0] / lab0[1][0]), float(lab1[0][0] / lab0[0][0])))
    add('secondary leaves unqualified colours alone', float(np.max(np.abs(apply_secondaries(sky_px, sec) - sky_px))) < 1e-12)
    o = grade_transform(grey, {'version': 2, 'secondaries': sec + [{'qualifier': 'sky', 'chroma_gain': 1.3}]})
    add('secondaries keep the neutral axis neutral (chroma qualifier excludes greys)', float(np.max(np.abs(o - o[:, 1:2]))) < 1e-6, '%.1e' % float(np.max(np.abs(o - o[:, 1:2]))))
    try:
        validate_grade({'version': 2, 'exposure': 12, 'secondaries': [{'qualifier': 'skn'}], 'tone_mode': 'x'})
        add('validation reports every error', False)
    except GradeError as err:
        add('validation reports every error', str(err).count('\n') == 3, str(err).replace('\n', ' |'))
    gd = {'version': 2, 'look': {'name': 'neutral', 'strength': 1.0}}
    try:
        lo = grade_transform(code[:100], gd)
        add('look hook calls looks.apply_look (neutral look ~ identity)', float(np.max(np.abs(lo - grade_transform(code[:100], {'version': 2})))) < 2e-3,
            'max diff %.2e' % float(np.max(np.abs(lo - grade_transform(code[:100], {'version': 2})))))
    except RuntimeError as err:
        add('look hook: looks.py missing gives a clear error', 'looks.py' in str(err), str(err)[:80])
    add('describe_grade: one line per layer', len(describe_grade(busy)) == 8)

    # --- clip desaturation on one-channel clips, monotonic along saturated directions up to code 1.0
    lamp = grade_transform(np.array([[0.875, 0.70, 0.45]]), {'version': 2, 'neutral': [0.3, -0.4]})[0]
    lamp1 = grade_transform(np.array([[0.875, 0.70, 0.45]]), {'version': 2, 'neutral': [0.3, -0.4], 'clip_desat': 0.0})[0]
    add('clip desaturation catches a lamp clipped in red only (spread of code values shrinks by > 40 %)', np.ptp(lamp) < 0.6 * np.ptp(lamp1),
        'spread %.3f (without %.3f), clip_norm %.3f' % (float(np.ptp(lamp)), float(np.ptp(lamp1)), float(clip_norm(np.array([0.875, 0.70, 0.45])))))
    worst, negv = 1.0, 1.0
    for d in ([0.2, 0.4, 1.0], [0.3, 0.5, 1.0], [1.0, 0.4, 0.3], [1.0, 0.6, 0.35], [0.3, 1.0, 0.2], [1.0, 0.1, 0.9]):
        for gr in ({'version': 2}, {'version': 2, 'exposure': 1.0}, {'version': 2, 'exposure': -2.0, 'neutral': [0.3, -0.4]}):
            st = grade_stages(np.outer(np.linspace(0, 1, 2001), d), gr)
            worst = min(worst, float(np.min(np.diff(st['display_linear'] @ LUMA_709))))
            negv = min(negv, float(np.min(st['display_linear'] @ LUMA_709)))
    add('display luminance along saturated camera directions up to code 1.0: no dip > 5e-4, never below -2e-5 (display-linear)', worst >= -5e-4 and negv >= -2e-5, 'min step %.2e, min value %.2e' % (worst, negv))
    # --- grade dict robustness
    try:
        prepare_grade({'version': 2, 'expsure': 1.0})
        add("misspelt key ('expsure') is an error", False)
    except GradeError as err:
        add("misspelt key ('expsure') is an error", 'exposure' in str(err), str(err).replace('\n', ' |'))
    pg = prepare_grade({'version': 2, 'exposure': -1.0, 'secondaries': [{'qualifier': 'skin', 'chroma_gain': 0.9}]})
    rt = json.loads(json.dumps(pg))
    add('a prepared grade is JSON-serialisable and round-trips to the same picture', float(np.max(np.abs(grade_transform(code[:500], rt) - grade_transform(code[:500], pg)))) == 0.0)
    fake = grade_transform(code[:10], {'version': 2, '_prepared': True})
    add("a '_prepared' flag in user input is not trusted", np.allclose(fake, grade_transform(code[:10], {'version': 2})))
    # --- baked LUT accuracy for a grade with secondaries (perceptual, CIELAB delta E against the exact transform)
    full = dict(busy, tone_mode='channel', temp=3.0, balance={'shadows': [0, -2], 'highlights': [3, 0]},
                secondaries=[{'qualifier': 'skin', 'hue_shift': -4, 'chroma_gain': 0.85, 'lightness_gain': 1.05},
                             {'qualifier': 'sky', 'chroma_gain': 1.2, 'lightness_gain': 0.95}, {'qualifier': 'foliage', 'hue_shift': 6, 'chroma_gain': 0.9}])
    exact = rec709_code_to_lab(grade_transform(code, full))
    for name, gr in (('v1 dict', {'exposure': -1.3, 'neutral': [0.05, -0.04]}), ('v2 defaults, exposure -2.2', {'version': 2, 'exposure': -2.2})):
        e0 = rec709_code_to_lab(grade_transform(code, gr))
        r = []
        for size in (33, 65):
            de = np.linalg.norm(rec709_code_to_lab(apply_lut_tetrahedral(code, bake_lut(gr, size), size)) - e0, axis=-1)
            r.append('%d: max %.3f p99 %.3f' % (size, float(de.max()), float(np.percentile(de, 99))))
        add('LUT accuracy, %s (information)' % name, True, ' | '.join(r))
    for size, tmax, t99 in ((33, 16.0, 3.5), (65, 5.0, 1.5)):
        table = bake_lut(full, size)
        de = np.linalg.norm(rec709_code_to_lab(apply_lut_tetrahedral(code, table, size)) - exact, axis=-1)
        add('LUT %d^3 tetrahedral: max dE76 < %.1f, p99 < %.1f (realistic colours, grade with 3 secondaries)' % (size, tmax, t99),
            float(de.max()) < tmax and float(np.percentile(de, 99)) < t99, 'max %.3f p99 %.3f mean %.4f' % (float(de.max()), float(np.percentile(de, 99)), float(de.mean())))
    return out


if __name__ == '__main__':
    results = self_test()
    for name, ok, detail in results:
        print('%s  %s  %s' % ('PASS' if ok else 'FAIL', name, detail))
    print('%d / %d passed' % (sum(ok for _, ok, _ in results), len(results)))
    raise SystemExit(0 if all(ok for _, ok, _ in results) else 1)
