# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Checks for the colour card fixes (fix-color), with real clicks and drags on SYNTHETIC media only.

    /path/to/_venv/bin/python colorfix.py [--only measure,bin,before,nolut,crash,repair,otherseq,kelvin,framing] [--keep] [--qml-dir <folder>]

Uses the card test kit (CARDTESTS_KIT, default ../mac-perf/agentic/dev/cardtests next to this tree) and THIS tree's
build (KDL_BUILD, default ../_build/<tree name>) and launcher (its autoedit engine). Instance: fix-color.

  measure  color-10: a pick on a patch under a look renders neutral AFTER the look (grade.measure, service level,
           synthetic patch); the technical neutral alone leaves a cast (shows what was wrong); through the baked 33-point
           table the viewer uses, the picked patch is more neutral than before (and a patch that is already neutral
           returns no_better, so nothing is applied)
  bin      color-4: ui.open_panel color with a binId opens on the clip's first use: frames (labelled middle / start /
           end, color-14), targets, the sequence's framing (frameAspect, fill); the card can edit
  before   color-7: "Before" is the grade the card opened with (equal to Graded on a fresh card, unchanged after a real
           drag), "Log" is the recorded log picture, Split shows both; the view writes nothing
  nolut    color-8: the clip's baked LUT file is moved away: grade.get says lutMissing, the opened card repairs it through
           grade.repair (no grade.set, no undo step) and says so, the viewer (monitor.frame) matches the card again, and
           one Cmd+Z does not bring the missing file back
  crash    color-8: a lut3d filter whose file was missing when it rendered is given a new file (grade.set) several times
           (MLT kept freed contexts and crashed on the next av.file change): the application stays alive
  repair   color-8: a saved document whose grade file is gone opens without a "missing files" dialog: the file is made
           again from the grade the document holds (no card, no undo step), and the viewer shows the grade
  otherseq color-4: a bin clip used only in another sequence opens in that sequence
  kelvin   a temperature beyond the slider (45, valid in the engine) reads "above 20000 K", not a six-digit number
  framing  color-9: a 1.6x anamorphic frame in a 2.39:1 sequence (payload frameAspect / fill): the picture is the box's
           aspect with no bars, a "1.6×" badge, and a real pick near the left edge maps to the cropped stored frame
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
import common.instance as kit_instance  # noqa: E402
from common.instance import Instance, scratch_dir  # noqa: E402
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)
from common import library, compare  # noqa: E402

kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')     # this tree's launcher and colour engine
FAILS = []


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)


def wait_for(fn, timeout=6.0, poll=0.15):
    t0, v = time.time(), None
    while time.time() - t0 < timeout:
        try:
            v = fn()
            if v:
                return v
        except Exception:  # noqa: BLE001
            pass
        time.sleep(poll)
    return v


def make_instance(name):
    # one home and one settings file per build: the same test run from another work tree (same name, same shared
    # scratch folder) used to wipe this run's library mid-test and leave its keep marker in this run's settings
    build = os.path.basename(os.environ['KDL_BUILD'].rstrip('/'))
    inst = Instance(name, scratch=os.path.join(os.path.dirname(scratch_dir(name)), '%s-%s' % (name, build), 'inst'))
    inst.instance = name
    inst.name = '%s-%s' % (os.path.basename(inst.build.rstrip('/')), name)
    inst.socket = '/tmp/kdl-%s.sock' % inst.name
    inst.rundir = '/tmp/kdl-%s' % inst.name
    inst.config = 'kdenlive-fork-%s-%src' % (build, name)
    inst.settings_path = os.path.expanduser('~/Library/Preferences/' + inst.config)
    return inst


def v1_clips(chat):
    return sorted([c for c in chat.tool('sequence.get', {'track': 'V1', 'effects': False}).get('clips', [])], key=lambda c: c['position'])


