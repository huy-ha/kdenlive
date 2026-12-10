#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Tool test: night footage through the colour / export pipeline (grade.py night intent, light environments,
exposurehold.py, ingest/probe.py rtmd series and ISO, wbsteady.py without metadata, fastexport.py CLI / hold track /
aspect-correct glow / size from the take, native/gradeexport anisotropic blur). Synthetic footage only, made here.

  probe       an rtmd series with a null in every packet that does not repeat the tags: only real changes count;
              a saturated ISO (65535) is derived from the gain
  hold        exposurehold from a per-frame gain record (frame-accurate steps, the reference the take holds longest)
  solve       synthetic 1 fps caches: a warm lamp-lit interior on auto white balance, a cool-lit night exterior on a
              4000 K preset as the camera exposed it and the same exterior exposed 1.5 stops brighter, a held take:
              environments apart, night kept (|exposure| <= 0.25), the bright one brought down, hue-preserving flare,
              the daylight placement only offered, per-camera sensor clip
  wbsteady    a moving camera without metadata is not read as white-balance drift (wbsteady.py selftest)
  export      a 10-bit 4:2:2 take whose gain jumps +2 stops: the exporter's output holds one level (median within 3 %)
  glow        a point light on a 1.6x squeezed take, de-squeezed by the deliverable size: the halo is round (ratio
              within 3 %) on the Metal engine
  size        a noisy (ISO 51200-like) take: the size known before the run within 15 % of the file
  cli         fastexport export has --denoise / --iso / --squeeze / --canvas / --steady / --no-hold ...
