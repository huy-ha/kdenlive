#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check of chatwin's card lookups: a card whose delegate is not instantiated (pushed far out of the list by newer
messages, as when the agent keeps talking while a test asks the card) is still found: card_eval, card_items and
controls bring it into view first. With --unpatched the kit's own lookups are used: they fail ("not instantiated"),
which is the fault this guards (sizecard.py, "size card: drawn by SizeCard").

usage: chatwin_check.py [--unpatched] [--keep]
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
KIT = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
sys.path.insert(0, KIT)
from common.instance import Instance, scratch_dir  # noqa: E402
import common.instance as kit_instance  # noqa: E402
kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
from common import cards as kit_cards  # noqa: E402

FAILS = []


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)[:300]) if detail and not ok else ''), flush=True)
    if not ok:
        FAILS.append(name)


def to_end(chat):
    """The list at the latest message, as it is while it sticks to the foot (the newest line in view)."""
    chat.qml('(function(l){l.positionViewAtEnd(); return true})(this)', item=chat._list_id())
    time.sleep(1.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--unpatched', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    orig = (kit_cards.Chat.card_eval, kit_cards.Chat.card_items, kit_cards.Chat.messages)
    sys.path.insert(0, HERE)
    import chatwin  # noqa: F401  (patches the kit's Chat)
    if a.unpatched:
        kit_cards.Chat.card_eval, kit_cards.Chat.card_items, kit_cards.Chat.messages = orig
    work = scratch_dir('chatwin-check')
    inst = Instance('chatwincheck')
    inst.start(env={'KDL_TRASH_DIR': os.path.join(work, 'trash'), 'KDL_EXPORT_JOBS': os.path.join(work, 'jobs')}, fresh_settings=True)
    try:
        chat = kit_cards.Chat(inst)
        chatwin.size_window(inst, 1512, 945)
        chat.clear()
        chat.post_card('notice', {'title': 'Before', 'text': 'the list keeps its current (first) row alive'})
        cid = chat.post_card('notice', {'title': 'The card asked later', 'text': 'first\nsecond\nthird'})
        time.sleep(0.5)
        for i in range(60):                       # the agent keeps talking: the card moves far up the list
            chat.post_card('notice', {'title': 'Later %d' % i, 'text': 'x\nx\nx\nx'})
        time.sleep(1.0)
        to_end(chat)
        far = orig[1](chat, cid)
        check('set-up: the card is out of the list (its delegate not instantiated)', far == [], len(far))
        try:
            h = chat.card_eval(cid, 'card.height')
            check('card_eval finds a card that is not instantiated', isinstance(h, (int, float)) and h > 0, h)
        except LookupError as e:
            check('card_eval finds a card that is not instantiated', False, e)
        for i in range(30):
            chat.post_card('notice', {'title': 'Even later %d' % i, 'text': 'y\ny\ny\ny'})
        time.sleep(1.0)
        to_end(chat)
        ctl = chat.controls(cid)
        check('controls / card_items find a card that is not instantiated', len(ctl) > 0, len(ctl))
    finally:
        if not a.keep:
            inst.stop()
    print('\n%s' % ('ALL PASS' if not FAILS else '%d failed' % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