SCRUB_STATE = ('(function(){ function f(o){ if (!o) return null; if (o.objectName === "colorScrub") return o;'
               ' for (var i = 0; i < o.children.length; ++i) { var r = f(o.children[i]); if (r) return r } return null }'
               ' var s = f(card); return s ? {source: s.source, seconds: s.seconds, position: s.position, shown: s.shownFrame, exact: s.exact,'
               ' ready: s.ready, status: s.status} : null })()')


def big_frame(chat, cid):
    fr = chat.controls(cid, type='GradedFrame')
    return max(fr, key=lambda e: e['w'] * e['h'])


def shot_big(chat, cid, path):
    """The card's big picture, scrolled fully into the list first and clear of the floating "Latest" / "new message"
    button at the list's foot (a larger window gives the card room to sit partly out of sight)."""
    chat.ensure_visible(cid, item=big_frame(chat, cid), margin=56)
    return chat.shot_card(cid, path, item=big_frame(chat, cid), pad=0)


def seg_click(chat, cid, index, n=4):
    seg = [x for x in chat.controls(cid, type='Segmented') if x['w'] > 100][-1]
    seg = chat.ensure_visible(cid, item=seg, margin=56) or seg
    chat.click(seg['x'] + seg['w'] * (2 * index + 1) / (2 * n), seg.cy)
    time.sleep(0.9)


def gset_calls(chat, s0):
    return chat.trace(type='tool.call', since_seq=s0, where=lambda e: e.get('tool') == 'grade.set')


# ------------------------------------------------------------------------------------------------------------ measure
def sec_measure():
    import numpy as np
    sys.path.insert(0, os.path.join(TREE, 'agentic', 'autoedit'))
    import service
    import colorsci as cs
    from PIL import Image
    out = os.path.join(SCRATCH, 'measure')
    os.makedirs(out, exist_ok=True)
    img = np.full((90, 160, 3), [0.45, 0.43, 0.40])
    img[30:60, 60:100] = [0.62, 0.60, 0.555]            # a warm near-white card on grey (log code values)
    path = os.path.join(out, 'synthetic-card.png')
    Image.fromarray((img * 255).astype(np.uint8)).save(path)
    rect = [0.4, 0.36, 0.2, 0.28]
    patch = service._patch(np.asarray(Image.open(path).convert('RGB'), dtype=np.float64) / 255, rect)

    def spread(g):
        o = cs.grade_transform(patch, g).mean(0) * 255
        return float(np.ptp(o))
    for look in (None, 'sunlit-olive', 'filmic-soft', 'warm-pastel'):
        g = {'version': 2, 'exposure': 0.3}
        if look:
            g['look'] = {'name': look, 'strength': 1.0}
        r = service.measure(path, rect, g)
        through = spread(dict(g, neutral=r['neutral'], temp=0, tint=0))
        tech = spread(dict(g, neutral=r.get('neutral_technical', r['neutral']), temp=0, tint=0))
        # the analytic model and the 33-point table differ by a few / 255 under a strong look; the pick is solved on the
        # table (what the viewer shows), so the model is only required to beat the technical neutral
        check('measure (color-10): look %s: in the colour model the pick beats the technical neutral (spread %.2f / 255; technical alone: %.1f)'
              % (look, through, tech), through < max(1.0, tech), r.get('neutral_through_error'))
        lut_after = service._lut_spread(patch, dict(g, neutral=r['neutral'], temp=0, tint=0))
        check('measure: look %s: through the baked table the viewer uses, the patch is neutral (%.2f / 255, before %.2f)'
              % (look, lut_after, r.get('spread_before', -1)), lut_after < 1.0 and lut_after <= r.get('spread_before', 99), r.get('no_better'))
    # an area that is already neutral in the picture: the pick returns no_better (the card applies nothing)
    g = {'version': 2, 'exposure': 0.3}
    r = service.measure(path, rect, g)
    g2 = dict(g, neutral=r['neutral'], temp=0, tint=0)
    r2 = service.measure(path, rect, g2)
    check('measure: a pick on an area that is already neutral returns no_better', r2.get('no_better') is True,
          (r2.get('spread_before'), r2.get('spread_after')))


