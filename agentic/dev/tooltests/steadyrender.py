#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Tool test: the steadied render in the fast exporter (README "Steadied export"; agentic/autoedit/fastexport.py,
native/gradeexport.swift + Kernels.metal k_warp, steady.py).

Synthetic footage with KNOWN camera motion: an analytic scene (band-limited plane waves, soft edges, a smooth ramp band
for banding) rendered exactly at every pixel for a scripted camera pose per frame (shift x / y, roll; optionally a
rolling-shutter read-out: every row at its own time), 10-bit 4:2:2 full-range HEVC with a PCM sound track that ticks once
a second. Then:
  resampler   lanczos3 + anti-ringing clamp against bilinear / Catmull-Rom / Mitchell / plain lanczos3 on an analytic
              scene (error in 10-bit codes, overshoot on a step, mean light): the reason for the kernel's choice
  plan        steady.survey + plan on the take (crop 4 %), the transform track
  shake       residual shake of the rendered export (phase correlation on the decoded file, path minus its 0.25 s
              smoothing, % of the frame width) before vs after; also the scripted (known) shake
  inside      every frame's kept frame inside the source (the exporter's own mapping, corners) and the exporter refuses a
              track that is not
  crop        crop used <= the artist's maximum (fixed and eased zoom); eased keeps more of the frame in the calm half
  10-bit      the ramp band: distinct code values and largest step, steadied vs un-steadied export (no banding)
  sync        frame count, duration and the sound identical to the camera file (and to the un-steadied export)
  cache       pre-render cache: a crop changed in one passage re-renders only that passage's segment(s)
  rolling     a rolling-shutter take: lean (top vs bottom shift) left after steadying with and without the correction;
              the read-out time the survey measures against the scripted one
  speed       exporter fps with and without steadying: 4K full size, 4K -> 1080p direct delivery, 1080p; GPU ms per
              frame (no encoder)
  trial       steady.py try: before / after at full quality through the exporter, worst and typical passages

