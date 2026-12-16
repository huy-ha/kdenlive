#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""perfbench: one command, one table: how fast the graded export and the grading preview are on this Mac.

    perfbench.py [--out DIR] [--repeat 3] [--real CASES.json] [--only export,still,sheet,moving,kernels,bake]
                 [--baseline-tool PATH]

Material: a generated clip (3840x2160 10-bit 4:2:2 HEVC, 59.94 fps, full range, like the cameras; made once in --out,
default a temporary folder) with a generated grade, an exposure track and a look with a glow. With --real, real takes
from a JSON file kept OUTSIDE the repository (never commit footage paths):
    {"cases": [{"name": "day", "source": "/path/C0001.MP4", "grade": "/path/C0001_base.json", "look": "/path/look.json",
                "stab": "/path/C0001.kdsteady.json" (optional), "time_s": 10.0, "piece": [ss, t]}],
     "sheet": {"sources": ["/path/a.MP4", ...], "grades": ["/path/a_base.json", ...], "look": "/path/look.json"}}
Cases whose files are missing are skipped (printed as such).

Rows (each repeated --repeat times: min / median / max, and the 1-minute load average):
  export 4K q70 / 1080p q82     fastexport.run of the piece, cache off: seconds and x real time
  still cold / same / changed   gradepreview.still: first look at a frame, the same again, after "one step darker"
  sheet cold / 3 changed / cached frames, new process   gradepreview.sheet of N cells (480x270)
  moving 3 s                    a 3 s 1080p piece after a grade change (fastexport.run)
  kernels                       GPU ms per frame per stage (gradeexport GE_PROF=1, null encode)
  bake                          65^3 LUT bake, threaded vs one thread
With --baseline-tool, the still of every case is also rendered by that gradeexport build and the picture difference
(max / mean / p99.9 of the 10-bit output codes) is printed: the correctness guard for kernel changes.

