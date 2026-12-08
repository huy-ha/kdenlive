#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Feature requests from the chat: the artist says "we should support XYZ, can you file a feature request", the chat agent
calls app.request_feature, a feature-request card shows the draft, the artist edits it and presses Send (or Not now).

Checks (PASS / FAIL lines; exit code = failures), on a fresh hidden instance with its own requests folder
(KDL_REQUESTS_DIR in this check's scratch):
  wiring    both tools are registered; the chat prompt routes a wish to app_request_feature; the chat role offers it
  draft     app.request_feature (as the chat agent) posts a feature-request card drawn by FeatureRequestCard (not the
            placeholder), with the draft's name and words; nothing is written
  guard     app.send_feature_request from the agent or the socket is refused; nothing is written
  edit      the artist types a new name with real keys, the Send click writes exactly one request with the EDITED name
            and the words; the card turns done, says it was sent, and offers no Send any more
  empty     an empty name: Send writes nothing and says so in one line that does not move the buttons
  notnow    Not now writes nothing and leaves the card done, not sent
  busy      the live card keeps its height when the chat turns busy

  KDL_BUILD=<build dir> python request.py [--keep]
"""
import argparse
import glob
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
from common.instance import Instance, scratch_dir  # noqa: E402
import common.instance as kit_instance  # noqa: E402
kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')     # this tree's launcher and colour engine (not the kit's tree)
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)

FAILS = []
PASSES = []


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail else ''), flush=True)
    (PASSES if ok else FAILS).append(name)


def wait_for(fn, timeout=6.0, poll=0.15):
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


def refused(chat, args, actor):
    try:
        chat.tool('app.send_feature_request', args, actor=actor)
        return False
    except Exception:  # noqa: BLE001
        return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true', help='leave the instance running')
    a = ap.parse_args()

    # ---- wiring (static)
    prompt = open(os.path.join(TREE, 'src', 'agent', 'prompts', 'chat_system.md')).read()
    check('wiring: the chat prompt routes a wish to app_request_feature', 'app_request_feature' in prompt and 'feature request' in prompt)
    roles = open(os.path.join(TREE, 'src', 'agent', 'agentroles.cpp')).read()
    check('wiring: the chat role offers app.request_feature', '"app.request_feature"' in roles.split('chatTools()')[1].split('return t;')[0])
    check('wiring: the card exists', os.path.exists(os.path.join(TREE, 'src', 'agent', 'qml', 'cards', 'FeatureRequestCard.qml')))

    inst = make_instance('share-request')
    reqdir = os.path.join(os.path.dirname(inst.home), 'requests')
    shutil.rmtree(reqdir, ignore_errors=True)
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    inst.start(env={'KDL_REQUESTS_DIR': reqdir})
    chat = Chat(inst, origin='feature-request')
    written = lambda: sorted(glob.glob(os.path.join(reqdir, '*.md')))  # noqa: E731
    try:
        names = chat.tool('app.tools', {}).get('tools', [])
        check('wiring: both tools are registered', 'app.request_feature' in names and 'app.send_feature_request' in names)

        # ---- draft
        r = chat.tool('app.request_feature', {'title': 'Support stabilising handheld shots',
                                              'text': 'I shoot a lot handheld. I would like the editor to steady those shots.'}, actor='agent')
        cid = r.get('cardId')
        msg = wait_for(lambda: chat.message(cid))
        check('draft: a feature-request card is posted', bool(msg) and msg.get('card') == 'feature-request', msg and msg.get('card'))
        check('draft: it carries the draft', bool(msg) and msg['payload'].get('request') == 'Support stabilising handheld shots'
              and 'handheld' in msg['payload'].get('text', ''))
        check('draft: nothing is sent by the draft', r.get('sent') is False and not written())
        chat.ensure_visible(cid)
        send = wait_for(lambda: chat.controls(cid, name='requestSend'))
        check('draft: drawn by FeatureRequestCard (Send and Not now), not the placeholder',
              bool(send) and bool(chat.controls(cid, name='requestNotNow')) and bool(chat.controls(cid, name='requestTitle')))

        # ---- guard
        args = {'title': 'x', 'text': 'y', 'cardId': cid}
        check('guard: the agent cannot send', refused(chat, args, 'agent'))
        check('guard: the socket (not the artist) cannot send', refused(chat, args, 'automation'))
        check('guard: nothing written', not written(), written())

        # ---- busy: height of the live card does not change when the chat turns busy
        h0 = chat.card_eval(cid, 'card.height')
        chat.tool('chat.set_busy', {'busy': True})
        time.sleep(0.6)
        h1 = chat.card_eval(cid, 'card.height')
        chat.tool('chat.set_busy', {'busy': False})
        check('busy: the card keeps its height when the chat turns busy', h0 == h1, '%s -> %s' % (h0, h1))

        # ---- empty name
        title = chat.control(cid, name='requestTitle')
        send0 = chat.control(cid, name='requestSend')
        chat.click_control(title)
        chat.key('Ctrl+A')
        chat.key('Backspace')
        chat.click_control(send0)
        st = wait_for(lambda: chat.card_eval(cid, 'card.statusText'))
        send1 = chat.control(cid, name='requestSend')
        check('empty: Send with no name writes nothing and says so', not written() and st == 'Give the request a name first.', st)
        check('empty: the message does not move the buttons', (send0['x'], send0['y']) == (send1['x'], send1['y']))

        # ---- edit and send with real input
        title = chat.control(cid, name='requestTitle')
        chat.click_control(title)
        chat.type('Steady my handheld shots')
        time.sleep(0.2)
        chat.click_control(chat.control(cid, name='requestSend'))
        files = wait_for(written, timeout=6)
        check('edit: one request is written on Send', bool(files) and len(files) == 1, files)
        if files:
            rec = json.load(open(files[0][:-3] + '.json'))
            md = open(files[0]).read()
            check('edit: it has the EDITED name and the words', rec.get('title') == 'Steady my handheld shots' and 'handheld' in rec.get('text', '')
                  and md.startswith('# Steady my handheld shots'), rec)
            check('edit: sent by the artist from the card', rec.get('origin', '').startswith('qml:feature-request'), rec.get('origin'))
        msg = wait_for(lambda: (lambda m: m if m and m.get('state') == 'done' else None)(chat.message(cid)))
        check('edit: the card is done and marked sent', bool(msg) and msg['payload'].get('sent') is True, msg and msg.get('state'))
        chat.ensure_visible(cid)
        time.sleep(0.3)
        check('edit: no Send any more', not [c for c in chat.controls(cid, name='requestSend') if c.get('visible', True)]
              or not chat.card_eval(cid, 'card.editable'))
        summ = chat.card_eval(cid, 'card.summary')
        check('edit: the card says it was sent (its folded line)', summ == 'Sent: Steady my handheld shots', summ)

        # ---- not now
        r2 = chat.tool('app.request_feature', {'title': 'Night mode for the chat', 'text': 'Darker at night.'}, actor='agent')
        c2 = r2['cardId']
        wait_for(lambda: chat.message(c2))
        chat.ensure_visible(c2)
        nn = wait_for(lambda: chat.controls(c2, name='requestNotNow'))
        chat.click_control(nn[0])
        m2 = wait_for(lambda: (lambda m: m if m and m.get('state') == 'done' else None)(chat.message(c2)))
        check('notnow: the card is done and not sent', bool(m2) and m2['payload'].get('dismissed') is True and not m2['payload'].get('sent'))
        check('notnow: nothing more is written', len(written()) == 1, written())
    finally:
        if not a.keep:
            inst.stop()
    print('%d passed, %d failed' % (len(PASSES), len(FAILS)))
    return len(FAILS)


if __name__ == '__main__':
    sys.exit(main())
