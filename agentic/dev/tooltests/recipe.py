#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
""""Grade it like my photos": the photo-recipe look (agentic/autoedit/recipe.py), the reader of the artist's photo edits
(photorecipe.py), look variants in words (lookvariant.py) and "no added grain" (artistprefs.py + looks.py).

  python3 agentic/dev/tooltests/recipe.py --out DIR [--tool PATH/gradeexport]

SYNTHETIC data only (no camera footage, no real catalog): a Kelvin-style catalog made here with known develop settings
(and tables about faces / people / clusters filled with dummy rows that must never be read), a film library with one
shoot, ffmpeg-made S-Log3 test pictures. Checked:
  reader     the matching photos are found across a 7 h camera-clock offset, the folder with the most photos wins, the
             synchronised controls are taken exactly, per-photo exposure / white balance are left out and reported, a
             control that varies is the median and reported; the photos of another shoot are not used
  gate       with the preference off the reader asks first (needs_yes) and reads nothing; a yes reads once; "always" turns it on
  privacy    an SQLite authorizer log: only photos.(path, capture_time, camera_model, lens, iso, aperture, shutter,
             has_edits, develop_json) were read; the catalog file is byte-identical afterwards; the private copy is gone
  port       each control of the port against values computed here from Kelvin's own formulas (develop.wgsl apply_hswb,
             luts.rs / tone.rs contrast, apply_tone RGBTone + highlight fade, color_block HSL, colour grading,
             vibrance / saturation, gamut soft clip), transcribed independently as scalar code: max error < 1e-6
  engine     the recipe as a grade's look (colorsci): LUT 65 vs direct evaluation; a recipe reference in a grade works
             through service.bake_table (the compare view's bakes)
  export     the ffmpeg chain (render.picture_chain with looks.prefilter before the LUT) against the numpy reference of
             the same picture (local Highlights by a guided filter in numpy, then the exact engine): stated tolerance;
             the Metal exporter against the ffmpeg chain before encoding (exportspeed's comparison): mean < 0.5,
             p99.9 < 2 ten-bit codes
  shader     the compare view's local mean (lut3d.frag's algorithm, in numpy) against the export's: stated tolerance
             (the card check fix-recipe runs the real shader in the application)
  variants   "with honey's glow", "without the glow", "a little less contrast", "no grain", "with grain"
  grain      with "no added grain" on, no look offered or rendered carries grain unless the artist asked for it
Writes OUT/recipe.json. Exit code 0 when every check passed.
"""
import argparse
import base64
import hashlib
import json
import re
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
AUTOEDIT = os.path.abspath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTOEDIT)
FAILS, RESULTS = [], {}


def check(name, ok, detail=''):
    print('%s %s %s' % ('PASS' if ok else 'FAIL', name, detail), flush=True)
    RESULTS.setdefault('checks', []).append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:2000]})
    if not ok:
        FAILS.append(name)


# ------------------------------------------------------------------------------------------------- synthetic data

SHOOT_START = 1796570000          # 2026-12-05 ~ 17:13 UTC
SHOOT_END = SHOOT_START + 2400
OFFSET_H = 7                      # the photo camera's clock runs 7 h ahead (local time stored as if UTC)

RECIPE_SYNC = {'contrast': 0.0, 'highlights': -100.0, 'shadows': 16.0, 'whites': 0.0, 'blacks': -13.0, 'vibrance': 0.0,
               'saturation': -10.0, 'hsl_hue': [0.0, 0.0, -8.0, -16.0, -6.0, 0.0, 0.0, 0.0]}


def develop_json(i, exposure, temp, gs_sat):
    return json.dumps({
        'version': 3, 'profile': 'Standard', 'wb': {'mode': 'Custom', 'temperature': temp, 'tint': 4.0 + i},
        'tone': {'exposure': exposure, 'contrast': RECIPE_SYNC['contrast'], 'highlights': RECIPE_SYNC['highlights'],
                 'shadows': RECIPE_SYNC['shadows'], 'whites': 0.0, 'blacks': RECIPE_SYNC['blacks']},
        'presence': {'texture': 0.0, 'clarity': 0.0, 'dehaze': 0.0, 'vibrance': 0.0, 'saturation': RECIPE_SYNC['saturation']},
        'tone_curve': {'rgb': [[0, 0], [1, 1]], 'red': [[0, 0], [1, 1]], 'green': [[0, 0], [1, 1]], 'blue': [[0, 0], [1, 1]],
                       'parametric': [0, 0, 0, 0], 'splits': [0.25, 0.5, 0.75]},
        'hsl': {'hue': RECIPE_SYNC['hsl_hue'], 'saturation': [0.0] * 8, 'luminance': [0.0] * 8},
        'color_grading': {'shadows': {'hue': 20.0, 'saturation': gs_sat, 'luminance': 0.0}, 'midtones': {'hue': 0.0, 'saturation': 0.0, 'luminance': 0.0},
                          'highlights': {'hue': 190.0, 'saturation': 13.0, 'luminance': 0.0}, 'global': {'hue': 0.0, 'saturation': 0.0, 'luminance': 0.0},
                          'blending': 50.0, 'balance': 0.0},
        'sharpening': {'amount': 37.0, 'radius': 1.1, 'detail': 25.0, 'masking': 0.0},
        'noise_reduction': {'luminance': 21.0, 'luminance_detail': 50.0, 'luminance_contrast': 0.0, 'color': 61.0, 'color_detail': 50.0, 'color_smoothness': 50.0},
        'effects': {'vignette_style': 'HighlightPriority', 'vignette_amount': 0.0, 'grain_amount': 12.0, 'grain_size': 25.0, 'grain_roughness': 50.0},
        'masks': []})