Machine rules it keeps: the shared 4K lock (KDL_4K_LOCK, default <repo>/../_notes/4k.lock when that folder exists) is
held around every decode; it stops when the disk would go under 45 GB free; it writes only inside --out.
"""
import argparse
import contextlib
import copy
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fastexport as FX  # noqa: E402
import gradepreview as GP  # noqa: E402
import colorsci as cs  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
KEEP_FREE = 45e9


def _lock_path():
    if os.environ.get('KDL_4K_LOCK'):
        return os.environ['KDL_4K_LOCK']
    d = os.path.abspath(os.path.join(HERE, '..', '..', '..', '_notes'))
    return os.path.join(d, '4k.lock') if os.path.isdir(d) else None


@contextlib.contextmanager
def lock4k():
    p = _lock_path()
    if not p:
        yield
        return
    while True:
        try:
            os.mkdir(p)
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - os.stat(p).st_mtime > 1800:
                    os.rmdir(p)
                    continue
            time.sleep(3)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            os.rmdir(p)


def room(path, need=0):
    free = shutil.disk_usage(path).free
    if free - need < KEEP_FREE:
        sys.exit('stopped: %.1f GB free; 45 GB must stay free' % (free / 1e9))


def load():
    return os.getloadavg()[0]


ROWS = []
FAILED = []


def row(name, values, unit='s', extra=''):
    v = sorted(values)
    ROWS.append((name, v[0], statistics.median(v), v[-1], unit, extra))
    print('%-46s %8.3f %8.3f %8.3f %-4s %s' % (name, v[0], statistics.median(v), v[-1], unit, extra), flush=True)


def synthetic(out):
    src = os.path.join(out, 'perfbench_4k422.mov')
    if not os.path.exists(src):
        room(out, 1e9)
        with lock4k():
            subprocess.run([FX._ff('ffmpeg'), '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                            'testsrc2=s=3840x2160:r=60000/1001:d=8,format=yuv422p10le,gblur=sigma=1.5,noise=alls=4:allf=t',
                            '-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=8', '-c:v', 'hevc_videotoolbox', '-profile:v', 'main42210',
                            '-pix_fmt', 'p210le', '-q:v', '60', '-g', '12', '-color_range', 'pc', '-colorspace', 'bt709',
                            '-color_primaries', 'bt709', '-color_trc', 'bt709', '-tag:v', 'hvc1', '-c:a', 'pcm_s16le', '-shortest', src],
                           check=True)
    grade = {'version': 2, 'gamma': 'S-Log3', 'gamut': 'S-Gamut3.Cine', 'exposure': 0.3,
             'exposure_hold': {'v': 1, 'on': True, 't': [0.0, 2.0, 4.0, 6.0, 8.0], 'e': [0.0, 0.5, -0.4, 0.6, 0.0],
                               'reference': 0.0, 'changes': [], 'basis': 'iris', 'fraction': 1.0}}
    look = os.path.join(HERE, 'looks', 'warm-pastel.json')
    plain = {k: v for k, v in grade.items() if k != 'exposure_hold'}
    # a held take (exposure track: the exporter's exact per-frame gain path) and a plain one; the still is inside a move
    return [{'name': 'synthetic-held', 'source': src, 'grade': grade, 'look': look, 'time_s': 3.0, 'piece': [1.0, 6.0]},
            {'name': 'synthetic-plain', 'source': src, 'grade': plain, 'look': look, 'time_s': 3.0, 'piece': [1.0, 6.0]}], \
        {'cells': [{'source': src, 'time_s': 0.2 + 0.25 * i, 'grade': dict(grade if i % 2 else plain, exposure=0.3 + 0.01 * i), 'look': look}
                   for i in range(30)]}


def real_cases(path):
    cfg = json.load(open(path))
    cases = []
    for c in cfg.get('cases', []):
        need = [c['source'], c['grade']] + ([c['look']] if c.get('look') else []) + ([c['stab']] if c.get('stab') else [])
        if not all(os.path.exists(p) for p in need):
            print('skipped (missing files): %s' % c.get('name'))
            continue
        c = dict(c, grade=json.load(open(c['grade'])))
        cases.append(c)
    sheet = None
    sh = cfg.get('sheet')
    if sh and all(os.path.exists(p) for p in sh['sources'] + sh['grades']):
        cells = []
        for s, g in zip(sh['sources'], sh['grades']):
            info = FX.probe(s)
            cells.append({'source': s, 'time_s': round(info['duration_s'] / 2, 2), 'grade': json.load(open(g)), 'look': sh.get('look')})
        sheet = {'cells': cells}
    elif sh:
        print('skipped (missing files): sheet')
    return cases, sheet


def _opts(out, c, extra=None):
    o = {'work': os.path.join(out, 'work'), 'speed_book': os.path.join(out, 'speedbook.json'), 'cache': False, 'record': False,
         'size_book': False, 'denoise': 'off'}
    if c.get('stab'):
        o['stab'] = c['stab']
    o.update(extra or {})
    return o


def bench_export(out, c, R):
    ss, t = c.get('piece', [0.0, 8.0])
    for label, extra in (('4K q70', {'quality': 70}), ('1080p q82', {'quality': 82, 'size': (1920, 1080)})):
        ws, rts, ld = [], [], []
        for _ in range(R):
            room(out, 2e9)
            with lock4k():
                t0 = time.perf_counter()
                p = FX.plan_clip(c['source'], copy.deepcopy(c['grade']), look=c.get('look'), options=_opts(out, c, dict(extra, ss=ss, t=t)))
                r = FX.run(p, os.path.join(out, 'bench_export.mov'))
                w = time.perf_counter() - t0
                ld.append(load())
            os.remove(r['out'])
            ws.append(w)
            rts.append(p.duration_s / w)
        row('%s export %s (%.0f s piece)' % (c['name'], label, t), ws, 's', 'x real time %.2f..%.2f, load %.1f..%.1f' % (min(rts), max(rts), min(ld), max(ld)))


def bench_still(out, c, R, baseline=None):
    cache = os.path.join(out, 'pcache')
    shutil.rmtree(cache, ignore_errors=True)
    o = {'cache_dir': cache}
    if c.get('stab'):
        o['stab'] = c['stab']
    res = {'cold': [], 'same': [], 'changed': []}   # changed = base exposure -0.17 x k (re-bakes: flare / black are not a gain)
    ld = []
    for k in range(R):
        with lock4k():
            shutil.rmtree(os.path.join(cache, 'frames'), ignore_errors=True)
            g = copy.deepcopy(c['grade'])
            res['cold'].append(GP.still(c['source'], c['time_s'], g, c.get('look'), options=o)['seconds'])
            res['same'].append(GP.still(c['source'], c['time_s'], g, c.get('look'), options=o)['seconds'])
            g['exposure'] = float(g.get('exposure', 0.0)) - 0.17 * (k + 1)
            res['changed'].append(GP.still(c['source'], c['time_s'], g, c.get('look'), options=o)['seconds'])
            h = g.get('exposure_hold')
            if h and h.get('e'):
                # the hold edited inside its range (the tables depend on the range only): no re-bake expected
                g2 = copy.deepcopy(g)
                g2['exposure_hold']['range'] = list(h.get('range') or [min(h['e']), max(h['e'])])
                g2['exposure_hold']['e'] = [x * (0.8 - 0.05 * k) for x in h['e']]
                GP.still(c['source'], c['time_s'], dict(g, exposure_hold=dict(h, range=g2['exposure_hold']['range'])), c.get('look'), options=o)
                r = GP.still(c['source'], c['time_s'], g2, c.get('look'), options=o)
                res.setdefault('hold edited', []).append(r['seconds'])
                if not r['luts_cached']:
                    FAILED.append('%s: a hold edit inside its range re-baked' % c['name'])
            ld.append(load())
    for k in [x for x in ('cold', 'same', 'changed', 'hold edited') if x in res]:
        row('%s still %s' % (c['name'], k), res[k], 's', 'load %.1f..%.1f' % (min(ld), max(ld)))
    if baseline is not False:
        baseline = baseline or FX.native_tool()      # no baseline build given: the export path of THIS build
        with lock4k():
            a = GP.still(c['source'], c['time_s'], copy.deepcopy(c['grade']), c.get('look'), options=o, out='yuv')['image']
            tool = os.environ.get('KDL_GRADEEXPORT')
            os.environ['KDL_GRADEEXPORT'] = baseline
            try:
                fps = float(FX.probe(c['source'])['fps'])
                ssf = int(round(c['time_s'] * fps)) / fps          # the frame the still shows (weights and grain seed from it)
                p = FX.plan_clip(c['source'], copy.deepcopy(c['grade']), look=c.get('look'), options=_opts(out, c, {'ss': ssf, 't': 1.0 / fps}))
                b = _export_frame(out, p, baseline)
            finally:
                if tool:
                    os.environ['KDL_GRADEEXPORT'] = tool
        av = np.concatenate([a['y'].ravel(), a['cbcr'].ravel()]).astype(int)
        d = np.abs(av - b)
        if d.max() > 2 or np.percentile(d, 99.9) > 1 or d.mean() > 0.01:
            FAILED.append('%s picture guard' % c['name'])
        print('%-46s max %d  mean %.4f  p99.9 %.0f  (10-bit codes vs baseline build)' % (c['name'] + ' picture guard', d.max(), d.mean(),
                                                                                            np.percentile(d, 99.9)), flush=True)
    shutil.rmtree(cache, ignore_errors=True)


def _export_frame(out, p, tool):
    """The export path's output codes for the first frame of plan p, rendered by `tool` (full size)."""
    info = p.info
    luts = FX._bake(p, os.path.join(out, 'work'), {})
    d = tempfile.mkdtemp(dir=out)
    cfg = FX.metal_config(p, luts)
    cfg.pop('out2', None)
    cfg.update({'primary': True, 'out': os.path.join(d, 'x.mov'), 'null_encode': True, 'dump_frame': 0, 'dump_dir': d, 'dump_only': ['out'],
                't': 1.0 / float(info['fps'])})
    with open(os.path.join(d, 'c.json'), 'w') as f:
        json.dump(cfg, f)
    subprocess.run([tool, os.path.join(d, 'c.json')], capture_output=True)
    a = (np.fromfile(os.path.join(d, 'out_0.raw'), dtype='<u2') >> 6).astype(int)
    shutil.rmtree(d)
    return a


