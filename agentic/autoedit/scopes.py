# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Measuring instruments of the AI colourist: waveform, RGB parade, vectorscope, histograms, tonal-zone balance,
false colour, hue distribution, level statistics and a composed scope sheet.

Every instrument works on a display-referred picture: a float array H x W x 3 of Rec.709 code values in 0..1
(BT.1886, gamma 2.4) and has two faces:
    render_<name>(img, ...) -> RGB uint8 image (graticule, labelled axes, readable at about 1000 px wide)
    measure_<name>(img, ...) -> dict of plain JSON numbers (what a colourist reads off the instrument)
An optional `mask` (H x W bool or float weights) restricts every measurement to a region; a rectangular region of
interest is best applied by cropping (see crop_roi) so that the waveform stays column-accurate.

Conventions: luma Y' = BT.709 weights on the code values, "percent" = Y' x 100, 10-bit video-range code = 64 + 876 Y'.
Cb = (B' - Y') / 1.8556, Cr = (R' - Y') / 1.5748 (BT.709, both in -0.5..0.5). Vectorscope angles are degrees
counter-clockwise from +Cb (Cb right, Cr up). Perceptual hue is the OkLCh hue of the linear display colour.

Command line: see `python scopes.py --help` and SCOPES.md.  Only the standard library, numpy and PIL are used.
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

FFMPEG = '/opt/homebrew/bin/ffmpeg'

KR, KB = 0.2126, 0.0722
KG = 1.0 - KR - KB
LUMA_709 = np.array([KR, KG, KB])
CB_DIV = 2.0 * (1.0 - KB)   # 1.8556
CR_DIV = 2.0 * (1.0 - KR)   # 1.5748


def luma(img):
    return img[..., 0] * KR + img[..., 1] * KG + img[..., 2] * KB


def ycbcr(img):
    """Rec.709 code values -> (Y', Cb, Cr) arrays (Cb, Cr in -0.5..0.5)."""
    y = luma(img)
    return y, (img[..., 2] - y) / CB_DIV, (img[..., 0] - y) / CR_DIV


def cbcr_of_rgb(rgb):
    rgb = np.asarray(rgb, dtype=np.float64)
    y = rgb @ LUMA_709
    return (rgb[..., 2] - y) / CB_DIV, (rgb[..., 0] - y) / CR_DIV


def vector_angle(cb, cr):
    """Vectorscope angle in degrees, counter-clockwise from +Cb, 0..360."""
    return np.degrees(np.arctan2(cr, cb)) % 360.0


def code10(y):
    """Y' (0..1) -> 10-bit video-range code."""
    return 64.0 + 876.0 * np.asarray(y)


# ---------------------------------------------------------------------------------------------------------------------
# skin-tone line
#
# The traditional "skin-tone" or "flesh" line of a vectorscope is the NTSC I axis. NTSC (FCC 1953, SMPTE 170M) defines
#     I = 0.596 R' - 0.274 G' - 0.322 B'    Q = 0.211 R' - 0.523 G' + 0.312 B'
# (the I/Q axes are the U/V axes rotated by 33 degrees; on a composite vectorscope drawn in U = 0.492 (B'-Y'),
# V = 0.877 (R'-Y') the +I axis sits at 90 + 33 = 123 degrees, which is the "123 degree" figure quoted everywhere).
# The I axis was chosen (Loughren/Hazeltine, NTSC 1953) as the orange-cyan direction of best visual acuity, which is
# where human skin of every complexion falls: complexion changes the luminance and saturation, hardly the hue.
# A component vectorscope does not plot U/V but Cb/Cr, whose relative scaling of B'-Y' and R'-Y' differs
# (Cb = (B'-Y')/1.8556, Cr = (R'-Y')/1.5748 in BT.709), so the same physical direction lands at a different angle.
# We therefore take the colour that is pure +I (Y = 0, Q = 0, I = 1: R'G'B' from the inverse YIQ matrix) and compute its
# BT.709 Cb/Cr angle. That gives about 130.5 degrees (BT.601 Cb/Cr: about 132.4 degrees). Note also that many
# software scopes draw the line at the nominal 123 degrees in Cb/Cr; a measured average skin colour (for example
# sRGB 0.80/0.60/0.50) falls at about 125 degrees in BT.709 Cb/Cr; darker / more saturated skin colours measure
# 123.5-125 degrees (e.g. 0.55/0.38/0.30 -> 123.9, 0.35/0.22/0.16 -> 123.5).
# DECISION (project-wide, round 2): the TARGET line drawn on the scope and used for skin measurements is the graticule
# convention 123 degrees in BT.709 Cb/Cr, because that is where measured skin colours actually land (within ~2 deg) and
# what component scopes draw. The transformed I axis (~130.5 deg) is 6-7 deg towards yellow of real skin: pulling skin
# toward it would push skin orange/yellow. It is kept, for reference only, as SKIN_TONE_I_AXIS_DEG.
# Other modules: `from scopes import SKIN_TONE_LINE_DEG` (alias of SKIN_TONE_ANGLE_DEG); never hard-code the number.
_YIQ = np.array([[0.299, 0.587, 0.114], [0.596, -0.274, -0.322], [0.211, -0.523, 0.312]])
_I_AXIS_RGB = np.linalg.inv(_YIQ) @ np.array([0.0, 1.0, 0.0])
SKIN_TONE_I_AXIS_DEG = float(vector_angle(*cbcr_of_rgb(_I_AXIS_RGB)))     # ~130.45, reference only
SKIN_TONE_ANGLE_DEG = 123.0                                               # the target skin-tone line (BT.709 Cb/Cr)
SKIN_TONE_LINE_DEG = SKIN_TONE_ANGLE_DEG                                  # alias (imported by skin.py)
SKIN_TONE_ANGLE_COMPOSITE_DEG = 123.0                                     # the U/V-plane figure, for reference

# colour-bar targets (BT.709 code values of 100 % and 75 % bars)
BAR_COLOURS = {'R': (1, 0, 0), 'Mg': (1, 0, 1), 'B': (0, 0, 1), 'Cy': (0, 1, 1), 'G': (0, 1, 0), 'Yl': (1, 1, 0)}


def bar_targets(level=0.75):
    return {k: tuple(float(v) for v in cbcr_of_rgb(np.array(c, dtype=np.float64) * level)) for k, c in BAR_COLOURS.items()}


# target box half-sizes around a 75 % bar (as on a broadcast vectorscope: +-2.5 degrees, +-2.5 % of the radius ... we use
# +-3 degrees and +-5 % radius which is still tight enough to prove the geometry)
BOX_DEG, BOX_RAD = 3.0, 0.05


# ---------------------------------------------------------------------------------------------------------------------
# loading


def load_image(path):
    """PNG / JPEG -> float32 H x W x 3 in 0..1 (16-bit PNGs keep their precision)."""
    im = Image.open(path)
    if im.mode in ('I;16', 'I;16B', 'I'):
        a = np.asarray(im, dtype=np.float32) / 65535.0
        return np.repeat(a[..., None], 3, 2)
    return np.asarray(im.convert('RGB'), dtype=np.float32) / 255.0