# ---------------------------------------------------------------------------------------------------------------- bin
def sec_bin(chat):
    v1 = v1_clips(chat)
    clip = v1[1]
    r = chat.inst.call_raw('ui.open_panel', {'panel': 'color', 'binId': str(clip['bin'])}, ctx={'actor': 'agent'})
    check('bin (color-4): ui.open_panel color with a binId is accepted', r.get('ok'), r.get('error'))
    if not r.get('ok'):
        return
    cid = r['result']['cardId']
    chat.wait_complete(cid, timeout=30)
    p = chat.message(cid)['payload']
    check('bin: the card opened on the first use of the bin clip', p.get('clipId') == clip['id'] or p.get('clipId') == min(
        (c['id'] for c in v1 if c['bin'] == clip['bin']), default=-1), p.get('clipId'))
    check('bin: payload has frames, targets and the framing', bool(p.get('frames')) and bool(p.get('targets')) and p.get('frameAspect', 0) > 1
          and 'fill' in p, sorted(p.keys()))
    check('bin: the frames say where they are (color-14)', [f.get('where') for f in p.get('frames', [])][:1] == ['middle'],
          [f.get('where') for f in p.get('frames', [])])
    can = wait_for(lambda: chat.card_eval(cid, 'card.canEdit') is True, 8)
    check('bin: the card can be edited (no endless "Extracting frames")', bool(can))
    texts = chat.texts(chat.card_items(cid))
    check('bin: no "Extracting frames"', not any('Extracting' in t for t in texts))
    chat.shot_card(cid, os.path.join(SCRATCH, 'bin-card.png'))
    r = chat.inst.call_raw('ui.open_panel', {'panel': 'color', 'binId': '999999'}, ctx={'actor': 'agent'})
    check('bin: an unknown bin id is refused in words', not r.get('ok') and 'bin' in (r.get('error') or ''), r.get('error'))


# ---------------------------------------------------------------------------------------------------------------- before
def sec_before(chat):
    clip = v1_clips(chat)[2]
    cid = chat.open_panel('color', clipId=clip['id'])
    chat.wait_complete(cid, timeout=30)
    time.sleep(2.0)
    chat.ensure_visible(cid)
    big = big_frame(chat, cid)
    g0 = shot_big(chat, cid, os.path.join(SCRATCH, 'before-graded0.png'))['path']
    seg_click(chat, cid, 2)
    check('before (color-7): the third segment is "Before"', chat.card_eval(cid, 'card.compare') == 'before', chat.card_eval(cid, 'card.compare'))
    b0 = shot_big(chat, cid, os.path.join(SCRATCH, 'before-before0.png'))['path']
    d = compare.diff(b0, g0)
    check('before: on a fresh card Before looks like Graded (mae %.2f)' % d['mae'], d['mae'] < 1.0, d['mean_delta'])
    seg_click(chat, cid, 3)
    l0 = shot_big(chat, cid, os.path.join(SCRATCH, 'before-log.png'))['path']
    d = compare.diff(l0, g0)
    check('before: "Log" is the recorded log picture, not the grade (mae %.1f)' % d['mae'], chat.card_eval(cid, 'card.compare') == 'log' and d['mae'] > 2, d['mean_delta'])
    seg_click(chat, cid, 0)
    s0 = chat.trace_seq()
    sat = [x for x in chat.controls(cid, type='Slider') if x.get('label') == 'Saturation'][0]
    chat.ensure_visible(cid, item=sat, margin=56)   # clear of the floating "Latest" button at the foot of the list
    sat = [x for x in chat.controls(cid, type='Slider') if x.get('label') == 'Saturation'][0]
    chat.drag_control(sat, dx=-120, steps=20)
    time.sleep(1.5)
    check('before: the drag saved one grade.set', len(gset_calls(chat, s0)) == 1, len(gset_calls(chat, s0)))
    chat.ensure_visible(cid, item=big_frame(chat, cid))
    big = big_frame(chat, cid)
    g1 = shot_big(chat, cid, os.path.join(SCRATCH, 'before-graded1.png'))['path']
    s1 = chat.trace_seq()
    seg_click(chat, cid, 2)
    b1 = shot_big(chat, cid, os.path.join(SCRATCH, 'before-before1.png'))['path']
    d1, d2 = compare.diff(b1, g1), compare.diff(b1, g0)
    check('before: after the drag Before differs from Graded (mae %.1f)' % d1['mae'], d1['mae'] > 1.0)
    check('before: ... and is still the picture at opening (mae %.2f)' % d2['mae'], d2['mae'] < 1.0, d2['mean_delta'])
    seg_click(chat, cid, 1)
    shot_big(chat, cid, os.path.join(SCRATCH, 'before-split.png'))
    check('before: Split shown', chat.card_eval(cid, 'card.compare') == 'split')
    seg_click(chat, cid, 0)
    check('before: switching the view writes nothing', not gset_calls(chat, s1))
    chat.undo()


