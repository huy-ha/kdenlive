#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check: a half-written LUT never reaches ffmpeg (the "export plan failed: AVFilterGraph Error initializing filters /
Invalid data found when processing input" seen in the agent probes), and a failed plan is told in film words.

Cause: colorsci.write_cube wrote the 65-point table (about 7 MB) straight into its final name, and fastexport._lut reused
any file of that name. A plan replaced while it baked (export.plan with remembered sizes restarts the job's plan: the old
process is killed) or two jobs baking the same grade left / read half a table; lut3d refuses it.
  1. a writer killed while writing leaves no file under the final name (atomic write)
  2. a half table already on disk (left by an older build) is not reused: the export bakes it again, lut3d loads it
  3. ffmpeg refuses the half table with exactly the logged error (the reproduction)
  4. a failed plan prints one film sentence (no path, no ffmpeg text) and keeps the raw cause in "details"

  lutreuse.py --out DIR
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
AUTO = os.path.normpath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTO)
PY = sys.executable
FF = os.path.expanduser('~/CraftRoot/bin/ffmpeg')
FAILS = []


def check(ok, what, detail=''):
    print(('PASS ' if ok else 'FAIL ') + what + (('  -- ' + str(detail)[:300]) if detail and not ok else ''), flush=True)
    if not ok:
        FAILS.append(what)


def lut3d(path):
    r = subprocess.run([FF, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=64x36:d=0.1', '-filter_complex',
                        '[0:v]lut3d=file=%s:interp=tetrahedral[v]' % path, '-map', '[v]', '-f', 'null', '-'], capture_output=True, text=True)
    return r.returncode, r.stderr


def complete(path):
    """The table is whole: LUT_3D_SIZE^3 rows (the check's own count, independent of the code under test)."""
    size, rows = None, 0
    for line in open(path):
        t = line.split()
        if t and t[0] == 'LUT_3D_SIZE':
            size = int(t[1])
        elif len(t) == 3 and t[0][0] in '-.0123456789':
            rows += 1
    return size is not None and rows == size ** 3


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(os.path.join(out, 'luts'), exist_ok=True)
    import colorsci as cs
    import fastexport as fx
    import export as ex
    # 1. a writer killed mid-write
    target = os.path.join(out, 'killed.cube')
    code = ('import sys; sys.path.insert(0, %r); import colorsci as cs, numpy as np\n'
            'cs.write_cube(%r, np.random.default_rng(1).random((65 ** 3, 3)), 65)\n') % (AUTO, target)
    p = subprocess.Popen([PY, '-c', code])
    t0 = time.time()
    while time.time() - t0 < 20 and not any(f.startswith('killed.cube') for f in os.listdir(out)):
        time.sleep(0.005)
    time.sleep(0.05)
    p.send_signal(signal.SIGKILL)
    p.wait()
    check(not os.path.exists(target) or complete(target), 'a LUT writer killed while writing leaves no half table under the final name',
          os.path.getsize(target) if os.path.exists(target) else '')
    # 2 and 3. a half table on disk where an export reuses its LUT
    g = {'version': 2}
    cache = {}
    path = fx._lut(out, 'S1', g, None, 1.0, cache)
    rc_full, _ = lut3d(path)
    s = open(path).read()
    open(path, 'w').write(s[:len(s) // 2])
    rc_half, err_half = lut3d(path)
    check(rc_half != 0 and 'Error initializing filters' in err_half and 'Invalid data found' in err_half,
          'reproduced: ffmpeg refuses half a LUT with "Error initializing filters / Invalid data found when processing input"', err_half)
    path2 = fx._lut(out, 'S1', g, None, 1.0, {})
    rc2, err2 = lut3d(path2)
    check(rc_full == 0 and path2 == path and rc2 == 0 and complete(path2), 'a half LUT left on disk is baked again, never reused', err2)
    # 4. a failed plan in film words
    job = os.path.join(out, 'job.json')
    json.dump({'mode': 'clips', 'preset': 'keeping', 'items': [{'clip': 'S1', 'in_s': 0, 'out_s': 1}], 'cache': os.path.join(out, 'nolib'),
               'dest': os.path.join(out, 'dest')}, open(job, 'w'))
    r = subprocess.run([PY, os.path.join(AUTO, 'export.py'), 'plan', job], capture_output=True, text=True)
    last = (r.stdout.strip().split('\n') or [''])[-1]
    try:
        j = json.loads(last)
    except ValueError:
        j = {}
    line = j.get('line') or ''
    check(r.returncode != 0 and j.get('failed') is True and line and '/' not in line and 'ffmpeg' not in line.lower() and 'Error' not in line,
          'a failed plan is told in one film sentence', (r.returncode, last[:200]))
    check(bool(j.get('details')), 'a failed plan keeps the raw cause apart (details)', last[:200])
    print('\n%s' % ('ALL PASS' if not FAILS else '%d failed' % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