def make_catalog(path):
    con = sqlite3.connect(path)
    con.executescript('''
      CREATE TABLE folders (id INTEGER PRIMARY KEY, parent_id INTEGER, path TEXT NOT NULL UNIQUE, name TEXT NOT NULL);
      CREATE TABLE photos (id INTEGER PRIMARY KEY, folder_id INTEGER NOT NULL, path TEXT NOT NULL UNIQUE, file_name TEXT NOT NULL,
        file_size INTEGER NOT NULL, file_mtime INTEGER NOT NULL, content_hash TEXT NOT NULL, imported_at INTEGER NOT NULL,
        import_session INTEGER NOT NULL, capture_time INTEGER, camera_make TEXT, camera_model TEXT, lens TEXT, iso INTEGER,
        aperture REAL, shutter REAL, focal_length REAL, width INTEGER NOT NULL DEFAULT 0, height INTEGER NOT NULL DEFAULT 0,
        orientation INTEGER NOT NULL DEFAULT 1, file_type TEXT NOT NULL, is_raw INTEGER NOT NULL DEFAULT 0, meta_json TEXT NOT NULL,
        raw_info_json TEXT, rating INTEGER NOT NULL DEFAULT 0, flag INTEGER NOT NULL DEFAULT 0, color_label INTEGER NOT NULL DEFAULT 0,
        has_edits INTEGER NOT NULL DEFAULT 0, develop_json TEXT, gps_lat REAL, gps_lon REAL);
      CREATE TABLE clusters (id INTEGER PRIMARY KEY, name TEXT);
      CREATE TABLE faces (id INTEGER PRIMARY KEY, photo_id INTEGER, cluster_id INTEGER, embedding BLOB);
      CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT);
      PRAGMA journal_mode=WAL;
    ''')
    con.execute("INSERT INTO clusters VALUES (1, 'dummy cluster')")
    con.execute("INSERT INTO people VALUES (1, 'dummy person')")
    con.execute("INSERT INTO faces VALUES (1, 1, 1, x'00')")
    folders = {1: '/Photos/2026/2026-12-05 picnic', 2: '/Photos/2026/2026-12-05 phone', 3: '/Photos/2026/2026-11-20 other'}
    for i, p in folders.items():
        con.execute('INSERT INTO folders VALUES (?, NULL, ?, ?)', (i, p, os.path.basename(p)))
    rows = []
    local = OFFSET_H * 3600
    n = 0
    # 6 edited photos of the shoot (synchronised recipe; per-photo exposure / white balance; shadows split tone varies)
    for i in range(6):
        rows.append((1, SHOOT_START + local + 300 * i, 'ILCE-6500', 1, 0.3 + 0.12 * i, 4300 + 60 * i, 12.0 + i))
    rows.append((1, SHOOT_START + local + 1900, 'ILCE-6500', 0, 0, 0, 0))          # not edited
    for i in range(2):                                                         # another folder at the same time
        rows.append((2, SHOOT_START + local + 600 + i, 'iPhone', 1, 0.0, 5000, 0.0))
    for i in range(3):                                                         # another shoot, other day
        rows.append((3, SHOOT_START - 14 * 86400 + i, 'ILCE-6500', 1, 1.0, 3000, 40.0))
    for fid, t, cam, edited, ex, temp, gs in rows:
        n += 1
        p = '%s/DSC%05d.ARW' % (folders[fid], n)
        con.execute('INSERT INTO photos (folder_id, path, file_name, file_size, file_mtime, content_hash, imported_at, import_session, '
                    'capture_time, camera_make, camera_model, lens, iso, aperture, shutter, file_type, is_raw, meta_json, has_edits, '
                    'develop_json, gps_lat, gps_lon) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (fid, p, os.path.basename(p), 1000, 0, 'h%d' % n, 0, 1, t, 'SONY', cam, 'E 35mm', 800, 1.4, 0.008, 'arw', 1, '{}',
                     edited, develop_json(n, ex, temp, gs) if edited else None, 51.5, -0.1))
    con.commit()
    con.close()


def make_film(root):
    os.makedirs(root, exist_ok=True)
    import datetime as dt
    iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat()   # noqa: E731
    lib = {'clips': [{'id': 'C%04d' % i, 'source': {'path': '/Videos/2026-12-05/C%04d.MP4' % i, 'size': 1, 'mtime_ns': 0},
                      'facts': {'creation_time_utc': iso(SHOOT_START + 600 * i), 'duration_s': 30.0}} for i in range(4)],
           'groups': {'shoots': [{'id': 'shoot-01', 'title': 'Picnic', 'clips': ['C%04d' % i for i in range(4)],
                                  'start_utc': iso(SHOOT_START), 'end_utc': iso(SHOOT_END)}]},
           'summary': {'shoots': [{'id': 'shoot-01', 'title': 'Picnic'}]}}
    with open(os.path.join(root, 'library.json'), 'w') as f:
        json.dump(lib, f)


def make_profile(d):
    """A Kelvin-style generic profile with a filmic curve and a small HueSatMap (two illuminants)."""
    os.makedirs(d, exist_ok=True)
    x = np.linspace(0, 1, 257)
    y = (x / (x + 0.18)) * 1.18
    y = np.clip(y ** 0.9, 0, 1)
    hd, sd, vd = 6, 4, 1
    tabs = []
    for k in range(2):
        t = np.zeros((vd, hd, sd, 3), dtype='<f2')
        for h in range(hd):
            for s in range(sd):
                t[0, h, s] = (3.0 * math.sin(h + k), 1.0 + 0.04 * s / (sd - 1) * (1 + k), 1.0 - 0.01 * s)
        tabs.append(base64.b64encode(t.astype('<f2').tobytes()).decode())
    j = {'schema': 1, 'name': 'Sony Generic (test)', 'camera': '', 'kind': 'generic', 'illuminants': [{'code': 17, 'cct': 2850.0}, {'code': 21, 'cct': 6500.0}],
         'hsm': {'hue_div': hd, 'sat_div': sd, 'val_div': vd, 'encoding': 'f16', 'tables': tabs, 'coverage': 1.0},
         'tone_curve': {'points': 257, 'y': [float(v) for v in y]}, 'exposure_offset': -0.5, 'highlight_fade': [0.55, 0.35], 'chroma_gain': 1.09}
    with open(os.path.join(d, 'sony-generic.json'), 'w') as f:
        json.dump(j, f)


def sha(path):
    h = hashlib.sha256()
    for ext in ('', '-wal'):
        if os.path.exists(path + ext):
            with open(path + ext, 'rb') as f:
                h.update(f.read())
    return h.hexdigest()


# ------------------------------------------------------------------------------- Kelvin's formulas, as scalar code

def k_lum(c):
    import recipe as rc
    return float(np.dot(c, rc.LUM_PP))


def k_gauss(x, c, s):
    d = (x - c) / s
    return math.exp(-0.5 * d * d)


def k_hswb(c, hi, sh, wh, bk, ym):
    """develop.wgsl apply_hswb, line by line."""
    if hi == 0 and sh == 0 and wh == 0 and bk == 0:
        return list(c)
    yl = math.log2(max(k_lum(c), 1e-6))
    w_h = k_gauss(ym, 0.0, 1.5) * (1.0 if ym >= -4.0 else 0.0)
    ev = 2 * hi * w_h + 2 * sh * k_gauss(ym, -6.0, 2.0) + wh * k_gauss(yl, 0.0, 0.7) + bk * k_gauss(yl, -8.0, 1.2)
    out = [v * 2.0 ** ev for v in c]
    if bk < 0:
        black = -bk * 0.005
        slope = 1.0 / (1.0 - black)
        radius = min(0.5 * black, (1.0 - black) / 16.0)
        q = slope / (4.0 * radius)
        lo, hi_ = black - radius, black + radius
        out = [(x - black) * slope if x >= hi_ else (q * (x - lo) ** 2 if x > lo else 0.0) for x in out]
    return out


