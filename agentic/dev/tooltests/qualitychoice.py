#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The quality choice (agentic/autoedit/qualitychoice.py): the same seconds at several picture-quality levels, side by
side at actual pixels, with the measured size of the whole set per level.

  python3 agentic/dev/tooltests/qualitychoice.py --out DIR [--tool PATH/gradeexport]

SYNTHETIC media only (two noisy 59.94 takes, one slowed in the choice). Checked: one sheet, a cell per take and level
at actual pixels of the deliverable (never scaled), sizes falling with the level, the whole-set figure = the measured
rate x the set's length (+ sound), the whole-set figure against a real export of the whole set at one level (within
25 %), the sentence in film words. Writes DIR/qualitychoice.json; exit code 0 when every check passed.
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AUTOEDIT = os.path.abspath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTOEDIT)
FAILS, RESULTS = [], {}


def check(name, ok, detail=''):
    print('%s %s %s' % ('PASS' if ok else 'FAIL', name, detail), flush=True)
    RESULTS.setdefault('checks', []).append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:3000]})
    if not ok:
        FAILS.append(name)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--tool')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    os.environ['KDL_EXPORT_WORK'] = os.path.join(out, 'work')
    os.environ['KDL_PRERENDER'] = os.path.join(out, 'pre')
    os.environ['KDL_EXPORT_SPEED'] = os.path.join(out, 'speed.json')
    import fastexport as FX
    import importlib.util
    spec = importlib.util.spec_from_file_location('slowmo_check', os.path.join(HERE, 'slowmo.py'))
    T = importlib.util.module_from_spec(spec)       # this folder's slowmo check: its exporter finder
    spec.loader.exec_module(T)
    os.environ['KDL_GRADEEXPORT'] = T.find_tool(out, a.tool)
    FX._NATIVE.clear()
    import qualitychoice as Q
    os.makedirs(os.path.join(out, 'work'), exist_ok=True)
    takes = []
    for k, (col, seed) in enumerate((('0x606060', 1), ('0x504a40', 7))):
        p = os.path.join(out, 'take%d.mov' % (k + 1))
        subprocess.run([FX.FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=1280x720:rate=60000/1001:d=6',
                        '-vf', 'noise=alls=%d:allf=t+u:all_seed=%d' % (18 + 6 * k, seed), '-c:v', 'hevc_videotoolbox', '-profile:v', 'rext',
                        '-pix_fmt', 'p210le', '-q:v', '75', '-tag:v', 'hvc1', '-color_range', 'pc', p], check=True)
        takes.append(p)
    g = {'version': 2, 'gamma': 'S-Log3', 'gamut': 'S-Gamut3.Cine', 'exposure': 0.0, 'saturation': 1.0}
    samples = [{'source': takes[0], 'grade': g, 'ss': 1.0, 'label': 'first take'}, {'source': takes[1], 'grade': g, 'ss': 1.0, 'label': 'second take'}]
    set_s = 2 * 6.0 * 2.5                    # the set: both takes, slowed
    r = Q.choose(samples, os.path.join(out, 'choice'), set_s, qualities=(82, 70, 50), seconds=2.0, size=(960, 540), out_fps='24000/1001',
                 work=os.path.join(out, 'work'), crop=(320, 180))
    RESULTS['choice'] = {k: v for k, v in r.items() if k != 'rows'}
    check('one sheet', os.path.exists(r['sheet']), r['sheet'])
    cells = [c for row in r['rows'] for c in row['cells']]
    check('a cell per take and level', len(cells) == 6, len(cells))
    from PIL import Image
    px = [Image.open(c['png']).size for c in cells]
    check('cells at actual pixels of the 960x540 deliverable (the 1280x720 region scaled by 0.75, never resized)', all(p == (240, 135) for p in px), px)
    rates = [lv['mbps'] for lv in r['levels']]
    check('sizes fall with the level', rates == sorted(rates, reverse=True) and rates[0] > rates[-1] * 1.5, rates)
    lv = r['levels'][1]
    check('whole set = measured rate x the set\'s length', abs(lv['set_bytes'] - lv['mbps'] * 1e6 * set_s / 8) < 0.02 * lv['set_bytes'] + 1e5, lv)
    # the figure against a real export of the whole set at that level
    tot = 0
    for t in takes:
        p = FX.plan_clip(t, g, options={'quality': lv['quality'], 'size': (960, 540), 'out_fps': '24000/1001', 'audio': 'none',
                                        'record': False, 'size_book': False, 'cache': False})
        rr = FX.run(p, os.path.join(out, 'whole.mov'))
        tot += rr['bytes']
        os.remove(os.path.join(out, 'whole.mov'))
    err = abs(lv['set_bytes'] - tot) / float(tot)
    RESULTS['whole_set'] = {'estimate': lv['set_bytes'], 'real': tot, 'error_pct': round(100 * err, 1)}
    check('the whole-set figure against the real export (within 25 %)', err < 0.25, RESULTS['whole_set'])
    # the app's way in: an export job as the chat writes it
    cache = os.path.join(out, 'cache')
    os.makedirs(cache, exist_ok=True)
    json.dump([{'clip': 'A%d' % (i + 1), 'duration_s': 6.0, 'source_path': t} for i, t in enumerate(takes)], open(os.path.join(cache, 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {'A1': g, 'A2': g}}, open(os.path.join(out, 'grades.json'), 'w'))
    jp = os.path.join(out, 'job.json')
    json.dump({'cache': cache, 'grades': os.path.join(out, 'grades.json'), 'fps': '24000/1001', 'preset': 'deliver',
               'deliver': {'height': 540, 'aac': 96}, 'items': [{'clip': 'A1', 'in_s': 0, 'out_s': 6.0}, {'clip': 'A2', 'in_s': 1.0, 'out_s': 5.0}]},
              open(jp, 'w'))
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        Q.main(['qualitychoice.py', 'job', jp, os.path.join(out, 'jobchoice'), '--slow'])
    jr = json.loads(buf.getvalue().strip().splitlines()[-1])['quality_choice']
    want_s = (6.0 + 4.0) * 2.5
    lv = jr['levels'][-1]
    check('job: the set is the job\'s takes at their slowed length, with the 96k sound',
          abs(lv['set_bytes'] - (lv['mbps'] * 1e6 + 96000) * want_s / 8) < 0.02 * lv['set_bytes'] + 1e5 and os.path.exists(jr['sheet']), lv)
    for w in ('codec', 'bitrate', 'file', 'fps', 'pixel', 'encode'):
        check('sentence: no "%s"' % w, w not in r['line'].lower(), r['line'])
    RESULTS['failed'] = FAILS
    json.dump(RESULTS, open(os.path.join(out, 'qualitychoice.json'), 'w'), indent=1, default=str)
    print('qualitychoice: %d checks, %d failed' % (len(RESULTS['checks']), len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