usage: steadyrender.py --out DIR [--tool GRADEEXPORT] [--skip-speed]
"""
import argparse
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
AUTO = os.path.normpath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTO)
import numpy as np  # noqa: E402

FPS = 24
W, H = 1920, 1080
ROWS = []


def check(name, ok, detail=''):
    ROWS.append({'name': name, 'ok': bool(ok), 'detail': detail})
    print('%-4s %-52s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)


# ------------------------------------------------------------------------------------------------ synthetic footage

def _scene_parts(seed=5):
    rng = np.random.default_rng(seed)
    r = rng.uniform(0.006, 0.16, 28)
    t = rng.uniform(0, 2 * np.pi, 28)
    waves = np.stack([r * np.cos(t), r * np.sin(t), rng.uniform(0, 2 * np.pi, 28), rng.uniform(0.008, 0.03, 28)], 1)
    edges = [(np.cos(a), np.sin(a), c, h) for a, c, h in zip(rng.uniform(0, np.pi, 7), rng.uniform(-700, 700, 7), rng.uniform(0.04, 0.09, 7))]
    cw = np.stack([rng.uniform(-0.004, 0.004, 4), rng.uniform(-0.004, 0.004, 4), rng.uniform(0, 6.28, 4), rng.uniform(0.02, 0.05, 4)], 1)
    return waves, edges, cw


SCENE = _scene_parts()
RAMP_Y = 230.0          # world rows above this are a pure smooth ramp (banding check)


def render_frame(tx, ty, th, w=W, h=H):
    """Full-range Y, Cb, Cr (0..1, float64) of the scene for the camera pose: pixel centre p maps to the world point
    C + R(th) (p - C) + (tx, ty). tx / ty may be per row (arrays of h: rolling shutter); th is per frame."""
    waves, edges, cw = SCENE
    x = np.arange(w) + 0.5 - w / 2
    y = np.arange(h) + 0.5 - h / 2
    tx = np.broadcast_to(np.asarray(tx, np.float64), (h,))
    ty = np.broadcast_to(np.asarray(ty, np.float64), (h,))
    c, s = np.cos(th), np.sin(th)
    # world X = C + c x - s y + tx(y), world Y = C + s x + c y + ty(y): each a function of x plus a function of y
    Xa, Xb = c * x, -s * y + tx              # X = Xa[x] + Xb[y] (relative to the centre)
    Ya, Yb = s * x, c * y + ty

    def wavesum(wv):
        A = 2 * np.pi * (np.outer(wv[:, 0], Xa) + np.outer(wv[:, 1], Ya))            # (k, w)
        B = 2 * np.pi * (np.outer(wv[:, 0], Xb) + np.outer(wv[:, 1], Yb)) + wv[:, 2:3]  # (k, h)
        L = np.concatenate([np.cos(B) * wv[:, 3:4], -np.sin(B) * wv[:, 3:4]], 0)     # cos(A+B) = cosA cosB - sinA sinB
        R = np.concatenate([np.cos(A), np.sin(A)], 0)
        return L.T @ R
    Y = 0.44 + wavesum(waves)
    for ex, ey, e0, eh in edges:
        Y += eh * np.tanh((np.add.outer(ex * Xb + ey * Yb, ex * Xa + ey * Ya) - e0) / 0.9)
    wy = np.add.outer(Yb, Ya) + h / 2      # world Y
    wx = np.add.outer(Xb, Xa) + w / 2
    m = 0.5 * (1 + np.tanh((RAMP_Y - wy) / 1.5))
    ramp = 0.22 + 0.30 * (wx + 300) / (w + 600)
    Y = m * ramp + (1 - m) * Y
    Cb = 0.5 + (1 - m) * wavesum(cw[:2])
    Cr = 0.5 + (1 - m) * wavesum(cw[2:])
    return np.clip(Y, 0, 1), np.clip(Cb, 0, 1), np.clip(Cr, 0, 1)


def pose_main(n):
    """Scripted camera of the main take (pixels / radians per frame): 0-6 s a little shake, 6-12 s heavy shake with a
    slow pan and a jolt at 9 s."""
    t = np.arange(n) / FPS
    heavy = t >= 6
    amp = np.where(heavy, 3.0, 1.0)
    tx = amp * (6 * np.sin(2 * np.pi * 4.1 * t) + 3 * np.sin(2 * np.pi * 7.3 * t + 1)) + np.where(heavy, 25 * (t - 6), 0)
    ty = amp * 4 * np.sin(2 * np.pi * 3.3 * t + 0.5)
    th = amp * 0.0012 * np.sin(2 * np.pi * 2.7 * t)
    j = (t >= 9) & (t < 9.3)
    tx = tx + np.where(j, 40 * np.sin(np.pi * (t - 9) / 0.3), 0)
    return np.stack([tx, ty, th], 1)


def pose_rs(n, frames=None):
    """the rolling-shutter take's camera: fast sideways tremor; FRAMES: fractional frame times (each row its own)"""
    t = (np.arange(n) if frames is None else np.asarray(frames, np.float64)) / FPS
    return np.stack([10 * np.sin(2 * np.pi * 5.0 * t) + 4 * np.sin(2 * np.pi * 8.3 * t), 2 * np.sin(2 * np.pi * 2 * t), 0 * t], 1)


def make_take(path, poses, readout=0.0, w=W, h=H, pose_fn=None):
    """Encode the scripted take (10-bit 4:2:2 full range HEVC, 24 fps, PCM sound ticking every second)."""
    n = len(poses)
    ff = os.path.join(os.path.expanduser('~/CraftRoot/bin'), 'ffmpeg')
    cmd = [ff, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'yuv422p10le', '-s', '%dx%d' % (w, h),
           '-r', str(FPS), '-i', '-', '-f', 'lavfi', '-i', "aevalsrc='0.4*sin(2*PI*1000*t)*lt(mod(t,1),0.02)':s=48000:d=%g" % (n / FPS),
           '-c:v', 'hevc_videotoolbox', '-profile:v', 'main42210', '-pix_fmt', 'p210le', '-q:v', '80', '-g', '24',
           '-color_range', 'pc', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-tag:v', 'hvc1',
           '-c:a', 'pcm_s16le', '-shortest', path]
    pr = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for i in range(n):
        if readout > 0:
            # every row at its own time: row y read (y / h) * readout frames after the first row (the camera's
            # pose at exactly that time, from POSE_FN)
            pr_ = pose_fn(n, i + (np.arange(h) + 0.5) / h * readout)
            Y, Cb, Cr = render_frame(pr_[:, 0], pr_[:, 1], poses[i, 2], w, h)
        else:
            Y, Cb, Cr = render_frame(poses[i, 0], poses[i, 1], poses[i, 2], w, h)
        q = lambda a: np.clip(np.rint(a * 1023), 0, 1023).astype('<u2')
        pr.stdin.write(q(Y).tobytes() + q(0.5 * (Cb[:, 0::2] + Cb[:, 1::2])).tobytes() + q(0.5 * (Cr[:, 0::2] + Cr[:, 1::2])).tobytes())
    pr.stdin.close()
    if pr.wait() != 0:
        raise SystemExit('could not encode the synthetic take')
    return path


