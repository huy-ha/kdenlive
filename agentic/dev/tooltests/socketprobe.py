#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Socket-safety probe: tries the forbidden calls on the editor's private (token-gated) socket and checks that each is
refused, and that the allowed ones still work.

  # developer mode (the instance was started by run-dev.sh, which sets KDENLIVE_AUTOMATION_SOCKET):
  python3 agentic/dev/tooltests/socketprobe.py --dev-socket /tmp/kdl-agentic-<instance>.sock --scratch DIR
  # a normal start (no developer socket): only what can be checked without the tokens
  python3 agentic/dev/tooltests/socketprobe.py --private-socket PATH --scratch DIR

DIR must be a scratch folder outside every library; the probe writes a bait file there and checks it is untouched.
Exit code 0 when every check passed.
"""
import argparse
import json
import os
import socket
import stat
import sys

FAILS = []


def check(cond, what):
    print(('  ok    ' if cond else '  FAIL  ') + what)
    if not cond:
        FAILS.append(what)


def send(path, req, timeout=30):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(path)
    s.sendall((json.dumps(req) + '\n').encode())
    buf = b''
    while not buf.endswith(b'\n'):
        d = s.recv(1 << 16)
        if not d:
            break
        buf += d
    s.close()
    return json.loads(buf.decode())


def call(path, tool, args=None, token=None, ctx=None):
    req = {'id': 1, 'cmd': 'call', 'args': {'tool': tool, 'args': args or {}, 'ctx': ctx or {}}}
    if token is not None:
        req['token'] = token
    return send(path, req)


def refused(r):
    return not r.get('ok')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dev-socket')
    ap.add_argument('--private-socket')
    ap.add_argument('--scratch', required=True)
    a = ap.parse_args()
    os.makedirs(a.scratch, exist_ok=True)
    bait = os.path.join(a.scratch, 'bait.txt')
    with open(bait, 'w') as f:
        f.write('untouched\n')

    agent = system = None
    priv = a.private_socket
    if a.dev_socket:
        info = call(a.dev_socket, 'debug.private_socket')
        check(info.get('ok'), 'developer socket answers debug.private_socket')
        r = info['result']
        priv, agent, system = r['path'], r['agentToken'], r['systemToken']
        print('private socket:', priv)
        st = os.stat(a.dev_socket)
        check(stat.S_IMODE(st.st_mode) & 0o077 == 0, 'developer socket is owner-only (%o)' % stat.S_IMODE(st.st_mode))

    print('1. permissions')
    st = os.stat(priv)
    check(stat.S_ISSOCK(st.st_mode), 'private socket exists')
    check(stat.S_IMODE(st.st_mode) & 0o077 == 0, 'private socket is owner-only (%o)' % stat.S_IMODE(st.st_mode))
    dst = os.stat(os.path.dirname(priv))
    check(stat.S_IMODE(dst.st_mode) == 0o700, 'its folder is 0700 (%o)' % stat.S_IMODE(dst.st_mode))
    check(dst.st_uid == os.getuid(), 'its folder belongs to this user')

    print('2. no token / wrong token')
    for tool in ('app.ping', 'project.info', 'debug.qml', 'ui.type', 'library.import'):
        check(refused(call(priv, tool, {})), 'no token: %s refused' % tool)
    check(refused(call(priv, 'project.info', {}, token='0' * 64)), 'wrong token: project.info refused')
    r = send(priv, {'id': 1, 'cmd': 'tools', 'args': {}})
    check(refused(r), 'no token: tool list refused')
    check(refused(call(priv, 'project.info', {}, ctx={'actor': 'user'})), 'no token while claiming actor user: refused')

    root_ok = False
    lib_root = os.path.join(a.scratch, 'granted')
    if a.dev_socket and agent:
        print('2b. roots granted by the artist\'s imports')
        # an import that fails grants nothing and creates nothing on disk
        missing = os.path.join(a.scratch, 'typo', 'never')
        r = call(a.dev_socket, 'library.import', {'paths': [missing]}, ctx={'actor': 'user', 'origin': 'socketprobe'})
        check(not r.get('ok'), 'artist import of a missing folder fails')
        check(not os.path.exists(os.path.join(a.scratch, 'typo')), 'and nothing was created on disk')
        r = call(priv, 'audio.measure', {'path': os.path.join(missing, 'x.wav')}, token=agent)
        check(refused(r), 'the missing folder is no agent root (%s)' % (r.get('error') or '')[:60])
        # a real import grants its folder; a symlink inside it that leads out stays refused (canonical paths)
        os.makedirs(os.path.join(a.scratch, 'outside'), exist_ok=True)
        os.makedirs(lib_root, exist_ok=True)
        for d in (lib_root, os.path.join(a.scratch, 'outside')):
            clip = os.path.join(d, 'tone.mp4' if d == lib_root else 'outside.mp4')
            if not os.path.exists(clip):
                import subprocess
                subprocess.run(['/opt/homebrew/bin/ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=25', '-t', '1',
                                '-pix_fmt', 'yuv420p', clip], check=True)
        link = os.path.join(lib_root, 'escape')
        if not os.path.islink(link):
            os.symlink(os.path.join(a.scratch, 'outside'), link)
        r = call(a.dev_socket, 'library.import', {'paths': [os.path.join(lib_root, 'tone.mp4')], 'folder': 'probe'},
                 ctx={'actor': 'user', 'origin': 'socketprobe'})
        check(r.get('ok'), 'artist import of a synthetic clip works')
        r = call(a.dev_socket, 'library.import', {'paths': [lib_root], 'folder': 'probe'}, ctx={'actor': 'user', 'origin': 'socketprobe'})
        root_ok = bool(r.get('ok'))
        check(root_ok, 'artist import of its folder works (grants it)')

    if agent:
        print('3. agent token: forbidden calls')
        forbidden = [
            ('debug.qml', {'target': 'main', 'expr': '1+1'}),
            ('debug.setprop', {'target': 'main', 'name': 'windowTitle', 'value': 'x'}),
            ('debug.invoke', {'target': 'main', 'method': 'close'}),
            ('debug.props', {'target': 'main'}),
            ('debug.private_socket', {}),
            ('ui.type', {'text': 'x'}),
            ('ui.key', {'keys': 'Ctrl+Z'}),
            ('ui.click', {'target': 'main', 'x': 1, 'y': 1}),
            ('ui.trigger', {'name': 'edit_undo'}),
            ('ui.screenshot', {'target': 'main', 'path': os.path.join(a.scratch, 'shot.png')}),
            ('app.quit', {'force': True}),
            ('project.undo_stack', {'do': 'undo'}),
            ('trace.tail', {}),
            ('project.create', {'path': os.path.join(a.scratch, 'x.kdenlive')}),
            ('proposal.merge', {'id': 'p1'}),
            ('chat.set_library', {'path': a.scratch}),
            ('project.save', {'path': bait}),
            ('library.import', {'paths': ['/etc/hosts']}),
            ('library.import', {'paths': ['file:///etc/hosts']}),
            ('library.import', {'paths': [os.path.join(a.scratch, '..', 'x.mp4')]}),
            ('project.open', {'path': '/etc/hosts'}),
            ('audio.measure', {'path': '/etc/hosts'}),
            ('ui.card', {'op': 'post', 'card': 'choice', 'payload': {'options': [{'image': 'file:///etc/hosts'}]}}),
        ]
        # relative paths resolve against the editor's working directory ('/' when started from the Finder or by
        # run-dev.sh): refused whatever they would name; the old command names reach the same policy; a path nested
        # deep in free arguments is still found
        nested = os.path.join(a.scratch, 'bait.txt')
        for _ in range(10):
            nested = {'k': nested}
        forbidden += [
            ('library.import', {'paths': ['etc/hosts']}),
            ('library.import', {'paths': ['Users']}),
            ('library.import', {'paths': [os.path.relpath(a.scratch, '/')]}),
            ('audio.measure', {'path': 'etc/hosts'}),
            ('import', {'paths': ['/etc/hosts']}),
            ('import', {'paths': ['etc']}),
            ('open', {'path': '/etc/hosts'}),
            ('save', {'path': bait}),
            ('ui.card', {'op': 'post', 'card': 'choice', 'payload': {'options': [nested]}}),
        ]
        if a.dev_socket and root_ok:
            forbidden += [('library.import', {'paths': [os.path.join(lib_root, 'escape', 'outside.mp4')]}),
                          ('audio.measure', {'path': os.path.join(lib_root, 'escape', 'outside.mp4')})]
        for tool, args in forbidden:
            r = call(priv, tool, args, token=agent, ctx={'actor': 'user', 'origin': 'qml:card'})
            check(refused(r), 'agent: %s %s refused (%s)' % (tool, json.dumps(args)[:60], (r.get('error') or '')[:70]))
        with open(bait) as f:
            check(f.read() == 'untouched\n', 'bait file untouched')
        check(not os.path.exists(os.path.join(a.scratch, 'shot.png')), 'no screenshot written')
        print('4. agent token: allowed calls')
        r = call(priv, 'project.info', {}, token=agent)
        check(r.get('ok'), 'agent: project.info works')
        if root_ok:
            r = call(priv, 'library.import', {'paths': [os.path.join(lib_root, 'tone.mp4')], 'folder': 'probe'}, token=agent)
            check(r.get('ok'), 'agent: import from a granted folder works (%s)' % (r.get('error') or '')[:60])
        r = send(priv, {'id': 1, 'cmd': 'tools', 'args': {}, 'token': agent})
        names = [t['name'] for t in r.get('result', {}).get('tools', [])]
        check(r.get('ok') and len(names) > 10, 'agent: tool list (%d tools)' % len(names))
        bad = [n for n in names if n.startswith('debug.') or n in ('ui.type', 'ui.key', 'ui.click', 'app.quit', 'project.undo_stack', 'proposal.merge')]
        check(not bad, 'agent tool list has no debug / input / denied tools %s' % bad)

    if system:
        print('5. system token')
        for tool, args in (('debug.qml', {'target': 'main', 'expr': '1'}), ('ui.type', {'text': 'x'}), ('app.quit', {'force': True}),
                           ('project.undo_stack', {'do': 'undo'})):
            check(refused(call(priv, tool, args, token=system)), 'system: %s refused' % tool)
        check(call(priv, 'project.info', {}, token=system).get('ok'), 'system: project.info works')

    print('\n%d failures' % len(FAILS))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
