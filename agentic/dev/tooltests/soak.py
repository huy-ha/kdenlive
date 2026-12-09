#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""A mixed soak: the things a filmmaker does, over and over, for a while (realuse, LONG).

    soak.py --out DIR [--minutes 30] [--files F ...]

Synthetic 4K HEVC 10-bit 4:2:2 anamorphic takes (realfilm.make_takes) unless --files (read in place). Rounds of: a shot
card scrubbed and played then closed, the size card, a one-shot export (now and then with the noise cleaned), the look
compare card with a look chosen by a click, a second film made and the first opened again. Every 2 minutes: the app's
footprint, open files, helper processes and the size of its scratch (test roots). Checks at the end: footprint after
warm-up grows by less than 400 MB, open files by less than 60, no helper process left running when idle, the app up.
"""
import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import memprobe as M  # noqa: E402
import realfilm as R  # noqa: E402
from memprobe import Instance, Chat, measure, wait_for, settled  # noqa: E402


def check(what, ok, detail=''):
    M.check(bool(ok), what, detail)


def du(p):
    try:
        return int(subprocess.run(['du', '-sk', p], capture_output=True, text=True, timeout=60).stdout.split()[0]) // 1024
    except Exception:  # noqa: BLE001
        return -1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--minutes', type=float, default=30)
    ap.add_argument('--files', nargs='*')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    files = [os.path.abspath(f) for f in a.files] if a.files else R.make_takes(os.path.join(out, 'takes'))
    rnd = random.Random(11)
    inst = Instance('soak', scratch=os.path.join(out, 'inst'))
    inst.sample = lambda *a, **k: 'not sampled'   # long measuring calls are expected here: no 'sample' of the app (it can hang on a busy app)
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    roots = os.path.join(out, 'roots')
    shutil.rmtree(roots, ignore_errors=True)
    inst.start(env={'KDL_PROFILE_HOME': os.path.join(out, 'home'), 'KDL_TEST_ROOTS': roots, 'KDL_SCRUB_AUDIO_SINK': 'null'})
    chat = Chat(inst, 'soak')
    rows, errors, counts = [], [], {}
    t0 = time.time()
    try:
        chat.tool('chat.drop', {'paths': files}, actor='user')
        check('the footage arrives', wait_for(lambda: settled(chat), 1800, 2))
        wait_for(lambda: not [x for x in M.board(chat) if x.get('title') == 'Preparing takes for scrubbing'
                              and x.get('status') not in ('done', 'ready', 'stopped')], 1800, 3)
        film0 = next((f['id'] for f in (chat.tool('films.list', {}).get('films') or []) if f.get('id')), None)
        made_second = False
        next_measure = time.time()
        while time.time() - t0 < a.minutes * 60:
            if time.time() >= next_measure:
                r = measure(inst, chat, 'soak %4.1f min' % ((time.time() - t0) / 60))
                r['scratch_mb'] = du(roots)
                rows.append(r)
                print('   scratch %d MB, steps %s' % (r['scratch_mb'], counts), flush=True)
                next_measure += 120
            lib = chat.tool('library.list', {})
            clips = [c for c in (lib.get('clips') or []) if c.get('bin') and c.get('type') in ('AV', 'V')]
            if not clips:
                time.sleep(2)
                continue
            c = rnd.choice(clips)
            step = rnd.choice(['shot', 'shot', 'shot', 'export', 'sizes', 'looks', 'film'])
            counts[step] = counts.get(step, 0) + 1
            try:
                if step == 'shot':
                    r = chat.tool('shot.show', {'shot': c['name']}, actor='user', timeout=120)
                    cid = r.get('cardId')
                    if cid:
                        chat.ensure_visible(cid)
                        if wait_for(lambda: chat.card_eval(cid, 'card.shPlayer.engine.ready && card.shPlayer.engine.frameCount > 0'), 60, 0.3):
                            strip = [x for x in chat.card_items(cid) if x.get('name') == 'scrubStrip']
                            if strip:
                                s = strip[0]
                                chat.drag(s['x'] + 5, s['y'] + s['h'] / 2, s['x'] + s['w'] * rnd.random(), s['y'] + s['h'] / 2, steps=15)
                            play = [x for x in chat.card_items(cid) if x.get('name') == 'shotPlay']
                            if play:
                                chat.click_control(play[0])
                                time.sleep(1.5)
                                chat.click_control(play[0])
                        else:
                            errors.append('shot card not ready: %s' % c['name'])
                        chat.remove_card(cid)
                elif step == 'export':
                    args = {'what': 'clips', 'clipIds': [c['bin']]}
                    if rnd.random() < 0.3:
                        args['noise'] = rnd.choice(['a little', 'medium'])
                    r = chat.tool('export.plan', args, actor='user', timeout=300)
                    p = wait_for(lambda: (lambda q: q if q.get('phase') in ('ready', 'failed') else None)(R.payload(chat, r.get('cardId'))), 600, 1)
                    if p and p.get('phase') == 'ready':
                        chat.tool('export.start', {'jobId': p['jobId']}, actor='user')
                        fin = wait_for(lambda: (lambda x: x if x.get('state') not in ('ready', 'running') else None)(chat.tool('export.status', {'jobId': p['jobId']})), 900, 2)
                        if not fin or fin.get('state') != 'done':
                            errors.append('export: %s' % (fin or {}).get('line'))
                    else:
                        errors.append('export plan: %s' % (p or {}).get('line'))
                    chat.remove_card(r.get('cardId'))
                elif step == 'sizes':
                    r = chat.tool('deliver.sizes', {}, actor='user', timeout=600)
                    wait_for(lambda: (lambda q: q if q.get('rows') and not q.get('measuring') else None)(R.payload(chat, r.get('cardId'))), 900, 2)
                    chat.remove_card(r.get('cardId'))
                elif step == 'looks':
                    r = chat.tool('grade.compare', {}, actor='user', timeout=1800)
                    cid = r.get('cardId')
                    chat.ensure_visible(cid)
                    if wait_for(lambda: chat.card_eval(cid, 'card.lcOpts.length > 1'), 600, 1):
                        rows_ = [x for x in chat.controls(cid) if x.get('name') == 'lookRow%d' % rnd.randint(1, 2)]
                        if rows_:
                            chat.click_control(rows_[0])
                        use = [x for x in chat.controls(cid, name='lookUse') if x.get('visible', True)]
                        if use:
                            chat.click_control(use[0])
                        wait_for(lambda: not chat.card_eval(cid, 'card.lcApplying.length'), 300, 1)
                    chat.remove_card(cid)
                elif step == 'film':
                    if not made_second:
                        chat.tool('chat.drop', {'paths': files[:2], 'newFilm': True}, actor='user')
                        wait_for(lambda: settled(chat), 900, 2)
                        made_second = True
                    elif film0:
                        others = [f['id'] for f in (chat.tool('films.list', {}).get('films') or []) if f.get('id')]
                        chat.tool('films.open', {'film': rnd.choice(others)}, actor='user', timeout=300)
                        wait_for(lambda: settled(chat), 300, 1)
            except Exception as e:  # noqa: BLE001
                errors.append('%s: %r' % (step, e))
            if inst.pid() is None:
                break
        alive = inst.pid() is not None
        check('the app stays up through %.0f minutes of mixed work (%s)' % ((time.time() - t0) / 60, counts), alive)
        if alive:
            time.sleep(30)
            r = measure(inst, chat, 'end')
            r['scratch_mb'] = du(roots)
            rows.append(r)
            warm = rows[min(2, len(rows) - 1)]
            check('footprint after warm-up grows by less than 400 MB (%d -> %d MB)' % (warm['footprint_mb'], r['footprint_mb']),
                  r['footprint_mb'] - warm['footprint_mb'] < 400)
            check('open files grow by less than 60 (%d -> %d)' % (warm['fds'], r['fds']), r['fds'] - warm['fds'] < 60)
            busy = [n for n in r['helper_names'] if n not in ('python', 'Python', 'claude', 'node', 'kdenlive_agent_mcp')]
            check('no helper process left working when idle (%s)' % r['helper_names'], not [n for n in busy if n in ('ffmpeg', 'gradeexport', 'melt', 'kdenlive_render')],
                  r['helper_names'])
            check('scratch is bounded (%d MB at the end)' % r['scratch_mb'], 0 <= r['scratch_mb'] < 20000)
        check('the steps worked (%d problems)' % len(errors), len(errors) <= max(1, sum(counts.values()) // 20), errors[:8])
    finally:
        inst.stop()
        json.dump(rows, open(os.path.join(out, 'soak.json'), 'w'), indent=1)
    print('\n%s' % ('ALL PASS' if not M.FAILS else '%d failed: %s' % (len(M.FAILS), M.FAILS)))
    return 1 if M.FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