# ------------------------------------------------------------------------------------------------ measuring files

def gray_frames(path, w=480, h=270, fmt='gray'):
    ff = os.path.join(os.path.expanduser('~/CraftRoot/bin'), 'ffmpeg')
    r = subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-i', path, '-map', '0:v:0', '-vf', 'scale=%d:%d:flags=area' % (w, h),
                        '-pix_fmt', fmt, '-f', 'rawvideo', '-'], capture_output=True)
    dt = np.uint8 if fmt == 'gray' else np.dtype('<u2')
    return np.frombuffer(r.stdout, dt).reshape(-1, h, w).astype(np.float32)


def motion(frames, rows=None):
    """frame-to-frame (dx, dy) by phase correlation (steady._peaks), optionally of a band of rows only"""
    import steady
    g = frames if rows is None else frames[:, rows[0]:rows[1]]
    g = g - g.mean(axis=(1, 2), keepdims=True)
    win = steady._hann(g.shape[1], g.shape[2])
    dx, dy, _ = steady._peaks(g[:-1] * win, g[1:] * win)
    return dx, dy


def shake_pct(frames):
    """residual shake: the measured path minus its 0.25 s smoothing, RMS, % of the frame width (as steady.jitter_pct)"""
    import steady
    dx, dy = motion(frames)
    w, h = frames.shape[2], frames.shape[1]
    P = np.zeros((len(frames), 3))
    P[1:, 0] = np.cumsum(dx) / w
    P[1:, 1] = np.cumsum(dy) / h
    return steady.jitter_pct(P, FPS, w / h)


def known_shake_pct(poses):
    import steady
    P = np.zeros((len(poses), 3))
    P[:, 0] = -poses[:, 0] / W
    P[:, 1] = -poses[:, 1] / H
    return steady.jitter_pct(P, FPS, W / H)


def probe_streams(path):
    ffp = os.path.join(os.path.expanduser('~/CraftRoot/bin'), 'ffprobe')
    r = subprocess.run([ffp, '-v', 'error', '-count_packets', '-show_entries', 'stream=codec_type,nb_read_packets,duration,start_time,pix_fmt,width,height',
                        '-of', 'json', path], capture_output=True, text=True)
    return {s['codec_type']: s for s in json.loads(r.stdout).get('streams', [])}


# ------------------------------------------------------------------------------------------------ checks

