#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check (realuse): a test instance never reads or writes the filmmaker's own stores.

    realstores.py --out DIR

Before 2026-12-08 test runs that were started without KDL_INSTANCE (or by scripts that set only some roots) wrote their
conversations, films, traces, project backups and export jobs into ~/Library/Application Support/kdenlive, and the real
app then opened a test film pointing at deleted scratch files. agentic/run-dev.sh now gives every test instance its own
home for its whole profile (CFFIXED_USER_HOME: ~/Library and ~/Movies as macOS resolves them).

This check snapshots the real stores, starts an instance the riskiest way (no KDL_INSTANCE, no roots given), drops
synthetic footage into the chat like a person, writes a chat line, keeps the film, quits; then:
  - the instance's process has an isolated home, and its conversation / film landed there;
  - nothing in the real stores changed. When the filmmaker's own app is running at the same time (it may write its own
    files), changed files are only failed when they mention this run (its folder or its footage names).
The same snapshot helpers are used by regression.py around a whole run (see guard_real_stores there).
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
HOME = os.path.expanduser('~')
REAL = [os.path.join(HOME, 'Library', 'Application Support', 'kdenlive'),
        os.path.join(HOME, 'Library', 'Preferences', 'kdenliverc'),
        os.path.join(HOME, 'Library', 'Preferences', 'kdenlive-layoutsrc'),
        os.path.join(HOME, 'Library', 'Caches', 'kdenlive'),
        os.path.join(HOME, 'Movies', 'kdenlive-films')]
FAILS = []


def check(ok, what, detail=''):
    print(('PASS ' if ok else 'FAIL ') + what + (('  -- ' + str(detail)[:600]) if detail and not ok else ''), flush=True)
    if not ok:
        FAILS.append(what)


def snapshot(paths=REAL):
    snap = {}
    for root in paths:
        if os.path.isfile(root):
            st = os.stat(root)
            snap[root] = (st.st_size, st.st_mtime_ns)
            continue
        for dp, dn, fn in os.walk(root):
            for f in fn:
                p = os.path.join(dp, f)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                snap[p] = (st.st_size, st.st_mtime_ns)
    return snap


def real_app_running():
    """A kdenlive process that is not a test instance (no automation socket in its environment)."""
    out = subprocess.run(['pgrep', '-f', 'kdenlive.app/Contents/MacOS/kdenlive$'], capture_output=True, text=True).stdout.split()
    for pid in out:
        env = subprocess.run(['ps', '-E', '-ww', '-o', 'command=', '-p', pid], capture_output=True, text=True).stdout
        if 'KDENLIVE_AUTOMATION_SOCKET=' not in env:
            return True
    return False


def diff(before, after, markers, strict):
    """Changed / new real-store files that this run is responsible for."""
    bad = []
    for p, v in after.items():
        if before.get(p) == v:
            continue
        if strict:
            bad.append(p)
            continue
        try:
            with open(p, 'rb') as f:
                b = f.read(8 << 20)
        except OSError:
            continue
        if any(m.encode() in b for m in markers):
            bad.append(p)
    return bad


def call(sock, tool, args=None, actor='user'):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(300)
    s.connect(sock)
    s.sendall((json.dumps({'id': 1, 'cmd': 'call', 'args': {'tool': tool, 'args': args or {},
                                                           'ctx': {'actor': actor, 'origin': 'test:realstores'}}}) + '\n').encode())
    buf = b''
    while not buf.endswith(b'\n'):
        d = s.recv(1 << 20)
        if not d:
            break
        buf += d
    s.close()
    return json.loads(buf)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    media = os.path.join(out, 'media')
    os.makedirs(media, exist_ok=True)
    names = ['RSTORE01.mov', 'RSTORE02.mov']
    for i, n in enumerate(names):
        p = os.path.join(media, n)
        if not os.path.exists(p):
            subprocess.run(['/opt/homebrew/bin/ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=24000/1001',
                            '-f', 'lavfi', '-i', 'sine=frequency=%d:sample_rate=48000' % (300 + 100 * i), '-t', '2',
                            '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', p], check=True)
    # the riskiest start: no instance name, no roots given, no chat store given
    env = {k: v for k, v in os.environ.items() if not k.startswith('KDL_') and k not in ('KDENLIVE_CHAT_STORE', 'CFFIXED_USER_HOME')}
    env['KDL_BUILD'] = os.environ.get('KDL_BUILD') or os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE))
    for k in ('KDL_CHAT_MODEL', 'KDL_EDITOR_MODEL'):
        if os.environ.get(k):
            env[k] = os.environ[k]
    run = '/tmp/kdl-%s' % os.path.basename(env['KDL_BUILD'].rstrip('/'))
    sock = run + '.sock'
    strict = not real_app_running()
    print('filmmaker\'s app running: %s (comparison %s)' % (not strict, 'strict' if strict else 'by content'), flush=True)
    before = snapshot()
    subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
    r = subprocess.run([RUN_DEV, 'start'], env=env, capture_output=True, text=True, timeout=150)
    try:
        check(r.returncode == 0, 'an instance started with no name and no roots comes up', r.stdout + r.stderr)
        pid = open(os.path.join(run, 'pid')).read().strip()
        penv = subprocess.run(['ps', '-E', '-ww', '-o', 'command=', '-p', pid], capture_output=True, text=True).stdout
        iso = [t.split('=', 1)[1] for t in penv.split() if t.startswith('CFFIXED_USER_HOME=')]
        check(bool(iso) and iso[0].startswith(run + '/'), 'the instance has a home of its own under its run folder', iso)
        res = call(sock, 'chat.drop', {'paths': [media]})
        check(res.get('ok'), 'footage dropped into the chat', res.get('error'))
        t0 = time.time()
        while time.time() - t0 < 90:
            v = call(sock, 'chat.view', {}).get('result') or {}
            msgs = (call(sock, 'chat.messages', {}).get('result') or {}).get('messages', [])
            ing = [m for m in msgs if m.get('card') == 'ingest']
            if ing and (ing[-1].get('payload') or {}).get('phase') == 'done' and not v.get('busy'):
                break
            time.sleep(1)
        call(sock, 'chat.post', {'kind': 'agent', 'text': 'realstores marker line'}, actor='agent')
        call(sock, 'project.save', {}, actor='user')
        time.sleep(2)
    finally:
        subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
    time.sleep(1)
    after = snapshot()
    markers = [run, out, 'RSTORE01', 'realstores marker line']
    bad = diff(before, after, markers, strict)
    check(not bad, 'nothing in the filmmaker\'s stores changed (Application Support/kdenlive, kdenliverc, Caches, ~/Movies/kdenlive-films)', bad[:10])
    iso_home = iso[0] if iso else ''
    if iso_home:
        hits = []
        for dp, dn, fn in os.walk(iso_home):
            for f in fn:
                try:
                    if b'RSTORE01' in open(os.path.join(dp, f), 'rb').read(8 << 20):
                        hits.append(os.path.join(dp, f))
                except OSError:
                    pass
        check(bool(hits), 'the conversation was kept in the instance\'s own home', iso_home)
    print('\n%s' % ('ALL PASS' if not FAILS else '%d failed' % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
