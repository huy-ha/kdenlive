#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check (realuse): quick-scrub copies never fill the filmmaker's disk.

    scrubroom.py --out DIR

Before: the scrub copies were bounded only by a 40 GB cache size, with no look at free space (on the filmmaker's Mac,
with about 40 GB free, a large folder could have taken the disk to nothing; the whole 64-minute camera folder needs
about 6 GB). Now scrubproxy.py keeps RESERVE (20 GB, KDL_SCRUB_RESERVE_GB) free: older copies go first, and when a take
still does not fit, nothing is written and the app is told "no room" (exit 3), so it scrubs from the originals.
Synthetic media only; no application.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
SP = os.path.join(TREE, 'agentic', 'autoedit', 'scrubproxy.py')
PY = sys.executable
FAILS = []


def check(ok, what, detail=''):
    print(('PASS ' if ok else 'FAIL ') + what + (('  -- ' + str(detail)[:500]) if detail and not ok else ''), flush=True)
    if not ok:
        FAILS.append(what)


def ensure(src, cache, reserve_gb, free=None):
    env = dict(os.environ, KDL_SCRUB_RESERVE_GB=str(reserve_gb))
    if free is not None:
        env['KDL_SCRUB_FREE_BYTES'] = str(int(free))   # a fixed free space: other checks write to the disk meanwhile
    r = subprocess.run([PY, '-I', SP, 'ensure', src, '--cache', cache], capture_output=True, text=True, env=env)
    try:
        j = json.loads(r.stdout)
    except ValueError:
        j = {}
    return r.returncode, j


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    clips = []
    for i in range(3):
        p = os.path.join(out, 'room%d.mov' % i)
        if not os.path.exists(p):
            subprocess.run(['/opt/homebrew/bin/ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1920x1080:rate=25', '-t', '20',
                            '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '40', '-pix_fmt', 'yuv420p', p], check=True)
        clips.append(p)
    cache = os.path.join(out, 'cache')
    shutil.rmtree(cache, ignore_errors=True)
    os.makedirs(cache)
    free_gb = shutil.disk_usage(cache).free / (1 << 30)
    # 1. plenty of room: the copy is made
    code, j = ensure(clips[0], cache, 1)
    check(code == 0 and j.get('file'), 'with room, a quick-scrub copy is made', (code, j))
    # 2. the reserve is the whole free space: nothing fits, nothing is written, the app is told
    before = sorted(os.listdir(cache))
    code, j = ensure(clips[1], cache, free_gb + 50)
    check(code == 3 and j.get('error') == 'noroom', 'with no room under the reserve, the maker says "no room" (exit 3)', (code, j))
    check(sorted(os.listdir(cache)) == [] or not any(n.startswith('.part-') for n in os.listdir(cache)), 'no half-made copy is left')
    # 3. room for exactly one more: the oldest copy goes first, the new one is made
    used = sum(os.path.getsize(os.path.join(cache, n)) for n in os.listdir(cache) if not n.endswith('.json'))
    need = int(20 / 60.0 * (95 << 20))           # scrubproxy's estimate for a 20 s take
    # pretend the disk has exactly the reserve plus room for the new copy (not for both)
    code, j = ensure(clips[2], cache, 1, free=(1 << 30) + need - used + (1 << 20))
    left = [n for n in os.listdir(cache) if n.endswith('.mov')]
    check(code == 0 and len(left) == 1 and j.get('file') in left, 'when the copies would pass the reserve, the oldest goes first', (code, left, before))
    print('\n%s' % ('ALL PASS' if not FAILS else '%d failed' % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
