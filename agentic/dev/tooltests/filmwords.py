#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Words a filmmaker met that were still computer words (README 33), synthetic media only.

    filmwords.py --out DIR

  setup     the set-up card's Details (make_fixtures.setup_payload, what the app posts): no film file name (".kdenlive"),
            no colour-science name ("S-Log3", "Rec.709", "> "), no loudness unit ("LUFS")
  chip      a new film with nothing in its cut has no "Applies to" chip; after footage arrives it names the cut
  scrub     the scrub step after an arrival counts every take of it (takes ready before it showed are its done parts)
  wake      a wake's line that only says nothing needed naming is not said (agentruntime.cpp, static: the filter and the
            prompt rule)
  folder    the films folder of a new install is named after the product (one setting); an install with the old folder
            keeps it (static: agentruntime.cpp)
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
sys.path.insert(0, HERE)
import memprobe as M  # noqa: E402
from memprobe import Instance, Chat, wait_for, settled  # noqa: E402

BAD = re.compile(r'\.kdenlive\b|S-Log|Rec\.?\s?709|\bLUFS\b|\s>\s', re.I)


def check(what, ok, detail=''):
    M.check(bool(ok), what, detail)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)

    # ---- setup: the fixtures are made by the same setup_payload the app posts
    fx = os.path.join(TREE, 'src', 'agent', 'qml', 'dev', 'fixtures', 'ingest-setup')
    texts = {}
    for f in sorted(glob.glob(os.path.join(fx, 'setup-*.json'))):
        p = json.load(open(f))
        p = next((m.get('payload') for m in p.get('messages', []) if m.get('card') == 'setup'), p.get('payload', p))
        texts[os.path.basename(f)] = p.get('detailsText', '')
    check('setup: the fixtures carry Details', any(texts.values()), list(texts))
    bad = {k: BAD.findall(v) for k, v in texts.items() if BAD.search(v)}
    check('setup: Details name no film file, no colour-science name, no loudness unit', not bad, bad)

    # ---- static: the wake's "nothing needed naming" and the films folder
    rt = open(os.path.join(TREE, 'src', 'agent', 'agentruntime.cpp')).read()
    prompt = open(os.path.join(TREE, 'src', 'agent', 'prompts', 'editor_system.md')).read()
    check('wake: a line that only says nothing needed naming is left out', 'nothing needed naming' in rt.lower() and 'never say that nothing needed' in prompt)
    check('folder: a new install\'s films folder follows the product name; the old folder is kept where it exists',
          'ChatController::productName()' in rt and 'QFileInfo::exists(old)' in rt)

    # ---- live: the chip and the scrub step
    d = os.path.join(out, 'takes')
    os.makedirs(d, exist_ok=True)
    takes = []
    for i in range(5):
        p = os.path.join(d, 'W%02d.mov' % i)
        takes.append(p)
        if not os.path.exists(p):
            subprocess.run(['/opt/homebrew/bin/ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1920x1080:rate=25,hue=h=%d' % (i * 50),
                            '-f', 'lavfi', '-i', 'sine=frequency=%d:sample_rate=48000' % (400 + 60 * i), '-t', '%d' % (2 + 3 * i), '-c:v', 'libx264',
                            '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', p], check=True)
            # the camera's own record of when it filmed (as a Sony camera embeds it): 9 December, afternoon (the time of day is left out when the pictures cast doubt on the clock)
            with open(p, 'ab') as f:
                f.write(b'<NonRealTimeMeta><CreationDate value="2026-12-09T15:%02d:00+01:00"/></NonRealTimeMeta>' % (10 + i))
    inst = Instance('filmwords', scratch=os.path.join(out, 'inst'))
    inst.sample = lambda *a, **k: 'not sampled'   # long measuring calls are expected here: no 'sample' of the app (it can hang on a busy app)
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for x in (inst.library_root, inst.chat_store):
        shutil.rmtree(x, ignore_errors=True)
        os.makedirs(x, exist_ok=True)
    roots = os.path.join(out, 'roots')
    shutil.rmtree(roots, ignore_errors=True)
    # the scrub step shows after 1 s: the short takes are ready before it, the long ones are not
    inst.start(env={'KDL_PROFILE_HOME': os.path.join(out, 'home'), 'KDL_TEST_ROOTS': roots, 'KDL_LONGTASK_AFTER_MS': '1500'})
    chat = Chat(inst, 'filmwords')
    try:
        time.sleep(3)
        chips = chat.tool('chat.view', {}).get('context') or []
        check('chip: a film with nothing in its cut has no "Applies to" chip', not chips, chips)
        chat.tool('chat.drop', {'paths': takes}, actor='user')
        check('the footage arrives', wait_for(lambda: settled(chat), 600, 1))
        task = wait_for(lambda: [x for x in M.board(chat) if x.get('title') == 'Preparing takes for scrubbing'], 60, 0.5)
        if task:
            t = task[-1]
            check('scrub: the step counts every take of the arrival (%d children for %d takes; %s)' % (len(t.get('children') or []), len(takes), t.get('detail')),
                  len(t.get('children') or []) == len(takes), t)
        else:
            print('NOTE every take was ready before the step would show (nothing to count)')
        chips = wait_for(lambda: chat.tool('chat.view', {}).get('context') or [], 20, 0.5)
        v = chat.tool('chat.view', {})
        check('chip: with shots in the cut the chip names it', bool(chips),
              (v.get('context'), v.get('tabs'), len(chat.tool('sequence.get', {'effects': False}).get('clips', []))))
        # ---- name: a film is never named after a file; without a title it is named from when it was filmed
        files = [os.path.basename(t) for t in takes] + [os.path.splitext(os.path.basename(t))[0] for t in takes]
        named = lambda x: [f for f in files if f in (x or '')] or (['.mov'] if '.mov' in (x or '').lower() else [])  # noqa: E731
        title = chat.tool('chat.view', {}).get('title')
        check('name: the film is named from when it was filmed ("%s")' % title, (title or '').startswith('9 December') and not named(title), title)
        films = chat.tool('films.list', {}).get('films') or []
        check('name: the sidebar names no file', films and not any(named(f.get('title')) for f in films), [f.get('title') for f in films])
        lib = chat.tool('library.list', {})
        bins = [c.get('bin') or c.get('id') for c in (lib.get('clips') or []) if c.get('type') in ('AV', 'V', 'video', None) and (c.get('bin') or c.get('id'))]
        r = chat.tool('export.plan', {'what': 'clips', 'clipIds': bins[:1]}, actor='user', timeout=300)
        pl = wait_for(lambda: (lambda q: q if q.get('phase') in ('ready', 'failed') else None)((chat.message(r.get('cardId')) or {}).get('payload') or {}), 600, 1) or {}
        where = pl.get('where') or ''
        check('name: the export goes into a folder named for the film, not a file ("%s")' % where, bool(title) and title in where and not named(where), pl.get('line'))
        root = inst.library_root
        dirs = os.listdir(root) if os.path.isdir(root) else []
        check('name: the film\'s own folder carries no file name', dirs and not any(named(d) for d in dirs), dirs)
    finally:
        inst.stop()
    print('\n%s' % ('ALL PASS' if not M.FAILS else '%d failed: %s' % (len(M.FAILS), M.FAILS)))
    return 1 if M.FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
