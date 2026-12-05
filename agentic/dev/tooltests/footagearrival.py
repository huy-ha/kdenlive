#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Footage arriving, set-up and "Took care of" against a running instance (synthetic media only).

    footagearrival.py --socket S --out DIR

Checks the confirmed defects of this area (IL-1 .. IL-10 of the card testers) on the product's own arrival path:
  - a damaged file is retried, then set aside as ONE damaged shot (no tile, not counted, no paths on the card),
    and "1 thing needs you" points at the arrival card; Leave it out takes it away for good   (IL-8, IL-10)
  - the set-up card's sentence and lines claim only what the film really has (setup.state)   (IL-5, IL-6)
  - a line's Undo is a compensating operation, and the line follows the film (undo and redo)  (IL-7)
  - a second drop keeps the artist's undo history and adds no second "everything in order"   (IL-3, IL-4)
  - frame and rate overrides from the set-up rows are accepted                               (IL-1)
  - Stop answers at once and, late in a long arrival, ends as "stopped"                       (IL-9)
  - rule 3: nothing the arrival or its set-up did is on the artist's undo stack (Command-Z after footage arrives
    undoes the artist's own last step)
  - no computer placeholder ("Undated") in the arrival sentence; the sentence follows a retitled shoot
  - rule 2: no faces tag or face measure reaches a tool's caller
  - IL-5: a shot whose file declares the widescreen-lens pixel shape gets a lens line that the film confirms