# ---------------------------------------------------------------------------------------------------------------- nolut
def sec_nolut(chat):
    clip = v1_clips(chat)[3]
    seq = chat.sequence()
    chat.as_user('grade.set', {'clipIds': [clip['id']], 'grade': {'exposure': 0.4, 'temp': 6}, 'merge': True})
    st = chat.tool('grade.get', {'clipId': clip['id']})['grades'][0]
    lut = st.get('lut')
    if not lut or not os.path.exists(lut):
        check('nolut: the clip has a baked LUT to move away', False, st)
        return
    os.rename(lut, lut + '.moved')
    try:
        st = chat.tool('grade.get', {'clipId': clip['id']})['grades'][0]
        check('nolut (color-8): grade.get says lutMissing', st.get('lutMissing') is True, {k: st.get(k) for k in ('lutMissing', 'lutOutdated')})
        n_before = chat.undo_stack().get('count')
        s0 = chat.trace_seq()
        cid = chat.open_panel('color', clipId=clip['id'])
        chat.wait_complete(cid, timeout=30)
        # the sentence speaks film since 98986c5f6b ("... The grade is back."; it said "the picture file was made again")
        note = wait_for(lambda: 'grade is back' in (chat.card_eval(cid, 'card.lutNote') or ''), 10)
        check('nolut: the card says the grade is back', bool(note), chat.card_eval(cid, 'card.lutNote'))
        calls = gset_calls(chat, s0)
        check('nolut: no grade.set (a repair is not an edit)', len(calls) == 0, [c.get('args', {}).get('label') for c in calls])
        reps = chat.trace(type='tool.call', since_seq=s0, where=lambda e: e.get('tool') == 'grade.repair')
        check('nolut: through grade.repair', len(reps) >= 1, len(reps))
        st = chat.tool('grade.get', {'clipId': clip['id']})['grades'][0]
        check('nolut: the clip now points at an existing LUT file', st.get('lut') and os.path.exists(st['lut']) and not st.get('lutMissing'), st.get('lut'))
        chat.ensure_visible(cid)
        texts = chat.texts(chat.card_items(cid))
        check('nolut: the note is shown in the card', any('grade is back' in t for t in texts))
        big = big_frame(chat, cid)
        # [scrub] the card's picture comes from the scrub engine once it has the exact frame of the still's moment
        sc = wait_for(lambda: (lambda v: v if v and v.get('exact') else None)(chat.card_eval(cid, SCRUB_STATE)), 20)
        print('     scrub engine: %s; still at %s s' % (sc, chat.card_eval(cid, 'card.frame.time')))
        card = shot_big(chat, cid, os.path.join(SCRATCH, 'nolut-card.png'))['path']
        src = chat.card_eval(cid, 'card.frame.src') or ''
        # the card's still is a cached frame; its time is the moment it shows (the library's times, README 32.6), and the
        # viewer picks the cached frame nearest a time: ask it at that moment (no longer file N = N - 1 s)
        ft = chat.card_eval(cid, 'card.frame.time')
        n = float(ft) if ft is not None else (int(os.path.basename(src).split('.')[0]) - 1 if src else 0)
        t = (clip['position'] - clip['in']) / seq['fps'] + n
        t = max(t, clip['position'] / seq['fps'])
        # the viewer's frame at the card picture's own size (a test pattern scaled down by different amounts differs in
        # its mean by aliasing alone; the chat window's short list makes the card's picture smaller than 960)
        from PIL import Image
        cw, ch = Image.open(card).size
        mf = chat.tool('monitor.frame', {'position': '%.3fs' % t, 'quality': 'fast', 'width': min(960, cw),
                                         'path': os.path.join(SCRATCH, 'nolut-monitor.png')}, timeout=90)
        # the top 85 % of both pictures: the card draws its clip label over the picture's bottom-left corner
        mw, mh = Image.open(mf['path']).size
        # inside the card's 1 px frame edge (it weighs more on a smaller picture): 2 % in from the sides and the top
        ia, ib = (int(cw * 0.02), int(ch * 0.02)), (int(mw * 0.02), int(mh * 0.02))
        d = compare.diff(card, mf['path'], a_box=(ia[0], ia[1], cw - ia[0], int(ch * 0.85)), b_box=(ib[0], ib[1], mw - ib[0], int(mh * 0.85)))
        check('nolut: the viewer matches the card (mean delta %s)' % d['mean_delta'], max(abs(x) for x in d['mean_delta']) <= 2.5)
        chat.shot_card(cid, os.path.join(SCRATCH, 'nolut-card-full.png'))
        # the repair is no undo step: the stack holds only the test's own grade, and one Cmd+Z (a real key press) undoes THAT
        stack = chat.undo_stack()
        check('nolut: the repair added no undo step', stack.get('count') == n_before, (n_before, stack.get('commands')))
        chat.undo()          # the Edit > Undo action (a Cmd+Z sent to the chat view does not always reach it)
        time.sleep(1.5)
        st = chat.tool('grade.get', {'clipId': clip['id']})['grades'][0]
        check('nolut: one undo undid the test\'s own grade, not the repair', not st.get('graded') or (st.get('grade') or {}).get('exposure') != 0.4, st.get('grade'))
    finally:
        if os.path.exists(lut + '.moved') and not os.path.exists(lut):
            os.rename(lut + '.moved', lut)