def bench_sheet(out, sheet, R, name):
    cache = os.path.join(out, 'pcache')
    cells = sheet['cells']
    res = {'cold': [], 'first': [], 'changed': [], 'cached': []}
    ld = []
    for k in range(R):
        shutil.rmtree(cache, ignore_errors=True)
        GP.clear()
        o = {'cache_dir': cache}
        with lock4k():
            t0 = time.perf_counter()
            seen = []    # [latency] the sheet fills in cell by cell: when the first cell is ready
            cold = GP.sheet(cells, options=o, on_cell=lambda i, r: seen.append(time.perf_counter() - t0), first=[0, 1, 2, 3])
            res['cold'].append(time.perf_counter() - t0)
            res['first'].append(min(seen) if seen else float('nan'))
            ch = copy.deepcopy(cells)
            for c in ch[3:6]:
                c['grade']['exposure'] = float(c['grade'].get('exposure', 0.0)) - 0.17 * (k + 1)
            t0 = time.perf_counter()
            GP.sheet(ch, options=o)
            res['changed'].append(time.perf_counter() - t0)
            GP.clear()
            t0 = time.perf_counter()
            again = GP.sheet(cells, options=o)
            res['cached'].append(time.perf_counter() - t0)
            same = all(np.array_equal(x['image'], y['image']) for x, y in zip(cold, again))
            if not same:
                FAILED.append('%s sheet: cells delivered one by one differ from the same cells again' % name)
            ld.append(load())
    n = len(cells)
    row('%s sheet %d cells cold' % (name, n), res['cold'], 's', 'load %.1f..%.1f' % (min(ld), max(ld)))
    row('%s sheet %d cold, first cell shown' % (name, n), res['first'], 's')
    row('%s sheet 3 of %d changed' % (name, n), res['changed'], 's')
    row('%s sheet %d, frames cached, new process' % (name, n), res['cached'], 's')
    shutil.rmtree(cache, ignore_errors=True)


