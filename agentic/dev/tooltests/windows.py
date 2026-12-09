#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check (realuse): window behaviours while work runs.

    windows.py --out DIR

With footage arriving (synthetic): the window made very small, very large, full screen, minimised, hidden and shown
again, light and dark switched back and forth; after each the app answers, the QML reports no errors, and the window is
still the chat alone. Then a second launch of the same app on the same profile while the first runs: the first stays
up and keeps its conversation; the second must not take the profile's stores over (it ends, or runs without breaking
the first one's files).
"""
import argparse
import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
FAILS = []


def check(ok, what, detail=''):
    print(('PASS ' if ok else 'FAIL ') + what + (('  -- ' + str(detail)[:600]) if detail and not ok else ''), flush=True)
    if not ok:
        FAILS.append(what)


def call(sock, tool, args=None, actor='user', timeout=60):
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(timeout)
        s.connect(sock)
        s.sendall((json.dumps({'id': 1, 'cmd': 'call', 'args': {'tool': tool, 'args': args or {}, 'ctx': {'actor': actor, 'origin': 'test:windows'}}}) + '\n').encode())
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith('KDL_') and k not in ('KDENLIVE_CHAT_STORE', 'CFFIXED_USER_HOME')}
    env['KDL_BUILD'] = os.environ.get('KDL_BUILD') or os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE))
    home = os.path.join(out, 'home')
    shutil.rmtree(home, ignore_errors=True)
    env.update({'KDL_INSTANCE': 'windows', 'KDL_PROFILE_HOME': home, 'KDL_SCRUB_AUDIO_SINK': 'null',
                'KDL_CHAT_MODEL': os.environ.get('KDL_CHAT_MODEL', 'claude-sonnet-5-5'), 'KDL_EDITOR_MODEL': os.environ.get('KDL_EDITOR_MODEL', 'claude-opus-5-5')})
    build = os.path.basename(env['KDL_BUILD'].rstrip('/'))
    run = '/tmp/kdl-%s-windows' % build
    sock = run + '.sock'
    media = os.path.join(out, 'media')
    os.makedirs(media, exist_ok=True)
    for i in range(4):
        p = os.path.join(media, 'WIN%02d.mov' % i)
        if not os.path.exists(p):
            subprocess.run(['/opt/homebrew/bin/ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1920x1080:rate=25', '-f', 'lavfi',
                            '-i', 'sine=frequency=500:sample_rate=48000', '-t', '15', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                            '-c:a', 'aac', '-shortest', p], check=True)
    subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
    shutil.rmtree(run, ignore_errors=True)
    r = subprocess.run([RUN_DEV, 'start'], env=env, capture_output=True, text=True, timeout=150)
    check(r.returncode == 0, 'the app comes up', r.stdout + r.stderr)
    pid = int(open(os.path.join(run, 'pid')).read())
    try:
        call(sock, 'chat.drop', {'paths': [media]})
        steps = [('size', [480, 360]), ('size', [320, 240]), ('size', [3200, 1900]), ('state', 'fullscreen'), ('state', 'normal'),
                 ('state', 'minimized'), ('state', 'normal'), ('state', 'hidden'), ('state', 'normal'), ('appearance', 'light'),
                 ('size', [900, 600]), ('appearance', 'dark'), ('appearance', 'light'), ('appearance', 'dark'), ('size', [1512, 945])]
        for i, (kind, v) in enumerate(steps):
            if kind == 'appearance':
                res = call(sock, 'ui.appearance', {'variant': v})
            else:
                res = call(sock, 'ui.chat_window', {kind: v})
            time.sleep(1.2)
            alive = subprocess.run(['kill', '-0', str(pid)]).returncode == 0
            ping = call(sock, 'chat.view')
            check(alive and ping.get('ok'), 'step %d (%s %s): the app is up and answers' % (i, kind, v), (res.get('error'), ping.get('error')))
            call(sock, 'ui.screenshot', {'target': 'class:ChatWindow', 'path': os.path.join(out, 'step%02d.png' % i)})
        cw = call(sock, 'ui.chat_window').get('result') or {}
        on = [w.get('class') for w in cw.get('windows', []) if w.get('onScreen')]
        check(on == ['ChatWindow'], 'after all that the chat window is on screen, alone', on)
        ap_ = call(sock, 'ui.appearance').get('result') or {}
        check('dark' in json.dumps(ap_), 'dark again after the switches', ap_)
        log = open(os.path.realpath(os.path.join(run, 'app.log')), errors='replace').read()
        qmlerr = [l for l in log.splitlines() if ('.qml:' in l and ('TypeError' in l or 'ReferenceError' in l or 'Error:' in l))]
        check(not qmlerr, 'no QML errors through resizes, full screen and appearance switches', qmlerr[:5])
        # a second launch of the same app on the same profile while the first runs
        msgs_before = len((call(sock, 'chat.messages').get('result') or {}).get('messages', []))
        app = os.path.join(env['KDL_BUILD'], 'bin', 'kdenlive.app', 'Contents', 'MacOS', 'kdenlive')
        cfg = os.path.expanduser('~/Library/Preferences/kdenlive-fork-windowsrc')
        e2 = dict(env, CFFIXED_USER_HOME=home, KDL_EXPORT_JOBS=os.path.join(run, 'roots', 'exportjobs'), LANG='en_US.UTF-8')
        e2.pop('KDENLIVE_AUTOMATION_SOCKET', None)
        log2 = open(os.path.join(out, 'second.log'), 'w')
        p2 = subprocess.Popen([app, '--no-welcome', '--config', cfg], env=e2, stdout=log2, stderr=subprocess.STDOUT, cwd='/')
        hide = subprocess.Popen(['/bin/sh', '-c', 'for i in $(seq 1 40); do osascript -e "tell application \\"System Events\\" to set visible of (first process whose unix id is %d) to false" >/dev/null 2>&1; sleep 0.5; done' % p2.pid])
        time.sleep(20)
        second_alive = p2.poll() is None
        first_alive = subprocess.run(['kill', '-0', str(pid)]).returncode == 0
        check(first_alive and call(sock, 'chat.view').get('ok'), 'a second launch on the same profile: the first stays up and answers')
        msgs_after = len((call(sock, 'chat.messages').get('result') or {}).get('messages', []))
        check(msgs_after >= msgs_before, 'the first keeps its conversation', (msgs_before, msgs_after))
        check(not second_alive, 'the second launch does not run beside the first on the same profile (it hands over and ends)',
              'second still running after 20 s')
        if p2.poll() is None:
            p2.terminate()
            try:
                p2.wait(15)
            except subprocess.TimeoutExpired:
                p2.kill()
        hide.kill()
    finally:
        subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
    print('\n%s' % ('ALL PASS' if not FAILS else '%d failed' % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
