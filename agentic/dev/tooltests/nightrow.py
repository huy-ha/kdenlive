#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[nightrow] The set-up card's "Night scenes" row (as the camera saw them / brighter, as the eye adapts) across saving,
quitting and reopening the film, against a running developer instance:

    python3 agentic/dev/tooltests/nightrow.py --socket S --out DIR [--no-restart]

The row is built by the same setup_payload the app posts (make_fixtures.py), from a set-up that offered to lift two
night shots (one of them used twice in the cut) next to a day shot. Its on / off steps are run as the artist's
(setup.steps, actor user), the way the card's switch runs them. Then:
1. switching it on brightens every use of the night shots, and only those; setup.state's exposure by shot says "on"
   (the card's switch reads that, so it shows what the film is);
2. the film is saved, the application quits and starts again (run-dev.sh; --no-restart: the film is reopened in the same
   instance), the film is reopened: timeline ids are renumbered, the night shots are still bright and the row still
   reads "on";
3. switching it off and on and off again, with a save / reopen in between: every night use follows each time, the day
   shot never moves, and the row reads what the film is after each step.
Synthetic media only. Exit code 0 when every check passed.
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.normpath(os.path.join(HERE, '..', '..', '..', 'src', 'agent', 'qml', 'dev', 'fixtures', 'ingest-setup')))
from scenario import Editor, check, ffmpeg, FAILS  # noqa: E402
import make_fixtures as mf  # noqa: E402

ROOT = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
USER = {'actor': 'user', 'origin': 'qml:setup:nightrow'}
FROM, TO = -0.3, 0.6


def make_clip(path, src):
    if not os.path.exists(path):
        subprocess.run([ffmpeg(), '-y', '-v', 'error', '-f', 'lavfi', '-i', src, '-t', '3', '-c:v', 'libx264',
                        '-pix_fmt', 'yuv420p', path], check=True)
    return path


def live_value(row, state):
    """SetupCard.qml liveValue for a "lift:" row (kept in step with the QML)"""
    c = row['control']
    up = down = 0
    for s in c.get('shots') or []:
        x = (state.get('exposure') or {}).get(str(s['bin']))
        if x is None:
            continue
        if abs(x - s['to']) < 0.005:
            up += 1
        elif abs(x - s['from']) < 0.005:
            down += 1
    return c['onValue'] if up and not down else c['offValue'] if down and not up else ''


def uses(ed, seq):
    """{clipId: (bin, exposure)} of the video clips of the cut"""
    out = {}
    for c in ed.ok('sequence.get', {'sequence': seq})['clips']:
        if not c['track'].startswith('V'):
            continue
        g = ed.ok('grade.get', {'sequence': seq, 'clipId': c['id']})['grades'][0]
        out[c['id']] = (str(c.get('binId', c.get('bin'))), (g.get('grade') or {}).get('exposure'))
    return out


def restart():
    run = os.path.join(ROOT, 'agentic', 'run-dev.sh')
    subprocess.run([run, 'stop'], check=False, capture_output=True)
    r = subprocess.run([run, 'start'], capture_output=True, text=True)
    print('  ' + (r.stdout.strip().splitlines()[-1] if r.stdout.strip() else '(no output)'))
    time.sleep(4)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--socket', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--no-restart', action='store_true')
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)
    n1 = make_clip(os.path.join(a.out, 'night-1.mp4'), 'testsrc2=size=1280x720:rate=25,colorlevels=romax=0.2:gomax=0.2:bomax=0.25')
    n2 = make_clip(os.path.join(a.out, 'night-2.mp4'), 'smptehdbars=size=1280x720:rate=25,colorlevels=romax=0.2:gomax=0.2:bomax=0.25')
    day = make_clip(os.path.join(a.out, 'day.mp4'), 'testsrc2=size=1280x720:rate=25')
    doc = os.path.join(a.out, 'night-film.kdenlive')
    ed.ok('project.create', {'width': 1280, 'aspect': '16:9', 'fps': 25, 'path': doc, 'discard': True})
    r = ed.ok('library.import', {'paths': [n1, n2, day], 'folder': 'Night'})
    bins = {c['name']: str(c['bin']) for c in r['clips'] + r['existing']}
    b1, b2, bd = bins['night-1.mp4'], bins['night-2.mp4'], bins['day.mp4']
    seq = ed.ok('sequence.create', {'name': 'Night', 'folder': 'Night'})['uuid']
    # night-1, day, night-1 again, night-2: three night uses
    ids = ed.ok('sequence.append', {'sequence': seq, 'items': [{'binId': b, 'in': 0, 'out': 49} for b in (b1, bd, b1, b2)]})['clipIds']
    for i, b in zip(ids, (b1, bd, b1, b2)):
        ed.ok('grade.set', {'sequence': seq, 'clipId': i, 'grade': {'exposure': 0.2 if b == bd else FROM}})
    applied = {'lens': [], 'look': [], 'levels': [], 'cuts': [], 'offers': [
        {'document': 'd1', 'kind': 'lift', 'sequence': seq, 'clip': 'S1', 'clipIds': [ids[0], ids[2]], 'bin': b1, 'from': FROM, 'to': TO},
        {'document': 'd1', 'kind': 'lift', 'sequence': seq, 'clip': 'S2', 'clipIds': [ids[3]], 'bin': b2, 'from': FROM, 'to': TO}]}
    p = mf.setup_payload({'documents': []}, {'clips': []}, docs=[], applied=applied)
    row = [r for g in p['groups'] if g['id'] == 'offers' for r in g['rows']][0]
    check(row['control'].get('shots') and all('binUses' in s['args'] for s in row['control']['on']['args']['steps']),
          'the row\'s steps name the shots by bin clip, and the row carries the shots to read the film by')
    night = {b1, b2}

    def follows(want, what):
        u = uses(ed, seq)
        n = [e for (b, e) in u.values() if b in night]
        d = [e for (b, e) in u.values() if b == bd]
        check(len(n) == 3 and all(e is not None and abs(e - want) < 1e-3 for e in n) and d == [0.2],
              '%s: every night use at %+.1f, the day shot untouched  (%s)' % (what, want, sorted(u.items())))
        st = ed.ok('setup.state', {})
        lv = live_value(row, st)
        expect = row['control']['onValue'] if want == TO else row['control']['offValue']
        check(lv == expect, '%s: the row reads "%s"  (%r, exposure %s)' % (what, expect, lv, st.get('exposure')))
        return u

    def switch(on):
        k = row['control']['on' if on else 'off']
        ed.ok(k['tool'], k['args'], ctx=USER)

    def reopen(what, quit_app):
        before = set(uses(ed, seq))
        ed.ok('project.save', {'path': doc})
        if quit_app:
            restart()
        ed.ok('project.open', {'path': doc, 'discard': True})
        time.sleep(1)
        after = set(uses(ed, seq))
        print('  %s: clip ids %s -> %s' % (what, sorted(before), sorted(after)))

    print('1. on')
    follows(FROM, 'as set up')
    switch(True)
    follows(TO, 'switched on')
    print('2. save, quit, reopen')
    reopen('quit and reopen', not a.no_restart)
    follows(TO, 'after reopening')
    print('3. back and forth')
    switch(False)
    follows(FROM, 'off after reopening')
    switch(True)
    follows(TO, 'on again')
    reopen('reopen', False)
    follows(TO, 'reopened again')
    switch(False)
    follows(FROM, 'off again')
    reopen('reopen', False)
    follows(FROM, 'off, reopened')
    print('%d failed' % len(FAILS))
    sys.exit(1 if FAILS else 0)


if __name__ == '__main__':
    main()
