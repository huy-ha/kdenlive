# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Checks for the crop card (README "Steadying"), with real clicks, drags and keys on a SYNTHETIC shaky take only (the
scripted camera of tooltests/steadycrop.py: calm, mild tremor, shaky, heavy, one jolt, a pan; 10-bit HEVC).

    /path/to/_venv/bin/python cropcard.py [--keep] [--shots DIR]

Instance: fix-steady (hidden), stopped at the end unless --keep.

  open     steady.plan (as the artist) posts a steady-crop card; the live solver loads the survey; the picture comes
  solver   the card's C++ solver agrees with steady.py plan (crop used, the kept rectangle at several frames, give-way
           places, marks) and solves a new crop in well under a second
  outline  the outline is the kept frame: its size is k = 1 - X/100 of the picture for X = 2, 3.5, 6 (slider keys, typed
           number), and it moves with the steadied path from frame to frame
  drag     dragging the outline sets the crop (the distance from the centre)
  marks    the strip carries one tick per mark; changing X re-marks at once (same frame)
  scrub    a real drag on the strip moves the picture; the outline stays on and follows rectAt(frame)
  keys     Right / Shift+Right step, N the next mark, W the worst moment, 1 / 2 / 3 the views, Up / Down the crop
  views    'What the audience sees' fills the picture with the kept frame; 'Only what is lost' blacks the kept frame out
  use      'Use this crop' records the artist's crop for the take (steady.use as the artist), writes the transform track;
           the agent cannot set a crop without the artist's words
  eased    [steadyrender] 'Ease out where it is calm': the C++ solver's per-frame k = steady.py's eased track, never above
           the maximum, smaller crop in the calm opening; the outline's size follows it; 'Use this crop' then writes an
           eased track
  steadied [steadyrender] the scrub player shows the chosen track steadied through the display shader (showsSteadied,
           a different picture from the one as shot)
  rolling  [steadyrender] the preview's rolling-shutter shear (rectAt rs = steady.py's track, outline sheared, the
           audience view drawn with it) on a synthetic take read out over 0.6 frame
  shots    dark screenshots at two crops and of 'only what is lost' (--shots)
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
sys.path.insert(0, os.path.join(TREE, 'agentic', 'autoedit'))
sys.path.insert(0, os.path.join(TREE, 'agentic', 'dev', 'tooltests'))
import common.instance as kit_instance  # noqa: E402
from common.instance import Instance, scratch_dir  # noqa: E402
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)
import numpy as np  # noqa: E402
import steady  # noqa: E402
import steadycrop  # noqa: E402

kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
FAILS = []
COUNT = [0]


def check(name, ok, detail=''):
    COUNT[0] += 1
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)
    return ok


def wait_for(fn, timeout=8.0, poll=0.1):
    t0, v = time.time(), None
    while time.time() - t0 < timeout:
        v = fn()
        if v:
            return v
        time.sleep(poll)
    return v


