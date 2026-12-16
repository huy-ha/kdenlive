#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[latency] Time from the artist's message (or launch / film open) to the first picture on screen, in a hidden test
instance on the synthetic film of the agent suite (agenttests/fixture.py). Real chat model (explicit models, never the
CLI default): costs cents.

    KDL_BUILD=<build> python agentic/dev/latencybench.py --out DIR [--runs 3] [--requests a,b] [--no-model]

Per request and run: the agent.metrics stages of the message (ms after send): taken (the chat model read it), first_text,
card (first card posted), picture (first picture card drawn: QML image ready, when the card reports it), landed,
reply_complete, route (instant = answered locally, no model). Launch: process start -> socket -> film open -> the first
picture card on screen. Writes DIR/latency.json and prints a table (min / median / max).
"""
import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'agenttests'))
sys.path.insert(0, os.path.join(HERE, 'tooltests'))
import regression  # noqa: E402
from editor import Editor  # noqa: E402

REQUESTS = {
    'brighter':  'make the second shot a bit brighter',
    'warmer':    'a bit warmer',
    'sheet':     'show me the sheet',
    'nexttake':  'next take',
    'twoshots':  'make shots 1 and 2 a bit brighter',    # refused by the direct path: the model + an editor task
}
STAGES = ('taken', 'first_text', 'card', 'picture', 'picture_drawn', 'landed', 'reply_complete', 'task_start', 'deep_started', 'deep_message', 'task_finished')


def start(out, name):
    env = regression.instance_env(name, {}, (), out)
    build = os.path.basename(os.path.normpath(env['KDL_BUILD']))
    run = '/tmp/kdl-%s-rg-%s' % (build, name)
    sock = run + '.sock'
    subprocess.run([regression.RUN_DEV, 'stop'], env=env, capture_output=True)
    t0 = time.monotonic()
    env['KDL_BENCH_SPAWN_MS'] = str(int(time.time() * 1000))
    subprocess.run([regression.RUN_DEV, 'start'], env=env, capture_output=True, timeout=120)
    while not os.path.exists(sock) and time.monotonic() - t0 < 120:
        time.sleep(0.05)
    ed = Editor(sock)
    while time.monotonic() - t0 < 120:
        try:
            if ed.call('project.info', {}, timeout=5).get('ok'):
                break
        except Exception:
            pass
        time.sleep(0.05)
    return env, ed, t0, time.monotonic() - t0


def wait_metrics(ed, mid, timeout=240):
    """until the reply is complete and any work it started has ended; 'picture' = the first card that shows a picture
    (not the task card): the colour card, a contact sheet, a version"""
    t0 = time.time()
    m = {}
    while time.time() - t0 < timeout:
        m = ed.ok('agent.metrics', {'message': mid})
        busy = any(x.get('state') in ('running', 'queued') for x in ed.ok('task.list', {}).get('tasks', []))
        if 'reply_complete' in m and not busy and time.time() - t0 > m['reply_complete'] / 1000.0 + 1.5:
            break
        time.sleep(0.2)
    pics = [c['t'] for c in m.get('cards', []) if c.get('card') not in ('task',)]
    if pics and 'picture' not in m:
        m['picture'] = min(pics)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--runs', type=int, default=3)
    ap.add_argument('--requests', default=','.join(REQUESTS))
    ap.add_argument('--name', default='latency')
    a = ap.parse_args()
    if not os.environ.get('KDL_BUILD'):
        sys.exit('set KDL_BUILD (the test build)')
    os.makedirs(a.out, exist_ok=True)
    fixdir = os.path.join(a.out, 'film')
    rows = []
    launches = []
    import words  # open_fixture
    for run in range(a.runs):
        env, ed, t0, ready = start(os.path.join(a.out, 'inst'), a.name)
        try:
            rec = {'run': run, 'socket_s': round(ready, 3)}
            spawn = int(env['KDL_BENCH_SPAWN_MS'])
            st = ed.call('chat.latency', {}, timeout=10).get('result') or {}
            rec['view_ready_s'] = round((st.get('viewReadyAt', 0) - spawn) / 1000.0, 3) if st.get('viewReadyAt') else None
            rec['still_shown_s'] = round((st.get('stillShownAt', 0) - spawn) / 1000.0, 3) if st.get('stillShownAt') else None
            rec['picture_at_launch_s'] = round((st.get('firstPictureAt', 0) - spawn) / 1000.0, 3) if st.get('firstPictureAt') else None
            t1 = time.monotonic()
            words.open_fixture(ed.sock, fixdir)
            rec['film_open_s'] = round(time.monotonic() - t1, 3)
            st = ed.call('chat.latency', {}, timeout=10).get('result') or {}
            rec['first_picture_s'] = round((st.get('firstPictureAt', 0) - spawn) / 1000.0, 3) if st.get('firstPictureAt') else None
            launches.append(rec)
            for key in a.requests.split(','):
                words_prepare(ed)
                ed.call('chat.clear', {})
                time.sleep(0.5)
                mid = ed.ok('chat.send', {'text': REQUESTS[key]}, ctx={'actor': 'user', 'origin': 'latencybench'})['id']
                m = wait_metrics(ed, mid)
                rows.append({'run': run, 'request': key, 'text': REQUESTS[key], 'metrics': {k: v for k, v in m.items() if k != 'state'},
                             'load': os.getloadavg()[0]})
                print(key, {k: m.get(k) for k in STAGES + ('route', 'landed_tool')}, [c.get('card') for c in m.get('cards', [])], flush=True)
        finally:
            subprocess.run([regression.RUN_DEV, 'stop'], env=env, capture_output=True)
    with open(os.path.join(a.out, 'latency.json'), 'w') as f:
        json.dump({'launches': launches, 'requests': rows}, f, indent=1)
    print('\n%-10s %-15s %s' % ('request', 'stage', 'min / median / max ms'))
    for key in a.requests.split(','):
        for s in STAGES:
            v = [r['metrics'][s] for r in rows if r['request'] == key and isinstance(r['metrics'].get(s), (int, float))]
            if v:
                print('%-10s %-15s %d / %d / %d  (n=%d)' % (key, s, min(v), statistics.median(v), max(v), len(v)))
        routes = sorted({str(r['metrics'].get('route')) for r in rows if r['request'] == key})
        print('%-10s %-15s %s' % (key, 'route', ','.join(routes)))
    for r in launches:
        print('launch', json.dumps(r))


def words_prepare(ed):
    import fixture
    fixture.prepare(ed, {})


if __name__ == '__main__':
    main()
