#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The paths a film goes through after footage arrives, through the app, on camera-like takes (realuse check).

    realfilm.py --out DIR [--files F1 F2 ...] [--keep]

Without --files: 4 synthetic takes like the night shoot (4K HEVC 10-bit 4:2:2, 1.6x anamorphic, with sound; one with
a hand-held shake), 3 s each, made on the fly in OUT. With --files the camera files are read in place (nothing is
copied; for a local run on real footage only: nothing of it goes into tracked files).

  sizes    the size card (deliver.sizes) is posted and measures sizes and times
  export   one short shot exported (export.plan clips + export.start): the file is made, de-squeezed whole
  noise    on the export card, "clean a little" (noise) is planned again with the size / time measured with it
  shot     the shot card: the take ready in the scrub player, a scrub moves the picture, Play advances with sound
  steady   the shakiest take: steady.plan (crop card) -> steady.use (the artist's click, as user) -> the shot card shows it
           steadied -> its export is steadied
  looks    grade.options (the look compare card) -> a look is chosen by a click on the card
Memory, open files and helper processes are measured after each step (memprobe.measure).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import memprobe as M  # noqa: E402
from memprobe import Instance, Chat, measure, wait_for, settled  # noqa: E402


def check(what, ok, detail=''):
    M.check(bool(ok), what, detail)

FF = '/opt/homebrew/bin/ffmpeg'


def make_takes(d):
    os.makedirs(d, exist_ok=True)
    out = []
    for i in range(4):
        p = os.path.join(d, 'N%02d.MP4' % i)
        out.append(p)
        if os.path.exists(p):
            continue
        # hand-held shake on take 1: the frame moves a few % of its width, several times a second
        shake = ',crop=3840:2160:x=\'120+90*sin(t*11)+60*sin(t*23)\':y=\'120+70*sin(t*13)\'' if i == 1 else ',crop=3840:2160:120:120'
        subprocess.run([FF, '-y', '-v', 'error', '-f', 'lavfi', '-i',
                        'testsrc2=size=4080x2400:rate=24000/1001,hue=h=%d,noise=alls=10:allf=t%s' % (i * 40, shake),
                        '-f', 'lavfi', '-i', 'sine=frequency=%d:sample_rate=48000' % (330 + 70 * i), '-t', '3',
                        '-c:v', 'libx265', '-preset', 'ultrafast', '-pix_fmt', 'yuv422p10le', '-tag:v', 'hvc1',
                        '-x265-params', 'log-level=error', '-color_trc', 'arib-std-b67', '-c:a', 'pcm_s16le', '-shortest', p], check=True)
    return out


def payload(chat, cid):
    return (chat.message(cid) or {}).get('payload') or {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--files', nargs='*')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--only', default='sizes,export,noise,shot,steady,looks')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    files = [os.path.abspath(f) for f in a.files] if a.files else make_takes(os.path.join(out, 'takes'))
    steps = a.only.split(',')
    inst = Instance('realfilm', scratch=os.path.join(out, 'inst'))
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
    env = {'KDL_PROFILE_HOME': os.path.join(out, 'home'), 'KDL_TEST_ROOTS': roots, 'KDL_SCRUB_AUDIO_SINK': 'null',
           'KDL_LONGTASK_AFTER_MS': '1000'}
    inst.start(env=env)
    chat = Chat(inst, 'realfilm')
    t_all = time.time()
    try:
        measure(inst, chat, 'start')
        chat.tool('chat.drop', {'paths': files}, actor='user')
        arrived = wait_for(lambda: settled(chat), 3600, 2)
        check('the footage arrives (%.0f s)' % (time.time() - t_all), arrived)
        measure(inst, chat, 'arrival')
        # the scrub step names every take of the arrival
        tasks = M.board(chat)
        scrub = [x for x in tasks if x.get('title') == 'Preparing takes for scrubbing']
        if scrub:
            print('  scrub task: %s' % json.dumps(scrub[-1])[:600], flush=True)
            parts = scrub[-1].get('parts') or scrub[-1].get('children') or []
            check('scrub step: one part per take (%d takes, %d parts)' % (len(files), len(parts)), len(parts) == len(files),
                  [(x.get('name') or x.get('title')) if isinstance(x, dict) else x for x in parts])
        wait_for(lambda: not [x for x in M.board(chat) if x.get('title') == 'Preparing takes for scrubbing'
                              and x.get('status') not in ('done', 'ready', 'stopped')], 3600, 3)
        measure(inst, chat, 'proxies')
        lib = chat.tool('library.list', {})
        clips = [dict(c, id=c.get('bin') or c.get('id')) for c in (lib.get('clips') or []) if (c.get('bin') or c.get('id')) and c.get('type') in ('AV', 'V', 'video', None)]
        print('  a clip: %s' % json.dumps((lib.get('clips') or [{}])[0])[:500], flush=True)
        check('every take is a shot of the film (%d of %d)' % (len(clips), len(files)), len(clips) == len(files), [c.get('name') for c in clips])
        short = sorted(clips, key=lambda c: c.get('frames') or 1e9)[0] if clips else {}
        cap = short.get('caption') or short.get('name') or short.get('id')

        if 'sizes' in steps:
            t0 = time.time()
            r = chat.tool('deliver.sizes', {'clipIds': [short.get('id')]}, actor='user', timeout=1800)
            cid = r.get('cardId')
            p = wait_for(lambda: (lambda q: q if q.get('rows') and not q.get('measuring') else None)(payload(chat, cid)), 900, 2) if cid else None
            check('sizes: the size card measures sizes and times (%.0f s)' % (time.time() - t0), bool(p), payload(chat, cid) if cid else r)
            measure(inst, chat, 'sizes')

        if 'export' in steps or 'noise' in steps:
            r = chat.tool('export.plan', {'what': 'clips', 'clipIds': [short.get('id')]}, actor='user', timeout=300)
            cid, job = r.get('cardId'), r.get('jobId')
            p = wait_for(lambda: (lambda q: q if q.get('phase') in ('ready', 'failed') else None)(payload(chat, cid)), 600, 1)
            check('export: one shot planned (%s)' % ((p or {}).get('line')), bool(p) and p.get('phase') == 'ready', p)
            if 'noise' in steps and p:
                line0 = p.get('line')
                chat.tool('export.plan', dict((p.get('request') or {}), cardId=cid, noise='a little'), actor='user', timeout=300)
                q = wait_for(lambda: (lambda x: x if (x.get('request') or {}).get('noise') == 'a little' and x.get('phase') in ('ready', 'failed') else None)(payload(chat, cid)), 600, 1)
                check('noise: cleaned a little, the size or time changes (%s -> %s)' % (line0, (q or {}).get('line')),
                      bool(q) and q.get('phase') == 'ready' and q.get('line') != line0, q)
                chat.tool('export.plan', dict((p.get('request') or {}), cardId=cid, noise='off'), actor='user', timeout=300)
                p = wait_for(lambda: (lambda x: x if (x.get('request') or {}).get('noise') == 'off' and x.get('phase') in ('ready', 'failed') else None)(payload(chat, cid)), 600, 1)
            if 'export' in steps and p:
                job = p.get('jobId')
                chat.tool('export.start', {'jobId': job}, actor='user')
                fin = wait_for(lambda: (lambda x: x if x.get('state') not in ('ready', 'running') else None)(chat.tool('export.status', {'jobId': job})), 1800, 3)
                made = [m.get('file') or m.get('path') for m in (fin or {}).get('made', []) if isinstance(m, dict)]
                check('export: the shot is made (%s)' % (fin or {}).get('line'), bool(fin) and fin.get('state') == 'done', fin)
                for f in made:
                    if f and os.path.exists(f):
                        pr = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', f], capture_output=True, text=True).stdout)
                        v = [s for s in pr['streams'] if s['codec_type'] == 'video'][0]
                        print('  made %dx%d %s' % (v['width'], v['height'], v.get('codec_tag_string')), flush=True)
                measure(inst, chat, 'export')

        if 'shot' in steps:
            r = chat.tool('shot.show', {'shot': cap}, actor='user', timeout=120)
            cid = r.get('cardId')
            ok = False
            if cid:
                chat.ensure_visible(cid)
                ok = wait_for(lambda: chat.card_eval(cid, 'card.shPlayer.engine.ready && card.shPlayer.engine.frameCount > 0'), 120, 0.5)
            check('shot: the take is in the scrub player', bool(ok), r)
            if ok:
                f0 = chat.card_eval(cid, 'card.shPlayer.engine.position')
                strip = [x for x in chat.card_items(cid) if x.get('name') == 'scrubStrip']
                if strip:
                    s = strip[0]
                    chat.drag(s['x'] + 10, s['y'] + s['h'] / 2, s['x'] + s['w'] * 0.6, s['y'] + s['h'] / 2, steps=20)
                time.sleep(0.8)
                f1 = chat.card_eval(cid, 'card.shPlayer.engine.position')
                check('shot: a drag on the strip moves the picture (%s -> %s)' % (f0, f1), f1 != f0)
                snd = chat.card_eval(cid, 'card.shPlayer.engine.hasSound === undefined ? "n/a" : card.shPlayer.engine.hasSound')
                play = [x for x in chat.card_items(cid) if x.get('name') == 'shotPlay']
                if play:
                    chat.click_control(play[0])
                time.sleep(2.0)
                f2 = chat.card_eval(cid, 'card.shPlayer.engine.position')
                if play:
                    chat.click_control(play[0])
                check('shot: Play advances the picture (%s -> %s), the take has sound: %s' % (f1, f2, snd), f2 != f1 and snd is True)
            measure(inst, chat, 'shot')

        if 'steady' in steps:
            take = None
            shake = []
            for c in clips:
                r0 = chat.tool('shot.show', {'shot': c.get('name')}, actor='user', timeout=120)
                src = payload(chat, r0.get('cardId')).get('source') or ''
                if r0.get('cardId'):
                    chat.remove_card(r0['cardId'])
                c['take'] = src
                try:
                    sv = chat.tool('steady.survey', {'take': src}, actor='user', timeout=900)
                except Exception as e:  # noqa: BLE001
                    sv = {'error': str(e)}
                shake.append((float(sv.get('tremor') or sv.get('shake') or (sv.get('summary') or {}).get('tremor') or 0), c, sv))
            shake.sort(key=lambda x: -x[0])
            print('  survey: %s' % [(round(s, 3), (c.get('caption') or c.get('name')), (sv.get('verdict') or sv.get('error'))) for s, c, sv in shake], flush=True)
            take = shake[0][1] if shake else None
            if take:
                tk = take.get('take')
                if not a.files:
                    # like the night shoot: the 1.6x widescreen lens (the steadied export of an anamorphic take failed on
                    # real footage: "the canvas differs from the source size")
                    try:
                        chat.tool('library.set_desqueeze', {'clip': take['id'], 'squeeze': 1.6}, actor='user', timeout=120)
                    except Exception as e:  # noqa: BLE001
                        print('  set_desqueeze: %r' % e, flush=True)
                print('  survey of the chosen take: %s' % json.dumps(shake[0][2])[:600], flush=True)
                r = chat.tool('steady.plan', {'take': tk, 'maxCrop': 4}, actor='user', timeout=900)
                cid = r.get('cardId')
                check('steady: the crop card is posted (%s)' % {k: r.get(k) for k in ('cropUsed', 'shakeBefore', 'shakeAfter') if k in r}, bool(cid), r)
                u = chat.tool('steady.use', {'take': tk, 'maxCrop': 4}, actor='user', timeout=300)
                check('steady: used by the artist', not u.get('error'), u)
                st = chat.tool('steady.state', {'take': tk}, actor='user')
                print('  steady.state: %s' % json.dumps(st)[:300], flush=True)
                r = chat.tool('shot.show', {'shot': take.get('name')}, actor='user', timeout=120)
                p = payload(chat, r.get('cardId'))
                check('steady: the shot card shows the take steadied', bool(p.get('steady') or p.get('steadied') or p.get('stab')), {k: p.get(k) for k in list(p)[:20]})
                r = chat.tool('export.plan', {'what': 'clips', 'clipIds': [take['id']]}, actor='user', timeout=300)
                job = r.get('jobId')
                p = wait_for(lambda: (lambda q: q if q.get('phase') in ('ready', 'failed') else None)(payload(chat, r.get('cardId'))), 600, 1)
                if p and p.get('phase') == 'ready':
                    chat.tool('export.start', {'jobId': job}, actor='user')
                    fin = wait_for(lambda: (lambda x: x if x.get('state') not in ('ready', 'running') else None)(chat.tool('export.status', {'jobId': job})), 1800, 3)
                    check('steady: the steadied export is made (%s)' % (fin or {}).get('line'), bool(fin) and fin.get('state') == 'done', fin)
                else:
                    check('steady: the steadied export is planned', False, p)
                measure(inst, chat, 'steady')

        if 'looks' in steps:
            t0 = time.time()
            r = chat.tool('grade.compare', {}, actor='user', timeout=1800)
            cid = r.get('cardId')
            ok = False
            if cid:
                wait_for(lambda: chat.ensure_visible(cid) or True, 120, 2)
                ok = wait_for(lambda: chat.card_eval(cid, 'card.lcOpts.length > 1'), 600, 1)
            print('  grade.compare: %s' % json.dumps(r)[:300], flush=True)
            check('looks: the compare card offers looks (%.0f s)' % (time.time() - t0), ok, r)
            if ok:
                rows = wait_for(lambda: [x for x in chat.controls(cid) if x.get('name') == 'lookRow1'], 30)
                if rows:
                    chat.click_control(rows[0])
                time.sleep(0.5)
                use = [x for x in chat.controls(cid, name='lookUse') if x.get('visible', True)]
                name = chat.card_eval(cid, 'card.lcOpts[card.lcShown].id')
                if use:
                    chat.click_control(use[0])
                got = wait_for(lambda: chat.card_eval(cid, 'card.lcAppliedId') == name and not chat.card_eval(cid, 'card.lcApplying.length'), 300, 1)
                check('looks: a click on the card\'s row and on "Use" chooses that look (%s)' % name, got,
                      (chat.card_eval(cid, 'card.lcAppliedId'), name, chat.card_eval(cid, 'card.lcStatus || ""')))
            measure(inst, chat, 'looks')
    finally:
        if not a.keep:
            inst.stop()
        json.dump(M.ROWS, open(os.path.join(out, 'memory.json'), 'w'), indent=1)
    print('\n%s (%.0f s)' % ('ALL PASS' if not M.FAILS else '%d failed: %s' % (len(M.FAILS), M.FAILS), time.time() - t_all))
    return 1 if M.FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
