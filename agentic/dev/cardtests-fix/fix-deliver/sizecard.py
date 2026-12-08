#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Card check: the size card, the export card's sizes, deliverables, the reference-picture card, the background
preparation, a recording that arrives, and removing an export (README "deliver"), in the app, real clicks, on a fresh
hidden instance.

Synthetic footage through the real arrival (the kit's four test-pattern shots), a synthetic reference picture in a
pictures folder of the test, a synthetic sound recording dropped into a Downloads folder of the test. Then:
  size card    deliver.sizes (as the chat agent): the card says "measuring" first and fills row by row (time to the
               first row and to the full card kept); drawn by SizeCard; clicking two rows and Compare shows them at
               actual pixels (one picture pixel per screen pixel), A / B flip; Listen prepares the sound levels and a
               level plays (recorded, not heard); "Make this one" posts the export card for that deliverable
  export card  its three choices carry measured sizes ("measuring" first, warm under 3 s); the deliverable is made by
               Export: the right frame size and the sound at the chosen level; "same as last time" plans it again
  reference    looks.match_photo (named in words) posts current / new / the picture; nothing is applied until "Use this
               look"; then the card says the shots have it
  background   prerender.start / state; moving through the film pauses it (the reason said); stop
  arrival      a recording made while the footage was filmed appears in Downloads: a choice card offers to line it up;
               nothing is aligned before the click
  removal      the deliverable named by its size goes to the test's own trash folder (never the real Trash)
  height       the size card keeps its height through the flips; app alive

usage: sizecard.py [--keep] [--shots DIR]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
KIT = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
sys.path.insert(0, KIT)
sys.path.insert(0, os.path.join(TREE, 'agentic', 'autoedit'))
from common.instance import Instance, scratch_dir  # noqa: E402
import common.instance as kit_instance  # noqa: E402
kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
from common.cards import Chat  # noqa: E402
from common import library  # noqa: E402

FAILS, PASSES, NUM = [], [], {}
FF = os.path.expanduser('~/CraftRoot/bin/ffmpeg')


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


def _band(chat):
    b = [x for x in chat.find(name='jumpBand') if x.get('visible', True)]
    return b[0] if b else None


def click(chat, cid, name):
    """A real click on a card control. The chat keeps an opaque "Latest" band over the foot of the conversation (it
    swallows clicks there, by design): the kit's ensure_visible only knows the list's rectangle, so a control at the
    foot of a tall card could be reported visible while it sat under the band, and the click never reached it (the
    cause of "Export" and "Make this one" not taking). The control is scrolled clear of the band first."""
    chat.ensure_visible(cid)
    c = wait_for(lambda: [x for x in chat.controls(cid, name=name) if x.get('visible', True)])
    if not c:
        return False
    r = chat.ensure_visible(cid, c[0]) or c[0]
    for _ in range(8):
        r = next(iter(chat.controls(cid, name=name)), r)
        band, vp = _band(chat), chat.viewport()
        top = band['y'] if band else vp['y'] + vp['h']
        if r['y'] + r['h'] + 4 <= top and r['y'] >= vp['y']:
            break
        pill = [x for x in chat.find(name='jumpToLatest') if x.get('visible', True)]
        if band and pill and chat.messages()[-1]['id'] == cid:
            chat.click_control(pill[0])          # what the artist does: "Latest" brings the newest card clear of the band
        else:
            chat.wheel(vp['x'] + vp['w'] / 2, vp['y'] + vp['h'] / 2, dy=-1 if r['y'] + r['h'] > top else 1)
        time.sleep(0.5)
    else:
        raise AssertionError('%s stays under the band at the foot of the conversation' % name)
    chat.click_control(r)
    return True


def newest(chat, kind, after=()):
    cs = [m for m in chat.cards(kind) if m.get('id') not in after]
    return cs[-1]['id'] if cs else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--shots')
    a = ap.parse_args()
    work = scratch_dir('fix-deliver')
    for d in ('movies', 'trash', 'dl', 'pictures', 'pre', 'jobs', 'work'):
        shutil.rmtree(os.path.join(work, d), ignore_errors=True)
        os.makedirs(os.path.join(work, d))
    played = os.path.join(work, 'played.txt')
    if os.path.exists(played):
        os.remove(played)
    os.environ.setdefault('TMPDIR', work)
    inst = make_instance('fixdeliver')
    shutil.rmtree(inst.library_root, ignore_errors=True)      # this check's own libraries: the footage arrives afresh
    os.makedirs(inst.library_root, exist_ok=True)
    shutil.rmtree(os.path.join(work, 'media'), ignore_errors=True)
    inst.start(env={'KDL_DOWNLOADS': os.path.join(work, 'dl'), 'KDL_SOUND_NO_PLAY': played, 'KDL_EXPORT_ROOT': os.path.join(work, 'movies'),
                    'KDL_TRASH_DIR': os.path.join(work, 'trash'), 'KDL_PRERENDER': os.path.join(work, 'pre'), 'KDL_PICTURES': os.path.join(work, 'pictures'),
                    'KDL_EXPORT_JOBS': os.path.join(work, 'jobs'), 'KDL_EXPORT_NO_OPEN': os.path.join(work, 'opened.txt'), 'KDL_PRERENDER_IGNORE_LOAD': '1', 'KDL_EXPORT_WORK': os.path.join(work, 'work')},
               fresh_settings=True)
    try:
        chat = Chat(inst)
        lib = library.synthetic(inst, out_dir=os.path.join(work, 'media'))
        check('footage arrived (synthetic)', bool(lib), lib)
        clips = json.load(open(os.path.join(lib, 'clips.json')))
        stem = next(c['clip'] for c in clips if 'testsrc2' in c['clip'])
        stem2 = next(c['clip'] for c in clips if 'smptehd' in c['clip'])
        # ---- the size card
        box = {}

        def call_sizes():
            box['r'] = chat.tool('deliver.sizes', {'clipIds': [stem, stem2], 'frames': [720]}, actor='agent', timeout=900)
        th = threading.Thread(target=call_sizes)
        t0 = time.time()
        th.start()
        cid = wait_for(lambda: newest(chat, 'size'), timeout=20)
        th.join(900)
        log = [x[1] for x in (payload(chat, cid).get('phaseLog') or [])]
        check('size card: "measuring" first, then rows, then ready (what the card showed, in order)', log == ['measuring', 'first row', 'ready'], log)
        r = box.get('r') or {}
        NUM['size_card_filled_s'] = round(time.time() - t0, 2)
        p = payload(chat, cid)
        NUM['size_card_first_row_ms'] = p.get('firstRowMs')
        check('size card: filled with measured rows, then ready', p.get('phase') == 'ready' and len(p.get('rows') or []) >= 4, json.dumps(p)[:300])
        check('size card: the reply names rows in words for the chat', len(r.get('rows') or []) >= 4 and 'high' in r['rows'][0]['row'], r)
        check('size card: both shots measured, and said', 'all 2 shots' in (r.get('measuredOn') or '') and 'all 2 shots' in (p.get('line') or ''), r.get('measuredOn'))
        rows = wait_for(lambda: [x for x in chat.controls(cid) if str(x.get('name', '')).startswith('sizeRow')], timeout=10)
        check('size card: drawn by SizeCard', bool(rows) and len(rows) == len(p.get('rows') or []), rows)
        h0 = chat.card_eval(cid, 'card.height')
        click(chat, cid, 'sizeRow0')
        click(chat, cid, 'sizeRow%d' % (len(p['rows']) - 1))
        check('size card: two rows picked (A and B)', chat.card_eval(cid, 'card.szA') and chat.card_eval(cid, 'card.szB'))
        click(chat, cid, 'sizeCompare')
        cmp = wait_for(lambda: payload(chat, cid).get('compare'), timeout=300)
        check('compare: the two at the same moment', bool(cmp) and cmp['a']['row'] != cmp['b']['row'], json.dumps(cmp)[:300])
        dpr_ok = wait_for(lambda: chat.card_eval(cid, '(function(){ var it = card; function f(o){ if (!o) return null; if (o.objectName === "sizeImage") return o;'
                                     ' for (var i = 0; i < o.children.length; ++i) { var r = f(o.children[i]); if (r) return r } return null }'
                                     ' var im = f(card); return im && im.status === 1 && Math.abs(im.width * Screen.devicePixelRatio - im.implicitWidth) < 1.5 })()') is True or None, timeout=20)
        check('compare: shown at actual pixels (one picture pixel per screen pixel)', dpr_ok is True, dpr_ok)
        chat.card_eval(cid, 'card.szShowB = true')
        check('compare: flips to B in place', chat.card_eval(cid, 'card.szShowB') is True)
        if a.shots:
            os.makedirs(a.shots, exist_ok=True)
            chat.shot_card(cid, os.path.join(a.shots, 'size-card.png'))
        click(chat, cid, 'sizeListen')
        lis = wait_for(lambda: (payload(chat, cid).get('listen') or {}).get('files'), timeout=120)
        check('listen: the sound levels prepared from the same passage', lis and len(lis) == 4, lis)
        wait_for(lambda: not chat.card_eval(cid, 'card.pending'), timeout=60)
        chat.card_eval(cid, 'card.szPlay(3)')
        lines = wait_for(lambda: (lambda ls: ls if ls and '96k' in ls[-1] else None)(open(played).read().splitlines() if os.path.exists(played) else None),
                         timeout=20)
        check('listen: a level plays (96k)', lines and '96k' in lines[-1], lines)
        h1 = chat.card_eval(cid, 'card.height')
        # choose: 720p, sound 96k -> the export card
        r720 = next((i for i, x in enumerate(p['rows']) if x['frame'] == '720p'), None)
        before = [m['id'] for m in chat.cards('export')]
        chat.card_eval(cid, 'card.szA = "%s"' % p['rows'][r720]['id'])
        chat.card_eval(cid, 'card.szSound = 3')
        wait_for(lambda: not chat.card_eval(cid, 'card.pending'), timeout=30)
        clicked = click(chat, cid, 'sizeChoose')
        ecid = wait_for(lambda: newest(chat, 'export', before), timeout=60)
        ep = payload(chat, ecid) if ecid else {}
        check('choose: the export card for that deliverable', ep.get('preset') == 'deliver' and '720p' in (ep.get('presetWords') or ''),
              'clicked=%s state=%s interactive=%s status=%s chosen=%s %s' % (clicked, chat.card_eval(cid, 'card.cardState'), chat.card_eval(cid, 'card.interactive'), chat.card_eval(cid, 'card.szStatus'), payload(chat, cid).get('chosen'), json.dumps(ep)[:300]))
        if not ecid:
            raise SystemExit('no export card')
        sz = wait_for(lambda: (lambda s: s if s and not s.get('measuring') else None)(payload(chat, ecid).get('sizes')), timeout=120) if ecid else None
        check('export card: every choice carries its measured size', bool(sz) and all((sz.get(k) or {}).get('size') for k in ('keeping', 'sending', 'master')), sz)
        NUM['export_card_sizes_cold_ms'] = (sz or {}).get('ms')
        wait_for(lambda: payload(chat, ecid).get("phase") == "ready", timeout=120)
        click(chat, ecid, 'exportStart')
        done = wait_for(lambda: payload(chat, ecid).get('phase') in ('done', 'problem', 'failed'), timeout=600)
        ep = payload(chat, ecid)
        check('deliverable: made and checked', done and ep.get('phase') == 'done', ep.get('line'))
        made = [os.path.join(dp, f) for dp, _, fs in os.walk(os.path.join(work, 'movies')) for f in fs if f.endswith(('.mp4', '.mov')) and not f.startswith('.')]
        if made:
            pr = subprocess.run([os.path.expanduser('~/CraftRoot/bin/ffprobe'), '-v', 'error', '-show_entries', 'stream=codec_type,width,height,bit_rate', '-of', 'json', made[0]],
                                capture_output=True, text=True)
            st = json.loads(pr.stdout).get('streams', [])
            v = next((s for s in st if s['codec_type'] == 'video'), {})
            au = next((s for s in st if s['codec_type'] == 'audio'), {})
            check('deliverable: 720p picture, sound at 96k, one file', v.get('height') == 720 and 80000 <= int(au.get('bit_rate') or 0) <= 112000, json.dumps(st)[:300])
        # same as last time
        before = [m['id'] for m in chat.cards('export')]
        r = chat.tool('export.plan', {'same': True, 'clipIds': [stem]}, actor='agent', timeout=60)
        ecid2 = wait_for(lambda: newest(chat, 'export', before), timeout=30)
        check('"same as last time": the same deliverable planned again', ecid2 and payload(chat, ecid2).get('presetWords') == ep.get('presetWords'),
              json.dumps(r)[:200])
        # the export card's sizes when warm: the same shot asked twice (the first time measures it)
        before = [m['id'] for m in chat.cards('export')]
        chat.tool('export.plan', {'what': 'clips', 'clipIds': [stem]}, actor='agent', timeout=60)
        e0 = wait_for(lambda: newest(chat, 'export', before), timeout=30)
        wait_for(lambda: (lambda s: s if s and not s.get('measuring') else None)(payload(chat, e0).get('sizes')), timeout=300)
        before = [m['id'] for m in chat.cards('export')]
        t1 = time.time()
        chat.tool('export.plan', {'what': 'clips', 'clipIds': [stem]}, actor='agent', timeout=60)
        ecid3 = wait_for(lambda: newest(chat, 'export', before), timeout=30)
        sz3 = wait_for(lambda: (lambda s: s if s and not s.get('measuring') else None)(payload(chat, ecid3).get('sizes')), timeout=60)
        NUM['export_card_sizes_warm_s'] = round(time.time() - t1, 2)
        check('export card: sizes filled under 3 s when warm', bool(sz3) and NUM['export_card_sizes_warm_s'] < 3.0, NUM['export_card_sizes_warm_s'])
        texts = chat.card_eval(ecid3, 'card.exSizeOf("keeping")')
        check('export card: the size is on the choice itself', isinstance(texts, str) and 'MB' in texts or 'GB' in str(texts), texts)

        # ---- a look like a reference picture
        refp = os.path.join(work, 'pictures', 'warm reference.jpg')
        subprocess.run([FF, '-v', 'error', '-y', '-ss', '2', '-i', next(c['source_path'] for c in clips if c['clip'] == stem), '-frames:v', '1',
                        '-vf', 'eq=contrast=1.3:brightness=-0.05,colorbalance=rm=0.1:bm=-0.1', refp], check=True)
        r = chat.tool('looks.match_photo', {'words': 'the warm reference', 'clipIds': [stem]}, actor='agent', timeout=600)
        mcid = (r or {}).get('cardId')
        check('reference: offered, nothing applied', bool(mcid) and r.get('applied') is False, r)
        if mcid:
            mp = payload(chat, mcid)
            check('reference: three pictures, the same moment', set((mp.get('pictures') or {}).keys()) == {'current', 'new', 'reference'}, mp.get('pictures'))
            pics = [x for x in chat.controls(mcid) if str(x.get('name', '')).startswith('matchPicture_')]
            check('reference: drawn by MatchPhotoCard', len(pics) == 3, pics)
            if a.shots:
                chat.shot_card(mcid, os.path.join(a.shots, 'match-card.png'))
            tl = [c for c in chat.sequence().get('clips', []) if c.get('file', '').startswith(stem) and c.get('track', '').startswith('V')]
            g0 = [inst.call('grade.get', {'clipId': c['id']})['grades'][0] for c in tl]
            check('reference: before, the shot has no such look', tl and not any('like' in json.dumps(g.get('grade') or {}) for g in g0), g0)
            click(chat, mcid, 'matchUse')
            applied = wait_for(lambda: payload(chat, mcid).get('applied'), timeout=180)
            g1 = wait_for(lambda: (lambda gs: gs if all('like-the-picture' in json.dumps(g) for g in gs) else None)(
                [inst.call('grade.get', {'clipId': c['id']})['grades'][0] for c in tl]), timeout=60)
            check('reference: "Use this look" gives the shots the look', bool(applied) and bool(g1), json.dumps(g1 or payload(chat, mcid))[:300])
            chat.undo()
            g2 = wait_for(lambda: (lambda gs: gs if not any('like-the-picture' in json.dumps(g) for g in gs) else None)(
                [inst.call('grade.get', {'clipId': c['id']})['grades'][0] for c in tl]), timeout=30)
            check('reference: one undo step brings the previous look back', bool(g2) and [g.get('graded') for g in g2] == [g.get('graded') for g in g0],
                  json.dumps(g2)[:300])
        # ---- background preparation
        r = chat.tool('prerender.start', {}, actor='agent', timeout=60)
        check('background: starts', isinstance(r, dict) and 'state' in r, r)
        for _ in range(8):
            try:
                inst.call('monitor.seek', {'frame': 10 + _ * 5})
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.15)
        st = chat.tool('prerender.state', {}, actor='agent')
        check('background: moving through the film pauses it, and says why', 'moving' in (st.get('pausedBecause') or '') or not st.get('running'), st)
        st = chat.tool('prerender.stop', {}, actor='agent')
        check('background: stops', st.get('stopped') and not st.get('running'), st)
        # ---- a recording arrives
        before = [m['id'] for m in chat.cards('choice')]
        rec = os.path.join(work, 'dl', 'voice memo.m4a')
        # recorded while the shot was filmed: its start time inside the shot's time (the camera file's time, as arrival keeps it)
        import datetime as dt
        src = next(c['source_path'] for c in clips if c['clip'] == stem)
        when = dt.datetime.fromtimestamp(os.path.getmtime(src) - 3, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000000Z')
        lj = json.load(open(os.path.join(lib, 'library.json')))
        facts = next((c.get('facts') or {} for c in lj.get('clips', []) if c.get('id') == stem), {})
        if facts.get('capture_local') or facts.get('creation_time_utc'):
            import deliver as DV
            when = dt.datetime.fromtimestamp(DV._iso(facts.get('capture_local') or facts.get('creation_time_utc')) + 1, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000000Z')
        subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=f=440:d=6', '-metadata', 'creation_time=' + when, '-c:a', 'aac', rec + '.tmp.m4a'], check=True)
        os.replace(rec + '.tmp.m4a', rec)
        ccid = wait_for(lambda: newest(chat, 'choice', before), timeout=30)
        cp = payload(chat, ccid) if ccid else {}
        check('arrival: a choice card offers to line it up', bool(ccid) and any((o.get('action') or {}).get('tool') == 'sound.arrived' for o in cp.get('options', [])),
              json.dumps(cp)[:300])
        check('arrival: nothing aligned before the click', not os.path.exists(os.path.join(lib, 'sound')))
        # ---- removal
        # ("the bigger one" among several is checked by agentic/dev/tooltests/deliver.py --socket, where there are several)
        if made:
            r = chat.tool('export.remove', {'name': 'shot 1'}, actor='agent')
            check('removal: the named one goes to the (test) trash', isinstance(r, dict) and r.get('removed') is True and os.listdir(os.path.join(work, 'trash')), r)
        check('size card: keeps its height through flips', h0 is not None and abs((h1 or 0) - (chat.card_eval(cid, 'card.height') or 0)) < 1.0, '%s %s' % (h0, h1))
        check('app alive', inst.running())
    finally:
        inst.stop()
        print('numbers: ' + json.dumps(NUM))
    print('\n%d passed, %d failed' % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print('  - ' + f)
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