usage: nightpipe.py --out DIR [--tool GRADEEXPORT] [--only a,b]
"""
import argparse
import datetime
import json
import math
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AUTO = os.environ.get('KDL_AUTOEDIT') or os.path.normpath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTO)
import numpy as np  # noqa: E402

ROWS = []
FF = os.path.join(os.path.expanduser('~/CraftRoot/bin'), 'ffmpeg')
FPS = 24000 / 1001


def check(name, ok, detail=''):
    ROWS.append({'name': name, 'ok': bool(ok), 'detail': detail})
    print('%-4s %-62s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)


def guard(name, fn):
    try:
        fn()
    except Exception as e:          # noqa: BLE001 - a missing function in an older tree is a failed check, not a crash
        check(name, False, '%s: %s' % (type(e).__name__, str(e)[:200]))


def slog3(L):
    L = np.asarray(L, np.float64)
    return np.where(L >= 0.01125, (420.0 + np.log10((L + 0.01) / 0.19) * 261.5) / 1023.0,
                    (L * (171.2102946929 - 95.0) / 0.01125 + 95.0) / 1023.0)


# ------------------------------------------------------------------------------------------------ probe / hold

def t_probe():
    from ingest import probe
    import exposurehold as EH
    s = {'shutter': [[0, '1/48'], [1, None], [29, '1/48'], [30, None]], 'gain_db': [[0, 38.0], [1, None], [29, 38.0], [30, None]],
         'iso': [[0, 65535], [1, None], [29, 65535], [30, None]], 'wb_kelvin': [[0, 4000], [1, None]]}
    ch = EH.changed_keys(s)
    check('probe: nulls are not changes during the clip', ch == [], str(ch))
    se = probe.fix_iso_series(EH.clean_series(s))
    iso = se['iso'][0][1]
    check('probe: ISO 65535 read from the gain (38 dB -> about 50800)', 50000 <= iso <= 51500 and len(se['iso']) == 1, str(se['iso']))
    s2 = {'iso': [[0, 25600], [29, 65535]], 'gain_db': [[0, 32.0], [29, 44.0]]}
    se2 = probe.fix_iso_series(EH.clean_series(s2))
    check('probe: the base ISO comes from the file\'s own unsaturated pairs', abs(se2['iso'][1][1] - 102400) < 600, str(se2['iso']))
    t = {0x810a: (3800).to_bytes(2, 'big'), 0x810b: (65535).to_bytes(2, 'big')}
    d = probe.decode_rtmd(t)
    check('probe: decode_rtmd derives a saturated ISO from the gain', 50000 <= d.get('iso', 0) <= 51500, str(d))


def t_hold():
    import exposurehold as EH
    ppf, dur = 29, 30.0
    nfr = int(round(dur * FPS))
    s = {'gain_db': [], 'shutter_s': [[0, 1 / 48.0]]}
    k = int(10 * FPS)
    for i in range(nfr):
        g = 20.0 if i < k else min(32.0, 20.0 + (i - k + 1))
        s['gain_db'] += [[i * ppf, g], [i * ppf + 1, None]]
    tr = EH.hold_track(s, nfr * ppf, dur, FPS)
    ok = tr and abs(EH.e_at(tr, 5.0) - 12 / EH.DB_PER_STOP) < 0.01 and abs(EH.e_at(tr, 20.0)) < 1e-6
    check('hold: the take holds the level it spends longest at (+12 dB later part)', ok, str(tr and tr['changes']))
    # frame accuracy: the step frames carry exactly the gain recorded for them
    errs = [abs(EH.e_at(tr, i / FPS) - (32.0 - (20.0 if i < k else min(32.0, 20.0 + (i - k + 1)))) / EH.DB_PER_STOP) for i in range(k - 3, k + 16)]
    check('hold: frame-accurate through the gain ramp', max(errs) < 1e-3, 'max error %.5f stops' % max(errs))


# ------------------------------------------------------------------------------------------------ solve

def scene_lin(kind, w=960, h=540, seed=0, gain=1.0):
    """scene-linear camera RGB (S-Gamut3.Cine-ish) of a synthetic night: ground texture under pools of lamp light, lamp
    cores, a dark surround; interior: warm lamp light on walls."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    tex = 0.6 + 0.4 * rng.random((h // 6 + 1, w // 6 + 1)).repeat(6, 0).repeat(6, 1)[:h, :w]
    if kind == 'interior':
        illum = np.array([1.75, 1.0, 0.42])
        L = 0.05 + 0.25 * np.exp(-(((xx - 0.3 * w) / (0.35 * w)) ** 2 + ((yy - 0.4 * h) / (0.5 * h)) ** 2))
        lamps = [(0.3 * w, 0.25 * h, 14)]
        rgb = (L * tex)[..., None] * illum
    else:
        illum = np.array([1.02, 1.0, 0.93])
        L = 0.08 + np.zeros((h, w))
        s_ = w / 960.0
        lamps = [(0.15 * w, 0.35 * h, 8 * s_), (0.45 * w, 0.30 * h, 7 * s_), (0.75 * w, 0.33 * h, 8 * s_), (0.9 * w, 0.4 * h, 6 * s_)]
        for lx, ly, _ in lamps:
            L += 0.35 * np.exp(-(((xx - lx) / (0.09 * w)) ** 2 + ((yy - (ly + 0.25 * h)) / (0.12 * h)) ** 2))
        rgb = (L * tex)[..., None] * illum
    for lx, ly, r in lamps:
        d = np.hypot(xx - lx, yy - ly)
        rgb += (d < r)[..., None] * 60.0 * illum
    return rgb * gain


def to_code(rgb, clip=0.886):
    return np.clip(np.minimum(slog3(rgb), clip), 0, 1)


def make_cache(root, clip, kind, n, gain_of_t, settings, start, hold=None):
    from PIL import Image
    d = os.path.join(root, 'frames_log', clip)
    os.makedirs(d, exist_ok=True)
    for i in range(n):
        code = to_code(scene_lin(kind, seed=i % 3, gain=gain_of_t(i)))
        Image.fromarray((code * 255 + 0.5).astype(np.uint8)).save(os.path.join(d, '%05d.jpg' % (i + 1)), quality=95)
    return {'clip': clip, 'frames_log_dir': d, 'n_cached_frames': n, 'frame_times': [float(i) for i in range(n)], 'frame_times_basis': 'frame',
            'frame_step_s': 1, 'duration_s': float(n), 'fps': FPS, 'width': 3840, 'height': 2160, 'creation_time_utc_container': start,
            'camera_model': 'ILME-FX3A', 'camera_settings_at_start': settings, 'camera_settings_changed_during_clip': [],
            'lens_reports_aperture': False, 'exposure_hold': hold}