# ---------------------------------------------------------------------------------------------------------------- crash
def sec_crash(chat):
    clip = v1_clips(chat)[4 % len(v1_clips(chat))]
    seq = chat.sequence()
    t = '%.3fs' % ((clip['position'] + 2) / seq['fps'])
    g0 = {'exposure': 0.5, 'saturation': 0.6}
    chat.as_user('grade.set', {'clipIds': [clip['id']], 'grade': g0})
    base = chat.tool('monitor.frame', {'position': t, 'quality': 'full', 'width': 480, 'path': os.path.join(SCRATCH, 'crash-base.png')}, timeout=90)
    for i in range(4):
        chat.as_user('grade.set', {'clipIds': [clip['id']], 'grade': {'exposure': 0.1 * (i + 1)}, 'merge': True})
        st = chat.tool('grade.get', {'clipId': clip['id']})['grades'][0]
        lut = st.get('lut')
        if not lut or not os.path.exists(lut):
            check('crash: the clip has a LUT file', False, st)
            return
        os.rename(lut, lut + '.moved')
        try:
            # the viewer renders the clip with the file gone: lut3d's graph fails to build
            chat.tool('monitor.frame', {'position': t, 'quality': 'full', 'width': 480, 'path': os.path.join(SCRATCH, 'crash-%d.png' % i)}, timeout=90)
            chat.tool('monitor.seek', {'position': t})
            time.sleep(0.8)
            # a new grade: a new file on that filter
            chat.as_user('grade.set', {'clipIds': [clip['id']], 'grade': {'exposure': -0.2 - 0.1 * i}, 'merge': True})
            time.sleep(0.5)
            chat.tool('monitor.frame', {'position': t, 'quality': 'full', 'width': 480, 'path': os.path.join(SCRATCH, 'crash-after-%d.png' % i)}, timeout=90)
        finally:
            if os.path.exists(lut + '.moved') and not os.path.exists(lut):
                os.rename(lut + '.moved', lut)
        if chat.inst.crashed():
            break
    check('crash (color-8): a failed lut3d filter given new files 4 times: the application is alive', not chat.inst.crashed(),
          (chat.inst.crashed() or {}).get('reason'))
    # the same grade as at the start (its file exists): the rebuilt filter shows exactly the picture it showed then
    chat.as_user('grade.set', {'clipIds': [clip['id']], 'grade': g0})
    a = chat.tool('monitor.frame', {'position': t, 'quality': 'full', 'width': 480, 'path': os.path.join(SCRATCH, 'crash-final.png')}, timeout=90)
    d = compare.diff(a['path'], base['path'])
    check('crash: after the failures the viewer shows the grade again (same as before them, mean delta %s)' % d['mean_delta'],
          max(abs(x) for x in d['mean_delta']) <= 1.0)


