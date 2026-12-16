#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[latency] The film's last screen is on screen before the engine starts (src/agent/launchsnapshot.h).

  python3 agentic/dev/tooltests/launchstill.py --out DIR

A hidden test instance: the first launch has no saved screen (nothing shown early); quitting saves one (bounded size,
in the instance's own home); the next launch draws it well before the live chat view and hands over to the live view;
an unreadable saved screen is ignored (the launch is as before). Exit code 0 when every check passed.
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, '..'), os.path.join(HERE, '..', 'agenttests')]
import latencybench as LB  # noqa: E402
from scenario import FAILS, check  # noqa: E402


def launch(out):
    env, ed, t0, ready = LB.start(out, 'launchstill')
    spawn = int(env['KDL_BENCH_SPAWN_MS'])
    t = time.time()
    st = {}
    while time.time() - t < 30:
        st = ed.ok('chat.latency', {})
        if st.get('viewReadyAt'):
            break
        time.sleep(0.1)
    time.sleep(1.0)
    st2 = ed.ok('chat.latency', {})
    return env, ed, spawn, st, st2


def stop(env):
    subprocess.run([LB.regression.RUN_DEV, 'stop'], env=env, capture_output=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    home = '/tmp/kdl-%s-rg-launchstill/roots/home' % os.path.basename(os.path.normpath(os.environ['KDL_BUILD']))
    shot = os.path.join(home, 'Library', 'Application Support', 'kdenlive', 'screens', 'last.jpg')
    if os.path.exists(shot):
        os.remove(shot)
    env, ed, spawn, st, _ = launch(out)
    check(not st.get('stillShownAt'), 'first launch: no saved screen, nothing shown early')
    stop(env)
    check(os.path.exists(shot) and os.path.getsize(shot) < 2 * 1024 * 1024, 'quitting saved the last screen, bounded (%s bytes)'
          % (os.path.getsize(shot) if os.path.exists(shot) else None))
    env, ed, spawn, st, st2 = launch(out)
    still = st.get('stillShownAt', 0) - spawn
    view = st.get('viewReadyAt', 0) - spawn
    check(st.get('stillShownAt', 0) > 0 and still < view, 'next launch: the saved screen at %d ms, the live view at %d ms' % (still, view))
    check(st2.get('stillUp') is False, 'and the still screen made way for the live one')
    stop(env)
    with open(shot, 'wb') as f:
        f.write(b'not a picture')
    env, ed, spawn, st, _ = launch(out)
    check(not st.get('stillShownAt') and st.get('viewReadyAt'), 'an unreadable saved screen is ignored; the launch is as before')
    stop(env)
    print('%d failed' % len(FAILS))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