def t_solve(work):
    import grade
    import exposurehold as EH
    root = os.path.join(work, 'cache')
    shutil.rmtree(root, ignore_errors=True)
    t0 = datetime.datetime(2026, 12, 9, 6, 0, 0)
    st = lambda m: (t0 + datetime.timedelta(minutes=m)).strftime('%Y-%m-%dT%H:%M:%S.000000Z')   # noqa: E731
    auto = {'shutter': '1/48', 'shutter_s': 1 / 48.0, 'gain_db': 20.0, 'iso': 6400, 'wb_mode': 'auto', 'wb_kelvin': 3000,
            'gamma': 'S-Gamut3.Cine/S-Log3', 'awb_mode': 'Automatic'}
    pre = dict(auto, wb_mode='preset', wb_kelvin=4000, awb_mode='Preset', gain_db=38.0, iso=65535)
    pre2 = dict(pre, gain_db=26.0, iso=12800)
    # a held take: gain +2 stops at 6 s (its record), the pictures follow the gain
    nfr = int(12 * FPS)
    s = {'gain_db': [[0, 26.0]] + [[int(6 * FPS + j) * 29, 26.0 + 2 * (j + 1)] for j in range(6)], 'shutter_s': [[0, 1 / 48.0]]}
    hold = EH.hold_track(s, nfr * 29, 12.0, FPS)
    recs = [make_cache(root, 'S001', 'interior', 12, lambda i: 1.0, auto, st(0)),
            make_cache(root, 'S002', 'interior', 12, lambda i: 1.3, auto, st(3)),
            make_cache(root, 'S003', 'exterior', 12, lambda i: 1.0, pre, st(8)),
            make_cache(root, 'S004', 'exterior', 12, lambda i: 2 ** 1.5, pre2, st(11)),
            make_cache(root, 'S005', 'exterior', 12, lambda i: 1.0 if i < 6 else 2 ** (12 / EH.DB_PER_STOP), pre2, st(14), hold),
            make_cache(root, 'S006', 'exterior', 12, lambda i: 1.2, pre, st(17))]
    stats = {r['clip']: grade.measure_clip(r, {}, os.path.join(work, 'samples')) for r in recs}
    g, rep = grade.solve(stats, [[r['clip'] for r in recs]])
    ev = grade.solve.last['evidence']
    env = {k: ev[k].get('environment') for k in g}
    check('solve: interiors and exteriors are in different light environments',
          env['S001'] == env['S002'] and env['S003'] == env['S004'] == env['S006'] and env['S001'] != env['S003'], str(env))
    check('solve: a night exterior keeps the camera\'s exposure (|e| <= 0.25)', abs(g['S003']['exposure']) <= 0.25 and abs(g['S006']['exposure']) <= 0.25,
          'S003 %+.2f S006 %+.2f' % (g['S003']['exposure'], g['S006']['exposure']))
    check('solve: the take exposed like dusk comes down towards the night key', g['S004']['exposure'] < -0.4, '%+.2f' % g['S004']['exposure'])
    offers = (grade.solve.last.get('offers') or {})
    check('solve: lifting the night is only offered (the daylight placement kept as an offer)',
          any('lift' in (offers.get(k) or {}) for k in ('S003', 'S005', 'S006')) and g['S003']['exposure'] <= 0.25,
          json.dumps({k: v for k, v in offers.items()})[:160])
    bl = [g[k].get('black', [0, 0, 0]) for k in ('S003', 'S004', 'S005', 'S006')]
    check('solve: night blacks are hue-preserving flare, never per-channel black', all(max(b) == 0 for b in bl) and all(0 <= g[k].get('flare', 0) <= 0.012 for k in ('S003', 'S004', 'S005', 'S006')),
          ' '.join('%s %.4f' % (k, g[k].get('flare', -1)) for k in ('S003', 'S004', 'S005', 'S006')))
    check('solve: the held take is measured through its hold and carries it to the export', bool(g['S005'].get('exposure_hold')) and ev['S005'].get('low_key'), '')
    check('solve: sensor clip from this camera\'s own clipped lamps (0.886), not the a6500 default', all(abs(g[k].get('clip_code', 0) - 0.886) < 0.01 for k in g),
          ' '.join('%.3f' % g[k].get('clip_code', 0) for k in sorted(g)))
    check('solve: ISO 65535 is read from the gain in the measurement', stats['S003']['iso'] != 65535, str(stats['S003']['iso']))


