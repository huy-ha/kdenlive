#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check (realuse): the first start on a Mac, and a start on a profile left by stock Kdenlive.

    firstrun.py --out DIR

1. true first run: an empty home (no settings file, no app data). The app must come up with the chat window only: no
   dialog of any kind (no start-up check / "Welcome to Kdenlive", no frame size / rate / track questions, no MLT or
   FFmpeg path questions, no recovery), dark, and a first line that invites footage in film words.
2. a stock Kdenlive profile: kdenliverc with a last project to open, recent files, the welcome screen on, an
   autosave / stale file for that project, and a lock file left by a crash. Again no dialog and nothing about
   projects, recovery, backups or files in the chat.
Every visible top-level window is listed through ui.windows; the first chat lines through chat.messages.
"""
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
FAILS = []
FIND = ("(function(n,self){function f(o){if(o.objectName===n)return o;for(var i=0;i<(o.children||[]).length;i++){var r=f(o.children[i]);if(r)return r}"
        "return null}var it=f(self);if(!it)return null;return {w:it.width,h:it.height,v:it.visible}})('%s',this)")
COMPUTER = re.compile(r'\b(kdenlive|profile|tracks?|codec|mlt|ffmpeg|project|\.kdenlive|backup|autosave|recover\w*|frame rate|fps|'
                      r'resolution|wizard|file|folder|path)\b', re.I)


def check(ok, what, detail=''):
    print(('PASS ' if ok else 'FAIL ') + what + (('  -- ' + str(detail)[:700]) if detail and not ok else ''), flush=True)
    if not ok:
        FAILS.append(what)


def raw(sock, cmd, args, timeout=60):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    s.connect(sock)
    s.sendall((json.dumps({'id': 1, 'cmd': cmd, 'args': args}) + '\n').encode())
    buf = b''
    while not buf.endswith(b'\n'):
        d = s.recv(1 << 20)
        if not d:
            break
        buf += d
    s.close()
    return json.loads(buf)


def call(sock, tool, args=None):
    r = raw(sock, 'call', {'tool': tool, 'args': args or {}, 'ctx': {'actor': 'automation', 'origin': 'test:firstrun'}})
    return r.get('result') or {}, r


def visible_windows(sock):
    w, r = call(sock, 'ui.windows')
    wins = w.get('windows') or w.get('items') or []
    return [x for x in wins if x.get('visible')], wins


def start(env, run):
    subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
    shutil.rmtree(run, ignore_errors=True)
    r = subprocess.run([RUN_DEV, 'start'], env=env, capture_output=True, text=True, timeout=150)
    return r


def scenario(name, env, run, out):
    sock = run + '.sock'
    r = start(env, run)
    check(r.returncode == 0, '%s: the app comes up (socket within 60 s)' % name, r.stdout + r.stderr)
    if r.returncode != 0:
        return
    try:
        time.sleep(6)   # anything that pops up late (start-up checks, recovery questions) has had its chance
        cw = call(sock, 'ui.chat_window')[0]
        on = [w.get('class') for w in cw.get('windows', []) if w.get('onScreen')]
        check(on == ['ChatWindow'], '%s: the chat window is the only window on screen' % name, on)
        allw = (raw(sock, 'windows', {}).get('result') or {}).get('windows', [])
        json.dump(allw, open(os.path.join(out, name + '-windows.json'), 'w'), indent=1)
        # a dialog is listed with its own words (title, text, buttons), so a failure says what it was
        shown = [(w.get('class'), w.get('dialogTitle') or w.get('text'), w.get('dialogText'), w.get('dialogButtons'))
                 for w in allw if w.get('visible') and w.get('class') not in ('ChatWindow', 'MainWindow', 'QMenu')]
        check(not shown, '%s: no dialog of any kind (wizard, welcome, profile, recovery, lock, paths)' % name, shown)
        msgs = (call(sock, 'chat.messages')[0] or {}).get('messages', [])
        texts = [m.get('text', '') for m in msgs if m.get('text')]
        json.dump(msgs, open(os.path.join(out, name + '-messages.json'), 'w'), indent=1)
        bad = [t for t in texts if COMPUTER.search(t)]
        check(not bad, '%s: no Kdenlive-level or computer word in the chat' % name, bad)
        fr = call(sock, 'debug.qml', {'target': 'name:chatView', 'expr': FIND % 'firstRun'})[0].get('value')
        first = isinstance(fr, dict) and fr.get('v') and fr.get('w', 0) > 100
        check(bool(first) or any(re.search(r'footage|shots?|film', t, re.I) for t in texts),
              '%s: the window opens on an invitation to bring footage, in film words' % name, texts[:3])
        ap = call(sock, 'ui.appearance')[0]
        check('dark' in json.dumps(ap).lower(), '%s: dark by default' % name, ap)
        shot = os.path.join(out, name + '.png')
        call(sock, 'ui.screenshot', {'target': 'chat', 'path': shot})
    finally:
        subprocess.run([RUN_DEV, 'stop'], env=env, capture_output=True)
    log = os.path.join(run, 'app.log')
    if os.path.exists(log):
        shutil.copy(os.path.realpath(log), os.path.join(out, name + '-app.log'))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    base = {k: v for k, v in os.environ.items() if not k.startswith('KDL_') and k not in ('KDENLIVE_CHAT_STORE', 'CFFIXED_USER_HOME')}
    base['KDL_BUILD'] = os.environ.get('KDL_BUILD') or os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE))
    build = os.path.basename(base['KDL_BUILD'].rstrip('/'))

    # 1. an empty profile
    home = os.path.join(out, 'home-empty')
    shutil.rmtree(home, ignore_errors=True)
    os.makedirs(home)
    env = dict(base, KDL_INSTANCE='firstrun', KDL_PROFILE_HOME=home, KDL_CONFIG=os.path.join(home, 'Library', 'Preferences', 'kdenliverc'))
    scenario('empty', env, '/tmp/kdl-%s-firstrun' % build, out)
    check(os.path.exists(os.path.join(home, 'Library', 'Preferences', 'kdenliverc')), 'empty: the first run wrote its settings in its own home')

    # 2. a profile left by stock Kdenlive (older version, last project, recent files, autosave, crash lock)
    home = os.path.join(out, 'home-stock')
    shutil.rmtree(home, ignore_errors=True)
    proj = os.path.join(home, 'Movies', 'Holiday')
    os.makedirs(proj)
    old = os.path.join(proj, 'holiday.kdenlive')
    open(old, 'w').write('<?xml version="1.0" encoding="utf-8"?>\n<mlt LC_NUMERIC="C" producer="main_bin" version="7.22.0">'
                         '<profile width="1920" height="1080" frame_rate_num="25" frame_rate_den="1" progressive="1" sample_aspect_num="1" '
                         'sample_aspect_den="1" display_aspect_num="16" display_aspect_den="9" colorspace="709"/>'
                         '<playlist id="main_bin"><property name="kdenlive:docproperties.version">1.1</property></playlist>'
                         '<tractor id="t0"><track producer="main_bin"/></tractor></mlt>\n')
    open(old + '.lock', 'w').write('crashed')
    prefs = os.path.join(home, 'Library', 'Preferences')
    os.makedirs(prefs)
    open(os.path.join(prefs, 'kdenliverc'), 'w').write(
        '[version]\nversion=24.08.3\n\n[env]\nffmpegpath=/usr/local/bin/ffmpeg-missing\nrendererpath=/Applications/kdenlive.app/Contents/MacOS/melt\n\n'
        '[misc]\nopenlastproject=true\nshowWelcome=true\n\n[Recent Files]\nFile1[$e]=%s\nName1[$e]=holiday.kdenlive\n\n'
        '[FlowKeepSafe]\nrunning=true\n\n[unmanaged]\nshowWelcome=true\n' % old)
    stale = os.path.join(home, 'Library', 'Application Support', 'stalefiles', 'kdenlive')
    os.makedirs(stale)
    open(os.path.join(stale, 'holiday.kdenlive' + 'xyzABC'), 'w').write(open(old).read())
    for d in ('.backup',):
        os.makedirs(os.path.join(home, 'Library', 'Application Support', 'kdenlive', d), exist_ok=True)
    env = dict(base, KDL_INSTANCE='firstrun', KDL_PROFILE_HOME=home, KDL_CONFIG=os.path.join(prefs, 'kdenliverc'))
    scenario('stock', env, '/tmp/kdl-%s-firstrun' % build, out)

    print('\n%s' % ('ALL PASS' if not FAILS else '%d failed' % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