def bench_moving(out, c, R):
    ss = c.get('piece', [0.0, 8.0])[0]
    ws, ld = [], []
    for k in range(R):
        g = copy.deepcopy(c['grade'])
        g['exposure'] = float(g.get('exposure', 0.0)) - 0.17 * (k + 1)
        with lock4k():
            t0 = time.perf_counter()
            p = FX.plan_clip(c['source'], g, look=c.get('look'), options=_opts(out, c, {'ss': ss, 't': 3.0, 'size': (1920, 1080)}))
            r = FX.run(p, os.path.join(out, 'bench_moving.mov'))
            ws.append(time.perf_counter() - t0)
            ld.append(load())
        os.remove(r['out'])
    row('%s moving 3 s 1080p after a change' % c['name'], ws, 's', 'load %.1f..%.1f' % (min(ld), max(ld)))


def bench_kernels(out, c):
    ss = c.get('piece', [0.0, 8.0])[0]
    with lock4k():
        p = FX.plan_clip(c['source'], copy.deepcopy(c['grade']), look=c.get('look'), options=_opts(out, c, {'ss': ss, 't': 2.0}))
        luts = FX._bake(p, os.path.join(out, 'work'), {})
        cfg = FX.metal_config(p, luts)
        cfg.update({'out': os.path.join(out, 'k.mov'), 'null_encode': True})
        cp = os.path.join(out, 'k.json')
        with open(cp, 'w') as f:
            json.dump(cfg, f)
        r = subprocess.run([p.tool, cp], capture_output=True, text=True, env=dict(os.environ, GE_PROF='1'))
    line = [x for x in r.stderr.splitlines() if 'prof_ms_per_frame' in x]
    if line:
        st = {k: v for k, v in json.loads(line[0])['prof_ms_per_frame'].items() if v > 0}
        print('%-46s %s  (load %.1f)' % (c['name'] + ' kernels, GPU ms / frame', ', '.join('%s %.2f' % kv for kv in sorted(st.items(), key=lambda kv: -kv[1])),
                                         load()), flush=True)