# ------------------------------------------------------------------------------------------------ export

def write_take(path, n, w, h, frame_fn, bitrate='40M', video_range=False):
    rg = 'tv' if video_range else 'pc'
    cmd = [FF, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'yuv422p10le', '-s', '%dx%d' % (w, h),
           '-r', '24000/1001', '-color_range', rg, '-i', '-', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo',
           '-c:v', 'hevc_videotoolbox', '-profile:v', 'main42210', '-pix_fmt', 'p210le', '-b:v', bitrate, '-g', '12',
           '-color_range', rg, '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-tag:v', 'hvc1',
           '-c:a', 'pcm_s16le', '-t', '%.4f' % (n / FPS), path]
    pr = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for t in range(n):
        rgb = frame_fn(t)                      # S-Log3 code 0..1, (h, w, 3)
        R, G, B = rgb[..., 0], rgb[..., 1], rgb[..., 2]
        Y = 0.2126 * R + 0.7152 * G + 0.0722 * B
        cb = (B - Y) / 1.8556 + 0.5
        cr = (R - Y) / 1.5748 + 0.5
        cb = 0.5 * (cb[:, 0::2] + cb[:, 1::2])
        cr = 0.5 * (cr[:, 0::2] + cr[:, 1::2])
        q = lambda a: np.clip(np.rint(a * 1023), 0, 1023).astype('<u2')   # noqa: E731
        if video_range:
            qy = lambda a: np.clip(np.rint(64 + a * 876), 0, 1023).astype('<u2')            # noqa: E731
            qc = lambda a: np.clip(np.rint(512 + (a - 0.5) * 896), 0, 1023).astype('<u2')   # noqa: E731
            pr.stdin.write(qy(Y).tobytes() + qc(cb).tobytes() + qc(cr).tobytes())
            continue
        pr.stdin.write(q(Y).tobytes() + q(cb).tobytes() + q(cr).tobytes())
    pr.stdin.close()
    if pr.wait() != 0:
        raise SystemExit('could not encode the synthetic take')


def decode_luma(path, w, h):
    raw = subprocess.run([FF, '-v', 'error', '-i', path, '-vf', 'format=gray16le', '-f', 'rawvideo', '-'], capture_output=True).stdout
    return np.frombuffer(raw, '<u2').reshape(-1, h, w).astype(np.float64) / 65535.0


def base_grade():
    return {'version': 2, 'gamma': 'S-Log3', 'gamut': 'S-Gamut3.Cine', 'exposure': 0.0, 'scene_white': 'auto', 'clip_code': 0.886}


def opts(work, **kw):
    o = {'work': os.path.join(work, 'fx'), 'speed_book': os.path.join(work, 'fx', 'speed.json'), 'record': False, 'cache': False,
         'cache_dir': os.path.join(work, 'fx', 'cache')}
    o.update(kw)
    return o