def k_contrast(e, pivot, amount):
    """kelvin-core tone.rs contrast_encoded."""
    if amount == 0:
        return e
    g = 2.0 ** (0.55 * amount)
    p = min(max(pivot, 0.05), 0.95)
    e = min(max(e, 0.0), 1.0)
    return p * (e / p) ** g if e < p else 1.0 - (1.0 - p) * ((1.0 - e) / (1.0 - p)) ** g


def k_enc(v):
    return 12.92 * max(v, 0.0) if v <= 0.0031308 else 1.055 * min(v, 1.0) ** (1 / 2.4) - 0.055


def k_dec(e):
    e = min(max(e, 0.0), 1.0)
    return e / 12.92 if e <= 0.04045 else ((e + 0.055) / 1.055) ** 2.4


def k_smooth(e0, e1, x):
    t = min(max((x - e0) / (e1 - e0), 0.0), 1.0)
    return t * t * (3 - 2 * t)


def k_master(prof_y, contrast, x):
    """luts.rs bake_tone_lut: T(x) = decode(contrast(encode(profile(x)))), sampled on 1024 points, linear between."""
    ys = np.asarray(prof_y, float)
    prof = lambda v: float(np.interp(min(max(v, 0), 1), np.linspace(0, 1, len(ys)), ys))   # noqa: E731
    pivot = k_enc(prof(0.18))
    n = 1024
    table = [k_dec(k_contrast(k_enc(prof(i / (n - 1))), pivot, contrast / 100.0)) for i in range(n)]
    p = min(max(x, 0.0), 1.0) * (n - 1)
    i0 = int(math.floor(p))
    i1 = min(i0 + 1, n - 1)
    f = p - i0
    return table[i0] * (1 - f) + table[i1] * f


def k_tone(c, prof_y, contrast, fade):
    """develop.wgsl apply_tone (RGBTone on max / min, then the highlight chroma fade), no point curves."""
    hi, lo = max(c), min(c)
    thi = k_master(prof_y, contrast, hi)
    if hi - lo < 1e-6:
        out = [thi] * 3
    else:
        tlo = k_master(prof_y, contrast, lo)
        out = [tlo + (thi - tlo) * (v - lo) / (hi - lo) for v in c]
    keep = min(max(1.0 - fade[0] * k_smooth(0.5, 1.0, lo) - fade[1] * k_smooth(1.0, 2.0, lo), 0.0), 1.0)
    if keep < 1.0:
        y = k_lum(out)
        out = [y + (v - y) * keep for v in out]
    return out


def k_band(h, i):
    import recipe as rc
    C = list(rc.HSL_CENTRES)
    c, prev, nxt = C[i], C[(i + 7) % 8], C[(i + 1) % 8]
    d = h - c
    d = d - 360.0 * round(d / 360.0)
    wr = nxt - c
    wr = wr + 360 if wr <= 0 else wr
    wl = c - prev
    wl = wl + 360 if wl <= 0 else wl
    w = 1.0 - d / wr if d >= 0 else 1.0 + d / wl
    w = min(max(w, 0.0), 1.0)
    return w * w * (3 - 2 * w)


def k_toe(x):
    k1, k2 = 0.206, 0.03
    k3 = (1 + k1) / (1 + k2)
    return 0.5 * (k3 * x - k1 + math.sqrt((k3 * x - k1) ** 2 + 4 * k2 * k3 * x))


def k_color_block(c, r):
    """develop.wgsl color_block: HSL -> grading -> vibrance / saturation (no B&W, no calibration tint)."""
    import recipe as rc
    lin = np.asarray(c) @ rc.PP_TO_709.T
    lms = np.cbrt(lin @ rc.OK_M1.T)
    lab = lms @ rc.OK_M2.T
    l, chroma, h = float(lab[0]), math.hypot(lab[1], lab[2]), math.atan2(lab[2], lab[1])
    hdeg = (math.degrees(h)) % 360.0
    cw = k_smooth(0.004, 0.05, chroma)
    if cw > 0:
        dh = sum(k_band(hdeg, i) * r['hsl_hue'][i] / 100.0 for i in range(8))
        ds = sum(k_band(hdeg, i) * r['hsl_sat'][i] / 100.0 for i in range(8))
        dl = sum(k_band(hdeg, i) * r['hsl_lum'][i] / 100.0 for i in range(8))
        h = h + math.radians(50.0) * dh * cw
        chroma = chroma * max(1.0 + ds * cw, 0.0)
        g = (2.0 ** (dl * cw)) ** (1 / 3)
        l, chroma = l * g, chroma * g
    a, b = chroma * math.cos(h), chroma * math.sin(h)
    grades = [r['grade_shadows'], r['grade_midtones'], r['grade_highlights'], r['grade_global']]
    if any(g[1] for g in grades):
        e = k_toe(min(max(l, 0.0), 1.0))
        mid = 0.5 - r['balance'] / 100.0 * 0.3
        bl = min(max(r['blending'] / 100.0, 0.0), 1.0)
        ws = (1 - k_smooth(0.0, mid, e)) * (1 - bl) + (1 - k_smooth(0.0, 1.0, e)) * bl
        wh = k_smooth(mid, 1.0, e) * (1 - bl) + k_smooth(0.0, 1.0, e) * bl
        wts = [ws, max(1 - ws - wh, 0.0), wh, 1.0]
        for (gh, gs), wi in zip(grades, wts):
            if wi <= 0 or gs == 0:
                continue
            hk = math.radians(gh)
            cm = float(rc.cmax(np.array(hk), np.array(l)))
            a += 0.6 * gs / 100.0 * wi * cm * math.cos(hk)
            b += 0.6 * gs / 100.0 * wi * cm * math.sin(hk)
        chroma = math.hypot(a, b)
        if chroma > 1e-6:
            h = math.atan2(b, a)
    if chroma > 1e-6:
        f = max(1.0 + r['saturation'] / 100.0, 0.0)
        vib = r['vibrance'] / 100.0
        if vib != 0:
            hd = math.degrees(h) % 360.0
            skin = k_smooth(25.0, 40.0, hd) * (1.0 - k_smooth(70.0, 90.0, hd))
            vw = (1.0 - k_smooth(0.0, 1.0, chroma / 0.32)) * (1.0 - 0.6 * skin) if vib > 0 else 1.0
            f *= max(1.0 + vib * vw, 0.0)
        a, b = a * f, b * f
    lin2 = ((np.array([l, a, b]) @ rc.OK_M2I.T) ** 3) @ rc.OK_M1I.T
    return np.maximum(lin2 @ rc.R709_TO_PP.T, 0.0)


