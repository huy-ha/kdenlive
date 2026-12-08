#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""A failed export plan, inside the app (src/agent/README.md "export"; tools_export.cpp startPlan), synthetic media only.

    KDL_BUILD=<build dir> python planfail.py [--keep]

The camera file of a shot is taken away after the footage arrived (renamed in the test's own folder, put back at the
end), then export.plan is asked for that shot as the chat agent would. export.py's plan fails on its short trial; the
artist must read ONE film sentence, the same on the export card (drawn, not only in its payload) and as the agent's
message in the conversation: no file path, no folder, no ffmpeg or Python words, no raw cause (those stay in the card's
Details and the trace). Then, with the file back, the same request plans normally (the failure left nothing behind).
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
sys.path.insert(0, os.path.join(TREE, 'agentic', 'autoedit'))
import common.instance as kit_instance  # noqa: E402
from common.instance import Instance, scratch_dir  # noqa: E402
from common.cards import Chat  # noqa: E402
from common import library  # noqa: E402
sys.path.insert(0, os.path.dirname(HERE))
from chatwin import size_window  # noqa: E402

kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
FAILS = []
COUNT = [0]
RAW = re.compile(r'/|\\|\.mov\b|\.mp4\b|ffmpeg|Traceback|Error|python|\.py\b|errno|No such file', re.I)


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


def payload(chat, cid):
    return (chat.message(cid) or {}).get('payload') or {}


def sentences(s):
    return [x for x in re.split(r'(?<=[.!?])\s+', (s or '').strip()) if x]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    work = scratch_dir('fix-planfail')
    for d in ('movies', 'jobs', 'exportwork', 'prerender', 'speeds'):
        shutil.rmtree(os.path.join(work, d), ignore_errors=True)
    env = {'KDL_EXPORT_ROOT': os.path.join(work, 'movies'), 'KDL_EXPORT_JOBS': os.path.join(work, 'jobs'),
           'KDL_EXPORT_WORK': os.path.join(work, 'exportwork'), 'KDL_PRERENDER': os.path.join(work, 'prerender'),
           'KDL_EXPORT_SPEED': os.path.join(work, 'speeds', 'book.json'), 'KDL_EXPORT_NO_OPEN': os.path.join(work, 'opened.txt'),
           'KDL_SCRUB_AT_ARRIVAL': '0', 'KDL_ARTIST_PREFS': os.path.join(work, 'prefs.json')}
    os.environ.update(env)
    inst = Instance('fix-planfail')
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    inst.start(env=env)
    chat = Chat(inst, 'planfail')
    moved = []
    try:
        size_window(inst, 1512, 945)
        run(chat, moved)
    finally:
        for src, dst in moved:
            if os.path.exists(dst) and not os.path.exists(src):
                os.replace(dst, src)
        if not a.keep:
            inst.stop()
    print('\n%d checks, %d failed%s' % (COUNT[0], len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return 1 if FAILS else 0


def run(chat, moved):
    import export as EX
    chat.clear()
    lib = library.synthetic(chat.inst)
    clips = json.load(open(os.path.join(lib, 'clips.json')))
    c = next((x for x in clips if x.get('source_path') and os.path.exists(x['source_path'])), None)
    take = c['source_path']
    away = take + '.away'
    os.replace(take, away)
    moved.append((take, away))
    n_before = len(chat.messages())
    r = chat.tool('export.plan', {'what': 'clips', 'clipIds': [c['clip']]}, actor='agent')
    cid = r.get('cardId')
    p = wait_for(lambda: (lambda q: q if q.get('phase') in ('ready', 'failed') else None)(payload(chat, cid)), 180, 0.5) or {}
    line = p.get('line') or ''
    check('the plan fails: the card says so', p.get('phase') == 'failed', p.get('phase'))
    check('the card\'s line is ONE film sentence, no path, file or program words', len(sentences(line)) <= 2 and not RAW.search(line)
          and line == EX.PLAN_WORDS['source'], line)
    check('the raw cause stays in the card\'s details, not its line', bool(p.get('details')) and p.get('details') != line, (p.get('details') or '')[:160])
    chat.ensure_visible(cid)
    shown = wait_for(lambda: [t for t in chat.texts(chat.card_items(cid)) if line and line in t], 10)
    check('the export card draws that sentence', bool(shown), chat.texts(chat.card_items(cid))[:8])
    said = wait_for(lambda: [m for m in chat.messages()[n_before:] if (m.get('kind') or m.get('role')) == 'agent' and not m.get('card')
                             and line in (m.get('text') or '')], 10) or []
    check('the conversation says the same sentence, once, as the agent', len(said) == 1 and said[0]['text'].strip() == line,
          [(m.get('kind'), (m.get('text') or '')[:120]) for m in chat.messages()[n_before:] if not m.get('card')])
    words = ' '.join((m.get('text') or '') for m in chat.messages()[n_before:] if not m.get('card'))
    check('nothing raw reaches the conversation', not RAW.search(words), words[:300])

    # ---------------------------------------------------------------- the file back: the same request plans
    os.replace(away, take)
    moved.clear()
    r2 = chat.tool('export.plan', {'what': 'clips', 'clipIds': [c['clip']]}, actor='agent')
    p2 = wait_for(lambda: (lambda q: q if q.get('phase') in ('ready', 'failed') else None)(payload(chat, r2.get('cardId'))), 300, 0.5) or {}
    check('with the file back the same request plans normally', p2.get('phase') == 'ready' and (p2.get('line') or '').startswith('Will make'), p2.get('line'))


if __name__ == '__main__':
    sys.exit(main())