def t_export(work):
    import fastexport as FX
    import exposurehold as EH
    w, h, n, k = 640, 360, 48, 24
    src = os.path.join(work, 'gainjump.mov')
    base = scene_lin('exterior', w, h, seed=1) * 2.0 + 0.004
    write_take(src, n, w, h, lambda t: to_code(base * (1.0 if t < k else 4.0)))
    s = {'gain_db': [[0, 20.0], [k * 29, 32.04]], 'shutter_s': [[0, 1 / 48.0]]}
    tr = EH.hold_track(s, n * 29, n / FPS, FPS)
    g = dict(base_grade(), exposure_hold=tr)
    out = os.path.join(work, 'held.mp4')
    p = FX.plan_clip(src, g, options=opts(work))
    r = FX.run(p, out)
    y = decode_luma(out, w, h)
    m = np.median(y.reshape(len(y), -1), 1)
    a, b = float(np.median(m[4:k - 2])), float(np.median(m[k + 2:n - 4]))
    check('export: the gain jump is held (median before / after within 3 %)', abs(b / a - 1) < 0.03 and r['engine'] == 'metal',
          'before %.4f after %.4f (%+.1f %%), engine %s, nodes %d' % (a, b, 100 * (b / a - 1), r['engine'], p.wb_nodes))
    p2 = FX.plan_clip(src, g, options=opts(work, hold=False))
    FX.run(p2, out)
    y2 = decode_luma(out, w, h)
    m2 = np.median(y2.reshape(len(y2), -1), 1)
    check('export: hold off -> the jump as shot (control)', float(np.median(m2[k + 2:n - 4])) / float(np.median(m2[4:k - 2])) > 1.3, '')


def t_glow(work):
    import fastexport as FX
    import looks
    w, h, n, sq = 1280, 720, 6, 1.6
    src = os.path.join(work, 'squeezed.mov')
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    # a round lamp on the screen is an ellipse 1/1.6 as wide in the squeezed file
    d = np.hypot((xx - w / 2) * sq, yy - h / 2)
    img = 0.002 + (d < 10)[..., None] * np.array([40.0, 40.0, 40.0])
    write_take(src, n, w, h, lambda t: to_code(img))
    lk = looks.load_look(os.path.join(AUTO, 'looks', 'filmic-soft.json')) if hasattr(looks, 'load_look') else json.load(open(os.path.join(AUTO, 'looks', 'filmic-soft.json')))
    lk = json.loads(json.dumps(lk))
    lk['spatial'] = {'glow': {'amount': 0.9, 'threshold': 0.5, 'radius': 14, 'tint': [1.0, 1.0, 1.0]}}
    oh = int(round(h / sq / 2)) * 2
    out = os.path.join(work, 'glow.mp4')
    p = FX.plan_clip(src, base_grade(), look=lk, options=opts(work, size=(w, oh), glow_scale=1))
    r = FX.run(p, out)
    y = decode_luma(out, w, oh)[2]
    _yy, _xx = np.nonzero(y > 0.5 * y.max())
    cy, cx = int(round(_yy.mean())), int(round(_xx.mean()))      # the lamp's centre (its clipped core is flat)
    bg = float(np.median(y))
    # the halo's extent along the row and the column through the lamp's centre, at 20, 10, 5 and 2 % of its height
    # above the background (the core is round in both cases; the halo is what the blur makes)
    row, col = y[cy, :] - bg, y[:, cx] - bg
    lv = (0.2, 0.1, 0.05, 0.02)
    wx = [int((row > l * row.max()).sum()) for l in lv]
    wy = [int((col > l * col.max()).sum()) for l in lv]
    ratio = sum(wx) / float(sum(wy))
    check('glow: a lamp\'s halo is round after the de-squeeze (ratio within 3 %)', abs(ratio - 1) < 0.03 and r['engine'] == 'metal',
          'across / down %.3f (widths at 20/10/5/2 %%: %s / %s px), engine %s' % (ratio, wx, wy, r['engine']))