# ---------------------------------------------------------------------------------------------------------------- repair
def sec_repair(chat):
    """No card: the file goes missing in a saved document; on opening it again the application repairs it."""
    clip = v1_clips(chat)[0]
    chat.as_user('grade.set', {'clipIds': [clip['id']], 'grade': {'exposure': 0.25, 'saturation': 1.2}, 'merge': True})
    st = chat.tool('grade.get', {'clipId': clip['id']})['grades'][0]
    lut = st.get('lut')
    pos = '%.3fs' % ((clip['position'] + 2) / chat.sequence()['fps'])
    base = chat.tool('monitor.frame', {'position': pos, 'quality': 'full', 'width': 480, 'path': os.path.join(SCRATCH, 'repair-base.png')}, timeout=90)
    path = os.path.join(LIB, 'repair-check.kdenlive')
    chat.tool('project.save', {'path': path}, timeout=60)
    lut = chat.tool('grade.get', {'clipId': clip['id']})['grades'][0].get('lut')
    other = [d['path'] for d in chat.inst.call('project', {}).get('library', {}).get('documents', []) if d.get('path') != path]
    if other:      # leave it, so that opening it again really loads it
        chat.tool('project.open', {'path': other[0]}, timeout=120)
        time.sleep(2)
    if not lut or not os.path.exists(lut):
        check('repair: a saved document with a graded clip', False, lut)
        return
    os.rename(lut, lut + '.moved')
    try:
        s0 = chat.trace_seq()
        t0 = time.time()
        chat.tool('project.open', {'path': path}, timeout=60)      # a "missing files" dialog would hang this call
        check('repair (color-8): the document opens with its grade file gone, without a missing-files dialog (%.1f s)' % (time.time() - t0), True)
        wait_for(lambda: chat.inst.call('project', {}).get('path') == path and v1_clips(chat), 30)
        clip = [c for c in v1_clips(chat) if c['position'] == clip['position']][0]       # ids are new in the reloaded document
        ok = wait_for(lambda: os.path.exists(lut), 20)
        st = chat.tool('grade.get', {'clipId': clip['id']})['grades'][0]
        check('repair: the grade file was made again on opening, nothing to undo', bool(ok) and st.get('graded') and not st.get('lutMissing')
              and not chat.undo_stack().get('count'), (st.get('lut'), chat.undo_stack().get('count')))
        mf = chat.tool('monitor.frame', {'position': pos, 'quality': 'full', 'width': 480, 'path': os.path.join(SCRATCH, 'repair-open.png')}, timeout=90)
        d = compare.diff(mf['path'], base['path'])
        check('repair: the viewer shows the grade as before (exact frames, mean delta %s)' % d['mean_delta'], max(abs(x) for x in d['mean_delta']) <= 1.0)
    finally:
        if os.path.exists(lut + '.moved'):
            if os.path.exists(lut):
                os.remove(lut + '.moved')
            else:
                os.rename(lut + '.moved', lut)


