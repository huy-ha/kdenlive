# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Skin-tone instrument of the AI colourist.

Where is skin?  Apple Vision (vision/vision_scan.swift, on-device) finds faces and their landmarks in the cached frames;
this module turns each face into a skin mask (inside the face outline, minus eyes, brows, lips, nostrils, speculars,
shadow terminators and everything outside the dominant chromaticity cluster) and measures it after a grade.

Nothing here identifies anybody: faces are never matched or clustered by identity and no personal attribute is inferred.
Consistency is judged on distributions of measured pixel colours (per scene, per shot, face against its own surround).

Commands
  skin.py scan    --clips C0077,C0078 | --all   [--out SCANDIR] [--tiles]
  skin.py measure --clip C0077 --grades GRADES.json [--scan SCANDIR] [--frames 5,6,7] [--overlays DIR]
  skin.py report  --edl EDL.json --grades GRADES.json --out DIR [--scan SCANDIR] [--overlays]
  skin.py selftest

Conventions: display pictures are Rec.709 / BT.1886 code values 0..1; vectorscope angles counter-clockwise from +Cb
(Cb right, Cr up); 'percent' = Y' x 100.  Only numpy, PIL and the standard library are used.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import warnings

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import colorsci as cs  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SCRATCH = os.environ.get('AUTOEDIT_SCRATCH', os.path.expanduser('~/.cache/kdenlive-autoedit'))
CACHE = os.environ.get('AUTOEDIT_CACHE', os.path.join(SCRATCH, 'cache'))
DEFAULT_SCAN = os.environ.get('SKIN_SCAN', os.path.join(SCRATCH, 'colorist', 'skin', 'scan'))
DEFAULT_SQUEEZE = os.path.join(SCRATCH, 'demo', 'squeeze.json')
VISION_SRC = os.path.join(HERE, 'vision', 'vision_scan.swift')
VISION_BIN = os.path.join(HERE, 'vision', 'build', 'vision_scan')
CANVAS_ASPECT = 16.0 / 9.0
FRAME_W, FRAME_H = 960, 540

# ---------------------------------------------------------------------------------------------------------------------
# the skin-tone line ("I line", flesh line) of the BT.709 vectorscope.
# Taken from scopes.py (SKIN_TONE_LINE_DEG) when that module exists.  The fallback repeats scopes.py's reasoning: 123 deg
# is the GRATICULE CONVENTION that component scopes draw (33 deg from +Cr towards -Cb), and measured skin lands within a
# few degrees of it (about 123..125 deg).  It is NOT the NTSC I axis transformed into BT.709 Cb/Cr: that axis lies near
# 130.5 deg (scopes.SKIN_TONE_I_AXIS_DEG, reference only) and would pull skin towards orange.
try:
    from scopes import SKIN_TONE_LINE_DEG as SKIN_LINE_DEG  # type: ignore  # noqa: E402
    SKIN_LINE_SOURCE = 'scopes.py'
except Exception:  # pragma: no cover - depends on the parallel module
    SKIN_LINE_DEG = 123.0
    SKIN_LINE_SOURCE = 'skin.py fallback (graticule convention 123 deg; same value and reasoning as scopes.py)'

# the part of the vectorscope where skin can plausibly be after a sane grade (used only to choose between colour
# clusters inside a face outline and to mark a face implausible, never to judge a grade)
SKIN_WEDGE = (60.0, 200.0)

# flag thresholds (scene comparison); deliberately printed into every report
TH = {'hue_deg': 4.0, 'line_deg': 12.0, 'stops': 0.5, 'chroma_lo': 0.7, 'chroma_hi': 1.4, 'stability_deg': 4.0}

# ---------------------------------------------------------------------------------------------------------------------
# colour helpers on display code values


def ycbcr(code):
    r, g, b = code[..., 0], code[..., 1], code[..., 2]
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return y, (b - y) / 1.8556, (r - y) / 1.5748


def vec_angle(cb, cr):
    return np.degrees(np.arctan2(cr, cb)) % 360.0


def wrap180(d):
    return (np.asarray(d) + 180.0) % 360.0 - 180.0


M_OK1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
                  [0.0883024619, 0.2817188376, 0.6299787005]])
M_OK2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
                  [0.0259040371, 0.7827717662, -0.8086757660]])


def oklab_from_code(code):
    lin = cs.bt1886_decode(code)
    lms = np.cbrt(np.maximum(lin @ M_OK1.T, 0.0))
    return lms @ M_OK2.T


def lab_from_code(code):
    return cs.rec709_code_to_lab(code)


# ---------------------------------------------------------------------------------------------------------------------
# frames in the final picture geometry (anamorphic de-squeeze and crop exactly as render.py)


class SkinError(Exception):
    """A user error (missing file, unknown clip or grade id): the command line prints it as one line."""


def load_json(p, default=None):
    if p and os.path.exists(p):
        with open(p) as f:
            return json.load(f)
    return default


_SQUEEZE = None


def squeeze_of(clip):
    global _SQUEEZE
    if _SQUEEZE is None:
        _SQUEEZE = load_json(os.environ.get('SKIN_SQUEEZE', DEFAULT_SQUEEZE), {}) or {}
    return float(_SQUEEZE.get(clip, 1.0))


