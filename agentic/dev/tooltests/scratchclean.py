#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check: J4, the app cleans its own scratch by itself under a budget and says what it keeps (agentic/autoedit/scratch.py,
scratch.state / scratch.clean in tools_deliver.cpp).

Synthetic only, in DIR: a jobs folder with comparison sets of known sizes and ages, a library with sound versions, the
exporter's work, background pieces, an exports folder (the artist's films), a set marked kept (.keep) and one named in
keep.json. Then, offline:
  report   one sentence in film words: each kind, its size, since when; the total of the budget; exports never touched
  clean    under a budget: the oldest go first until it fits; one older than the age limit goes even when it fits; a set
           in use (touched now) stays; the kept ones stay; nothing under the exports folder is removed
With --socket S (an app started with KDL_EXPORT_JOBS=DIR/jobs KDL_EXPORT_ROOT=DIR/movies KDL_EXPORT_WORK=DIR/work
KDL_PRERENDER=DIR/pre KDL_FILTER_CACHE=DIR/fc): scratch.state answers with the sentence; scratch.clean clears down to
the budget (KDL_SCRATCH_BUDGET_GB in the app's environment).

usage: scratchclean.py --out DIR [--socket S]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
SCRIPT = os.path.join(TREE, 'agentic', 'autoedit', 'scratch.py')
PY = sys.executable
FAILS = []
MB = 1000 * 1000


def check(ok, what, detail=''):
    print(('ok   ' if ok else 'FAIL ') + what + ('' if ok or not detail else '  (%s)' % str(detail)[-500:]), flush=True)
    if not ok:
        FAILS.append(what)


def blob(path, mb, age_days):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.truncate(int(mb * MB))
    t = time.time() - age_days * 86400
    os.utime(path, (t, t))
    d = os.path.dirname(path)
    os.utime(d, (t, t))


def material(root):
    shutil.rmtree(root, ignore_errors=True)
    j = os.path.join(root, 'jobs')
    blob(os.path.join(j, 'deliver', 'sizes-old', 'piece.mov'), 30, 20)      # older than the age limit
    blob(os.path.join(j, 'deliver', 'compare-a', 'a.png'), 40, 5)
    blob(os.path.join(j, 'deliver', 'compare-b', 'b.png'), 40, 3)
    blob(os.path.join(j, 'deliver', 'listen-now', 'x.m4a'), 20, 0)          # in use
    blob(os.path.join(j, 'deliver', 'match-kept', 'look.png'), 25, 9)
    open(os.path.join(j, 'deliver', 'match-kept', '.keep'), 'w').close()
    blob(os.path.join(j, 'deliver', 'compare-named', 'n.png'), 25, 8)
    json.dump({'keep': [os.path.join(j, 'deliver', 'compare-named')]}, open(os.path.join(j, 'keep.json'), 'w'))
    blob(os.path.join(root, 'lib', 'sound', 'T1', 'samples', 's.wav'), 15, 4)
    blob(os.path.join(root, 'work', 'job1', 'w.mov'), 35, 2)
    blob(os.path.join(root, 'pre', 'store', 'p1', 'seg.mov'), 30, 1)
    blob(os.path.join(root, 'movies', 'Picnic', 'For keeping', 'Picnic.mp4'), 50, 30)
    return j


def run(root, *args, env=None):
    e = dict(os.environ)
    e.update({'KDL_EXPORT_WORK': os.path.join(root, 'work'), 'KDL_PRERENDER': os.path.join(root, 'pre'),
              'KDL_FILTER_CACHE': os.path.join(root, 'fc')})
    e.update(env or {})
    r = subprocess.run([PY, SCRIPT] + list(args) + ['--jobs', os.path.join(root, 'jobs'), '--library', os.path.join(root, 'lib'),
                                                     '--movies', os.path.join(root, 'movies')], capture_output=True, text=True, env=e)
    return json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {'error': r.stderr[-400:]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--socket')
    a = ap.parse_args()
    root = os.path.abspath(a.out)
    material(root)
    rep = run(root, 'report', '--budget-gb', '0.15')
    line = rep.get('line', '')
    print('     ' + line)
    check(all(w in line for w in ('Comparisons and size trials', 'Sound versions', 'exporter', 'prepared in the background')),
          'report: each kind is named in film words', line)
    check('of the 150 MB I allow myself' in line and 'exports' in line and 'never touched' in line, 'report: the total of the budget; exports never touched', line)
    check(not any(x in line for x in ('/', '.mov', 'jobs', 'deliver')), 'report: no folder or file name in the sentence', line)
    tot = rep.get('total_bytes', 0)
    check(abs(tot - 260 * MB) < 2 * MB, 'report: the size is what is there, exports left out (%d MB)' % (tot // MB), tot)

    res = run(root, 'clean', '--budget-gb', '0.15')
    gone = {os.path.relpath(r['path'], root) for r in res.get('removed', [])}
    print('     removed: %s; %s' % (sorted(gone), res.get('line')))
    check('jobs/deliver/sizes-old' in gone, 'clean: one older than the age limit goes')
    check('jobs/deliver/compare-a' in gone and 'lib/sound/T1/samples' in gone, 'clean: the oldest go first')
    check(res.get('total_bytes', 1e12) <= 150 * MB, 'clean: the scratch fits the budget after (%d MB)' % (res.get('total_bytes', 0) // MB))
    check('pre/store/p1' not in gone or 'work/job1' in gone, 'clean: newer ones stay while it fits')
    check(os.path.exists(os.path.join(root, 'jobs', 'deliver', 'listen-now')), 'clean: a set in use stays')
    check(os.path.exists(os.path.join(root, 'jobs', 'deliver', 'match-kept')) and os.path.exists(os.path.join(root, 'jobs', 'deliver', 'compare-named')),
          'clean: what the artist chose to keep stays (.keep, keep.json)')
    check(os.path.exists(os.path.join(root, 'movies', 'Picnic', 'For keeping', 'Picnic.mp4')), 'clean: the export is never removed')

    if a.socket:
        sys.path.insert(0, os.path.join(TREE, 'agentic', 'dev', 'agenttests'))
        from editor import Editor
        material(root)
        ed = Editor(a.socket)
        r = ed.ok('scratch.state', {})
        check('Comparisons and size trials' in r.get('line', ''), 'app: scratch.state answers in film words', r)
        r = ed.ok('scratch.clean', {})
        check(os.path.exists(os.path.join(root, 'movies', 'Picnic', 'For keeping', 'Picnic.mp4')) and
              not os.path.exists(os.path.join(root, 'jobs', 'deliver', 'sizes-old')), 'app: scratch.clean clears the old, keeps the export', r)
    print('\n' + ('all checks passed' if not FAILS else '%d failed: %s' % (len(FAILS), '; '.join(FAILS))))
    shutil.rmtree(root, ignore_errors=True)
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
