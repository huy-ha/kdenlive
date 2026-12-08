#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check: no test instance writes into the filmmaker's own folders. Every instance started by agentic/run-dev.sh gets
its own export jobs, exports, export scratch, trash, pictures, pre-renders, filter files, scrub / steady caches and
downloads, under its run folder, unless the caller gave them (before: only the agent suite set KDL_EXPORT_JOBS, and
other test instances wrote export jobs into ~/Library/Application Support/kdenlive/exports). The regression runner
gives each check's instance roots inside the check's own folder.

  testroots.py --out DIR
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
ROOTS = ['KDL_EXPORT_JOBS', 'KDL_EXPORT_ROOT', 'KDL_EXPORT_WORK', 'KDL_TRASH_DIR', 'KDL_PICTURES', 'KDL_PRERENDER',
         'KDL_FILTER_CACHE', 'KDL_SCRUB_CACHE', 'KDL_STEADY_CACHE', 'KDL_DOWNLOADS', 'KDL_EXPORT_NO_OPEN']
FAILS = []


def check(ok, what, detail=''):
    print(('PASS ' if ok else 'FAIL ') + what + (('  -- ' + str(detail)[:400]) if detail and not ok else ''), flush=True)
    if not ok:
        FAILS.append(what)


def proc_env(pid):
    out = subprocess.run(['ps', '-E', '-ww', '-o', 'command=', '-p', str(pid)], capture_output=True, text=True).stdout
    return {t.split('=', 1)[0]: t.split('=', 1)[1] for t in out.split() if '=' in t and t.startswith('KDL_')}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in ROOTS and k not in ('KDL_TEST_ROOTS', 'KDL_REAL_ROOTS')}
    env.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
    env['KDL_INSTANCE'] = 'testroots'
    run = '/tmp/kdl-%s-testroots' % os.path.basename(env['KDL_BUILD'].rstrip('/'))
    subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
    r = subprocess.run([RUN_DEV, 'start'], env=env, capture_output=True, text=True, timeout=120)
    try:
        check(r.returncode == 0, 'a test instance starts with no roots given', r.stdout + r.stderr)
        pid = int(open(os.path.join(run, 'pid')).read())
        time.sleep(1)
        e = proc_env(pid)
        missing = [k for k in ROOTS if k not in e]
        check(not missing, 'run-dev.sh gives a test instance every root of its own', missing)
        home = os.path.expanduser('~')
        outside = {k: v for k, v in e.items() if k in ROOTS and not v.startswith(run + '/')}
        check(not outside, 'every root is under the instance\'s run folder, none in the filmmaker\'s folders', outside)
        check(all(not v.startswith(os.path.join(home, 'Library')) and not v.startswith(os.path.join(home, 'Movies')) for k, v in e.items() if k in ROOTS),
              'nothing in ~/Library or ~/Movies')
    finally:
        subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
    # the regression runner: every check's instance gets roots inside its own folder
    sys.path.insert(0, os.path.dirname(HERE))
    import regression as rg
    os.makedirs(os.path.join(out, 'x'), exist_ok=True)
    for flags in ((), ('STANDIN',)):
        ie = rg.instance_env('x', {}, flags, os.path.join(out, 'x'))
        bad = [k for k in ROOTS if not ie.get(k, '').startswith(os.path.join(out, 'x') + '/')]
        check(not bad, 'the regression runner puts every root of a check\'s instance in the check\'s folder %s' % (list(flags) or ''), bad)
    print('\n%s' % ('ALL PASS' if not FAILS else '%d failed' % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