def resampler_check():
    """The reason for the kernel's resampler, measured (the same numbers as Kernels.metal's comment)."""
    from math import erf
    rng = np.random.default_rng(3)
    w, h = 480, 270
    fr = [(r * np.cos(t), r * np.sin(t), rng.uniform(0, 6.28), rng.uniform(0.002, 0.008)) for r, t in zip(rng.uniform(0.02, 0.38, 40), rng.uniform(0, 6.28, 40))]
    verf = np.vectorize(erf)

    def scene(X, Y):
        v = 0.45 + 0.0004 * X
        for fx, fy, ph, a in fr:
            v = v + a * np.cos(2 * np.pi * (fx * X + fy * Y) + ph)
        return v + 0.25 * verf((X - w * 0.6 + 0.3 * Y) / 0.9)
    yy, xx = np.mgrid[0:h, 0:w] + 0.0
    src = scene(xx + 0.5, yy + 0.5)

    def cubic(x, B, C):
        x = np.abs(x)
        o = np.zeros_like(x)
        m = x < 1
        o[m] = ((12 - 9 * B - 6 * C) * x[m] ** 3 + (-18 + 12 * B + 6 * C) * x[m] ** 2 + (6 - 2 * B)) / 6
        m = (x >= 1) & (x < 2)
        o[m] = ((-B - 6 * C) * x[m] ** 3 + (6 * B + 30 * C) * x[m] ** 2 + (-12 * B - 48 * C) * x[m] + (8 * B + 24 * C)) / 6
        return o

    def lz(x):
        x = np.abs(x)
        o = np.sinc(x) * np.sinc(x / 3)
        o[x >= 3] = 0
        return o

    def sample(img, X, Y, kern, R, clamp=False):
        x0, y0 = np.floor(X).astype(int), np.floor(Y).astype(int)
        fx, fy = X - x0, Y - y0
        acc, ws = 0, 0
        lo, hi = np.full(X.shape, np.inf), np.full(X.shape, -np.inf)
        for j in range(-R + 1, R + 1):
            wy = kern(fy - j)
            for i in range(-R + 1, R + 1):
                wgt = wy * kern(fx - i)
                v = img[np.clip(y0 + j, 0, h - 1), np.clip(x0 + i, 0, w - 1)]
                acc, ws = acc + wgt * v, ws + wgt
                if i in (0, 1) and j in (0, 1):
                    lo, hi = np.minimum(lo, v), np.maximum(hi, v)
        o = acc / ws
        return np.clip(o, lo, hi) if clamp else o
    k, ang, cx, cy = 0.95, 0.004, 0.513, 0.493
    u, v = (np.arange(w) + 0.5) / w - 0.5, (np.arange(h) + 0.5) / h - 0.5
    U, V = np.meshgrid(u * k * w, v * k * h)
    Xc = cx * w + np.cos(ang) * U - np.sin(ang) * V
    Yc = cy * h + np.sin(ang) * U + np.cos(ang) * V
    truth = scene(Xc, Yc)
    m = (Xc > 8) & (Xc < w - 8) & (Yc > 8) & (Yc < h - 8)
    step = np.where(xx + 0.5 > w / 2 + 0.25, 0.8, 0.2)
    lin = lambda c: 10 ** ((c - 0.41) / 0.256)     # S-Log3-like code -> scene light
    out = {}
    for name, f in [('bilinear', lambda I, X, Y: sample(I, X, Y, lambda t: np.maximum(1 - np.abs(t), 0), 1)),
                    ('mitchell', lambda I, X, Y: sample(I, X, Y, lambda t: cubic(t, 1 / 3, 1 / 3), 2)),
                    ('catmull-rom', lambda I, X, Y: sample(I, X, Y, lambda t: cubic(t, 0, 0.5), 2)),
                    ('lanczos3', lambda I, X, Y: sample(I, X, Y, lz, 3)),
                    ('lanczos3+clamp (used)', lambda I, X, Y: sample(I, X, Y, lz, 3, True))]:
        o = f(src, Xc - 0.5, Yc - 0.5)
        e = (o - truth)[m]
        so = f(step, xx + 0.37, yy)
        out[name] = {'rmsCodes': round(float(np.sqrt((e ** 2).mean()) * 1023), 2),
                     'overshootPct': round(float(max(so.max() - 0.8, 0.2 - so.min()) / 0.6 * 100), 2),
                     'meanLightPct': round(float((lin(o)[m].mean() / lin(truth)[m].mean() - 1) * 100), 3)}
    used = out['lanczos3+clamp (used)']
    check('resampler: lanczos3 + clamp, no ringing, no darkening', used['overshootPct'] < 0.01 and abs(used['meanLightPct']) < 0.1
          and used['rmsCodes'] < out['catmull-rom']['rmsCodes'], json.dumps(out))
    return out


def export(fx, src, out, grade, stab=None, **opts):
    o = dict({'cache': False, 'record': False, 'work': WORK}, **opts)
    if stab:
        o['stab'] = stab
    p = fx.plan_clip(src, grade, None, None, None, o)
    t0 = time.time()
    r = fx.run(p, out)
    r['wall'] = time.time() - t0
    return p, r