def items(chat, cid, name, hidden=False):
    return [i for i in chat.card_items(cid, hidden=hidden) if i.get('name') == name]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--shots')
    a = ap.parse_args()
    work = scratch_dir('steady')
    take = os.path.join(work, 'shaky.mp4')
    if not os.path.exists(take):
        steadycrop.make_take(take)
    env = {'KDL_SCRUB_CACHE': os.path.join(work, 'scrub'), 'KDL_STEADY_CACHE': os.path.join(work, 'steady'),
           'KDL_ARTIST_PREFS': os.path.join(work, 'prefs.json'), 'KDL_SCRUB_AT_ARRIVAL': '0'}
    os.environ.update(env)
    inst = Instance('fix-steady')
    inst.start(env=env)
    chat = Chat(inst, 'cropcard')
    try:
        run(chat, take, work, a.shots)
    finally:
        if not a.keep:
            inst.stop()
    print('\n%d checks, %d failed%s' % (COUNT[0], len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return 1 if FAILS else 0


def run(chat, take, work, shots):
    # ---------------------------------------------------------------- open
    t0 = time.time()
    r = chat.as_user('steady.plan', {'take': take, 'maxCrop': 3}, timeout=300)
    cid = r['cardId']
    check('open: steady.plan posts the card', bool(cid), '%.1f s (survey + plan), %s' % (time.time() - t0, r.get('text', '')[:120]))
    chat.ensure_visible(cid)
    ok = wait_for(lambda: chat.card_eval(cid, 'card.scPlan.loaded && card.scPlayer.engine.ready'), 20)
    check('open: solver loaded, picture shown', ok, chat.card_eval(cid, 'card.scPlayer.engine.status'))

    # ---------------------------------------------------------------- solver: C++ against Python
    sv, P, prof = steady.load(take, os.path.join(work, 'steady'))
    pl = steady.Planner(P, sv['fps'], sv['aspect'], sv.get('deliberateShare', 0))
    for X in (1.5, 3, 6):
        chat.card_eval(cid, 'card.scSetCrop(%g)' % X)
        res = pl.solve(X)
        tr = pl.track(res)
        cpp = chat.card_eval(cid, '({used: card.scPlan.cropUsed, gave: card.scPlan.gaveWay.length, marks: card.scPlan.marks.length, '
                                  'ms: card.scPlan.solveMs, r: [100, 300, 600, 900].map(function(f){var q = card.scPlan.rectAt(f); return [q.cx, q.cy, q.angle, q.k]})})')
        mk = steady.marks(sv, prof, res)
        err = max(abs(cpp['r'][i][j] - tr[f][j]) for i, f in enumerate((100, 300, 600, 900)) for j in range(4))
        check('solver %g %%: C++ = Python' % X, abs(cpp['used'] - res['cropUsed']) < 0.01 and err < 1e-4 and cpp['gave'] == len(res['gaveWay'])
              and cpp['marks'] == len(mk), 'used %.3f / %.3f, rect error %.1e, give-way %d / %d, marks %d / %d' % (
                  cpp['used'], res['cropUsed'], err, cpp['gave'], len(res['gaveWay']), cpp['marks'], len(mk)))
        check('solver %g %%: solve time' % X, cpp['ms'] < 100, '%.1f ms' % cpp['ms'])

    # ---------------------------------------------------------------- outline follows the number
    def outline():
        o = items(chat, cid, 'steadyOutline', hidden=True)
        p = items(chat, cid, 'scrubOverlays', hidden=True)
        return (o[0] if o else None), (p[0] if p else None)

    def k_measured():
        o, p = outline()
        return (o['w'] / p['w'], o['h'] / p['h']) if o and p and p['w'] > 0 else (None, None)

    # slider keys / typed number: focus the number field and type
    field = items(chat, cid, 'steadyCropField')
    chat.card_eval(cid, 'card.scSetCrop(2)')
    for X, how in ((2, 'set'), (3.5, 'typed'), (6, 'keys')):
        if how == 'typed' and field:
            f = field[0]
            chat.click(f['x'] + f['w'] / 2, f['y'] + f['h'] / 2)   # a click edits the number (a double click resets it)
            time.sleep(0.6)
            chat.key('Ctrl+A')
            chat.type('3.5')
            chat.key('Return')
            time.sleep(0.3)
        elif how == 'keys':
            pl_ = items(chat, cid, 'steadyPlayer')[0]
            chat.click(pl_['x'] + 8, pl_['y'] + 8)   # focus the player (a click in the margin, near the corner: sets a crop)
            chat.card_eval(cid, 'card.scSetCrop(5)')
            chat.key('Up')
            chat.key('Up')
            time.sleep(0.2)
        got = chat.card_eval(cid, 'card.scCrop')
        kx, ky = wait_for(lambda: k_measured() if abs(k_measured()[0] or 0) > 0 else None, 3) or (None, None)
        want = 1 - X / 100
        check('outline %s %g %%' % (how, X), abs(got - X) < 0.05 and kx and abs(kx - want) < 0.01 and abs(ky - want) < 0.01,
              'crop %.2f, outline %.3f x %.3f of the picture, want %.3f' % (got, kx or -1, ky or -1, want))

    # moves with the steadied path
    chat.card_eval(cid, 'card.scSetCrop(3)')
    pos = []
    for f in (40, 600, 780):
        chat.card_eval(cid, 'card.scPlayer.frame = %d' % f)
        time.sleep(0.25)
        o, p = outline()
        pos.append(((o['x'] + o['w'] / 2 - p['x']) / p['w'], chat.card_eval(cid, 'card.scPlan.rectAt(%d).cx' % f)))
    check('outline follows the steadied path', all(abs(a - b) < 0.01 for a, b in pos) and len({round(b, 4) for _, b in pos}) > 1,
          ', '.join('%.4f/%.4f' % ab for ab in pos))

    # ---------------------------------------------------------------- drag the outline
    o, p = outline()
    cx, cy = p['x'] + p['w'] / 2, p['y'] + p['h'] / 2
    chat.drag(cx + p['w'] * 0.30, cy, cx + p['w'] * 0.46, cy, steps=8)
    got = chat.card_eval(cid, 'card.scCrop')
    check('drag the outline sets the crop', 5 <= got <= 10, 'crop %.1f %% after dragging to 92 %% of the half width' % got)

    # ---------------------------------------------------------------- marks, re-marked at once
    chat.card_eval(cid, 'card.scSetCrop(1)')
    m1 = len(items(chat, cid, 'scrubMark'))
    n1 = chat.card_eval(cid, 'card.scPlan.marks.length')
    s1 = chat.card_eval(cid, 'JSON.stringify(card.scPlan.marks)')
    t = time.time()
    chat.card_eval(cid, 'card.scSetCrop(6)')
    m2 = len(items(chat, cid, 'scrubMark'))
    took = time.time() - t
    n2 = chat.card_eval(cid, 'card.scPlan.marks.length')
    s2 = chat.card_eval(cid, 'JSON.stringify(card.scPlan.marks)')
    check('marks on the strip, one per mark', m1 == n1 and m2 == n2, '1 %%: %d ticks / %d marks; 6 %%: %d / %d' % (m1, n1, m2, n2))
    check('changing the crop re-marks at once', s1 != s2 and took < 1.0, '%d -> %d marks in %.0f ms (round trip of the test socket included)' % (n1, n2, took * 1e3))
    basis = chat.card_eval(cid, 'card.scPlan.marksBasis')
    check('marks say what they are based on', 'no subject tracking' in (basis or ''), basis)

    # ---------------------------------------------------------------- scrub with the overlay on
    chat.card_eval(cid, 'card.scSetCrop(3)')
    strip = [i for i in chat.card_items(cid) if i.get('type', '').startswith('ScrubStrip') or i.get('name') == 'scrubHead']
    head = items(chat, cid, 'scrubHead')
    pl_ = items(chat, cid, 'steadyPlayer')[0]
    sy = pl_['y'] + pl_['h'] - 14
    f0 = chat.card_eval(cid, 'card.scPlayer.frame')
    chat.drag(pl_['x'] + pl_['w'] * 0.1, sy, pl_['x'] + pl_['w'] * 0.8, sy, steps=20, step_ms=16)
    f1 = chat.card_eval(cid, 'card.scPlayer.frame')
    time.sleep(0.4)
    o, p = outline()
    want = chat.card_eval(cid, 'card.scPlan.rectAt(card.scPlayer.frame).cx')
    got = (o['x'] + o['w'] / 2 - p['x']) / p['w'] if o else -1
    exact = wait_for(lambda: chat.card_eval(cid, 'card.scPlayer.exact'), 3)
    dur = chat.card_eval(cid, 'card.scPlayer.duration')
    want_f = round(0.8 * dur * 24)
    check('scrub on the strip moves the picture', abs(f1 - want_f) <= 24 and f1 != f0, 'frame %d -> %d (pointer at 80 %% of the strip: %d)' % (f0, f1, want_f))
    check('the outline stays on while scrubbing and follows', o is not None and abs(got - want) < 0.01, 'cx %.4f vs %.4f' % (got, want))
    check('exact frame at rest', exact, chat.card_eval(cid, 'card.scPlayer.engine.stats'))

    # ---------------------------------------------------------------- keys
    chat.click(pl_['x'] + pl_['w'] / 2, sy)   # focus (a click on the strip)
    f = chat.card_eval(cid, 'card.scPlayer.frame')
    chat.key('Right')
    f2 = chat.card_eval(cid, 'card.scPlayer.frame')
    chat.key('Shift+Right')
    f3 = chat.card_eval(cid, 'card.scPlayer.frame')
    check('keys: Right a frame, Shift+Right a second', f2 == f + 1 and f3 == f2 + 24, '%d -> %d -> %d' % (f, f2, f3))
    chat.card_eval(cid, 'card.scPlayer.frame = 0')
    chat.key('N')
    t_n = chat.card_eval(cid, 'card.scPlayer.seconds')
    nm = chat.card_eval(cid, 'card.scPlan.nextMark(0, 1)')
    check('keys: N the next place it cuts something', nm > 0 and abs(t_n - nm) < 0.05, 'at %.2f s, next mark %.2f s' % (t_n, nm))
    chat.key('W')
    tw = chat.card_eval(cid, 'card.scPlayer.seconds')
    ww = chat.card_eval(cid, 'card.scPlan.worst.t')
    check('keys: W the worst moment', abs(tw - ww) < 0.05, '%.2f / %.2f s' % (tw, ww))
    c0 = chat.card_eval(cid, 'card.scCrop')
    chat.key('Up')
    c1 = chat.card_eval(cid, 'card.scCrop')
    chat.key('Down')
    check('keys: Up / Down the crop', abs(c1 - c0 - 0.5) < 0.01 and abs(chat.card_eval(cid, 'card.scCrop') - c0) < 0.01, '%.1f -> %.1f' % (c0, c1))

    # ---------------------------------------------------------------- views
    chat.key('2')
    aud = items(chat, cid, 'steadyAudience')
    check('view 2: what the audience sees (filled)', chat.card_eval(cid, 'card.scView') == 1 and aud and aud[0]['w'] > 0,
          aud[0] if aud else 'none')
    chat.key('3')
    check('view 3: only what is lost', chat.card_eval(cid, 'card.scView') == 2)
    chat.key('1')

    # ---------------------------------------------------------------- screenshots (dark)
    if shots:
        os.makedirs(shots, exist_ok=True)
        chat.card_eval(cid, 'card.scSeek(card.scPlan.worst.t)')
        for X, view, name in ((2, 0, 'crop-2pct.png'), (6, 0, 'crop-6pct.png'), (6, 2, 'only-what-is-lost-6pct.png'), (6, 1, 'audience-6pct.png')):
            chat.card_eval(cid, 'card.scSetCrop(%g)' % X)
            chat.card_eval(cid, 'card.scSetView(%d)' % view)
            wait_for(lambda: chat.card_eval(cid, 'card.scPlayer.exact'), 3)
            time.sleep(0.4)
            chat.shot_card(cid, os.path.join(shots, name))
        chat.card_eval(cid, 'card.scSetView(0)')
        check('screenshots written', all(os.path.exists(os.path.join(shots, n)) for n in ('crop-2pct.png', 'crop-6pct.png', 'only-what-is-lost-6pct.png')), shots)

    # ---------------------------------------------------------------- use
    refused = None
    try:
        chat.tool('steady.use', {'take': take, 'maxCrop': 4, 'words': 'I think 4 % is right'}, actor='agent')
    except Exception as e:  # noqa: BLE001
        refused = str(e)
    check('the agent cannot choose a crop by itself', refused and 'artist' in refused, (refused or 'accepted')[:120])
    chat.card_eval(cid, 'card.scSetCrop(2.5)')
    btn = items(chat, cid, 'steadyUse')
    if btn:
        chat.ensure_visible(cid, item=btn[0])
        btn = items(chat, cid, 'steadyUse')
        chat.click(btn[0]['x'] + btn[0]['w'] / 2, btn[0]['y'] + btn[0]['h'] / 2)
    used = wait_for(lambda: (chat.message(cid) or {}).get('payload', {}).get('used'), 30)
    st = chat.tool('steady.state', {'take': take})
    takes = st.get('takes') or {}
    entry = next(iter(takes.values()), {}) if takes else {}
    trk = entry.get('track')
    okt = False
    if trk and os.path.exists(trk):
        with open(trk) as fh:
            j = json.load(fh)
        okt = j['format'] == 'kdenlive-steady-track' and abs(j['maxCrop'] - 2.5) < 1e-6 and len(j['frames']) == sv['frames']
    check('Use this crop: recorded for the take, track written', used and used.get('maxCrop') == 2.5 and okt,
          'payload.used %s; state %s' % (used, {k: entry.get(k) for k in ('maxCrop', 'cropUsed', 'said')}))

    # ---------------------------------------------------------------- [steadyrender] eased zoom
    chat.card_eval(cid, 'card.scSetCrop(3)')
    zs = items(chat, cid, 'steadyZoom')
    if zs:
        chat.ensure_visible(cid, item=zs[0])
        zs = items(chat, cid, 'steadyZoom')
        z = zs[0]
        chat.click(z['x'] + z['w'] * 0.75, z['y'] + z['h'] / 2)      # the second choice: ease out where it is calm
        time.sleep(0.3)
    zoom = chat.card_eval(cid, 'card.scZoom + "/" + card.scPlan.zoom')
    res = pl.solve(3)
    tre = pl.track(res, 'eased')
    frames = (30, 100, 300, 600, 900)
    ks = chat.card_eval(cid, '[%s].map(function(f){return card.scPlan.rectAt(f).k})' % ','.join(str(f) for f in frames))
    err = max(abs(ks[i] - tre[f][3]) for i, f in enumerate(frames)) if ks else 1
    check('eased: the click chooses it; C++ k per frame = Python', zoom == 'eased/eased' and err < 1e-4,
          '%s; k %s vs %s' % (zoom, [round(k, 4) for k in ks or []], [round(float(tre[f][3]), 4) for f in frames]))
    kmin = min(ks) if ks else 0
    check('eased: never above the maximum, more kept where calm', kmin >= 0.97 - 1e-9 and tre[30][3] > tre[600][3] - 1e-9 and tre[30][3] > 0.97 + 1e-3,
          'k at 1.25 s %.4f (calm), at 25 s %.4f; kept more on average %.2f %%' % (tre[30][3], tre[600][3], chat.card_eval(cid, 'card.scPlan.keptMore')))
    chat.card_eval(cid, 'card.scPlayer.frame = 30')
    time.sleep(0.3)
    kx, _ = k_measured()
    check('eased: the outline follows the eased crop', kx and abs(kx - tre[30][3]) < 0.01, 'outline %.4f, k %.4f' % (kx or -1, tre[30][3]))
    btn = items(chat, cid, 'steadyUse')
    if btn:
        chat.ensure_visible(cid, item=btn[0])
        btn = items(chat, cid, 'steadyUse')
        chat.click(btn[0]['x'] + btn[0]['w'] / 2, btn[0]['y'] + btn[0]['h'] / 2)
    wait_for(lambda: ((chat.message(cid) or {}).get('payload', {}).get('used') or {}).get('zoom') == 'eased', 30)
    st = chat.tool('steady.state', {'take': take})
    entry = next(iter((st.get('takes') or {}).values()), {})
    jt = json.load(open(entry['track'])) if entry.get('track') and os.path.exists(entry['track']) else {}
    check('eased: Use this crop writes an eased track', jt.get('zoom') == 'eased' and entry.get('zoom') == 'eased'
          and min(f[3] for f in jt['frames']) >= 0.97 - 1e-6, 'state zoom %s, track zoom %s' % (entry.get('zoom'), jt.get('zoom')))

    # ---------------------------------------------------------------- [steadyrender] the player shows it steadied
    chat.card_eval(cid, 'card.scSetView(0)')
    chat.card_eval(cid, 'card.scSeek(card.scPlan.worst.t)')
    wait_for(lambda: chat.card_eval(cid, 'card.scPlayer.exact'), 3)
    pic = os.path.join(work, 'as-shot.png')
    chat.shot_card(cid, pic)
    chat.card_eval(cid, 'card.scPlayer.steadyFile = %s' % json.dumps(entry.get('track', '')))
    shown = wait_for(lambda: chat.card_eval(cid, 'card.scPlayer.showsSteadied'), 5)
    time.sleep(0.4)
    pic2 = os.path.join(work, 'steadied.png')
    chat.shot_card(cid, pic2)
    diff = -1
    try:
        from PIL import Image
        a_ = np.asarray(Image.open(pic).convert('L'), np.float32)
        b_ = np.asarray(Image.open(pic2).convert('L'), np.float32)
        if a_.shape == b_.shape:
            diff = float(np.mean(np.abs(a_ - b_)))
    except Exception as e:  # noqa: BLE001
        diff = -1
        print('screenshot compare: %r' % e)
    check('steadied: the player shows the track through the display shader', shown and diff > 0.5,
          'showsSteadied %s; mean picture change %.2f levels' % (shown, diff))
    if shots:
        shutil.copy(pic2, os.path.join(shots, 'steadied-picture.png'))

    rolling(chat, work)


def rolling(chat, work):
    """[steadyrender] the card's own preview carries the rolling-shutter term: on a synthetic take read out over 0.6
    frame, rectAt(f).rs = steady.py track()'s fifth column (what the export renders), the outline is sheared by it and
    the "what the audience sees" picture is drawn through the same mapping."""
    import steadyrender as sr
    take = os.path.join(work, 'rolling.mov')
    if not os.path.exists(take):
        n = 6 * sr.FPS
        sr.make_take(take, sr.pose_rs(n), readout=0.6, w=960, h=540, pose_fn=sr.pose_rs)
    r = chat.as_user('steady.plan', {'take': take, 'maxCrop': 5}, timeout=300)
    cid = r.get('cardId')
    chat.ensure_visible(cid)
    wait_for(lambda: chat.card_eval(cid, 'card.scPlan.loaded'), 20)
    chat.card_eval(cid, 'card.scSetCrop(5)')
    sv, P, _ = steady.load(take, os.path.join(work, 'steady'))
    rsh = sv.get('rollingShutter') or {}
    T = rsh.get('readout', 0.0) if rsh.get('used') else 0.0
    pl = steady.Planner(P, sv['fps'], sv['aspect'], sv.get('deliberateShare', 0))
    tr = pl.track(pl.solve(5), 'fixed', T)
    frames = (10, 40, 70, 100, 130)
    cpp = chat.card_eval(cid, '[%s].map(function(f){return card.scPlan.rectAt(f).rs || 0})' % ','.join(str(f) for f in frames)) or []
    py = [float(tr[f][4]) if tr.shape[1] > 4 else 0.0 for f in frames]
    err = max(abs(a - b) for a, b in zip(cpp, py)) if len(cpp) == len(frames) else 1
    check('rolling shutter: the card measures the read-out and its preview shear = the export track',
          T > 0 and err < 2e-4 and max(abs(v) for v in py) > 1e-3,
          'read-out %.3f frame; rs C++ %s vs Python %s' % (T, [round(v, 5) for v in cpp], [round(v, 5) for v in py]))
    f = int(frames[int(np.argmax(np.abs(py)))])
    chat.card_eval(cid, 'card.scPlayer.frame = %d' % f)
    time.sleep(0.3)
    sh = chat.card_eval(cid, '(function(){var o=null;var find=function(it){if(it.objectName==="steadyOutline")return it;'
                             'var c=it.children||[];for(var k=0;k<c.length;++k){var x=find(c[k]);if(x)return x}return null};'
                             'o=find(card);return o ? o.parent.shear : null})()')
    want = py[frames.index(f)] * sv['aspect']
    check('rolling shutter: the outline is sheared by it', sh is not None and abs(sh - want) < 1e-3,
          'shear %s (x per y in picture units), want %.5f at frame %d' % (sh, want, f))
    chat.card_eval(cid, 'card.scSetView(1)')
    time.sleep(0.3)
    st = chat.card_eval(cid, '(function(){var find=function(it){if(it.objectName==="steadyAudience")return it;'
                             'var c=it.children||[];for(var k=0;k<c.length;++k){var x=find(c[k]);if(x)return x}return null};'
                             'var a=find(card);return a && a.stab ? a.stab.rs : null})()')
    check('rolling shutter: what the audience sees is drawn with it', st is not None and abs(st - py[frames.index(f)]) < 2e-4,
          'audience rs %s' % st)
    chat.card_eval(cid, 'card.scSetView(0)')


if __name__ == '__main__':
    sys.exit(main())
