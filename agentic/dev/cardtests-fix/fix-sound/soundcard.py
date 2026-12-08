#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Card check: the sound card (README "sound"), in the app, real clicks, on a fresh hidden instance.

Synthetic take + synthetic phone recording (agentic/dev/tooltests/soundtake.py's material) in a Downloads folder of
the test. The chat agent's tools: sound.arrived (one line), sound.samples posts the card. Then, on the card: drawn by
SoundCard (not the placeholder), five rows, a row click plays that version in place (KDL_SOUND_NO_PLAY records), the
keys 1-5 flip, "A second later" moves the handover and the card shows the new moment and its line, the room slider
remakes the mix, "Use this" records the artist's choice (state: by user), "Keep the camera's sound" goes back, the
card keeps its height through all of it; a screenshot (dark) is written beside the notes when --shots is given.

usage: soundcard.py [--keep] [--shots DIR]
"""
import argparse
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
KIT = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
sys.path.insert(0, KIT)
sys.path.insert(0, os.path.join(TREE, 'agentic', 'dev', 'tooltests'))
sys.path.insert(0, os.path.join(TREE, 'agentic', 'autoedit'))
from common.instance import Instance, scratch_dir  # noqa: E402
import common.instance as kit_instance  # noqa: E402
kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location('soundtake_test', os.path.join(TREE, 'agentic', 'dev', 'tooltests', 'soundtake.py'))
material = importlib.util.module_from_spec(_spec)   # the tooltest (make_library), not autoedit/soundtake.py of the same name
_spec.loader.exec_module(material)

FAILS, PASSES = [], []


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)[:400]) if detail and not ok else ''), flush=True)
    (PASSES if ok else FAILS).append(name)


def wait_for(fn, timeout=6.0, poll=0.2):
    t0 = time.time()
    v = None
    while time.time() - t0 < timeout:
        try:
            v = fn()
        except Exception:  # noqa: BLE001
            v = None
        if v:
            return v
        time.sleep(poll)
    return v


def make_instance(name):
    build = os.path.basename(os.environ['KDL_BUILD'].rstrip('/'))
    inst = Instance(name, scratch=os.path.join(os.path.dirname(scratch_dir(name)), '%s-%s' % (name, build), 'inst'))
    inst.instance = name
    inst.name = '%s-%s' % (os.path.basename(inst.build.rstrip('/')), name)
    inst.socket = '/tmp/kdl-%s.sock' % inst.name
    inst.rundir = '/tmp/kdl-%s' % inst.name
    inst.config = 'kdenlive-fork-%s-%src' % (build, name)
    inst.settings_path = os.path.expanduser('~/Library/Preferences/' + inst.config)
    return inst


def payload(chat, cid):
    return ((chat.message(cid) or {}).get('payload')) or {}


def click(chat, cid, name):
    chat.ensure_visible(cid)
    c = wait_for(lambda: [x for x in chat.controls(cid, name=name) if x.get('visible', True)])
    if not c:
        return False
    r = chat.ensure_visible(cid, c[0]) or c[0]      # the control itself inside the list (a tall card may not fit)
    chat.click_control(r)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--shots')
    a = ap.parse_args()
    work = scratch_dir('fix-sound')
    lib = os.path.join(work, 'lib')
    shutil.rmtree(lib, ignore_errors=True)
    os.makedirs(lib)
    os.environ.setdefault('TMPDIR', work)
    material.make_library(lib)
    played = os.path.join(work, 'played.txt')
    if os.path.exists(played):
        os.remove(played)
    inst = make_instance('fixsound')
    inst.start(env={'KDL_DOWNLOADS': os.path.join(lib, 'dl'), 'KDL_SOUND_NO_PLAY': played, 'KDL_EXPORT_ROOT': os.path.join(work, 'exports')},
               fresh_settings=True)
    try:
        chat = Chat(inst)
        r = chat.tool('sound.arrived', {'library': lib}, actor='user', timeout=300)   # 'library' is a test-only path: the agent's path policy refuses it
        check('arrived: one quiet line', isinstance(r, dict) and r.get('line', '').startswith('Starts 15 s after the camera'), r)
        r = chat.tool('sound.samples', {'library': lib, 'take': 'C0024'}, actor='user', timeout=600)
        cid = (r or {}).get('cardId')
        check('samples: a sound card is posted', bool(cid), r)
        if not cid:
            return 1
        time.sleep(1.0)
        rows = wait_for(lambda: [x for x in chat.controls(cid) if str(x.get('name', '')).startswith('soundVersion')], timeout=10)
        check('card: drawn by SoundCard, five rows', rows and len(rows) == 5, rows)
        h0 = chat.card_eval(cid, 'card.height')
        check('card: Use this and Keep the camera\'s sound', bool(chat.controls(cid, name='soundUse')) and bool(chat.controls(cid, name='soundKeepCamera')))
        if a.shots:
            os.makedirs(a.shots, exist_ok=True)
            chat.ensure_visible(cid)
            inst.call('ui.screenshot', {'target': 'name:chatView', 'path': os.path.join(a.shots, 'card-check-dark.png')})
        # play in place, flip
        click(chat, cid, 'soundVersion1')
        click(chat, cid, 'soundVersion0')
        lines = wait_for(lambda: open(played).read().splitlines() if os.path.exists(played) else None)
        check('listen: a row plays that version; another row flips to it', lines and len(lines) >= 2 and '2 recording' in lines[0] and '1 camera' in lines[1], lines)
        check('listen: the card shows which one plays', chat.card_eval(cid, 'card.sdPlaying') == 0)
        # the handover, a second later
        at0 = payload(chat, cid).get('handoverAt')
        click(chat, cid, 'soundLater')
        moved = wait_for(lambda: (lambda p: p if p.get('handoverAt') and abs(p['handoverAt'] - at0 - 1) < 0.01 else None)(payload(chat, cid)), timeout=240)
        check('handover: "A second later" moves it and the card says so', moved and 'later' in moved.get('handoverLine', ''), payload(chat, cid).get('handoverLine'))
        # room
        chat.card_eval(cid, 'card.sdRemake("sound.mix", { room: 60 }, "room")')
        roomed = wait_for(lambda: (lambda p: p if p.get('room') == 60 else None)(payload(chat, cid)), timeout=240)
        check('room: the mix is made again with more room', bool(roomed), payload(chat, cid).get('room'))
        # choose
        wait_for(lambda: not chat.card_eval(cid, 'card.pending'), timeout=30)
        click(chat, cid, 'soundUse')
        chosen = wait_for(lambda: payload(chat, cid).get('choice') == 'mix', timeout=60)
        st = json.load(open(os.path.join(lib, 'sound', 'C0024', 'state.json')))
        check('Use this: the artist\'s choice recorded', chosen and st.get('choice', {}).get('use') == 'mix' and st['choice']['by'] == 'user', st.get('choice'))
        click(chat, cid, 'soundKeepCamera')
        back = wait_for(lambda: payload(chat, cid).get('choice') == 'camera', timeout=60)
        check('Keep the camera\'s sound: back to the camera', bool(back))
        h1 = chat.card_eval(cid, 'card.height')
        check('card: keeps its height', h0 == h1, '%s -> %s' % (h0, h1))
        check('app alive', inst.running())
    finally:
        inst.stop()
        if not a.keep:
            shutil.rmtree(lib, ignore_errors=True)
    print('\n%d passed, %d failed' % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print('  - ' + f)
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