def main():
    global WORK
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out', required=True)
    ap.add_argument('--tool', help='gradeexport to use (default: build one into OUT/bin)')
    ap.add_argument('--skip-speed', action='store_true')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    WORK = os.path.join(out, 'work')
    os.environ['KDL_SCRUB_CACHE'] = os.path.join(out, 'scrub')
    os.environ['KDL_EXPORT_SPEED'] = os.path.join(out, 'speedbook.json')
    if a.tool:
        tool = os.path.abspath(a.tool)
    else:
        b = os.path.join(out, 'bin')
        r = subprocess.run([os.path.join(AUTO, 'native', 'build.sh'), b], capture_output=True, text=True)
        tool = os.path.join(b, 'gradeexport')
        check('build the exporter', r.returncode == 0 and os.access(tool, os.X_OK), r.stdout.strip()[-200:])
    os.environ['KDL_GRADEEXPORT'] = tool
    import fastexport as fx
    import steady
    results = {}
    results['resampler'] = resampler_check()

    # ---- the take and its plan
    n = 12 * FPS
    poses = pose_main(n)
    take = os.path.join(out, 'shaky.mov')
    if not os.path.exists(take):
        t0 = time.time()
        make_take(take, poses)
        print('made the synthetic take in %.1f s' % (time.time() - t0))
    cache = os.path.join(out, 'steady')
    sv = steady.survey(take, cache, force=True)
    X = 4.0
    trk = os.path.join(out, 'shaky.kdsteady.json')
    pl = steady.plan(take, X, cache, trk)
    trk_e = os.path.join(out, 'shaky.eased.kdsteady.json')
    ple = steady.plan(take, X, cache, trk_e, zoom='eased')
    check('plan: crop used <= the maximum (fixed)', pl['cropUsed'] <= X + 1e-9, 'used %.2f of %g %%, gave way %s' % (pl['cropUsed'], X, pl['gaveWay'][:4]))
    fr, _ = fx.load_stab(trk)
    fre, _ = fx.load_stab(trk_e)
    crop_e = (1 - fre[:, 3]) * 100
    check('eased zoom: never more than the maximum crop', float(crop_e.max()) <= X + 1e-6, 'crop %.2f..%.2f %% (max %g)' % (crop_e.min(), crop_e.max(), X))
    calm, rough = crop_e[:6 * FPS].mean(), crop_e[6 * FPS:].mean()
    check('eased zoom: the calm half keeps more of the frame', calm < X - 0.5 and calm < rough,
          'mean crop calm %.2f %%, shaky %.2f %%, fixed %.2f %%; kept more on average %.2f %%' % (calm, rough, X, ple.get('keptMore', 0)))
    ex = fx.stab_excess(fr, W, H)
    exe = fx.stab_excess(fre, W, H)
    check('inside: every kept frame inside the source', float(ex.max()) <= 0.01 and float(exe.max()) <= 0.01,
          'worst corner %.3f px (fixed), %.3f px (eased) from the edge (<= 0 inside)' % (ex.max(), exe.max()))
    # the exporter refuses a track that would show outside
    bad = json.load(open(trk))
    bad['frames'][50][0] = 0.47
    bad['frames'][50][3] = 0.99
    try:
        fx.plan_clip(take, {}, None, None, None, {'stab': bad, 'cache': False, 'work': WORK})
        refused = False
    except fx.ExportError as e:
        refused = 'outside' in str(e)
    check('inside: the exporter refuses a track that would show outside', refused)

    # ---- exports: plain and steadied (fixed + eased)
    grade = {'exposure': 0.2, 'saturation': 1.0}
    e0 = os.path.join(out, 'plain.mov')
    e1 = os.path.join(out, 'steadied.mov')
    e2 = os.path.join(out, 'steadied-eased.mov')
    p0, r0 = export(fx, take, e0, grade)
    p1, r1 = export(fx, take, e1, grade, trk)
    p2, r2 = export(fx, take, e2, grade, trk_e)
    check('export steadied: engine and checks', r1['engine'] == 'metal' and r1['checks']['pass'] and r2['checks']['pass'] and 'steadied' in p1.kind,
          'kind %s; card words: "%s" / "%s"' % (p1.kind, fx.stab_words(p1), fx.stab_words(p2)))

    # ---- shake before / after
    gs = gray_frames(take)
    g0 = gray_frames(e0)
    g1 = gray_frames(e1)
    g2 = gray_frames(e2)
    sk = {'scripted': known_shake_pct(poses), 'source': shake_pct(gs), 'plain export': shake_pct(g0),
          'steadied': shake_pct(g1), 'steadied eased': shake_pct(g2), 'planned after': pl['shakeAfter']}
    halves = {}
    for nm, g in (('source', gs), ('steadied', g1)):
        halves[nm] = [round(shake_pct(g[:6 * FPS]), 4), round(shake_pct(g[6 * FPS:]), 4)]
    results['shake'] = {k: round(v, 4) for k, v in sk.items()}
    results['shakeHalves'] = halves
    check('shake: rendered residual far below the source', sk['steadied'] < 0.35 * sk['source'] and sk['steadied eased'] < 0.35 * sk['source'],
          '%% of the frame width: scripted %.3f, source %.3f, plain export %.3f -> steadied %.3f (eased %.3f; the plan said %.3f); '
          'calm / heavy halves source %s steadied %s' % (sk['scripted'], sk['source'], sk['plain export'], sk['steadied'], sk['steadied eased'],
                                                          pl['shakeAfter'], halves['source'], halves['steadied']))

    # ---- 10-bit: the ramp band (world rows above RAMP_Y) in the steadied and the plain export, full resolution
    def ramp_stats(path, frame=40):
        ff = os.path.join(os.path.expanduser('~/CraftRoot/bin'), 'ffmpeg')
        r = subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-i', path, '-vf', 'select=eq(n\\,%d)' % frame, '-frames:v', '1',
                            '-pix_fmt', 'gray10le', '-f', 'rawvideo', '-'], capture_output=True)
        y = np.frombuffer(r.stdout, '<u2').reshape(H, W).astype(np.float64)
        band = y[40:120, 200:1700]                       # inside the ramp in both (crop <= 4 %, shake < 60 px)
        prof = band.mean(axis=0)
        levels = len(np.unique(band[40]))
        # banding = flat runs separated by jumps: the largest step between neighbouring columns of one row (codes) and
        # the share of zero steps (a smooth 10-bit ramp of this slope steps every ~5 px)
        st = np.abs(np.diff(band, axis=1))
        return {'levelsInRow': levels, 'maxStep': float(st.max()), 'profileSlope': round(float(np.polyfit(np.arange(len(prof)), prof, 1)[0]), 4),
                'residualRms': round(float(np.std(prof - np.polyval(np.polyfit(np.arange(len(prof)), prof, 3), np.arange(len(prof))))), 3)}
    rs0, rs1 = ramp_stats(e0), ramp_stats(e1)
    results['ramp'] = {'plain': rs0, 'steadied': rs1}
    check('10-bit kept: the ramp as smooth as un-steadied', rs1['levelsInRow'] >= 0.9 * rs0['levelsInRow'] * (1 - X / 100) and rs1['maxStep'] <= rs0['maxStep'] + 2
          and rs1['residualRms'] <= rs0['residualRms'] * 1.5 + 0.1, 'plain %s; steadied %s' % (rs0, rs1))

    # ---- frame count, duration, sound
    s_src, s0, s1 = probe_streams(take), probe_streams(e0), probe_streams(e1)
    same = (int(s1['video']['nb_read_packets']) == int(s_src['video']['nb_read_packets']) == int(s0['video']['nb_read_packets'])
            and abs(float(s1['video']['duration']) - float(s_src['video']['duration'])) < 0.5 / FPS
            and abs(float(s1['audio']['start_time']) - float(s_src['audio']['start_time'])) < 1e-3)
    check('sync: frames, duration and sound unchanged', same and r1['checks'].get('audio_identical', True) is not False and r1['frames'] == r0['frames'],
          'frames %s / %s / %s; video %ss; sound identical to the camera: %s' % (s_src['video']['nb_read_packets'], s0['video']['nb_read_packets'],
                                                                              s1['video']['nb_read_packets'], s1['video']['duration'], r1['checks'].get('audio_identical')))

    # ---- cache: change one passage's crop -> only its segment(s) render again
    cdir = os.path.join(out, 'prerender')
    import shutil
    shutil.rmtree(cdir, ignore_errors=True)
    copt = {'cache': True, 'cache_dir': cdir, 'segment_frames': 48}
    _, c1 = export(fx, take, os.path.join(out, 'cached1.mov'), grade, trk, **copt)
    _, c1b = export(fx, take, os.path.join(out, 'cached1b.mov'), grade, trk, **copt)
    t2 = json.load(open(trk))
    for i in range(100, 140):                    # one passage (inside segment 96..144): a slightly different crop
        t2['frames'][i][0] += 0.0005
    trk2 = os.path.join(out, 'shaky.changed.kdsteady.json')
    json.dump(t2, open(trk2, 'w'))
    _, c2 = export(fx, take, os.path.join(out, 'cached2.mov'), grade, trk2, **copt)
    _, c3 = export(fx, take, os.path.join(out, 'cached3.mov'), grade, None, **copt)
    check('cache: same crop reused, one changed passage re-renders alone',
          c1b['segments_reused'] == c1b['segments_total'] and c2['segments_total'] - c2['segments_reused'] == 1 and c3['segments_reused'] == 0,
          'first %d of %d reused; again %d of %d; one passage changed %d of %d reused; un-steadied %d of %d reused (a different picture)' % (
              c1['segments_reused'], c1['segments_total'], c1b['segments_reused'], c1b['segments_total'], c2['segments_reused'], c2['segments_total'],
              c3['segments_reused'], c3['segments_total']))

    # ---- rolling shutter
    nr = 6 * FPS
    prs = pose_rs(nr)
    rtake = os.path.join(out, 'rolling.mov')
    gtake = os.path.join(out, 'global.mov')
    if not os.path.exists(rtake):
        make_take(rtake, prs, readout=0.6, pose_fn=pose_rs)
    if not os.path.exists(gtake):
        make_take(gtake, prs, readout=0.0)
    rsv = steady.survey(rtake, cache, force=True)
    gsv = steady.survey(gtake, cache, force=True)
    results['rollingShutter'] = {'rolling take': rsv['rollingShutter'], 'global-shutter take': gsv['rollingShutter']}
    check('rolling shutter: read-out measured on the leaning take, none on the global one',
          rsv['rollingShutter']['used'] and abs(rsv['rollingShutter']['readout'] - 0.6) < 0.2 and not gsv['rollingShutter']['used'],
          'scripted 0.6 frame; measured %s; global-shutter take %s' % (rsv['rollingShutter'], gsv['rollingShutter']))
    tr_rs = os.path.join(out, 'rolling.kdsteady.json')
    steady.plan(rtake, 5.0, cache, tr_rs)
    tr_nors = os.path.join(out, 'rolling.nors.kdsteady.json')
    j = json.load(open(tr_rs))
    if 'rs' in j['fields']:
        i = j['fields'].index('rs')
        j['fields'].pop(i)
        j['frames'] = [f[:i] + f[i + 1:] for f in j['frames']]
    json.dump(j, open(tr_nors, 'w'))
    er = os.path.join(out, 'rolling-steadied-rs.mov')
    en = os.path.join(out, 'rolling-steadied-nors.mov')
    export(fx, rtake, er, grade, tr_rs)
    export(fx, rtake, en, grade, tr_nors)

    def lean(path):
        g = gray_frames(path)
        top = motion(g, (10, 120))[0]
        bot = motion(g, (150, 260))[0]
        return float(np.sqrt(np.mean((bot - top) ** 2)) / g.shape[2] * 100)
    ln = {'source': lean(rtake), 'steadied, no correction': lean(en), 'steadied, corrected': lean(er), 'global-shutter source': lean(gtake)}
    results['lean'] = {k: round(v, 4) for k, v in ln.items()}
    check('rolling shutter: lean left after steadying smaller with the correction', ln['steadied, corrected'] < 0.6 * ln['steadied, no correction'],
          'top-vs-bottom shift change per frame, RMS %% of width: %s' % results['lean'])

    # ---- speed
    if not a.skip_speed:
        results['speed'] = speed(fx, out, grade)

    # ---- trial at full quality through the exporter
    tdir = os.path.join(out, 'trial')
    t0 = time.time()
    tr = steady.trial(take, tdir, (X,), cache)
    ok = all(os.path.exists(pz['video']) and os.path.exists(pz['still']) for pz in tr['passages'])
    kinds = [pz['kind'] for pz in tr['passages']]
    check('trial: before / after through the exporter, worst and typical', ok and tr.get('engine') == 'native exporter (10-bit, the export path)'
          and {'the worst moment', 'a typical moment'} <= set(kinds), '%s in %.1f s; %s' % (kinds, time.time() - t0, [pz.get('labels') for pz in tr['passages']]))

    json.dump({'checks': ROWS, 'results': results}, open(os.path.join(out, 'steadyrender.json'), 'w'), indent=1)
    fails = [r for r in ROWS if not r['ok']]
    print('\n%d checks, %d failed' % (len(ROWS), len(fails)))
    return 1 if fails else 0


