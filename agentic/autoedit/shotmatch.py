# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Shot matching instrument: measure graded shots the way a colourist compares them (zone by zone, on the picture and
on the scopes), say how far apart two shots are in perceptual units, suggest grade moves that bring shot B to shot A,
analyse a whole cut, and draw comparison pictures.

    signature    per-shot statistics after a grade (levels, key, contrast, zone balance, saturation, memory colours,
                 scene-referred facts)
    compare      differences A vs B with match / visible / jarring verdicts and ranked moves (optionally refined by
                 re-measuring), plus a side-by-side picture with scopes
    sequence     every segment of an edit decision list, cut-to-cut differences, scenes, heroes, report (JSON + Markdown)
    splitscreen  A | B with a movable split
    cutstrip     last frame of the outgoing shot next to the first frame of the incoming one, for every cut
    sheet        contact sheet of a sequence at the graded look
    selftest     synthetic recovery tests

Pictures are display-referred float arrays H x W x 3 of Rec.709 / BT.1886 code values in 0..1. Frames come from the
analysis cache (1 fps log frames, frame N at t = N - 1 s) or, with --exact, from the camera originals through ffmpeg;
anamorphic clips are de-squeezed and cropped exactly as render.py does. See SHOTMATCH.md.

Only the standard library, numpy and PIL are used.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import colorsci as cs  # noqa: E402

FFMPEG = '/opt/homebrew/bin/ffmpeg'
FPS = 24000 / 1001
DISPLAY_W = 640                      # width of the display-referred analysis pictures (pictures for viewing pass their own)
SCOPE_ASPECT = 3840 / 1608           # render.py canvas when a sequence contains anamorphic clips
WIDE_ASPECT = 3840 / 2160
LUMA = np.array([0.2126, 0.7152, 0.0722])

# ---------------------------------------------------------------------------------------------------------------------
# thresholds: (matches below, jarring at or above); "visible" in between. Justification in SHOTMATCH.md.

THRESHOLDS = {
    # attribute            unit                         match  jarring  movable by the grade
    'key':               ('dL* of the median',           2.0,   5.0),
    'black':             ('d percent Y\' at p1',         1.5,   4.0),
    'white':             ('dL* at p99',                  3.0,   8.0),
    'contrast':          ('dL* of the p10-p90 range',    3.0,   8.0),
    'local_contrast':    ('|ln ratio| of local contrast', 0.15,  0.4),
    'balance_shadows':   ('dE ab (a*, b*)',              3.0,   8.0),
    'balance_mids':      ('dE ab (a*, b*)',              2.0,   5.0),
    'balance_highlights': ('dE ab (a*, b*)',             2.0,   5.0),
    'saturation':        ('|ln ratio| of mean C*ab',     0.10,  0.25),
    'foliage':           ('dE ab (a*, b*) of the class', 3.0,   7.0),
    'sky':               ('dE ab (a*, b*) of the class', 3.0,   7.0),
    'skin':              ('dE ab (a*, b*) of the class', 2.5,   6.0),
}
# attributes a cut verdict is built from (local contrast and memory colours depend strongly on content: advisory)
CUT_ATTRS = ('key', 'black', 'white', 'contrast', 'balance_shadows', 'balance_mids', 'balance_highlights', 'saturation', 'skin')
ADVISORY = ('local_contrast', 'foliage', 'sky')
MOVABLE = ('key', 'black', 'contrast', 'balance_mids', 'balance_shadows', 'saturation')

# tonal zones on CIELAB L* (display), near-neutral gate
ZONES = {'shadows': (8.0, 35.0), 'mids': (35.0, 70.0), 'highlights': (70.0, 95.0)}
NEUTRAL_QUANTILE = 0.2               # the least chromatic 20 % of a zone ...
NEUTRAL_C_MAX = 15.0                 # cluster centres further than this from neutral are colours, not casts
NEUTRAL_RADIUS = 5.0                 # radius (a*b* units) of the near-neutral cluster around its centre
NEUTRAL_DRIFT = 4.0                  # the cluster centre may move at most this far from its seed
MIN_ZONE_SUPPORT = 0.005             # fraction of all pixels a zone's near-neutral set must reach

# memory-colour classes on OkLCh of the linear display colour (L 0..1, C, h degrees). Sky also needs to be in the top 60 %.
CLASSES = {
    'foliage': {'h': (100.0, 160.0), 'C': (0.035, 0.40), 'L': (0.25, 0.85), 'min_support': 0.01},
    'sky':     {'h': (215.0, 265.0), 'C': (0.025, 0.40), 'L': (0.55, 0.98), 'min_support': 0.01, 'top': 0.6},
    'skin':    {'h': (20.0, 95.0),   'C': (0.02, 0.20),  'L': (0.30, 0.92), 'min_pixels': 150},
}
CLASS_COLOURS = {'foliage': (0.1, 0.9, 0.1), 'sky': (0.2, 0.5, 1.0), 'skin': (1.0, 0.55, 0.1), 'neutral': (1.0, 0.0, 1.0)}

_JSON_CACHE = {}


def _json(path):
    if path not in _JSON_CACHE:
        _JSON_CACHE[path] = json.load(open(path))
    return _JSON_CACHE[path]


# ---------------------------------------------------------------------------------------------------------------------
# frames and geometry


class Footage:
    """Access to the analysis cache, the camera originals, the squeeze table and (optionally) Apple Vision face boxes."""

    def __init__(self, cache, squeeze=None, vision=None):
        self.cache = cache
        self.clips = {r['clip']: r for r in _json(os.path.join(cache, 'clips.json'))}
        self.squeeze = _json(squeeze) if squeeze else {}
        self.faces = {}
        if vision and os.path.exists(vision):
            for line in open(vision):
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                boxes = [f['box'] for f in d.get('faces', []) if f.get('conf', 1.0) >= 0.4]
                if boxes:
                    self.faces[(d['clip'], d['file'])] = boxes

    def sq(self, clip):
        return float(self.squeeze.get(clip, 1.0))

    def cached_index(self, clip, t):
        """File number (from 1) of the cached frame that shows the moment nearest t (logframes.py: the library's exact
        times, or the same rule for a cache made before them), never round(t) + 1 (one step early)."""
        import logframes
        n = self.clips[clip].get('n_cached_frames') or len(os.listdir(self.clips[clip]['frames_log_dir']))
        return logframes.pick(self.clips[clip], n, t)[0] + 1

    def cached_time(self, clip, idx):
        """The moment (s) cached file IDX (from 1) shows."""
        import logframes
        n = self.clips[clip].get('n_cached_frames') or len(os.listdir(self.clips[clip]['frames_log_dir']))
        ts = logframes.times(self.clips[clip], n)
        return ts[min(max(idx - 1, 0), len(ts) - 1)] if ts else float(idx - 1)

    def log_frame(self, clip, t, exact=False):
        """Camera code values (H x W x 3, 0..1) at time t of the clip, 960 x 540 as stored (squeezed), plus the face
        boxes (normalised, top-left origin, stored-frame coordinates) when known."""
        if not exact:
            idx = self.cached_index(clip, t)
            name = '%05d.jpg' % idx
            img = np.asarray(Image.open(os.path.join(self.clips[clip]['frames_log_dir'], name)).convert('RGB'), dtype=np.float64) / 255.0
            return img, self.faces.get((clip, name), [])
        rec = self.clips[clip]
        t = min(max(t, 0.0), rec['duration_s'] - 1.0 / FPS)
        cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-threads', '4', '-ss', '%.4f' % t, '-noautorotate', '-i', rec['source_path'], '-frames:v', '1',
               '-vf', 'scale=960:540:flags=area+accurate_rnd+full_chroma_int+full_chroma_inp:in_color_matrix=bt709:in_range=pc:out_range=pc,format=rgb48le',
               '-f', 'rawvideo', '-']
        r = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL)
        if r.returncode != 0 or len(r.stdout) < 960 * 540 * 6:
            raise RuntimeError('ffmpeg could not read %s at %.3f s: %s' % (clip, t, r.stderr.decode()[-500:]))
        img = np.frombuffer(r.stdout[:960 * 540 * 6], dtype='<u2').reshape(540, 960, 3).astype(np.float64) / 65535.0
        # face boxes from the nearest cached frame if it is within half a second
        idx = self.cached_index(clip, t)
        boxes = self.faces.get((clip, '%05d.jpg' % idx), []) if abs(self.cached_time(clip, idx) - t) <= 0.5 else []
        return img, boxes


def crop_box(w, h, sq, canvas_aspect):
    """render.py's crop (x, y, cw, ch) in stored pixels for a clip with squeeze `sq` on a canvas of `canvas_aspect`."""
    true_aspect = w * sq / h
    if true_aspect > canvas_aspect + 1e-6:
        cw = int(round(h * canvas_aspect / sq / 2)) * 2
        return (w - cw) // 2, 0, cw, h
    if true_aspect < canvas_aspect - 1e-6:
        ch = int(round(w * sq / canvas_aspect / 2)) * 2
        return 0, (h - ch) // 2, w, ch
    return 0, 0, w, h


def _resize(img, size):
    return np.stack([np.asarray(Image.fromarray(img[..., c].astype(np.float32), 'F').resize(size, Image.BILINEAR)) for c in range(img.shape[2])], -1).astype(np.float64)


def to_display_geometry(img, sq, canvas_aspect, boxes=(), out_w=DISPLAY_W):
    """De-squeeze and crop a stored frame like the renderer; map face boxes into the displayed frame."""
    h, w = img.shape[:2]
    x, y, cw, ch = crop_box(w, h, sq, canvas_aspect)
    out_h = int(round(out_w / canvas_aspect))
    out = _resize(img[y:y + ch, x:x + cw], (out_w, out_h))
    mapped = []
    for bx, by, bw, bh in boxes:
        nx, ny = (bx * w - x) / cw, (by * h - y) / ch
        nw, nh = bw * w / cw, bh * h / ch
        if nx + nw > 0 and ny + nh > 0 and nx < 1 and ny < 1:
            mapped.append([nx, ny, nw, nh])
    return out, mapped


# ---------------------------------------------------------------------------------------------------------------------
# grading


def _grade_key(grade):
    return json.dumps({k: grade[k] for k in sorted(grade) if k in cs.DEFAULT_GRADE}, sort_keys=True, default=float)


def apply_grade(code, grade):
    """Camera code values -> display code values through the grade engine (exact; the renderer's 65-point tetrahedral
    LUT differs from it by at most about 0.015 stop, measured on a grey ramp)."""
    return np.clip(cs.grade_transform(code, clean_grade(grade)), 0.0, 1.0)


def load_grades(path):
    return cs.load_grades(path)


# grey axis of a fixed reference rendering (v2 engine, standard tone scale without highlight remap): display code of a
# grey <-> scene-linear stops relative to 0.18. Used for the 'stops' figures of a signature, which are comparable
# between shots whatever their grades; moves are solved through the actual grade instead (see suggest_moves).
REFERENCE_GRADE = {'version': 2, 'scene_white': None}
_GREY_X = np.geomspace(1e-6, 200.0, 3000)
_GREY_CODE = np.maximum.accumulate(cs.grade_transform(cs.linear_to_slog3(np.repeat(_GREY_X[:, None], 3, 1)), REFERENCE_GRADE) @ LUMA)
_L_AXIS = np.linspace(0.0, 1.0, 4097)
_L_OF = cs.rec709_code_to_lab(np.repeat(_L_AXIS[:, None], 3, 1))[:, 0]


def code_to_stops(code):
    """Display luma of a grey -> scene-linear stops relative to 0.18 (inverse of the reference rendering)."""
    c = np.clip(np.asarray(code, dtype=np.float64), _GREY_CODE[0], _GREY_CODE[-1])
    return np.interp(c, _GREY_CODE + np.arange(len(_GREY_CODE)) * 1e-12, np.log2(_GREY_X / 0.18))


def code_to_L(code):
    return np.interp(np.asarray(code, dtype=np.float64), _L_AXIS, _L_OF)


def code_from_L(L):
    return np.interp(np.asarray(L, dtype=np.float64), _L_OF, _L_AXIS)


# ---------------------------------------------------------------------------------------------------------------------
# colour measures

_M_709_TO_LMS = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
                          [0.0883024619, 0.2817188376, 0.6299787005]])
