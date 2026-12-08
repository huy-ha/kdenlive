#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The steadied take in the running app, end to end (src/agent/README.md "Steadied export"), synthetic media only.

    KDL_BUILD=<build dir> python steadyapp.py [--keep]

Every step is a tool called through the app's socket, as the chat or the artist would:
  look     grade.set on the shot (the artist): +0.5 stop, saturation 1.2
  crop     steady.use with the artist's words ("crop up to 3 %"): a track is written for the take
  watch    shot.show: the card says the take is steadied as it will be exported, the player shows it steadied
           (showsSteadied), "As shot" switches it off and on again
  trial    steady.try (the chat agent): the worst and a typical passage through the exporter; the trial carries the shot's
           CURRENT look (its grade file = the shot's grade); the exporter's own "after" file has the look's colour
           (patches against the same frames exported here with that grade and track, and against no look)
  export   export.plan for the shot (the chat agent) says it is steadied; export.start (the artist's click) makes it;
           the made file: native exporter, converted on decode (the synthetic take is 8-bit 4:2:0), its patches = the
           shot's look through the exporter, not the take as shot
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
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
import numpy as np  # noqa: E402

kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
FAILS = []
COUNT = [0]
GRADE = {'exposure': 0.5, 'saturation': 1.2}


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


def frame_rgb(path, t, w=640, h=360):
    import fastexport as fx
    r = subprocess.run([fx.FFMPEG, '-v', 'error', '-ss', '%.3f' % t, '-i', path, '-vf', 'scale=%d:%d,format=rgb48le' % (w, h),
                        '-frames:v', '1', '-f', 'rawvideo', '-'], capture_output=True)
    return np.frombuffer(r.stdout, '<u2').reshape(h, w, 3).astype(np.float64) / 64.0


def patches(img):
    h, w = img.shape[:2]
    return np.array([img[int(y * h):int(y * h) + 24, int(x * w):int(x * w) + 24].reshape(-1, 3).mean(0)
                     for x in (0.2, 0.45, 0.7) for y in (0.25, 0.6)])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    work = scratch_dir('fix-steadyapp')
    for d in ('steady', 'scrub', 'movies', 'jobs', 'exportwork', 'prerender', 'ref'):
        shutil.rmtree(os.path.join(work, d), ignore_errors=True)
    env = {'KDL_SCRUB_CACHE': os.path.join(work, 'scrub'), 'KDL_STEADY_CACHE': os.path.join(work, 'steady'),
           'KDL_ARTIST_PREFS': os.path.join(work, 'prefs.json'), 'KDL_EXPORT_ROOT': os.path.join(work, 'movies'),
           'KDL_EXPORT_JOBS': os.path.join(work, 'jobs'), 'KDL_EXPORT_WORK': os.path.join(work, 'exportwork'),
           'KDL_PRERENDER': os.path.join(work, 'prerender'), 'KDL_EXPORT_NO_OPEN': os.path.join(work, 'opened.txt'),
           'KDL_SCRUB_AT_ARRIVAL': '0'}
    os.environ.update(env)
    inst = Instance('fix-steadyapp')
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    inst.start(env=env)
    chat = Chat(inst, 'steadyapp')
    try:
        size_window(inst, 1512, 945)
        run(chat, work)
    finally:
        if not a.keep:
            inst.stop()
    print('\n%d checks, %d failed%s' % (COUNT[0], len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return 1 if FAILS else 0


def run(chat, work):
    import fastexport as fx
    chat.clear()
    library.synthetic(chat.inst)
    seq = chat.tool('sequence.get', {'effects': False})
    vids = sorted([c for c in seq.get('clips', []) if str(c.get('track', '')).startswith('V')], key=lambda c: c['position'])
    clip = vids[0]
    caption = clip.get('name') or ''

    # ---------------------------------------------------------------- look + crop
    chat.tool('grade.set', {'clipId': clip['id'], 'grade': dict(GRADE)}, actor='user')
    r0 = chat.tool('shot.show', {'shot': caption}, actor='agent')
    take = payload(chat, r0.get('cardId')).get('source') or ''
    check('look: the shot has its look, its take is known', bool(take) and payload(chat, r0.get('cardId')).get('look') == 'with its look', take and os.path.basename(take))
    t0 = time.time()
    u = chat.tool('steady.use', {'take': take, 'maxCrop': 3, 'words': 'crop up to 3 %'}, actor='user', timeout=300)
    check('crop: steady.use with the artist\'s words records the crop and writes the track', 'steadied within' in (u.get('text') or ''),
          '%s (%.1f s)' % (u.get('text'), time.time() - t0))
    st = chat.tool('steady.state', {'take': take})
    entry = next(iter((st.get('takes') or {}).values()), {})
    track = entry.get('track') or ''
    check('crop: the take\'s track exists', bool(track) and os.path.exists(track), entry)

    # ---------------------------------------------------------------- watch
    r = chat.tool('shot.show', {'shot': caption}, actor='agent')
    cid = r.get('cardId')
    p = payload(chat, cid)
    check('watch: shot.show carries the steadying and says so in film words', r.get('steadied') is True and (p.get('steady') or {}).get('track') == track
          and 'steadied as it will be exported' in (r.get('text') or ''), (r.get('text'), p.get('steady')))
    chat.ensure_visible(cid)
    shown = wait_for(lambda: chat.card_eval(cid, 'card.shPlayer.showsSteadied && card.shPlayer.engine.ready'), 60, 0.5)
    check('watch: the player shows it steadied', bool(shown), chat.card_eval(cid, 'card.shPlayer.status'))
    btn = [x for x in chat.controls(cid, name='shotSteadied') if x.get('visible', True)]
    if btn:
        chat.click_control(btn[0])
        off = wait_for(lambda: chat.card_eval(cid, '!card.shPlayer.showsSteadied'), 5)
        btn = [x for x in chat.controls(cid, name='shotSteadied') if x.get('visible', True)]
        chat.click_control(btn[0])
        on = wait_for(lambda: chat.card_eval(cid, 'card.shPlayer.showsSteadied'), 5)
        check('watch: "As shot" switches it off, "Steadied" on again', bool(off) and bool(on), (off, on))
    else:
        check('watch: the As shot / Steadied button is there', False)

    # ---------------------------------------------------------------- trial
    t0 = time.time()
    tr = chat.tool('steady.try', {'take': take}, actor='agent', timeout=900)
    took = time.time() - t0
    ps = tr.get('passages') or []
    check('trial: steady.try makes the worst and a typical passage through the exporter', len(ps) >= 1 and all(os.path.exists(x.get('after', [''])[0]) for x in ps),
          '%d passages in %.1f s; %s' % (len(ps), took, tr.get('engine')))
    gfile = os.path.join(os.path.dirname(ps[0]['before']), 'grade.json') if ps else ''
    g = json.load(open(gfile)) if gfile and os.path.exists(gfile) else {}
    check('trial: it carries the shot\'s current look', abs(g.get('exposure', 0) - 0.5) < 1e-6 and abs(g.get('saturation', 0) - 1.2) < 1e-6, g)
    if ps:
        x = ps[0]
        after = x['after'][0]
        mid = (x['to'] - x['from']) / 2.0
        base = {'ss': x['from'], 't': x['to'] - x['from'], 'cache': False, 'record': False, 'verify': False, 'size_book': False,
                'work': os.path.join(work, 'ref')}
        info = fx.probe(take)
        if info['width'] > 1920:
            base['size'] = (1920, int(round(1920 * info['height'] / info['width'] / 2)) * 2)
        tp = os.path.join(os.path.dirname(after), 'trial-%g-fixed.kdsteady.json' % (tr.get('budgets') or [3])[0])
        ref_look = os.path.join(work, 'ref', 'look.mov')
        ref_none = os.path.join(work, 'ref', 'none.mov')
        os.makedirs(os.path.dirname(ref_look), exist_ok=True)
        fx.run(fx.plan_clip(take, g, options=dict(base, stab=tp)), ref_look)
        fx.run(fx.plan_clip(take, {}, options=dict(base, stab=tp)), ref_none)
        pa, pl_, pn = patches(frame_rgb(after, mid)), patches(frame_rgb(ref_look, mid)), patches(frame_rgb(ref_none, mid))
        d_look, d_none = float(np.max(np.abs(pa - pl_))), float(np.max(np.abs(pa - pn)))
        check('trial: the exporter\'s "after" file has the look (patches = the look through the exporter, not the take as shot)',
              d_look <= 3.0 and d_none > 20, 'worst patch: %.2f codes from the look, %.1f from no look (10-bit)' % (d_look, d_none))

    # ---------------------------------------------------------------- export, end to end
    r = chat.tool('export.plan', {'what': 'clips', 'clipIds': [take]}, actor='agent')
    ecid = r.get('cardId')
    p = wait_for(lambda: (lambda q: q if q.get('phase') in ('ready', 'failed') else None)(payload(chat, ecid)), 300, 0.5) or {}
    check('export: the plan says the shot is steadied', p.get('phase') == 'ready' and 'is steadied' in (p.get('line') or ''), p.get('line'))
    if p.get('jobId'):
        chat.tool('export.start', {'jobId': p['jobId']}, actor='user')
        s = wait_for(lambda: (lambda q: q if q.get('state') in ('done', 'failed', 'stopped') else None)(chat.tool('export.status', {'jobId': p['jobId']})), 600, 1.0) or {}
        stf = os.path.join(s.get('dest') or '', '.export', 'state.json')
        sj = json.load(open(stf)) if os.path.exists(stf) else {}
        d = next(iter((sj.get('done') or {}).values()), {})
        made = d.get('path') or ''
        check('export: made and checked by the native exporter', s.get('state') == 'done' and d.get('ok') and d.get('engine') == 'metal'
              and os.path.exists(made), '%s; %s; engine %s' % (s.get('line'), d.get('check'), d.get('engine')))
        if made and os.path.exists(made):
            jobdir = glob.glob(os.path.join(work, 'jobs', '*', 'grades.json'))
            gj = json.load(open(jobdir[-1]))['grades'] if jobdir else {}
            gg = next(iter(gj.values()), {})
            check('export: the job carries the shot\'s current look', abs(gg.get('exposure', 0) - 0.5) < 1e-6, gg)
            tm = 1.0
            info = fx.probe(made)
            base = {'ss': 0.0, 't': 2.0, 'cache': False, 'record': False, 'verify': False, 'size_book': False, 'work': os.path.join(work, 'ref')}
            if (info['width'], info['height']) != tuple(fx.probe(take)[k] for k in ('width', 'height')):
                base['size'] = (info['width'], info['height'])
            r1, r2 = os.path.join(work, 'ref', 'exp-look.mov'), os.path.join(work, 'ref', 'exp-none.mov')
            fx.run(fx.plan_clip(take, gg, options=dict(base, stab=track)), r1)
            fx.run(fx.plan_clip(take, {}, options=dict(base, stab=track)), r2)
            pm = patches(frame_rgb(made, tm))
            d1, d2 = float(np.max(np.abs(pm - patches(frame_rgb(r1, tm))))), float(np.max(np.abs(pm - patches(frame_rgb(r2, tm)))))
            check('export: the made file has the shot\'s look and its steadying (patches)', d1 <= 3.0 and d2 > 20,
                  'worst patch: %.2f codes from the look + track through the exporter, %.1f from no look' % (d1, d2))


if __name__ == '__main__':
    sys.exit(main())