def k_soft_clip(c709):
    import recipe as rc
    lab = np.cbrt(np.asarray(c709) @ rc.OK_M1.T) @ rc.OK_M2.T
    chroma = math.hypot(lab[1], lab[2])
    if chroma < 1e-4:
        return np.asarray(c709)
    cm = float(rc.cmax(np.array(math.atan2(lab[2], lab[1])), np.array(lab[0])))
    s = 0.8 * cm
    if chroma <= s:
        return np.asarray(c709)
    rng = max(cm - s, 1e-5)
    k = (s + (1 - math.exp(-(chroma - s) / rng)) * rng) / chroma
    return ((np.array([lab[0], lab[1] * k, lab[2] * k]) @ rc.OK_M2I.T) ** 3) @ rc.OK_M1I.T


def port_checks():
    import recipe as rc
    rng = np.random.default_rng(7)
    res = {}
    # hswb with a local mean, each control alone and together
    c = np.exp(rng.uniform(math.log(1e-3), math.log(3), (400, 3)))
    ym = rng.uniform(-9, 2, 400)
    for name, args in (('highlights', (-1.0, 0, 0, 0)), ('shadows', (0, 0.16, 0, 0)), ('whites', (0, 0, 0.3, 0)),
                       ('blacks', (0, 0, 0, -0.13)), ('all', (-1.0, 0.16, 0.2, -0.13))):
        a = rc.hswb(c, *args, ym=ym)
        b = np.array([k_hswb(list(c[i]), *args, ym[i]) for i in range(len(c))])
        res['hswb ' + name] = float(np.max(np.abs(a - b) / np.maximum(np.abs(b), 1e-3)))
    # contrast composed into the tone curve, RGBTone, highlight fade
    prof = rc.Profile({'tone_curve': list(np.clip(np.linspace(0, 1, 129) ** 0.8, 0, 1)), 'highlight_fade': [0.55, 0.35]})
    c = rng.uniform(0, 1.6, (200, 3))
    for amt in (0.0, -20.0, 35.0):
        a = rc.tone(c, prof, amt)
        b = np.array([k_tone(list(v), prof.curve_y, amt, prof.fade) for v in c])
        res['tone contrast %+g' % amt] = float(np.max(np.abs(a - b)))
    # colour block: HSL hue / sat / lum, grading, vibrance, saturation
    c = rng.uniform(0.0, 0.9, (300, 3)) @ np.diag([1.0, 0.95, 0.9])
    base = dict(rc.RECIPE_DEFAULT)
    for name, upd in (('hsl hue', {'hsl_hue': [10, -20, -8, -16, -6, 30, 0, -40]}), ('hsl saturation', {'hsl_sat': [20, -30, 0, 15, 0, -50, 10, 0]}),
                      ('hsl luminance', {'hsl_lum': [0, 20, -15, 0, 30, 0, -10, 5]}),
                      ('split tone', {'grade_shadows': [20.0, 18.0], 'grade_highlights': [190.0, 13.0], 'blending': 50.0, 'balance': 10.0}),
                      ('saturation', {'saturation': -10.0}), ('vibrance +', {'vibrance': 30.0}), ('vibrance -', {'vibrance': -25.0})):
        r = dict(base, **upd)
        a = rc.color_block(c, r)
        b = np.array([k_color_block(v, r) for v in c])
        res['colour ' + name] = float(np.max(np.abs(a - b)))
    c709 = rng.uniform(-0.05, 1.05, (300, 3))
    a = rc.gamut_soft_clip_709(c709)
    b = np.array([k_soft_clip(v) for v in c709])
    res['gamut soft clip'] = float(np.nanmax(np.abs(a - b)))
    return res


# ------------------------------------------------------------------------------------------------ pictures, ffmpeg

def synth_log_picture(w, h):
    """An S-Log3-like code picture: a ramp, colour patches, a bright window with a dark frame (local highlights)."""
    yy, xx = np.mgrid[0:h, 0:w] / np.array([h, w])[:, None, None]
    img = np.zeros((h, w, 3))
    img[...] = (0.30 + 0.35 * xx)[..., None]
    img[..., 0] += 0.04 * np.sin(6 * yy)
    img[..., 2] += 0.03 * np.cos(5 * xx)
    win = (xx > 0.55) & (xx < 0.85) & (yy > 0.15) & (yy < 0.55)
    img[win] = [0.78, 0.76, 0.72]
    frame = (xx > 0.52) & (xx < 0.88) & (yy > 0.12) & (yy < 0.58) & ~win
    img[frame] = [0.33, 0.32, 0.30]
    for i, col in enumerate(([0.55, 0.42, 0.36], [0.40, 0.52, 0.38], [0.36, 0.40, 0.56], [0.60, 0.52, 0.30])):
        m = (xx > 0.05 + 0.1 * i) & (xx < 0.13 + 0.1 * i) & (yy > 0.7) & (yy < 0.9)
        img[m] = col
    return np.clip(img, 0, 1)


def ffmpeg_bin():
    for p in (os.path.expanduser('~/CraftRoot/bin/ffmpeg'), shutil.which('ffmpeg') or ''):
        if p and os.access(p, os.X_OK):
            return p
    raise SystemExit('ffmpeg not found')


def write_png16(path, img):
    from PIL import Image  # noqa: F401
    h, w = img.shape[:2]
    raw = path + '.rgb48'
    (np.clip(img, 0, 1) * 65535 + 0.5).astype('<u2').tofile(raw)
    subprocess.run([ffmpeg_bin(), '-hide_banner', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-s', '%dx%d' % (w, h),
                    '-i', raw, path], check=True)
    os.remove(raw)


def ffmpeg_chain(src_png, graph, w, h):
    r = subprocess.run([ffmpeg_bin(), '-hide_banner', '-loglevel', 'error', '-i', src_png, '-vf', 'format=gbrp16le,' + graph + ',format=rgb48le',
                        '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-'], capture_output=True)
    if r.returncode:
        raise RuntimeError(r.stderr.decode()[-1500:])
    return np.frombuffer(r.stdout, '<u2').reshape(h, w, 3) / 65535.0