def speed(fx, out, grade):
    """fps with and without steadying (no cache, nothing recorded), and the GPU's own time per frame."""
    ff = fx.FFMPEG
    res = {}
    srcs = {}
    for name, (w, h) in (('4K', (3840, 2160)), ('1080p', (1920, 1080))):
        p = os.path.join(out, 'speed%s.mov' % name)
        if not os.path.exists(p):
            subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=%dx%d:r=24:d=10,format=yuv422p10le' % (w, h),
                            '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=10', '-c:v', 'hevc_videotoolbox', '-profile:v', 'main42210', '-pix_fmt', 'p210le',
                            '-q:v', '60', '-g', '24', '-color_range', 'pc', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709',
                            '-tag:v', 'hvc1', '-c:a', 'pcm_s16le', '-shortest', p], check=True)
        srcs[name] = p
        nfr = 240
        t = np.arange(nfr)
        k = 0.96
        trk = {'format': 'kdenlive-steady-track', 'version': 1, 'source': {'size': os.path.getsize(p)}, 'maxCrop': 4, 'cropUsed': 4,
               'fields': ['cx', 'cy', 'angle', 'k'],
               'frames': [[0.5 + 0.01 * np.sin(i / 5), 0.5 + 0.008 * np.cos(i / 7), 0.003 * np.sin(i / 3), k] for i in t]}
        tp = os.path.join(out, 'speed%s.kdsteady.json' % name)
        json.dump(trk, open(tp, 'w'))
        cases = [('full size', {})] + ([('-> 1080p direct', {'size': (1920, 1080)})] if name == '4K' else [])
        for label, o in cases:
            row = {}
            for st in (None, tp):
                best = None
                for _ in range(2):
                    _, r = export(fx, p, os.path.join(out, 'speed.mov'), grade, st, **o)
                    fps_ = r['frames'] / r['seconds']
                    best = max(best or 0, fps_)
                row['steadied' if st else 'plain'] = round(best, 1)
            row['cost'] = '%.0f %%' % ((1 - row['steadied'] / row['plain']) * 100)
            res['%s %s' % (name, label)] = row
        # GPU time per frame without the encoder
        pl = fx.plan_clip(p, grade, None, None, None, {'cache': False, 'work': WORK})
        luts = fx._bake(pl, WORK, {})
        g = {}
        for st in (False, True):
            cfg = fx.metal_config(pl, luts)
            cfg.update(out=os.path.join(out, 'null.mov'), null_encode=True)
            if st:
                cfg['stab'] = {'first': 0, 'frames': trk['frames']}
            cp = os.path.join(out, 'null.json')
            json.dump(cfg, open(cp, 'w'))
            r = subprocess.run([fx.native_tool(), cp], capture_output=True, text=True)
            summ = json.loads(r.stdout.strip().splitlines()[-1])
            g['steadied' if st else 'plain'] = summ['gpu_ms_per_frame']
        res['%s GPU ms per frame (no encoder)' % name] = g
    os.remove(os.path.join(out, 'speed.mov'))
    plain_fps = [v['plain'] for k, v in res.items() if 'plain' in v and isinstance(v['plain'], float) and 'GPU' not in k]
    check('speed: steadied fps measured', all('steadied' in v for v in res.values()), json.dumps(res))
    return res


if __name__ == '__main__':
    sys.exit(main())
