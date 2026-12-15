#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The "recipe" look: the artist's own photo develop settings (their raw editor, Kelvin) applied to video.

A recipe look is a look file (LOOKS.md) with "type": "recipe". Instead of acting on display light after the engine's
tone scale (layer E), it REPLACES the creative layers: it takes the technical base's scene-linear picture (colorsci
'scene' stage: decode, white balance, exposure; Rec.2020) and runs a port of Kelvin's per-pixel develop pass, in the
same order and working space (linear ProPhoto, D50), with the controls the artist set on their photos:

  profile HueSatMap (+ chroma gain) -> exposure -> highlights / shadows / whites / blacks (EV-band gains + black ramp)
  -> profile tone curve composed with Contrast, with the RGBTone rule -> highlight chroma fade -> Oklab block: HSL hue /
  saturation / luminance -> colour grading (split tone) -> vibrance / saturation -> sRGB gamut soft clip -> display.

Formulas: ~/code/kelvin crates/kelvin-pipeline/src/shaders/develop.wgsl (apply_hswb, apply_tone, color_block,
gamut_soft_clip), luts.rs (bake_tone_lut), kelvin-core tone.rs (contrast_encoded). Ported by the colourist on 2026-12-05
(kelvin_look.py, outside the repository) and generalised here. Two video-specific terms: an exposure anchor (the
recipe's Exposure slider for video, `recipe.exposure`, and RAW_GREY: where a metered raw puts an 18 % grey) and a small
black anchor (`video.black_anchor`, subtracted from the scene picture: the technical base keeps a floor a raw converter
does not have).

Highlights is LOCAL in Kelvin: its EV gain is driven by the edge-aware local mean of log luminance (a guided filter).
Here it is a SPATIAL stage of the look ("spatial": {"local_highlights": {...}}), applied BEFORE the grade LUT on the log
picture, next to glow and grain (which come after it):
  - export (render.py / fastexport.py): prefilter() returns an ffmpeg graph piece placed before lut3d; the Metal exporter
    parses the same piece (fastexport._parse_kelvin) and runs its guided-filter kernels;
  - the compare view (src/agent/shaders/lut3d.frag): the same offset from a local mean computed on the GPU;
  - the per-pixel engine (colorsci.grade_transform, LUT bakes) leaves Highlights out, like glow and grain.

Look file:
  {"name", "type": "recipe", "description", "version", "strength" (0..1.5: mix with the technical base, display code),
   "recipe": {"exposure" EV (video anchor), "contrast", "highlights", "shadows", "whites", "blacks" (-100..100),
              "saturation", "vibrance" (-100..100), "hsl_hue" / "hsl_sat" / "hsl_lum" [8] (-100..100: red, orange,
              yellow, green, aqua, blue, purple, magenta), "grade_shadows" / "grade_midtones" / "grade_highlights" /
              "grade_global" [hue deg, saturation 0..100], "blending", "balance", "wb_kelvin" (picks the profile's
              HueSatMap mix)},
   "profile": {"name", "tone_curve": [y...] (uniform x), "exposure_offset", "chroma_gain", "highlight_fade": [a, b],
               "hsm": {"hue_div", "sat_div", "val_div", "tables": [b64 little-endian f16 ...]}, "illuminants": [{cct}, ..]}
               (optional: without it the identity profile: straight curve, no HueSatMap),
   "video": {"black_anchor": 0.006, "raw_grey": 0.7056},
   "spatial": {"local_highlights": {"amount" (= highlights / 100, -1..1), "radius" (part of the long edge, 0.0208),
               "eps" 0.003}, "glow": {...}, "grain": {...}},
   "source": {...}   what it was made from (photos, synchronised controls, the per-photo parts left out)}
"""
import base64
import json
import math
import os

import numpy as np

# ---------------------------------------------------------------------------------------------------- colour spaces


def _rgb2xyz(prim, white):
    M = np.array([[x / y, 1.0, (1 - x - y) / y] for x, y in prim]).T
    Wv = np.array([white[0] / white[1], 1.0, (1 - white[0] - white[1]) / white[1]])
    return M * np.linalg.solve(M, Wv)


D65 = (0.3127, 0.3290)
D50 = (0.3457, 0.3585)
M2020 = _rgb2xyz([(0.708, 0.292), (0.170, 0.797), (0.131, 0.046)], D65)
M709 = _rgb2xyz([(0.64, 0.33), (0.30, 0.60), (0.15, 0.06)], D65)
MPP = _rgb2xyz([(0.7347, 0.2653), (0.1596, 0.8404), (0.0366, 0.0001)], D50)
_B = np.array([[0.8951, 0.2664, -0.1614], [-0.7502, 1.7135, 0.0367], [0.0389, -0.0685, 1.0296]])


def _wp(w):
    return np.array([w[0] / w[1], 1.0, (1 - w[0] - w[1]) / w[1]])


BRAD_65_50 = np.linalg.inv(_B) @ np.diag((_B @ _wp(D50)) / (_B @ _wp(D65))) @ _B
R2020_TO_PP = np.linalg.inv(MPP) @ BRAD_65_50 @ M2020
PP_TO_709 = np.linalg.inv(M709) @ np.linalg.inv(BRAD_65_50) @ MPP
R709_TO_PP = np.linalg.inv(PP_TO_709)
LUM_PP = MPP[1]
OK_M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
                  [0.0883024619, 0.2817188376, 0.6299787005]])
OK_M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
                  [0.0259040371, 0.7827717662, -0.8086757660]])
OK_M2I = np.linalg.inv(OK_M2)
OK_M1I = np.linalg.inv(OK_M1)

SLOG_K = 261.5 / 1023.0 * np.log10(2.0)      # S-Log3 code per stop (log segment): 0.07695
RAW_GREY = 0.127 / 0.18                      # a metered Sony raw puts an 18 % grey at about 12.7 % of sensor clip
BLACK_ANCHOR = 0.006                         # scene-linear floor of the technical base (grey = 0.18)
HL_RADIUS = 20 * 4 / 3840.0                  # the local mean's radius as a part of the long edge (2 % of it, as Kelvin)
HL_EPS = 0.003
HSL_CENTRES = np.array([29.0, 53.0, 110.0, 142.0, 195.0, 264.0, 307.0, 350.0])
BANDS = ['red', 'orange', 'yellow', 'green', 'aqua', 'blue', 'purple', 'magenta']

RECIPE_KEYS = {'exposure': (-5, 5), 'contrast': (-100, 100), 'highlights': (-100, 100), 'shadows': (-100, 100),
               'whites': (-100, 100), 'blacks': (-100, 100), 'saturation': (-100, 100), 'vibrance': (-100, 100),
               'blending': (0, 100), 'balance': (-100, 100), 'wb_kelvin': (2000, 50000)}
RECIPE_LISTS = ('hsl_hue', 'hsl_sat', 'hsl_lum')
RECIPE_GRADES = ('grade_shadows', 'grade_midtones', 'grade_highlights', 'grade_global')
RECIPE_DEFAULT = dict({k: 0.0 for k in RECIPE_KEYS}, blending=50.0, wb_kelvin=5500.0, hsl_hue=[0.0] * 8, hsl_sat=[0.0] * 8,
                      hsl_lum=[0.0] * 8, grade_shadows=[0.0, 0.0], grade_midtones=[0.0, 0.0], grade_highlights=[0.0, 0.0],
                      grade_global=[0.0, 0.0])


class RecipeError(ValueError):
    pass


def is_recipe(look):
    return isinstance(look, dict) and look.get('type') == 'recipe'


def srgb_enc(v):
    v = np.clip(v, 0.0, 1.0)
    return np.where(v <= 0.0031308, 12.92 * v, 1.055 * np.power(v, 1 / 2.4) - 0.055)


def srgb_dec(e):
    e = np.clip(e, 0.0, 1.0)
    return np.where(e <= 0.04045, e / 12.92, np.power((e + 0.055) / 1.055, 2.4))


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


# ---------------------------------------------------------------------------------------------------------- profile

IDENTITY_PROFILE = {'name': 'identity', 'tone_curve': [0.0, 1.0], 'exposure_offset': 0.0, 'chroma_gain': 1.0,
                    'highlight_fade': [0.0, 0.0]}


class Profile:
    """A camera profile as Kelvin's JSON resources hold it (tone curve, HueSatMap tables, offsets)."""

    def __init__(self, p):
        p = p or IDENTITY_PROFILE
        self.data = p
        self.curve_y = np.asarray(p.get('tone_curve') or [0.0, 1.0], dtype=np.float64)
        self.exposure_offset = float(p.get('exposure_offset', 0.0))
        self.chroma_gain = float(p.get('chroma_gain', 1.0))
        self.fade = [float(x) for x in (p.get('highlight_fade') or [0.0, 0.0])]
        self.hsm = p.get('hsm')
        self._tabs = None

    def curve(self, x):
        return np.interp(np.clip(x, 0.0, 1.0), np.linspace(0.0, 1.0, len(self.curve_y)), self.curve_y)

    def hsm_table(self, kelvin):
        if not self.hsm:
            return None
        h = self.hsm
        if self._tabs is None:
            self._tabs = [np.frombuffer(base64.b64decode(t), dtype='<f2').astype(np.float64)
                          .reshape(h['val_div'], h['hue_div'], h['sat_div'], 3)[0] for t in h['tables']]
        tabs = self._tabs
        ill = self.data.get('illuminants') or []
        if len(tabs) > 1 and len(ill) > 1:
            t1, t2 = float(ill[0]['cct']), float(ill[1]['cct'])
            g = 1.0 if kelvin <= t1 else 0.0 if kelvin >= t2 else ((1 / kelvin) - (1 / t2)) / ((1 / t1) - (1 / t2))
            t = tabs[0] * g + tabs[1] * (1 - g)
        else:
            t = tabs[0]
        t = t.copy()
        sd = t.shape[1]
        for s in range(1, sd):
            t[:, s, 1] = np.clip(t[:, s, 1] * self.chroma_gain, 0.0, (sd - 1) / s)
        return t


_PROFILES = {}


def profile_of(look):
    p = look.get('profile') or IDENTITY_PROFILE
    key = json.dumps(p, sort_keys=True)[:4096] + str(len(json.dumps(p)))
    if key not in _PROFILES:
        if len(_PROFILES) > 8:
            _PROFILES.clear()
        _PROFILES[key] = Profile(p)
    return _PROFILES[key]


def rgb_to_hsv(c):
    v = c.max(-1)
    mn = c.min(-1)
    gap = v - mn
    safe = np.where(gap > 0, gap, 1.0)
    r, g, b = c[..., 0], c[..., 1], c[..., 2]
    h = np.where(r == v, (g - b) / safe, np.where(g == v, 2.0 + (b - r) / safe, 4.0 + (r - g) / safe))
    h = np.where(h < 0, h + 6.0, h)
    ok = (gap > 0) & (v > 0)
    return np.where(ok, h, 0.0), np.where(ok, gap / np.where(v > 0, v, 1.0), 0.0), v


def hsv_to_rgb(h, s, v):
    hh = h - 6.0 * np.floor(h / 6.0)
    i = np.floor(hh)
    f = hh - i
    p = v * (1 - s)
    q = v * (1 - s * f)
    t = v * (1 - s * (1 - f))
    i = np.clip(i.astype(int), 0, 5)
    return np.stack([np.choose(i, [v, q, p, p, t, v]), np.choose(i, [t, v, v, q, p, p]), np.choose(i, [p, p, t, v, v, q])], -1)


def hsm_apply(c, tab):
    if tab is None:
        return c
    cl = np.clip(c, 0.0, 1.0)
    hc, sc, vc = rgb_to_hsv(cl)
    hd, sd = tab.shape[0], tab.shape[1]
    hs = hc / 6.0 * hd
    h0 = np.floor(hs).astype(int) % hd
    h1 = (h0 + 1) % hd
    fh = (hs - np.floor(hs))[..., None]
    ss = np.clip(sc, 0, 1) * (sd - 1)
    s0 = np.minimum(np.floor(ss).astype(int), sd - 1)
    s1 = np.minimum(s0 + 1, sd - 1)
    fs = (ss - s0)[..., None]
    e = (tab[h0, s0] * (1 - fh) + tab[h1, s0] * fh) * (1 - fs) + (tab[h0, s1] * (1 - fh) + tab[h1, s1] * fh) * fs
    h, s, v = rgb_to_hsv(np.maximum(c, 0.0))
    out = hsv_to_rgb(h + e[..., 0] / 60.0, np.minimum(s * e[..., 1], 1.0), np.maximum(v * e[..., 2], 0.0))
    bad = (out < 0).any(-1) | (vc <= 0)
    return np.where(bad[..., None], c, out)


# ------------------------------------------------------------------------------------------------------------- tone

def gauss(x, c, s):
    return np.exp(-0.5 * ((x - c) / s) ** 2)


def hswb(c, hi, sh, wh, bk, ym=None):
    """Kelvin apply_hswb: EV-band gains (uniform RGB) and the black ramp. hi..bk are slider / 100. ym is the local mean
    of log2 luminance (None: the pixel's own, i.e. no local mean)."""
    yl = np.log2(np.maximum(c @ LUM_PP, 1e-6))
    ym = yl if ym is None else ym
    ev = 2 * hi * gauss(ym, 0.0, 1.5) * (ym >= -4.0) + 2 * sh * gauss(ym, -6.0, 2.0) + wh * gauss(yl, 0.0, 0.7) + bk * gauss(yl, -8.0, 1.2)
    out = c * np.exp2(ev)[..., None]
    if bk < 0:
        black = -bk * 0.005
        slope = 1 / (1 - black)
        radius = min(0.5 * black, (1 - black) / 16)
        q = slope / (4 * radius)
        lo, hi_ = black - radius, black + radius
        out = np.where(out >= hi_, (out - black) * slope, np.where(out > lo, q * (out - lo) ** 2, 0.0))
    return out


def contrast_encoded(e, pivot, amount):
    """kelvin-core tone.rs contrast_encoded: symmetric gamma-S about the encoded pivot, amount -1..1."""
    if amount == 0.0:
        return e
    g = 2.0 ** (0.55 * amount)
    p = min(max(pivot, 0.05), 0.95)
    e = np.clip(e, 0.0, 1.0)
    return np.where(e < p, p * np.power(e / p, g), 1.0 - (1.0 - p) * np.power(np.maximum((1.0 - e) / (1.0 - p), 0.0), g))


def master_curve(prof, contrast):
    """The tone LUT's master curve T(x) = decode(contrast(encode(profile(x)))) on 1024 linear points (luts.rs)."""
    x = np.linspace(0.0, 1.0, 1024)
    e = srgb_enc(prof.curve(x))
    pivot = float(srgb_enc(prof.curve(np.array(0.18))))
    e = contrast_encoded(e, pivot, float(np.clip(contrast, -100, 100)) / 100.0)
    return srgb_dec(e)


def tone(c, prof, contrast=0.0):
    T = master_curve(prof, contrast)
    xs = np.linspace(0.0, 1.0, len(T))
    curve = lambda v: np.interp(np.clip(v, 0, 1), xs, T)   # noqa: E731
    hi = c.max(-1)
    lo = c.min(-1)
    thi, tlo, d = curve(hi), curve(lo), hi - lo
    k = np.where(d > 1e-6, (thi - tlo) / np.where(d > 1e-6, d, 1.0), 0.0)
    out = tlo[..., None] + k[..., None] * (np.minimum(c, hi[..., None]) - lo[..., None])
    out = np.where((d > 1e-6)[..., None], out, thi[..., None])
    a, b = prof.fade
    keep = np.clip(1 - a * smoothstep(0.5, 1.0, lo) - b * smoothstep(1.0, 2.0, lo), 0, 1)[..., None]
    return (out @ LUM_PP)[..., None] * (1 - keep) + out * keep


# ------------------------------------------------------------------------------------------------------ Oklab block

def band_weight(h, i):
    c = HSL_CENTRES[i]
    prev = HSL_CENTRES[(i + 7) % 8]
    nxt = HSL_CENTRES[(i + 1) % 8]
    d = h - c
    d = d - 360.0 * np.round(d / 360.0)
    wr = nxt - c
    wr = wr + 360 if wr <= 0 else wr
    wl = c - prev
    wl = wl + 360 if wl <= 0 else wl
    w = np.clip(np.where(d >= 0, 1 - d / wr, 1 + d / wl), 0, 1)
    return w * w * (3 - 2 * w)


def toe(x):
    k1, k2 = 0.206, 0.03
    k3 = (1 + k1) / (1 + k2)
    return 0.5 * (k3 * x - k1 + np.sqrt((k3 * x - k1) ** 2 + 4 * k2 * k3 * x))


_CMAX = None


def cmax(h, l):
    """max Oklab chroma inside sRGB for hue h (rad) and lightness l: a table (as Kelvin's gamut LUT), bilinear."""
    global _CMAX
    if _CMAX is None:
        hs = np.linspace(0, 2 * np.pi, 181)
        ls = np.linspace(0, 1, 65)
        H, L = np.meshgrid(hs, ls, indexing='ij')
        lo = np.zeros_like(H)
        hi = np.full_like(H, 0.6)
        for _ in range(24):
            mid = 0.5 * (lo + hi)
            lab = np.stack([L, mid * np.cos(H), mid * np.sin(H)], -1)
            rgb = ((lab @ OK_M2I.T) ** 3) @ OK_M1I.T
            inside = ((rgb >= -1e-5) & (rgb <= 1 + 1e-5)).all(-1)
            lo = np.where(inside, mid, lo)
            hi = np.where(inside, hi, mid)
        lo[:, 0] = 0
        lo[:, -1] = 0
        _CMAX = lo
    t = _CMAX
    hh = np.mod(h, 2 * np.pi) / (2 * np.pi) * 180
    i = np.clip(np.floor(hh).astype(int), 0, 179)
    f = hh - i
    ll = np.clip(l, 0, 1) * 64
    j = np.clip(np.floor(ll).astype(int), 0, 63)
    g = ll - j
    return (t[i, j] * (1 - f) + t[i + 1, j] * f) * (1 - g) + (t[i, j + 1] * (1 - f) + t[i + 1, j + 1] * f) * g


def grade_weights(l, blending, balance):
    e = toe(np.clip(l, 0, 1))
    mid = 0.5 - (balance / 100.0) * 0.3
    blend = min(max(blending / 100.0, 0.0), 1.0)
    ws = (1 - smoothstep(0.0, mid, e)) * (1 - blend) + (1 - smoothstep(0.0, 1.0, e)) * blend
    wh = smoothstep(mid, 1.0, e) * (1 - blend) + smoothstep(0.0, 1.0, e) * blend
    return ws, np.maximum(1 - ws - wh, 0.0), wh


def skin_weight(hdeg):
    return smoothstep(25.0, 40.0, hdeg) * (1.0 - smoothstep(70.0, 90.0, hdeg))


def to_oklab(lin709, clamp=True):
    """Oklab of linear Rec.709 light; clamp=False keeps colours outside Rec.709 (negative channels, LMS still positive
    for real colours), as Kelvin's prophoto_to_oklab does through the wide working space."""
    return np.cbrt((np.maximum(lin709, 0.0) if clamp else lin709) @ OK_M1.T) @ OK_M2.T


def from_oklab(lab):
    return ((lab @ OK_M2I.T) ** 3) @ OK_M1I.T


def color_block(c, r):
    """Kelvin color_block on ProPhoto light: HSL -> colour grading -> vibrance / saturation. Returns ProPhoto light."""
    lab = to_oklab(np.maximum(c, 0.0) @ PP_TO_709.T, clamp=False)
    l = lab[..., 0]
    chroma = np.hypot(lab[..., 1], lab[..., 2])
    h = np.arctan2(lab[..., 2], lab[..., 1])
    hdeg = np.degrees(h) % 360.0
    cw = smoothstep(0.004, 0.05, chroma)
    hue, sat, lum = (np.asarray(r[k], float) / 100.0 for k in RECIPE_LISTS)
    if np.any(hue) or np.any(sat) or np.any(lum):
        w = [band_weight(hdeg, i) for i in range(8)]
        dh = sum(w[i] * hue[i] for i in range(8))
        ds = sum(w[i] * sat[i] for i in range(8))
        dl = sum(w[i] * lum[i] for i in range(8))
        h = h + np.radians(50.0) * dh * cw
        chroma = chroma * np.maximum(1.0 + ds * cw, 0.0)
        g = np.power(np.exp2(dl * cw), 1.0 / 3.0)
        l = l * g
        chroma = chroma * g
    ab = np.stack([chroma * np.cos(h), chroma * np.sin(h)], -1)
    grades = [r[k] for k in RECIPE_GRADES]
    if any(g[1] != 0 for g in grades):
        ws, wm, wh = grade_weights(l, r['blending'], r['balance'])
        for (ghue, gsat), w in zip(grades, (ws, wm, wh, np.ones_like(l))):
            if gsat == 0:
                continue
            hk = np.radians(ghue)
            ab = ab + (0.6 * (gsat / 100.0) * w * cmax(np.full_like(l, hk), l))[..., None] * np.array([np.cos(hk), np.sin(hk)])
        chroma = np.hypot(ab[..., 0], ab[..., 1])
        h = np.arctan2(ab[..., 1], ab[..., 0])
    f = np.full_like(l, max(1.0 + r['saturation'] / 100.0, 0.0))
    vib = r['vibrance'] / 100.0
    if vib != 0:
        skin = skin_weight(np.degrees(h) % 360.0)
        vw = (1.0 - smoothstep(0.0, 1.0, chroma / 0.32)) * (1.0 - 0.6 * skin) if vib > 0 else 1.0
        f = f * np.maximum(1.0 + vib * vw, 0.0)
    ab = np.where((chroma > 1e-6)[..., None], ab * f[..., None], ab)
    return np.maximum(from_oklab(np.stack([l, ab[..., 0], ab[..., 1]], -1)) @ R709_TO_PP.T, 0.0)


def gamut_soft_clip_709(lin709):
    """Kelvin gamut_soft_clip into sRGB at constant hue (knee 0.8 Cmax), linear Rec.709 in and out."""
    lab = to_oklab(lin709, clamp=False)
    l = lab[..., 0]
    ch = np.hypot(lab[..., 1], lab[..., 2])
    hh = np.arctan2(lab[..., 2], lab[..., 1])
    cm = cmax(hh, l)
    s = 0.8 * cm
    rng = np.maximum(cm - s, 1e-5)
    c2 = s + (1 - np.exp(-(ch - s) / rng)) * rng
    k = np.where((ch > s) & (ch > 1e-4), c2 / np.maximum(ch, 1e-9), 1.0)
    return from_oklab(np.stack([l, lab[..., 1] * k, lab[..., 2] * k], -1))


# --------------------------------------------------------------------------------------------------------- the look

def controls(look):
    r = dict(RECIPE_DEFAULT)
    r.update(copy_jsonable(look.get('recipe') or {}))
    return r


def copy_jsonable(d):
    return json.loads(json.dumps(d))


def validate(look):
    if not is_recipe(look):
        raise RecipeError('not a recipe look')
    known = {'name', 'type', 'description', 'version', 'strength', 'notes', 'recipe', 'profile', 'video', 'spatial', 'source'}
    for k in look:
        if k not in known:
            raise RecipeError('recipe look: unknown key %r (known: %s)' % (k, ', '.join(sorted(known))))
    r = look.get('recipe')
    if not isinstance(r, dict):
        raise RecipeError('recipe look: "recipe" must be an object of develop controls')
    for k, v in r.items():
        if k in RECIPE_KEYS:
            lo, hi = RECIPE_KEYS[k]
            if not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise RecipeError('recipe.%s = %r: expected a number in %g..%g' % (k, v, lo, hi))
        elif k in RECIPE_LISTS:
            if not (isinstance(v, list) and len(v) == 8 and all(isinstance(x, (int, float)) and -100 <= x <= 100 for x in v)):
                raise RecipeError('recipe.%s: expected 8 numbers -100..100 (%s)' % (k, ', '.join(BANDS)))
        elif k in RECIPE_GRADES:
            if not (isinstance(v, list) and len(v) == 2 and 0 <= v[0] <= 360 and 0 <= v[1] <= 100):
                raise RecipeError('recipe.%s: expected [hue 0..360, saturation 0..100]' % k)
        else:
            raise RecipeError('recipe: unknown control %r' % k)
    s = look.get('strength', 1.0)
    if not isinstance(s, (int, float)) or not 0 <= s <= 1.5:
        raise RecipeError('strength: expected 0..1.5')
    p = look.get('profile')
    if p is not None:
        if not isinstance(p, dict) or not isinstance(p.get('tone_curve', [0, 1]), list) or len(p.get('tone_curve', [0, 1])) < 2:
            raise RecipeError('profile: expected {"tone_curve": [...], ...}')
        y = np.asarray(p.get('tone_curve', [0, 1]), float)
        if np.any(np.diff(y) < -1e-9):
            raise RecipeError('profile.tone_curve must not fall')
    sp = look.get('spatial') or {}
    lh = sp.get('local_highlights')
    if lh is not None:
        a = lh.get('amount', 0)
        if not -1 <= a <= 1 or not 0.002 <= lh.get('radius', HL_RADIUS) <= 0.1 or not 1e-5 <= lh.get('eps', HL_EPS) <= 0.1:
            raise RecipeError('spatial.local_highlights: amount -1..1, radius 0.002..0.1 (of the long edge), eps 1e-5..0.1')
    return look


def develop(scene2020, look, local_highlights=True, ym=None):
    """scene2020: scene-linear Rec.2020 (grey = 0.18) after the technical base. Returns linear Rec.709 display light
    (0..1) as an sRGB display would show the still. local_highlights=True: Highlights is left to the spatial stage
    (not applied here) when the look has one; ym (optional, per pixel) is the local mean for a reference evaluation."""
    r = controls(look)
    prof = profile_of(look)
    v = look.get('video') or {}
    c = np.maximum(np.asarray(scene2020, np.float64) - float(v.get('black_anchor', BLACK_ANCHOR)), 0.0) @ R2020_TO_PP.T
    c = c * float(v.get('raw_grey', RAW_GREY))
    c = hsm_apply(c, prof.hsm_table(r['wb_kelvin']))
    c = c * 2.0 ** (prof.exposure_offset + r['exposure'])
    spatial_hl = local_highlights and has_local_highlights(look)
    hi = 0.0 if spatial_hl and ym is None else r['highlights'] / 100.0
    c = hswb(c, hi, r['shadows'] / 100, r['whites'] / 100, r['blacks'] / 100, ym=ym)
    c = tone(np.maximum(c, 0.0), prof, r['contrast'])
    c = color_block(c, r)
    lin = np.clip(gamut_soft_clip_709(c @ PP_TO_709.T), 0.0, 1.0)
    return lin


def has_local_highlights(look):
    lh = (look.get('spatial') or {}).get('local_highlights') or {}
    return float(lh.get('amount', 0.0)) != 0.0


def display_code(lin709, gamma=2.4):
    """Display code values for a BT.1886 2.4 display showing the light an sRGB display shows of the still."""
    return np.power(np.clip(lin709, 0.0, 1.0), 1.0 / gamma)


def technical_base(grade):
    """The grade with its creative trims taken out (the recipe is the creative layer): saturation, contrast, shadow and
    highlight trims neutral, no look; white balance, exposure, temp / tint trims kept, and the trims listed in
    grade['technical']."""
    g = {k: v for k, v in dict(grade).items() if k != 'look'}
    keep = {k: g[k] for k in (g.get('technical') or []) if k in g}
    g.update(saturation=1.0, contrast=1.0, highlights=0.0, shadows=0.0)
    # trims the solver set for a technical reason (grade['technical'], e.g. the highlights lift that takes a sensor
    # clip two stops under the base ISO to white, C0101) are not creative: they stay, so the recipe's highlight tint
    # starts from a clip that is white (item 33)
    g.update(keep)
    return g


def grade_code(code, grade, look, base_code=None):
    """S-Log3 camera code (..., 3) through the technical base and the recipe -> display code values. strength mixes
    with the technical base's own display code (base_code, computed when not given)."""
    import colorsci as cs
    g = technical_base(grade)
    scene = cs.grade_stages(code, g)['scene']
    out = display_code(develop(scene, look), float(grade.get('display_gamma', 2.4)) if isinstance(grade, dict) else 2.4)
    s = float(look.get('strength', 1.0))
    if s != 1.0:
        if base_code is None:
            base_code = cs.grade_transform(code, g)
        out = base_code + s * (out - base_code)
    return np.clip(out, 0.0, 1.0)


# ------------------------------------------------------------------------------------------------- the spatial stage

def hl_params(look, grade):
    """Parameters of the local Highlights stage for one clip's grade, or None: amount (slider / 100), k (log code
    offset per unit of the band weight), const (log2 luminance offset: Kelvin's exposed domain from the S-Log3 code),
    radius (part of the long edge), eps, lum (luminance weights on code values)."""
    if not has_local_highlights(look):
        return None
    lh = look['spatial']['local_highlights']
    r = controls(look)
    prof = profile_of(look)
    v = look.get('video') or {}
    exp_g = float((grade or {}).get('exposure', 0.0))
    amount = float(lh['amount']) * float(look.get('strength', 1.0))
    const = math.log2(0.19) + exp_g + math.log2(float(v.get('raw_grey', RAW_GREY))) + prof.exposure_offset + float(r['exposure'])
    return {'amount': amount, 'k': 2 * amount * SLOG_K, 'const': const, 'ev_offset': const - exp_g,
            'radius': float(lh.get('radius', HL_RADIUS)), 'eps': float(lh.get('eps', HL_EPS)), 'lum': [float(x) for x in LUM_PP]}


def prefilter(look, grade, w, h):
    """ffmpeg graph piece for the local Highlights stage (one input, one output, gbrp16le S-Log3 code), to be placed
    directly before 'lut3d=file=' (it ends with ','). '' when the look has none. The format is the one the Metal
    exporter parses (fastexport._parse_kelvin): luminance of the code (colorchannelmixer), area-scaled to a quarter,
    self-guided filter, bicubic back, the EV gain 2 hi gauss(ym, 0, 1.5) [ym >= -4] as a log-code offset plane added
    with grainmerge (A + B - 0.5)."""
    p = hl_params(look, grade)
    if not p:
        return ''
    a = 65535.0
    ym = '(3.321928*(1023*val/%g-420)/261.5%+.5f)' % (a, p['const'])
    off = "clip(32767.5+65535*%.6f*exp(-0.5*pow(%s/1.5\\,2))*gte(%s\\,-4)\\,0\\,65535)" % (p['k'], ym, ym)
    sw, sh = max(2, w // 4), max(2, h // 4)
    rad = max(1, int(round(p['radius'] * max(w, h) / 4.0)))
    lum = list(LUM_PP) * 3
    return ("split=2[kmain][kg];[kg]colorchannelmixer=rr=%.4f:rg=%.4f:rb=%.4f:gr=%.4f:gg=%.4f:gb=%.4f:br=%.4f:bg=%.4f:bb=%.4f,"
            "scale=%d:%d:flags=area,guided=radius=%d:eps=%g:planes=7,scale=%d:%d:flags=bicubic,lutrgb=r='%s':g='%s':b='%s'[koff];"
            "[kmain][koff]blend=all_mode=grainmerge," % (*lum, sw, sh, rad, p['eps'], w, h, off, off, off))


def box_mean(img, r):
    """Clamped (2r+1)^2 box mean (as ffmpeg's guided filter), separable, via cumulative sums."""
    def along(a, axis):
        n = a.shape[axis]
        cs_ = np.cumsum(np.pad(a, [(1, 0) if i == axis else (0, 0) for i in range(a.ndim)]), axis=axis)
        idx = np.arange(n)
        lo = np.clip(idx - r, 0, n)
        hi = np.clip(idx + r + 1, 0, n)
        take = lambda i: np.take(cs_, i, axis=axis)   # noqa: E731
        cnt = (hi - lo).reshape([-1 if i == axis else 1 for i in range(a.ndim)])
        return (take(hi) - take(lo)) / cnt
    return along(along(img, 0), 1)


def guided_self(I, r, eps):
    m = box_mean(I, r)
    v = box_mean(I * I, r) - m * m
    a = v / (v + eps)
    b = m - a * m
    return box_mean(a, r) * I + box_mean(b, r)


def local_mean_reference(code_img, look, grade):
    """ym per pixel (log2 luminance, Kelvin's exposed domain) for a full-resolution S-Log3 code image (H, W, 3), the
    way the export computes it (quarter resolution guided filter, upsampled). For checks and stills."""
    p = hl_params(look, grade)
    H, W = code_img.shape[:2]
    I = code_img @ np.asarray(p['lum'])
    q = max(1, 4)
    hs, ws = H // q, W // q
    small = I[:hs * q, :ws * q].reshape(hs, q, ws, q).mean((1, 3))
    rad = max(1, int(round(p['radius'] * max(W, H) / 4.0)))
    g = guided_self(small, rad, p['eps'])
    yi = (np.arange(H) + 0.5) / q - 0.5
    xi = (np.arange(W) + 0.5) / q - 0.5
    gy = np.array([np.interp(xi, np.arange(ws), row) for row in g])
    full = np.array([np.interp(yi, np.arange(hs), col) for col in gy.T]).T
    return 3.321928 * (1023 * full - 420) / 261.5 + p['const'], full


def apply_prefilter(code_img, look, grade):
    """The local Highlights stage on an S-Log3 code image in numpy (reference for checks and stills)."""
    p = hl_params(look, grade)
    if not p:
        return code_img
    ym, _ = local_mean_reference(code_img, look, grade)
    off = p['k'] * np.exp(-0.5 * (ym / 1.5) ** 2) * (ym >= -4)
    return np.clip(code_img + off[..., None], 0.0, 1.0)


def white_code(look, grade=None):
    """Display code (R, G, B) where the recipe puts a very bright neutral (for the glow ceiling guard)."""
    import colorsci as cs
    g = technical_base(grade or {'version': 2})
    return grade_code(np.array([[0.875, 0.875, 0.875]]), g, look)[0]


def describe(look):
    """One line of what the recipe does, in the artist's photo terms."""
    r = controls(look)
    parts = []
    for k in ('contrast', 'highlights', 'shadows', 'whites', 'blacks', 'vibrance', 'saturation'):
        if r[k]:
            parts.append('%s %+d' % (k, round(r[k])))
    hues = ['%s %+d' % (BANDS[i], round(x)) for i, x in enumerate(r['hsl_hue']) if x]
    if hues:
        parts.append('hue: ' + ', '.join(hues))
    if r['grade_shadows'][1] or r['grade_highlights'][1]:
        parts.append('split tone: shadows %d deg / highlights %d deg' % (r['grade_shadows'][0], r['grade_highlights'][0]))
    sp = look.get('spatial') or {}
    if (sp.get('glow') or {}).get('amount'):
        parts.append('glow %.2f' % sp['glow']['amount'])
    if (sp.get('grain') or {}).get('amount'):
        parts.append('grain %.3f' % sp['grain']['amount'])
    return '; '.join(parts) or 'no changes'
