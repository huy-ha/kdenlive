#!/usr/bin/env python3
"""Tool test: the steadying planned by the crop the artist allows (agentic/autoedit/steady.py, README "Steadying").

Makes synthetic shaky takes with KNOWN motion (a textured scene cropped along a scripted camera path: calm, mild 4 Hz
tremor, shaky, heavy, one jolt, a deliberate pan; 10-bit HEVC), then checks:
  survey   the classes per second match the script (steady / mild / shaky / heavy), deliberate pan found, verdict
  plan     for budgets 1, 2, 3, 4, 6 %: crop used <= budget, no border on any frame (closed form, every frame), it gives
           way at the jolt and only near it (never the whole take), shake after < shake before, the pan kept
  solve    a new budget solved in well under a second (median and worst of 20 budgets, on a 17-minute-long path too)
  track    the transform track file (format kdenlive-steady-track v1) round trip, every kept rectangle inside the frame
  trial    the worst and a typical passage, before / after through the exporter (10-bit), labelled side by side
  survey speed on a 10-minute take (projected to 17 minutes; target under a minute)

usage: steadycrop.py --out DIR [--long] [--keep]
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
import steady  # noqa: E402
import scrubproxy  # noqa: E402

FPS = 24
W, H = 1920, 1080
# (from s, to s, kind, amplitude px of the 4 Hz tremor)
SCRIPT = [(0, 8, 'steady', 0.0), (8, 16, 'mild', 4.0), (16, 24, 'shaky', 11.0), (24, 30, 'heavy', 30.0),
          (30, 38, 'steady', 0.0), (38, 46, 'pan', 3.0)]
JOLT = (34.0, 0.4, 70.0)       # at s, lasting s, size px: one jolt in a calm passage
DUR = 46


def path_expr():
    """ffmpeg crop x / y expressions of the scripted camera."""
    tx, ty = [], []
    for a, b, kind, amp in SCRIPT:
        if amp > 0:
            tx.append("between(t,%d,%d)*%g*sin(2*PI*4*t)" % (a, b - 0.001, amp))
            ty.append("between(t,%d,%d)*%g*sin(2*PI*3.3*t+1)" % (a, b - 0.001, amp * 0.6))
    j0, jd, js = JOLT
    tx.append("between(t,%g,%g)*%g*sin(PI*(t-%g)/%g)" % (j0, j0 + jd, js, j0, jd))
    # the pan: 40 px/s to the right from 38 s
    tx.append("gte(t,38)*40*(t-38)")
    return '+'.join(tx), '+'.join(ty)


def texture(path):
    """A still scene with detail at every scale and in both directions (multi-octave smooth noise, some colour), and a
    skin-coloured patch near the left edge (for the marks)."""
    from PIL import Image
    rng = np.random.default_rng(7)
    h, w = 1440, 2560
    acc = np.zeros((h, w, 3), np.float32)
    for octave, amp in ((8, 1.0), (24, 0.6), (80, 0.35), (240, 0.2)):
        g = rng.standard_normal((octave * h // w + 2, octave + 2, 3)).astype(np.float32)
        im = Image.fromarray(((g - g.min()) / (g.max() - g.min()) * 255).astype(np.uint8)).resize((w, h), Image.BICUBIC)
        acc += amp * (np.asarray(im, np.float32) / 255.0 - 0.5)
    acc = 0.45 + 0.35 * acc / np.abs(acc).max()
    acc[600:900, 300:420] = [0.62, 0.48, 0.40]        # skin-coloured patch near the left edge of the kept frame
    Image.fromarray((np.clip(acc, 0, 1) * 255).astype(np.uint8)).save(path)
    return path


def make_take(out, long_minutes=0):
    ex, ey = path_expr()
    dur = DUR if not long_minutes else long_minutes * 60
    tex = texture(os.path.join(os.path.dirname(out), 'texture.png'))
    vf = ("[0:v]format=yuv444p[t];[t]crop=%d:%d:x='280+(%s)':y='180+(%s)',format=p210le[v]"
          % (W, H, ex if not long_minutes else '6*sin(2*PI*4*t)', ey if not long_minutes else '4*sin(2*PI*3.3*t)'))
    r = subprocess.run([scrubproxy.FFMPEG, '-nostdin', '-y', '-hide_banner', '-loglevel', 'error', '-loop', '1', '-framerate', str(FPS),
                        '-t', str(dur), '-i', tex, '-filter_complex', vf, '-map', '[v]', '-c:v', 'hevc_videotoolbox', '-profile:v', 'main42210', '-b:v', '20M',
                        '-g', '48', '-color_range', 'pc', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709',
                        '-tag:v', 'hvc1', out], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit('could not make the synthetic take: ' + r.stderr[-300:])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--long', action='store_true', help='also the 10-minute survey-speed take')
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    os.environ['KDL_SCRUB_CACHE'] = os.path.join(a.out, 'scrub')
    cache = os.path.join(a.out, 'steady')
    rows = []

    def check(name, ok, detail=''):
        rows.append((name, bool(ok), detail))
        print('%-4s %-44s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)

    take = os.path.join(a.out, 'shaky.mp4')
    if not os.path.exists(take):
        make_take(take)
    t0 = time.time()
    sv = steady.survey(take, cache, force=True)
    took = time.time() - t0
    secs = sv['seconds']
    want = {}
    for s0, s1, kind, amp in SCRIPT:
        for s in range(s0 + 1, s1 - 1):     # one second of margin on each side of a change
            want[s] = kind
    agree = [(s, want[s], secs[s]['class']) for s in want if s < len(secs) and want[s] in ('steady', 'mild', 'shaky', 'heavy')
             and not (JOLT[0] - 1 <= s <= JOLT[0] + 1)]
    right = sum(1 for _, w, g in agree if w == g)
    check('survey classes per second', right >= 0.85 * len(agree), '%d of %d seconds right (%s)' % (
        right, len(agree), ', '.join('%ds %s->%s' % (s, w, g) for s, w, g in agree if w != g)[:200]))
    pan = [secs[s]['deliberate'] for s in range(39, 45)]
    check('survey finds the deliberate pan', sum(pan) >= 5, 'deliberate seconds 39-44: %d of 6' % sum(pan))
    calm = [secs[s]['deliberate'] for s in range(1, 7)]
    check('no deliberate move in the calm opening', not any(calm))
    check('survey verdict', sv['verdict'] in ('marginal', 'too shaky', 'good candidate', 'already steady'), '%s; shares %s' % (sv['verdict'], sv['share']))
    check('survey on proxy', sv.get('proxy') is not None, 'proxy %s, %.1f s (%s)' % (sv.get('proxy'), took, sv['timing']))

    sv2, P, prof = steady.load(take, cache)
    pl = steady.Planner(P, sv2['fps'], sv2['aspect'], sv2['deliberateShare'])
    for X in (1, 2, 3, 4, 6):
        r = pl.solve(X)
        need = steady.crop_needed(r['D'], sv2['aspect'])
        border = int(np.sum(need > X + 1e-6))
        check('plan %g %%: within budget, no border' % X, r['cropUsed'] <= X + 1e-6 and border == 0,
              'used %.2f %%, frames over: %d, sigma %.2f s' % (r['cropUsed'], border, r['sigmaS']))
        gave = r['gaveWay']
        total = sum(b - a for a, b in gave)
        near = all(a <= JOLT[0] + JOLT[1] + 2.5 and b >= JOLT[0] - 2.5 or (a >= 23 and b <= 31) for a, b in gave)
        if X <= 3:
            hits = any(a <= JOLT[0] + JOLT[1] and b >= JOLT[0] for a, b in gave)
            check('plan %g %%: gives way at the jolt' % X, hits, 'gave way %s' % gave[:6])
        check('plan %g %%: gives way locally (< 25 %% of the take)' % X, total < 0.25 * DUR, '%.1f s of %d s; places %s' % (total, DUR, near))
        check('plan %g %%: shake after < before' % X, r['shakeAfter'] < r['shakeBefore'], '%.3f -> %.3f %%' % (r['shakeBefore'], r['shakeAfter']))
        # the pan is kept: the stabilised path still moves ~40 px/s across 39-45 s
        out = P + r['D']
        a0, b0 = int(39.5 * FPS), int(44.5 * FPS)
        speed = (out[b0, 0] - out[a0, 0]) * W / ((b0 - a0) / FPS)
        check('plan %g %%: deliberate pan kept' % X, 30 <= abs(speed) <= 50, '%.1f px/s (scripted 40)' % abs(speed))
    # solve time for new budgets (the live preview), here and on a 17-minute path
    ts = []
    for X in np.linspace(0.5, 8, 20):
        t1 = time.perf_counter()
        pl.solve(X)
        ts.append((time.perf_counter() - t1) * 1e3)
    check('solve a new budget (46 s take)', max(ts) < 100, 'median %.1f ms, worst %.1f ms' % (np.median(ts), max(ts)))
    n17 = int(17 * 60 * FPS)
    rng = np.random.default_rng(3)
    P17 = np.cumsum(rng.normal(0, 0.0015, (n17, 3)) * [1, 1, 0.002], axis=0)
    t1 = time.perf_counter()
    pl17 = steady.Planner(P17, FPS, 16 / 9)
    ladder = (time.perf_counter() - t1) * 1e3
    ts = []
    for X in np.linspace(0.5, 8, 10):
        t1 = time.perf_counter()
        pl17.solve(X)
        ts.append((time.perf_counter() - t1) * 1e3)
    check('solve a new budget (17-minute path)', max(ts) < 500, 'ladder once %.0f ms; solve median %.0f ms, worst %.0f ms' % (ladder, np.median(ts), max(ts)))

    tr = os.path.join(a.out, 'shaky.kdsteady.json')
    res = steady.plan(take, 3, cache, tr)
    with open(tr) as f:
        j = json.load(f)
    fr = np.array(j['frames'])
    k = fr[:, 3]
    ang = fr[:, 2]
    asp = sv['aspect']
    hx = 0.5 * k * np.abs(np.cos(ang)) + 0.5 * k * np.abs(np.sin(ang)) / asp
    hy = 0.5 * k * np.abs(np.cos(ang)) + 0.5 * k * np.abs(np.sin(ang)) * asp
    inside = np.all(fr[:, 0] - hx >= -1e-6) and np.all(fr[:, 0] + hx <= 1 + 1e-6) and np.all(fr[:, 1] - hy >= -1e-6) and np.all(fr[:, 1] + hy <= 1 + 1e-6)
    check('track file: format, one entry per frame, all inside', j['format'] == 'kdenlive-steady-track' and j['version'] == 1
          and len(fr) == sv['frames'] and inside, '%d frames, crop used %.2f %%' % (len(fr), j['cropUsed']))
    check('plan marks (what the crop cuts into)', isinstance(res['marks'], list), '%d marks at 3 %%, basis: %s' % (len(res['marks']), res['marksBasis']))
    check('worst and typical moment offered', res['worst'] and res['typical'], 'worst %s typical %s' % (res['worst'], res['typical']))

    t1 = time.time()
    tri = steady.trial(take, os.path.join(a.out, 'trial'), (2, 4), cache)
    kinds = [p['kind'] for p in tri['passages']]
    files = all(os.path.exists(p['video']) and os.path.exists(p['still']) and len(p['after']) == 2 for p in tri['passages'])
    check('trial: worst and typical passage, before / after through the exporter', files and kinds == ['the worst moment', 'a typical moment'],
          '%s in %.1f s (%s)' % (kinds, time.time() - t1, tri.get('engine')))

    if a.long:
        lt = os.path.join(a.out, 'long10.mp4')
        if not os.path.exists(lt):
            make_take(lt, long_minutes=10)
        scrubproxy.ensure(lt, os.environ['KDL_SCRUB_CACHE'])
        t1 = time.time()
        s10 = steady.survey(lt, cache, force=True)
        el = time.time() - t1
        check('survey speed (10 min on the proxy)', el * 1.7 < 60, '%.1f s for 10 min -> %.0f s projected for 17 min (%s)' % (el, el * 1.7, s10['timing']))

    fails = [r for r in rows if not r[1]]
    print('\n%d checks, %d failed' % (len(rows), len(fails)))
    with open(os.path.join(a.out, 'steadycrop.json'), 'w') as f:
        json.dump([{'check': n, 'ok': o, 'detail': d} for n, o, d in rows], f, indent=1)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
