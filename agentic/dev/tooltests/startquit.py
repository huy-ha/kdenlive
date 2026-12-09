#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check (realuse, LONG): 30 starts of one profile, each ended at a random moment and in a random way.

    startquit.py --out DIR [--cycles 30] [--seed 11]

Moments: during start-up (before the window is up), right after the window is up, while footage arrives (with its scrub
copies), while an export runs, at rest. Ways: the app's own quit (as Cmd-Q), SIGTERM, SIGKILL. The profile (settings,
conversations, films, kept work) carries over from cycle to cycle, as on the filmmaker's Mac.
Each next start must come up within 60 s with the chat window only (no dialog), answer, and say nothing about
recovery / backups / files; no instance may crash (no fatal signal in its log, no crash report) except that a killed
one simply stops; no process of a killed instance may stay behind (ffmpeg, python helpers, the exporter).
Synthetic footage only.
"""
import argparse
import glob
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
REPORTS = os.path.expanduser('~/Library/Logs/DiagnosticReports')
FAILS = []
COMPUTER = re.compile(r'\b(recover\w*|backup|autosave|crash\w*|\.kdenlive|project file|lock)\b', re.I)


def check(ok, what, detail=''):
    print(('PASS ' if ok else 'FAIL ') + what + (('  -- ' + str(detail)[:700]) if detail and not ok else ''), flush=True)
    if not ok:
        FAILS.append(what)
    return ok


def call(sock, tool, args=None, actor='user', timeout=30):
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(timeout)
        s.connect(sock)
        s.sendall((json.dumps({'id': 1, 'cmd': 'call', 'args': {'tool': tool, 'args': args or {}, 'ctx': {'actor': actor, 'origin': 'test:startquit'}}}) + '\n').encode())
        buf = b''
        while not buf.endswith(b'\n'):
            d = s.recv(1 << 20)
            if not d:
                break
            buf += d
        s.close()
        return json.loads(buf) if buf else {'ok': False, 'error': 'no answer'}
    except OSError as e:
        return {'ok': False, 'error': repr(e)}


def media(d, n, seconds, rate, size='1920x1080'):
    os.makedirs(d, exist_ok=True)
    for i in range(n):
        p = os.path.join(d, 'SQ%s%02d.mov' % (os.path.basename(d), i))
        if not os.path.exists(p):
            subprocess.run(['/opt/homebrew/bin/ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=%s:rate=%s' % (size, rate),
                            '-f', 'lavfi', '-i', 'sine=frequency=%d:sample_rate=48000' % (220 + 40 * i), '-t', str(seconds), '-c:v', 'libx264',
                            '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', p], check=True)
    return d


def descendants(pid):
    out = subprocess.run(['ps', '-A', '-o', 'pid=,ppid=,command='], capture_output=True, text=True).stdout
    kids, rows = {}, []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2:
            rows.append((int(parts[0]), int(parts[1]), parts[2] if len(parts) > 2 else ''))
            kids.setdefault(int(parts[1]), []).append(int(parts[0]))
    found, todo = [], [pid]
    while todo:
        p = todo.pop()
        for k in kids.get(p, []):
            found.append(k)
            todo.append(k)
    return {r[0]: r[2] for r in rows if r[0] in found}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--cycles', type=int, default=30)
    ap.add_argument('--seed', type=int, default=11)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    rnd = random.Random(a.seed)
    env = {k: v for k, v in os.environ.items() if not k.startswith('KDL_') and k not in ('KDENLIVE_CHAT_STORE', 'CFFIXED_USER_HOME')}
    env['KDL_BUILD'] = os.environ.get('KDL_BUILD') or os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE))
    home = os.path.join(out, 'home')
    shutil.rmtree(home, ignore_errors=True)
    env.update({'KDL_INSTANCE': 'startquit', 'KDL_PROFILE_HOME': home, 'KDL_SCRUB_AUDIO_SINK': 'null',
                'KDL_CHAT_MODEL': os.environ.get('KDL_CHAT_MODEL', 'claude-sonnet-5-5'), 'KDL_EDITOR_MODEL': os.environ.get('KDL_EDITOR_MODEL', 'claude-opus-5-5')})
    run = '/tmp/kdl-%s-startquit' % os.path.basename(env['KDL_BUILD'].rstrip('/'))
    sock = run + '.sock'
    subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
    shutil.rmtree(run, ignore_errors=True)
    folders = [media(os.path.join(out, 'f%d' % i), 3, 12, ['24000/1001', '25', '30'][i % 3]) for i in range(a.cycles // 3 + 2)]
    nextf = 0
    reports0 = set(glob.glob(os.path.join(REPORTS, 'kdenlive-*.ips')))
    pids, timeline = [], []
    leftovers = []
    for c in range(a.cycles):
        moment = rnd.choice(['start', 'up', 'arrival', 'arrival', 'export', 'rest'])
        how = rnd.choice(['quit', 'quit', 'term', 'kill'])
        t0 = time.time()
        if moment == 'start':
            # launch by hand (run-dev waits for the socket) and end it during start-up
            p = subprocess.Popen([RUN_DEV, 'start'], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(rnd.uniform(0.8, 4.0))
            pid = int(open(os.path.join(run, 'pid')).read()) if os.path.exists(os.path.join(run, 'pid')) else None
            up = os.path.exists(sock)
        else:
            r = subprocess.run([RUN_DEV, 'start'], env=env, capture_output=True, text=True, timeout=150)
            up = r.returncode == 0
            pid = int(open(os.path.join(run, 'pid')).read()) if os.path.exists(os.path.join(run, 'pid')) else None
            if not check(up, 'cycle %d: the app comes up within 60 s' % c, (r.stdout + r.stderr)[-600:]):
                timeline.append((c, moment, how, 'did not come up'))
                subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
                continue
            # a clean start: the chat window only, no dialog, no recovery words
            cw = (call(sock, 'ui.chat_window').get('result') or {})
            on = [w.get('class') for w in cw.get('windows', []) if w.get('onScreen')]
            allw = (call(sock, 'ui.windows').get('result') or {}).get('windows', [])
            shown = [(w.get('class'), w.get('text')) for w in allw if w.get('visible') and w.get('class') not in ('ChatWindow', 'MainWindow', 'QMenu')]
            check(on == ['ChatWindow'] and not shown, 'cycle %d: the chat window only, no dialog' % c, (on, shown))
            msgs = (call(sock, 'chat.messages').get('result') or {}).get('messages', [])
            said = [m.get('text', '') for m in msgs[-6:] if m.get('kind') == 'agent' and COMPUTER.search(m.get('text', ''))]
            check(not said, 'cycle %d: no recovery / file words in the chat' % c, said)
            if moment in ('arrival', 'export') and nextf < len(folders):
                call(sock, 'chat.drop', {'paths': [folders[nextf]], 'newFilm': rnd.random() < 0.3})
                nextf += 1
                time.sleep(rnd.uniform(0.5, 6.0) if moment == 'arrival' else 12)
            if moment == 'export':
                clips = [x.get('id') for x in ((call(sock, 'library.list', {'limit': 50}).get('result') or {}).get('clips') or []) if x.get('type') != 'Timeline']
                if clips:
                    pl = call(sock, 'export.plan', {'what': 'clips', 'clipIds': clips[:1]}, actor='agent', timeout=60)
                    cid = (pl.get('result') or {}).get('cardId')
                    job = None
                    for _ in range(60):
                        for m in (call(sock, 'chat.messages').get('result') or {}).get('messages', []):
                            if m.get('id') == cid and (m.get('payload') or {}).get('jobId'):
                                job = m['payload']['jobId']
                        if job:
                            break
                        time.sleep(0.5)
                    if job:
                        call(sock, 'export.start', {'jobId': job})
                        time.sleep(rnd.uniform(0.5, 3))
            if moment == 'rest':
                time.sleep(rnd.uniform(1, 5))
        if pid:
            pids.append(pid)
            kids = descendants(pid)
            if how == 'quit' and up:
                call(sock, 'app.quit', {'force': False}, timeout=10)
            elif how == 'term' or (how == 'quit' and not up):
                os.kill(pid, signal.SIGTERM)
            else:
                os.kill(pid, signal.SIGKILL)
            for _ in range(80):
                if subprocess.run(['kill', '-0', str(pid)], capture_output=True).returncode != 0:
                    break
                time.sleep(0.25)
            still = subprocess.run(['kill', '-0', str(pid)], capture_output=True).returncode == 0
            if still:
                # a quit that waits on a question (an export running) is allowed to ask; it must not hang for good
                allw = (call(sock, 'ui.windows').get('result') or {}).get('windows', []) if how == 'quit' else []
                timeline.append((c, moment, how, 'still running after 20 s', [w.get('class') for w in allw if w.get('visible')]))
                os.kill(pid, signal.SIGKILL)
                time.sleep(1)
            # helpers of a killed instance end by themselves once their input closes (the model program, its bridge):
            # give them 30 s, as the filmmaker would not notice them before
            for _ in range(30):
                left = {k: v for k, v in kids.items() if subprocess.run(['kill', '-0', str(k)], capture_output=True).returncode == 0}
                if not left:
                    break
                time.sleep(1)
            if left:
                leftovers.append((c, moment, how, left))
                for k in left:
                    try:
                        os.kill(k, signal.SIGKILL)
                    except OSError:
                        pass
        subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
        timeline.append((c, moment, how, round(time.time() - t0, 1)))
        print('cycle %2d: %-8s %-5s %.1f s' % (c, moment, how, time.time() - t0), flush=True)
    # one last clean start: the profile after all that
    r = subprocess.run([RUN_DEV, 'start'], env=env, capture_output=True, text=True, timeout=150)
    if check(r.returncode == 0, 'after %d cycles the app still starts' % a.cycles, r.stderr[-400:]):
        check(call(sock, 'chat.view').get('ok'), 'and answers')
        films = (call(sock, 'films.list').get('result') or {}).get('films', [])
        bad = []
        for f in films:
            if f.get('id') and not f.get('open'):
                rr = call(sock, 'films.open', {'film': f['id']}, timeout=120)
                if not rr.get('ok'):
                    bad.append((f['id'], rr.get('error')))
        check(not bad, 'every film made during the cycles still opens', bad)
    subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
    hangs = [t for t in timeline if len(t) > 4 or (len(t) == 4 and t[3] == 'still running after 20 s')]
    check(not hangs, 'no quit hangs (an export may ask, in film words; it must not hang)', hangs)
    check(not leftovers, 'no process of an ended instance stays behind', leftovers)
    logs = sorted(glob.glob(os.path.join(run, 'app-*.log')))
    fatal = [os.path.basename(l) for l in logs if 'crash handler: fatal signal' in open(l, errors='replace').read()]
    check(not fatal, 'no fatal signal in any of the %d app logs' % len(logs), fatal)
    new = sorted(set(glob.glob(os.path.join(REPORTS, 'kdenlive-*.ips'))) - reports0)
    mine = [p for p in new if any(('"pid" : %d,' % pid) in open(p, errors='replace').read() for pid in pids)]
    check(not mine, 'no crash report from any cycle', mine)
    json.dump({'timeline': timeline, 'leftovers': [(a_, b, c_, list(d.values())) for a_, b, c_, d in leftovers]}, open(os.path.join(out, 'timeline.json'), 'w'), indent=1)
    for l in logs:
        shutil.copy(l, out)
    print('\n%s' % ('ALL PASS' if not FAILS else '%d failed' % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