# ---------------------------------------------------------------------------------------------------------------- otherseq
def sec_otherseq(chat):
    first = chat.sequence()
    clip = v1_clips(chat)[1]
    r = chat.tool('sequence.create', {'name': 'Another shoot'})
    check('otherseq: another sequence is active', chat.sequence().get('uuid') != first.get('uuid'), r)
    r = chat.inst.call_raw('ui.open_panel', {'panel': 'color', 'binId': str(clip['bin'])}, ctx={'actor': 'agent'})
    check('otherseq (color-4): a bin clip used only in another sequence opens', r.get('ok'), r.get('error'))
    if r.get('ok'):
        cid = r['result']['cardId']
        chat.wait_complete(cid, timeout=30)
        p = chat.message(cid)['payload']
        check('otherseq: the card targets the sequence that uses the clip', str(p.get('sequence', '')).strip('{}') == str(first.get('uuid', '')).strip('{}'),
              (p.get('sequence'), first.get('uuid')))
        can = wait_for(lambda: chat.card_eval(cid, 'card.canEdit') is True, 8)
        check('otherseq: the card can be edited', bool(can))
        chat.shot_card(cid, os.path.join(SCRATCH, 'otherseq-card.png'))
    chat.tool('sequence.activate', {'sequence': first.get('uuid')})


# ---------------------------------------------------------------------------------------------------------------- kelvin
def sec_kelvin(chat):
    clip = v1_clips(chat)[2]
    chat.as_user('grade.set', {'clipIds': [clip['id']], 'grade': {'temp': 45}, 'merge': True})
    cid = chat.open_panel('color', clipId=clip['id'])
    chat.wait_complete(cid, timeout=30)
    time.sleep(1.5)
    texts = chat.texts(chat.card_items(cid))
    ks = [t for t in texts if t.endswith(' K')]
    import re
    big = [t for t in ks if re.search(r'\d{6,}', t.replace(' ', ''))]
    check('kelvin: temp 45 reads "above 20000 K", no six-digit kelvin', not big and any('above 20000 K' in t for t in ks), ks)
    chat.shot_card(cid, os.path.join(SCRATCH, 'kelvin-card.png'))
    chat.remove_card(cid)
    chat.undo()