def bench_bake(c, R):
    import render as Rn
    g = {k: v for k, v in c['grade'].items() if k not in ('exposure_hold', 'light_change')}
    _, gg, _ = Rn.effective_grade({'c': g}, {'clip': 'c'}, c.get('look'), None, 2.4)
    for n in (1, cs.BAKE_THREADS):
        os.environ['KDL_BAKE_THREADS'] = str(n)
        ts = []
        for _ in range(R):
            t0 = time.perf_counter()
            cs.bake_lut(gg, 65)
            ts.append(time.perf_counter() - t0)
        row('%s bake 65^3, %d thread(s)' % (c['name'], n), ts, 's', 'load %.1f' % load())
    os.environ.pop('KDL_BAKE_THREADS', None)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--out')
    ap.add_argument('--repeat', type=int, default=3)
    ap.add_argument('--real')
    ap.add_argument('--only', default='bake,kernels,still,sheet,moving,export')
    ap.add_argument('--baseline-tool')
    ap.add_argument('--no-synthetic', action='store_true')
    ap.add_argument('--quick', action='store_true', help='the self check: generated clip, stills (held and plain take) '
                    'against the export path of this build, a 30-cell sheet; exit 1 on any failure')
    a = ap.parse_args(argv)
    out = os.path.abspath(a.out or tempfile.mkdtemp(prefix='perfbench-'))
    os.makedirs(out, exist_ok=True)
    room(out)
    if FX.native_tool() is None:
        sys.exit('the native exporter is not built (native/build.sh); set KDL_GRADEEXPORT')
    if a.quick:
        a.repeat, a.only, a.real, a.no_synthetic = 1, 'still,sheet', None, False
    only = set(a.only.split(','))
    cases, sheets = [], []
    if not a.no_synthetic:
        sc, ss = synthetic(out)
        cases += sc
        sheets.append(('synthetic', ss))
    if a.real:
        rc, rs = real_cases(a.real)
        cases += rc
        if rs:
            sheets.append(('real', rs))
    print('perfbench %s, load %.1f, %.1f GB free' % (time.strftime('%Y-%m-%d %H:%M'), load(), shutil.disk_usage(out).free / 1e9))
    print('%-46s %8s %8s %8s' % ('', 'min', 'median', 'max'))
    for c in cases:
        if 'bake' in only:
            bench_bake(c, a.repeat)
        if 'kernels' in only:
            bench_kernels(out, c)
        if 'still' in only:
            bench_still(out, c, a.repeat, a.baseline_tool or None)
        if 'moving' in only:
            bench_moving(out, c, a.repeat)
        if 'export' in only:
            bench_export(out, c, a.repeat)
    if 'sheet' in only:
        for name, s in sheets:
            bench_sheet(out, s, a.repeat, name)
    shutil.rmtree(os.path.join(out, 'work'), ignore_errors=True)
    if FAILED:
        print('FAIL: ' + '; '.join(FAILED))
        return 1
    print('PASS perfbench%s' % (' quick' if a.quick else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