def to_display_geometry(im, sq, size=(FRAME_W, FRAME_H)):
    """PIL image as stored -> final frame geometry (de-squeezed, cropped to 16:9, resized to `size`)."""
    w, h = im.size
    true_aspect = w * sq / h
    if true_aspect > CANVAS_ASPECT + 1e-3:
        cw = int(round(h * CANVAS_ASPECT / sq / 2)) * 2
        im = im.crop(((w - cw) // 2, 0, (w - cw) // 2 + cw, h))
    elif true_aspect < CANVAS_ASPECT - 1e-3:
        ch = int(round(w * sq / CANVAS_ASPECT / 2)) * 2
        im = im.crop((0, (h - ch) // 2, w, (h - ch) // 2 + ch))
    if im.size != tuple(size):
        im = im.resize(size, Image.LANCZOS)
    return im


def frame_path(clip, n, kind='log'):
    return os.path.join(CACHE, 'frames_%s' % kind, clip, '%05d.jpg' % n)


def load_log_frame(clip, n, size=(FRAME_W, FRAME_H)):
    """Camera code values (S-Log3 as recorded, full range) in final geometry, float H x W x 3."""
    im = Image.open(frame_path(clip, n, 'log')).convert('RGB')
    return np.asarray(to_display_geometry(im, squeeze_of(clip), size), dtype=np.float64) / 255.0


# ---------------------------------------------------------------------------------------------------------------------
# Vision scan


def ensure_vision_binary():
    if os.path.exists(VISION_BIN) and os.path.getmtime(VISION_BIN) >= os.path.getmtime(VISION_SRC):
        return VISION_BIN
    os.makedirs(os.path.dirname(VISION_BIN), exist_ok=True)
    subprocess.run(['swiftc', '-O', '-swift-version', '5', '-target', 'arm64-apple-macos15.0', VISION_SRC, '-o', VISION_BIN],
                   check=True)
    return VISION_BIN


def all_clips():
    return sorted(d for d in os.listdir(os.path.join(CACHE, 'frames_log')) if d.startswith('C'))


def scan(clips, out=DEFAULT_SCAN, force=False, tiles=False, jobs=4):
    """Run Vision (faces, landmarks, capture quality, person matte) over the cached frames of `clips` in final geometry.
    Detection runs on the cached preview-LUT frames (contrast helps the detector); measurement never uses them.
    Writes out/<clip>.json (list of frame records) and out/masks/<clip>/NNNNN.png."""
    for c in clips:
        check_clip(c)
    binp = ensure_vision_binary()
    todo = [c for c in clips if force or not os.path.exists(os.path.join(out, '%s.json' % c))]
    if not todo:
        return []
    prep = os.path.join(out, '_frames')
    for c in todo:
        d = os.path.join(prep, c)
        os.makedirs(d, exist_ok=True)
        src = os.path.join(CACHE, 'frames_709', c)
        for fn in sorted(os.listdir(src)):
            if fn.endswith('.jpg') and not os.path.exists(os.path.join(d, fn)):
                im = Image.open(os.path.join(src, fn)).convert('RGB')
                to_display_geometry(im, squeeze_of(c)).save(os.path.join(d, fn), quality=95)
    raw = os.path.join(out, '_raw_%d.jsonl' % os.getpid())
    reqs = 'face,quality,lmpoints,personseg'
    cmd = [binp, '--frames', prep, '--clips', ','.join(todo), '--out', raw, '--requests', reqs,
           '--mask-dir', os.path.join(out, 'masks'), '--jobs', str(jobs)]
    if tiles:
        cmd += ['--tiles', '2x2']
    subprocess.run(cmd, check=True)
    per = {c: [] for c in todo}
    with open(raw) as f:
        for line in f:
            r = json.loads(line)
            if r.get('clip') in per:
                per[r['clip']].append(r)
    for c, recs in per.items():
        recs.sort(key=lambda r: r['file'])
        with open(os.path.join(out, '%s.json' % c), 'w') as f:
            json.dump({'clip': c, 'squeeze': squeeze_of(c), 'geometry': [FRAME_W, FRAME_H], 'frames': recs}, f)
    os.remove(raw)
    return todo


def load_scan(clip, scan_dir=DEFAULT_SCAN):
    d = load_json(os.path.join(scan_dir, '%s.json' % clip))
    if d is None:
        raise SystemExit('no Vision scan for %s in %s: run  skin.py scan --clips %s --out %s' % (clip, scan_dir, clip, scan_dir))
    return d


def frame_number(rec):
    return int(os.path.splitext(rec['file'])[0])


def faces_of(rec):
    """Faces of a frame record; tile-pass faces that do not overlap a main face are added without landmarks."""
    faces = [dict(f) for f in rec.get('faces', [])]
    for tf in rec.get('tile_faces', []) or []:
        b = tf['box'] if isinstance(tf, dict) else tf
        if all(_iou(b, f['box']) < 0.3 for f in faces):
            faces.append({'box': b, 'conf': tf.get('conf', 0.5) if isinstance(tf, dict) else 0.5, 'tile': True})
    return faces


def _iou(a, b):
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    i = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    return i / max(1e-9, a[2] * a[3] + b[2] * b[3] - i)


# ---------------------------------------------------------------------------------------------------------------------
# skin masks


def _hull(p):
    p = sorted(set(map(tuple, np.round(np.asarray(p, float), 3))))
    if len(p) < 3:
        return p
    cross = lambda o, a, b: (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lo, up = [], []
    for q in p:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], q) <= 0:
            lo.pop()
        lo.append(q)
    for q in reversed(p):
        while len(up) >= 2 and cross(up[-2], up[-1], q) <= 0:
            up.pop()
        up.append(q)
    return lo[:-1] + up[:-1]


def _poly(size, pts, grow=0):
    im = Image.new('L', size, 0)
    if len(pts) >= 3:
        ImageDraw.Draw(im).polygon([tuple(map(float, q)) for q in pts], fill=255)
    elif len(pts) >= 1:
        x, y = pts[0]
        ImageDraw.Draw(im).ellipse((x - 1, y - 1, x + 1, y + 1), fill=255)
    if grow > 0:
        im = _morph(im, grow, ImageFilter.MaxFilter)
    return im


def _morph(im, r, filt):
    r = int(r)
    while r > 0:
        k = min(r, 4)
        im = im.filter(filt(2 * k + 1))
        r -= k
    return im


def landmarks_valid(face):
    """False for a collapsed constellation (all points in one place / outside the face box)."""
    pts = np.asarray([q for v in ((face.get('landmarks') or {}).get('points') or {}).values() for q in v], float).reshape(-1, 2)
    if len(pts) < 10:
        return False
    x, y, w, h = face['box']
    inside = (pts[:, 0] >= x - 0.5 * w) & (pts[:, 0] <= x + 1.5 * w) & (pts[:, 1] >= y - 0.5 * h) & (pts[:, 1] <= y + 1.5 * h)
    return inside.mean() >= 0.9 and np.ptp(pts[:, 0]) >= 0.2 * w


def geometric_mask(face, size, jitter=(0.0, 0.0), roi=None):
    """Candidate skin region of one face from its landmarks (or a cheek patch when there are none / the face is tiny).
    Returns (mask bool array, info dict).  `jitter` shifts the geometry (fraction of the face box) for stability tests.
    `roi` = (x0, y0, x1, y1): draw on that crop of the frame only (same pixels as cropping the full-frame mask, faster)."""
    W, H = size
    ox, oy = (roi[0], roi[1]) if roi is not None else (0, 0)
    csz = (roi[2] - roi[0], roi[3] - roi[1]) if roi is not None else size
    bx, by, bw, bh = face['box']
    jx, jy = jitter[0] * bw * W, jitter[1] * bh * H
    fw = bw * W
    lm = (face.get('landmarks') or {}).get('points') or {}
    yaw = abs(float(face.get('yaw') or 0.0))
    info = {'face_px': round(fw, 1), 'yaw': face.get('yaw'), 'roll': face.get('roll'), 'pitch': face.get('pitch'),
            'quality': face.get('quality'), 'detector_conf': face.get('conf')}
    P = lambda k: np.asarray(lm.get(k, []), float).reshape(-1, 2) * [W, H] + [jx - ox, jy - oy]
    if lm and fw >= 28 and len(lm.get('contour', [])) >= 5 and landmarks_valid(face):
        contour, lb, rb = P('contour'), P('left_eyebrow'), P('right_eyebrow')
        lips, le, re, nose = P('outer_lips'), P('left_eye'), P('right_eye'), P('nose')
        brows = np.vstack([b for b in (lb, rb) if len(b)]) if len(lb) + len(rb) else np.zeros((0, 2))
        eyes_c = np.vstack([e for e in (le, re) if len(e)]).mean(0) if len(le) + len(re) else None
        lips_c = lips.mean(0) if len(lips) else contour.mean(0)
        pts = [contour]
        if len(brows) and eyes_c is not None:
            up = brows.mean(0) - lips_c
            n = np.linalg.norm(up)
            if n > 1:
                pts += [brows, brows + up / n * 0.45 * n]
        hull = _hull(np.vstack(pts))
        iod = np.linalg.norm(le.mean(0) - re.mean(0)) if len(le) and len(re) else fw * 0.35
        d = max(1, int(round(0.12 * iod)))
        m = _poly(csz, hull)
        m = _morph(m, max(1, int(round(0.04 * fw))), ImageFilter.MinFilter)   # keep off the hairline / background edge
        cut = Image.new('L', csz, 0)
        for reg, g in ((le, 2 * d), (re, 2 * d), (lb, d), (rb, d), (lips, d)):
            if len(reg):
                cut = Image.fromarray(np.maximum(np.asarray(cut), np.asarray(_poly(csz, _hull(reg), g))))
        if len(nose) >= 3 and len(brows):      # nostrils: the lower half of the nose outline
            up = brows.mean(0) - lips_c
            proj = (nose - nose.mean(0)) @ up
            low = nose[proj <= np.median(proj)]
            if len(low) >= 3:
                cut = Image.fromarray(np.maximum(np.asarray(cut), np.asarray(_poly(csz, _hull(low), d))))
        mask = (np.asarray(m) > 0) & ~(np.asarray(cut) > 0)
        info['method'] = 'landmarks'
    else:
        # cheek / forehead patch: an ellipse in the middle of the box, a little below its centre
        cx, cy = (bx + bw * 0.5) * W + jx - ox, (by + bh * 0.58) * H + jy - oy
        rx, ry = bw * W * 0.26, bh * H * 0.2
        if yaw > 40:
            rx *= 0.7
        im = Image.new('L', csz, 0)
        ImageDraw.Draw(im).ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=255)
        mask = np.asarray(im) > 0
        info['method'] = 'patch'
    return mask, info


def refine_mask(geo, code_disp):
    """Pixel-level refinement on the graded picture: drop clipped / specular pixels, shadow terminators and everything
    outside the dominant (Cb, Cr) cluster.  Deterministic: histogram mode seed, then three trimmed-median iterations."""
    y, cb, cr = ycbcr(code_disp)
    m = geo & (code_disp.max(-1) < 0.985) & (code_disp.min(-1) > 0.004)
    if m.sum() < 12:
        return m, {'kept': int(m.sum()), 'cand': int(geo.sum())}
    yv = y[m]
    hi = min(0.97, np.percentile(yv, 98.5))
    lo = 0.45 * np.median(yv)
    m = m & (y <= hi) & (y >= lo)
    if m.sum() < 12:
        return m, {'kept': int(m.sum()), 'cand': int(geo.sum())}
    c = np.stack([cb[m], cr[m]], 1)
    step = 0.004
    q = np.floor(c / step).astype(int)
    q -= q.min(0)
    hist = np.zeros(q.max(0) + 3)
    np.add.at(hist, (q[:, 0] + 1, q[:, 1] + 1), 1)
    sm = hist.copy()
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            if dx or dy:
                sm += np.roll(np.roll(hist, dx, 0), dy, 1)
    # prefer the skin wedge of the vectorscope (60..200 deg, some chroma): occluders (sleeves, glasses, grey hair)
    # can outnumber skin pixels inside the outline; they are rarely inside the wedge
    gi, gj = np.meshgrid(np.arange(sm.shape[0]), np.arange(sm.shape[1]), indexing='ij')
    cmin = np.floor(c / step).astype(int).min(0)
    bcb, bcr = (gi - 1 + cmin[0] + 0.5) * step, (gj - 1 + cmin[1] + 0.5) * step
    ang = vec_angle(bcb, bcr)
    plaus = np.where((ang >= SKIN_WEDGE[0]) & (ang <= SKIN_WEDGE[1]) & (np.hypot(bcb, bcr) >= 0.008), 1.0, 0.2)
    i, j = np.unravel_index(np.argmax(sm * plaus), sm.shape)
    sel = (np.abs(q[:, 0] + 1 - i) <= 1) & (np.abs(q[:, 1] + 1 - j) <= 1)
    centre = np.median(c[sel], 0)
    for _ in range(3):
        dist = np.linalg.norm(c - centre, axis=1)
        r = max(0.012, 2.5 * np.median(dist[dist <= np.percentile(dist, 70)]))
        keep = dist <= r
        centre = np.median(c[keep], 0)
    dist = np.linalg.norm(c - centre, axis=1)
    keep = dist <= r
    out = np.zeros_like(m)
    idx = np.flatnonzero(m.ravel())
    out.ravel()[idx[keep]] = True
    hue = float(vec_angle(*centre))
    return out, {'kept': int(keep.sum()), 'cand': int(geo.sum()), 'cluster_radius': round(float(r), 4),
                 'plausible': bool(SKIN_WEDGE[0] <= hue <= SKIN_WEDGE[1] and np.hypot(*centre) >= 0.008),
                 'cluster_share': round(float(keep.mean()), 3)}


LEVELS = ['none', 'low', 'medium', 'high']
# confidence caps (each lowers the level to at most 'medium'; the reasons are listed in info['conf_notes'])
CAP = {'detector_conf': 0.45,      # Vision face-detector confidence: occluded / blurred faces score low (25th pct ~0.50)
       'quality': 0.12,            # Vision capture quality (median ~0.22 on this footage)
       'kept_share': 0.35,         # sampled pixels / geometric candidate: little skin left inside the outline
       'jitter_deg': 3.0, 'jitter_stops': 0.3,       # jitter variants disagree -> 'unstable' (cap medium)
       'jitter_deg_low': 8.0, 'jitter_stops_low': 0.8,   # ... strongly -> low
       'outlier_cbcr': 0.012}      # face (Cb, Cr) this far from the median of the clip's other face samples (and > 3 MAD)

# geometry variants measured for every face (fractions of the face box); the reported numbers are those of the variant
# closest to the median of all variants, so that one unlucky outline cannot switch the colour cluster
JITTERS = ((0.0, 0.0), (0.03, 0.0), (-0.03, 0.0), (0.0, 0.03), (0.0, -0.03))


def _cap(level, to):
    return LEVELS[min(LEVELS.index(level), LEVELS.index(to))]


def confidence(info, kept):
    yaw = abs(float(info.get('yaw') or 0.0))
    fw = info['face_px']
    notes = info.setdefault('conf_notes', [])
    if not info.get('plausible', True) or float(info.get('detector_conf') or 1.0) < 0.35:
        lvl = 'low'
    elif info['method'] == 'landmarks' and fw >= 60 and yaw <= 35 and kept >= 200 and info.get('cluster_share', 1) >= 0.5:
        lvl = 'high'
    elif kept >= 60 and fw >= 30:
        lvl = 'medium'
    else:
        lvl = 'low'
    dc, q = info.get('detector_conf'), info.get('quality')
    if dc is not None and float(dc) < CAP['detector_conf'] and lvl == 'high':
        notes.append('detector confidence %.2f (occluded / blurred?)' % float(dc)); lvl = 'medium'
    if q is not None and float(q) < CAP['quality'] and lvl == 'high':
        notes.append('capture quality %.2f' % float(q)); lvl = 'medium'
    share = kept / max(1, info.get('cand', kept) or 1)
    if info['method'] == 'landmarks' and share < CAP['kept_share'] and lvl == 'high':
        notes.append('only %.0f%% of the outline kept' % (100 * share)); lvl = 'medium'
    j = info.get('jitter')
    if j and lvl in ('high', 'medium'):
        if j['hue_range_deg'] > CAP['jitter_deg_low'] or j['stops_range'] > CAP['jitter_stops_low']:
            notes.append('unstable under box jitter (%.1f deg / %.2f st)' % (j['hue_range_deg'], j['stops_range'])); lvl = 'low'
        elif j['hue_range_deg'] > CAP['jitter_deg'] or j['stops_range'] > CAP['jitter_stops']:
            notes.append('unstable under box jitter (%.1f deg / %.2f st)' % (j['hue_range_deg'], j['stops_range'])); lvl = _cap(lvl, 'medium')
    return lvl


# ---------------------------------------------------------------------------------------------------------------------
# measurement


def pix_stats(code, scene, weights_exposure=True):
    """Statistics of a set of display pixels (N x 3) and their scene-linear working-space values (N x 3)."""
    if len(code) == 0:
        return None
    y, cb, cr = ycbcr(code)
    mcb, mcr = float(np.median(cb)), float(np.median(cr))
    hue = float(vec_angle(mcb, mcr))
    rad = np.hypot(cb, cr)
    dev = wrap180(vec_angle(cb, cr) - hue)
    w = rad > 0.01
    if w.sum() >= 10:
        p25, p75 = np.percentile(dev[w], [25, 75])
    else:
        p25 = p75 = 0.0
    lab = lab_from_code(code)
    ok = oklab_from_code(code)
    okC = np.hypot(ok[:, 1], ok[:, 2])
    okh = float(np.degrees(np.arctan2(np.median(ok[:, 2]), np.median(ok[:, 1]))) % 360)
    lum = np.maximum(scene @ cs.LUMA_WORK, 1e-6)
    rg = np.log2(np.maximum(scene[:, 0], 1e-6) / np.maximum(scene[:, 1], 1e-6))
    bg = np.log2(np.maximum(scene[:, 2], 1e-6) / np.maximum(scene[:, 1], 1e-6))
    dline = float(wrap180(hue - SKIN_LINE_DEG))
    r = float(np.hypot(mcb, mcr))
    return {
        'n': int(len(code)),
        'hue_deg': round(hue, 2), 'hue_iqr_deg': round(float(p75 - p25), 2),
        'line_dev_deg': round(dline, 2),                       # + = towards yellow, - = towards red / magenta
        'line_dist': round(r * math.sin(math.radians(dline)), 4),   # signed perpendicular distance (Cb/Cr units)
        'cb': round(mcb, 4), 'cr': round(mcr, 4),
        'radius': round(r, 4), 'radius_med': round(float(np.median(rad)), 4),
        'luma_pct': round(float(np.median(y)) * 100, 1),
        'luma_p10': round(float(np.percentile(y, 10)) * 100, 1), 'luma_p90': round(float(np.percentile(y, 90)) * 100, 1),
        'L': round(float(np.median(lab[:, 0])), 2), 'a': round(float(np.median(lab[:, 1])), 2),
        'b': round(float(np.median(lab[:, 2])), 2),
        'lab_chroma': round(float(np.median(np.hypot(lab[:, 1], lab[:, 2]))), 2),
        'ok_chroma': round(float(np.median(okC)), 4), 'ok_hue_deg': round(okh, 1),
        'stops': round(float(math.log2(np.median(lum) / 0.18)), 3),
        'scene_log_rg': round(float(np.median(rg)), 3), 'scene_log_bg': round(float(np.median(bg)), 3),
    }


def prepared(grade):
    """The engine's prepared grade (constants computed once) when colorsci offers it."""
    return cs.prepare_grade(grade) if hasattr(cs, 'prepare_grade') else grade


def grade_pixels(code, grade):
    """Camera code values -> (display code values, scene-linear working-space RGB after the scene grade)."""
    if hasattr(cs, 'grade_stages'):
        st = cs.grade_stages(code, grade)
        return np.clip(st['code'], 0, 1), st['scene']
    g = dict(cs.DEFAULT_GRADE, **grade)          # colorsci v1
    scene = cs.apply_scene_grade(cs.camera_to_working(code, g['gamut'], g['black']), g)
    return np.clip(cs.display_render(scene, g.get('hl_gain', 0.0), g.get('hl_end', 1.0)), 0, 1), scene


def measure_face(face, code, grade, all_faces=(), jitter=(0.0, 0.0), want_masks=False, graded=None, jitters=JITTERS):
    """Measure one face of one frame. `code` = camera code values in final geometry (H x W x 3)."""
    H, W = code.shape[:2]
    bx, by, bw, bh = face['box']
    # region of interest: the face box expanded 2.2 x (surround ring is inside it)
    cx, cy = (bx + bw / 2) * W, (by + bh / 2) * H
    hw, hh = bw * W * 1.1, bh * H * 1.1
    x0, x1 = int(max(0, cx - hw)), int(min(W, cx + hw + 1))
    y0, y1 = int(max(0, cy - hh)), int(min(H, cy + hh + 1))
    if graded is None:
        disp, scene = grade_pixels(code[y0:y1, x0:x1], grade)
    else:
        disp, scene = graded[0][y0:y1, x0:x1], graded[1][y0:y1, x0:x1]
    # several slightly shifted outlines; report the variant closest to their median (robust to cluster switching)
    var = []
    for jx, jy in (jitters or ((0.0, 0.0),)):
        geo_v, info_v = geometric_mask(face, (W, H), (jitter[0] + jx, jitter[1] + jy), roi=(x0, y0, x1, y1))
        m_v, rinfo_v = refine_mask(geo_v, disp)
        st_v = pix_stats(disp[m_v], scene[m_v]) if m_v.sum() >= 12 else None
        var.append((geo_v, info_v, m_v, rinfo_v, st_v))
    ok_v = [v for v in var if v[4] is not None]
    pick = var[0]
    jit = None
    if len(ok_v) >= 2:
        mcb, mcr = np.median([v[4]['cb'] for v in ok_v]), np.median([v[4]['cr'] for v in ok_v])
        mh, mst = float(vec_angle(mcb, mcr)), float(np.median([v[4]['stops'] for v in ok_v]))
        dist = [abs(float(wrap180(v[4]['hue_deg'] - mh))) / 3.0 + abs(v[4]['stops'] - mst) / 0.3 for v in ok_v]
        pick = ok_v[int(np.argmin(dist))]
        hs = wrap180(np.array([v[4]['hue_deg'] for v in ok_v]) - mh)
        jit = {'variants': len(ok_v), 'hue_range_deg': round(float(np.ptp(hs)), 2),
               'stops_range': round(float(np.ptp([v[4]['stops'] for v in ok_v])), 3)}
    g, info, m, rinfo, skin_st = pick
    info.update(rinfo)
    if jit:
        info['jitter'] = jit
        info['unstable'] = jit['hue_range_deg'] > CAP['jitter_deg'] or jit['stops_range'] > CAP['jitter_stops']
    info['confidence'] = confidence(info, rinfo['kept'])
    # surround: ring between 1.25 x and 2.2 x the box, minus every face box (expanded)
    yy, xx = np.mgrid[y0:y1, x0:x1]
    ring = np.ones_like(g)
    inner = (np.abs(xx - cx) <= bw * W * 0.625) & (np.abs(yy - cy) <= bh * H * 0.625)
    ring &= ~inner
    for f in all_faces:
        fx, fy, fw_, fh_ = f['box']
        ring &= ~((xx >= (fx - 0.1 * fw_) * W) & (xx <= (fx + 1.1 * fw_) * W) & (yy >= (fy - 0.1 * fh_) * H) &
                  (yy <= (fy + 1.1 * fh_) * H))
    ring &= (disp.max(-1) < 0.985)
    res = {'box': face['box'], 'info': info,
           'skin': skin_st,
           'surround': pix_stats(disp[ring], scene[ring]) if ring.sum() >= 50 else None}
    if res['skin'] is None:
        info['confidence'] = 'none'
    if want_masks:
        res['_roi'] = (x0, y0, x1, y1)
        res['_mask'] = m
        res['_geo'] = g
        res['_disp'] = disp
    return res


def body_skin(code_disp, scene, face_results, pmask_path, size):
    """Other exposed skin (arms, hands): person matte from Vision x a colour model seeded from the face pixels."""
    seeds = [r for r in face_results if r.get('skin') and r['info']['confidence'] in ('high', 'medium') and '_mask' in r]
    if not seeds or not pmask_path or not os.path.exists(pmask_path):
        return None
    pm = np.asarray(Image.open(pmask_path).convert('L').resize(size, Image.BILINEAR)) > 128
    W, H = size
    for r in face_results:   # not the heads
        fx, fy, fw, fh = r['box']
        pm[int(max(0, (fy - 0.4 * fh) * H)):int(min(H, (fy + 1.5 * fh) * H)), int(max(0, (fx - 0.3 * fw) * W)):int(min(W, (fx + 1.3 * fw) * W))] = False
    if pm.sum() < 30:
        return None
    pts = []
    for r in seeds:
        x0, y0, x1, y1 = r['_roi']
        d = r['_disp'][r['_mask']]
        y, cb, cr = ycbcr(d)
        pts.append(np.stack([cb, cr, y], 1))
    pts = np.vstack(pts)
    mu = np.median(pts[:, :2], 0)
    cov = np.cov(pts[:, :2].T) + np.eye(2) * 1e-5
    ic = np.linalg.inv(cov)
    y, cb, cr = ycbcr(code_disp)
    dd = np.stack([cb - mu[0], cr - mu[1]], -1)
    md = np.einsum('...i,ij,...j->...', dd, ic, dd)
    ylo, yhi = 0.6 * np.percentile(pts[:, 2], 5), min(0.97, 1.15 * np.percentile(pts[:, 2], 95))
    m = pm & (md < 4.0) & (y > ylo) & (y < yhi) & (code_disp.max(-1) < 0.985)
    if m.sum() < 40:
        return None
    st = pix_stats(code_disp[m], scene[m])
    st['share_of_person'] = round(float(m.sum() / max(1, pm.sum())), 3)
    st['_mask'], st['_person'] = m, pm
    return st


def measure_clip(clip, grade, scan_dir=DEFAULT_SCAN, frames=None, body=False, keep=False):
    """Per frame and per face measurements of `clip` after `grade`; plus the clip median and temporal stability."""
    sc = load_scan(clip, scan_dir)
    grade = prepared(grade)
    out = []
    for rec in sc['frames']:
        n = frame_number(rec)
        if frames is not None and n not in frames:
            continue
        faces = faces_of(rec)
        if not faces:
            continue
        code = load_log_frame(clip, n)
        need_full = body and rec.get('person_mask')
        graded = grade_pixels(code, grade) if need_full else None
        res = [measure_face(f, code, grade, faces, want_masks=keep or body, graded=graded) for f in faces]
        fr = {'frame': n, 't': n - 1, 'faces': res}
        if need_full:
            fr['body'] = body_skin(graded[0], graded[1], res, os.path.join(scan_dir, 'masks', rec['person_mask']['file']),
                                   (code.shape[1], code.shape[0]))
        if fr.get('body') and keep:
            fr['_body_view'] = (graded[0], fr['body'].pop('_mask'), fr['body'].pop('_person'))
        elif fr.get('body'):
            fr['body'].pop('_mask'); fr['body'].pop('_person')
        if not keep:
            for r in res:
                for k in [k for k in r if k.startswith('_')]:
                    del r[k]
        out.append(fr)
    flag_clip_outliers(out)
    return {'clip': clip, 'frames': out, 'summary': summarise(out)}


def flag_clip_outliers(frames, min_deg=6.0):
    """A face sample whose skin hue is far from the median of the clip's OTHER trusted face samples (no identity is used:
    skin hue varies little between people) is capped at 'medium' - typically an occluder (hands, food) or a bad outline."""
    recs = [r for fr in frames for r in fr['faces'] if r.get('skin') and r['info']['confidence'] in ('high', 'medium')]
    if len(recs) < 4:
        return
    cb = np.array([r['skin']['cb'] for r in recs]); cr = np.array([r['skin']['cr'] for r in recs])
    for i, r in enumerate(recs):
        o = np.arange(len(recs)) != i
        h = float(vec_angle(np.median(cb[o]), np.median(cr[o])))
        dh = wrap180(vec_angle(cb[o], cr[o]) - h)
        mad = 1.4826 * float(np.median(np.abs(dh)))
        d = float(wrap180(r['skin']['hue_deg'] - h))
        if abs(d) > max(min_deg, 3 * mad):
            r['info'].setdefault('conf_notes', []).append('hue %.1f deg off the clip\'s other faces' % d)
            r['info']['confidence'] = _cap(r['info']['confidence'], 'medium')


KEYS = ['hue_deg', 'line_dev_deg', 'line_dist', 'cb', 'cr', 'radius', 'luma_pct', 'luma_p10', 'luma_p90', 'L', 'a', 'b',
        'lab_chroma', 'ok_chroma', 'stops', 'scene_log_rg', 'scene_log_bg', 'hue_iqr_deg']


def summarise(frames):
    """Median over sampled frames (faces of medium/high confidence; low ones only if nothing better), temporal stability."""
    recs = [(fr['frame'], r) for fr in frames for r in fr['faces'] if r.get('skin')]
    good = [(n, r) for n, r in recs if r['info']['confidence'] in ('high', 'medium')]
    use = good or recs
    if not use:
        return {'faces': 0, 'confidence': 'none'}
    s = {'faces': len(use), 'frames': len({n for n, _ in use}),
         'confidence': 'high' if sum(r['info']['confidence'] == 'high' for _, r in use) >= max(1, len(use) // 2)
         else ('medium' if good else 'low')}
    skin = {k: round(float(np.median([r['skin'][k] for _, r in use])), 4) for k in KEYS}
    skin['hue_deg'] = round(float(vec_angle(skin['cb'], skin['cr'])), 2)
    skin['radius'] = round(float(np.hypot(skin['cb'], skin['cr'])), 4)
    skin['line_dev_deg'] = round(float(wrap180(skin['hue_deg'] - SKIN_LINE_DEG)), 2)
    skin['line_dist'] = round(skin['radius'] * math.sin(math.radians(skin['line_dev_deg'])), 4)
    s['skin'] = skin
    sur = [r['surround'] for _, r in use if r.get('surround')]
    if sur:
        su = {k: round(float(np.median([x[k] for x in sur])), 4) for k in KEYS}
        su['hue_deg'] = round(float(vec_angle(su['cb'], su['cr'])), 2)     # angles from the median Cb/Cr, never a median of angles
        su['radius'] = round(float(np.hypot(su['cb'], su['cr'])), 4)
        su['line_dev_deg'] = round(float(wrap180(su['hue_deg'] - SKIN_LINE_DEG)), 2)
        su['line_dist'] = round(su['radius'] * math.sin(math.radians(su['line_dev_deg'])), 4)
        su['neutral'] = su['radius'] < 0.01
        s['surround'] = su
    # temporal stability: per-frame medians
    per = {}
    for n, r in use:
        per.setdefault(n, []).append(r['skin'])
    if len(per) >= 2:
        fh = [float(vec_angle(np.median([x['cb'] for x in v]), np.median([x['cr'] for x in v]))) for v in per.values()]
        fh = wrap180(np.array(fh) - skin['hue_deg'])
        fs = [np.median([x['stops'] for x in v]) for v in per.values()]
        s['stability'] = {'hue_sd_deg': round(float(1.4826 * np.median(np.abs(fh))), 2),
                          'hue_range_deg': round(float(np.ptp(fh)), 2),
                          'stops_sd': round(float(1.4826 * np.median(np.abs(np.array(fs) - np.median(fs)))), 3),
                          'stops_range': round(float(np.ptp(fs)), 3)}
    else:
        s['stability_note'] = 'unavailable: faces in only one sampled frame'
    bodies = [fr['body'] for fr in frames if fr.get('body')]
    if bodies:
        s['body'] = {k: round(float(np.median([b[k] for b in bodies])), 4) for k in KEYS}
        s['body']['frames'] = len(bodies)
    return s


# ---------------------------------------------------------------------------------------------------------------------
# grades, scene comparison and suggestions


def load_grades(path):
    """The grades of a grades file; a missing or invalid file is an error (never a silent fallback)."""
    if not path or not os.path.exists(path):
        raise SkinError('grades file not found: %s' % path)
    if hasattr(cs, 'load_grades'):
        try:
            return cs.load_grades(path)
        except Exception as e:      # colorsci.GradeError or a JSON error
            raise SkinError('invalid grades file %s: %s' % (path, e))
    d = load_json(path, {})
    return d.get('grades', d)


def clip_gamut(clip):
    for c in load_json(os.path.join(CACHE, 'clips.json'), []) or []:
        if c.get('clip') == clip:
            for k, v in c.items():
                if 'gamut' in k.lower() and isinstance(v, str):
                    return v.replace('S-Gamut3Cine', 'S-Gamut3.Cine')
    return 'S-Gamut3'


def resolve_grade(grades, clip, gid=None, allow_default=False):
    """(grade, source).  An explicit grade id (EDL 'grade' field, --grade-id) must exist; otherwise the clip id must.
    The engine's default grade is used only when `allow_default` is set; source says which one was used."""
    if gid is not None and gid != clip:
        if gid not in grades:
            raise SkinError('grade id %r not in the grades file (clip %s)' % (gid, clip))
        g, src = grades[gid], 'grade id %s' % gid
    elif clip in grades:
        g, src = grades[clip], 'clip %s' % clip
    elif allow_default:
        g, src = dict(cs.DEFAULT_GRADE, gamut=clip_gamut(clip)), 'DEFAULT_GRADE (asked for)'
    else:
        raise SkinError('no grade for clip %s in the grades file (pass --allow-default to measure with the engine default)' % clip)
    return {k: v for k, v in g.items() if not k.startswith('_')}, src


def grade_for(grades, clip, gid=None, allow_default=False):
    return resolve_grade(grades, clip, gid, allow_default)[0]


def _hue_dir(dev, hue=None):
    """Direction words for a signed hue deviation; `hue` (the absolute vectorscope angle reached) names the region when
    the deviation has carried it past red (towards magenta / blue) or past yellow (towards green)."""
    if hue is not None:
        h = hue % 360
        if dev < 0 and (h < 90 or h > 300):
            return 'towards magenta'
        if dev > 0 and 190 < h <= 300:
            return 'towards green'
    return 'towards yellow' if dev > 0 else 'towards red'


def suggest_neutral(sample_code, grade, target_hue, iters=6):
    """Global balance change (the grade's 'neutral') that brings the skin sample to `target_hue`, smallest change.
    Gauss-Newton on two parameters with finite differences through the real grade transform."""
    g = dict(grade)
    n0 = np.array(g.get('neutral', [0.0, 0.0]), float)
    n = n0.copy()

    def hue_of(nn):
        g['neutral'] = [float(nn[0]), float(nn[1])]
        d = cs.grade_transform(sample_code, g)
        _, cb, cr = ycbcr(d)
        return float(vec_angle(np.median(cb), np.median(cr)))
    for _ in range(iters):
        h = hue_of(n)
        e = float(wrap180(h - target_hue))
        if abs(e) < 0.2:
            break
        eps = 0.01
        J = np.array([wrap180(hue_of(n + [eps, 0]) - h) / eps, wrap180(hue_of(n + [0, eps]) - h) / eps])
        step = -e * J / max(1e-9, J @ J)              # minimum-norm step
        if np.linalg.norm(step) > 0.15:
            step *= 0.15 / np.linalg.norm(step)
        n = n + step
    return [round(float(n[0]), 4), round(float(n[1]), 4)], round(hue_of(n), 2)


def suggest_secondary(sample_code, grade, target_hue=None, chroma_ratio=None):
    """A skin-qualified secondary in colorsci's terms (layer D: OkLCh qualifier, hue_shift in OkLCh degrees,
    chroma_gain), fitted on the shot's own skin pixels so that their vectorscope hue reaches `target_hue` and their
    chroma changes by `chroma_ratio`.  Limits: +-12 deg hue shift, chroma gain 0.75..1.33."""
    disp = np.clip(cs.grade_transform(sample_code, grade), 0, 1)
    ok = oklab_from_code(disp)
    C = np.hypot(ok[:, 1], ok[:, 2])
    h = np.degrees(np.arctan2(ok[:, 2], ok[:, 1])) % 360
    hc = float(np.degrees(np.arctan2(np.median(ok[:, 2]), np.median(ok[:, 1]))) % 360)
    dh = wrap180(h - hc)
    q = {'hue': round(hc, 1), 'hue_width': round(float(max(16.0, 2 * np.percentile(np.abs(dh), 90))), 1), 'hue_soft': 15.0,
         'chroma': [round(float(max(0.0, np.percentile(C, 3) * 0.8)), 4), round(float(np.percentile(C, 97) * 1.2), 4)],
         'chroma_soft': 0.02,
         'lightness': [round(float(np.percentile(ok[:, 0], 2) - 0.03), 3), round(float(np.percentile(ok[:, 0], 98) + 0.03), 3)],
         'lightness_soft': 0.08}
    sec = {'name': 'skin (suggested)', 'qualifier': q, 'hue_shift': 0.0, 'chroma_gain': 1.0, 'lightness_gain': 1.0}
    if chroma_ratio is not None:
        sec['chroma_gain'] = round(float(np.clip(chroma_ratio, 0.75, 1.33)), 3)

    def vhue(shift):
        g = dict(grade)
        g['secondaries'] = list(grade.get('secondaries') or []) + [dict(sec, hue_shift=float(shift))]
        with warnings.catch_warnings():          # the probe at shift 0 is a no-op secondary on purpose
            warnings.simplefilter('ignore')
            _, cb, cr = ycbcr(np.clip(cs.grade_transform(sample_code, g), 0, 1))
        return float(vec_angle(np.median(cb), np.median(cr)))
    if target_hue is not None and hasattr(cs, 'apply_secondaries'):
        a, fa = 0.0, float(wrap180(vhue(0.0) - target_hue))
        b = float(np.clip(-fa, -12, 12)) or 1.0
        fb = float(wrap180(vhue(b) - target_hue))
        for _ in range(6):                       # secant on the real transform
            if abs(fb) < 0.2 or fb == fa:
                break
            a, fa, b = b, fb, float(np.clip(b - fb * (b - a) / (fb - fa), -12, 12))
            fb = float(wrap180(vhue(b) - target_hue))
        sec['hue_shift'] = round(b, 2)
    out = {'secondary': sec}
    if hasattr(cs, 'apply_secondaries'):
        out['skin_hue_after_deg'] = round(vhue(sec['hue_shift']), 2)
    else:
        out['note'] = 'this colorsci has no secondaries (layer D): apply by hand'
    return out


def compare_scene(rows):
    """rows: per segment {'summary':..., ...}; adds flags and suggestions relative to the scene's skin distribution."""
    have = [r for r in rows if r['summary'].get('skin')]
    if not have:
        return {}
    trusted = [r for r in have if r['summary']['confidence'] in ('high', 'medium')]
    if len(trusted) >= 2:          # the scene reference is built from trusted masks only
        have = trusted
    # ONE entry per grade id (a clip cut twice under the same grade counts once): pooled medians of its segments
    ent = {}
    for r in have:
        ent.setdefault(r['grade_id'], []).append(r)
    E = []
    for gid, grp in ent.items():
        ks = [r['summary']['skin'] for r in grp]
        su = [r['summary']['surround'] for r in grp if r['summary'].get('surround')]
        e = {k: float(np.median([x[k] for x in ks])) for k in ('cb', 'cr', 'stops', 'lab_chroma', 'luma_pct')}
        e['radius'] = float(np.hypot(e['cb'], e['cr']))
        e['hue_deg'] = float(vec_angle(e['cb'], e['cr']))
        if su:
            e['scb'], e['scr'] = float(np.median([x['cb'] for x in su])), float(np.median([x['cr'] for x in su]))
        E.append(e)
    scb, scr = float(np.median([e['cb'] for e in E])), float(np.median([e['cr'] for e in E]))
    scene = {'hue_deg': round(float(vec_angle(scb, scr)), 2), 'cb': round(scb, 4), 'cr': round(scr, 4),
             'stops': round(float(np.median([e['stops'] for e in E])), 3),
             'radius': round(float(np.median([e['radius'] for e in E])), 4),
             'lab_chroma': round(float(np.median([e['lab_chroma'] for e in E])), 2),
             'luma_pct': round(float(np.median([e['luma_pct'] for e in E])), 1),
             'shots_with_skin': len(have), 'grades_in_reference': len(E)}
    if len(E) < 3:
        scene['note'] = 'scene reference from only %d grade(s): treat the flags as weak' % len(E)
    hues = wrap180(np.array([e['hue_deg'] for e in E]) - scene['hue_deg'])
    scene['hue_spread_deg'] = round(float(np.ptp(hues)), 2) if len(hues) > 1 else 0.0
    scene['hue_mad_deg'] = round(float(1.4826 * np.median(np.abs(hues))), 2)
    scene['line_dev_deg'] = round(float(wrap180(scene['hue_deg'] - SKIN_LINE_DEG)), 2)
    surs = [e for e in E if 'scb' in e]
    if surs:
        scene['surround_cb'] = float(np.median([e['scb'] for e in surs]))
        scene['surround_cr'] = float(np.median([e['scr'] for e in surs]))
    for r in rows:
        r['flags'], r['suggestions'] = [], []
        s = r['summary']
        if not s.get('skin'):
            continue
        k = s['skin']
        dh = float(wrap180(k['hue_deg'] - scene['hue_deg']))
        ds = k['stops'] - scene['stops']
        cr = k['radius'] / max(1e-6, scene['radius'])
        r['vs_scene'] = {'hue_deg': round(dh, 2), 'stops': round(ds, 3), 'chroma_ratio': round(cr, 3)}
        low = s['confidence'] == 'low'
        tag = ' (low-confidence mask)' if low else ''
        if abs(dh) >= TH['hue_deg']:
            r['flags'].append('hue %.0f degrees %s of the scene median%s' % (abs(dh), _hue_dir(dh, k['hue_deg']), tag))
        if abs(k['line_dev_deg']) >= TH['line_deg']:
            r['flags'].append('skin hue %.0f degrees %s of the skin-tone line%s' % (abs(k['line_dev_deg']), _hue_dir(k['line_dev_deg'], k['hue_deg']), tag))
        if abs(ds) >= TH['stops']:
            r['flags'].append('skin %.1f stops %s the scene\'s skin exposure%s' % (abs(ds), 'below' if ds < 0 else 'above', tag))
        if cr <= TH['chroma_lo']:
            r['flags'].append('chroma %.2f x the scene median (flare / haze / low light?)%s' % (cr, tag))
        elif cr >= TH['chroma_hi']:
            r['flags'].append('chroma %.2f x the scene median (oversaturated / coloured light?)%s' % (cr, tag))
        st = s.get('stability', {})
        if st.get('hue_sd_deg', 0) >= TH['stability_deg']:
            r['flags'].append('skin hue unstable within the shot (sd %.1f degrees)%s' % (st['hue_sd_deg'], tag))
        # is the cast global?  compare the skin's departure with the surround's departure in Cb/Cr
        cast = None
        if s.get('surround') and 'surround_cb' in scene:
            dsk = np.array([k['cb'] - scene['cb'], k['cr'] - scene['cr']])
            dsu = np.array([s['surround']['cb'] - scene['surround_cb'], s['surround']['cr'] - scene['surround_cr']])
            if np.linalg.norm(dsk) > 1e-4:
                cast = float(dsu @ dsk / (dsk @ dsk))
                r['vs_scene']['surround_shares_cast'] = round(cast, 2)
    # suggestions: ONE per grade id, from the pooled samples of all its (trusted) segments, so that applying every
    # suggestion never stacks two corrections on the same grade
    groups = {}
    for r in rows:
        if r['summary'].get('skin') and r['summary']['confidence'] != 'low':
            groups.setdefault(r['grade_id'], []).append(r)
    for gid, grp in groups.items():
        segs = [r['n'] for r in grp]
        if len(grp) == 1:
            k, cast = grp[0]['summary']['skin'], grp[0]['vs_scene'].get('surround_shares_cast')
            sample = grp[0].get('_sample')
        else:
            ks = [r['summary']['skin'] for r in grp]
            cb, cr = float(np.median([x['cb'] for x in ks])), float(np.median([x['cr'] for x in ks]))
            k = {'hue_deg': float(vec_angle(cb, cr)), 'stops': float(np.median([x['stops'] for x in ks])),
                 'radius': float(np.hypot(cb, cr))}
            cs_ = [r['vs_scene'].get('surround_shares_cast') for r in grp if r['vs_scene'].get('surround_shares_cast') is not None]
            cast = float(np.median(cs_)) if cs_ else None
            ss = [r['_sample'] for r in grp if r.get('_sample') is not None]
            sample = np.vstack(ss) if ss else None
            if sample is not None and len(sample) > 1200:
                sample = sample[np.linspace(0, len(sample) - 1, 1200).astype(int)]
        dh = float(wrap180(k['hue_deg'] - scene['hue_deg']))
        ds = k['stops'] - scene['stops']
        cr = k['radius'] / max(1e-6, scene['radius'])
        grade = grp[0]['grade']
        out = []
        pooled = '' if len(grp) == 1 else ' (pooled over segments %s)' % ', '.join('#%d' % n for n in segs)
        if abs(ds) >= TH['stops']:
            out.append({'op': 'exposure', 'grade': gid, 'segments': segs,
                        'exposure': round(grade.get('exposure', 0.0) - ds, 3), 'delta_stops': round(-ds, 3),
                        'why': 'the sampled faces are %.1f stops off the scene skin exposure%s' % (ds, pooled)})
        if (abs(dh) >= TH['hue_deg'] or cr <= TH['chroma_lo'] or cr >= TH['chroma_hi']) and sample is not None:
            if cast is not None and cast >= 0.5 and abs(dh) >= TH['hue_deg']:
                nn, got = suggest_neutral(sample, grade, scene['hue_deg'])
                out.append({'op': 'balance', 'grade': gid, 'segments': segs, 'neutral': nn, 'skin_hue_after_deg': got,
                            'why': 'skin and surround share the cast (%.2f): global white-balance change%s' % (cast, pooled)})
            else:
                sec = suggest_secondary(sample, grade, scene['hue_deg'] if abs(dh) >= TH['hue_deg'] else None,
                                        None if TH['chroma_lo'] < cr < TH['chroma_hi'] else 1.0 / cr)
                sec.update({'op': 'skin_secondary', 'grade': gid, 'segments': segs,
                            'why': 'cast on the skin only (surround share %s)%s' % ('n/a' if cast is None else '%.2f' % cast, pooled)})
                out.append(sec)
        grp[0]['suggestions'] = out
        for r in grp[1:]:
            if out:
                r['suggestions'] = [{'op': 'see', 'grade': gid, 'see_segment': segs[0],
                                     'why': 'same grade as #%d: its suggestion covers this segment' % segs[0]}]
    return scene


# ---------------------------------------------------------------------------------------------------------------------
# pictures


def _font(sz=12):
    for p in ('/System/Library/Fonts/SFNSMono.ttf', '/System/Library/Fonts/Menlo.ttc', '/System/Library/Fonts/Helvetica.ttc'):
        try:
            return ImageFont.truetype(p, sz)
        except Exception:
            pass
    return ImageFont.load_default()


def overlay_face(disp_roi, geo, mask, label=''):
    """Two tiles side by side: graded crop | crop with geometric candidate (blue) and final skin mask (magenta)."""
    a = (np.clip(disp_roi, 0, 1) * 255).astype(np.uint8)
    b = a.astype(float)
    b[geo & ~mask] = b[geo & ~mask] * 0.5 + np.array([40, 80, 255]) * 0.5
    b[mask] = b[mask] * 0.45 + np.array([255, 0, 200]) * 0.55
    h, w = a.shape[:2]
    S = 180                                   # every tile has the same size: the crop is fitted into a 180 x 180 square
    s = S / float(max(h, w, 1))
    tw, th = max(1, int(round(w * s))), max(1, int(round(h * s)))
    ox, oy = (S - tw) // 2, (S - th) // 2
    im = Image.new('RGB', (2 * S + 4, S + 30), (20, 20, 20))
    im.paste(Image.fromarray(a).resize((tw, th), Image.LANCZOS), (ox, oy))
    im.paste(Image.fromarray(b.astype(np.uint8)).resize((tw, th), Image.NEAREST), (S + 4 + ox, oy))
    ImageDraw.Draw(im).multiline_text((2, S + 2), label, fill=(230, 230, 230), font=_font(10), spacing=1)
    return im


def tile_sheet(tiles, cols=4, bg=(20, 20, 20)):
    if not tiles:
        return Image.new('RGB', (10, 10), bg)
    cw = max(t.size[0] for t in tiles)
    ch = max(t.size[1] for t in tiles)
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new('RGB', (cols * (cw + 6), rows * (ch + 6)), bg)
    for i, t in enumerate(tiles):
        sheet.paste(t, ((i % cols) * (cw + 6), (i // cols) * (ch + 6)))
    return sheet


def vectorscope(groups, size=420, zoom=None):
    """Vectorscope of skin pixels only.  groups: list of (label, cb array, cr array, rgb array).  Cb right, Cr up;
    the circle is the 75 % colour-bar radius / zoom ... see the printed scale."""
    if zoom is None:          # fit the 99th-percentile skin radius inside the plot (zoom 1..6)
        rr = np.concatenate([np.hypot(cb, cr) for _, cb, cr, _ in groups]) if groups else np.zeros(1)
        p99 = float(np.percentile(rr, 99)) if len(rr) else 0.0
        zoom = float(np.clip(np.floor(0.9 * 0.5 / max(p99, 1e-3)), 1.0, 6.0))
    im = Image.new('RGB', (size, size + 30), (8, 8, 8))
    d = ImageDraw.Draw(im)
    c = size / 2
    sc = (size / 2 - 10) / 0.5 * zoom   # pixels per unit of Cb/Cr
    rings = [0.025 * k * 4.0 / zoom for k in (1, 2, 3, 4)]
    for rr in rings:
        d.ellipse((c - rr * sc, c - rr * sc, c + rr * sc, c + rr * sc), outline=(50, 50, 50))
    d.line((0, c, size, c), fill=(45, 45, 45))
    d.line((c, 0, c, size), fill=(45, 45, 45))
    a = math.radians(SKIN_LINE_DEG)
    d.line((c, c, c + math.cos(a) * size, c - math.sin(a) * size), fill=(170, 140, 100))
    for nm, rgb in (('R', (0.75, 0, 0)), ('Yl', (0.75, 0.75, 0)), ('Mg', (0.75, 0, 0.75))):
        _, cb, cr = ycbcr(np.array(rgb, float))
        x, y = c + cb * sc, c - cr * sc
        if 0 <= x < size and 0 <= y < size:
            d.rectangle((x - 4, y - 4, x + 4, y + 4), outline=(120, 120, 120))
            d.text((x + 6, y - 6), nm, fill=(140, 140, 140), font=_font(10))
        else:
            ang = math.atan2(cr, cb)
            d.text((c + math.cos(ang) * (size / 2 - 14) - 6, c - math.sin(ang) * (size / 2 - 14) - 6), nm, fill=(140, 140, 140), font=_font(10))
    acc = np.zeros((size, size, 3))
    cnt = np.zeros((size, size))
    off = tot = 0
    for _, cb, cr, rgb in groups:
        x = np.floor(c + cb * sc).astype(int)
        y = np.floor(c - cr * sc).astype(int)
        ins = (x >= 0) & (x < size) & (y >= 0) & (y < size)
        tot += len(x); off += int((~ins).sum())
        np.add.at(cnt, (y[ins], x[ins]), 1)
        np.add.at(acc, (y[ins], x[ins]), rgb[ins])
    nz = cnt > 0
    base = np.asarray(im)[:size].astype(float)
    col = acc[nz] / cnt[nz][:, None]
    col = col / np.maximum(col.max(1, keepdims=True), 1e-3)
    inten = np.clip(np.log1p(cnt[nz]) / np.log1p(max(cnt.max(), 1)), 0.25, 1.0)[:, None]
    base[nz] = np.maximum(base[nz], col * 255 * inten)
    im.paste(Image.fromarray(base.astype(np.uint8)), (0, 0))
    # shot labels: a leader line from each shot's median outward along its angle, moved further out until it does not
    # collide with an earlier label; a legend on the right lists every shot's hue and radius
    # labels on an arc outside the bulk of the skin cloud (95th-percentile radius + 22 px), each on its shot's angle,
    # spread apart (sorted by angle, minimum spacing 16 px along the arc) so that no two labels overlap
    legend = []
    pts = []
    for label, cb, cr, _ in groups:
        if len(cb):
            mcb, mcr = float(np.median(cb)), float(np.median(cr))
            pts.append((math.atan2(mcr, mcb), label, mcb, mcr))
    if pts:
        allr = np.concatenate([np.hypot(cb, cr) for _, cb, cr, _ in groups if len(cb)])
        r_lab = min(size / 2 - 16, float(np.percentile(allr, 95)) * sc + 22)
        gap = 16.0 / r_lab
        pts.sort(key=lambda t: t[0])
        angs = [p_[0] for p_ in pts]
        for _ in range(50):          # relax: push neighbours apart symmetrically
            moved = False
            for k in range(1, len(angs)):
                if angs[k] - angs[k - 1] < gap:
                    dlt = (gap - (angs[k] - angs[k - 1])) / 2 + 1e-4
                    angs[k - 1] -= dlt; angs[k] += dlt; moved = True
            if not moved:
                break
        for (ang0, label, mcb, mcr), ang in zip(pts, angs):
            x, y = c + mcb * sc, c - mcr * sc
            lx, ly = c + math.cos(ang) * r_lab, c - math.sin(ang) * r_lab
            d.line((x, y, lx, ly), fill=(200, 200, 120))
            d.ellipse((x - 3, y - 3, x + 3, y + 3), outline=(255, 255, 255))
            d.text((lx, ly), label, fill=(255, 255, 255), font=_font(11), anchor='mm')
    for label, cb, cr, _ in groups:
        if len(cb):
            mcb, mcr = float(np.median(cb)), float(np.median(cr))
            legend.append('#%-3s h%5.1f r%.3f' % (label, float(vec_angle(mcb, mcr)), math.hypot(mcb, mcr)))
    d.text((4, size + 2), 'skin pixels, x%.0f zoom, rings every %.3f Cb/Cr, line %.0f deg\noff-scale: %d of %d pixels' % (
        zoom, rings[0], SKIN_LINE_DEG, off, tot), fill=(255, 120, 120) if off else (180, 180, 180), font=_font(10))
    full = Image.new('RGB', (size + 150, size + 30), (8, 8, 8))
    full.paste(im, (0, 0))
    fd = ImageDraw.Draw(full)
    fd.text((size + 8, 6), 'shot  hue    radius', fill=(180, 180, 180), font=_font(10))
    for k, t in enumerate(legend[:int((size + 10) / 13)]):
        fd.text((size + 8, 22 + 13 * k), t, fill=(230, 230, 230), font=_font(10))
    return full


# ---------------------------------------------------------------------------------------------------------------------
# report


SEG_MARGIN_S = 0.5


def segment_frames(sc, in_s, out_s, margin=SEG_MARGIN_S):
    """Scan frames with faces that belong to a segment (frame N at t = N-1): inside [in_s, out_s], or at most `margin`
    seconds outside it (returned with their offset).  Never frames from elsewhere in the clip.
    Returns (frames, offsets) where offsets maps frame -> seconds outside the segment (only for frames outside)."""
    ns = [frame_number(r) for r in sc['frames'] if faces_of(r)]
    fr, off = [], {}
    for n in ns:
        t = n - 1
        o = (in_s - t) if t < in_s else ((t - out_s) if t > out_s else 0.0)
        if o <= margin + 1e-6:
            fr.append(n)
            if o > 0.01:
                off[n] = round(t - in_s if t < in_s else t - out_s, 2)
    return fr, off


def sampled_in_segment(sc, in_s, out_s, margin=SEG_MARGIN_S):
    """All scan frames (with or without faces) that segment_frames could have used."""
    return [frame_number(r) for r in sc['frames'] if in_s - margin - 1e-6 <= frame_number(r) - 1 <= out_s + margin + 1e-6]


def check_clip(clip):
    if not os.path.isdir(os.path.join(CACHE, 'frames_log', clip)) or not os.path.isdir(os.path.join(CACHE, 'frames_709', clip)):
        raise SkinError('unknown clip %s: no cached frames under %s' % (clip, os.path.join(CACHE, 'frames_log')))


def load_edl(path):
    if not path or not os.path.exists(path):
        raise SkinError('EDL not found: %s' % path)
    try:
        edl = load_json(path)
    except ValueError as e:
        raise SkinError('EDL %s is not valid JSON: %s' % (path, e))
    if not isinstance(edl, dict) or not isinstance(edl.get('segments'), list):
        raise SkinError('EDL %s has no "segments" list' % path)
    for i, sg in enumerate(edl['segments']):
        if not all(k in sg for k in ('clip', 'in_s', 'out_s')):
            raise SkinError('EDL %s segment %d lacks clip / in_s / out_s' % (path, i + 1))
    return edl


def report(edl_path, grades_path, out, scan_dir=DEFAULT_SCAN, overlays=False, allow_default=False):
    edl = load_edl(edl_path)
    grades = load_grades(grades_path)
    for sg in edl['segments']:        # fail before any work: unknown clips and missing grades
        check_clip(sg['clip'])
        resolve_grade(grades, sg['clip'], sg.get('grade'), allow_default)
    os.makedirs(out, exist_ok=True)
    clips = sorted({s['clip'] for s in edl['segments']})
    scan([c for c in clips if not os.path.exists(os.path.join(scan_dir, '%s.json' % c))], scan_dir)
    rows, strip, scope_groups, ov_tiles = [], [], [], []
    for i, seg in enumerate(edl['segments']):
        gid = seg.get('grade') or seg['clip']
        grade, gsrc = resolve_grade(grades, seg['clip'], seg.get('grade'), allow_default)
        sc = load_scan(seg['clip'], scan_dir)
        fr, off = segment_frames(sc, seg['in_s'], seg['out_s'])
        m = measure_clip(seg['clip'], grade, scan_dir, frames=set(fr), keep=True)
        row = {'n': i + 1, 'clip': seg['clip'], 'grade_id': gid, 'grade_source': gsrc, 'grade': grade,
               'in_s': seg['in_s'], 'out_s': seg['out_s'], 'frames': fr, 'summary': m['summary']}
        samp_n = sampled_in_segment(sc, seg['in_s'], seg['out_s'])
        row['sampled_frames'] = samp_n
        if off:
            row['frame_offsets_s'] = {str(k): v for k, v in off.items()}
        if not fr:
            row['note'] = ('no face detected in %d sampled frames (t=%s s); look at the shot itself' % (
                len(samp_n), '%d..%d' % (samp_n[0] - 1, samp_n[-1] - 1) if samp_n else 'none') if samp_n else
                'no frame sampled in this %.1f s segment (1 frame/s); look at the shot itself' % (seg['out_s'] - seg['in_s']))
        # sample of skin code values (for balance suggestions) and the strip tile
        best, samp, cbs, crs, rgbs = None, [], [], [], []
        for f in m['frames']:
            code = None
            for r in f['faces']:
                if not r.get('skin') or r['info']['confidence'] == 'none':
                    continue
                d = r['_disp'][r['_mask']]
                _, cb, cr = ycbcr(d)
                if r['info']['confidence'] != 'low':
                    cbs.append(cb); crs.append(cr); rgbs.append(d)
                    if code is None:
                        code = load_log_frame(seg['clip'], f['frame'])
                    x0, y0, x1, y1 = r['_roi']
                    samp.append(code[y0:y1, x0:x1][r['_mask']])
                score = r['skin']['n'] * {'high': 3, 'medium': 2, 'low': 1}[r['info']['confidence']]
                if best is None or score > best[0]:
                    best = (score, f['frame'], r, off.get(f['frame']))
                if overlays and len(ov_tiles) < 400:
                    lab = '#%d %s f%d %s %s yaw%s %dpx' % (i + 1, seg['clip'], f['frame'], r['info']['method'], r['info']['confidence'],
                                                          r['info'].get('yaw'), r['info']['face_px'])
                    if r['info'].get('conf_notes'):
                        lab += '\n' + '; '.join(r['info']['conf_notes'])[:58]
                    ov_tiles.append(overlay_face(r['_disp'], r['_geo'], r['_mask'], lab))
        if samp:
            s = np.vstack(samp)
            row['_sample'] = s[np.linspace(0, len(s) - 1, min(len(s), 600)).astype(int)]
        if cbs:
            scope_groups.append(('%d' % (i + 1), np.concatenate(cbs), np.concatenate(crs), np.vstack(rgbs)))
        strip.append(_strip_tile(i + 1, seg['clip'], best, grade, row))
        rows.append(row)
    scene = compare_scene(rows)
    # pictures
    tile_sheet(strip, cols=min(8, max(1, len(strip))), bg=(30, 30, 30)).save(os.path.join(out, 'skin_strip.jpg'), quality=92)
    vectorscope(scope_groups).save(os.path.join(out, 'skin_vectorscope.png'))
    if overlays:
        for k in range(0, len(ov_tiles), 24):
            tile_sheet(ov_tiles[k:k + 24], cols=4).save(os.path.join(out, 'masks_%02d.jpg' % (k // 24 + 1)), quality=90)
    for r in rows:
        r.pop('_sample', None)
    res = {'edl': edl_path, 'grades': grades_path, 'skin_line_deg': SKIN_LINE_DEG, 'skin_line_source': SKIN_LINE_SOURCE,
           'thresholds': TH, 'scene': scene, 'shots': rows}
    with open(os.path.join(out, 'skin_report.json'), 'w') as f:
        json.dump(res, f, indent=1)
    with open(os.path.join(out, 'skin_report.md'), 'w') as f:
        f.write(markdown(res, edl.get('title', os.path.basename(os.path.dirname(edl_path)))))
    return res


def _strip_tile(n, clip, best, grade, row):
    tw, th = 200, 236
    im = Image.new('RGB', (tw, th), (30, 30, 30))
    d = ImageDraw.Draw(im)
    r = None
    if best is None:
        nt = row.get('note', 'no face detected')
        d.text((8, 70), nt.split(';')[0].replace(' in ', '\nin ', 1).replace(' (t=', '\n(t=', 1), fill=(150, 150, 150), font=_font(11))
    else:
        _, fn, r, fo = best
        code = load_log_frame(clip, fn)
        H, W = code.shape[:2]
        bx, by, bw, bh = r['box']
        s = max(bw * W, bh * H) * 1.5
        cx, cy = (bx + bw / 2) * W, (by + bh / 2) * H
        x0, y0 = int(max(0, cx - s / 2)), int(max(0, cy - s / 2))
        x1, y1 = int(min(W, cx + s / 2)), int(min(H, cy + s / 2))
        disp = cs.grade_transform(code[y0:y1, x0:x1], grade)
        crop = Image.fromarray((np.clip(disp, 0, 1) * 255).astype(np.uint8)).resize((tw, tw), Image.LANCZOS)
        im.paste(crop, (0, 0))
    k = row['summary'].get('skin')
    txt = '#%d %s' % (n, clip)
    if best is not None:
        txt += ' f%d %dpx%s' % (fn, int(r['info']['face_px']), '' if fo is None else ' (%+.1fs out)' % fo)
    if k:
        txt += '\nh%.0f %+.1fst Y%.0f%% %s' % (k['hue_deg'], k['stops'], k['luma_pct'], row['summary']['confidence'])
        if r is not None and r['info']['face_px'] < 60:
            txt += ' small'
    d.text((4, tw + 2), txt, fill=(230, 230, 230), font=_font(11))
    return im


def markdown(res, title):
    sc = res['scene']
    L = ['# Skin report: %s' % title, '',
         'Skin-tone line %.0f deg (%s). Hue: vectorscope angle from +Cb; + = towards yellow. Stops: scene-linear skin '
         'luminance vs 18 %% grey, before the display rendering. Thresholds: %s.' % (res['skin_line_deg'], res['skin_line_source'], json.dumps(res['thresholds'])), '']
    if sc:
        L += ['Scene: skin hue %.1f deg (%+.1f from the line), spread across shots %.1f deg, exposure %+.2f stops, luma %.0f %%, '
              'Lab chroma %.1f, %d shots with skin.' % (sc['hue_deg'], sc['line_dev_deg'], sc['hue_spread_deg'], sc['stops'],
                                                       sc['luma_pct'], sc['lab_chroma'], sc['shots_with_skin'])
              + ' Reference: one entry per grade id (%d).' % sc.get('grades_in_reference', 0)
              + (' NOTE: %s.' % sc['note'] if sc.get('note') else ''), '']
    L += ['Suggestions are one Gauss-Seidel step: applying exposure changes moves the scene reference, so re-run the '
          'report after applying them; a second pass may raise or clear flags.', '']
    L += ['| # | clip | grade | faces | conf | hue | vs scene | line | stops | vs scene | luma % (p10-p90) | Lab C | chroma x | surround hue | stability | flags |',
          '|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|']
    for r in res['shots']:
        s = r['summary']
        k = s.get('skin')
        if not k:
            L.append('| %d | %s | %s | 0 | - | | | | | | | | | | | %s |' % (r['n'], r['clip'], r['grade_id'],
                     r.get('note', 'no skin found')))
            continue
        v = r.get('vs_scene', {})
        su = s.get('surround')
        st = s.get('stability')
        L.append('| %d | %s | %s | %d | %s | %.1f | %+.1f | %+.1f | %+.2f | %+.2f | %.0f (%.0f-%.0f) | %.1f | %.2f | %s | %s | %s |' % (
            r['n'], r['clip'], r['grade_id'], s['faces'], s['confidence'], k['hue_deg'], v.get('hue_deg', 0), k['line_dev_deg'],
            k['stops'], v.get('stops', 0), k['luma_pct'], k['luma_p10'], k['luma_p90'], k['lab_chroma'], v.get('chroma_ratio', 1),
            ('- (neutral)' if su['radius'] < 0.01 else '%.0f r%.3f' % (su['hue_deg'], su['radius'])) if su else '-', 'sd %.1f deg' % st['hue_sd_deg'] if st else '- (1 frame)', '; '.join(r.get('flags', []))))
    sug = [(r['n'], x) for r in res['shots'] for x in r.get('suggestions', [])]
    if sug:
        L += ['', '## Suggestions (the colourist decides)', '']
        for n, x in sug:
            L.append('- #%d %s' % (n, json.dumps(x)))
    L += ['', 'Pictures: skin_strip.jpg (face crops in cut order after the grade), skin_vectorscope.png (skin pixels only, '
          'numbers = shots), masks_NN.jpg (graded crop | candidate region in blue, sampled skin in magenta).', '']
    return '\n'.join(L)


# ---------------------------------------------------------------------------------------------------------------------
# self test on synthetic patches


def self_test():
    ok = []
    # known colours: hue and luma of display patches
    for nm, rgb, hue in (('red', (1, 0, 0), None), ('yellow', (1, 1, 0), None)):
        y, cb, cr = ycbcr(np.array(rgb, float))
        exp = math.degrees(math.atan2((rgb[0] - y) / 1.5748, (rgb[2] - y) / 1.8556)) % 360
        ok.append(('%s hue %.1f' % (nm, vec_angle(cb, cr)), abs(vec_angle(cb, cr) - exp) < 1e-9))
    # a synthetic skin patch exactly on the skin line: build (Y', Cb, Cr) at 123 deg, radius 0.08, Y' 0.6
    a = math.radians(SKIN_LINE_DEG)
    Y, Cb, Cr = 0.6, 0.08 * math.cos(a), 0.08 * math.sin(a)
    R, B = Y + 1.5748 * Cr, Y + 1.8556 * Cb
    G = (Y - 0.2126 * R - 0.0722 * B) / 0.7152
    patch = np.tile(np.array([R, G, B]), (500, 1)) + np.random.default_rng(0).normal(0, 0.004, (500, 3))
    st = pix_stats(np.clip(patch, 0, 1), np.full((500, 3), 0.18))
    ok.append(('skin-line patch hue %.2f line_dev %.2f luma %.1f' % (st['hue_deg'], st['line_dev_deg'], st['luma_pct']),
               abs(st['line_dev_deg']) < 0.5 and abs(st['luma_pct'] - 60) < 0.3 and abs(st['radius'] - 0.08) < 0.003))
    ok.append(('mid grey 0 stops %.3f' % st['stops'], abs(st['stops']) < 1e-6))
    # Lab of D65 white / Oklab of white
    lab = lab_from_code(np.array([[1.0, 1.0, 1.0]]))
    okl = oklab_from_code(np.array([[1.0, 1.0, 1.0]]))
    ok.append(('white L*=%.2f oklab L=%.4f' % (lab[0, 0], okl[0, 0]), abs(lab[0, 0] - 100) < 0.05 and abs(okl[0, 0] - 1) < 1e-3))
    # mask refinement keeps the skin cluster and rejects "hair" and a specular
    rng = np.random.default_rng(1)
    img = np.tile(np.array([R, G, B]), (40, 40, 1)) + rng.normal(0, 0.005, (40, 40, 3))
    img[:12] = [0.12, 0.09, 0.07]       # dark hair band
    img[20:23, 20:23] = 0.99            # specular
    geo = np.ones((40, 40), bool)
    m, info = refine_mask(geo, np.clip(img, 0, 1))
    ok.append(('refine keeps %d/1111 skin, hair kept %d, specular kept %d' % (m[12:].sum(), m[:12].sum(), m[20:23, 20:23].sum()),
               m[:12].sum() == 0 and m[20:23, 20:23].sum() == 0 and m[12:].sum() > 1000))
    # end to end: a synthetic "face" of known scene reflectance in S-Log3, default grade, patch method
    refl = np.array([0.30, 0.20, 0.15])                # camera-linear reflectance of a skin-like patch (S-Gamut3)
    code = np.full((270, 480, 3), float(cs.linear_to_slog3(0.05)))
    code[100:180, 200:280] = cs.linear_to_slog3(refl)
    g = prepared(dict(cs.DEFAULT_GRADE))
    face = {'box': [200 / 480, 100 / 270, 80 / 480, 80 / 270], 'conf': 0.9}
    r = measure_face(face, code, g, [face])
    ws = cs.camera_to_working(cs.linear_to_slog3(refl)[None], 'S-Gamut3')[0]
    exp_stops = math.log2(float(ws @ cs.LUMA_WORK) / 0.18)
    dc = np.clip(cs.grade_transform(cs.linear_to_slog3(refl)[None], g), 0, 1)
    yy, cb0, cr0 = ycbcr(dc[0])
    ok.append(('synthetic face: stops %.3f (expected %.3f), hue %.2f (expected %.2f), luma %.1f (expected %.1f)' % (
        r['skin']['stops'], exp_stops, r['skin']['hue_deg'], vec_angle(cb0, cr0), r['skin']['luma_pct'], yy * 100),
        abs(r['skin']['stops'] - exp_stops) < 0.01 and abs(wrap180(r['skin']['hue_deg'] - vec_angle(cb0, cr0))) < 0.1
        and abs(r['skin']['luma_pct'] - yy * 100) < 0.2))
    return ok


# ---------------------------------------------------------------------------------------------------------------------


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('scan')
    p.add_argument('--clips', default='')
    p.add_argument('--all', action='store_true')
    p.add_argument('--out', default=DEFAULT_SCAN)
    p.add_argument('--force', action='store_true')
    p.add_argument('--tiles', action='store_true', help='also run the detector on 2x2 tiles (small faces)')
    p.add_argument('--jobs', type=int, default=4)
    p = sub.add_parser('measure')
    p.add_argument('--clip', required=True)
    p.add_argument('--grades', required=True)
    p.add_argument('--grade-id', default=None)
    p.add_argument('--allow-default', action='store_true', help='measure with DEFAULT_GRADE when the clip has no grade')
    p.add_argument('--scan', default=DEFAULT_SCAN)
    p.add_argument('--frames', default='')
    p.add_argument('--body', action='store_true', help='also measure other exposed skin through the person matte')
    p.add_argument('--overlays', default=None, help='write mask overlay sheet(s) to this directory')
    p.add_argument('--full', action='store_true', help='print per-frame records, not only the summary')
    p = sub.add_parser('report')
    p.add_argument('--edl', required=True)
    p.add_argument('--grades', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--scan', default=DEFAULT_SCAN)
    p.add_argument('--overlays', action='store_true')
    p.add_argument('--allow-default', action='store_true', help='use DEFAULT_GRADE for clips without a grade')
    sub.add_parser('selftest')
    a = ap.parse_args(argv)
    try:
        _main(a)
    except SkinError as e:
        sys.stderr.write('skin.py: error: %s\n' % e)
        sys.exit(2)


def _main(a):
    if a.cmd == 'scan':
        clips = all_clips() if a.all else [c for c in a.clips.split(',') if c]
        for c in clips:
            check_clip(c)
        done = scan(clips, a.out, a.force, a.tiles, a.jobs)
        print(json.dumps({'scanned': done, 'out': a.out}))
    elif a.cmd == 'measure':
        check_clip(a.clip)
        grade, gsrc = resolve_grade(load_grades(a.grades), a.clip, a.grade_id, a.allow_default)
        if not os.path.exists(os.path.join(a.scan, '%s.json' % a.clip)):
            scan([a.clip], a.scan)
        frames = {int(x) for x in a.frames.split(',') if x} or None
        m = measure_clip(a.clip, grade, a.scan, frames, body=a.body, keep=bool(a.overlays))
        if a.overlays:
            os.makedirs(a.overlays, exist_ok=True)
            tiles = [overlay_face(r['_disp'], r['_geo'], r['_mask'], '%s f%d %s %s' % (a.clip, f['frame'], r['info']['method'], r['info']['confidence']))
                     for f in m['frames'] for r in f['faces'] if '_mask' in r]
            for k in range(0, len(tiles), 24):
                tile_sheet(tiles[k:k + 24]).save(os.path.join(a.overlays, '%s_masks_%02d.jpg' % (a.clip, k // 24 + 1)), quality=90)
            for f in m['frames']:
                bv = f.pop('_body_view', None)
                if bv is not None:     # full frame: person matte (blue) and other exposed skin (cyan)
                    img = (np.clip(bv[0], 0, 1) * 255).astype(float)
                    img[bv[2] & ~bv[1]] = img[bv[2] & ~bv[1]] * 0.7 + np.array([40, 60, 200]) * 0.3
                    img[bv[1]] = img[bv[1]] * 0.4 + np.array([0, 255, 255]) * 0.6
                    Image.fromarray(img.astype(np.uint8)).save(os.path.join(a.overlays, '%s_body_%05d.jpg' % (a.clip, f['frame'])), quality=88)
                for r in f['faces']:
                    for k in [k for k in r if k.startswith('_')]:
                        del r[k]
        m['grade_source'] = gsrc
        print(json.dumps(m if a.full else {'clip': a.clip, 'grade_source': gsrc, 'summary': m['summary']}, indent=1))
    elif a.cmd == 'report':
        res = report(a.edl, a.grades, a.out, a.scan, a.overlays, a.allow_default)
        print(open(os.path.join(a.out, 'skin_report.md')).read())  # noqa: SIM115
        print(json.dumps({'out': a.out, 'scene': res['scene']}))
    elif a.cmd == 'selftest':
        res = self_test()
        for name, good in res:
            print('%s  %s' % ('ok  ' if good else 'FAIL', name))
        sys.exit(0 if all(g for _, g in res) else 1)


if __name__ == '__main__':
    main()