_M_LMS_TO_OKLAB = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
                            [0.0259040371, 0.7827717662, -0.8086757660]])


def oklch(code):
    lab = np.cbrt(cs.bt1886_decode(code) @ _M_709_TO_LMS.T) @ _M_LMS_TO_OKLAB.T
    return lab[..., 0], np.hypot(lab[..., 1], lab[..., 2]), np.degrees(np.arctan2(lab[..., 2], lab[..., 1])) % 360.0


def cbcr(code):
    y = code @ LUMA
    return (code[..., 2] - y) / 1.8556, (code[..., 0] - y) / 1.5748


def _circ_median_deg(h):
    m = math.degrees(math.atan2(np.mean(np.sin(np.radians(h))), np.mean(np.cos(np.radians(h)))))
    d = (h - m + 180.0) % 360.0 - 180.0
    return (m + float(np.median(d))) % 360.0


def _box_blur(y, r):
    def blur1(a, axis):
        c = np.cumsum(np.pad(a, [(r + 1, r) if i == axis else (0, 0) for i in range(2)], mode='edge'), axis=axis)
        n = a.shape[axis]
        hi = np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=axis)
        lo = np.take(c, np.arange(0, n), axis=axis)
        return (hi - lo) / (2 * r + 1)
    return blur1(blur1(y, 0), 1)


def neutral_cluster(lab, zone, exclude=None):
    """Near-neutral pixels of a zone. Seed: the median (a*, b*) of the zone's least chromatic pixels (memory-colour
    pixels excluded); then a few median-shift steps within NEUTRAL_RADIUS, the centre never moving more than
    NEUTRAL_DRIFT from the seed. Compared with a fixed chroma gate around the origin this keeps selecting the same
    surfaces when the whole picture has a moderate cast, so that the cast is measured rather than hidden by the
    selection; the drift limit stops it from walking onto a large coloured surface (grass, sky)."""
    ab = lab[..., 1:3]
    Cab = np.hypot(ab[..., 0], ab[..., 1])
    if exclude is not None:
        zone = zone & ~exclude
    if zone.sum() < 10:
        return zone
    seed = zone & (Cab <= max(3.0, float(np.quantile(Cab[zone], NEUTRAL_QUANTILE))))
    c0 = c = np.median(ab[seed], axis=0)
    sel = seed
    for _ in range(5):
        sel = zone & (np.hypot(ab[..., 0] - c[0], ab[..., 1] - c[1]) <= NEUTRAL_RADIUS)
        if sel.sum() < 10:
            return seed
        c2 = np.median(ab[sel], axis=0)
        d = c2 - c0
        if np.hypot(*d) > NEUTRAL_DRIFT:
            c2 = c0 + d * NEUTRAL_DRIFT / np.hypot(*d)
        if np.hypot(*(c2 - c)) < 0.05:
            break
        c = c2
    return sel & (Cab <= NEUTRAL_C_MAX + NEUTRAL_RADIUS)


NEUTRAL_EXCLUDE = (((90.0, 175.0), 0.015), ((200.0, 275.0), 0.02))   # (OkLCh hue range, minimum chroma): foliage, sky


def memory_exclusion(L, C, hue):
    """Pixels that are never taken as neutral references: anything in the foliage hue range from a low chroma up (dark,
    dull vegetation otherwise passes for a warm-green 'neutral') and anything in the sky hue range (sky is a light
    source, and blue skylight on surfaces is what a colourist would not neutralise either)."""
    m = np.zeros(L.shape, bool)
    for (lo, hi), cmin in NEUTRAL_EXCLUDE:
        m |= (hue >= lo) & (hue <= hi) & (C >= cmin)
    return m


BALANCE_KEYS = ('neutral', 'temp', 'tint', 'balance')


def selection_grade(grade):
    """The grade with its white-balance controls (neutral, temp, tint, three-way balance) reset. The near-neutral pixel
    set is chosen on the shot rendered through this grade and then measured on the shot as graded, so that a cast the
    grade introduces (or that a move removes) cannot change WHICH pixels are measured: the selection is invariant to
    the parameters that the balance moves change (round-2 fix; before, a cool cast pushed light-blue greys into the
    sky exclusion and the measurement jumped to other surfaces, giving wrong-sign moves on foliage-heavy frames)."""
    g = json.loads(json.dumps(grade))
    for k in BALANCE_KEYS:
        if k in g:
            g[k] = json.loads(json.dumps(cs.DEFAULT_GRADE[k]))
    return g


def neutral_mask(sel_disp):
    """Near-neutral pixels (H x W bool) chosen on a selection picture (the shot through selection_grade)."""
    h, w = sel_disp.shape[:2]
    L, C, hue = oklch(sel_disp)
    lab = cs.rec709_code_to_lab(sel_disp)
    neu = np.zeros((h, w), bool)
    excl = memory_exclusion(L, C, hue)
    for lo, hi in ZONES.values():
        z = (lab[..., 0] >= lo) & (lab[..., 0] < hi)
        if z.sum() > 20:
            neu |= neutral_cluster(lab, z, excl)
    return neu


def class_masks(disp, boxes=(), select=None, neutral=True):
    """Boolean masks (H x W) of the memory-colour classes and of the near-neutral pixels used for zone balance
    (chosen on `select`, the balance-free rendering, when given; on `disp` otherwise)."""
    h, w = disp.shape[:2]
    L, C, hue = oklch(disp)
    yy = np.repeat((np.arange(h) / h)[:, None], w, 1)
    masks = {}
    for name, g in CLASSES.items():
        lo, hi = g['h']
        m = (hue >= lo) & (hue <= hi) & (C >= g['C'][0]) & (C <= g['C'][1]) & (L >= g['L'][0]) & (L <= g['L'][1])
        if 'top' in g:
            m &= yy < g['top']
        if name == 'skin':
            inside = np.zeros((h, w), bool)
            for bx, by, bw, bh in boxes:   # central 60 % of each face box (keeps hair and background out)
                x0, x1 = int((bx + 0.2 * bw) * w), int(math.ceil((bx + 0.8 * bw) * w))
                y0, y1 = int((by + 0.2 * bh) * h), int(math.ceil((by + 0.8 * bh) * h))
                inside[max(y0, 0):max(y1, 0), max(x0, 0):max(x1, 0)] = True
            m &= inside
        masks[name] = m
    if neutral:      # signature() needs only the skin mask: skip the (costly) neutral clustering there
        masks['neutral'] = neutral_mask(disp if select is None else select)
    return masks


def mask_picture(disp, masks):
    """The graded picture dimmed to grey with the class masks painted over it (for viewing what was measured)."""
    y = (disp @ LUMA)[..., None]
    out = 0.35 * np.repeat(y, 3, -1) + 0.1
    for name in ('neutral', 'foliage', 'sky', 'skin'):
        m = masks.get(name)
        if m is not None:
            out[m] = 0.35 * out[m] + 0.65 * np.array(CLASS_COLOURS[name])
    return out


# ---------------------------------------------------------------------------------------------------------------------
# signature