def shader_mean(code_img, p, tex_w):
    """lut3d.frag's local Highlights in numpy: 5 x 5 taps at the mip level (box means of 2^lod texels), mean and
    variance -> a self-guided coefficient, at the picture's shown size tex_w."""
    import recipe as rc
    H, W = code_img.shape[:2]
    th = int(round(tex_w * H / W))
    small = _resize(code_img, tex_w, th)
    lum = small @ np.asarray(p['lum'])
    lod = max(0.0, math.log2(max(1.0, p['radius'] * max(tex_w, th) / 2)))
    L = int(round(lod))
    f = 2 ** L
    mh, mw = th // f, tex_w // f
    mip = lum[:mh * f, :mw * f].reshape(mh, f, mw, f).mean((1, 3))
    long = max(tex_w, th)
    rx, ry = p['radius'] * long / tex_w, p['radius'] * long / th
    v = np.linspace(0, 1, th, endpoint=False) + 0.5 / th
    u = np.linspace(0, 1, tex_w, endpoint=False) + 0.5 / tex_w
    m = np.zeros((th, tex_w))
    m2 = np.zeros((th, tex_w))
    for i in range(-2, 3):
        for j in range(-2, 3):
            uu = np.clip(u + i * rx * 0.5, 0, 1)
            vv = np.clip(v + j * ry * 0.5, 0, 1)
            yi = np.clip(vv * mh - 0.5, 0, mh - 1)
            xi = np.clip(uu * mw - 0.5, 0, mw - 1)
            tap = _bilinear(mip, yi, xi)
            m += tap
            m2 += tap * tap
    m /= 25
    var = np.maximum(m2 / 25 - m * m, 0)
    a = var / (var + p['eps'])
    q = a * lum + (1 - a) * m
    return 3.321928 * (1023 * q - 420) / 261.5 + p['const'], small


def _resize(img, w, h):
    H, W = img.shape[:2]
    fy, fx = H // h, W // w
    return img[:h * fy, :w * fx].reshape(h, fy, w, fx, 3).mean((1, 3))


def _bilinear(a, yi, xi):
    y0 = np.floor(yi).astype(int)
    x0 = np.floor(xi).astype(int)
    y1 = np.minimum(y0 + 1, a.shape[0] - 1)
    x1 = np.minimum(x0 + 1, a.shape[1] - 1)
    fy = (yi - y0)[:, None]
    fx = (xi - x0)[None, :]
    return (a[y0][:, x0] * (1 - fx) + a[y0][:, x1] * fx) * (1 - fy) + (a[y1][:, x0] * (1 - fx) + a[y1][:, x1] * fx) * fy