def t_anasteady(work):
    """[anamorphic] a steadied 1.6x take (full range and video range) exports on the native path, de-squeezed whole at
    the lens's shape (canvas = width x height / 1.6), the disc round (not stretched), and the steadying warp applied
    where the transform predicts (a shift and a 0.9 zoom)."""
    import fastexport as FX
    w, h, n, sq = 1280, 720, 8, 1.6
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    xs, ys, rad = 0.40 * w, 0.45 * h, 90.0             # a disc, round on the screen (an ellipse 1/1.6 wide in the file)
    d = np.hypot((xx - xs) * sq, yy - ys)
    img = to_code(0.02 + (d < rad)[..., None] * np.array([0.6, 0.6, 0.6]))
    cx, cy, k = 0.46, 0.52, 0.9
    track = {'format': 'kdenlive-steady-track', 'version': 1, 'fields': ['cx', 'cy', 'angle', 'k'],
             'frames': [[cx, cy, 0.0, k]] * n, 'cropUsed': 10.0, 'maxCrop': 10.0}
    tpath = os.path.join(work, 'ana.kdsteady.json')
    json.dump(track, open(tpath, 'w'))
    oh = int(round(h / sq)) // 2 * 2
    for vr in (False, True):
        tag = 'video range' if vr else 'full range'
        src = os.path.join(work, 'ana_%s.mov' % ('tv' if vr else 'pc'))
        write_take(src, n, w, h, lambda t: img, video_range=vr)
        out = os.path.join(work, 'ana_out.mp4')
        try:
            p = FX.plan_clip(src, base_grade(), options=opts(work, squeeze=sq, canvas=(w, oh), stab=tpath))
            r = FX.run(p, out)
        except Exception as e:  # noqa: BLE001
            check('anamorphic steadied (%s): exported' % tag, False, '%s: %s' % (type(e).__name__, str(e)[:200]))
            continue
        y = decode_luma(out, w, oh)[n // 2]
        on = y > 0.5 * (y.max() + np.median(y))
        oy, ox = np.nonzero(on)
        bw, bh = ox.max() - ox.min() + 1, oy.max() - oy.min() + 1
        # where the transform puts the disc: u = (xs / W - cx) / k + 0.5 of the output width, likewise v
        px, py = ((xs / w - cx) / k + 0.5) * w, ((ys / h - cy) / k + 0.5) * oh
        ok_shape = abs(bw / float(bh) - 1) < 0.04
        ok_warp = abs(ox.mean() - px) < 3 and abs(oy.mean() - py) < 3 and abs(bh - 2 * rad / k / sq) < 4
        check('anamorphic steadied (%s): native engine, de-squeezed whole (%dx%d)' % (tag, w, oh),
              r['engine'] == 'metal' and getattr(p, 'out_size', None) == (w, oh), 'engine %s, out %s' % (r['engine'], getattr(p, 'out_size', None)))
        check('anamorphic steadied (%s): the disc is round, nothing stretched (within 4 %%)' % tag, ok_shape, '%d x %d px' % (bw, bh))
        check('anamorphic steadied (%s): the steadying warp is applied where predicted (3 px)' % tag, ok_warp,
              'centre %.1f, %.1f (want %.1f, %.1f), height %d (want %.0f)' % (ox.mean(), oy.mean(), px, py, bh, 2 * rad / k / sq))
        os.remove(out)
        os.remove(src)
    os.remove(tpath)


def t_noise8(work):
    """[noise] an 8-bit 4:2:0 take (the ffmpeg chain): the artist's noise level is applied whatever the ISO (it was
    ignored without an ISO or below 3200, so the picture, size and time never changed), and the export's estimate is
    measured on the take for each level (export._book_estimate refuses a size from other footage)."""
    import fastexport as FX
    import export as EX
    src = os.path.join(work, 'eight.mp4')
    subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=24000/1001,noise=alls=14:allf=t',
                    '-t', '3', '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '12', '-pix_fmt', 'yuv420p', src], check=True)
    sizes, chains = {}, {}
    for d in ('off', 'a little', 'strong'):
        p = FX.plan_clip(src, base_grade(), options=opts(work, denoise=d, quality=82))
        out = os.path.join(work, 'eight_out.mp4')
        FX.run(p, out)
        sizes[d], chains[d] = os.path.getsize(out), (p.engine, p.kind, 'hqdn3d' in p.chain)
        os.remove(out)
    check('noise (8-bit): a chosen level is applied on the ffmpeg chain without an ISO',
          chains['off'][2] is False and chains['a little'][2] and chains['strong'][2] and '+denoise' in chains['a little'][1], chains)
    check('noise (8-bit): the file follows the level (smaller when cleaned)', sizes['strong'] < sizes['a little'] < sizes['off'], sizes)
    check('noise: the export estimate takes a size only when measured on the take',
          'this take' in open(EX.__file__).read().split('def _book_estimate', 1)[1].split('def plan', 1)[0], '')
    os.remove(src)


def t_size(work):
    import fastexport as FX
    w, h, n = 1920, 1080, 168          # 7 s: the probe (3 pieces of 24 frames) sees under half of it
    src = os.path.join(work, 'noisy.mov')
    rng = np.random.default_rng(5)
    base = scene_lin('exterior', w, h, seed=2) * 4.0 + 0.003

    def fr(t):
        # ISO 51200-like: linear-light noise var = a L + b + (k L)^2 (tooltests/denoise.py NOISE fit), fine grain
        a, b, kk = 3.5e-4, 2.8e-6, 0.027
        L = base + rng.standard_normal(base.shape[:2])[..., None] * np.sqrt(a * base + b + (kk * base) ** 2)
        return to_code(np.maximum(L, -0.01))
    write_take(src, n, w, h, fr, bitrate='120M')
    out = os.path.join(work, 'noisy_out.mp4')
    p = FX.plan_clip(src, base_grade(), options=opts(work, quality=70, speed_book=os.path.join(work, 'fx', 'empty_book.json'), size_probe=True))
    est = p.estimate['bytes']
    r = FX.run(p, out)
    real = os.path.getsize(out)
    check('size: the size known before the run is within 15 % of the file (noisy take)', abs(est / real - 1) < 0.15,
          'estimate %.1f MB, file %.1f MB (%+.0f %%), basis %s, probe %.1f s' % (est / 1e6, real / 1e6, 100 * (est / real - 1),
                                                                    p.estimate.get('size_basis') or p.estimate.get('basis'), p.estimate.get('size_seconds') or 0))


def t_cli():
    r = subprocess.run([sys.executable, os.path.join(AUTO, 'fastexport.py'), 'export', '--help'], capture_output=True, text=True)
    need = ['--denoise', '--iso', '--squeeze', '--canvas', '--steady', '--stab', '--no-headroom', '--no-hold']
    miss = [x for x in need if x not in r.stdout]
    check('cli: fastexport export has the API\'s options', not miss, 'missing ' + ' '.join(miss) if miss else '')


def t_wbsteady():
    r = subprocess.run([sys.executable, os.path.join(AUTO, 'wbsteady.py'), 'selftest'], capture_output=True, text=True)
    line = [x for x in r.stdout.splitlines() if 'moving camera without metadata' in x]
    check('wbsteady: a moving camera without metadata is not drift', bool(line) and line[0].startswith('PASS'), (line or ['(no such check)'])[0][-60:])
    check('wbsteady: its selftest passes', r.returncode == 0, r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-200:])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--tool')
    ap.add_argument('--only')
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    if a.tool:
        os.environ['KDL_GRADEEXPORT'] = a.tool
    only = set(a.only.split(',')) if a.only else None
    steps = [('probe', lambda: t_probe()), ('hold', lambda: t_hold()), ('solve', lambda: t_solve(a.out)), ('wbsteady', t_wbsteady),
             ('export', lambda: t_export(a.out)), ('glow', lambda: t_glow(a.out)), ('anasteady', lambda: t_anasteady(a.out)), ('noise8', lambda: t_noise8(a.out)), ('size', lambda: t_size(a.out)), ('cli', t_cli)]
    for name, fn in steps:
        if only is None or name in only:
            guard(name, fn)
    for f in os.listdir(a.out):
        if f.endswith(('.mov', '.mp4')):
            os.remove(os.path.join(a.out, f))
    json.dump(ROWS, open(os.path.join(a.out, 'nightpipe.json'), 'w'), indent=1)
    bad = [r['name'] for r in ROWS if not r['ok']]
    print('%d checks, %d failed' % (len(ROWS), len(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