def signature(pictures, boxes_per_picture=None, scene=None, select=None):
    """Statistics of one shot from one or more display-referred pictures (pooled). `scene` (optional) carries
    scene-referred facts computed by :func:`scene_facts`. `select` (optional, recommended): the same pictures through
    selection_grade(grade); the near-neutral pixels are then chosen on them (zones by their L*, exclusions by their
    hue) and measured on `pictures`. Without it the selection is made on the graded pictures themselves, which
    under-measures casts and can fail on frames full of foliage or sky."""
    boxes_per_picture = boxes_per_picture or [[] for _ in pictures]
    sel_label = 'as graded' if select is None else 'balance-free'
    select = select if select is not None else pictures
    px, local, ycoords, skin_px, spx = [], [], [], [], []
    for disp, boxes, sd in zip(pictures, boxes_per_picture, select):
        spx.append(sd.reshape(-1, 3))
        y = disp @ LUMA
        r = max(2, disp.shape[1] // 120)
        local.append(float(np.mean(np.abs(y - _box_blur(y, r)))) * 100.0)
        m = class_masks(disp, boxes, neutral=False)
        if m['skin'].any():
            skin_px.append(disp[m['skin']])
        px.append(disp.reshape(-1, 3))
        ycoords.append(np.repeat(np.arange(disp.shape[0]) / disp.shape[0], disp.shape[1]))
    px, ycoords = np.concatenate(px), np.concatenate(ycoords)
    y = px @ LUMA
    lab = cs.rec709_code_to_lab(px)
    Cab = np.hypot(lab[:, 1], lab[:, 2])
    cb, cr = cbcr(px)
    q = lambda p: float(np.quantile(y, p))
    luma = {k: round(q(p) * 100.0, 2) for k, p in (('p0_5', 0.005), ('p1', 0.01), ('p10', 0.10), ('p35', 0.35), ('p50', 0.50),
                                                   ('p90', 0.90), ('p99', 0.99), ('p99_9', 0.999))}
    luma['mean'] = round(float(y.mean()) * 100.0, 2)
    Ls = {k: round(float(code_to_L(luma[k] / 100.0)), 2) for k in ('p1', 'p10', 'p50', 'p90', 'p99')}
    stops = {k: round(float(code_to_stops(luma[k] / 100.0)), 3) for k in ('p1', 'p10', 'p35', 'p50', 'p90', 'p99')}
    sig = {
        'n_pictures': len(pictures), 'n_pixels': int(len(y)),
        'luma_pct': luma, 'L': Ls, 'stops': stops,
        'contrast': {'range_10_90_pct': round(luma['p90'] - luma['p10'], 2), 'range_10_90_L': round(Ls['p90'] - Ls['p10'], 2),
                     'range_10_90_stops': round(stops['p90'] - stops['p10'], 3), 'local_pct': round(float(np.mean(local)), 3)},
        'saturation': {'mean_c': round(float(Cab[(lab[:, 0] > 5) & (lab[:, 0] < 97)].mean()), 2), 'p95_c': round(float(np.quantile(Cab, 0.95)), 2),
                       'mean_cbcr': round(float(np.hypot(cb, cr).mean()), 4)},
        'neutral': {}, 'memory': {},
    }
    L, C, hue = oklch(px)
    spx = np.concatenate(spx)
    if spx is px or np.array_equal(spx, px):
        slab, excl = lab, memory_exclusion(L, C, hue)
    else:
        slab = cs.rec709_code_to_lab(spx)
        excl = memory_exclusion(*oklch(spx))
    for zone, (lo, hi) in ZONES.items():
        z = (slab[:, 0] >= lo) & (slab[:, 0] < hi)
        if z.sum() < MIN_ZONE_SUPPORT * len(y):
            sig['neutral'][zone] = None
            continue
        sel = neutral_cluster(slab, z, excl)
        if sel.sum() < MIN_ZONE_SUPPORT * len(y):
            sig['neutral'][zone] = None
            continue
        sig['neutral'][zone] = {'a': round(float(np.median(lab[sel, 1])), 2), 'b': round(float(np.median(lab[sel, 2])), 2),
                                'cb': round(float(np.median(cb[sel])), 4), 'cr': round(float(np.median(cr[sel])), 4),
                                'L': round(float(np.median(lab[sel, 0])), 1), 'support': round(float(sel.mean()), 4),
                                'selection': sel_label}
    for name, g in CLASSES.items():
        if name == 'skin':
            if not skin_px:
                continue
            sp = np.concatenate(skin_px)
            if len(sp) < g['min_pixels']:
                continue
            sl, sc, sh = oklch(sp)
            slab = cs.rec709_code_to_lab(sp)
            sel_lab, n, frac = slab, len(sp), len(sp) / len(y)
            Lm, Cm, hm = sl, sc, sh
        else:
            lo, hi = g['h']
            m = (hue >= lo) & (hue <= hi) & (C >= g['C'][0]) & (C <= g['C'][1]) & (L >= g['L'][0]) & (L <= g['L'][1])
            if 'top' in g:
                m &= ycoords < g['top']
            if m.mean() < g['min_support']:
                continue
            sel_lab, n, frac = lab[m], int(m.sum()), float(m.mean())
            Lm, Cm, hm = L[m], C[m], hue[m]
        sig['memory'][name] = {'ok_L': round(float(np.median(Lm)), 4), 'ok_C': round(float(np.median(Cm)), 4), 'ok_h': round(_circ_median_deg(hm), 1),
                               'L': round(float(np.median(sel_lab[:, 0])), 2), 'a': round(float(np.median(sel_lab[:, 1])), 2),
                               'b': round(float(np.median(sel_lab[:, 2])), 2), 'pixels': int(n), 'support': round(float(frac), 4)}
    if scene:
        sig['scene_facts'] = scene
    return sig


def camera_ev100(rec):
    s = rec.get('camera_settings_at_start', {})
    iso, t, n = s.get('iso'), s.get('shutter_s'), s.get('f_number')
    if not iso or not t:
        return None, None
    rel = math.log2(1.0 / t) - math.log2(iso / 100.0)       # EV100 without the aperture term
    return (round(rel + math.log2(n * n), 3) if n else None), round(rel, 3)


def scene_facts(rec, grade, codes):
    """Scene-referred facts of a shot: the camera's exposure value from the metadata, the exposure the grade applies, and
    the median scene-linear luminance (as recorded after the grade's black / flare offsets, and after layer B)."""
    g = clean_grade(grade)
    sub = np.concatenate([c[::2, ::2].reshape(-1, 3) for c in codes])
    st = cs.grade_stages(sub, g)
    pg = cs.prepare_grade(g)
    work = cs.camera_to_working(sub, pg['gamut'], pg['black'], pg['flare'])
    rec_key = float(np.median(np.maximum(work @ cs.LUMA_WORK, 1e-6)))
    gr_key = float(np.median(np.maximum(st['scene'] @ cs.LUMA_WORK, 1e-6)))
    ev, ev_rel = camera_ev100(rec) if rec else (None, None)
    out = {'ev100': ev, 'ev100_without_aperture': ev_rel, 'exposure_applied': pg['exposure'],
           'key_recorded_stops': round(math.log2(rec_key / 0.18), 3), 'key_graded_stops': round(math.log2(gr_key / 0.18), 3)}
    # relative scene luminance: what the camera saw (log2 of median luminance) corrected for its own exposure settings
    if ev is not None:
        out['scene_log2_luminance_rel'] = round(out['key_recorded_stops'] + ev, 3)
    if rec:
        s = rec.get('camera_settings_at_start', {})
        out.update({'iso': s.get('iso'), 'shutter': s.get('shutter'), 'f_number': s.get('f_number'), 'awb_mode': s.get('awb_mode')})
    return out


# ---------------------------------------------------------------------------------------------------------------------
# shot measurement from clip / times / grade


def canvas_for(clips, footage):
    return SCOPE_ASPECT if any(footage.sq(c) > 1.01 for c in clips) else WIDE_ASPECT


def segment_times(in_s, out_s, n=5):
    """Sample times inside a segment: cached frames whose time lies inside [in, out), at most n evenly spread."""
    ts = [float(k) for k in range(int(math.ceil(in_s)), int(math.ceil(out_s))) if in_s <= k < out_s]
    if not ts:
        # no cached frame inside the segment: the cached frame nearest the midpoint that is not after out_s (it may lie
        # up to 1 s before in_s; analyse_sequence flags it); use exact decoding for such segments when it matters
        return [float(max(math.floor((in_s + out_s) / 2.0), 0))]
    if len(ts) > n:
        ts = [ts[int(round(i * (len(ts) - 1) / (n - 1)))] for i in range(n)]
    return ts


def shot_pictures(footage, clip, times, grade, canvas, exact=False, out_w=DISPLAY_W):
    codes, pics, boxes = [], [], []
    for t in times:
        img, bx = footage.log_frame(clip, t, exact)
        code, mb = to_display_geometry(img, footage.sq(clip), canvas, bx, out_w)
        codes.append(code)
        pics.append(apply_grade(code, grade))
        boxes.append(mb)
    return codes, pics, boxes


def selection_pictures(codes, grade, pics=None):
    """The pictures through selection_grade(grade) (the graded pictures themselves when the grade has no balance)."""
    sg = selection_grade(grade)
    if pics is not None and _grade_key(sg) == _grade_key(grade):
        return pics
    return [apply_grade(c, sg) for c in codes]


def signature_of(codes, grade, boxes=None, scene=None):
    """Signature of camera code pictures through a grade, with the balance-invariant neutral selection (the
    recommended entry point for agents that hold code values)."""
    pics = [apply_grade(c, grade) for c in codes]
    return signature(pics, boxes, scene, selection_pictures(codes, grade, pics))


def measure_shot(footage, clip, times, grade, canvas, exact=False):
    codes, pics, boxes = shot_pictures(footage, clip, times, grade, canvas, exact)
    sig = signature(pics, boxes, scene_facts(footage.clips.get(clip), grade, codes), selection_pictures(codes, grade, pics))
    sampled = list(times) if exact else [float(footage.cached_index(clip, t) - 1) for t in times]
    sig.update({'clip': clip, 'times': list(times), 'times_sampled': sampled, 'exact': exact})
    return sig, codes, pics, boxes


# ---------------------------------------------------------------------------------------------------------------------
# comparison


def _ab_dist(p, q):
    return math.hypot(p['a'] - q['a'], p['b'] - q['b'])


def attribute_differences(A, B):
    """{attr: (difference B - A, signed where meaningful; magnitude used for the verdict, detail)}"""
    d = {}
    d['key'] = (B['L']['p50'] - A['L']['p50'], 'B median %.1f %% (L* %.1f) vs A %.1f %% (L* %.1f); %+.2f stop scene-equivalent'
                % (B['luma_pct']['p50'], B['L']['p50'], A['luma_pct']['p50'], A['L']['p50'], B['stops']['p50'] - A['stops']['p50']))
    d['black'] = (B['luma_pct']['p1'] - A['luma_pct']['p1'], 'B p1 %.1f %% vs A %.1f %%' % (B['luma_pct']['p1'], A['luma_pct']['p1']))
    d['white'] = (B['L']['p99'] - A['L']['p99'], 'B p99 %.1f %% vs A %.1f %%' % (B['luma_pct']['p99'], A['luma_pct']['p99']))
    d['contrast'] = (B['contrast']['range_10_90_L'] - A['contrast']['range_10_90_L'], 'B p10-p90 %.1f L* (%.2f stops) vs A %.1f L* (%.2f stops)'
                     % (B['contrast']['range_10_90_L'], B['contrast']['range_10_90_stops'], A['contrast']['range_10_90_L'], A['contrast']['range_10_90_stops']))
    d['local_contrast'] = (math.log(max(B['contrast']['local_pct'], 1e-3) / max(A['contrast']['local_pct'], 1e-3)),
                           'B %.2f vs A %.2f' % (B['contrast']['local_pct'], A['contrast']['local_pct']))
    for z in ZONES:
        a, b = A['neutral'].get(z), B['neutral'].get(z)
        if a and b:
            note = balance_reliability(a, b)
            d['balance_' + z] = (_ab_dist(a, b), 'B a*%+.1f b*%+.1f vs A a*%+.1f b*%+.1f (da %+.1f, db %+.1f)%s'
                                 % (b['a'], b['b'], a['a'], a['b'], b['a'] - a['a'], b['b'] - a['b'], ('; UNRELIABLE: ' + note) if note else ''))
    d['saturation'] = (math.log(max(B['saturation']['mean_c'], 1e-3) / max(A['saturation']['mean_c'], 1e-3)),
                       'B mean C* %.1f vs A %.1f (x%.2f)' % (B['saturation']['mean_c'], A['saturation']['mean_c'], B['saturation']['mean_c'] / max(A['saturation']['mean_c'], 1e-3)))
    for k in ('foliage', 'sky', 'skin'):
        a, b = A['memory'].get(k), B['memory'].get(k)
        if a and b:
            dh = (b['ok_h'] - a['ok_h'] + 180) % 360 - 180
            d[k] = (_ab_dist(a, b), 'B L*%.0f a*%+.1f b*%+.1f vs A L*%.0f a*%+.1f b*%+.1f; hue %+.1f deg, chroma x%.2f'
                    % (b['L'], b['a'], b['b'], a['L'], a['a'], a['b'], dh, b['ok_C'] / max(a['ok_C'], 1e-4)))
    return d


BALANCE_L_JUMP = 10.0      # L* difference of the two near-neutral sets beyond which they are probably different surfaces
BALANCE_SUPPORT_RATIO = 3.0


def balance_reliability(a, b):
    """'' when two zone neutral measurements are comparable; otherwise why not (the sets probably lie on different
    surfaces, so a 'matches' there proves nothing)."""
    why = []
    if abs(a['L'] - b['L']) > BALANCE_L_JUMP:
        why.append('near-neutral sets at L* %.0f vs %.0f' % (a['L'], b['L']))
    r = max(a['support'], 1e-6) / max(b['support'], 1e-6)
    if r > BALANCE_SUPPORT_RATIO or r < 1.0 / BALANCE_SUPPORT_RATIO:
        why.append('support %.1f %% vs %.1f %%' % (100 * a['support'], 100 * b['support']))
    return ', '.join(why)


def _verdict(attr, diff):
    return verdict(attr, diff)


def verdict(attr, diff):
    _, lo, hi = THRESHOLDS[attr]
    m = abs(diff)
    return 'matches' if m < lo else ('visible' if m < hi else 'jarring')


def clean_grade(grade):
    """The engine's keys of a grade (metadata dropped; 'version' kept when present, so v1 dicts stay v1)."""
    return {k: v for k, v in grade.items() if k in cs.DEFAULT_GRADE}


def _copy(grade):
    return json.loads(json.dumps(clean_grade(grade)))


def _get(grade, key):
    return grade.get(key, cs.DEFAULT_GRADE[key])


def _render(grade, lin):
    """Display code of camera-linear patches (n x 3, or one patch) through the grade (exact engine, not the LUT)."""
    lin = np.atleast_2d(np.asarray(lin, dtype=np.float64))
    return cs.grade_transform(cs.linear_to_slog3(np.maximum(lin, 0.0)), clean_grade(grade))


def _grey_Y(grade, g):
    return float((_render(grade, np.full(3, g)) @ LUMA)[0])


def _grey_for_Y(grade, target):
    """Camera-linear grey level that the grade renders at display luma `target` (bisection in log2)."""
    lo, hi = -14.0, 8.0
    for _ in range(45):
        mid = (lo + hi) / 2
        if _grey_Y(grade, 0.18 * 2 ** mid) < target:
            lo = mid
        else:
            hi = mid
    return 0.18 * 2 ** ((lo + hi) / 2)


def _solve_scalar(f, target, lo, hi, n=40):
    """x in [lo, hi] with f(x) = target for a monotonic f (either direction); clamps at the ends."""
    flo, fhi = f(lo), f(hi)
    inc = fhi > flo
    if (target <= min(flo, fhi)) or (target >= max(flo, fhi)):
        return lo if (target <= flo) == inc else hi
    for _ in range(n):
        mid = (lo + hi) / 2
        if (f(mid) < target) == inc:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _patch_ab(grade, lin):
    return cs.rec709_code_to_lab(_render(grade, lin))[0, 1:]


def _jacobian(grade, lin, setters, eps):
    """d(a*, b*)/d(parameter) of a neutral camera patch for each setter(grade, delta) -> grade."""
    base = _patch_ab(grade, lin)
    cols = []
    for st in setters:
        try:
            cols.append((_patch_ab(st(grade, eps), lin) - base) / eps)
        except cs.GradeError:          # at the upper end of a parameter's range: step the other way
            cols.append((_patch_ab(st(grade, -eps), lin) - base) / -eps)
    return np.array(cols).T


def _set_neutral(i):
    def st(g, d):
        g = _copy(g)
        v = list(_get(g, 'neutral'))
        v[i] += d
        g['neutral'] = v
        return g
    return st


def _set_balance(zone, i):
    def st(g, d):
        g = _copy(g)
        bal = json.loads(json.dumps(_get(g, 'balance')))
        bal[zone][i] += d
        g['balance'] = bal
        return g
    return st


def _ab_words(d, unit):
    w = []
    if abs(d[1]) >= 0.3:
        w.append('%.1f %s %s' % (abs(d[1]), unit, 'warmer / towards yellow' if d[1] > 0 else 'cooler / towards blue'))
    if abs(d[0]) >= 0.3:
        w.append('%.1f %s %s' % (abs(d[0]), unit, 'towards magenta' if d[0] > 0 else 'towards green'))
    return ', '.join(w) or 'slightly'


SAT_BASIS_C = 1.8          # a memory class is a saturation reference only if its median chroma is this many times its gate
SAT_BASIS_SUPPORT = 0.03   # ... and it covers at least this fraction of both frames (skin: the class's own pixel minimum)


def suggest_moves(A, B, gradeB, diffs=None, tight=False):
    """First-order grade moves (grade-engine parameters) that bring shot B towards shot A, ranked by how visible the
    difference they address is. Levels are solved through B's own grade on a grey patch (exact engine, so the tone
    scale and highlight remap are accounted for); balance moves use the local Jacobian of a neutral patch's a*b*.
    Each move: {attr, param, delta | factor | value, text, verdict, severity, advisory}."""
    g = _copy(gradeB)
    diffs = diffs if diffs is not None else attribute_differences(A, B)
    moves = []

    def verdict(attr, diff):    # with tight=True also move on differences below the "matches" threshold (refinement)
        if tight:
            return 'matches' if abs(diff) < 0.2 * THRESHOLDS[attr][1] else 'visible'
        return _verdict(attr, diff)

    # exposure: the camera-linear grey that renders at B's median must render at A's median
    d_exp = 0.0
    if 'key' in diffs and verdict('key', diffs['key'][0]) != 'matches':
        p50 = _grey_for_Y(g, B['luma_pct']['p50'] / 100.0)

        def f(d):
            g2 = dict(g, exposure=_get(g, 'exposure') + d)
            return _grey_Y(g2, p50)
        d_exp = _solve_scalar(f, A['luma_pct']['p50'] / 100.0, -3.0, 3.0)
        moves.append({'attr': 'key', 'param': 'exposure', 'delta': round(d_exp, 3), 'text': 'exposure %+.2f stop' % d_exp})
    g_e = dict(g, exposure=_get(g, 'exposure') + d_exp)
    if verdict('contrast', diffs['contrast'][0]) != 'matches':
        # spread p10..p90 in stops of camera-linear grey, both measured through B's grade
        sA = math.log2(_grey_for_Y(g, A['luma_pct']['p90'] / 100.0) / max(_grey_for_Y(g, A['luma_pct']['p10'] / 100.0), 1e-9))
        sB = math.log2(_grey_for_Y(g, B['luma_pct']['p90'] / 100.0) / max(_grey_for_Y(g, B['luma_pct']['p10'] / 100.0), 1e-9))
        if sA > 0.2 and sB > 0.2 and abs(sA / sB - 1.0) > 0.02:
            fct = float(np.clip(sA / sB, 0.6, 1.6))
            c0 = _get(g, 'contrast')
            moves.append({'attr': 'contrast', 'param': 'contrast', 'factor': round(fct, 3), 'value': round(c0 * fct, 3),
                          'text': 'contrast x%.2f (%.2f -> %.2f)' % (fct, c0, c0 * fct)})
    if verdict('black', diffs['black'][0]) != 'matches':
        # the camera-linear grey at B's p1 must render at A's p1 after the exposure move; solved on 'flare' (v2,
        # luminance-based, keeps hue) when lowering, on the neutral black offset otherwise
        p1 = _grey_for_Y(g, B['luma_pct']['p1'] / 100.0)
        target = A['luma_pct']['p1'] / 100.0
        lower = B['luma_pct']['p1'] > A['luma_pct']['p1']
        v2 = int(_get(g, 'version') or 1) >= 2 and 'version' in g
        if lower and v2:
            f0 = _get(g, 'flare')
            fl = _solve_scalar(lambda x: _grey_Y(dict(g_e, flare=x), p1), target, f0, 0.1)
            if abs(fl - f0) < 1e-4:
                moves.append({'attr': 'black', 'param': None, 'advisory': True,
                              'text': 'black level differs (p1 %.1f %% vs A %.1f %%) but no flare change is needed once the other moves are applied: re-measure'
                              % (B['luma_pct']['p1'], A['luma_pct']['p1'])})
            else:
                moves.append({'attr': 'black', 'param': 'flare', 'delta': round(fl - f0, 5), 'at_limit': fl >= 0.1 - 1e-4,
                          'text': 'flare %+.4f (lowers the floor: p1 %.1f %% -> ~%.1f %%)' % (fl - f0, B['luma_pct']['p1'], A['luma_pct']['p1'])})
        else:
            b0 = list(_get(g, 'black'))
            blo, bhi = max(-0.03, -0.05 - min(b0)), min(0.08, 0.2 - max(b0))
            db = _solve_scalar(lambda x: _grey_Y(dict(g_e, black=[v + x for v in b0]), p1), target, blo, bhi)
            if abs(db) < 1e-4 and blo + 1e-4 < db < bhi - 1e-4:
                moves.append({'attr': 'black', 'param': None, 'advisory': True,
                              'text': 'black level differs (p1 %.1f %% vs A %.1f %%) but the exposure move already accounts for it: re-measure after it'
                              % (B['luma_pct']['p1'], A['luma_pct']['p1'])})
            else:
                moves.append({'attr': 'black', 'param': 'black', 'delta': [round(db, 5)] * 3, 'bounds': [round(blo, 5), round(bhi, 5)],
                          'text': 'black offset %+.4f camera-linear (%s the floor: p1 %.1f %% -> ~%.1f %%)' % (db, 'lowers' if db > 0 else 'raises', B['luma_pct']['p1'], A['luma_pct']['p1'])})
    if verdict('saturation', diffs['saturation'][0]) != 'matches':
        # a colourist matches saturation on something both shots share. When both carry a memory colour (foliage,
        # sky, skin) with support, the factor is the geometric mean of their chroma ratios; otherwise the whole-frame
        # mean C* ratio (which also moves with content: a frame full of grass against one of pale clothing)
        shared = [k for k in ('skin', 'foliage', 'sky') if k in A['memory'] and k in B['memory']
                  and all(S_['memory'][k]['ok_C'] >= SAT_BASIS_C * CLASSES[k]['C'][0] and
                          (k == 'skin' or S_['memory'][k]['support'] >= SAT_BASIS_SUPPORT) for S_ in (A, B))]
        if 'skin' in shared:      # skin is what the eye checks first: the basis when both shots carry a measured face
            shared = ['skin']
        whole = A['saturation']['mean_c'] / max(B['saturation']['mean_c'], 1e-3)
        if shared:
            fct = float(np.exp(np.mean([math.log(A['memory'][k]['ok_C'] / max(B['memory'][k]['ok_C'], 1e-4)) for k in shared])))
            basis = 'shared %s chroma (whole frame says x%.2f)' % ('/'.join(shared), A['saturation']['mean_c'] / max(B['saturation']['mean_c'], 1e-3))
        else:
            fct = A['saturation']['mean_c'] / max(B['saturation']['mean_c'], 1e-3)
            basis = 'whole-frame mean C*'
        fct = float(np.clip(fct, 0.4, 2.5))
        s0 = _get(g, 'saturation')
        if abs(math.log(fct)) > (0.02 if tight else 0.05) or not shared:
            moves.append({'attr': 'saturation', 'param': 'saturation', 'factor': round(fct, 3), 'value': round(s0 * fct, 3),
                          'basis': basis, 'text': 'saturation x%.2f (from %s)' % (fct, basis)})
        elif _verdict('saturation', diffs['saturation'][0]) == 'jarring':
            # the bases disagree on a jarring difference: neither is proven, so the agent (or the artist) chooses
            wf = float(np.clip(whole, 0.4, 2.5))
            moves.append({'attr': 'saturation', 'param': None, 'advisory': True, 'choice': [
                              {'basis': 'shared %s chroma' % '/'.join(shared), 'factor': round(fct, 3), 'value': round(s0 * fct, 3)},
                              {'basis': 'whole-frame mean C*', 'factor': round(wf, 3), 'value': round(s0 * wf, 3)}],
                          'text': 'saturation: CHOOSE - the shared %s match in chroma (x%.2f) but the whole frame is x%.2f apart (jarring); '
                                  'a content difference or a pastel grade: look at the picture, then apply saturation x%.2f, x%.2f or in between'
                                  % ('/'.join(shared), fct, wf, fct, wf)})
        else:
            moves.append({'attr': 'saturation', 'param': None, 'advisory': True,
                          'text': 'saturation differs over the whole frame but the shared %s already match in chroma: a content difference, not a grade one' % '/'.join(shared)})
    # white balance: mid-tones with the technical neutral, residual zone differences with the three-way balance.
    # (Not compensated for a pending saturation move: on one neutral set a cast along the set's own chroma direction
    # and a saturation change look the same, and compensating broke cast recovery on the warm interior C0070; refine
    # applies the neutral first and saturation after, and keeps the best step, see SHOTMATCH.md.)
    k_sat = 1.0
    dn = np.zeros(2)
    na, nb = A['neutral'].get('mids'), B['neutral'].get('mids')
    if na and nb and verdict('balance_mids', diffs['balance_mids'][0]) != 'matches':
        lin = np.full(3, _grey_for_Y(g, float(code_from_L(nb['L']))))
        J = _jacobian(g, lin, [_set_neutral(0), _set_neutral(1)], 0.01)
        target = np.array([na['a'] - k_sat * nb['a'], na['b'] - k_sat * nb['b']])
        dn = np.clip(np.linalg.lstsq(J, target, rcond=None)[0], -0.3, 0.3)
        dn_shown = dn
        if 'UNRELIABLE' in diffs['balance_mids'][1]:
            dn = np.zeros(2)     # will not be applied (advisory below): the zone balances are solved without it
        moves.append({'attr': 'balance_mids', 'param': 'neutral', 'delta': [round(float(dn_shown[0]), 4), round(float(dn_shown[1]), 4)],
                      'text': 'white balance: mid-tones %s (neutral %+.3f log2 R/G, %+.3f log2 B/G)' % (_ab_words(target, 'a*b*'), dn_shown[0], dn_shown[1])})
    for zone, bal in (('shadows', 'shadows'), ('highlights', 'highlights')):
        za, zb = A['neutral'].get(zone), B['neutral'].get(zone)
        key = 'balance_' + zone
        if not (za and zb) or verdict(key, diffs[key][0]) == 'matches':
            continue
        lin = np.full(3, _grey_for_Y(g, float(code_from_L(zb['L']))))
        resid = np.array([za['a'] - k_sat * zb['a'], za['b'] - k_sat * zb['b']])
        if dn.any():
            resid = resid - _jacobian(g, lin, [_set_neutral(0), _set_neutral(1)], 0.01) @ dn
        if verdict(key, float(np.hypot(*resid))) == 'matches':
            continue
        J = _jacobian(g, lin, [_set_balance(bal, 0), _set_balance(bal, 1)], 1.0)
        dt = np.clip(np.linalg.lstsq(J, resid, rcond=None)[0], -20.0, 20.0)
        moves.append({'attr': key, 'param': 'balance', 'zone': bal, 'delta': [round(float(dt[0]), 2), round(float(dt[1]), 2)],
                      'text': '%s %s (balance.%s temp %+.1f, tint %+.1f steps)' % (zone, _ab_words(resid, 'a*b* units'), bal, dt[0], dt[1])})
    if verdict('white', diffs['white'][0]) != 'matches':
        moves.append({'attr': 'white', 'param': 'highlights', 'advisory': True,
                      'text': 'white level %s than A (p99 %.1f %% vs %.1f %%): check what is in the highlights first; then highlights trim or white_level'
                      % ('lower' if diffs['white'][0] < 0 else 'higher', B['luma_pct']['p99'], A['luma_pct']['p99'])})
    for k in ('skin', 'foliage', 'sky'):
        if k in diffs and _verdict(k, diffs[k][0]) != 'matches':
            moves.append({'attr': k, 'param': None, 'advisory': True,
                          'text': '%s differs (%s): re-measure after the primaries; what remains is a secondary or a content difference' % (k, diffs[k][1])})
    # order of operations, as a colourist works: levels first, then the technical neutral, then saturation, then the
    # zone balances. The shadow / highlight 'neutrals' of warm or night scenes carry real chroma, so an exposure or
    # saturation change moves their a*b* and reads as a cast: zone-balance moves are deferred (advisory, re-measure)
    # while an exposure, neutral or saturation move is pending; the neutral is deferred while exposure is pending.
    exp_pending = abs(d_exp) > 0.05
    sat_pending = any(m['attr'] == 'saturation' and m.get('factor') and abs(math.log(m['factor'])) > 0.05 for m in moves)
    neu_pending = bool(dn.any()) and float(np.max(np.abs(dn))) > 0.02
    for m in moves:
        why = []
        if m['param'] == 'neutral' and exp_pending:
            why = ['exposure']
        elif m['param'] == 'balance':
            why = [w for w, on in (('exposure', exp_pending), ('white balance', neu_pending), ('saturation', sat_pending)) if on]
        if why:
            m.update(advisory=True, deferred=True)
            m['text'] += ' [deferred: apply the %s move first and re-measure; this zone reading moves with it]' % ' and '.join(why)
    limits = {'balance': 20.0, 'neutral': 0.3}
    for m in moves:
        if m['attr'].startswith('balance_') and 'UNRELIABLE' in diffs.get(m['attr'], (0, ''))[1]:
            m['advisory'] = True
            m['text'] += ' [advisory: the two near-neutral sets are probably different surfaces (%s); check on the picture]' % diffs[m['attr']][1].split('UNRELIABLE: ')[1]
        d = m.get('delta')
        if m['param'] in limits and d is not None and max(abs(v) for v in d) >= limits[m['param']] - 1e-6:
            m['at_limit'] = True
            m['text'] += ' [at the step limit: the difference is larger than this move can fix; check the picture]'
            if m['param'] == 'balance':     # a zone balance at its limit is usually content (coloured shadows), not a cast
                m['advisory'] = True
        if m['param'] == 'black' and d is not None and min(abs(d[0] - v) for v in m['bounds']) < 1e-4:
            m['at_limit'] = True
            if abs(d[0]) < 1e-4:     # nothing left to move: say so instead of proposing a zero move
                m.update(param=None, advisory=True, text='black level differs (p1 %.1f %% vs A %.1f %%) but the black offset is at its limit (%+.3f): use flare / the toe, or check the picture'
                         % (B['luma_pct']['p1'], A['luma_pct']['p1'], _get(g, 'black')[0]))
            else:
                m['text'] += ' [at the step limit]'
        diff = diffs.get(m['attr'], (0.0,))[0]
        m['verdict'] = _verdict(m['attr'], diff)
        m['severity'] = round(abs(diff) / THRESHOLDS[m['attr']][2], 3)
        m.setdefault('advisory', False)
    moves.sort(key=lambda m: (m['advisory'], -m['severity']))
    return moves


def compare(A, B, gradeB=None, tight=False):
    diffs = attribute_differences(A, B)
    attrs = {}
    for k, (v, detail) in diffs.items():
        attrs[k] = {'difference': round(v, 3), 'unit': THRESHOLDS[k][0], 'verdict': verdict(k, v), 'detail': detail,
                    'ratio_to_jarring': round(abs(v) / THRESHOLDS[k][2], 3), 'advisory': k in ADVISORY,
                    'reliable': 'UNRELIABLE' not in detail}
    core = [a for k, a in attrs.items() if k in CUT_ATTRS]
    score = max([a['ratio_to_jarring'] for a in core] or [0.0])
    worst = 'jarring' if any(a['verdict'] == 'jarring' for a in core) else ('visible' if any(a['verdict'] == 'visible' for a in core) else 'matches')
    out = {'verdict': worst, 'score': round(score, 3), 'attributes': attrs,
           'warnings': ['%s: %s' % (k, a['detail'].split('UNRELIABLE: ')[1]) for k, a in attrs.items() if not a['reliable']]}
    if gradeB is not None:
        out['moves'] = suggest_moves(A, B, gradeB, diffs, tight)
    return out


def apply_moves(grade, moves, damping=1.0):
    g = json.loads(json.dumps(grade))
    for m in moves:
        if m.get('advisory') or m.get('param') is None:
            continue
        p = m['param']
        if p == 'balance':
            bal = json.loads(json.dumps(g.get('balance', cs.DEFAULT_GRADE['balance'])))
            bal[m['zone']] = [round(float(np.clip(c + damping * d, -20, 20)), 3) for c, d in zip(bal[m['zone']], m['delta'])]
            g['balance'] = bal
            continue
        cur = g.get(p, cs.DEFAULT_GRADE[p])
        if 'delta' in m:
            if isinstance(cur, list):
                g[p] = [round(c + damping * d, 6) for c, d in zip(cur, m['delta'])]
            else:
                g[p] = round(cur + damping * m['delta'], 4)
        elif 'factor' in m:
            g[p] = round(cur * m['factor'] ** damping, 4)
    for k, (lo, hi) in (('saturation', (0.0, 2.0)), ('contrast', (0.5, 2.0)), ('flare', (0.0, 0.1)), ('exposure', (-8.0, 8.0))):
        if k in g:
            g[k] = float(np.clip(g[k], lo, hi))
    if 'black' in g:
        g['black'] = [float(np.clip(v, -0.05, 0.2)) for v in g['black']]
    if 'neutral' in g:
        g['neutral'] = [float(np.clip(v, -3, 3)) for v in g['neutral']]
    return g


def _movable_score(cmp, attrs=MOVABLE):
    return sum(max(0.0, abs(a['difference']) / THRESHOLDS[k][1] - 0.5) for k, a in cmp['attributes'].items() if k in attrs)


def refine(A, codesB, gradeB, boxesB=None, steps=4, attrs=MOVABLE, damping=1.0, tight=True):
    """Apply the suggested moves to B's grade, re-measure, iterate. Returns (best grade, history)."""
    grade, hist, best = json.loads(json.dumps(gradeB)), [], None
    deferred = 0
    unreliable = set()     # balance attributes once found UNRELIABLE stay advisory for the whole run
    for i in range(steps + 1):
        sig = signature_of(codesB, grade, boxesB)
        cmp = compare(A, sig, grade, tight=tight)
        unreliable |= {k for k, a in cmp['attributes'].items() if not a['reliable']}
        for m in cmp['moves']:
            if m['attr'] in unreliable and not m.get('advisory'):
                m['advisory'] = True
                m['text'] += ' [advisory: unreliable earlier in this refine run]'
        moves = [m for m in cmp['moves'] if m['attr'] in attrs]
        s = _movable_score(cmp, attrs)
        # ties of the dead-zoned score are broken by the moves still pending and then by the residual without dead zone
        pending = sum(1 for m in moves if not m.get('advisory') and m.get('param') is not None)
        raw = sum(abs(a['difference']) / THRESHOLDS[k][1] for k, a in cmp['attributes'].items() if k in attrs)
        key = (round(s, 3), pending, raw)
        hist.append({'step': i, 'score': round(s, 3), 'verdict': cmp['verdict'], 'warnings': cmp['warnings'],
                     'attributes': {k: (a['difference'], a['verdict']) for k, a in cmp['attributes'].items()},
                     'grade': {k: grade.get(k) for k in ('exposure', 'neutral', 'black', 'contrast', 'saturation')},
                     'moves': [m['text'] for m in moves], 'pending': pending, 'residual': round(raw, 3)})
        if best is None or key < best[0]:
            best = (key, grade)
        if not [m for m in moves if not m.get('advisory') and m.get('param') is not None] or i == steps:
            break
        # balance before saturation: on scenes whose 'neutrals' carry real chroma (warm interiors) a saturation change
        # moves their a*b* too, and applying both at once makes the balance oscillate; saturation follows once the
        # technical neutral is settled (never deferred more than two steps in a row). Zone balances wait in
        # suggest_moves until exposure, neutral and saturation are done.
        big_bal = [m for m in moves if m['param'] == 'neutral' and not m.get('advisory') and max(abs(v) for v in m['delta']) > 0.02]
        rj = lambda k: cmp['attributes'].get(k, {}).get('ratio_to_jarring', 0.0)
        sat_mv = [m for m in moves if m['param'] == 'saturation']
        if big_bal and sat_mv and rj('saturation') > 2.0 * rj('balance_mids'):
            # the saturation difference dominates: its effect on the coloured 'neutrals' is probably what the neutral
            # move sees, so saturation goes first and the neutral is re-measured after it
            moves = [m for m in moves if m['param'] != 'neutral']
        elif big_bal and deferred < 2:
            moves = [m for m in moves if m['param'] != 'saturation']
            deferred += 1
        else:
            deferred = 0
        grade = apply_moves(grade, moves, damping)
    return best[1], hist


# ---------------------------------------------------------------------------------------------------------------------
# sequences


def _clip_start(rec):
    from datetime import datetime
    try:
        return datetime.fromisoformat(rec['camera_local_time']).timestamp()
    except (KeyError, ValueError):
        return None


def group_scenes(segments, footage, override=None, gap_s=45 * 60, ev_jump=2.5):
    """Scene label per segment. Clips are ordered by recording time and split where the gap exceeds `gap_s`, the white
    balance mode / preset changes, or the exposure settings (ISO, shutter, aperture where reported) jump more than
    `ev_jump` stops between consecutive recordings. An override file maps segment numbers ("1"-based) or clip ids to labels."""
    clips = sorted({s['clip'] for s in segments}, key=lambda c: (_clip_start(footage.clips[c]) or 0, c))
    label, n, prev = {}, 0, None
    for c in clips:
        rec = footage.clips[c]
        st = rec.get('camera_settings_at_start', {})
        ev, ev_rel = camera_ev100(rec)
        cur = {'t0': _clip_start(rec), 't1': (_clip_start(rec) or 0) + rec.get('duration_s', 0), 'wb': (st.get('awb_mode'), st.get('wb_preset_code')),
               'ev': ev if ev is not None else ev_rel, 'has_n': ev is not None}
        new = prev is None
        if prev is not None:
            if cur['t0'] is not None and prev['t1'] is not None and cur['t0'] - prev['t1'] > gap_s:
                new = True
            if cur['wb'] != prev['wb']:
                new = True
            if cur['ev'] is not None and prev['ev'] is not None and cur['has_n'] == prev['has_n'] and abs(cur['ev'] - prev['ev']) > ev_jump:
                new = True
        if new:
            n += 1
        label[c] = 'scene %d' % n
        prev = cur
    out = [label[s['clip']] for s in segments]
    if override:
        for i, s in enumerate(segments):
            for key in (str(i + 1), s['clip']):
                if key in override.get('segments', override):
                    out[i] = override.get('segments', override)[key]
    return out


def _mean_ratio(cmp):
    v = [a['ratio_to_jarring'] for k, a in cmp['attributes'].items() if k in CUT_ATTRS]
    return float(np.mean(v)) if v else 0.0


def analyse_sequence(edl, grades, footage, override=None, exact=False, samples=5):
    segs = edl['segments']
    canvas = canvas_for([s['clip'] for s in segs], footage)
    scenes = group_scenes(segs, footage, override)
    seg_out, sigs, codes_all = [], [], []
    for i, s in enumerate(segs):
        gid = s.get('grade', s['clip'])
        times = segment_times(s['in_s'], s['out_s'], samples)
        sig, codes, pics, boxes = measure_shot(footage, s['clip'], times, grades[gid], canvas, exact)
        sig.update({'n': i + 1, 'grade_id': gid, 'in_s': s['in_s'], 'out_s': s['out_s'], 'scene': scenes[i], 'role': s.get('role', '')})
        if not exact and not any(s['in_s'] <= t < s['out_s'] for t in times):
            sig['warning'] = 'no cached frame inside the segment: sampled %s s (use --exact)' % times
        sigs.append(sig)
        codes_all.append((codes, boxes))
        seg_out.append(sig)
    cuts = []
    for i in range(len(segs) - 1):
        c = compare(sigs[i], sigs[i + 1], grades[sigs[i + 1]['grade_id']])
        c.update({'cut': i + 1, 'from': {'n': i + 1, 'clip': segs[i]['clip']}, 'to': {'n': i + 2, 'clip': segs[i + 1]['clip']},
                  'same_scene': scenes[i] == scenes[i + 1], 'scene': scenes[i + 1]})
        cuts.append(c)
    # heroes: per scene, the medoid shot (smallest mean difference to the others), favouring clean levels and wide roles
    heroes = {}
    for sc in dict.fromkeys(scenes):
        idx = [i for i in range(len(segs)) if scenes[i] == sc]
        best = None
        for i in idx:
            d = np.median([_mean_ratio(compare(sigs[j], sigs[i])) for j in idx if j != i]) if len(idx) > 1 else 0.0
            pen, why = 0.0, []
            if sigs[i]['luma_pct']['p1'] > 6.0:
                pen += 0.3; why.append('lifted blacks')
            if sigs[i]['luma_pct']['p99_9'] > 99.0:
                pen += 0.1; why.append('clipping')
            bonus = 0.15 if sigs[i]['role'] in ('establishing', 'master', 'wide') else 0.0
            dur = segs[i]['out_s'] - segs[i]['in_s']
            sc_val = d + pen - bonus - 0.02 * min(dur, 8.0)
            if best is None or sc_val < best[0]:
                best = (sc_val, i, d, why)
        _, i, d, why = best
        to_hero = []
        for j in idx:
            if j != i:
                c = compare(sigs[i], sigs[j], grades[sigs[j]['grade_id']])
                to_hero.append({'n': j + 1, 'clip': segs[j]['clip'], 'verdict': c['verdict'], 'score': c['score'],
                                'moves': [m['text'] for m in c['moves'] if not m['advisory']]})
        heroes[sc] = {'n': i + 1, 'clip': segs[i]['clip'], 'mean_score_to_others': round(float(d), 3),
                      'reason': 'closest to the rest of the scene (smallest median of the mean attribute difference to the others)%s' % ('' if not why else '; note: ' + ', '.join(why)),
                      'segments': [j + 1 for j in idx], 'others_to_hero': sorted(to_hero, key=lambda x: -x['score'])}
    ranked = sorted(cuts, key=lambda c: -c['score'])     # by score only; the scene-change flag is a column
    return {'title': edl.get('title', ''), 'canvas_aspect': round(canvas, 4), 'segments': seg_out, 'cuts': cuts,
            'ranked_cuts': [c['cut'] for c in ranked], 'scenes': heroes}


def _ev_text(f):
    if not f:
        return '-'
    if f.get('ev100') is not None:
        return '%.1f' % f['ev100']
    return '-' if f.get('ev100_without_aperture') is None else '%.1f\\*' % f['ev100_without_aperture']


def report_markdown(res):
    L = ['# Shot-match report: %s' % res['title'], '',
         'Verdicts per attribute: matches / visible / jarring (thresholds in SHOTMATCH.md). Score = worst difference / jarring threshold (>= 1 is jarring).', '',
         '## Cuts, worst first', '', '| cut | shots | same scene | verdict | score | what jumps | suggested moves (incoming shot) |', '|---|---|---|---|---|---|---|']
    by = {c['cut']: c for c in res['cuts']}
    for k in res['ranked_cuts']:
        c = by[k]
        bad = sorted([(a['ratio_to_jarring'], n, a) for n, a in c['attributes'].items() if a['verdict'] != 'matches' and not a['advisory']], key=lambda x: -x[0])
        what = '; '.join('%s %s (%s)' % (n, a['verdict'], a['detail']) for _, n, a in bad[:3]) or '-'
        mv = '; '.join(m['text'] for m in c['moves'] if not m['advisory'] or m.get('choice'))[:400] or '-'
        L.append('| %d | %d %s -> %d %s | %s | **%s** | %.2f | %s | %s |' % (c['cut'], c['from']['n'], c['from']['clip'], c['to']['n'], c['to']['clip'],
                                                                     'yes' if c['same_scene'] else 'no (scene change)', c['verdict'], c['score'], what, mv))
    L += ['', '## Scenes and heroes', '']
    for sc, h in res['scenes'].items():
        L.append('- **%s**: segments %s; hero %d (%s): %s' % (sc, ', '.join(map(str, h['segments'])), h['n'], h['clip'], h['reason']))
        for o in h['others_to_hero']:
            L.append('  - %d %s vs hero: %s (%.2f)%s' % (o['n'], o['clip'], o['verdict'], o['score'], (': ' + '; '.join(o['moves'])) if o['moves'] else ''))
    L += ['', '## Segments', '', '| n | clip | scene | in-out s | p1 % | p50 % | p99 % | mids a*/b* | mean C* | skin | EV100 | exposure |', '|---|---|---|---|---|---|---|---|---|---|---|---|']
    for s in res['segments']:
        m = s['neutral'].get('mids')
        sk = s['memory'].get('skin')
        sc = s.get('scene', {})
        L.append('| %d | %s | %s | %.1f-%.1f | %.1f | %.1f | %.1f | %s | %.1f | %s | %s | %+.2f |' % (
            s['n'], s['clip'], s['scene'], s['in_s'], s['out_s'], s['luma_pct']['p1'], s['luma_pct']['p50'], s['luma_pct']['p99'],
            ('%+.1f/%+.1f' % (m['a'], m['b'])) if m else '-', s['saturation']['mean_c'],
            ('L%.0f h%.0f' % (sk['L'], sk['ok_h'])) if sk else '-', _ev_text(s.get('scene_facts')), s['scene_facts']['exposure_applied'] if s.get('scene_facts') else 0.0))
    if any(s.get('scene_facts') and s['scene_facts'].get('ev100') is None for s in res['segments']):
        L += ['', '\\* EV100 without the aperture term (manual lens: no f-number in the metadata); not comparable with the plain values.']
    warn = [(s['n'], s['warning']) for s in res['segments'] if s.get('warning')]
    if warn:
        L += ['', '## Warnings', ''] + ['- segment %d: %s' % w for w in warn]
    return '\n'.join(L) + '\n'


# ---------------------------------------------------------------------------------------------------------------------
# pictures


def _font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def to_image(disp):
    return Image.fromarray((np.clip(disp, 0, 1) * 255 + 0.5).astype(np.uint8))


def waveform(disp, w=480, h=220):
    """Luma waveform: x = picture column, y = Y' 0..100 % (with -5..+5 % margins), log-scaled density, graticule every 10 %."""
    y = disp @ LUMA
    H, W = y.shape
    xs = np.repeat((np.arange(W) * w // W)[None, :], H, 0).ravel()
    lo, hi = -0.05, 1.05
    ys = np.clip(((hi - y.ravel()) / (hi - lo) * (h - 1)).astype(int), 0, h - 1)
    acc = np.zeros((h, w))
    np.add.at(acc, (ys, xs), 1.0)
    img = np.log1p(acc) / max(np.log1p(acc).max(), 1e-6)
    rgb = np.zeros((h, w, 3)) + 0.06
    for p in range(0, 101, 10):
        r = int((hi - p / 100) / (hi - lo) * (h - 1))
        rgb[r, :] = 0.25 if p not in (0, 100) else 0.5
    rgb += img[..., None] * np.array([0.55, 0.95, 0.55])
    im = to_image(np.clip(rgb, 0, 1))
    d = ImageDraw.Draw(im)
    for p in (0, 50, 100):
        d.text((2, int((hi - p / 100) / (hi - lo) * (h - 1)) - 11), '%d' % p, fill=(200, 200, 200), font=_font(10))
    return im


def vectorscope(disp, size=220):
    """(Cb, Cr) plane, Cb right, Cr up; full scale +-0.5; 75 % colour-bar targets and the skin line (123 deg)."""
    cb, cr = cbcr(disp.reshape(-1, 3))
    s = size / 2 - 4
    x = np.clip((cb / 0.5 * s + size / 2).astype(int), 0, size - 1)
    y = np.clip((size / 2 - cr / 0.5 * s).astype(int), 0, size - 1)
    acc = np.zeros((size, size))
    np.add.at(acc, (y, x), 1.0)
    img = np.log1p(acc) / max(np.log1p(acc).max(), 1e-6)
    rgb = np.zeros((size, size, 3)) + 0.06 + img[..., None] * np.array([0.9, 0.9, 0.9])
    im = to_image(np.clip(rgb, 0, 1))
    d = ImageDraw.Draw(im)
    c = size / 2
    d.ellipse([c - s, c - s, c + s, c + s], outline=(70, 70, 70))
    d.line([c - s, c, c + s, c], fill=(50, 50, 50)); d.line([c, c - s, c, c + s], fill=(50, 50, 50))
    ang = math.radians(123.0)
    d.line([c, c, c + s * math.cos(ang), c - s * math.sin(ang)], fill=(160, 110, 60))
    for name, rgbv in (('R', (0.75, 0, 0)), ('Y', (0.75, 0.75, 0)), ('G', (0, 0.75, 0)), ('C', (0, 0.75, 0.75)), ('B', (0, 0, 0.75)), ('M', (0.75, 0, 0.75))):
        b, r = cbcr(np.array([rgbv]))
        px, py = c + b[0] / 0.5 * s, c - r[0] / 0.5 * s
        d.rectangle([px - 4, py - 4, px + 4, py + 4], outline=(200, 80, 80))
        d.text((px + 5, py - 5), name, fill=(200, 80, 80), font=_font(10))
    return im


def _label(im, text, size=16):
    d = ImageDraw.Draw(im)
    f = _font(size)
    bb = d.textbbox((0, 0), text, font=f)
    d.rectangle([0, 0, bb[2] + 8, bb[3] + 6], fill=(0, 0, 0))
    d.text((4, 2), text, fill=(255, 255, 255), font=f)
    return im


def splitscreen(a, b, split=0.5, label_a='A', label_b='B'):
    h, w = a.shape[:2]
    if b.shape[:2] != (h, w):
        b = _resize(b, (w, h))
    x = int(round(split * w))
    out = np.concatenate([a[:, :x], b[:, x:]], 1)
    out[:, max(x - 1, 0):x + 1] = 1.0
    im = to_image(out)
    d = ImageDraw.Draw(im)
    f = _font(16)
    d.text((8, h - 24), label_a, fill=(255, 255, 255), font=f)
    d.text((min(x + 8, w - 120), h - 24), label_b, fill=(255, 255, 255), font=f)
    return im


def _wrap(text, f, width, d):
    """Greedy word wrap of one line of text to `width` pixels."""
    out, cur = [], ''
    for w in text.split(' '):
        t = (cur + ' ' + w) if cur else w
        if cur and d.textlength(t, font=f) > width:
            out.append(cur)
            cur = '    ' + w
        else:
            cur = t
    return out + [cur]


def _scopes():
    try:
        import scopes
        return scopes
    except Exception:          # scopes.py missing or broken: fall back to the minimal scopes here
        return None


def side_by_side(a, b, label_a='A', label_b='B', text_lines=()):
    """A | B, each with its luma waveform and vectorscope underneath (scopes.py when importable: the same instruments
    the colourist uses elsewhere; both vectorscopes at the SAME zoom, the largest of 1x/2x/4x that fits both traces),
    then the comparison text, word-wrapped to the width of the picture."""
    tw = 640
    sc = _scopes()
    zoom = 1
    if sc is not None:
        zoom = min(sc.auto_zoom(*sc.ycbcr(x[::2, ::2])[1:]) for x in (a, b))
    ims = []
    for disp, lab in ((a, label_a), (b, label_b)):
        h = int(round(tw * disp.shape[0] / disp.shape[1]))
        if sc is not None:
            small = _resize(disp, (tw - 320 - 88, max(2, int(round((tw - 408) * disp.shape[0] / disp.shape[1])))))
            wf = Image.fromarray(sc.render_waveform(small.astype(np.float32), height=290))
            vs = Image.fromarray(sc.render_vectorscope(disp.astype(np.float32), size=320, zoom=zoom))
        else:
            wf, vs = waveform(disp, 300, 260), vectorscope(disp, 320)
        col = Image.new('RGB', (tw, h + 8 + max(wf.height, vs.height)), (16, 16, 16))
        col.paste(_label(to_image(_resize(disp, (tw, h))), lab), (0, 0))
        col.paste(wf, (0, h + 8))
        col.paste(vs, (tw - vs.width, h + 8))
        ims.append(col)
    f = _font(14)
    d0 = ImageDraw.Draw(Image.new('RGB', (8, 8)))
    W = 2 * tw + 8
    lines = [w for t in text_lines for w in _wrap(t, f, W - 12, d0)]
    th = 18 * len(lines) + 10
    out = Image.new('RGB', (W, ims[0].height + th), (16, 16, 16))
    out.paste(ims[0], (0, 0)); out.paste(ims[1], (tw + 8, 0))
    d = ImageDraw.Draw(out)
    for i, t in enumerate(lines):
        d.text((6, ims[0].height + 4 + 18 * i), t, fill=(230, 230, 230), font=f)
    return out


def grid(tiles, cols, pad=4, bg=(16, 16, 16)):
    w, h = tiles[0].size
    rows = (len(tiles) + cols - 1) // cols
    out = Image.new('RGB', (cols * w + (cols + 1) * pad, rows * h + (rows + 1) * pad), bg)
    for i, t in enumerate(tiles):
        out.paste(t, (pad + (i % cols) * (w + pad), pad + (i // cols) * (h + pad)))
    return out


def contact_sheet(edl, grades, footage, tile_w=360, cols=4):
    segs = edl['segments']
    canvas = canvas_for([s['clip'] for s in segs], footage)
    tiles = []
    for i, s in enumerate(segs):
        t = (s['in_s'] + s['out_s']) / 2.0
        _, pics, _ = shot_pictures(footage, s['clip'], [t], grades[s.get('grade', s['clip'])], canvas, out_w=tile_w)
        tiles.append(_label(to_image(pics[0]), '%d  %s  %.1f-%.1f s' % (i + 1, s['clip'], s['in_s'], s['out_s']), 13))
    return grid(tiles, cols)


def cut_strip(edl, grades, footage, exact=True, tile_w=400, cuts=None):
    segs = edl['segments']
    canvas = canvas_for([s['clip'] for s in segs], footage)
    rows = []
    for i in range(len(segs) - 1):
        a, b = segs[i], segs[i + 1]
        t_out = a['out_s'] - (1.0 / FPS if exact else 0.5)
        _, pa, _ = shot_pictures(footage, a['clip'], [t_out], grades[a.get('grade', a['clip'])], canvas, exact, tile_w)
        _, pb, _ = shot_pictures(footage, b['clip'], [b['in_s'] + (0.0 if exact else 0.5)], grades[b.get('grade', b['clip'])], canvas, exact, tile_w)
        ia = _label(to_image(pa[0]), 'cut %d  out: %d %s @%.2f' % (i + 1, i + 1, a['clip'], t_out), 13)
        ib = _label(to_image(pb[0]), 'in: %d %s @%.2f' % (i + 2, b['clip'], b['in_s']), 13)
        h = ia.height
        row = Image.new('RGB', (2 * tile_w + 260, h), (16, 16, 16))
        row.paste(ia, (0, 0)); row.paste(ib, (tile_w + 4, 0))
        if cuts:
            c = cuts[i]
            d = ImageDraw.Draw(row)
            col = {'matches': (120, 220, 120), 'visible': (240, 200, 80), 'jarring': (250, 90, 90)}[c['verdict']]
            d.text((2 * tile_w + 12, 4), '%s  %.2f' % (c['verdict'].upper(), c['score']), fill=col, font=_font(16))
            bad = sorted([(a2['ratio_to_jarring'], n) for n, a2 in c['attributes'].items() if a2['verdict'] != 'matches' and not a2['advisory']], reverse=True)
            for k, (_, n) in enumerate(bad[:6]):
                at = c['attributes'][n]
                d.text((2 * tile_w + 12, 28 + 16 * k), '%s: %s%s' % (n, at['verdict'], '' if at.get('reliable', True) else ' (unreliable)'),
                       fill=(220, 220, 220) if at.get('reliable', True) else (150, 150, 150), font=_font(12))
        rows.append(row)
    return grid(rows, 1)


# ---------------------------------------------------------------------------------------------------------------------
# self-test


def self_test(footage=None):
    """Synthetic recovery: (1) a synthetic chart through a grade and through the same grade with known offsets;
    (2) if the cache is available, a real log frame with known offsets. Moves must have the right sign and size."""
    results = []

    def check(name, ok, detail):
        results.append((name, bool(ok), detail))

    rng = np.random.default_rng(1)
    # synthetic scene: grey ramp + coloured patches in camera-linear light, encoded to S-Log3
    h, w = 200, 360
    lin = np.zeros((h, w, 3))
    ramp = 0.18 * 2 ** np.linspace(-7, 3, w)
    lin[:140] = ramp[None, :, None]          # grey ramp (the median falls on it) over coloured patches
    cols = rng.uniform(0.02, 0.6, (8, 3))
    for i in range(8):
        lin[140:, i * 45:(i + 1) * 45] = cols[i] * rng.uniform(0.9, 1.1, (60, 45, 1))
    lin += 0.003 * rng.standard_normal(lin.shape)
    code = cs.linear_to_slog3(np.maximum(lin, 0.0))
    base = dict(cs.DEFAULT_GRADE, gamut='S-Gamut3.Cine', exposure=0.0, neutral=[0.0, 0.0])
    cases = [('exposure -0.5', dict(exposure=-0.5), 'exposure', +0.5, 0.12),
             ('exposure +0.7', dict(exposure=+0.7), 'exposure', -0.7, 0.15),
             ('saturation x0.8', dict(saturation=0.8), 'saturation', 1.25, 0.08),
             ('neutral R/G +0.12 (cooler B)', dict(neutral=[0.12, 0.0]), 'neutral0', -0.12, 0.03),
             ('neutral B/G -0.12 (warmer B)', dict(neutral=[0.0, -0.12]), 'neutral1', +0.12, 0.03),
             ('neutral R/G -0.12 (towards red / magenta)', dict(neutral=[-0.12, 0.0]), 'neutral0', +0.12, 0.03),
             ('neutral B/G +0.12 (cooler B)', dict(neutral=[0.0, 0.12]), 'neutral1', -0.12, 0.03),
             ('neutral R/G +0.04 (below "matches": no move)', dict(neutral=[0.04, 0.0]), 'neutral0', 0.0, 0.001)]
    A = signature_of([code], base)
    for name, off, param, expect, tol in cases:
        gB = dict(base, **off)
        B = signature_of([code], gB)
        mv = {m['param']: m for m in suggest_moves(A, B, gB)}
        if param == 'exposure':
            got = mv.get('exposure', {}).get('delta', 0.0)
        elif param == 'saturation':
            got = mv.get('saturation', {}).get('factor', 1.0)
        else:
            got = mv.get('neutral', {}).get('delta', [0, 0])[int(param[-1])]
        check('chart: %s recovered' % name, abs(got - expect) <= tol and np.sign(got - (1.0 if param == 'saturation' else 0.0)) == np.sign(expect - (1.0 if param == 'saturation' else 0.0)),
              'expected %+.3f got %+.3f' % (expect, got))
        gR, hist = refine(A, [code], gB, steps=4)
        check('chart: %s refined to a match' % name, hist[-1]['score'] <= hist[0]['score'] and min(h_['score'] for h_ in hist) < 0.5,
              'score %.2f -> %.2f in %d steps' % (hist[0]['score'], min(h_['score'] for h_ in hist), len(hist) - 1))
    # identical shots match
    c = compare(A, A)
    check('identical shots: verdict matches, score 0', c['verdict'] == 'matches' and c['score'] < 1e-9, '%s %.3f' % (c['verdict'], c['score']))
    # combined offsets
    gB = dict(base, exposure=-0.4, neutral=[0.04, -0.03], saturation=0.85)
    gR, hist = refine(A, [code], gB, steps=5)
    check('chart: combined offsets refined back', abs(gR['exposure']) < 0.12 and abs(gR['neutral'][0]) < 0.02 and abs(gR['neutral'][1]) < 0.02 and abs(gR['saturation'] - 1.0) < 0.06,
          'exposure %+.3f neutral %+.3f %+.3f saturation %.3f' % (gR['exposure'], gR['neutral'][0], gR['neutral'][1], gR['saturation']))
    if footage is not None:
        clip = 'C0077' if 'C0077' in footage.clips else sorted(footage.clips)[0]
        img, _ = footage.log_frame(clip, 6.0)
        code, _ = to_display_geometry(img, footage.sq(clip), WIDE_ASPECT)
        base = dict(cs.DEFAULT_GRADE, exposure=-0.6, neutral=[0.03, -0.03])
        A = signature_of([code], base)
        for name, off, param, expect, tol in [('exposure -0.5', dict(exposure=-1.1), 'exposure', 0.5, 0.12),
                                              ('saturation x1.3', dict(saturation=1.3), 'saturation', 1 / 1.3, 0.1),
                                              ('neutral B/G +0.20', dict(neutral=[0.03, 0.17]), 'neutral1', -0.20, 0.08)]:
            gB = dict(base, **off)
            B = signature_of([code], gB)
            mv = {m['param']: m for m in suggest_moves(A, B, gB)}
            if param == 'exposure':
                got = mv.get('exposure', {}).get('delta', 0.0)
            elif param == 'saturation':
                got = mv.get('saturation', {}).get('factor', 1.0)
            else:
                got = mv.get('neutral', {}).get('delta', [0, 0])[1]
                gR, hist = refine(A, [code], gB, steps=4)
                err = gR['neutral'][1] - base['neutral'][1]
                check('real frame %s: %s first-order within 0.05; refined back within 0.03' % (clip, name), abs(got - expect) <= 0.05 and abs(err) <= 0.03,
                      'first-order %+.3f (expected %+.3f); refined residual %+.3f' % (got, expect, err))
                continue
            check('real frame %s: %s recovered' % (clip, name), abs(got - expect) <= tol, 'expected %+.3f got %+.3f' % (expect, got))
        gB = dict(base, black=[0.015, 0.015, 0.015])
        B = signature_of([code], gB)
        gB2 = dict(base, black=[-0.03, -0.03, -0.03])
        B2 = signature_of([code], gB2)
        m = {m_['attr']: m_ for m_ in suggest_moves(A, B2, gB2)}.get('black', {})
        got = m.get('delta', [0])
        got = got[0] if isinstance(got, list) else got
        gR, hist = refine(A, [code], gB2, steps=4)
        check('real frame: lifted blacks (black -0.03) -> lowering move (flare / black > 0), refined p1 back',
              got > 0.0015 and abs(hist[-1]['attributes']['black'][0]) < THRESHOLDS['black'][1],
              '%s %+.4f, p1 %.1f%% vs A %.1f%%; after refine dp1 %+.2f' % (m.get('param'), got, B2['luma_pct']['p1'], A['luma_pct']['p1'], hist[-1]['attributes']['black'][0]))
        m = {m_['attr']: m_ for m_ in suggest_moves(A, B, gB)}.get('black', {})
        got = m.get('delta', [0])
        got = got[0] if isinstance(got, list) else got
        check('real frame: crushed blacks (black +0.015) -> black offset negative', got < -0.003 and m.get('param') == 'black', '%s %+.4f' % (m.get('param'), got))
        # all four cast directions on real frames of different kinds, including the foliage-heavy picnic frame whose
        # light-blue clothing a cool cast used to push into the sky exclusion (round-1 tester: wrong sign, false match)
        for clip, t, offs in (('C0084', 6.0, ([0, 0.15], [0, -0.15], [0.15, 0], [-0.15, 0])), ('C0095', 4.0, ([0.15, 0], [0, -0.15])),
                              ('C0070', 4.0, ([-0.15, 0], [0, 0.15]))):
            if clip not in footage.clips:
                continue
            img, _ = footage.log_frame(clip, t)
            code, _ = to_display_geometry(img, footage.sq(clip), WIDE_ASPECT)
            b = dict(cs.DEFAULT_GRADE, exposure=0.0, neutral=[0.0, 0.0])
            A = signature_of([code], b)
            for off in offs:
                i = 0 if off[0] else 1
                gB = dict(b, neutral=off)
                c = compare(A, signature_of([code], gB), gB)
                got = {m['param']: m for m in c['moves']}.get('neutral', {}).get('delta', [0.0, 0.0])[i]
                gR, hist = refine(A, [code], gB, steps=4)
                err = gR['neutral'][i]
                check('real frame %s@%g: cast %s: first-order sign, size within 25 %%, refined within 0.03' % (clip, t, off),
                      np.sign(got) == -np.sign(off[i]) and abs(abs(got) - 0.15) <= 0.0375 and abs(err) <= 0.03 and c['verdict'] != 'matches',
                      'first-order %+.3f (expected %+.3f), verdict %s, refined residual %+.3f' % (got, -off[i], c['verdict'], err))
        # the balance instrument of scopes.py must agree in sign with the zone measurement here on a cast
        sc = _scopes()
        if sc is not None and 'C0084' in footage.clips:
            img, _ = footage.log_frame('C0084', 6.0)
            code, _ = to_display_geometry(img, 1.0, WIDE_ASPECT)
            b = dict(cs.DEFAULT_GRADE, exposure=0.0, neutral=[0.0, 0.0])
            agree = []
            for off in ([0, 0.15], [0, -0.15], [0.15, 0], [-0.15, 0]):
                pa, pb = apply_grade(code, b), apply_grade(code, dict(b, neutral=off))
                ta, tb = sc.measure_tonal_balance(pa.astype(np.float32)), sc.measure_tonal_balance(pb.astype(np.float32))
                sa, sb = signature_of([code], b), signature_of([code], dict(b, neutral=off))
                k = 'b' if off[1] else 'a'
                d_sc = tb['mids'][k] - ta['mids'][k]
                d_sm = sb['neutral']['mids'][k] - sa['neutral']['mids'][k]
                agree.append((off, round(d_sc, 2), round(d_sm, 2), np.sign(d_sc) == np.sign(d_sm)))
            check('scopes.measure_tonal_balance and shotmatch agree in the sign of a mid-tone cast (C0084, 4 directions)',
                  all(x[3] for x in agree), '; '.join('%s: scopes %+.2f, shotmatch %+.2f' % x[:3] for x in agree))
    return results


# ---------------------------------------------------------------------------------------------------------------------
# command line


def parse_shot(spec):
    """'C0077@4.5-9' (sample the cached frames in the range), 'C0077@6.2' (one time) or 'C0077' (whole clip)."""
    clip, _, rng = spec.partition('@')
    if not rng:
        return clip, None, None
    if '-' in rng[1:]:
        a, b = rng.split('-', 1) if not rng.startswith('-') else (rng, None)
        return clip, float(a), float(b)
    return clip, float(rng), None


class UsageError(Exception):
    pass


def check_shot(footage, spec, grades, grade_id):
    """One-line errors for unknown clips / grades and for times outside the clip."""
    try:
        clip, t0, t1 = parse_shot(spec)
    except ValueError:
        raise UsageError('cannot read shot %r (use C0077, C0077@6 or C0077@4.5-9)' % spec)
    if clip not in footage.clips:
        raise UsageError('unknown clip %s (the cache has %s .. %s)' % (clip, min(footage.clips), max(footage.clips)))
    gid = grade_id or clip
    if gid not in grades:
        raise UsageError('no grade %s in the grades file; available: %s' % (gid, ', '.join(sorted(grades)[:60])))
    dur = footage.clips[clip]['duration_s']
    for t in (t0, t1):
        if t is not None and not (0.0 <= t <= dur):
            raise UsageError('time %g s outside clip %s (duration %.1f s)' % (t, clip, dur))
    if t1 is not None and t1 <= t0:
        raise UsageError('empty range in %r' % spec)


def check_edl(footage, edl, grades):
    for i, sg in enumerate(edl.get('segments', [])):
        try:
            check_shot(footage, '%s@%g-%g' % (sg['clip'], sg['in_s'], sg['out_s']), grades, sg.get('grade'))
        except KeyError as e:
            raise UsageError('segment %d lacks %s' % (i + 1, e))
        except UsageError as e:
            raise UsageError('segment %d: %s' % (i + 1, e))


def shot_from_args(footage, spec, grades, grade_id, canvas, exact, samples=5):
    check_shot(footage, spec, grades, grade_id)
    clip, t0, t1 = parse_shot(spec)
    if t0 is None:
        times = segment_times(0.0, footage.clips[clip]['duration_s'], samples)
    elif t1 is None:
        times = [t0]
    else:
        times = segment_times(t0, t1, samples)
    return measure_shot(footage, clip, times, grades[grade_id or clip], canvas, exact or (t1 is None and t0 is not None and t0 != round(t0)))


def _common(ap):
    here = os.environ.get('AUTOEDIT_SCRATCH', os.path.expanduser('~/.cache/kdenlive-autoedit'))
    ap.add_argument('--cache', default=os.environ.get('AUTOEDIT_CACHE', here + '/cache'))
    ap.add_argument('--squeeze', default=os.environ.get('AUTOEDIT_SQUEEZE', here + '/demo/squeeze.json'))
    ap.add_argument('--vision', default=os.environ.get('AUTOEDIT_VISION', here + '/proto/content-vision-native/raw/709_new.jsonl'),
                    help='Apple Vision jsonl with face boxes (skin class); "" to disable')
    ap.add_argument('--grades', required=True, help='grades JSON ({"grades": {id: grade}})')
    ap.add_argument('--exact', action='store_true', help='decode exact times from the camera originals instead of the 1 fps cache')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('signature', help='signature of one shot'); _common(p)
    p.add_argument('shot', help='C0077, C0077@6 or C0077@4.5-9'); p.add_argument('--grade-id')
    p.add_argument('--out', help='JSON output'); p.add_argument('--masks', help='PNG of the class masks (first sampled frame)')
    p = sub.add_parser('compare', help='compare shot B to shot A'); _common(p)
    p.add_argument('a'); p.add_argument('b'); p.add_argument('--grade-a'); p.add_argument('--grade-b')
    p.add_argument('--refine', type=int, default=0, help='iterate the moves this many steps on B and report the refined grade')
    p.add_argument('--out'); p.add_argument('--picture', help='PNG: side by side with waveform and vectorscope')
    p = sub.add_parser('sequence', help='analyse an edit decision list'); _common(p)
    p.add_argument('edl'); p.add_argument('--out', required=True, help='output directory')
    p.add_argument('--scenes', help='override JSON {"segments": {"3": "kitchen"}} or {"C0077": "picnic"}')
    p.add_argument('--samples', type=int, default=5); p.add_argument('--pictures', action='store_true', help='also write cutstrip.png and sheet.png')
    p = sub.add_parser('splitscreen'); _common(p)
    p.add_argument('a'); p.add_argument('b'); p.add_argument('--grade-a'); p.add_argument('--grade-b')
    p.add_argument('--split', type=float, default=0.5); p.add_argument('--out', required=True)
    p = sub.add_parser('cutstrip'); _common(p)
    p.add_argument('edl'); p.add_argument('--out', required=True); p.add_argument('--cached', action='store_true', help='use cached 1 fps frames (fast, approximate); exact frames from the originals are the default (--exact is accepted and changes nothing)')
    p.add_argument('--report', help='sequence report.json to annotate the cuts')
    p = sub.add_parser('sheet'); _common(p)
    p.add_argument('edl'); p.add_argument('--out', required=True); p.add_argument('--cols', type=int, default=4)
    p = sub.add_parser('selftest')
    p.add_argument('--cache', default=os.environ.get('AUTOEDIT_CACHE', os.path.join(os.environ.get('AUTOEDIT_SCRATCH', os.path.expanduser('~/.cache/kdenlive-autoedit')), 'cache')))
    a = ap.parse_args(argv)
    t0 = time.time()

    if a.cmd == 'selftest':
        fo = Footage(a.cache) if os.path.exists(os.path.join(a.cache, 'clips.json')) else None
        res = self_test(fo)
        for name, ok, detail in res:
            print('%s  %-70s %s' % ('PASS' if ok else 'FAIL', name, detail))
        print('%d/%d passed in %.1f s' % (sum(r[1] for r in res), len(res), time.time() - t0))
        return 0 if all(r[1] for r in res) else 1

    try:
        return _run(a, t0)
    except UsageError as e:
        print('shotmatch %s: error: %s' % (a.cmd, e), file=sys.stderr)
        return 2


def _run(a, t0):
    for k in ('grades', 'edl', 'report', 'scenes'):
        v = getattr(a, k, None)
        if v and not os.path.exists(v):
            raise UsageError('%s file not found: %s' % (k, v))
    fo = Footage(a.cache, a.squeeze, a.vision or None)
    try:
        grades = load_grades(a.grades)
    except Exception as e:
        raise UsageError('cannot read grades %s: %s' % (a.grades, e))
    if a.cmd == 'cutstrip' and a.cached and a.exact:
        raise UsageError('--cached and --exact exclude each other (cutstrip decodes exact frames by default)')
    if getattr(a, 'edl', None):
        check_edl(fo, json.load(open(a.edl)), grades)
    if a.cmd == 'signature':
        clip = parse_shot(a.shot)[0]
        sig, codes, pics, boxes = shot_from_args(fo, a.shot, grades, a.grade_id, canvas_for([clip], fo), a.exact)
        s = json.dumps(sig, indent=1)
        open(a.out, 'w').write(s) if a.out else print(s)
        if a.masks:
            m = class_masks(pics[0], boxes[0], selection_pictures(codes[:1], grades[a.grade_id or sig['clip']])[0])
            out = Image.new('RGB', (pics[0].shape[1] * 2 + 4, pics[0].shape[0]), (0, 0, 0))
            out.paste(to_image(pics[0]), (0, 0)); out.paste(_label(to_image(mask_picture(pics[0], m)), 'neutral=magenta foliage=green sky=blue skin=orange', 13), (pics[0].shape[1] + 4, 0))
            out.save(a.masks)
    elif a.cmd in ('compare', 'splitscreen'):
        canvas = canvas_for([parse_shot(a.a)[0], parse_shot(a.b)[0]], fo)
        A, _, pa, _ = shot_from_args(fo, a.a, grades, a.grade_a, canvas, a.exact)
        B, cb_, pb, bb = shot_from_args(fo, a.b, grades, a.grade_b, canvas, a.exact)
        gB = grades[a.grade_b or B['clip']]
        if a.cmd == 'splitscreen':
            splitscreen(pa[0], pb[0], a.split, 'A ' + a.a, 'B ' + a.b).save(a.out)
        else:
            c = compare(A, B, gB)
            res = {'a': a.a, 'b': a.b, 'comparison': c}
            if a.refine:
                g2, hist = refine(A, cb_, gB, bb, steps=a.refine)
                res['refined_grade'], res['refine_history'] = g2, hist
            s = json.dumps(res, indent=1)
            open(a.out, 'w').write(s) if a.out else print(s)
            if a.picture:
                lines = ['%s vs %s: %s (score %.2f)' % (a.b, a.a, c['verdict'], c['score'])] + \
                        ['%s: %s  %s' % (k, v['verdict'], v['detail']) for k, v in c['attributes'].items()] + \
                        ['move: ' + m['text'] for m in c['moves'][:5]]
                side_by_side(pa[0], pb[0], 'A ' + a.a, 'B ' + a.b, lines).save(a.picture)
    elif a.cmd == 'sequence':
        edl = json.load(open(a.edl))
        override = json.load(open(a.scenes)) if a.scenes else None
        res = analyse_sequence(edl, grades, fo, override, a.exact, a.samples)
        os.makedirs(a.out, exist_ok=True)
        json.dump(res, open(os.path.join(a.out, 'report.json'), 'w'), indent=1)
        open(os.path.join(a.out, 'REPORT.md'), 'w').write(report_markdown(res))
        if a.pictures:
            cut_strip(edl, grades, fo, exact=a.exact, cuts=res['cuts']).save(os.path.join(a.out, 'cutstrip.png'))
            contact_sheet(edl, grades, fo).save(os.path.join(a.out, 'sheet.png'))
        print('wrote %s (%d segments, %d cuts) in %.1f s' % (a.out, len(res['segments']), len(res['cuts']), time.time() - t0))
    elif a.cmd == 'cutstrip':
        edl = json.load(open(a.edl))
        cuts = json.load(open(a.report))['cuts'] if a.report else None
        cut_strip(edl, grades, fo, exact=not a.cached, cuts=cuts).save(a.out)
    elif a.cmd == 'sheet':
        contact_sheet(json.load(open(a.edl)), grades, fo, cols=a.cols).save(a.out)
    if a.cmd != 'sequence':
        print('done in %.1f s' % (time.time() - t0), file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
