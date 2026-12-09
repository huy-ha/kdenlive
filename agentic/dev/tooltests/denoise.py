#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Tool test: the fast exporter's denoise (README "Denoise"; fastexport.py denoise option, noiseprofile.py,
native/gradeexport.swift + Kernels.metal k_dn_*). Synthetic footage only, with known ground truth: an analytic night
scene (dark flats, sky gradient, fine texture, edges, small lights, a moving textured disc) under a handheld-like pan,
camera noise in linear light (shot + read + multiplicative, fitted to the FX3A at ISO 51200) through S-Log3, spatially
correlated like the camera's, independent per frame; 10-bit 4:2:2 full-range HEVC like the camera files.
  profile    the measured noise profile of the file is in the range of the model's
  quality    medium against off: luma noise in the flats, fine-texture detail kept, no ghost behind the moving disc,
             chroma noise; the picture that enters the grade (gradeexport dump_in) against the truth
  segments   the same frames rendered whole and as two segments are bit-identical (no recursion; lead-in / lead-out)
  plan       fastexport: words and numbers map to amounts, the Metal engine is kept, the config carries the denoise
             block, the segment key changes with it, 'auto' leaves a clean file alone
  export     a whole export through fastexport.run with denoise medium: frame count, smaller file than off
usage: denoise.py --out DIR [--tool GRADEEXPORT]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AUTO = os.environ.get('KDL_AUTOEDIT') or os.path.normpath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTO)
import numpy as np  # noqa: E402

ROWS = []
W, H, NF = 1920, 1080, 36


