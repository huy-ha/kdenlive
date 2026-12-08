#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The footage checks through the REAL chat agent (README 18.6): the artist asks in words and the answer comes from the
findings; checks are turned off in words. Costs a few cents of the chat model (claude-sonnet-5-5, set explicitly).

    python checkschat.py [--keep]          exit code = number of failures

  "anything wrong with the footage?"   -> checks.run is called; the reply names what was noticed in one or two sentences
  "what did you notice?"               -> checks.list (or checks.run); a reply in film words
  "stop checking for shake"            -> checks.set shake off; the setting is off
Nothing is fixed by the agent: no new undo step.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'fix-foundation'))
import foundation as F  # noqa: E402
from foundation import check, wait_for, undo_index  # noqa: E402
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)

TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
WORDS = re.compile(r'\b(clip|sequence|timeline|LUFS|tool|checks?_\w+|file|json)\b', re.I)


def ask(chat, text, timeout=120):
    before = len(chat.messages())
    chat.tool('chat.send', {'text': text}, actor='user')
    t0 = time.time()
    while time.time() - t0 < timeout:
        msgs = chat.messages()[before:]
        texts = [m for m in msgs if m.get('kind') == 'agent' and m.get('text') and not m.get('card')]
        if texts and not chat.tool('chat.view', {}).get('busy') and not chat.tool('checks.state', {}).get('running'):
            time.sleep(1.0)
            msgs = chat.messages()[before:]
            return ' '.join(m.get('text', '') for m in msgs if m.get('kind') == 'agent' and m.get('text') and not m.get('card')), time.time() - t0
        time.sleep(0.5)
    return '', timeout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    inst = F.make_instance('checks-chat')
    base = os.path.dirname(inst.library_root)
    media = os.path.join(base, 'checks-media')
    subprocess.run([sys.executable, os.path.join(TREE, 'agentic', 'dev', 'tooltests', 'checkmedia.py'), media], check=True, capture_output=True)
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store, os.path.join(base, 'film')):
        shutil.rmtree(d, ignore_errors=True)
    inst.start(env={'KDL_CHAT_MODEL': 'claude-sonnet-5-5', 'KDL_EDITOR_MODEL': 'claude-opus-5-5'})
    chat = Chat(inst)
    try:
        chat.clear()
        chat.tool('project.new', {'discard': True, 'width': 640, 'height': 360, 'fps': '25'}, actor='system')
        chat.tool('library.ingest', {'paths': [os.path.join(media, d) for d in ('garden', 'walk', 'sound')], 'library': os.path.join(base, 'film')}, actor='user')
        wait_for(lambda: any(m.get('card') == 'ingest' and m['payload'].get('phase') == 'done' for m in chat.messages()) and not chat.tool('chat.view', {}).get('busy'), 400, 1.0)
        time.sleep(2)
        chat.tool('checks.schedule', {'reset': True, 'auto': False})
        u0 = undo_index(chat)
        reply, s = ask(chat, 'anything wrong with the footage?', 240)
        print('reply 1 (%.1f s): %s' % (s, reply))
        fs = chat.tool('checks.list', {}).get('findings', [])
        check('"anything wrong": the checks ran (findings exist)', len(fs) >= 3, len(fs))
        check('"anything wrong": the reply speaks of what was found', bool(re.search(r'warm|shak|steady|loud|sound|soft|focus|distort', reply, re.I)), reply)
        check('"anything wrong": film words only', not WORDS.search(reply), WORDS.findall(reply))
        reply, s = ask(chat, 'what did you notice?')
        print('reply 2 (%.1f s): %s' % (s, reply))
        check('"what did you notice": an answer from the findings', bool(re.search(r'warm|shak|steady|loud|sound|soft|focus|distort', reply, re.I)), reply)
        reply, s = ask(chat, 'stop checking for shake')
        print('reply 3 (%.1f s): %s' % (s, reply))
        on = chat.tool('checks.list', {}).get('checks', {}).get('shake', {}).get('on')
        check('"stop checking for shake": the shake check is off', on is False, on)
        check('the agent fixed nothing itself (no new undo step)', undo_index(chat) == u0, (u0, undo_index(chat)))
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check('the test ran to its end', False, repr(e))
    finally:
        if not a.keep:
            inst.stop()
    print('%d failure(s)%s' % (len(F.FAILS), (': ' + ', '.join(F.FAILS)) if F.FAILS else ''))
    return len(F.FAILS)


if __name__ == '__main__':
    sys.exit(main())