# ------------------------------------------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out', required=True)
    ap.add_argument('--tool', help='an existing gradeexport (default: built into OUT/bin when Swift is there)')
    ap.add_argument('--skip-metal', action='store_true')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    os.environ['KDL_ARTIST_PREFS'] = os.path.join(out, 'preferences.json')
    os.environ['KDL_KELVIN_PROFILES'] = os.path.join(out, 'profiles')
    os.environ['KDL_EXPORT_WORK'] = os.path.join(out, 'exportwork')
    import recipe as rc
    import photorecipe as pr
    import looks as lk
    import colorsci as cs
    import lookauthor as la
    import lookvariant as lv
    import artistprefs

    # ---------------------------------------------------------------- reader, gate, privacy
    cat = os.path.join(out, 'catalog.db')
    make_catalog(cat)
    make_profile(os.environ['KDL_KELVIN_PROFILES'])
    root = os.path.join(out, 'film')
    make_film(root)
    before = sha(cat)
    r0 = None
    try:
        pr.read(root, {'shoot': 'Picnic', 'catalog': cat, 'words': 'grade it like my photos'})
    except pr.NeedsYes as e:
        r0 = str(e)
    check('gate: with the preference off the reader asks first and reads nothing', r0 is not None and not pr.ACCESS_LOG
          and not os.path.exists(os.environ['KDL_ARTIST_PREFS']), r0)
    once = pr.read(root, {'shoot': 'Picnic', 'catalog': cat, 'words': 'grade it like my photos', 'allow': True})
    check('gate: a yes for this time reads once and does not turn reading on', once.get('photos') == 6 and not artistprefs.is_on('photo_edits'))
    again = None
    try:
        pr.read(root, {'shoot': 'Picnic', 'catalog': cat, 'words': 'grade it like my photos'})
    except pr.NeedsYes as e:
        again = str(e)
    check('gate: after a yes for this time, the next ask asks again', again is not None, again)
    t = time.time()
    r = pr.read(root, {'shoot': 'Picnic', 'catalog': cat, 'words': 'yes, grade it like my photos', 'allow': True, 'remember': True})
    dt = time.time() - t
    RESULTS['reader'] = {k: v for k, v in r.items() if k != 'look'}
    check('gate: "always for my films" turns the preference on with the artist\'s words', artistprefs.is_on('photo_edits')
          and 'like my photos' in artistprefs.load()['photo_edits']['said'])
    check('reader: the 6 edited photos of the shoot, across a %+d h clock offset (%.2f s)' % (r['clock_offset_hours'], dt),
          r['photos'] == 6 and r['clock_offset_hours'] == OFFSET_H, json.dumps(RESULTS['reader'])[:600])
    check('reader: the other folder at the same time is reported, not used', r['other_folders'] == 1)
    look = json.load(open(r['look']['file']))
    rec = look['recipe']
    exact = all(abs(rec[k] - RECIPE_SYNC[k]) < 1e-9 for k in ('contrast', 'shadows', 'blacks', 'saturation', 'highlights')) \
        and rec['hsl_hue'] == RECIPE_SYNC['hsl_hue'] and rec['grade_highlights'] == [190.0, 13.0]
    check('reader: synchronised controls taken exactly', exact and set(['highlights', 'shadows', 'blacks', 'saturation', 'hsl_hue', 'grade_highlights']) <= set(r['synchronised']),
          json.dumps(rec)[:400])
    check('reader: per-photo exposure and white balance left out and reported', set(r['per_photo_left_out']) == {'exposure', 'wb_temperature', 'wb_tint'}
          and rec['exposure'] == pr.VIDEO_EXPOSURE, r['per_photo_left_out'])
    check('reader: a control that varies is the median, reported', 'grade_shadows' in r['varied'] and abs(rec['grade_shadows'][1] - 14.5) < 1e-6,
          (r['varied'], rec['grade_shadows']))
    check('reader: what video cannot carry is reported (noise reduction, sharpening, film grain); no grain added',
          {'noise reduction', 'sharpening', 'film grain'} <= set(r['not_carried']) and 'grain' not in (look.get('spatial') or {}), r['not_carried'])
    check('reader: the camera profile resolved (the maker\'s generic one) and embedded in the look', (look.get('profile') or {}).get('name') == 'Sony Generic (test)'
          and 'hsm' in look['profile'], r['profile'])
    check('reader: the look is valid, kept in the film\'s look store, not kept as the artist\'s', lk.validate(look) is look
          and la._index(root)['looks'][r['slug']]['kept'] is False and look['spatial']['local_highlights']['amount'] == -1.0)
    reads = sorted({'%s.%s' % (x[1], x[2]) for x in pr.ACCESS_LOG if x[0] == 'read'})
    others = [x for x in pr.ACCESS_LOG if x[0] != 'read']
    allowed = {'photos.' + c for c in pr.ALLOWED}
    check('privacy: only the allowed columns of photos were read', set(reads) <= allowed and not others and reads, reads)
    # a query outside the allowed set is refused by the authorizer itself
    refused = []
    with pr.private_copy(cat) as con:
        for q in ('SELECT name FROM people', 'SELECT embedding FROM faces', 'SELECT name FROM clusters', 'SELECT gps_lat FROM photos',
                  'SELECT file_name FROM photos'):
            try:
                con.execute(q).fetchall()
            except sqlite3.DatabaseError:
                refused.append(q)
    check('privacy: faces, people, clusters, place and other columns are refused', len(refused) == 5, refused)
    leftovers = [d for d in os.listdir(__import__('tempfile').gettempdir()) if d.startswith('kdl-photoedits-')]
    check('privacy: the catalog is unchanged and the private copy is gone', sha(cat) == before and not leftovers, leftovers)

    # no photo during the shoot: the nearest folder (within three days) is used and said; the artist can name the folder
    root2 = os.path.join(out, 'film2')
    global SHOOT_START, SHOOT_END
    keep = (SHOOT_START, SHOOT_END)
    SHOOT_START, SHOOT_END = keep[0] + 25 * 3600, keep[1] + 25 * 3600
    make_film(root2)
    SHOOT_START, SHOOT_END = keep
    r2 = pr.read(root2, {'shoot': 'Picnic', 'catalog': cat, 'words': 'like my photos'})
    check('reader: no photo during the shoot: the nearest edited folder is used and the distance said (%s h)' % r2.get('hours_apart'),
          r2['matched_by'] == 'nearest' and r2['photos'] == 6 and 17 <= r2['hours_apart'] <= 19 and 'hours away' in r2['text'], r2.get('text', '')[:200])
    r3 = pr.read(root2, {'shoot': 'Picnic', 'catalog': cat, 'words': 'use the picnic photos', 'photos': 'picnic'})
    check('reader: the artist names the photos ("the picnic photos"): that folder, whatever the time', r3['matched_by'] == 'named' and r3['photos'] == 6)
    bad3 = None
    try:
        pr.read(root2, {'shoot': 'Picnic', 'catalog': cat, 'photos': 'zoo'})
    except pr.NoPhotos as e3:
        bad3 = str(e3)
    check('reader: a folder that does not exist is said plainly', bad3 and 'zoo' in bad3, bad3)

    # ---------------------------------------------------------------- port against Kelvin's formulas
    pc = port_checks()
    RESULTS['port'] = pc
    for k, v in pc.items():
        check('port: %s (max error %.2e)' % (k, v), v < 1e-6)

    # ---------------------------------------------------------------- engine: LUT vs direct, service bake
    g = {'version': 2, 'exposure': 0.3, 'look': {'file': r['look']['file'], 'strength': 1.0}}
    rng = np.random.default_rng(3)
    # camera colours: a grey level with channels within +-0.08 code
    code = np.clip(rng.uniform(0.2, 0.7, (20000, 1)) + rng.uniform(-0.08, 0.08, (20000, 3)), 0, 1)
    t = time.time()
    tab = cs.bake_lut(g, 65)
    bake_s = time.time() - t
    direct = cs.grade_transform(code, g)
    via = cs.apply_lut(code, tab, 65)
    e = np.abs(direct - via) * 1023
    cube = rng.uniform(0.0, 1.0, (20000, 3))
    ec = np.abs(cs.grade_transform(cube, g) - cs.apply_lut(cube, tab, 65)) * 1023
    RESULTS['engine'] = {'lut65_max': float(e.max()), 'lut65_p99': float(np.percentile(e, 99)), 'bake65_s': round(bake_s, 3),
                         'whole_cube_p99': float(np.percentile(ec, 99)), 'whole_cube_p90': float(np.percentile(ec, 90))}
    # the recipe's own transform has kinks a 65-point LUT cannot follow exactly (the black anchor's clamp, the hard
    # display-white clip of the photo tone curve, the display gamma near black, the profile's saturation clamp): the
    # colourist's exports of 2026-12-05 were made the same way. Tolerance against regressions: mean < 3, p99 < 16
    check('engine: recipe reference in a grade, 65-point LUT vs direct: mean %.2f p99 %.2f max %.1f ten-bit codes (bake %.2f s)'
          % (e.mean(), np.percentile(e, 99), e.max(), bake_s), e.mean() < 3 and np.percentile(e, 99) < 16)
    plain = cs.grade_transform(code, {'version': 2, 'exposure': 0.3})
    check('engine: the recipe changes the picture (mean %.1f codes)' % (np.abs(direct - plain).mean() * 1023), np.abs(direct - plain).mean() * 1023 > 5)
    import service as sv
    st = sv.bake_table(g, 17, exact=False)
    check('engine: the compare view\'s bake (service.bake_table) is the recipe', np.abs(st - cs.bake_lut(g, 17)).max() < 1e-9)
    half = cs.grade_transform(code[:100], dict(g, look={'file': r['look']['file'], 'strength': 0.5}))
    check('engine: strength 0.5 is half way to the technical base', np.abs(half - (plain[:100] + direct[:100]) / 2).max() < 1e-9)

    # ---------------------------------------------------------------- export: ffmpeg chain vs numpy reference
    import render as R
    W, H = 960, 540
    img = synth_log_picture(W, H)
    src = os.path.join(out, 'syn_log.png')
    write_png16(src, img)
    img = np.asarray(img * 65535 + 0.5, np.uint16) / 65535.0
    full = lk.load_look(r['look']['file'])
    pre = lk.prefilter({'file': r['look']['file'], 'strength': 1.0}, g, W, H)
    check('export: the local Highlights stage is in the chain before the LUT', pre.startswith('split=2[kmain]') and 'guided=' in pre)
    lutp = os.path.join(out, 'recipe65.cube')
    cs.write_cube(lutp, tab, 65)
    chain = R.picture_chain('', '', W, H, False, lutp, '', 0, False, pre=pre)
    gr = chain.split(',scale=out_color_matrix')[0].split('format=gbrp16le,', 1)[1]
    ff = ffmpeg_chain(src, gr, W, H)
    pre_np = rc.apply_prefilter(img, dict(full, strength=1.0), g)
    ref = cs.grade_transform(pre_np.reshape(-1, 3), g).reshape(H, W, 3)
    e = np.abs(ff - ref) * 1023
    off_ff = ffmpeg_chain(src, pre.rstrip(','), W, H) - img
    off_np = pre_np - img
    eo = np.abs(off_ff - off_np) * 1023
    RESULTS['export_vs_engine'] = {'mean': float(e.mean()), 'p99': float(np.percentile(e, 99)), 'p999': float(np.percentile(e, 99.9)), 'max': float(e.max()),
                                   'offset_mean': float(eo.mean()), 'offset_p99': float(np.percentile(eo, 99)), 'offset_max_code': float(np.abs(off_np).max() * 1023)}
    check('export: ffmpeg chain vs engine reference: mean %.2f, p99 %.2f, p99.9 %.2f ten-bit codes (tolerance mean < 1, p99 < 10: the numpy guided filter and upsampling differ at hard edges)'
          % (e.mean(), np.percentile(e, 99), np.percentile(e, 99.9)), e.mean() < 1 and np.percentile(e, 99) < 10, RESULTS['export_vs_engine'])
    check('export: the local Highlights offset itself, ffmpeg vs numpy: mean %.2f, p99 %.2f codes (largest offset %.0f codes)'
          % (eo.mean(), np.percentile(eo, 99), np.abs(off_np).max() * 1023), eo.mean() < 1 and np.percentile(eo, 99) < 8 and np.abs(off_np).max() * 1023 > 10)
    win = (slice(int(0.25 * H), int(0.45 * H)), slice(int(0.6 * W), int(0.8 * W)))
    noloc = cs.grade_transform(img.reshape(-1, 3), g).reshape(H, W, 3)
    check('export: the bright window is pulled down by the local Highlights (%.1f codes)' % ((noloc[win] - ff[win]).mean() * 1023),
          (noloc[win] - ff[win]).mean() * 1023 > 5)

    # ---------------------------------------------------------------- the compare view's local mean (shader algorithm)
    p = rc.hl_params(dict(full, strength=1.0), g)
    ym_s, small = shader_mean(img, p, 480)
    ym_e, _ = rc.local_mean_reference(img, dict(full, strength=1.0), g)
    ym_e_small = _resize(np.repeat(ym_e[..., None], 3, -1), 480, 270)[..., 0]
    off = lambda y: p['k'] * np.exp(-0.5 * (y / 1.5) ** 2) * (y >= -4) * 1023   # noqa: E731
    d = np.abs(off(ym_s) - off(ym_e_small))
    RESULTS['shader_vs_export_offset'] = {'mean': float(d.mean()), 'p99': float(np.percentile(d, 99)), 'max': float(d.max())}
    check('shader: the view\'s local mean vs the export\'s, offset mean %.2f, p99 %.2f ten-bit codes (tolerance mean < 2, p99 < 24: 25 taps on mipmaps instead of a box filter, softer at hard edges)'
          % (d.mean(), np.percentile(d, 99)), d.mean() < 2 and np.percentile(d, 99) < 24, RESULTS['shader_vs_export_offset'])
    check('shader: the uniforms the view needs are in the look (ev_offset)', abs(full['spatial']['local_highlights']['ev_offset'] + 0.3 - p['const']) < 1e-5)

    # ---------------------------------------------------------------- Metal exporter vs ffmpeg chain
    if not a.skip_metal:
        sys.path.insert(0, HERE)
        tool = a.tool
        if not tool:
            kb = os.environ.get('KDL_BUILD') or ''   # the build folder (run-dev.sh's KDL_BUILD); without it the exporter is built in OUT
            for c in (os.path.join(kb, 'bin', 'kdenlive.app', 'Contents', 'MacOS', 'gradeexport'),
                      os.path.join(kb, 'prefix', 'bin', 'kdenlive.app', 'Contents', 'MacOS', 'gradeexport'), os.path.join(kb, 'bin', 'gradeexport')):
                if os.access(c, os.X_OK):
                    tool = c
                    break
        if not tool:
            b = os.path.join(out, 'bin')
            subprocess.run([os.path.join(AUTOEDIT, 'native', 'build.sh'), b], capture_output=True, text=True)
            tool = os.path.join(b, 'gradeexport')
        if tool and os.access(tool, os.X_OK):
            os.environ['KDL_GRADEEXPORT'] = tool
            import exportspeed as es
            import fastexport as fx
            s422, _ = es.make_sources(out, fx.FFMPEG)
            look_glow = dict(full)
            honey = json.load(open(os.path.join(AUTOEDIT, 'looks', 'warm-pastel.json')))
            look_glow['spatial'] = dict(full['spatial'], glow=honey['spatial']['glow'])
            base = {'speed_book': os.path.join(out, 'speedbook.json'), 'work': os.path.join(out, 'exportwork')}
            for label, lkd in (('recipe', full), ('recipe with glow', look_glow)):
                pl = fx.plan_clip(s422, {'version': 2, 'exposure': 0.3}, lkd, None, None, base)
                check('metal: the recipe export plans on the Metal engine (%s)' % label, pl.engine == 'metal' and 'kelvin' in (fx.parse_graph(pl.chain.replace('LUTPLACEHOLDER', '/x.cube')) or {}),
                      (pl.engine, pl.reasons))
                es.compare_prencode(fx, pl, base['work'], 30, label)
            RESULTS['metal'] = es.RESULTS.get('exact')
            FAILS.extend('metal ' + f for f in es.FAILS)
            if 'recipe' in (es.RESULTS.get('exact') or {}):
                pf = fx.plan_clip(s422, {'version': 2, 'exposure': 0.3}, full, None, None, dict(base, engine='metal'))
                rr = fx.run(pf, os.path.join(out, 'recipe_metal.mov'))
                RESULTS['metal_export'] = {k: rr[k] for k in ('engine', 'seconds', 'realtime', 'bytes')}
                check('metal: a whole recipe export passes its checks (%.1fx realtime)' % rr['realtime'], rr['checks']['pass'], rr['checks'])
                os.remove(os.path.join(out, 'recipe_metal.mov'))
        else:
            check('metal: the native exporter is available', False, 'no gradeexport (no Swift?)')

    # ---------------------------------------------------------------- variants in words
    os.makedirs(os.path.join(root, 'looks'), exist_ok=True)
    v1 = lv.variant(root, {'look': r['slug'], 'words': "this look with warm pastel's glow", 'name': 'Photo recipe with soft glow', 'check_frames': False})
    lv1 = json.load(open(v1['look']['file']))
    check('variants: "with <look>\'s glow" makes a new named look with that glow', v1['slug'] != r['slug'] and lv1['type'] == 'recipe'
          and lv1['spatial']['glow'] == honey_glow(AUTOEDIT) and 'local_highlights' in lv1['spatial'], v1.get('said'))
    v2 = lv.variant(root, {'look': v1['slug'], 'words': 'a little less contrast', 'check_frames': False})
    lv2 = json.load(open(v2['look']['file']))
    check('variants: "a little less contrast" lowers the recipe\'s contrast by half a step (%s)' % lv2['recipe'].get('contrast'),
          abs(lv2['recipe']['contrast'] - (lv1['recipe'].get('contrast', 0) - 5)) < 1e-9 and 'glow' in lv2['spatial'])
    v3 = lv.variant(root, {'look': v1['slug'], 'words': 'without the glow', 'check_frames': False})
    lv3 = json.load(open(v3['look']['file']))
    check('variants: "without the glow"', 'glow' not in (lv3.get('spatial') or {}) and 'local_highlights' in lv3['spatial'])
    t0 = cs.grade_transform(code[:2000], dict(g, look={'file': v1['look']['file']}))
    t2 = cs.grade_transform(code[:2000], dict(g, look={'file': v2['look']['file']}))
    yl = lambda x: x @ np.array([0.2126, 0.7152, 0.0722])   # noqa: E731
    check('variants: less contrast narrows the tonal spread (%.4f -> %.4f)' % (yl(t0).std(), yl(t2).std()), yl(t2).std() < yl(t0).std())
    v4 = lv.variant(root, {'look': 'filmic-soft', 'words': 'without grain and a bit less contrast', 'check_frames': False})
    lv4 = json.load(open(v4['look']['file']))
    check('variants: a built-in look "without grain and a bit less contrast"', 'grain' not in lv4.get('spatial', {}) and lv4['tone']['contrast'] < 1.08, v4.get('said'))
    v5 = lv.variant(root, {'look': r['slug'], 'words': 'with some grain', 'check_frames': False})
    lv5 = json.load(open(v5['look']['file']))
    check('variants: "with grain" marks the grain as asked for', lv5['spatial']['grain'].get('asked') is True)
    idx = la._index(root)['looks']
    check('variants: every variant is kept in the film store, the base untouched', all(s in idx for s in (v1['slug'], v2['slug'], v3['slug'], v4['slug']))
          and idx[r['slug']]['current'] == 1 and idx[v1['slug']].get('variant_of') == r['slug'])
    bad = None
    try:
        lv.variant(root, {'look': r['slug'], 'words': 'make it sing', 'check_frames': False})
    except ValueError as e2:
        bad = str(e2)
    check('variants: words it does not know are said plainly, nothing made', bad and 'no change I know' in bad, bad)
    # multi-word look names, names cut at a word boundary, the artist's literal words, no copies
    v6 = lv.variant(root, {'look': 'filmic-soft', 'words': 'with the glow of warm pastel', 'check_frames': False})
    lv6 = json.load(open(v6['look']['file']))
    check('variants: "with the glow of warm pastel" takes the whole multi-word name', lv6['spatial'].get('glow') == honey_glow(AUTOEDIT), v6.get('said'))
    v6b = lv.variant(root, {'look': 'neutral', 'words': 'with the glow of warm pastel, a little less contrast', 'check_frames': False})
    check('variants: "with the glow of warm pastel, a little less contrast" does both', 'warm pastel' in v6b['said'].lower() and 'contrast' in v6b['said'], v6b.get('said'))
    idx = la._index(root)['looks']
    titles = [idx[x]['title'] for x in (v6['slug'], v6b['slug'], v3['slug'])]
    whole = all(not any(t.lower().endswith(' ' + w[:k]) for w in ('warm', 'pastel', 'soft', 'contrast', 'without', 'with') for k in range(1, len(w)))
                for t in titles)
    check('variants: names the artist reads are whole (%s)' % ' | '.join(titles), whole and all(len(t) > 32 for t in titles[:1]))
    check('variants: slugs end at a word boundary (%s)' % ', '.join((v6['slug'], v6b['slug'])),
          all(not s.endswith(('-war', '-co', '-wit', '-pas')) for s in (v6['slug'], v6b['slug'])))
    v7 = lv.variant(root, {'look': 'filmic-soft', 'words': 'no added grain', 'check_frames': False})
    check('variants: the artist\'s words "no added grain" are understood', 'grain' not in json.load(open(v7['look']['file'])).get('spatial', {}), v7.get('said'))
    v3b = lv.variant(root, {'look': v1['slug'], 'words': 'without the glow', 'check_frames': False})
    check('variants: asking for the same variant twice makes no copy', v3b['slug'] == v3['slug'] and v3b.get('reused'), (v3b['slug'], v3['slug']))
    rr2 = pr.read(root, {'shoot': 'Picnic', 'catalog': cat, 'words': 'grade it like my photos'})
    check('reader: asking again with the same photos reuses the look (no "Like my photos 2")', rr2['slug'] == r['slug'], (rr2['slug'], r['slug']))
    check('reader: what was taken is said in film words', not re.search(r'hsl|grade highlights|grade shadows', rr2['text']), rr2['text'][:200])

    # ---------------------------------------------------------------- no added grain
    fg0 = lk.filtergraph({'name': 'filmic-soft'}, 1920, 1080)
    artistprefs.set_pref('no_added_grain', True, said='can you remove the added film grain entirely')
    fg1 = lk.filtergraph({'name': 'filmic-soft'}, 1920, 1080)
    fg2 = lk.filtergraph({'file': v5['look']['file']}, 1920, 1080)
    sp = lk.load_look('filmic-soft').get('spatial', {})
    import fastexport as fx2
    kinds = fx2.look_kind(lk.load_look('warm-pastel'))
    check('grain: with "no added grain" on, built-in looks render without grain', 'noise=' in fg0 and 'noise=' not in fg1 and 'gblur' in fg1, (len(fg0), len(fg1)))
    check('grain: looks offered (load_look, the compare view\'s spatial) carry no grain', 'grain' not in sp and 'grain' not in kinds, (sp.keys(), kinds))
    check('grain: grain the artist asked for stays', 'noise=' in fg2)
    artistprefs.set_pref('no_added_grain', False, said='bring the grain back')
    check('grain: turning it off brings grain back', 'noise=' in lk.filtergraph({'name': 'filmic-soft'}, 1920, 1080))

    with open(os.path.join(out, 'recipe.json'), 'w') as f:
        json.dump(RESULTS, f, indent=1, default=str)
    print('%d failure(s)%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return 1 if FAILS else 0


def honey_glow(autoedit):
    return json.load(open(os.path.join(autoedit, 'looks', 'warm-pastel.json')))['spatial']['glow']


if __name__ == '__main__':
    sys.exit(main())