def check(name, ok, detail=''):
    ROWS.append({'name': name, 'ok': bool(ok), 'detail': detail})
    print('%-4s %-52s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)


# ------------------------------------------------------------------------------------------------ synthetic footage

FPS = 24000 / 1001


def slog3(L):
    L = np.asarray(L, np.float64)
    return np.where(L >= 0.01125, 420.0 + np.log10(np.maximum(L, 1e-9) + 0.01) / 1 * 261.5 - np.log10(0.19) * 261.5,
                    L * (171.2102946929 - 95.0) / 0.01125 + 95.0)


def slog3_inv(c):
    c = np.asarray(c, np.float64)
    return np.where(c >= 171.2102946929, 10 ** ((c - 420.0) / 261.5) * 0.19 - 0.01, (c - 95.0) * 0.01125 / (171.2102946929 - 95.0))


def dslog3(L):
    """d code / d L"""
    return np.where(L >= 0.01125, 261.5 / np.log(10) / (np.maximum(L, 1e-9) + 0.01), (171.2102946929 - 95.0) / 0.01125)


# camera noise (linear light, relative to 18 % grey = 0.18): var = a L + b; fitted so that sigma in codes matches the
# measured profiles (see NOTEBOOK N1); values per ISO
NOISE = {51200: (3.5e-4, 2.8e-6, 0.027), 102400: (1.0e-3, 4e-6, 0.039)}   # var = a L + b + (k L)^2 (fit, NOTEBOOK N1)
CHROMA = {51200: 3.0, 102400: 3.4}     # chroma sigma (10-bit codes) in the shadows, falling to ~1 above code 500


def code_sigma(code, iso):
    a, b, k = NOISE[iso]
    L = slog3_inv(code)
    Lp = np.maximum(L, 0)
    return dslog3(L) * np.sqrt(a * Lp + b + (k * Lp) ** 2)


class Scene:
    def __init__(self, w=3840, h=2160, seed=3):
        self.w, self.h = w, h
        rng = np.random.default_rng(seed)
        s = w / 3840.0
        self.s = s
        # texture waves (fine detail: periods 2.2 .. 9 px)
        n = 24
        per = rng.uniform(2.2, 9.0, n) * s
        ang = rng.uniform(0, np.pi, n)
        self.tw = np.stack([np.cos(ang) / per, np.sin(ang) / per, rng.uniform(0, 2 * np.pi, n), rng.uniform(0.5, 1.0, n)], 1)
        self.lights = [(rng.uniform(0.05, 0.95) * w, rng.uniform(0.08, 0.3) * h, rng.uniform(3, 9) * s) for _ in range(14)]

    def regions(self, X, Y):
        """masks (in scene coordinates)"""
        w, h = self.w, self.h
        sky = Y < 0.32 * h
        tex = (X > 0.05 * w) & (X < 0.45 * w) & (Y > 0.40 * h) & (Y < 0.70 * h)
        flats = [((X > 0.52 * w + k * 0.15 * w) & (X < 0.64 * w + k * 0.15 * w) & (Y > 0.40 * h) & (Y < 0.55 * h)) for k in range(3)]
        card = (X > 0.52 * w) & (X < 0.94 * w) & (Y > 0.60 * h) & (Y < 0.70 * h)
        edges = (X > 0.05 * w) & (X < 0.95 * w) & (Y > 0.76 * h) & (Y < 0.94 * h)
        return sky, tex, flats, card, edges

    def static(self, X, Y):
        """scene code value at scene coordinates (float arrays), plus chroma offsets (Cb, Cr) in codes"""
        w, h, s = self.w, self.h, self.s
        sky, tex, flats, card, edges = self.regions(X, Y)
        v = np.full(X.shape, 150.0)                        # dark ground
        cb = np.zeros(X.shape); cr = np.zeros(X.shape)
        # sky: smooth gradient 140 -> 260 (banding test), a slight blue
        g = 140.0 + 120.0 * (1 - Y / (0.32 * h))
        v = np.where(sky, g, v); cb = np.where(sky, 6.0, cb); cr = np.where(sky, -3.0, cr)
        # texture: base 260 +- 40 codes of fine detail
        t = np.zeros(X.shape)
        for fx, fy, ph, amp in self.tw:
            t += amp * np.sin(2 * np.pi * (fx * X + fy * Y) + ph)
        t *= 40.0 / np.sqrt(0.5 * np.sum(self.tw[:, 3] ** 2))
        v = np.where(tex, 260.0 + t, v)
        cr = np.where(tex, 8.0, cr); cb = np.where(tex, -5.0, cb)
        for k, f in enumerate(flats):
            v = np.where(f, (110.0, 170.0, 230.0)[k], v)
        v = np.where(card, 420.0, v)
        # edges: soft-edged bars and thin lines (1, 2, 3 px), 160 / 520
        ed = 160.0 + 360.0 * (0.5 + 0.5 * np.tanh(np.sin(2 * np.pi * X / (60 * s)) * 8))
        for k, lw in enumerate((1.0, 2.0, 3.0)):
            yc = (0.80 + 0.04 * k) * h
            ed = np.where(np.abs(Y - yc) < lw * s / 2, 600.0, ed)
        v = np.where(edges, ed, v)
        # lights
        for lx, ly, r in self.lights:
            d2 = ((X - lx) ** 2 + (Y - ly) ** 2) / (r * r)
            v = v + (860 - v) * np.exp(-d2)
            cr = cr + 30 * np.exp(-d2)
        return v, cb, cr

    def obj(self, X, Y, t):
        """moving disc: textured, crosses the dark ground at ~18 px per frame (4K)"""
        w, h, s = self.w, self.h, self.s
        cx = (0.15 + 0.7 * (t / 48.0)) * w
        cy = 0.62 * h + 40 * s * np.sin(t / 7.0)
        r = 0.07 * h
        d = np.sqrt((X - cx) ** 2 + (Y - cy) ** 2)
        m = 0.5 - 0.5 * np.tanh((d - r) / (1.0 * s))
        val = 380.0 + 60.0 * np.sin(2 * np.pi * (X - cx) / (5.0 * s)) * np.sin(2 * np.pi * (Y - cy) / (7.0 * s))
        return m, val, (cx, cy, r)

    def pan(self, t):
        """camera offset (scene px) at frame t: slow pan + handheld wobble, sub-pixel"""
        s = self.s
        return (3.1 * s * t + 6 * s * np.sin(t / 5.3), 1.7 * s * np.sin(t / 3.1) + 0.8 * s * np.sin(t / 1.7))

    def frame(self, t, chroma_full=False):
        """truth frame t: (Y, Cb, Cr) float codes; Cb / Cr at 4:2:2 (w/2) unless chroma_full; plus info"""
        w, h = self.w, self.h
        ox, oy = self.pan(t)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
        X, Y = xx + 0.5 + ox, yy + 0.5 + oy
        v, cb, cr = self.static(X, Y)
        m, ov, (cx, cy, r) = self.obj(xx + 0.5, yy + 0.5, t)
        v = v * (1 - m) + ov * m
        cb = cb * (1 - m) + (-10.0) * m; cr = cr * (1 - m) + 12.0 * m
        if not chroma_full:
            cb = 0.5 * (cb[:, 0::2] + cb[:, 1::2]); cr = 0.5 * (cr[:, 0::2] + cr[:, 1::2])
        return v, 512.0 + cb, 512.0 + cr, {'obj': (cx, cy, r), 'pan': (ox, oy)}

    def masks(self, t):
        w, h = self.w, self.h
        ox, oy = self.pan(t)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
        X, Y = xx + 0.5 + ox, yy + 0.5 + oy
        sky, tex, flats, card, edges = self.regions(X, Y)
        m, _, (cx, cy, r) = self.obj(xx + 0.5, yy + 0.5, t)
        d = np.sqrt((xx + 0.5 - cx) ** 2 + (yy + 0.5 - cy) ** 2)
        objm = d < r - 4
        ring = np.abs(d - r) < 12 * self.s
        # trail: where the disc was 1..2 frames ago but is not now
        trail = np.zeros_like(objm)
        for k in (1, 2):
            _, _, (px, py, pr) = self.obj(xx[:1, :1], yy[:1, :1], t - k)
            trail |= (np.sqrt((xx + 0.5 - px) ** 2 + (yy + 0.5 - py) ** 2) < pr) & (d > r + 3)
        still = ~(objm | ring | trail | (d < r + 40 * self.s))
        border = np.zeros_like(objm); b = int(60 * self.s); border[b:-b, b:-b] = True
        return {'sky': sky & still & border, 'tex': tex & still & border, 'flat0': flats[0] & still & border, 'flat1': flats[1] & still & border,
                'flat2': flats[2] & still & border, 'card': card & still & border, 'edges': edges & still & border, 'obj': objm, 'ring': ring, 'trail': trail & border}


def gauss_wrap(a, sig):
    """gaussian blur with wrap-around edges (FFT; no scipy here)"""
    h, w = a.shape
    fy = np.fft.fftfreq(h)[:, None]; fx = np.fft.rfftfreq(w)[None, :]
    g = np.exp(-2 * (np.pi * sig) ** 2 * (fx * fx + fy * fy))
    return np.fft.irfft2(np.fft.rfft2(a) * g, s=a.shape)


def corr_noise(rng, shape, sig=0.7):
    n = gauss_wrap(rng.standard_normal(shape).astype(np.float32), sig)
    return (n / n.std()).astype(np.float32)


def noisy(scene, t, iso, seed=1):
    v, cb, cr, info = scene.frame(t)
    rng = np.random.default_rng(seed * 100003 + t)
    a, b, k = NOISE[iso]
    L = np.maximum(slog3_inv(v), 0)
    n = corr_noise(rng, v.shape)
    vn = slog3(np.maximum(L + n * np.sqrt(a * L + b + (k * L) ** 2), -0.012))   # noise in linear light, then the log curve
    cs = CHROMA[iso] * np.clip((700 - v[:, 0::2]) / 500.0, 0.35, 1.0)
    cbn = cb + cs * corr_noise(rng, cb.shape)
    crn = cr + cs * corr_noise(rng, cr.shape)
    return vn, cbn, crn



def make(path, iso=51200, clean=False, n=NF):
    ff = os.path.join(os.path.expanduser('~/CraftRoot/bin'), 'ffmpeg')
    cmd = [ff, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'yuv422p10le', '-s', '%dx%d' % (W, H),
           '-r', '24000/1001', '-color_range', 'pc', '-i', '-', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo',
           '-c:v', 'hevc_videotoolbox', '-profile:v', 'main42210', '-pix_fmt', 'p210le', '-b:v', '33M', '-g', '12',
           '-color_range', 'pc', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-tag:v', 'hvc1',
           '-c:a', 'pcm_s16le', '-t', '%.4f' % (n * 1001 / 24000.0), path]
    pr = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    sc = Scene(W, H)
    q = lambda a: np.clip(np.rint(a), 0, 1023).astype('<u2')
    for t in range(n):
        if clean:
            Y, cb, cr, _ = sc.frame(t)
        else:
            Y, cb, cr = noisy(sc, t, iso)
        pr.stdin.write(q(Y).tobytes() + q(cb).tobytes() + q(cr).tobytes())
    pr.stdin.close()
    if pr.wait() != 0:
        raise SystemExit('could not encode the synthetic take')


def gx(tool, cfg, work):
    p = os.path.join(work, 'cfg.json')
    with open(p, 'w') as f:
        json.dump(cfg, f)
    r = subprocess.run([tool, p], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit('gradeexport: ' + r.stderr[-800:])
    return json.loads([x for x in r.stdout.splitlines() if x.startswith('{"frames"')][-1])


def dumped(d, n):
    r = np.fromfile(os.path.join(d, 'in_%d.raw' % n), '<u2')
    return r


def measure(d, frames):
    sc = Scene(W, H)
    out = {'flats': [], 'gain': [], 'trail_bias': [], 'chroma': []}
    for n in frames:
        r = dumped(d, n).astype(np.float64) / 64.0
        Y = r[:W * H].reshape(H, W); C = r[W * H:].reshape(H, W // 2, 2)
        Yt, cbt, crt, _ = sc.frame(n)
        M = sc.masks(n)
        e = Y - Yt
        fl = M['flat0'] | M['flat1'] | M['flat2']
        out['flats'].append(np.sqrt(np.mean(e[fl] ** 2)))
        k = 3
        def box(x):
            c = np.cumsum(np.cumsum(np.pad(x, ((k + 1, k), (k + 1, k)), mode='edge'), 0), 1); m = 2 * k + 1
            return (c[m:, m:] - c[:-m, m:] - c[m:, :-m] + c[:-m, :-m]) / (m * m)
        th, oh, m = Yt - box(Yt), Y - box(Y), M['tex']
        out['gain'].append(np.sum(oh[m] * th[m]) / np.sum(th[m] ** 2))
        out['trail_bias'].append(abs(np.mean(e[M['trail']])))
        fm = fl[:, 0::2]
        out['chroma'].append(np.sqrt(np.mean((C[..., 0] - cbt)[fm] ** 2)))
    return {k: float(np.mean(v)) for k, v in out.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--tool')
    a = ap.parse_args()
    work = os.path.abspath(a.out)
    os.makedirs(work, exist_ok=True)
    import fastexport as FX
    import noiseprofile
    tool = a.tool or os.environ.get('KDL_GRADEEXPORT') or FX.native_tool()
    if not tool:
        raise SystemExit('no gradeexport (native/build.sh OUTDIR, then --tool)')
    os.environ['KDL_GRADEEXPORT'] = tool
    os.environ['KDL_NOISE_CACHE'] = os.path.join(work, 'noise')
    take = os.path.join(work, 'night.mov')
    clean = os.path.join(work, 'clean.mov')
    print('making the synthetic takes (%dx%d, %d frames) ...' % (W, H, NF), flush=True)
    make(take)
    make(clean, clean=True)
    info = FX.probe(take)

    # profile
    prof = noiseprofile.profile(take, FX.FFMPEG, W, H, NF * 1001 / 24000.0)
    model = float(code_sigma(np.array([224.0]), 51200)[0])
    got = prof['luma'][3]
    check('profile: noise at code ~224 in the model\'s range', 0.35 * model <= got <= 1.2 * model,
          'measured %.1f codes, model %.1f before the encode' % (got, model))

    # quality (dump of the picture that enters the grade)
    cube = os.path.join(work, 'id.cube')
    with open(cube, 'w') as f:
        f.write('LUT_3D_SIZE 17\n' + ''.join('%.6f %.6f %.6f\n' % (r / 16, g / 16, b / 16) for b in range(17) for g in range(17) for r in range(17)))
    base = {'src': take, 'out': os.path.join(work, 'x.mov'), 'luts': [cube], 'quality': 0.7, 'fps': 24000 / 1001, 'null_encode': True}
    dcfg = {k: v for k, v in FX.denoise_config(prof, 1.0).items() if k != 'amount'}
    fr = [10, 11, 20]
    for name, dn in (('off', None), ('medium', dcfg)):
        d = os.path.join(work, 'd_' + name); os.makedirs(d, exist_ok=True)
        c = dict(base, dump_in={'dir': d, 'frames': fr})
        if dn:
            c['denoise'] = dn
        gx(tool, c, work)
    m0, m1 = measure(os.path.join(work, 'd_off'), fr), measure(os.path.join(work, 'd_medium'), fr)
    red = 1 - m1['flats'] / m0['flats']
    check('quality: luma noise in the dark flats down >= 40 %', red >= 0.40, '%.1f -> %.1f codes (%.0f %%)' % (m0['flats'], m1['flats'], 100 * red))
    # the detail gain moves with the hardware encode of the synthetic take (one encode read 0.80 .. 0.90): the median
    # over three encodes of the same take, and the gain held against the same encode without the clean-up
    gains = [(m0['gain'], m1['gain'])]
    for rep in (1, 2):
        tk = os.path.join(work, 'night_rep%d.mov' % rep)
        make(tk)
        g2 = []
        for name, dn in (('off', None), ('medium', dcfg)):
            d = os.path.join(work, 'r%d_%s' % (rep, name)); os.makedirs(d, exist_ok=True)
            c = dict(base, src=tk, dump_in={'dir': d, 'frames': fr})
            if dn:
                c['denoise'] = dn
            gx(tool, c, work)
            g2.append(measure(d, fr)['gain'])
            shutil.rmtree(d, ignore_errors=True)
        os.remove(tk)
        gains.append(tuple(g2))
    g_off = float(np.median([g[0] for g in gains]))
    g_med = float(np.median([g[1] for g in gains]))
    g_rel = float(np.median([g[1] / g[0] for g in gains]))
    check('quality: fine texture kept (median of 3 encodes: gain >= 0.82, >= 0.88 of the same take without)',
          g_med >= 0.82 and g_rel >= 0.88, 'gain %.3f (off %.3f, kept %.3f; each %s)' % (g_med, g_off, g_rel, ', '.join('%.3f/%.3f' % g for g in gains)))
    check('quality: no ghost behind the moving disc', m1['trail_bias'] <= m0['trail_bias'] + 0.5,
          'trail bias %.2f (off %.2f) codes' % (m1['trail_bias'], m0['trail_bias']))
    check('quality: chroma noise not higher', m1['chroma'] <= m0['chroma'] * 1.02, '%.2f -> %.2f' % (m0['chroma'], m1['chroma']))

    # segments
    fps = 24000 / 1001
    dA, dB, dC = (os.path.join(work, x) for x in ('s_all', 's_one', 's_two'))
    for d in (dA, dB, dC):
        os.makedirs(d, exist_ok=True)
    gx(tool, dict(base, denoise=dcfg, dump_in={'dir': dA, 'frames': [10, 11, 12, 13]}), work)
    gx(tool, dict(base, denoise=dcfg, seg=[0.0, 11.5 / fps], dump_in={'dir': dB, 'frames': [10]}), work)
    gx(tool, dict(base, denoise=dcfg, seg=[11.5 / fps, (NF + 0.5) / fps], dump_in={'dir': dC, 'frames': [0, 1]}), work)
    same = all(np.array_equal(dumped(x, i), dumped(dA, j)) for x, i, j in ((dB, 10, 10), (dC, 0, 12), (dC, 1, 13)))
    check('segments: frames identical whole vs split at frame 12', same)

    # plan
    g = {}
    o = {'work': os.path.join(work, 'fx'), 'cache': False, 'record': False, 'speed_book': os.path.join(work, 'fx', 'book.json')}
    words = [FX.denoise_amount(x) for x in ('off', 'auto', 'a little', 'medium', 'strong', 0.8)]
    check('plan: words and numbers', words == [None, 'auto', 0.5, 1.0, 1.5, 0.8], str(words))
    p0 = FX.plan_clip(take, g, options=dict(o, denoise='off'))
    p1 = FX.plan_clip(take, g, options=dict(o, denoise='medium'))
    check('plan: denoise stays on the Metal engine', p1.engine == 'metal' and p1.denoise is not None and '+denoise' in p1.kind, '%s %s' % (p1.engine, p1.kind))
    c1 = FX.metal_config(p1, [cube])
    check('plan: config carries the denoise block', 'denoise' in c1 and 'denoise' not in FX.metal_config(p0, [cube]))
    k0 = FX._seg_key(p0, dict(FX.metal_config(p0, [cube]), luts=[cube]), 0, 24)
    k1 = FX._seg_key(p1, dict(c1, luts=[cube]), 0, 24)
    check('plan: the segment key changes with the denoise', k0 != k1)
    pc = FX.plan_clip(clean, g, options=dict(o, denoise='auto'))
    check("plan: 'auto' leaves a clean take alone", pc.denoise is None, 'clean take luma noise %.2f codes' % pc.noise['luma'][5])
    pa = FX.plan_clip(take, g, options=dict(o, denoise='auto'))
    check("plan: 'auto' denoises the noisy take", pa.denoise is not None)

    # export
    outs = {}
    for name in ('off', 'medium'):
        p = FX.plan_clip(take, g, options=dict(o, denoise=name))
        out = os.path.join(work, 'export_%s.mov' % name)
        r = FX.run(p, out)
        outs[name] = (r, os.path.getsize(out))
    check('export: frame count', outs['medium'][0]['frames'] == NF, str(outs['medium'][0]['frames']))
    check('export: denoised file is smaller at the same quality', outs['medium'][1] < outs['off'][1],
          '%.1f MB vs %.1f MB' % (outs['medium'][1] / 1e6, outs['off'][1] / 1e6))
    # the offer: the footage checks see the noisy take (never the clean one) and show before / after on the same frame
    import checks as CK
    cache = os.path.join(work, 'checks')
    dur = NF * 1001 / 24000.0
    sh = lambda path, k: {'key': k, 'clipId': k, 'binId': k, 'path': path, 'in_s': 0.0, 'out_s': dur, 'srcFps': 24000 / 1001,  # noqa: E731
                          'caption': 'the night take' if k == '1' else 'the day take', 'section': 'cut', 'sectionName': ''}
    shots = [sh(take, '1'), sh(clean, '2')]
    M = {s_['key']: {'noise': CK.measure_noise(s_, cache)} for s_ in shots}
    f = CK.check_noise(shots, M, {'cache': cache})
    check('offer: the noisy take only', [x['shots'][0]['clipId'] for x in f] == ['1'], str([x['numbers'] for x in f]))
    ok = bool(f) and f[0]['fix'] is None and os.path.exists(f[0]['evidence'].get('before', '')) and os.path.exists(f[0]['evidence'].get('after', ''))
    check('offer: before / after pictures, nothing applied', ok, f[0]['sentence'] if f else '')
    if ok:
        from PIL import Image
        b = np.asarray(Image.open(f[0]['evidence']['before'])).astype(np.float32)
        a_ = np.asarray(Image.open(f[0]['evidence']['after'])).astype(np.float32)
        hf = lambda x: float(np.median(np.abs(x[1:, :, 1] - x[:-1, :, 1])))  # noqa: E731
        check('offer: the after picture is cleaner (same frame, actual pixels)', b.shape == a_.shape and hf(a_) < hf(b) * 0.85,
              'pixel-to-pixel noise %.2f -> %.2f' % (hf(b), hf(a_)))
    bad = [r for r in ROWS if not r['ok']]
    with open(os.path.join(work, 'denoise.json'), 'w') as f:
        json.dump(ROWS, f, indent=1)
    print('%d checks, %d failed' % (len(ROWS), len(bad)))
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