# ---------------------------------------------------------------------------------------------------------------- framing
def chart(path, w=960, h=540):
    """A squeezed test chart: coloured columns with numbers (as a 1.6x anamorphic frame is stored)."""
    from PIL import Image, ImageDraw
    im = Image.new('RGB', (w, h), (110, 110, 110))
    d = ImageDraw.Draw(im)
    cols = [(200, 60, 60), (60, 200, 60), (60, 60, 200), (200, 200, 60), (60, 200, 200), (200, 60, 200), (230, 230, 230), (150, 90, 40)]   # no dark column: it would read as a bar
    for i, c in enumerate(cols):
        d.rectangle([i * w // 8, 0, (i + 1) * w // 8 - 1, h - 1], fill=c)
        d.text((i * w // 8 + 10, h // 2), str(i), fill=(0, 0, 0))
    im.save(path)


def sec_framing(chat):
    path = os.path.join(LIB, 'anamorphic-chart.png')      # inside the library: a card may only show the library's files
    chart(path)
    payload = {'title': 'Colour', 'frames': [{'src': path, 'label': 'chart', 'where': 'middle', 'pixelAspect': 1.6, 'clipId': 1}],
               'frameAspect': 2.39, 'fill': True, 'grade': {'version': 2}, 'base': {'version': 2}, 'tools': ['grade.get', 'grade.measure']}
    cid = chat.post_card('color', payload)
    chat.wait_complete(cid, timeout=30)
    chat.ensure_visible(cid)
    time.sleep(1.0)
    texts = chat.texts(chat.card_items(cid))
    check('framing (color-9): the de-squeeze badge "1.6×" is shown', any(t.strip() == '1.6×' for t in texts), [t for t in texts if '×' in t])
    big = big_frame(chat, cid)
    shot = shot_big(chat, cid, os.path.join(SCRATCH, 'framing-card.png'))['path']
    box = compare.content_box(shot)
    ar = (box[2] - box[0]) / max(1, box[3] - box[1])
    check('framing: the picture has the sequence aspect, no bars (%.2f)' % ar, abs(ar - 2.39) < 0.06, box)
    # 8 columns stored, de-squeezed to 2.844:1 and cropped to 2.39:1: the outer columns lose (1 - 2.39 / 2.844) / 2 = 8 %
    pr = chat.card_eval(cid, '(function(){ var f = function(it){ if (it.picRect !== undefined && it.toStored) return it.picRect;'
                             ' for (var k = 0; k < it.children.length; ++k) { var r = f(it.children[k]); if (r) return r } return null }; return f(card) })()')
    check('framing: the stored picture overflows the box left and right by the crop', pr and abs(pr[0] + 0.095) < 0.01 and abs(pr[2] - 1.19) < 0.01, pr)
    # a real pick at 10 % of the box width maps to (0.10 + 0.095) / 1.19 = 16.4 % of the stored frame
    chat.card_eval(cid, '(function(){ card.picking = true; return 1 })()')
    time.sleep(0.3)
    s0 = chat.trace_seq()
    chat.click(big['x'] + big['w'] * 0.10, big['y'] + big['h'] * 0.5)
    meas = wait_for(lambda: chat.trace(type='tool.call', since_seq=s0, where=lambda e: e.get('tool') == 'grade.measure'), 5) or []
    rect = meas[0]['args'].get('rect') if meas else None
    cx = rect[0] + rect[2] / 2 if rect else -1
    check('framing: a pick maps to the stored frame through the crop (centre x %.3f, want 0.164)' % cx, abs(cx - 0.164) < 0.01, rect)
    chat.remove_card(cid)


def main():
    global SCRATCH
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='measure,bin,before,nolut,crash,otherseq,kelvin,framing,repair')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--qml-dir', default='')
    a = ap.parse_args()
    only = a.only.split(',')
    inst = make_instance('fix-color')
    SCRATCH = os.path.join(os.path.dirname(inst.library_root), 'colorfix')
    os.makedirs(SCRATCH, exist_ok=True)
    if 'measure' in only:
        sec_measure()
    if not set(only) - {'measure'}:
        print('%d failure(s)%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
        return len(FAILS)
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    inst.start(**({'qml_dir': a.qml_dir} if a.qml_dir else {}))
    try:
        chat = Chat(inst)
        chat.clear()
        lib = library.synthetic(inst)
        print('library', os.path.basename(lib), flush=True)
        global LIB
        LIB = lib
        for name, fn in (('bin', sec_bin), ('before', sec_before), ('nolut', sec_nolut), ('crash', sec_crash), ('otherseq', sec_otherseq),
                         ('kelvin', sec_kelvin), ('framing', sec_framing), ('repair', sec_repair)):
            if name in only:
                try:
                    fn(chat)
                except Exception as e:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()
                    check('%s: ran to the end' % name, False, repr(e))
                c = inst.crashed()
                if c:
                    check('application alive', False, c.get('reason'))
                    break
    finally:
        if not a.keep:
            inst.stop()
    print('%d failure(s)%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return len(FAILS)


SCRATCH = ''
LIB = ''
if __name__ == '__main__':
    sys.exit(main())
