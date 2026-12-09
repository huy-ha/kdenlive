#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check (realuse): open / close / switch films 50 times with every periodic job on, at short intervals.

    filmcycle.py --out DIR [--rounds 50]

The filmmaker's first start crashed in FootageChecks::tick, a timer that read a half-opened film from the nested event
processing of ProjectManager::doOpenFile. Every timer and queued job of src/agent that reads the film now goes through
ProjectManager::filmReadable() (false while a film is made, opened, closed or switched, with no film, at quit). This
check stresses that: keep-safe every 200 ms, footage checks on, three films made by dropping footage ("New film"), then
50 rounds of switching films (films.open, as the sidebar does), each round also reading the film while it switches, now
and then dropping more footage or starting a new film mid-switch. The app must stay up (no fatal signal in its log, no
new crash report) and answer at the end; then it quits cleanly.
"""
import argparse
import glob
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
FAILS = []
REPORTS = os.path.expanduser('~/Library/Logs/DiagnosticReports')


def check(ok, what, detail=''):
    print(('PASS ' if ok else 'FAIL ') + what + (('  -- ' + str(detail)[:700]) if detail and not ok else ''), flush=True)
    if not ok:
        FAILS.append(what)


def call(sock, tool, args=None, actor='user', timeout=120):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    s.connect(sock)
    s.sendall((json.dumps({'id': 1, 'cmd': 'call', 'args': {'tool': tool, 'args': args or {}, 'ctx': {'actor': actor, 'origin': 'test:filmcycle'}}}) + '\n').encode())
    buf = b''
    while not buf.endswith(b'\n'):
        d = s.recv(1 << 20)
        if not d:
            break
        buf += d
    s.close()
    return json.loads(buf) if buf else {'ok': False, 'error': 'no answer'}


def media(d, names, src):
    os.makedirs(d, exist_ok=True)
    for i, n in enumerate(names):
        p = os.path.join(d, n)
        if not os.path.exists(p):
            subprocess.run(['/opt/homebrew/bin/ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', src, '-f', 'lavfi', '-i',
                            'sine=frequency=%d:sample_rate=48000' % (300 + 50 * i), '-t', '2', '-c:v', 'libx264', '-preset', 'ultrafast',
                            '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', p], check=True)
    return d


def idle(sock, limit=90):
    t0 = time.time()
    while time.time() - t0 < limit:
        r = call(sock, 'chat.view')
        msgs = (call(sock, 'chat.messages').get('result') or {}).get('messages', [])
        ing = [m for m in msgs if m.get('card') == 'ingest']
        if r.get('ok') and not (r.get('result') or {}).get('busy') and (not ing or (ing[-1].get('payload') or {}).get('phase') in ('done', 'stopped', 'failed')):
            return True
        time.sleep(1)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--rounds', type=int, default=50)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    rnd = random.Random(7)
    env = {k: v for k, v in os.environ.items() if not k.startswith('KDL_') and k not in ('KDENLIVE_CHAT_STORE', 'CFFIXED_USER_HOME')}
    env['KDL_BUILD'] = os.environ.get('KDL_BUILD') or os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE))
    env.update({'KDL_INSTANCE': 'filmcycle', 'KDL_KEEP_INTERVAL_MS': '200', 'KDL_KEEP_IDLE_MS': '100', 'KDL_KEEP_QUICK_MS': '100',
                'KDL_CHECKS_AUTO': '1', 'KDL_PROFILE_HOME': os.path.join(out, 'home'), 'KDL_SCRUB_AUDIO_SINK': 'null'})
    for k in ('KDL_CHAT_MODEL', 'KDL_EDITOR_MODEL'):
        if os.environ.get(k):
            env[k] = os.environ[k]
    shutil.rmtree(os.path.join(out, 'home'), ignore_errors=True)
    run = '/tmp/kdl-%s-filmcycle' % os.path.basename(env['KDL_BUILD'].rstrip('/'))
    sock = run + '.sock'
    folders = [media(os.path.join(out, 'm%d' % i), ['FC%d%02d.mov' % (i, j) for j in range(2)],
                     ['testsrc2=size=1280x720:rate=24000/1001', 'smptehdbars=size=1920x1080:rate=25', 'testsrc=size=1280x720:rate=30'][i % 3])
               for i in range(5)]
    reports0 = set(glob.glob(os.path.join(REPORTS, 'kdenlive-*.ips')))
    subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
    shutil.rmtree(run, ignore_errors=True)   # an earlier run's conversations and films
    r = subprocess.run([RUN_DEV, 'start'], env=env, capture_output=True, text=True, timeout=150)
    check(r.returncode == 0, 'the app comes up', r.stdout + r.stderr)
    pid = int(open(os.path.join(run, 'pid')).read())
    errors = []
    try:
        for i in range(3):
            res = call(sock, 'chat.drop', {'paths': [folders[i]], 'newFilm': i > 0})
            check(res.get('ok'), 'film %d: footage dropped' % (i + 1), res.get('error'))
            check(idle(sock), 'film %d: footage arrives and the chat settles' % (i + 1))
        films = [f['id'] for f in (call(sock, 'films.list').get('result') or {}).get('films', []) if f.get('id')]
        check(len(films) == 3, 'three films, one per "New film" drop', films)
        # a reader hammering the film while it switches (the artist's window, cards and the sidebar all read it)
        stop = threading.Event()

        def reader():
            tools = ['project.info', 'chat.view', 'films.list', 'library.list', 'sequence.list', 'setup.state']
            while not stop.is_set():
                try:
                    call(sock, rnd.choice(tools), {}, actor='automation', timeout=60)
                except Exception as e:   # noqa: BLE001 the app is gone or busy: counted below by the liveness check
                    errors.append(repr(e))
                time.sleep(0.02)
        th = threading.Thread(target=reader, daemon=True)
        th.start()
        t0 = time.time()
        extra = 3
        for n in range(a.rounds):
            target = rnd.choice(films)
            res = call(sock, 'films.open', {'film': target})
            if not res.get('ok'):
                errors.append('round %d: films.open %s: %s' % (n, target, res.get('error')))
            if n % 10 == 5 and extra < len(folders):
                call(sock, 'chat.drop', {'paths': [folders[extra]], 'newFilm': n % 20 == 5})   # footage arriving mid-switching
                extra += 1
            time.sleep(rnd.choice([0, 0.05, 0.2, 0.5]))
            if subprocess.run(['kill', '-0', str(pid)]).returncode != 0:
                break
        stop.set()
        th.join(10)
        alive = subprocess.run(['kill', '-0', str(pid)]).returncode == 0
        check(alive, '%d film switches with every periodic job on: the app stays up (%.0f s)' % (a.rounds, time.time() - t0))
        if alive:
            check(idle(sock, 180), 'the app answers and settles afterwards')
            fails = [e for e in errors if 'films.open' in e and 'not on this Mac' not in e]
            # every film still knows its own open scene (a switch that overtook another wrote one film's scene into
            # the other, and that film could not be opened any more)
            stranded = []
            for f in (call(sock, 'films.list').get('result') or {}).get('films', []):
                if f.get('id'):
                    r2 = call(sock, 'films.open', {'film': f['id']})
                    if not r2.get('ok'):
                        stranded.append((f['id'], r2.get('error')))
            check(not stranded, 'every film opens after the switching', stranded)
            check(len(fails) <= a.rounds // 10, 'film switches succeed (a switch refused while footage arrives is fine)', fails[:5])
    finally:
        q = subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True, text=True)
    log = os.path.realpath(os.path.join(run, 'app.log'))
    text = open(log, errors='replace').read() if os.path.exists(log) else ''
    shutil.copy(log, os.path.join(out, 'app.log')) if os.path.exists(log) else None
    check('crash handler: fatal signal' not in text, 'no fatal signal in the app log (switching, arrival, quit)',
          text[text.find('crash handler'):][:1500] if 'crash handler' in text else '')
    new = sorted(set(glob.glob(os.path.join(REPORTS, 'kdenlive-*.ips'))) - reports0)
    mine = [p for p in new if ('"pid" : %d' % pid) in open(p, errors='replace').read() or ('"pid":%d' % pid) in open(p, errors='replace').read()]
    check(not mine, 'no crash report from this instance', mine)
    print('\n%s' % ('ALL PASS' if not FAILS else '%d failed' % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
