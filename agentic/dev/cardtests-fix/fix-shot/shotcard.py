#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Watching one shot in the conversation (src/agent/README.md section 27), in the chat window, synthetic media only.

    KDL_BUILD=<build dir> python shotcard.py [--keep] [--shots DIR]

  arrival  after footage arrives, the scrub proxies still being made after a while (1 s here) are ONE long task "Preparing takes for scrubbing" on the
           board, and it ends (done) when every take is ready
  tool     shot.show (as the chat agent) by the shot's caption posts the shot card: the take in the scrub player, the
           subtitle is the caption (no file name anywhere in the card's words), "as shot" without a look
  look     after a grade on the shot (grade.set on its clip in the cut), shot.show carries that look: the card's LUT
  drag     a real drag along the strip moves the picture (the engine's position changes, the head follows)
  click    a real double click on a shot of the footage (library) card opens it in a shot card (not the hidden viewer)
  unknown  a shot that does not exist is refused in film words
"""
import argparse
import json
import os
import re
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
KIT = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
sys.path.insert(0, KIT)
sys.path.insert(0, os.path.dirname(HERE))
import common.instance as kit_instance  # noqa: E402
from common.instance import Instance, scratch_dir  # noqa: E402
from common.cards import Chat  # noqa: E402
from common import library  # noqa: E402
from chatwin import size_window  # noqa: E402

kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
FAILS = []
NUM = {}
COUNT = [0]
FILEWORDS = re.compile(r'\.(mov|mp4|mxf|wav|m4a)\b|/|\bA00\d_', re.I)


def check(name, ok, detail=''):
    COUNT[0] += 1
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)
    return ok


def wait_for(fn, timeout=8.0, poll=0.2):
    t0, v = time.time(), None
    while time.time() - t0 < timeout:
        try:
            v = fn()
        except Exception:  # noqa: BLE001
            v = None
        if v:
            return v
        time.sleep(poll)
    return v


def items(chat, cid, name, hidden=False):
    return [i for i in chat.card_items(cid, hidden=hidden) if i.get('name') == name]


def payload(chat, cid):
    return (chat.message(cid) or {}).get('payload') or {}


def board(chat):
    b = chat.tool('task.board', {})
    out = []

    def walk(ts):
        for t in ts or []:
            if isinstance(t, dict):
                out.append(t)
                walk(t.get('children'))
    walk(b.get('tasks'))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--shots')
    a = ap.parse_args()
    work = scratch_dir('fix-shot')
    shutil.rmtree(os.path.join(work, 'scrub'), ignore_errors=True)
    # KDL_LONGTASK_AFTER_MS: the proxies of short synthetic takes are made in seconds; the task shows after 1 s here
    env = {'KDL_SCRUB_CACHE': os.path.join(work, 'scrub'), 'KDL_LONGTASK_AFTER_MS': '1000',
           'KDL_STEADY_CACHE': os.path.join(work, 'steady'), 'KDL_ARTIST_PREFS': os.path.join(work, 'prefs.json')}
    os.environ.update(env)
    inst = Instance('fix-shot')
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    inst.start(env=env)
    chat = Chat(inst, 'shotcard')
    try:
        size_window(inst, 1512, 945)
        run(chat, a.shots)
    finally:
        if not a.keep:
            inst.stop()
    print('numbers: ' + json.dumps(NUM))
    print('\n%d checks, %d failed%s' % (COUNT[0], len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return 1 if FAILS else 0


def run(chat, shots):
    chat.clear()
    lib = library.synthetic(chat.inst)
    print('library', os.path.basename(lib), flush=True)

    # ---------------------------------------------------------------- arrival: one long task
    t = wait_for(lambda: [x for x in board(chat) if x.get('title') == 'Preparing takes for scrubbing'], 30)
    check('arrival: the scrub proxies are one long task on the board', bool(t), [x.get('title') for x in board(chat)][:8])
    done = wait_for(lambda: [x for x in board(chat) if x.get('title') == 'Preparing takes for scrubbing' and x.get('status') in ('done', 'ready')], 300, 1.0)
    check('arrival: the task ends when every take is ready', bool(done), [(x.get('title'), x.get('status')) for x in board(chat)][:8])

    # ---------------------------------------------------------------- tool
    seq = chat.tool('sequence.get', {'effects': False})
    vids = sorted([c for c in seq.get('clips', []) if str(c.get('track', '')).startswith('V')], key=lambda c: c['position'])
    clip = vids[0]
    caption = clip.get('name') or ''
    r = chat.tool('shot.show', {'shot': caption}, actor='agent')
    cid = r.get('cardId')
    check('tool: shot.show posts the shot card', bool(cid) and (chat.message(cid) or {}).get('card') == 'shot', r)
    p = payload(chat, cid)
    check('tool: the card names the shot by its caption', p.get('subtitle') == caption, (p.get('subtitle'), caption))
    chat.ensure_visible(cid)
    ok = wait_for(lambda: chat.card_eval(cid, 'card.shPlayer.engine.ready && card.shPlayer.engine.frameCount > 0'), 60, 0.5)
    check('tool: the take is in the scrub player', bool(ok), chat.card_eval(cid, 'card.shPlayer.status'))
    words = ' '.join(chat.texts(chat.card_items(cid)))
    check('tool: no file name or folder in the card\'s words', not FILEWORDS.search(words), words[:300])
    check('tool: "as shot" without a look', p.get('look') == 'as shot' and not p.get('grade'), p.get('look'))
    if shots:
        os.makedirs(shots, exist_ok=True)
        chat.shot_card(cid, os.path.join(shots, 'shot-card.png'))

    # ---------------------------------------------------------------- fit: the whole card inside the conversation
    for (w, h) in ((1512, 945), (1000, 620)):
        size_window(chat.inst, w, h)
        chat.ensure_visible(cid)
        time.sleep(0.8)
        root = (chat.card_items(cid) or [None])[0]
        vp = chat.viewport()
        bands = [x for x in chat.find(name='jumpBand') if x.get('visible', True)]
        foot = bands[0]['y'] if bands else vp['y'] + vp['h']
        strip = items(chat, cid, 'scrubStrip')
        ok = bool(root and strip) and root['h'] <= foot - vp['y'] and strip[0]['y'] >= vp['y'] and strip[0]['y'] + strip[0]['h'] <= foot
        check('fit: at %d x %d the whole shot card (picture, strip, controls) fits the visible conversation, the strip in view' % (w, h),
              ok, (root and root['h'], foot - vp['y'], strip and (strip[0]['y'], strip[0]['h']), vp))
        NUM['card_h_%dx%d' % (w, h)] = root and root['h']
        NUM['room_h_%dx%d' % (w, h)] = foot - vp['y']
    # ---------------------------------------------------------------- the band: the control row never under "Latest"
    # messages after the card, then the card shown again as the app reveals one (a tool line / link): the list is held
    # off its end, the "Latest" band shows; the card's control row ("As shot", "Play", the hint) must stand above it
    for k in range(8):
        chat.post_card('notice', {'title': 'A note after the shot', 'text': 'line %d' % k})
    for (w, h) in ((1512, 945), (1000, 620)):
        size_window(chat.inst, w, h)
        chat.qml('(function(v){v.revealCard("%s"); return true})(this)' % cid)
        time.sleep(1.0)
        bands = [x for x in chat.find(name='jumpBand') if x.get('visible', True)]
        row = items(chat, cid, 'shotControls')
        play = items(chat, cid, 'shotPlay')
        foot = bands[0]['y'] if bands else None
        ok = bool(bands and row and play) and row[0]['y'] + row[0]['h'] <= foot and play[0]['y'] + play[0]['h'] <= foot
        check('band: at %d x %d with "Latest" showing, the shot card\'s control row stands above the band' % (w, h), ok,
              ('band', foot, 'row', row and (row[0]['y'], row[0]['h']), 'play', play and (play[0]['y'], play[0]['h'])))
    size_window(chat.inst, 1512, 945)

    # ---------------------------------------------------------------- look
    chat.tool('grade.set', {'clipId': clip['id'], 'grade': {'exposure': 0.5, 'saturation': 1.2}}, actor='user')
    time.sleep(1.0)
    r2 = chat.tool('shot.show', {'shot': caption}, actor='agent')
    c2 = r2.get('cardId')
    p2 = payload(chat, c2)
    check('look: the card carries the shot\'s current look', p2.get('look') == 'with its look' and abs((p2.get('grade') or {}).get('exposure', 0) - 0.5) < 1e-6,
          (p2.get('look'), p2.get('grade')))
    chat.ensure_visible(c2)
    lut = wait_for(lambda: chat.card_eval(c2, 'card.shLut !== null'), 20)
    check('look: the player grades the picture through the look\'s LUT', bool(lut))

    # ---------------------------------------------------------------- crop card: the take through the shot's look
    take = p2.get('source') or ''
    rc = chat.tool('steady.plan', {'take': take, 'maxCrop': 3}, actor='user', timeout=300) if take else {}
    cc = rc.get('cardId')
    gc = wait_for(lambda: (payload(chat, cc).get('grade') or None) if cc else None, 20)
    check('crop: the crop card carries the shot\'s current look', bool(gc) and abs((gc or {}).get('exposure', 0) - 0.5) < 1e-6, gc)
    if cc:
        chat.ensure_visible(cc)
        lc = wait_for(lambda: chat.card_eval(cc, 'card.scLut !== null'), 20)
        check('crop: the crop card\'s picture is graded through that look (not the take as shot)', bool(lc))
        if shots:
            wait_for(lambda: chat.card_eval(cc, 'card.scPlayer.engine.ready'), 30)
            time.sleep(1.0)
            chat.shot_card(cc, os.path.join(shots, 'crop-card-graded.png'))
    chat.ensure_visible(c2)

    # ---------------------------------------------------------------- drag
    wait_for(lambda: chat.card_eval(c2, 'card.shPlayer.engine.ready'), 60, 0.5)
    strip = items(chat, c2, 'scrubStrip')
    if strip:
        s = chat.ensure_visible(c2, item=strip[0], margin=48)
        f0 = chat.card_eval(c2, 'card.shPlayer.frame')
        y = s['y'] + s['h'] / 2
        chat.drag(s['x'] + s['w'] * 0.1, y, s['x'] + s['w'] * 0.7, y, steps=16)
        time.sleep(0.8)
        f1 = chat.card_eval(c2, 'card.shPlayer.frame')
        check('drag: a real drag along the strip moves the picture', f1 is not None and f0 is not None and f1 > f0 + 10, (f0, f1))
        pr = chat.tool('prerender.state', {}, actor='agent') or {}
        check('drag: moving the scrub player counts as the artist moving a viewer (the background preparation holds)',
              0 <= (pr.get('viewerMovedMsAgo') or 1e9) < 3000, pr.get('viewerMovedMsAgo'))
    else:
        check('drag: the strip is there', False)

    # ---------------------------------------------------------------- double click on a shot of the footage card
    libj = json.load(open(os.path.join(lib, 'library.json')))
    ids = [c['id'] for c in libj.get('clips', [])]
    lid = chat.post_card('library', {'title': 'Shots', 'clips': ids})
    chat.ensure_visible(lid)
    tiles = wait_for(lambda: [i for i in chat.card_items(lid) if i.get('type') in ('ClipTile', 'ClipRow')], 20) or []
    before = len([m for m in chat.messages() if m.get('card') == 'shot'])
    opened = None
    if tiles:
        t0 = chat.ensure_visible(lid, item=tiles[0], margin=48)
        chat.click_control(t0, kind='double')
        opened = wait_for(lambda: len([m for m in chat.messages() if m.get('card') == 'shot']) > before, 10)
    check('click: a double click on a shot of the footage card opens it in a shot card', bool(opened), len(tiles))

    # ---------------------------------------------------------------- unknown
    err = None
    try:
        chat.tool('shot.show', {'shot': 'the shot that never was'}, actor='agent')
    except Exception as e:  # noqa: BLE001
        err = str(e)
    check('unknown: refused in film words', bool(err) and 'shot was not found' in err and not FILEWORDS.search(err.split(':')[-1]), err)


if __name__ == '__main__':
    sys.exit(main())
