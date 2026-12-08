#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Tool test: the one-pass cut's time estimate from a short real trial at the delivery size (src/agent/README.md
section 32 "polish", item 4; fastexport.py cut_trial_time, export.py _plan_cut_fast, deliver.py sizes_cut).

Synthetic only (made in OUT): cutexport.py's three 1920x1080 10-bit 4:2:2 takes and its cut (take A 30..150, take B
50..140 with a look, take C 20..170 steadied with a look), delivered at 720p and at 1080p.

  estimate   export.py plan at each size: the time from the trial (basis says so), recorded in the cut time book;
             the plan again reads the book (warm, under a second)
  actual     export.py run at each size with an empty pre-render cache (nothing reused): the estimate within 25 % of
             the wall time; the two sizes' estimates differ the way the runs do (the estimate scales with the size)
  sizecard   deliver.sizes for the cut: its rows' times come from the trials (one per size), the line says so

usage: cuttime.py --out DIR [--keep]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
AUTO = os.path.normpath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, HERE)
sys.path.insert(0, AUTO)
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(HERE)))), '_build',
                                                os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(HERE))))))
for _n in ('ffmpeg', 'ffprobe'):
    _c = os.path.expanduser('~/CraftRoot/bin/' + _n)
    if not os.environ.get(_n.upper()) and os.access(_c, os.X_OK):
        os.environ[_n.upper()] = _c
FAILS = []
NUM = {}


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)
    return ok


def export_py(*args, env=None):
    return subprocess.run([sys.executable, os.path.join(AUTO, 'export.py')] + list(args), capture_output=True, text=True, env=env or os.environ)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    lib = os.path.join(out, 'library')
    os.makedirs(lib, exist_ok=True)
    for d in ('movies', 'steadycache'):
        shutil.rmtree(os.path.join(lib, d), ignore_errors=True)
    for d in ('work', 'prerender', 'runcache'):
        shutil.rmtree(os.path.join(out, d), ignore_errors=True)
    os.environ.update({'KDL_EXPORT_WORK': os.path.join(out, 'work'), 'KDL_PRERENDER': os.path.join(out, 'prerender'),
                       'KDL_EXPORT_SPEED': os.path.join(out, 'speedbook.json'), 'KDL_ARTIST_PREFS': os.path.join(out, 'prefs.json'),
                       'KDL_SCRUB_CACHE': os.path.join(out, 'scrub'), 'KDL_EXPORT_WATCH_PARENT': '0'})
    import cutexport as CE
    import importlib.util
    spec = importlib.util.spec_from_file_location('deliver_tool', os.path.join(AUTO, 'deliver.py'))   # not this folder's check
    deliver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(deliver)
    import steady
    n = 10 * CE.FPS
    takes = {}
    for key, poses, shift in (('A', CE.still(n), 0.0), ('B', CE.still(n), -0.04), ('C', CE.shaky(n), 0.03)):
        p = os.path.join(lib, 'take%s.mov' % key)
        if not os.path.exists(p):
            CE.make_take(p, poses, shift)
        takes[key] = {'path': p, 'frames': n, 'name': 'Take %s' % key}
    steady.survey(takes['C']['path'], os.path.join(lib, 'steadycache'), force=True)
    steady.use(lib, takes['C']['path'], 4.0, words='steady it within 4 %', cache=os.path.join(lib, 'steadycache'))
    grades = {'A@1': {'exposure': 0.0, 'saturation': 1.0},
              'B@2': {'exposure': 0.0, 'saturation': 1.0, 'look': {'name': 'warm-pastel', 'strength': 1.0}},
              'C@3': {'exposure': 0.4, 'saturation': 1.0, 'look': {'name': 'soft-coral', 'strength': 1.0}}}
    CE.write_library(lib, takes, grades)
    segs = [{'clip': 'A', 'in_s': 30 / 24.0, 'out_s': 150 / 24.0, 'grade': 'A@1'},
            {'clip': 'B', 'in_s': 50 / 24.0, 'out_s': 140 / 24.0, 'grade': 'B@2'},
            {'clip': 'C', 'in_s': 20 / 24.0, 'out_s': 170 / 24.0, 'grade': 'C@3'}]
    res = {}
    for hgt in (720, 1080):
        jp, job = CE.write_job(lib, 'cut%d' % hgt, segs, {'deliver': {'height': hgt, 'quality': 70, 'aac': 96, 'label': '%dp' % hgt}, 'cut_fx': {}})
        t0 = time.time()
        pl = json.loads(export_py('plan', jp).stdout.strip().splitlines()[-1])
        plan_s = time.time() - t0
        t0 = time.time()
        pl2 = json.loads(export_py('plan', jp).stdout.strip().splitlines()[-1])
        plan2_s = time.time() - t0
        check('estimate %dp: one pass, the time from a trial at this size' % hgt, pl.get('path') == 'one pass'
              and any('trial' in b for b in pl.get('basis') or []), '%s s; basis %s; planned in %.1f s' % (pl.get('seconds'), pl.get('basis'), plan_s))
        check('estimate %dp: the plan again reads the recorded trial' % hgt, any('remembered' in b for b in pl2.get('basis') or [])
              and abs((pl2.get('seconds') or 0) - (pl.get('seconds') or -1)) < 0.05,
              '%s s, basis %s, %.1f s to plan' % (pl2.get('seconds'), pl2.get('basis'), plan2_s))
        # the export itself, nothing reused (its own empty pre-render cache)
        env = dict(os.environ, KDL_PRERENDER=os.path.join(out, 'runcache', str(hgt)))
        t0 = time.time()
        r = export_py('run', jp, env=env)
        wall = time.time() - t0
        st = json.load(open(os.path.join(job['dest'], '.export', 'state.json')))
        d0 = next(iter(st.get('done', {}).values()), {})
        ok = r.returncode == 0 and st.get('state') == 'done'
        err = (pl['seconds'] / wall - 1) * 100 if ok else None
        res[hgt] = {'estimate': pl['seconds'], 'actual': round(wall, 1), 'error_pct': None if err is None else round(err, 1),
                    'reused': (d0.get('prerendered') or {}).get('segments')}
        check('actual %dp: the estimate within 25 %% of the export\'s wall time' % hgt, ok and abs(err) <= 25,
              'estimated %.1f s, made in %.1f s (%+.0f %%)' % (pl['seconds'], wall, err) if ok else r.stderr[-600:])
    NUM['cut'] = res
    if all(res[h]['error_pct'] is not None for h in res):
        ratio_e = res[1080]['estimate'] / res[720]['estimate']
        ratio_a = res[1080]['actual'] / res[720]['actual']
        NUM['ratio'] = {'estimate': round(ratio_e, 2), 'actual': round(ratio_a, 2)}
        check('the estimate scales with the delivery size as the export does', abs(ratio_e / ratio_a - 1) <= 0.25,
              '1080p / 720p: estimate %.2f, export %.2f' % (ratio_e, ratio_a))
    lad = deliver.sizes(os.path.join(lib, 'job-cut720.json'), frames=[720], qualities=[70, 52], emit=lambda d: None)
    rows = lad['rows']
    NUM['sizecard'] = [(r['words'], r.get('time'), r.get('basis')) for r in rows]
    check('sizecard: the rows\' times from the trials, said in the line', rows and all('trial' in r.get('basis', '') for r in rows)
          and 'short trial' in lad['line'], (lad['line'], NUM['sizecard']))
    print('numbers: ' + json.dumps(NUM))
    print('\n%d failed%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    if not a.keep:
        shutil.rmtree(out, ignore_errors=True)
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