def grab_frame(video, t, width=None):
    """One frame of a video at time t (seconds) as Rec.709 code values. The picture is decoded with the BT.709 matrix;
    the range is taken from the stream (full-range sources stay full range). 16 bit per channel."""
    vf = 'scale=%s:flags=lanczos+accurate_rnd+full_chroma_int:in_color_matrix=bt709:out_range=pc,format=rgb48le' % (
        '%d:-2' % width if width else 'iw:ih')
    p = subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-threads', '4', '-ss', '%.3f' % t, '-noautorotate', '-i', video,
                        '-frames:v', '1', '-vf', vf, '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-'], capture_output=True)
    if p.returncode or not p.stdout:
        raise RuntimeError('ffmpeg could not grab %s at %.3f s: %s' % (video, t, p.stderr.decode()[-400:]))
    pr = subprocess.run(['/opt/homebrew/bin/ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                         'stream=width,height', '-of', 'json', video], capture_output=True)
    s = json.loads(pr.stdout)['streams'][0]
    w = width or s['width']
    n = len(p.stdout) // 6
    h = n // w
    return np.frombuffer(p.stdout, '<u2')[:w * h * 3].reshape(h, w, 3).astype(np.float32) / 65535.0


def desqueeze(img, squeeze, canvas_aspect=3840 / 1608):
    """Anamorphic de-squeeze and side crop as render.py does it (picture shown at the sequence aspect)."""
    if squeeze <= 1.01:
        return img
    h, w = img.shape[:2]
    crop_w = int(round(h * canvas_aspect / squeeze / 2)) * 2
    x0 = (w - crop_w) // 2
    sub = img[:, x0:x0 + crop_w]
    out_h = int(round(w / canvas_aspect / 2)) * 2
    chans = [np.asarray(Image.fromarray(sub[..., c].astype(np.float32), 'F').resize((w, out_h), Image.LANCZOS)) for c in range(3)]
    return np.clip(np.stack(chans, -1), 0.0, 1.0)


_LUT_CACHE = {}


def graded_frame(cache, clip, t, grade, squeeze=1.0, lut_size=33):
    """'This clip, at this time, with this grade': the cached S-Log3 frame (one per second, frame N at t = N-1 s,
    nearest second is used) through the grade (colorsci.bake_lut + apply_lut, the same LUT that render.py applies),
    de-squeezed for anamorphic clips."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import colorsci as cs
    d =os.path.join(cache, 'frames_log', clip)
    n = int(round(t)) + 1
    files = sorted(f for f in os.listdir(d) if f.endswith('.jpg'))
    n = max(1, min(n, len(files)))
    code = load_image(os.path.join(d, '%05d.jpg' % n)).astype(np.float64)
    key = json.dumps(grade, sort_keys=True) + str(lut_size)
    if key not in _LUT_CACHE:
        _LUT_CACHE[key] = cs.bake_lut(grade, lut_size)
    img = cs.apply_lut(code, _LUT_CACHE[key], lut_size).astype(np.float32)
    return desqueeze(img, squeeze)


def crop_roi(img, roi, frac=None):
    """roi = (x, y, w, h). frac=True: fractions of the picture; frac=False: pixels; frac=None (legacy): fractions only
    when all four values are <= 1 AND at least one is not an integer (so (0, 0, 1, 1) is one pixel, (0.25, 0.25, 0.5,
    0.5) a quarter). Prefer the explicit flag (CLI: --roi pixels, --roi-frac fractions)."""
    if roi is None:
        return img
    h, w = img.shape[:2]
    x, y, rw, rh = roi
    if frac is None:
        frac = max(roi) <= 1.0 and any(float(v) != int(v) for v in roi)
    if frac:
        x, y, rw, rh = x * w, y * h, rw * w, rh * h
    x, y = int(round(x)), int(round(y))
    return img[y:y + max(1, int(round(rh))), x:x + max(1, int(round(rw)))]


def mask_from_boxes(shape, boxes):
    """Mask (H x W float 0/1) from normalised boxes [x, y, w, h] (origin top-left, as the Apple Vision face boxes)."""
    h, w = shape[:2]
    m = np.zeros((h, w), np.float32)
    for x, y, bw, bh in boxes:
        x0, y0 = int(max(0, math.floor(x * w))), int(max(0, math.floor(y * h)))
        m[y0:int(min(h, math.ceil((y + bh) * h))), x0:int(min(w, math.ceil((x + bw) * w)))] = 1.0
    return m


def load_mask(spec, shape):
    """--mask: a PNG / JPEG (grey, > 50 % = inside; resized to the picture) or 'boxes:x,y,w,h[;x,y,w,h...]' normalised."""
    if spec.startswith('boxes:'):
        return mask_from_boxes(shape, [tuple(float(v) for v in b.split(',')) for b in spec[6:].split(';') if b])
    im = Image.open(spec).convert('L')
    if im.size != (shape[1], shape[0]):
        im = im.resize((shape[1], shape[0]), Image.BILINEAR)
    return np.asarray(im, np.float32) / 255.0


def _weights(img, mask):
    if mask is None:
        return None
    m = np.asarray(mask, dtype=np.float32)
    if m.shape != img.shape[:2]:
        raise ValueError('mask shape %s does not match the picture %s' % (m.shape, img.shape[:2]))
    return m


def _wpct(values, weights, qs):
    """Weighted percentiles (qs in 0..100)."""
    # histogram based (8192 bins between min and max, linear inside a bin): resolution (max - min) / 8192, far faster than
    # sorting half a million values
    values = np.asarray(values, dtype=np.float32).ravel()
    if values.size == 0:
        return np.full(len(qs), np.nan)
    lo, hi = float(values.min()), float(values.max())
    if hi - lo < 1e-9:
        return np.full(len(qs), lo)
    nb = 8192
    idx = np.minimum(((values - lo) * (nb / (hi - lo))).astype(np.int32), nb - 1)
    h = np.bincount(idx, weights=None if weights is None else np.asarray(weights, np.float64).ravel(), minlength=nb)
    c = np.concatenate([[0.0], np.cumsum(h)])
    if c[-1] <= 0:
        return np.full(len(qs), np.nan)
    edges = lo + (hi - lo) * np.arange(nb + 1) / nb
    return np.interp(np.asarray(qs, dtype=np.float64) / 100.0 * c[-1], c, edges)


def _r(x, n=4):
    if isinstance(x, dict):
        return {k: _r(v, n) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_r(v, n) for v in x]
    if isinstance(x, (np.floating, float)):
        x = float(x)
        return None if not math.isfinite(x) else round(x, n)
    if isinstance(x, np.integer):
        return int(x)
    return x


# ---------------------------------------------------------------------------------------------------------------------
# drawing helpers

BG = (14, 14, 16)
GRID = (70, 70, 78)
GRID_HI = (110, 110, 120)
TEXT = (215, 215, 220)
_FONTS = {}


def font(size=13):
    if size not in _FONTS:
        f = None
        for path in ('/System/Library/Fonts/Menlo.ttc', '/System/Library/Fonts/SFNSMono.ttf', '/System/Library/Fonts/Monaco.ttf',
                     '/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf'):
            if os.path.exists(path):
                try:
                    f = ImageFont.truetype(path, size)
                    break
                except OSError:
                    pass
        if f is None:
            try:
                f = ImageFont.load_default(size)
            except TypeError:
                f = ImageFont.load_default()
        _FONTS[size] = f
    return _FONTS[size]


def _density(hist, floor=0.2, gamma=0.45):
    """Counts -> brightness 0..1. A gamma keeps sparse pixels visible; any occupied bin gets at least `floor`."""
    nz = hist[hist > 0]
    if nz.size == 0:
        return np.zeros_like(hist, dtype=np.float32)
    ref = max(float(np.percentile(nz[::max(1, nz.size // 20000)], 99.5)), 1e-9)
    b = np.clip(hist / ref, 0.0, 1.0) ** gamma
    return np.where(hist > 0, np.maximum(b, floor), 0.0).astype(np.float32)


def _level_frame(plot, title, ml=44, mr=44, mt=22, mb=8, codes=True, gridlines=None):
    """Put a level plot (rows = 100 % at top .. 0 % at bottom) into a frame with % labels left and 10-bit codes right."""
    ph, pw = plot.shape[:2]
    W, H = pw + ml + mr, ph + mt + mb
    canvas = Image.new('RGB', (W, H), BG)
    d = ImageDraw.Draw(canvas)
    f = font(12)
    lines = gridlines if gridlines is not None else range(0, 101, 10)
    for p in lines:
        yy = mt + int(round((1 - p / 100.0) * (ph - 1)))
        d.line([(ml, yy), (ml + pw - 1, yy)], fill=GRID_HI if p in (0, 50, 100) else GRID)
        d.text((ml - 6, yy), '%d' % p, fill=TEXT, font=f, anchor='rm')
        if codes:
            d.text((ml + pw + 5, yy), '%d' % round(code10(p / 100.0)), fill=(160, 160, 170), font=f, anchor='lm')
    for p in (2, 98):   # crush / clip warning lines
        yy = mt + int(round((1 - p / 100.0) * (ph - 1)))
        for x in range(ml, ml + pw, 8):
            d.line([(x, yy), (min(x + 3, ml + pw - 1), yy)], fill=(150, 60, 60))
    base = np.asarray(canvas).copy()
    region = base[mt:mt + ph, ml:ml + pw].astype(np.float32)
    base[mt:mt + ph, ml:ml + pw] = np.maximum(region, plot.astype(np.float32)).astype(np.uint8)
    canvas = Image.fromarray(base)
    d = ImageDraw.Draw(canvas)
    d.text((ml, 4), title, fill=TEXT, font=font(13))
    d.text((ml - 6, 4), '%', fill=(160, 160, 170), font=f, anchor='ra')
    if codes:
        d.text((ml + pw + 5, 4), '10b', fill=(160, 160, 170), font=f)
    d.rectangle([ml - 1, mt - 1, ml + pw, mt + ph], outline=GRID_HI)
    return np.asarray(canvas)


def _plot_width(w, max_w=1280):
    k = max(1, int(math.ceil(w / max_w)))
    return k, w // k


# ---------------------------------------------------------------------------------------------------------------------
# 1 / 2. waveform and parade


def _column_hist(chan, xs, pw, ph, weights):
    rows = np.clip(np.rint((1.0 - chan) * (ph - 1)), 0, ph - 1).astype(np.int32)
    idx = (rows * pw + xs).ravel()
    return np.bincount(idx, weights=None if weights is None else weights.ravel(), minlength=ph * pw).reshape(ph, pw)


def render_waveform(img, mask=None, height=400, rgb_overlay=False, codes=True, title=None):
    """Luma waveform: x = picture column (column-accurate; pictures wider than 1280 px are binned by an integer factor,
    which is stated in the title), y = Y' 0..100 %. Brightness = pixel density with gamma 0.45."""
    h, w = img.shape[:2]
    k, pw = _plot_width(w)
    img = img[:, :pw * k]
    xs = np.broadcast_to((np.arange(pw * k) // k)[None, :], (h, pw * k))
    wt = _weights(img, mask)
    wt = None if wt is None else wt[:, :pw * k]
    if rgb_overlay:
        plot = np.zeros((height, pw, 3), np.float32)
        for c in range(3):
            plot[..., c] = _density(_column_hist(img[..., c], xs, pw, height, wt)) * 255
    else:
        b = _density(_column_hist(luma(img), xs, pw, height, wt))
        plot = b[..., None] * np.array([200, 255, 200], np.float32)
    t = title or ('Waveform Y\' (BT.709)%s%s' % (' + RGB' if rgb_overlay else '', '' if k == 1 else '  [1 px = %d columns]' % k))
    if rgb_overlay:
        t = title or ('RGB overlay waveform%s' % ('' if k == 1 else '  [1 px = %d columns]' % k))
    return _level_frame(plot.astype(np.uint8), t, codes=codes)


def render_parade(img, mask=None, height=400, width=None, title=None):
    """RGB parade: R, G, B waveforms side by side, each compressed horizontally to a third of the plot width."""
    h, w = img.shape[:2]
    pw_total = width or min(w, 1200)
    pw = pw_total // 3
    xs = np.broadcast_to(np.minimum((np.arange(w) * pw) // w, pw - 1)[None, :], (h, w))
    wt = _weights(img, mask)
    cols = [(255, 90, 90), (90, 255, 90), (110, 140, 255)]
    gap = 6
    plot = np.zeros((height, pw * 3 + gap * 2, 3), np.float32)
    for c in range(3):
        b = _density(_column_hist(img[..., c], xs, pw, height, wt))
        x0 = c * (pw + gap)
        plot[:, x0:x0 + pw] = b[..., None] * np.array(cols[c], np.float32)
    out = _level_frame(plot.astype(np.uint8), title or 'RGB parade (R | G | B)', codes=True)
    return out


def measure_waveform(img, mask=None):
    """What one reads off a waveform: the floor, the ceiling and the bulk of the trace, overall and per picture
    third (left / centre / right), for luma and each channel."""
    wt = _weights(img, mask)
    y = luma(img)
    out = {}
    for name, ch in (('Y', y), ('R', img[..., 0]), ('G', img[..., 1]), ('B', img[..., 2])):
        p = _wpct(ch.ravel(), None if wt is None else wt.ravel(), [0.5, 50, 99.5]) * 100
        out[name] = {'floor_pct': p[0], 'median_pct': p[1], 'ceiling_pct': p[2]}
    w = img.shape[1]
    thirds = {}
    for i, nm in enumerate(('left', 'centre', 'right')):
        sl = slice(i * w // 3, (i + 1) * w // 3)
        ww = None if wt is None else wt[:, sl].ravel()
        if ww is not None and ww.sum() <= 0:
            continue
        p = _wpct(y[:, sl].ravel(), ww, [0.5, 50, 99.5]) * 100
        thirds[nm] = {'floor_pct': p[0], 'median_pct': p[1], 'ceiling_pct': p[2]}
    out['Y_by_third'] = thirds
    # parade balance: the per-channel floor / median / ceiling differences (R-G, B-G) in % - a cast shows as an offset
    out['parade_offsets_pct'] = {lvl: {'R-G': out['R'][lvl] - out['G'][lvl], 'B-G': out['B'][lvl] - out['G'][lvl]}
                                 for lvl in ('floor_pct', 'median_pct', 'ceiling_pct')}
    return _r(out, 2)


# ---------------------------------------------------------------------------------------------------------------------
# 3. vectorscope

VS_HALF = 0.55   # Cb / Cr value at the edge of the plot at zoom 1


def _vs_xy(cb, cr, size, zoom):
    s = (size - 1) / 2.0
    return s + cb * zoom / VS_HALF * s, s - cr * zoom / VS_HALF * s


def luma_band_weights(y, band):
    """Smooth luminance bands on Y': shadows (full below 15 %, gone at 40 %), highlights (from 55 %, full at 80 %),
    mid-tones the remainder. Smoothstep transitions."""
    def ss(a, b, x):
        t = np.clip((x - a) / (b - a), 0.0, 1.0)
        return t * t * (3 - 2 * t)
    sh = 1.0 - ss(0.15, 0.40, y)
    hi = ss(0.55, 0.80, y)
    if band in (None, 'all'):
        return None
    if band == 'shadows':
        return sh
    if band == 'highlights':
        return hi
    if band in ('mids', 'midtones', 'mid-tones'):
        return np.clip(1.0 - sh - hi, 0.0, 1.0)
    raise ValueError('band must be shadows, mids or highlights')


def auto_zoom(cb, cr, w=None):
    """Largest of 1x, 2x, 4x at which the p99 chroma radius still fits inside 90 % of the plot (8x is available by hand,
    but on 8-bit sources it shows the quantisation starburst more than the picture)."""
    p99 = float(_wpct(np.hypot(cb, cr).ravel(), None if w is None else w.ravel(), [99])[0])
    z = 1
    for zz in (2, 4):
        if math.isfinite(p99) and p99 * zz <= 0.9 * VS_HALF:
            z = zz
    return z


def render_vectorscope(img, mask=None, size=540, zoom=1, hue_colour=False, band=None, title=None):
    """zoom: 1, 2, 4 (8) or 'auto' (auto_zoom from the p99 radius). Targets that fall outside the plot at higher zoom
    are shown as labelled arrows on the edge, in their direction."""
    y, cb, cr = ycbcr(img)
    wt = _weights(img, mask)
    bw = luma_band_weights(y, band)
    if bw is not None:
        wt = bw if wt is None else wt * bw
    if zoom == 'auto':
        zoom = auto_zoom(cb, cr, wt)
    px, py = _vs_xy(cb, cr, size, zoom)
    ix, iy = np.rint(px).astype(np.int32), np.rint(py).astype(np.int32)
    ok = (ix >= 0) & (ix < size) & (iy >= 0) & (iy < size)
    if wt is not None:
        ok &= wt > 1e-4
    idx = (iy[ok] * size + ix[ok])
    ww = None if wt is None else wt[ok]
    hist = np.bincount(idx, weights=ww, minlength=size * size).reshape(size, size)
    b = _density(hist, floor=0.25, gamma=0.4)
    # a 3x3 dilation so that isolated colours (flat patches, single bars) remain visible as dots
    bp = np.pad(b, 1)
    b = np.maximum(b, 0.7 * np.max([bp[i:i + size, j:j + size] for i in range(3) for j in range(3)], 0))
    if hue_colour:
        col = np.zeros((size * size, 3))
        for c in range(3):
            col[:, c] = np.bincount(idx, weights=img[..., c][ok] * (1 if ww is None else ww), minlength=size * size)
        col = col.reshape(size, size, 3) / np.maximum(hist, 1e-9)[..., None]
        cp = np.pad(col, ((1, 1), (1, 1), (0, 0)))
        col = np.max([cp[i:i + size, j:j + size] for i in range(3) for j in range(3)], 0)
        col = col / np.maximum(col.max(-1, keepdims=True), 1e-6)
        plot = b[..., None] * col * 255
    else:
        plot = b[..., None] * np.array([200, 255, 200])
    canvas = Image.new('RGB', (size, size + 24), BG)
    d = ImageDraw.Draw(canvas)
    off = 24
    s = (size - 1) / 2.0
    f = font(12)

    def P(cb_, cr_):
        x_, y_ = _vs_xy(cb_, cr_, size, zoom)
        return x_, y_ + off
    # axes and rings (rings at Cb/Cr radius 0.1 .. 0.5)
    d.line([(0, s + off), (size, s + off)], fill=GRID)
    d.line([(s, off), (s, size + off)], fill=GRID)
    for rr in (0.1, 0.2, 0.3, 0.4, 0.5):
        rp = rr * zoom / VS_HALF * s
        if rp < s * 1.5:
            d.ellipse([s - rp, s - rp + off, s + rp, s + rp + off], outline=GRID if rr != 0.5 else GRID_HI)
            if rp < s * 0.97:   # chroma-radius label on the 320 deg diagonal, clear of the axis edge arrows
                ca, sa = math.cos(math.radians(320)), math.sin(math.radians(320))
                d.text((s + rp * ca + 2, s + off - rp * sa + 1), 'r=%.2f' % rr, fill=(130, 130, 140), font=font(10))
    # skin-tone line
    a = math.radians(SKIN_TONE_ANGLE_DEG)
    d.line([P(0, 0), P(0.6 * math.cos(a), 0.6 * math.sin(a))], fill=(230, 170, 120), width=1)
    lx, ly = P(0.33 / zoom * math.cos(a), 0.33 / zoom * math.sin(a))
    d.text((lx - 4, ly - 4), 'skin %.1f°' % SKIN_TONE_ANGLE_DEG, fill=(230, 170, 120), font=f, anchor='rb')
    # targets: 75 % boxes (+-3 deg, +-5 % radius) and 100 % small crosses
    t75, t100 = bar_targets(0.75), bar_targets(1.0)
    for k_, (cb_, cr_) in t75.items():
        r0 = math.hypot(cb_, cr_)
        a0 = math.atan2(cr_, cb_)
        pts = []
        for rr, aa in ((r0 * (1 - BOX_RAD), a0 - math.radians(BOX_DEG)), (r0 * (1 + BOX_RAD), a0 - math.radians(BOX_DEG)),
                       (r0 * (1 + BOX_RAD), a0 + math.radians(BOX_DEG)), (r0 * (1 - BOX_RAD), a0 + math.radians(BOX_DEG))):
            pts.append(P(rr * math.cos(aa), rr * math.sin(aa)))
        d.polygon(pts, outline=(200, 200, 90))
        c100 = P(*t100[k_])
        d.line([(c100[0] - 4, c100[1]), (c100[0] + 4, c100[1])], fill=(140, 140, 150))
        d.line([(c100[0], c100[1] - 4), (c100[0], c100[1] + 4)], fill=(140, 140, 150))
        lab_r = r0 * 1.22
        if lab_r * zoom / VS_HALF > 0.97:
            # off scale: an arrow on the edge pointing toward the target, labelled
            e = 0.93 * VS_HALF / zoom
            tip, tail = P(e * math.cos(a0), e * math.sin(a0)), P(0.84 * VS_HALF / zoom * math.cos(a0), 0.84 * VS_HALF / zoom * math.sin(a0))
            d.line([tail, tip], fill=(200, 200, 90), width=2)
            ux, uy = tip[0] - tail[0], tip[1] - tail[1]
            nrm = max(math.hypot(ux, uy), 1e-6)
            ux, uy = ux / nrm, uy / nrm
            d.polygon([tip, (tip[0] - 7 * ux - 4 * uy, tip[1] - 7 * uy + 4 * ux), (tip[0] - 7 * ux + 4 * uy, tip[1] - 7 * uy - 4 * ux)],
                      fill=(200, 200, 90))
            lx, ly = P(0.76 * VS_HALF / zoom * math.cos(a0), 0.76 * VS_HALF / zoom * math.sin(a0))
            d.text((lx, ly), k_ + '>', fill=(220, 220, 120), font=font(13), anchor='mm')
        else:
            lx, ly = P(lab_r * math.cos(a0), lab_r * math.sin(a0))
            d.text((lx, ly), k_, fill=(220, 220, 120), font=font(13), anchor='mm')
    base = np.asarray(canvas).astype(np.float32)
    base[off:, :] = np.maximum(base[off:, :], plot)
    canvas = Image.fromarray(base.astype(np.uint8))
    d = ImageDraw.Draw(canvas)
    t = title or 'Vectorscope Cb/Cr BT.709  zoom %dx%s%s' % (zoom, '' if band in (None, 'all') else '  [%s]' % band,
                                                            '  hue' if hue_colour else '')
    d.text((6, 4), t, fill=TEXT, font=font(13))
    d.text((size - 6, s + off - 3), 'Cb+', fill=(150, 150, 160), font=f, anchor='rb')
    d.text((s + 4, off + 2), 'Cr+', fill=(150, 150, 160), font=f)
    return np.asarray(canvas)


SECTOR_NAMES = ('R', 'Yl', 'G', 'Cy', 'B', 'Mg')


def measure_vectorscope(img, mask=None, band=None):
    """Numbers off the vectorscope (Cb/Cr units, -0.5..0.5; angles in degrees from +Cb, counter-clockwise).
    centre_of_mass: the mean (Cb, Cr) of all pixels = centre of the trace; a cast moves it off the origin.
    chroma_weighted_mean: sum(|c| c) / sum(|c|): the direction in which the saturated part of the picture leans.
    sector_energy: share of total chroma (sum of |c|) per bar colour, each pixel going to the NEAREST BT.709 100 % bar
    angle (R 102.9, Mg 49.7, B 354.8, Cy 282.9, G 229.7, Yl 174.8 deg: the sectors are unequal, and an orange / skin
    colour is split at 138.8 deg between R and Yl, so 150 deg counts as Yl); skin_line_energy_pm10deg is the share within +-10 deg of the skin line."""
    y, cb, cr = ycbcr(img)
    wt = _weights(img, mask)
    bw = luma_band_weights(y, band)
    if bw is not None:
        wt = bw if wt is None else wt * bw
    cb, cr = cb.ravel(), cr.ravel()
    w = np.ones_like(cb) if wt is None else wt.ravel()
    sw = w.sum()
    if sw <= 0:
        return {'pixels': 0}
    r = np.hypot(cb, cr)
    ang = vector_angle(cb, cr)
    mcb, mcr = (w * cb).sum() / sw, (w * cr).sum() / sw
    wr = w * r
    swr = max(wr.sum(), 1e-12)
    ccb, ccr = (wr * cb).sum() / swr, (wr * cr).sum() / swr
    t = bar_targets(1.0)
    centres = {k: float(vector_angle(*t[k])) for k in SECTOR_NAMES}
    # assign each pixel to the nearest target angle
    da_all = np.stack([np.abs((ang - centres[k] + 180.0) % 360.0 - 180.0) for k in SECTOR_NAMES])
    near = np.argmin(da_all, 0)
    energy = np.bincount(near, weights=wr, minlength=6) / swr
    dskin = np.abs((ang - SKIN_TONE_ANGLE_DEG + 180.0) % 360.0 - 180.0)
    rp = _wpct(r, w, [50, 90, 99, 99.9])
    return _r({
        'pixels': float(sw),
        'centre_of_mass': {'cb': mcb, 'cr': mcr, 'magnitude': math.hypot(mcb, mcr), 'angle_deg': float(vector_angle(mcb, mcr))},
        'chroma_weighted_mean': {'cb': ccb, 'cr': ccr, 'magnitude': math.hypot(ccb, ccr), 'angle_deg': float(vector_angle(ccb, ccr))},
        'mean_chroma': float((w * r).sum() / sw),
        'radius_pct': {'p50': rp[0], 'p90': rp[1], 'p99': rp[2], 'p99.9': rp[3]},
        'max_radius': float(r[w > 0].max()),
        'sector_energy': {k: float(e) for k, e in zip(SECTOR_NAMES, energy)},
        'skin_line_energy_pm10deg': float((wr * (dskin <= 10)).sum() / swr),
        'skin_line_deg': SKIN_TONE_ANGLE_DEG,
        'units': 'Cb/Cr (BT.709), radius_pct are percentiles of the chroma radius sqrt(Cb^2+Cr^2) (0.5 = edge of gamut for B/R)',
    }, 4)


# ---------------------------------------------------------------------------------------------------------------------
# 4. histograms


def measure_histograms(img, mask=None, bins=256):
    wt = _weights(img, mask)
    w = None if wt is None else wt.ravel()
    tot = float(img.shape[0] * img.shape[1] if w is None else w.sum())
    out = {}
    for name, ch in (('Y', luma(img)), ('R', img[..., 0]), ('G', img[..., 1]), ('B', img[..., 2])):
        v = ch.ravel()
        ww = np.ones_like(v) if w is None else w
        out[name] = {'clipped_share': float(ww[v >= 254.5 / 255].sum() / tot), 'crushed_share': float(ww[v <= 0.5 / 255].sum() / tot),
                     'mean_pct': float((ww * v).sum() / tot * 100)}
    return _r(out, 5)


def render_histograms(img, mask=None, width=900, height=150):
    """Luma and R, G, B histograms (log-ish vertical scale: sqrt of the count), with clip / crush counters."""
    wt = _weights(img, mask)
    w = None if wt is None else wt.ravel()
    m = measure_histograms(img, mask)
    panels = []
    for name, ch, col in (('Y\'', luma(img), (230, 230, 230)), ('R', img[..., 0], (255, 90, 90)), ('G', img[..., 1], (90, 255, 90)),
                          ('B', img[..., 2], (110, 140, 255))):
        h, _ = np.histogram(ch.ravel(), bins=width, range=(0, 1), weights=w)
        h = np.sqrt(h / max(h.max(), 1e-9))
        canvas = Image.new('RGB', (width + 50, height + 22), BG)
        d = ImageDraw.Draw(canvas)
        for p in range(0, 101, 10):
            x = 40 + int(p / 100 * (width - 1))
            d.line([(x, 20), (x, 20 + height)], fill=GRID)
            d.text((x, 20 + height), '', fill=TEXT)
        for x in range(width):
            if h[x] > 0:
                d.line([(40 + x, 20 + height - 1), (40 + x, 20 + height - 1 - int(h[x] * (height - 2)))], fill=col)
        key = name.strip("'") if name != "Y'" else 'Y'
        d.text((4, 3), '%s  clipped %.3f%%  crushed %.3f%%  mean %.1f%%' % (name, m[key]['clipped_share'] * 100,
                                                                         m[key]['crushed_share'] * 100, m[key]['mean_pct']), fill=TEXT, font=font(12))
        panels.append(np.asarray(canvas))
    axis = Image.new('RGB', (width + 50, 16), BG)
    d = ImageDraw.Draw(axis)
    for p in range(0, 101, 10):
        d.text((40 + int(p / 100 * (width - 1)), 1), '%d' % p, fill=TEXT, font=font(11), anchor='ma')
    panels.append(np.asarray(axis))
    return np.concatenate(panels, 0)


# ---------------------------------------------------------------------------------------------------------------------
# 5. tonal-zone balance

NEUTRAL_RADIUS = 0.05   # Cb/Cr radius below which a pixel counts as "low saturation" (about 10 % of the 75 % bar radius x2)


_DECODE_LUT = (np.linspace(0.0, 1.0, 16385) ** 2.4).astype(np.float32)


def _decode24(img):
    """BT.1886 (gamma 2.4) decode through a 16385-entry table (linear interpolation, error < 1e-7)."""
    x = np.clip(img, 0.0, 1.0).astype(np.float32) * 16384.0
    i = np.minimum(x.astype(np.int32), 16383)
    f = x - i
    return _DECODE_LUT[i] * (1 - f) + _DECODE_LUT[i + 1] * f


def _lab(img):
    """Rec.709 code values -> CIELAB (D65), float32."""
    lin = _decode24(img)
    m = np.array([[0.4124564, 0.3575761, 0.1804375], [0.2126729, 0.7151522, 0.0721750], [0.0193339, 0.1191920, 0.9503041]], np.float32)
    xyz = lin @ m.T / np.array([0.95047, 1.0, 1.08883], np.float32)
    f = np.where(xyz > (6 / 29) ** 3, np.cbrt(xyz), xyz / (3 * (6 / 29) ** 2) + 4 / 29)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


# named directions on the vectorscope for describing small casts (degrees from +Cb; R, Yl, G, Cy, B, Mg are the BT.709
# bar angles, the others lie between them; "orange" is close to the skin-tone line)
CAST_DIRECTIONS = [('red', 103.0), ('orange', 140.0), ('yellow', 175.0), ('yellow-green', 205.0), ('green', 230.0),
                   ('teal', 257.0), ('cyan', 283.0), ('azure', 320.0), ('blue', 355.0), ('purple', 22.0), ('magenta', 50.0),
                   ('pink', 77.0)]


def _cast_name(cb, cr):
    """Name a small (Cb, Cr) offset by the nearest named direction, plus warm (Cb < 0) / cool."""
    if math.hypot(cb, cr) < 0.002:
        return 'neutral'
    a = float(vector_angle(cb, cr))
    best = min(CAST_DIRECTIONS, key=lambda d: abs((a - d[1] + 180) % 360 - 180))[0]
    return '%s (%s, %.0f deg)' % (best, 'warm' if cb < 0 else 'cool', a)


ORIGIN_PREFERENCE = 5.0  # the cluster around the frame's median must be this much heavier to beat the one at the origin
MAX_CAST_RADIUS = 0.15   # the neutral cluster is searched for within this Cb/Cr radius of the origin


def neutral_selection(cb, cr, w, radius=NEUTRAL_RADIUS, max_cast=MAX_CAST_RADIUS, iters=8):
    """Find the 'neutral' pixels RELATIVE TO THE FRAME'S OWN CHROMA CENTRE (round-2 fix: an absolute radius around the
    origin drops the greys as soon as a strong cast pushes them past it).
    Mean shift from two seeds, the origin and the weighted median (Cb, Cr) of the low-chroma candidates (radius <
    max_cast); the origin cluster wins unless the median cluster is ORIGIN_PREFERENCE x heavier. Each step keeps pixels within
    `radius` of the current centre, recompute the weighted mean, repeat until it moves < 1e-5. Returns
    (selection weights, centre cb, centre cr, flags list). Flags: 'cast exceeds neutral radius' when the centre lies
    beyond `radius` from the origin (an absolute selection would have failed), 'few neutral pixels' when < 5 % of the
    candidate weight is kept (the band may contain no greys: the reading is then the dominant low-chroma colour)."""
    full = np.asarray(w, np.float32) * (np.hypot(cb, cr) < max_cast)
    sc = float(full.sum())
    if sc <= 0:
        return full, None, None, ['no low-chroma pixels']
    keep = np.flatnonzero(full.ravel() > 0)      # work on the candidates only (speed)
    cand, ccb_v, ccr_v = full.ravel()[keep], cb.ravel()[keep], cr.ravel()[keep]
    seeds = [(0.0, 0.0), (float(_wpct(ccb_v, cand, [50])[0]), float(_wpct(ccr_v, cand, [50])[0]))]
    r2 = radius * radius
    found = []
    for ccb, ccr in seeds:
        for _ in range(iters):
            sel = cand * (((ccb_v - ccb) ** 2 + (ccr_v - ccr) ** 2) < r2)
            s = float(sel.sum())
            if s <= 0:
                break
            ncb, ncr = float((sel * ccb_v).sum() / s), float((sel * ccr_v).sum() / s)
            moved = math.hypot(ncb - ccb, ncr - ccr)
            ccb, ccr = ncb, ncr
            if moved < 1e-5:
                break
        sel = cand * (((ccb_v - ccb) ** 2 + (ccr_v - ccr) ** 2) < r2)
        s = float(sel.sum())
        found.append((s, sel, ccb, ccr))
    # the origin-seeded cluster wins unless the other one is more than ORIGIN_PREFERENCE times heavier: a frame full of
    # foliage or sky (a low-chroma but coloured majority) must not be read as a cast while real greys exist
    o, m_ = found[0], found[-1]
    _, sel1, ccb, ccr = m_ if (len(found) > 1 and m_[0] > ORIGIN_PREFERENCE * max(o[0], 1e-9)) else o
    sel = np.zeros(full.size, np.float32)
    sel[keep] = sel1
    sel = sel.reshape(full.shape)
    flags = []
    if math.hypot(ccb, ccr) > radius:
        flags.append('cast exceeds neutral radius')   # or: the band holds no greys and this is its dominant colour
    if float(sel.sum()) < 0.05 * sc:
        flags.append('few neutral pixels')
    return sel, ccb, ccr, flags


def measure_tonal_balance(img, mask=None, neutral_radius=NEUTRAL_RADIUS):
    """Per smooth luminance band (shadows / mid-tones / highlights, see luma_band_weights): the weighted mean (Cb, Cr) and
    CIELAB (a*, b*) of LOW-saturation pixels, excluding clipped and crushed pixels. Low saturation means within
    neutral_radius of the band's own neutral centre (neutral_selection, mean shift), so strong casts are measured, not
    dropped. A neutral grade gives values near 0 in every band; a cast confined to one zone shows only there.
    Note: the bands are smooth (overlapping) weights, so a cast confined to a narrow luminance range reads diluted by
    the neutral pixels of the same band (a cast in 20-80 % Y' only reads ~85-90 % of its size in 'mids')."""
    wt = _weights(img, mask)
    img = img[::2, ::2]      # means over a quarter of the pixels (every second row and column)
    wt = None if wt is None else wt[::2, ::2]
    y, cb, cr = ycbcr(img)
    valid = ((y > 0.02) & (img.max(-1) < 0.995)).astype(np.float32) * (1.0 if wt is None else wt)
    lab = _lab(img)
    out = {}
    for band in ('shadows', 'mids', 'highlights'):
        bw = luma_band_weights(y, band) * valid
        w, ccb, ccr, flags = neutral_selection(cb, cr, bw, neutral_radius)
        sw = float(w.sum())
        if sw < 50:
            out[band] = {'pixels': sw, 'cb': None, 'cr': None, 'a': None, 'b': None, 'cast': 'too few neutral pixels',
                         'flags': flags}
            continue
        mcb, mcr = float((w * cb).sum() / sw), float((w * cr).sum() / sw)
        out[band] = {'pixels': sw, 'share_of_band': sw / max(float(bw.sum()), 1e-9),
                     'cb': mcb, 'cr': mcr, 'a': float((w * lab[..., 1]).sum() / sw), 'b': float((w * lab[..., 2]).sum() / sw),
                     'mean_Y_pct': float((w * y).sum() / sw * 100), 'cast': _cast_name(mcb, mcr), 'flags': flags}
    out['neutral_radius'] = neutral_radius
    out['neutral_selection'] = 'mean shift around the band chroma centre (radius %.3f, search < %.2f)' % (neutral_radius, MAX_CAST_RADIUS)
    return _r(out, 4)


# ---------------------------------------------------------------------------------------------------------------------
# 6. false colour

# (upper bound in % of Y', colour or None = keep the picture as grey, label)
FALSE_COLOUR_SCALE = [
    (2.0, (120, 0, 160), '<2 crushed'),
    (10.0, (20, 40, 200), '2-10 black detail'),
    (20.0, (0, 140, 200), '10-20 deep shadow'),
    (35.0, None, '20-35'),
    (42.0, (40, 180, 60), '35-42 mid grey (18% card ~38%)'),
    (52.0, None, '42-52'),
    (62.0, (240, 140, 170), '52-62 skin (typical key)'),
    (80.0, None, '62-80'),
    (92.0, (230, 220, 40), '80-92 bright'),
    (98.0, (250, 140, 20), '92-98 near clip'),
    (100.01, (230, 20, 20), '>=98 clipping'),
]


def render_false_colour(img, zebras=True, gamut=True, key=True, mask=None):
    """Picture recoloured by luminance zone (FALSE_COLOUR_SCALE; zones marked None show the picture's luma in grey),
    with diagonal zebras on pixels where any channel is clipped (>= 99.5 %) [white stripes] or Y' is crushed
    (< 1 %) [purple stripes], and a gamut-excursion overlay [magenta stripes]: pixels with a channel pinned at 0 or 1
    while Y' is between 5 and 95 % (the colour has hit the Rec.709 gamut boundary), or any value outside 0..1 if the
    input is unclipped float."""
    y = luma(np.clip(img, 0, 1))
    pct = y * 100
    g = (np.clip(y, 0, 1) * 0.8 * 255)[..., None].repeat(3, -1)
    out = g.copy()
    lo = -1.0
    for hi, col, _ in FALSE_COLOUR_SCALE:
        m = (pct >= lo) & (pct < hi)
        if col is not None:
            out[m] = col
        lo = hi
    h, w = y.shape
    yy, xx = np.mgrid[0:h, 0:w]
    stripe = ((xx + yy) // 4) % 2 == 0
    if zebras:
        out[(img.max(-1) >= 0.995) & stripe] = (255, 255, 255)
        out[(y < 0.01) & ~stripe] = (200, 80, 255)
    if gamut:
        exc = ((img.min(-1) <= 0.002) | (img.max(-1) >= 0.998)) & (y > 0.05) & (y < 0.95)
        exc |= (img.min(-1) < 0) | (img.max(-1) > 1)
        out[exc & (((xx - yy) // 3) % 2 == 0)] = (255, 0, 255)
    if mask is not None:   # outside the mask: the plain picture, darkened, so the measured region stands out
        mw = np.clip(_weights(img, mask), 0, 1)[..., None]
        out = out * mw + (np.clip(img, 0, 1) * 255 * 0.35) * (1 - mw)
    pic = out.astype(np.uint8)
    if not key:
        return pic
    kh = 22
    f = font(11)
    dd = ImageDraw.Draw(Image.new('RGB', (1, 1)))
    items = FALSE_COLOUR_SCALE + [(0, (255, 255, 255), 'zebra: clip'), (0, (255, 0, 255), 'gamut edge')]
    nrows, x = 1, 4
    for _, _, lab in items:
        tw = dd.textlength(lab, font=f) + 28
        if x + tw > w:
            x, nrows = 4, nrows + 1
        x += tw
    canvas = Image.new('RGB', (w, h + kh * nrows + 4), BG)
    canvas.paste(Image.fromarray(pic), (0, 0))
    d = ImageDraw.Draw(canvas)
    x = 4
    f = font(11)
    row = 0
    for hi, col, lab in FALSE_COLOUR_SCALE + [(0, (255, 255, 255), 'zebra: clip'), (0, (255, 0, 255), 'gamut edge')]:
        c = col or (110, 110, 110)
        tw = d.textlength(lab, font=f) + 22
        if x + tw > w:
            x, row = 4, row + 1
        yy0 = h + 4 + row * kh
        d.rectangle([x, yy0, x + 12, yy0 + 12], fill=c)
        d.text((x + 16, yy0), lab, fill=TEXT, font=f)
        x += tw + 6
    return np.asarray(canvas)


def measure_false_colour(img, mask=None):
    """Share of the picture in each false-colour zone, plus clip / crush / gamut-edge shares."""
    wt = _weights(img, mask)
    y = luma(np.clip(img, 0, 1)) * 100
    w = np.ones_like(y) if wt is None else wt
    tot = float(w.sum())
    zones, lo = {}, -1.0
    for hi, _, lab in FALSE_COLOUR_SCALE:
        zones[lab] = float(w[(y >= lo) & (y < hi)].sum() / tot)
        lo = hi
    exc = ((img.min(-1) <= 0.002) | (img.max(-1) >= 0.998)) & (y > 5) & (y < 95)
    return _r({'zones': zones, 'any_channel_clipped_share': float(w[img.max(-1) >= 0.995].sum() / tot),
               'crushed_share': float(w[y < 1].sum() / tot), 'gamut_edge_share': float(w[exc].sum() / tot)}, 5)


# ---------------------------------------------------------------------------------------------------------------------
# 7. hue distribution and tint versus luminance

# OkLCh hue sectors (degrees, start of sector); measured OkLab hues of reference colours:
# sRGB red 29, orange (1, .5, 0) 58, yellow 110, green 142, cyan 195, blue 264, purple (.5, 0, 1) 293, magenta 328.
HUE_SECTORS = [('red', 0.0), ('orange', 45.0), ('yellow', 85.0), ('green', 125.0), ('cyan', 170.0), ('blue', 230.0),
               ('purple', 280.0), ('magenta', 312.0), ('red', 350.0)]


def oklab(img):
    """Rec.709 code values -> OkLab (Ottosson 2020) of the linear display colour."""
    lin = _decode24(img)
    m1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
                   [0.0883024619, 0.2817188376, 0.6299787005]], np.float32)
    m2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
                   [0.0259040371, 0.7827717662, -0.8086757660]], np.float32)
    return np.cbrt(lin @ m1.T) @ m2.T


def hue_sector_name(h):
    name = 'red'
    for n, start in HUE_SECTORS:
        if h >= start:
            name = n
    return name


def measure_hue(img, mask=None, bins=72, neutral_radius=0.02, tint_bands=10):
    """Chroma-weighted histogram of OkLCh hue (5-degree bins) and the share of total OkLab chroma per named sector;
    'tint versus luminance': mean (Cb, Cr) of near-neutral pixels (radius < neutral_radius... measured on Cb/Cr, x1000
    in the output) in ten Y' bands. Together these describe a look: where the colour is, and how the neutrals are tinted
    from the blacks to the whites (e.g. teal shadows / warm highlights)."""
    wt = _weights(img, mask)
    # statistics on every second pixel in each direction (a quarter of the pixels): plenty for a distribution
    img = img[::2, ::2]
    wt = None if wt is None else wt[::2, ::2]
    lab = oklab(img)
    c = np.hypot(lab[..., 1], lab[..., 2])
    h = np.degrees(np.arctan2(lab[..., 2], lab[..., 1])) % 360.0
    w = c if wt is None else c * wt
    tot = max(float(w.sum()), 1e-12)
    hist = np.bincount(np.minimum((h / 360.0 * bins).astype(np.int32), bins - 1).ravel(), weights=w.ravel(), minlength=bins) / tot
    sectors = {}
    edges = [s for _, s in HUE_SECTORS] + [360.0]
    for i, (n, s) in enumerate(HUE_SECTORS):
        sectors[n] = sectors.get(n, 0.0) + float(w[(h >= s) & (h < edges[i + 1])].sum() / tot)
    y, cb, cr = ycbcr(img)
    r = np.hypot(cb, cr)
    base = np.ones_like(y) if wt is None else wt.astype(np.float32)
    tint = []
    for i in range(tint_bands):
        inb = base * ((y >= i / tint_bands) & (y < (i + 1) / tint_bands + (1e-6 if i == tint_bands - 1 else 0)))
        # near-neutral = within 0.05 of the band's own neutral centre (see neutral_selection), not of the origin
        m = neutral_selection(cb, cr, inb, NEUTRAL_RADIUS)[0] if float(inb.sum()) >= 30 else inb * 0
        n = float(m.sum())
        if n < 30:
            tint.append({'band_pct': [i * 100 // tint_bands, (i + 1) * 100 // tint_bands], 'pixels': n, 'cb_x1000': None, 'cr_x1000': None})
        else:
            tint.append({'band_pct': [i * 100 // tint_bands, (i + 1) * 100 // tint_bands], 'pixels': n,
                         'cb_x1000': float((m * cb).sum() / n * 1000), 'cr_x1000': float((m * cr).sum() / n * 1000)})
    pw = None if wt is None else wt.ravel()
    mean_c = float(w.sum() / (c.size if wt is None else max(wt.sum(), 1e-9)))
    dom = int(np.argmax(hist))
    return _r({'oklch_mean_chroma': mean_c, 'hue_hist_5deg': [float(v) for v in hist],
               'dominant_hue_deg': (dom + 0.5) * 360.0 / bins, 'dominant_sector': hue_sector_name((dom + 0.5) * 360.0 / bins),
               'sector_share': sectors, 'tint_vs_luma': tint, 'p95_oklch_chroma': float(_wpct(c.ravel(), pw, [95])[0])}, 4)


def render_hue(img, mask=None, width=900, height=260):
    """Chroma-weighted hue histogram as coloured bars (OkLCh hue 0..360) above a tint-versus-luminance strip."""
    m = measure_hue(img, mask)
    hist = np.array(m['hue_hist_5deg'])
    canvas = Image.new('RGB', (width, height), BG)
    d = ImageDraw.Draw(canvas)
    d.text((6, 4), 'Hue distribution (OkLCh, chroma-weighted)  dominant: %s' % m['dominant_sector'], fill=TEXT, font=font(13))
    x0, x1, top, bot = 40, width - 10, 26, 150
    for hh in range(0, 361, 45):
        x = x0 + hh / 360 * (x1 - x0)
        d.line([(x, top), (x, bot)], fill=GRID)
        d.text((x, bot + 2), '%d' % hh, fill=TEXT, font=font(10), anchor='ma')
    mx = max(hist.max(), 1e-9)
    bw = (x1 - x0) / len(hist)
    for i, v in enumerate(hist):
        hh = math.radians((i + 0.5) * 5)
        lab = np.array([[[0.72, 0.12 * math.cos(hh), 0.12 * math.sin(hh)]]], np.float32)
        col = _oklab_to_code(lab)[0, 0]
        hgt = (v / mx) * (bot - top)
        d.rectangle([x0 + i * bw, bot - hgt, x0 + (i + 1) * bw - 1, bot], fill=tuple(int(c * 255) for c in col))
    txt = '  '.join('%s %.0f%%' % (k, v * 100) for k, v in m['sector_share'].items())
    d.text((6, bot + 16), txt, fill=TEXT, font=font(11))
    # tint vs luma strip
    ty = bot + 36
    d.text((6, ty), 'tint of neutrals vs Y\' (0..100 %)', fill=TEXT, font=font(11))
    sw = (x1 - x0) / 10
    for i, b in enumerate(m['tint_vs_luma']):
        if b['cb_x1000'] is None:
            col = (40, 40, 40)
        else:
            yv = (i + 0.5) / 10
            cb, cr = b['cb_x1000'] / 1000 * 4, b['cr_x1000'] / 1000 * 4   # x4 exaggerated for visibility
            rgb = np.clip([yv + 1.5748 * cr, yv - 0.1873 * cb - 0.4681 * cr, yv + 1.8556 * cb], 0, 1)
            col = tuple(int(c * 255) for c in rgb)
        d.rectangle([x0 + i * sw, ty + 16, x0 + (i + 1) * sw - 2, ty + 46], fill=col)
        if b['cb_x1000'] is not None:
            d.text((x0 + i * sw + 2, ty + 48), '%+.0f/%+.0f' % (b['cb_x1000'], b['cr_x1000']), fill=TEXT, font=font(9))
    return np.asarray(canvas)


def _oklab_to_code(lab):
    m2i = np.linalg.inv(np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
                                  [0.0259040371, 0.7827717662, -0.8086757660]]))
    m1i = np.linalg.inv(np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
                                  [0.0883024619, 0.2817188376, 0.6299787005]]))
    lin = (lab @ m2i.T) ** 3 @ m1i.T
    return np.clip(lin, 0, 1) ** (1 / 2.4)


# ---------------------------------------------------------------------------------------------------------------------
# 8. level statistics

PCTS = [0.1, 1, 5, 25, 50, 75, 95, 99, 99.9]


def _box3(a):
    p = np.pad(a, 1, mode='edge')
    return sum(p[i:i + a.shape[0], j:j + a.shape[1]] for i in range(3) for j in range(3)) / 9.0


def _boxn(a, n):
    """Separable box blur of odd size n (edge padding; sums of shifted slices, float32)."""
    r = n // 2
    h, w = a.shape
    p = np.pad(a.astype(np.float32), ((0, 0), (r, r)), mode='edge')
    acc = p[:, 0:w].copy()
    for k in range(1, n):
        acc += p[:, k:k + w]
    p = np.pad(acc, ((r, r), (0, 0)), mode='edge')
    acc = p[0:h].copy()
    for k in range(1, n):
        acc += p[k:k + h]
    return acc / float(n * n)


def measure_levels(img, mask=None):
    """Luma percentiles (% and 10-bit video codes), crush / clip shares, saturation, noise and banding risk.

    noise: Immerkaer (1996) fast noise variance estimate: sigma = sqrt(pi/2) / 6 * mean |Y' * N| with the 3x3 kernel
    N = [1 -2 1; -2 4 -2; 1 -2 1], evaluated on pixels whose local structure is weak (the 50 % of pixels with the
    lowest 5x5 gradient energy in the band) so that texture is not counted as noise. Bands: shadows Y' 5..25 %,
    mid-tones 30..70 %. Reported in % of Y' and in 10-bit codes.
    banding (indicative heuristic): smooth_gradient_share = share of the picture that is a slow smooth gradient
    (reported separately, it is NOT a defect by itself). risk is based on evidence of steps inside those areas:
    flat_neighbour_share (equal horizontal neighbours), mean_plateau_px = 1/(1-flat) and median_step_10bit.
    high: smooth > 10 %, plateaus >= ~7 px (flat >= 0.85) and steps >= 2 10-bit codes; medium: smooth > 5 %,
    flat >= 0.75, steps >= 1.5 codes; otherwise low."""
    wt = _weights(img, mask)
    y = luma(img).astype(np.float32)
    w = None if wt is None else wt.ravel()
    p = _wpct(y.ravel(), w, PCTS)
    ww = np.ones(y.size, np.float32) if w is None else w
    tot = float(ww.sum())
    _, cb, cr = ycbcr(img)
    sat = np.hypot(cb, cr).ravel()
    sp = _wpct(sat, w, [50, 95, 99])
    # noise
    pad = np.pad(y, 1, mode='edge')
    lap = (pad[:-2, :-2] + pad[:-2, 2:] + pad[2:, :-2] + pad[2:, 2:]) - 2 * (pad[:-2, 1:-1] + pad[2:, 1:-1] + pad[1:-1, :-2] + pad[1:-1, 2:]) + 4 * y
    sp3 = np.pad(_boxn(y, 5), 2, mode='edge')   # structure from a smoothed picture, so that noise does not select itself
    struct = _boxn(np.abs(sp3[2:-2, 4:] - sp3[2:-2, :-4]) + np.abs(sp3[4:, 2:-2] - sp3[:-4, 2:-2]), 5)
    noise = {}
    m_all = np.ones_like(y, bool) if wt is None else wt > 0.5
    for name, lo, hi in (('shadows', 0.05, 0.25), ('mids', 0.30, 0.70)):
        sel = m_all & (y >= lo) & (y < hi)
        n = int(sel.sum())
        if n < 500:
            noise[name] = {'pixels': n, 'sigma_pct': None, 'sigma_10bit': None}
            continue
        st = struct[sel]
        flat = st <= np.percentile(st, 50)
        sigma = math.sqrt(math.pi / 2) / 6.0 * float(np.abs(lap[sel][flat]).mean())
        noise[name] = {'pixels': n, 'sigma_pct': sigma * 100, 'sigma_10bit': sigma * 876}
    # banding
    big = _boxn(y, 15)
    bp = np.pad(big, 1, mode='edge')
    ggrad = np.hypot(bp[1:-1, 2:] - bp[1:-1, :-2], bp[2:, 1:-1] - bp[:-2, 1:-1]) / 2
    hp = y - _box3(y)
    smooth = m_all & (ggrad > 0.02 / 255) & (ggrad < 1.5 / 255) & (_boxn(np.abs(hp), 5) < 2.0 / 255) & (y > 0.03) & (y < 0.97)
    sm_share = float(smooth.sum() / max(int(m_all.sum()), 1))   # share of the measured (masked) area
    if smooth.sum() > 500:
        sig_s = math.sqrt(math.pi / 2) / 6.0 * float(np.abs(lap[smooth]).mean())
        steps = sig_s * 255
    else:
        sig_s, steps = None, None
    # direct evidence of steps: horizontal neighbour differences inside the smooth regions
    if smooth.sum() > 500:
        dx = np.abs(np.diff(y, axis=1))[smooth[:, 1:] & smooth[:, :-1]]
        flat_share = float((dx < 1e-6).mean())
        nzs = dx[dx >= 1e-6]
        step10 = float(np.median(nzs) * 876) if nzs.size else None
    else:
        flat_share, step10 = None, None
    # Risk needs EVIDENCE OF STEPS, not smoothness alone (a clean float ramp is smooth but has no steps). Visible
    # banding = wide plateaus of identical values separated by steps of at least ~1.5-2 10-bit codes. The mean plateau
    # width along rows is about 1 / (1 - flat_neighbour_share): noise-dithered 8-bit material flickers between codes
    # (plateaus of 2-4 px, invisible), true contour bands are >= ~7 px wide.
    plateau_px = None if flat_share is None else 1.0 / max(1.0 - flat_share, 1e-3)
    if flat_share is None or step10 is None or sm_share < 0.02:
        risk = 'low'
    elif sm_share > 0.10 and flat_share >= 0.85 and step10 >= 2.0:
        risk = 'high'
    elif sm_share > 0.05 and flat_share >= 0.75 and step10 >= 1.5:
        risk = 'medium'
    else:
        risk = 'low'
    return _r({
        'luma_pct': {str(q): v * 100 for q, v in zip(PCTS, p)},
        'luma_10bit': {str(q): code10(v) for q, v in zip(PCTS, p)},
        'below_2pct_share': float(ww[y.ravel() < 0.02].sum() / tot),
        'above_98pct_share': float(ww[y.ravel() > 0.98].sum() / tot),
        'mean_luma_pct': float((ww * y.ravel()).sum() / tot * 100),
        'saturation': {'mean': float((ww * sat).sum() / tot), 'p50': sp[0], 'p95': sp[1], 'p99': sp[2],
                       'units': 'Cb/Cr chroma radius'},
        'noise': noise,
        'banding': {'smooth_gradient_share': sm_share, 'noise_in_smooth_8bit_steps': steps, 'flat_neighbour_share': flat_share,
                    'median_step_10bit': step10, 'mean_plateau_px': plateau_px, 'risk': risk,
                    'note': 'indicative heuristic: risk needs plateaus AND steps inside smooth areas'},
    }, 4)


# ---------------------------------------------------------------------------------------------------------------------
# 9. scope sheet

def _to_u8(img):
    return (np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8)


MAX_ANALYSIS_WIDTH = 1920   # measure_all
SHEET_MAX_WIDTH = 960        # scope_sheet (and the --only stack): an agent calls it hundreds of times


def prepare(img, mask=None, max_width=MAX_ANALYSIS_WIDTH):
    """Entry sanitising for the sheet / measure_all: non-finite values (NaN, inf) are replaced by 0 (and counted), and
    pictures wider than max_width are box-averaged by an integer factor (a 3840 px frame -> 1920 px) so that a sheet
    stays fast. Returns (img, mask, info dict for the JSON). Note: decimation averages noise down (sigma / factor) and
    softens single-pixel clipping; info['decimation'] says when it happened (pass max_width=None to measure at full size)."""
    img = np.asarray(img, dtype=np.float32)
    info = {'nonfinite_pixels': 0, 'decimation': 1}
    bad = ~np.isfinite(img)
    if bad.any():
        info['nonfinite_pixels'] = int(bad.any(-1).sum())
        img = np.where(bad, 0.0, img).astype(np.float32)
    if mask is not None:
        mask = np.nan_to_num(np.asarray(mask, np.float32), nan=0.0, posinf=1.0, neginf=0.0)
        if mask.shape != img.shape[:2]:
            raise ValueError('mask shape %s does not match the picture %s' % (mask.shape, img.shape[:2]))
        if float(mask.sum()) <= 0:
            raise ValueError('the mask selects no pixels')
    if max_width and img.shape[1] > max_width:
        f = int(math.ceil(img.shape[1] / max_width))
        h, w = (img.shape[0] // f) * f, (img.shape[1] // f) * f
        def boxdown(a):   # sum of f*f strided views: much faster than reshape(...).mean over two axes
            acc = np.zeros((h // f, w // f) + a.shape[2:], np.float32)
            for i in range(f):
                for j in range(f):
                    acc += a[i:h:f, j:w:f]
            return acc / float(f * f)
        img = boxdown(img)
        if mask is not None:
            mask = boxdown(mask)
        info['decimation'] = f
    return img, mask, info


def measure_all(img, mask=None, max_width=MAX_ANALYSIS_WIDTH):
    img, mask, info = prepare(img, mask, max_width)
    return {'levels': measure_levels(img, mask), 'waveform': measure_waveform(img, mask), 'vectorscope': measure_vectorscope(img, mask),
            'histograms': measure_histograms(img, mask), 'tonal_balance': measure_tonal_balance(img, mask),
            'false_colour': measure_false_colour(img, mask), 'hue': measure_hue(img, mask), 'analysis': info}


def _fit(a, w=None, h=None):
    im = Image.fromarray(a)
    if w and im.width != w:
        im = im.resize((w, max(1, int(round(im.height * w / im.width)))), Image.BILINEAR)
    if h and im.height > h:
        im = im.resize((max(1, int(round(im.width * h / im.height))), h), Image.BILINEAR)
    return np.asarray(im)


def _nan_none(x):
    if isinstance(x, dict):
        return {k: _nan_none(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_nan_none(v) for v in x]
    return float('nan') if x is None else x


def _numbers_text(m):
    m = _nan_none(m)   # a missing reading prints as nan instead of crashing the sheet
    L, V, T, H = m['levels'], m['vectorscope'], m['tonal_balance'], m['hue']
    lp = L['luma_pct']
    lines = [
        'Y\' %%   p0.1 %.1f p1 %.1f p5 %.1f p50 %.1f p95 %.1f p99 %.1f p99.9 %.1f' % (
            lp['0.1'], lp['1'], lp['5'], lp['50'], lp['95'], lp['99'], lp['99.9']),
        '10-bit  p1 %.0f  p50 %.0f  p99 %.0f   <2%%: %.2f%%  >98%%: %.2f%%  mean %.1f%%' % (
            L['luma_10bit']['1'], L['luma_10bit']['50'], L['luma_10bit']['99'], L['below_2pct_share'] * 100, L['above_98pct_share'] * 100,
            L['mean_luma_pct']),
        'CLIP    any ch %.2f%%   R %.2f  G %.2f  B %.2f %%' % (m['false_colour']['any_channel_clipped_share'] * 100,
                                                              m['histograms']['R']['clipped_share'] * 100, m['histograms']['G']['clipped_share'] * 100,
                                                              m['histograms']['B']['clipped_share'] * 100),
        'VECTOR  centre Cb %+.4f Cr %+.4f  |%.4f| @ %.0f°' % (
            V['centre_of_mass']['cb'], V['centre_of_mass']['cr'], V['centre_of_mass']['magnitude'], V['centre_of_mass']['angle_deg']),
        '        chroma mean %.3f  p99 %.3f  skin-line ±10° %.0f%%' % (V['mean_chroma'], V['radius_pct']['p99'],
                                                                  V['skin_line_energy_pm10deg'] * 100),
    ]
    for band in ('shadows', 'mids', 'highlights'):
        b = T[band]
        if b.get('cb') is None or b['cb'] != b['cb']:
            lines.append('NEUTRAL %-10s  too few neutral pixels' % band)
        else:
            lines.append('NEUTRAL %-6s Cb %+.4f Cr %+.4f a* %+.1f b* %+.1f %s' % (band[:6], b['cb'], b['cr'], b['a'], b['b'], b['cast'].split(' (')[0])
                         + (' [strong cast or no greys: check picture]' if 'cast exceeds neutral radius' in (b.get('flags') or []) else ''))
    n = L['noise']
    nz = '  '.join('%s %s' % (k, '-' if v['sigma_10bit'] is None else '%.1f' % v['sigma_10bit']) for k, v in n.items())
    lines.append('NOISE   sigma 10-bit codes: %s' % nz)
    an = m.get('analysis', {})
    if an.get('nonfinite_pixels') or an.get('decimation', 1) > 1:
        lines.append('INPUT   non-finite pixels %d (set to 0), analysed at 1/%d size' % (an.get('nonfinite_pixels', 0), an.get('decimation', 1)))
    _b = L['banding']
    lines.append('BANDING risk %s (indicative; smooth area %.0f%%, plateaus %s px, step %s 10-bit codes)' % (
        _b['risk'], _b['smooth_gradient_share'] * 100,
        '-' if _b.get('mean_plateau_px') is None else '%.1f' % _b['mean_plateau_px'],
        '-' if _b.get('median_step_10bit') is None else '%.1f' % _b['median_step_10bit']))
    lines.append('HUE     ' + '  '.join('%s %.0f' % (k, v * 100) for k, v in H['sector_share'].items() if v >= 0.005) + '  %')
    return lines


def scope_sheet(img, mask=None, title='', only=None, roi_box=None, vs_zoom='auto', max_width=SHEET_MAX_WIDTH):
    """Composed sheet: title, picture, waveform, vectorscope, parade, key numbers (and false colour / histograms /
    hue when requested in `only`). The vectorscope zoom is chosen from the p99 chroma radius unless vs_zoom is given.
    Returns (RGB uint8 image, numbers dict)."""
    want = set(only or ('picture', 'waveform', 'vectorscope', 'parade', 'numbers'))
    t0 = time.perf_counter()
    img, mask, info = prepare(img, mask, max_width)
    m = measure_all(img, mask, None)
    m['analysis'] = info
    _, _cb, _cr = ycbcr(img[::4, ::4])
    vz = auto_zoom(_cb, _cr, None if mask is None else mask[::4, ::4]) if vs_zoom == 'auto' else vs_zoom
    m['vectorscope']['sheet_zoom'] = vz
    W = 1500
    blocks = []
    head = Image.new('RGB', (W, 30), (30, 30, 36))
    ImageDraw.Draw(head).text((8, 6), title, fill=(240, 240, 240), font=font(16))
    blocks.append(np.asarray(head))
    row = []
    if 'picture' in want:
        pic = _to_u8(img)
        pic = _fit(pic, w=940 if 'vectorscope' in want else W)
        pic = _fit(pic, h=560)
        row.append(pic)
    if 'vectorscope' in want:
        row.append(render_vectorscope(img, mask, size=520, zoom=vz, hue_colour=True))
    if row:
        blocks.append(_hstack(row, W))
    row = []
    if 'waveform' in want:
        row.append(_fit(render_waveform(img, mask, height=360), w=940 if ('numbers' in want) else W))
    if 'numbers' in want:
        row.append(_text_panel(_numbers_text(m), W - (940 if 'waveform' in want else 0), 380))
    if row:
        blocks.append(_hstack(row, W))
    if 'parade' in want:
        blocks.append(_hstack([_fit(render_parade(img, mask, height=300, width=1380), w=W)], W))
    if 'falsecolour' in want or 'false_colour' in want:
        blocks.append(_hstack([_fit(render_false_colour(img, mask=mask), w=W)], W))
    if 'histograms' in want:
        blocks.append(_hstack([render_histograms(img, mask, width=1400, height=110)], W))
    if 'hue' in want:
        blocks.append(_hstack([render_hue(img, mask, width=W)], W))
    sheet = np.concatenate(blocks, 0)
    m['timing_s'] = round(time.perf_counter() - t0, 3)
    return sheet, m


def _hstack(parts, W):
    h = max(p.shape[0] for p in parts)
    out = np.full((h, W, 3), BG, np.uint8)
    x = 0
    for p in parts:
        w = min(p.shape[1], W - x)
        out[:p.shape[0], x:x + w] = p[:, :w]
        x += w + 6
    return out


def _text_panel(lines, w, h):
    im = Image.new('RGB', (w, h), BG)
    d = ImageDraw.Draw(im)
    f = font(12)
    y = 8
    for ln in lines:
        # wrap long lines
        while ln:
            n = len(ln)
            while d.textlength(ln[:n], font=f) > w - 12 and n > 10:
                n -= 1
            if n < len(ln) and ' ' in ln[10:n]:   # break at a word boundary
                n = ln.rindex(' ', 10, n)
            d.text((6, y), ln[:n], fill=TEXT, font=f)
            ln = ('        ' + ln[n:].lstrip()) if n < len(ln) else ''
            y += 17
    return np.asarray(im)


RENDERERS = {
    'waveform': lambda img, mask: render_waveform(img, mask),
    'waveform_rgb': lambda img, mask: render_waveform(img, mask, rgb_overlay=True),
    'parade': lambda img, mask: render_parade(img, mask),
    'vectorscope': lambda img, mask: render_vectorscope(img, mask, hue_colour=True),
    'vectorscope2x': lambda img, mask: render_vectorscope(img, mask, zoom=2, hue_colour=True),
    'vectorscope4x': lambda img, mask: render_vectorscope(img, mask, zoom=4, hue_colour=True),
    'vectorscope_shadows': lambda img, mask: render_vectorscope(img, mask, zoom=2, band='shadows'),
    'vectorscope_mids': lambda img, mask: render_vectorscope(img, mask, zoom=2, band='mids'),
    'vectorscope_highlights': lambda img, mask: render_vectorscope(img, mask, zoom=2, band='highlights'),
    'histograms': lambda img, mask: render_histograms(img, mask),
    'falsecolour': lambda img, mask: render_false_colour(img, mask=mask),
    'vectorscope_auto': lambda img, mask: render_vectorscope(img, mask, zoom='auto', hue_colour=True),
    'hue': lambda img, mask: render_hue(img, mask),
}
MEASURES = {'waveform': measure_waveform, 'parade': measure_waveform, 'vectorscope': measure_vectorscope, 'histograms': measure_histograms,
            'tonal': measure_tonal_balance, 'falsecolour': measure_false_colour, 'hue': measure_hue, 'levels': measure_levels}


# ---------------------------------------------------------------------------------------------------------------------
# command line


def load_input(a):
    """Returns (picture, description)."""
    src = a.input
    if a.grade:
        if not a.cache:
            sys.exit('--grade needs --cache DIR (the analysis cache with frames_log/<clip>/)')
        g = json.load(open(a.grade))
        grades = g.get('grades', g)
        gid = a.clip or os.path.basename(src).split('.')[0]
        if gid not in grades:
            sys.exit('grade id %r not in %s; available: %s' % (gid, a.grade, ', '.join(sorted(grades))))
        grade = grades[gid]
        if not os.path.isdir(os.path.join(a.cache, 'frames_log', gid.split('@')[0])):
            sys.exit('no cached log frames for %s under %s/frames_log' % (gid.split('@')[0], a.cache))
        clip = gid.split('@')[0]
        sq = 1.0
        if a.squeeze:
            sq = float(json.load(open(a.squeeze)).get(clip, 1.0))
        img = graded_frame(a.cache, clip, a.time or 0.0, grade, sq)
        return img, '%s @ %.0f s  grade %s%s' % (clip, round(a.time or 0.0), gid, '  (de-squeezed %.1fx)' % sq if sq > 1.01 else '')
    ext = os.path.splitext(src)[1].lower()
    if ext in ('.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp'):
        return load_image(src), os.path.basename(src)
    if not os.path.exists(src):
        sys.exit('input not found: %s (for a clip id, give --grade and --cache)' % src)
    return grab_frame(src, a.time or 0.0, a.width or None), '%s @ %.3f s' % (os.path.basename(src), a.time or 0.0)


def main(argv=None):
    ap = argparse.ArgumentParser(description='Scopes for the AI colourist: writes PREFIX.png (scope sheet or the selected '
                                             'instruments stacked) and PREFIX.json (numbers).')
    ap.add_argument('input', help='PNG / JPEG (Rec.709 code values), video file, or a clip id with --grade')
    ap.add_argument('--time', type=float, default=None, help='seconds (video or cached clip)')
    ap.add_argument('--width', type=int, default=960, help='scale grabbed video frames to this width (default 960; 0 = native, '
                                                           'which is analysed at 1/2 size above 1920 px)')
    ap.add_argument('--grade', help='grades JSON: the cached log frame of --clip goes through this grade')
    ap.add_argument('--clip', help='grade id (clip id, or "C0087@2"); default: input basename')
    ap.add_argument('--cache', help='analysis cache dir (frames_log/<clip>/NNNNN.jpg)')
    ap.add_argument('--squeeze', help='JSON {clip: squeeze} for anamorphic de-squeeze')
    ap.add_argument('--roi', help='x,y,w,h in PIXELS: crop before measuring')
    ap.add_argument('--roi-frac', help='x,y,w,h as FRACTIONS 0..1 of the picture: crop before measuring')
    ap.add_argument('--mask', help='measure inside a mask: a grey PNG (white = inside) or boxes:x,y,w,h[;...] normalised '
                                   '(e.g. Vision face boxes); applied after --roi')
    ap.add_argument('--only', help='comma list: picture,waveform,waveform_rgb,parade,vectorscope,vectorscope2x,vectorscope4x,'
                                   'vectorscope_shadows/_mids/_highlights,histograms,falsecolour,hue,numbers (default: the sheet)')
    ap.add_argument('--out', required=True, help='output prefix')
    a = ap.parse_args(argv)
    t0 = time.perf_counter()
    img, desc = load_input(a)
    t_load = time.perf_counter() - t0
    for spec, frac in ((a.roi, False), (a.roi_frac, True)):
        if spec:
            roi = tuple(float(v) for v in spec.split(','))
            if len(roi) != 4:
                sys.exit('ROI needs four numbers x,y,w,h')
            img = crop_roi(img, roi, frac=frac)
            desc += '  ROI%s %s' % (' (fraction)' if frac else '', spec)
    mask = None
    if a.mask:
        mask = load_mask(a.mask, img.shape)
        desc += '  mask %s' % (a.mask if a.mask.startswith('boxes:') else os.path.basename(a.mask))
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    t1 = time.perf_counter()
    only = [s.strip() for s in a.only.split(',')] if a.only else None
    sheet_keys = {'picture', 'waveform', 'vectorscope', 'parade', 'numbers', 'falsecolour', 'histograms', 'hue'}
    if only is None or set(only) <= sheet_keys:
        png, nums = scope_sheet(img, mask, title=desc, only=only)
    else:
        size0 = img.shape
        img, mask, info = prepare(img, mask, SHEET_MAX_WIDTH)
        parts = []
        bad = [k for k in only if k not in RENDERERS and k not in ('picture', 'numbers')]
        if bad:
            sys.exit('unknown instrument(s) %s; known: picture, numbers, %s' % (', '.join(bad), ', '.join(RENDERERS)))
        for k in only:
            if k == 'picture':
                parts.append(_to_u8(img))
            elif k in RENDERERS:
                parts.append(RENDERERS[k](img, mask))
            elif k != 'numbers':
                sys.exit('unknown instrument %s' % k)
        W = max(p.shape[1] for p in parts)
        png = np.concatenate([np.pad(p, ((0, 6), (0, W - p.shape[1]), (0, 0))) for p in parts], 0)
        nums = measure_all(img, mask, None)
        nums['analysis'] = info
        img = np.empty(size0)
    nums['input'] = desc
    nums['size'] = [int(img.shape[1]), int(img.shape[0])]
    nums['timing_s'] = {'load': round(t_load, 3), 'scopes': round(time.perf_counter() - t1, 3)}
    Image.fromarray(png).save(a.out + '.png', compress_level=1)
    with open(a.out + '.json', 'w') as f:
        json.dump(nums, f, indent=1)
    print(a.out + '.png', a.out + '.json', nums['timing_s'])


if __name__ == '__main__':
    main()