"""
import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time

FFMPEG = os.environ.get('FFMPEG', '/opt/homebrew/bin/ffmpeg')


class Ed:
    def __init__(self, path):
        self.path = path

    def raw(self, cmd, args):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(600)
        s.connect(self.path)
        s.sendall((json.dumps({'id': 1, 'cmd': cmd, 'args': args}) + '\n').encode())
        buf = b''
        while not buf.endswith(b'\n'):
            d = s.recv(1 << 20)
            if not d:
                break
            buf += d
        s.close()
        return json.loads(buf)

    def call(self, tool, args=None, actor='user'):
        r = self.raw('call', {'tool': tool, 'args': args or {}, 'ctx': {'actor': actor, 'origin': 'test:footagearrival'}})
        if not r.get('ok'):
            raise RuntimeError('%s: %s' % (tool, r.get('error')))
        return r.get('result') or {}


RESULTS = []


def check(cond, what, detail=''):
    RESULTS.append((bool(cond), what, detail))
    print(('PASS ' if cond else 'FAIL ') + what + ((' -- %s' % (detail,)) if detail != '' else ''), flush=True)


def make_media(d, names, size='1920x1080', seconds=3):
    os.makedirs(d, exist_ok=True)
    for i, n in enumerate(names):
        p = os.path.join(d, n)
        if not os.path.exists(p):
            subprocess.run([FFMPEG, '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=%s:rate=24000/1001' % size,
                            '-f', 'lavfi', '-i', 'sine=frequency=%d:sample_rate=48000' % (300 + 100 * i), '-t', str(seconds),
                            '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', p], check=True)


def cards(ed, kind):
    return [m for m in ed.call('chat.messages', {}).get('messages', []) if m.get('card') == kind]


def wait_arrival(ed, before, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        ing = cards(ed, 'ingest')
        if len(ing) > before and ing[-1].get('payload', {}).get('phase') in ('done', 'failed', 'cancelled') \
                and not ed.call('chat.view', {}).get('busy'):
            time.sleep(1.0)
            return ing[-1]
        time.sleep(0.5)
    return None


def strings(o):
    if isinstance(o, dict):
        for v in o.values():
            yield from strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from strings(v)
    elif isinstance(o, str):
        yield o


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--socket', required=True)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Ed(a.socket)
    lib = os.path.join(a.out, 'film')
    first = os.path.join(a.out, 'media', 'first')
    make_media(first, ['A001.mov', 'A002.mov', 'A003.mov'])
    with open(os.path.join(first, 'A009.mov'), 'wb') as f:    # a damaged shot: a few bytes, no movie inside
        f.write(os.urandom(4096))
    with open(os.path.join(first, 'notes.txt'), 'w') as f:
        f.write('not footage\n')
    ed.call('chat.clear', {})
    ed.call('project.new', {'discard': True, 'width': 1920, 'height': 1080, 'fps': '24000/1001'}, actor='system')

    # ---- first arrival
    n0 = len(cards(ed, 'ingest'))
    t = time.time()
    ed.call('library.ingest', {'paths': [first], 'library': lib})
    card = wait_arrival(ed, n0)
    check(card is not None, 'the arrival ends', '%.1f s' % (time.time() - t))
    if not card:
        return finish(a.out)
    p = card['payload']
    check(p.get('phase') == 'done', 'phase done', p.get('phase'))
    check(len(p.get('damaged', [])) == 1, 'one damaged shot, listed once', len(p.get('damaged', [])))
    check(p.get('files') == 3, 'three shots counted (the damaged one is not footage)', p.get('files'))
    visible = [s for k, v in p.items() if k in ('summary', 'damaged', 'shoots') for s in strings(v)
               if not isinstance(v, list) or k != 'damaged' or True]
    paths = [s for s in strings({'summary': p.get('summary'), 'words': [d.get('words') for d in p.get('damaged', [])]}) if '/' in s]
    check(not paths, 'no paths in the sentence or the damaged line', paths[:2])
    check(all('/' not in (d.get('details') or '') for d in p.get('damaged', [])), 'no folders in Details either')
    check('Your footage is in' in (p.get('summary') or ''), 'one sentence when it is in', p.get('summary'))
    check('Undated' not in json.dumps(p), 'no computer placeholder for a shoot without a date', [x.get('title') for x in p.get('shoots', [])])
    check(bool(p.get('summaryTail')) and p.get('shoots'), 'the card builds its sentence from the shoots it shows', p.get('summaryTail'))
    undo0 = ed.call('project.undo_stack', {})
    check(undo0.get('index') == 0, "rule 3: the arrival left nothing on the artist's undo stack", undo0.get('commands', undo0))
    st = ed.call('chat.view', {}).get('status') or {}
    check((st.get('needs') or {}).get('count') == 1, '"1 thing needs you"', st.get('needs'))
    libj = ed.call('library.get', {})
    check('has-faces' not in json.dumps(libj) and 'faces_frac' not in json.dumps(libj), 'rule 2: no faces tag or measure in what the tools return')
    with open(os.path.join(lib, 'library.json')) as f:
        ondisk = f.read()
    check('faces_frac' not in ondisk and 'max_face' not in ondisk and 'has-faces' not in ondisk,
          'rule 2: faces are not even looked for at arrival (nothing about faces in the film folder)')
    sid = (p.get('shoots') or [{}])[0].get('id')
    if sid:
        ed.call('library.title_shoot', {'shoot': sid, 'title': 'Colour bars test'})
        ing = cards(ed, 'ingest')
        titles = [x.get('title') for x in ing[-1]['payload'].get('shoots', [])] if ing else []
        check('Colour bars test' in titles, 'the arrival card follows the retitled shoot', titles)
        check('Colour bars test' in (ing[-1]['payload'].get('summary') or ''), 'its folded line names the new title too',
              ing[-1]['payload'].get('summary'))
    check(not any(c.get('name', '').endswith('.txt') for c in libj.get('clips', [])), 'the notes file is not a shot')
    sc = cards(ed, 'setup')
    check(len(sc) == 1, 'one set-up card', len(sc))
    sp = sc[-1]['payload'] if sc else {}
    state = ed.call('setup.state', {})
    check(sp.get('sentence', '').startswith('Ready to cut.'), 'the set-up says one sentence', sp.get('sentence'))
    if 'natural look' in sp.get('sentence', '') or 'natural base look' in sp.get('sentence', ''):
        check((state.get('look') or {}).get('on', 0) > 0, 'the natural look it claims is in the film', state.get('look'))
    else:
        check((state.get('look') or {}).get('on', 0) == 0, 'no natural look claimed: none in the film', state.get('look'))
    lv = [i for i in sp.get('items', []) if i.get('kind') == 'levels']
    if lv:
        check((state.get('levels') or {}).get('evened', 0) > 0, 'the levels it claims are in the film', state.get('levels'))
        # undo from the line, then the film's own undo brings it back: the line follows the film (IL-7)
        ed.call(lv[0]['undo']['tool'], lv[0]['undo']['args'])
        s2 = ed.call('setup.state', {})
        check((s2.get('levels') or {}).get('evened') == 0, 'Undo on the line evens nothing any more', s2.get('levels'))
        ed.raw('trigger', {'name': 'edit_undo'})
        time.sleep(1.0)
        s3 = ed.call('setup.state', {})
        check((s3.get('levels') or {}).get('evened', 0) > 0, 'Command-Z brings the levels back, and the state shows it', s3.get('levels'))
    else:
        check(False, 'a levels line on the set-up card', [i.get('id') for i in sp.get('items', [])])

    # ---- the damaged shot: Leave it out
    dmg = p.get('damaged', [{}])[0].get('clip')
    ed.call('library.leave_out', {'clipIds': [dmg]})
    st = ed.call('chat.view', {}).get('status') or {}
    check((st.get('needs') or {}).get('count') == 0, 'after Leave it out nothing needs you', st.get('needs'))

    # ---- IL-1: frame rate and frame shape overrides as the rows send them
    try:
        ed.call('project.set_profile', {'document': 'x', 'profile': {'width': 1920, 'height': 1080}})
        check(True, 'frame shape override accepted')
    except RuntimeError as e:
        check(False, 'frame shape override accepted', str(e)[:120])

    # ---- IL-4 / IL-3: an artist edit, then more footage of the same film
    seqs = ed.call('sequence.list', {}).get('sequences', [])
    act = next((q for q in seqs if q.get('active')), None)
    g = ed.call('sequence.get', {})
    audio = [c for c in g.get('clips', []) if str(c.get('track', '')).startswith('A') or c.get('audio')]
    clip_id = (audio or g.get('clips', [{}]))[0].get('id')
    ed.call('audio.set_gain', {'clipId': clip_id, 'db': 3.0})
    undo_before = ed.call('project.undo_stack', {})
    names_before = sorted(q['name'] for q in ed.call('sequence.list', {}).get('sequences', []))
    second = os.path.join(a.out, 'media', 'second')
    make_media(second, ['B001.mov', 'B002.mov'], size='3840x2160', seconds=2)
    n1 = len(cards(ed, 'ingest'))
    ed.call('library.ingest', {'paths': [second], 'library': lib})
    card2 = wait_arrival(ed, n1)
    check(card2 is not None and card2['payload'].get('phase') == 'done', 'the second arrival ends')
    undo_after = ed.call('project.undo_stack', {})
    if card2:
        # the sentence counts and times the same shots: the 2 that arrived (2 x 2 s), not 2 shots with the shoot's 13 s
        s2 = card2['payload'].get('summary') or ''
        check('2 shots, 4 seconds.' in s2 and '2 shots, 4 seconds.' in (card2['payload'].get('summaryTail') or ''),
              'the second arrival line counts and times the same shots', s2)
    if sid and card2:
        # the title given to the shoot survives more footage of it (no placeholder comes back)
        t2 = [x.get('title') for x in card2['payload'].get('shoots', [])]
        check('Colour bars test' in t2 and 'Your footage' not in json.dumps(card2['payload'].get('shoots', []))
              and 'shoot: Colour bars test' in (card2['payload'].get('summary') or ''),
              'the second arrival names the shoot by the title it was given', (t2, card2['payload'].get('summary')))
        first_card = [c for c in cards(ed, 'ingest') if c.get('id') == card.get('id')]
        check(bool(first_card) and 'Colour bars test' in (first_card[0]['payload'].get('summary') or ''),
              'the first arrival line still names it too', first_card and first_card[0]['payload'].get('summary'))
    check(undo_after.get('index', 0) >= undo_before.get('index', 1), "the artist's undo history survives", (undo_before, undo_after))
    # rule 3: Command-Z after more footage arrives undoes the artist's own last step, nothing automatic
    check(undo_after.get('index') == undo_before.get('index') and undo_after.get('count') == undo_before.get('count'),
          "rule 3: the second arrival added nothing to the artist's undo stack", (undo_before.get('index'), undo_after.get('index'),
                                                                                 (undo_after.get('commands') or [])[-3:]))
    g2 = ed.call('sequence.get', {'sequence': act['uuid']} if act else {})
    check(any(c.get('id') == clip_id for c in g2.get('clips', [])), 'the edited shot keeps its id', clip_id)
    # one count of shots everywhere: the status bar counts shots, never the scenes (a scene is not a shot)
    shots = [c for c in ed.call('library.list', {'limit': 10000}).get('clips', []) if c.get('type') != 'Timeline']
    time.sleep(1.0)
    bar = [m.get('text', '') for m in ed.call('ui.find', {'text': 'shots |'}).get('matches', [])]
    check(bar and bar[0].split()[0] == str(len(shots)), 'the status bar counts the shots (%d), not the scenes' % len(shots), bar)
    # the chrome of the Chat workspace: the title bar names the film only, the status bar has no key hints or file paths
    wins = ed.call('ui.windows', {})
    titles = [w.get('text') or '' for w in wins.get('windows') or [] if w.get('class') == 'MainWindow']
    check(titles and not any(('fps' in t or '[*]' in t or '/' in t or '16x9' in t) for t in titles),
          'the title bar names the film only (no frame size, rate or path)', titles)
    hints = [m.get('text', '') for k in ('rubber-band', 'Opening file', 'drag</') for m in ed.call('ui.find', {'text': k}).get('matches', [])
             if m.get('visible', True)]
    check(not hints, 'the status bar says no key hints or file paths', hints[:2])
    names_after = [q['name'] for q in ed.call('sequence.list', {}).get('sequences', [])]
    dup = [n for n in set(names_after) if names_after.count(n) > 1]
    check(not dup, 'no second "everything in order" for a shoot', dup)

    # ---- IL-9: Stop answers at once; late in a long arrival it ends as stopped
    third = os.path.join(a.out, 'media', 'third')
    make_media(third, ['C%03d.mov' % i for i in range(1, 17)], seconds=20)
    n2 = len(cards(ed, 'ingest'))
    ed.call('library.ingest', {'paths': [third], 'library': lib})
    t_wait = time.time()
    while time.time() - t_wait < 60:       # late: once a good part of the shots are known
        ing = cards(ed, 'ingest')
        pl = ing[-1]['payload'] if len(ing) > n2 else {}
        if (pl.get('arrival') or {}).get('done', 0) >= 4 or pl.get('phase') in ('done', 'failed', 'cancelled'):
            break
        time.sleep(0.2)
    t = time.time()
    ed.call('library.ingest_cancel', {})
    stopping = False
    while time.time() - t < 1.0:
        ing = cards(ed, 'ingest')
        if ing and (ing[-1]['payload'].get('stopping') or ing[-1]['payload'].get('phase') in ('cancelled', 'done')):
            stopping = True
            break
        time.sleep(0.1)
    check(stopping, 'Stop shows within a second')
    c3 = wait_arrival(ed, n2, timeout=60)
    check(c3 is not None and c3['payload'].get('phase') == 'cancelled', 'the late Stop ends as stopped',
          c3 and (c3['payload'].get('phase'), c3['payload'].get('arrival')))
    check(c3 is not None and time.time() - t < 8, 'it ends within a few seconds', '%.1f s' % (time.time() - t))

    # ---- IL-5: the file declares the widescreen-lens pixel shape; a film of its own
    fourth = os.path.join(a.out, 'media', 'fourth')
    os.makedirs(fourth, exist_ok=True)
    wide = os.path.join(fourth, 'D001.mov')
    if not os.path.exists(wide):
        subprocess.run([FFMPEG, '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1920x1080:rate=24000/1001',
                        '-f', 'lavfi', '-i', 'sine=frequency=500:sample_rate=48000', '-t', '3', '-vf', 'setsar=4/3',
                        '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', wide], check=True)
    ed.call('project.new', {'discard': True, 'width': 1920, 'height': 1080, 'fps': '24000/1001'}, actor='system')
    n3 = len(cards(ed, 'ingest'))
    ed.call('library.ingest', {'paths': [fourth], 'library': os.path.join(a.out, 'film-wide')})
    c4 = wait_arrival(ed, n3)
    check(c4 is not None and c4['payload'].get('phase') == 'done', 'the widescreen-lens arrival ends')
    sc = cards(ed, 'setup')
    items = sc[-1]['payload'].get('items', []) if sc else []
    lens = [i for i in items if i.get('kind') == 'lens']
    st5 = ed.call('setup.state', {})
    check(bool(lens), 'IL-5: a lens line for a shot whose file declares its pixel shape', [i.get('kind') for i in items])
    check('widescreen lens' in (sc[-1]['payload'].get('sentence', '') if sc else ''), 'the sentence says the frame is set for the lens',
          sc[-1]['payload'].get('sentence') if sc else None)
    check(json.dumps(st5.get('lens') or {}).find('"on": 0') < 0 and bool(st5.get('lens')), 'the film confirms the lens set-up', st5.get('lens'))
    return finish(a.out)


def finish(out):
    bad = [r for r in RESULTS if not r[0]]
    json.dump([{'ok': r[0], 'what': r[1], 'detail': str(r[2])} for r in RESULTS], open(os.path.join(out, 'footagearrival.json'), 'w'), indent=1)
    print('\nfootagearrival: %d passed, %d failed' % (len(RESULTS) - len(bad), len(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
