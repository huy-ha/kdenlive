#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Checks of the trim card and the tools under it (sequence.trim, sequence.trim_cut, sequence.cut_info,
monitor.play_range, monitor.render_frame), with real clicks and keys where the artist would use them.

Synthetic media only (the card test kit's ffmpeg test patterns, ingested through the real pipeline). Uses the card test
kit of the card-tester work tree (agentic/dev/cardtests/common, read only), found next to this work tree or through
CARDTESTS_KIT; the instance runs THIS tree's build (KDL_BUILD, default ../_build/<tree name>).

  python trimfix.py [--only a,b,...] [--keep] [--qml-dir <folder>]

Sections (each prints PASS / FAIL lines; the exit code is the number of failures):
  split    trim-2: a roll on an ungrouped audio clip moves only the audio cut (an L cut); the picture stays closed and the
           incoming audio stays in sync with its video; the card on that cut names the split edit
  timing   the card is complete (fast frames, lanes) within 2 s; the exact frames arrive afterwards in the background
  aspect   trim-10: the payload carries the document's display aspect
  focus    kit candidate: a real click on the card's Out frame gives it the keys; ',' then nudges (one trim_cut, delta -1)
  play     trim-3: Play around parks the viewer at the end of its range
  expect   trim-5 (tool side): sequence.trim_cut with a stale expectOutEnd is refused, nothing changes
  edges    trim-1: the first clip's head, the last clip's tail and an edge facing a gap open one-sided cards that trim
           that edge by real clicks (ripple at the head, trim at the tail, trim into the gap then ripple), and Reset
  speed    trim-7: a clip at 50 % speed: media end in timeline frames, the In timecode in source time
  locked   trim-8: a locked track: the card says so and its controls are off; the tool says "V1 is locked"; unlocking
           brings the controls back
  discard  trim-6 (tool side): sequence.trim refuses a discarded proposal copy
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
from common.instance import Instance, scratch_dir  # noqa: E402
import common.instance as kit_instance  # noqa: E402
kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')     # this tree's launcher and colour engine (not the kit's tree)
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)
from common import library  # noqa: E402

FAILS = []
SHOTS = None


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)[:400]) if detail != '' else ''), flush=True)
    if not ok:
        FAILS.append(name)
    return ok


def wait_for(fn, timeout=6.0, poll=0.15):
    t0 = time.time()
    v = None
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


def seq(chat, uuid=None):
    a = {'effects': False}
    if uuid:
        a['sequence'] = uuid
    return chat.tool('sequence.get', a)


def clips(chat, track='V1', uuid=None):
    return sorted([c for c in seq(chat, uuid)['clips'] if c['track'] == track], key=lambda c: c['position'])


def by_id(chat, uuid=None):
    return {c['id']: c for c in seq(chat, uuid)['clips']}


def undo_index(chat):
    return chat.tool('project.undo_stack', {}).get('index')


def shot(chat, cid, name):
    try:
        chat.park_pointer()
        chat.shot_card(cid, os.path.join(SHOTS, name + '.png'))
    except Exception as e:  # noqa: BLE001
        print('  (screenshot %s failed: %s)' % (name, e))


def button(chat, cid, text):
    b = chat.controls(cid, type='Button', text=text)
    if not b and text.startswith('−'):
        b = chat.controls(cid, type='Button', text='-' + text[1:])
    return b[0] if b else None


def trim_calls(chat, s0):
    return chat.trace(type='tool.call', since_seq=s0, where=lambda e: e.get('tool') == 'sequence.trim_cut')


def idle(chat, cid, t=8):
    end = time.time() + t
    while time.time() < end:
        d = chat.card_eval(cid, 'JSON.stringify({l: card.live, q: card.trimQueue.length, f: card.trimInFlight})')
        d = json.loads(d) if isinstance(d, str) else d
        if d and d['l'] == 0 and d['q'] == 0 and not d['f']:
            return True
        time.sleep(0.15)
    return False


def open_card(chat, timeout=40, **args):
    cid = chat.open_panel('trim', **args)
    secs = chat.wait_complete(cid, timeout=timeout)
    return cid, secs


def seg_click(chat, cid, idx, n):
    segs = [s for s in chat.controls(cid, type='Segmented')]
    s = segs[0]
    chat.click(s['x'] + s['w'] * (2 * idx + 1) / (2.0 * n), s.cy)
    time.sleep(0.3)


def click_and_settle(chat, cid, text):
    b = button(chat, cid, text)
    if not b:
        return False
    chat.click_control(b)
    time.sleep(0.2)
    idle(chat, cid)
    time.sleep(0.6)
    return True


# ---------------------------------------------------------------------------------------------------------------- split
def sec_split(chat, inst):
    v = clips(chat)
    OUT, IN = v[1]['id'], v[2]['id']
    # handles: both sides get 24 frames of media to roll into
    chat.tool('sequence.trim', {'clipId': OUT, 'edge': 'out', 'by': -24, 'mode': 'ripple'})
    chat.tool('sequence.trim', {'clipId': IN, 'edge': 'in', 'by': 24, 'mode': 'ripple'})
    s = by_id(chat)
    aOut, aIn = s[OUT].get('partner'), s[IN].get('partner')
    if aOut is None or aIn is None:
        check('split: set-up has audio partners', False, (aOut, aIn))
        return
    chat.tool('ui.select', {'clipIds': [aOut, OUT]})
    inst.call('ui.trigger', {'name': 'ungroup_clip'})
    time.sleep(0.5)
    s = by_id(chat)
    check('split: set-up, outgoing video and audio ungrouped', s[OUT].get('partner') is None, s[OUT])
    # as the artist's own card would (an agent edits only inside a version of a task: README 9)
    chat.tool('sequence.trim', {'clipId': aOut, 'edge': 'out', 'by': 12, 'mode': 'roll'}, actor='user')
    s = by_id(chat)
    vend = s[OUT]['position'] + s[OUT]['duration']
    check('split (trim-2): an audio-only roll leaves the picture closed (video ends %d, next video starts %d)' % (vend, s[IN]['position']),
          vend == s[IN]['position'])
    check('split (trim-2): the incoming audio stays in sync with its video',
          s[aIn]['position'] - s[aIn]['in'] == s[IN]['position'] - s[IN]['in'], (s[aIn], s[IN]))
    check('split (trim-2): the audio cut moved 12 frames later (an L cut)',
          s[aOut]['position'] + s[aOut]['duration'] == vend + 12 and s[aIn]['position'] == vend + 12, (s[aOut], s[aIn]))
    cid, _ = open_card(chat, clipId=OUT)
    sp = (chat.message(cid).get('payload') or {}).get('cut', {}).get('split')
    txt = chat.card_eval(cid, 'card.splitText')
    check('split: the card names the split edit', bool(sp) and 'Split edit' in (txt or ''), (sp, txt))
    shot(chat, cid, 'split')


# ---------------------------------------------------------------------------------------------------------------- timing / aspect
def sec_timing(chat):
    v = clips(chat)
    t0 = time.time()
    cid = chat.open_panel('trim', clipId=v[0]['id'])
    secs = chat.wait_complete(cid, timeout=40)
    total = time.time() - t0
    check('timing: the card is complete (fast frames and lanes) in %.2f s (< 2 s)' % total, total < 2.0, secs)
    t1 = time.time()
    done = wait_for(lambda: chat.card_eval(cid, 'card.exactPendingNow()') is False, 40, 0.2)
    check('timing: the exact frames replace the fast ones in the background (%.1f s later)' % (time.time() - t1), bool(done))
    return cid


def sec_aspect(chat, cid):
    info = chat.tool('project.info', {})
    pr = info.get('profile', {})
    want = pr.get('display_aspect') or (pr.get('width', 16) / float(pr.get('height', 9)))
    if isinstance(want, str) and ':' in want:
        a, b = want.split(':')
        want = float(a) / float(b)
    got = (chat.message(cid).get('payload') or {}).get('aspect')
    check('aspect (trim-10): the payload carries the display aspect %.3f (document %.3f)' % (got or 0, float(want)),
          got is not None and abs(got - float(want)) < 0.02, pr)


# ---------------------------------------------------------------------------------------------------------------- focus
def sec_focus(chat):
    v = clips(chat)
    cid, _ = open_card(chat, clipId=v[0]['id'])
    seg_click(chat, cid, 1, 3)       # Ripple out (a click on a control)
    frames = chat.controls(cid, type='CutFrame')
    chat.click_control(frames[0])    # the Out frame: not a control
    time.sleep(0.3)
    pad = chat.control(cid, name='trimPad')
    check('focus: a click on the Out frame gives the card the keys', bool(pad and pad.get('activeFocus')), pad)
    out0 = by_id(chat)[v[0]['id']]['out']
    s0 = chat.trace_seq()
    chat.key(',')
    time.sleep(0.2)
    idle(chat, cid)
    time.sleep(0.6)
    calls = trim_calls(chat, s0)
    out1 = by_id(chat)[v[0]['id']]['out']
    check('focus: then "," nudges the cut: one sequence.trim_cut, delta -1, the clip ends 1 frame earlier',
          len(calls) == 1 and (calls[0].get('args') or {}).get('delta') == -1 and out1 == out0 - 1,
          ([(c.get('args') or {}).get('delta') for c in calls], out0, out1))
    # empty space next to the readout also gives focus (after focus went elsewhere)
    comp = chat.find(name='composerField')
    if comp:
        chat.click_control(comp[0])      # focus goes to the composer
        time.sleep(0.3)
    lanes = chat.control(cid, name='trimLanes')
    card = chat.card_items(cid)[0]
    # a point at the right edge of the card, below the lanes (the readout row's empty end)
    chat.click(card['x'] + card['w'] - 30, lanes['y'] + lanes['h'] + 60)
    time.sleep(0.3)
    pad = chat.control(cid, name='trimPad')
    check('focus: a click on empty space of the card gives it the keys', bool(pad and pad.get('activeFocus')), pad)
    chat.key('.')
    idle(chat, cid)
    return cid


# ---------------------------------------------------------------------------------------------------------------- play
def sec_play(chat, cid):
    b = button(chat, cid, 'Play around')
    s0 = chat.trace_seq()
    chat.click_control(b)
    time.sleep(6.0)
    calls = chat.trace(type='tool.call', since_seq=s0, where=lambda e: e.get('tool') == 'monitor.play_range')
    to = (calls[-1].get('args') or {}).get('to') if calls else None
    p1 = chat.tool('monitor.frame', {'width': 160}).get('position')
    time.sleep(1.0)
    p2 = chat.tool('monitor.frame', {'width': 160}).get('position')
    check('play (trim-3): Play around parks at the end of its range (to %s, playhead %s then %s)' % (to, p1, p2),
          to is not None and p1 == p2 and abs(p2 - to) <= 3)


# ---------------------------------------------------------------------------------------------------------------- expect
def sec_expect(chat, cid):
    p = chat.message(cid).get('payload') or {}
    cut = p.get('cut', {})
    info = chat.as_user('sequence.cut_info', {'cut': cut.get('id'), 'sequence': p.get('sequence', {}).get('id')})
    end = info['cut']['out']['end']
    u0 = undo_index(chat)
    r = chat.inst.call_raw('sequence.trim_cut', {'cut': cut.get('id'), 'sequence': p.get('sequence', {}).get('id'), 'mode': 'ripple_out',
                                                 'delta': -2, 'expectOutEnd': end + 7}, ctx={'actor': 'user', 'origin': 'qml:trim'})
    info2 = chat.as_user('sequence.cut_info', {'cut': cut.get('id'), 'sequence': p.get('sequence', {}).get('id')})
    check('expect (trim-5): a trim from a card that missed a change is refused and changes nothing',
          not r.get('ok') and 'changed elsewhere' in str(r.get('error')) and info2['cut']['out']['end'] == end and undo_index(chat) == u0,
          r.get('error'))


# ---------------------------------------------------------------------------------------------------------------- edges
def sec_edges(chat):
    v = clips(chat)
    first, last = v[0], v[-1]
    # a) the first clip's head: one-sided, ripple by default
    cid, secs = open_card(chat, clipId=first['id'], edge='in')
    p = chat.message(cid).get('payload') or {}
    cut = p.get('cut') if isinstance(p.get('cut'), dict) else {}
    st = chat.card_state(cid)
    check('edges (trim-1): the first clip\'s head opens a one-sided card (cut in:<id>, the other side named, its frame shown)',
          cut.get('edge') == 'in' and cut.get('id') == 'in:%d' % first['id'] and cut.get('out', {}).get('none') is True
          and st['imagesReady'] >= 1 and not st['failedItems'], (json.dumps(cut)[:300], st))
    title = chat.card_eval(cid, 'card.title')
    check('edges: the title says which edge', 'start of' in (title or ''), title)
    shot(chat, cid, 'edge-head')
    b0 = by_id(chat)
    u0 = undo_index(chat)
    click_and_settle(chat, cid, '+5')
    b1 = by_id(chat)
    check('edges: +5 on the head ripples: the first clip starts 5 frames later, the next clip moves 5 earlier, one undo step',
          b1[first['id']]['in'] == b0[first['id']]['in'] + 5 and b1[v[1]['id']]['position'] == b0[v[1]['id']]['position'] - 5
          and b1[first['id']]['position'] == 0 and undo_index(chat) == u0 + 1,
          (b0[first['id']], b1[first['id']], b1[v[1]['id']]['position']))
    click_and_settle(chat, cid, 'Reset')
    b2 = by_id(chat)
    check('edges (trim-4): Reset puts the head back', b2[first['id']]['in'] == b0[first['id']]['in'] and
          b2[v[1]['id']]['position'] == b0[v[1]['id']]['position'] and not chat.card_eval(cid, 'card.errorText'),
          (b2[first['id']], chat.card_eval(cid, 'card.errorText')))
    # b) the last clip's tail: trim only (nothing after it)
    cid, _ = open_card(chat, clipId=last['id'])
    p = chat.message(cid).get('payload') or {}
    cut = p.get('cut') if isinstance(p.get('cut'), dict) else {}
    check('edges (trim-1): the last clip\'s tail opens a one-sided card (out:<id>, end of the track)',
          cut.get('edge') == 'out' and cut.get('room') == -1 and cut.get('in', {}).get('none') is True, json.dumps(cut)[:300])
    shot(chat, cid, 'edge-tail')
    e0 = by_id(chat)[last['id']]
    click_and_settle(chat, cid, '−5')
    e1 = by_id(chat)[last['id']]
    check('edges: −5 on the tail shortens the last clip by 5', e1['out'] == e0['out'] - 5 and e1['position'] == e0['position'], (e0, e1))
    click_and_settle(chat, cid, '+5')
    click_and_settle(chat, cid, '+1')
    e2 = by_id(chat)[last['id']]
    lim = chat.card_eval(cid, 'card.limitText')
    check('edges: +5 brings it back; +1 more stops at the end of the media and says so', e2['out'] == e0['out'] and 'media' in (lim or ''), (e2, lim))
    # c) an edge facing a gap: trim into the gap, then ripple
    mid = v[2]
    chat.tool('sequence.trim', {'clipId': mid['id'], 'edge': 'out', 'by': -24, 'mode': 'trim'})
    cid, _ = open_card(chat, clipId=mid['id'])
    p = chat.message(cid).get('payload') or {}
    cut = p.get('cut') if isinstance(p.get('cut'), dict) else {}
    check('edges (trim-1): a clip followed by a gap opens ITS edge, with the gap as room (24)',
          cut.get('id') == 'out:%d' % mid['id'] and cut.get('room') == 24, json.dumps(cut)[:300])
    shot(chat, cid, 'edge-gap')
    g0 = by_id(chat)
    click_and_settle(chat, cid, '+5')
    g1 = by_id(chat)
    nxt = v[3]['id']
    check('edges: +5 in Trim fills 5 frames of the gap; the next clip stays',
          g1[mid['id']]['out'] == g0[mid['id']]['out'] + 5 and g1[nxt]['position'] == g0[nxt]['position'], (g0[mid['id']], g1[mid['id']]))
    check('edges: the card knows 19 frames of gap remain', chat.card_eval(cid, 'card.roomNow') == 19, chat.card_eval(cid, 'card.roomNow'))
    seg_click(chat, cid, 1, 2)
    click_and_settle(chat, cid, '+5')
    g2 = by_id(chat)
    check('edges: +5 in Ripple extends it and pushes the next clip 5 later',
          g2[mid['id']]['out'] == g1[mid['id']]['out'] + 5 and g2[nxt]['position'] == g1[nxt]['position'] + 5, (g1[nxt], g2[nxt]))
    shot(chat, cid, 'edge-gap-after')


# ---------------------------------------------------------------------------------------------------------------- speed
def sec_speed(chat, inst):
    v = clips(chat)
    last, prev = v[-1]['id'], v[-2]['id']
    inst.call('debug.qml', {'target': 'timeline', 'expr': 'timeline.changeItemSpeed(%d, 50)' % last})
    time.sleep(1.0)
    sp = by_id(chat)[last]
    if abs(sp.get('speed', 1) - 0.5) > 1e-6:
        check('speed: set-up at 50 %', False, sp)
        return
    chat.tool('sequence.trim', {'clipId': last, 'edge': 'in', 'by': 48, 'mode': 'ripple'})
    b = by_id(chat)
    end = b[prev]['position'] + b[prev]['duration']
    if b[last]['position'] != end:      # an earlier section left a gap before it: close it, so there is a cut
        chat.tool('sequence.move', {'clipId': last, 'position': end})
    sp = by_id(chat)[last]
    # the cut before it must touch (the gap section may have pushed things): find the clip just before
    cid, _ = open_card(chat, clipId=prev)
    p = (chat.message(cid).get('payload') or {}).get('cut', {})
    inn = p.get('in', {})
    check('speed (trim-7): the media end is in the clip\'s timeline frames (%s >= out %s + 1)' % (inn.get('mediaEnd'), sp['out']),
          inn.get('clipId') == last and (inn.get('mediaEnd') or 0) >= sp['out'] + 1 and inn.get('speed') == 0.5, json.dumps(inn)[:300])
    frames = chat.controls(cid, type='CutFrame')
    shown = frames[1].get('timecode') if len(frames) > 1 else None
    src = int(round(sp['in'] * 0.5))
    fps = 24
    want = '00:00:%02d:%02d' % (src // fps, src % fps)
    check('speed (trim-7): the In timecode is the source time (%s for source frame %d), card shows %s' % (want, src, shown), shown == want)
    shot(chat, cid, 'speed')


# ---------------------------------------------------------------------------------------------------------------- locked
def sec_locked(chat, inst):
    v = clips(chat)
    inst.call('ui.trigger', {'name': 'activate_video_1'})
    tid = inst.call('debug.qml', {'target': 'timeline', 'expr': 'timeline.activeTrack'})['value']
    inst.call('debug.qml', {'target': 'timeline', 'expr': 'controller.setTrackLockedState(%s, true)' % tid})
    try:
        cid, _ = open_card(chat, clipId=v[0]['id'])
        lt = chat.card_eval(cid, 'card.lockText')
        can = chat.card_eval(cid, 'card.canTrim')
        check('locked (trim-8): the card says the track is locked before any try, its controls are off',
              'V1 is locked' in (lt or '') and can is False, (lt, can))
        shot(chat, cid, 'locked')
        s0 = chat.trace_seq()
        o0 = by_id(chat)[v[0]['id']]['out']
        b = button(chat, cid, '−5')
        if b:
            chat.click_control(b)
            time.sleep(1.5)
        calls = trim_calls(chat, s0)
        check('locked: a click on −5 sends nothing and changes nothing', not calls and by_id(chat)[v[0]['id']]['out'] == o0, len(calls))
        r = chat.inst.call_raw('sequence.trim', {'clipId': v[0]['id'], 'edge': 'out', 'by': -5, 'mode': 'ripple'}, ctx={'actor': 'user', 'origin': 'qml:trim'})
        check('locked (trim-8): the tool says the track is locked (not "no more media")', not r.get('ok') and 'V1 is locked' in str(r.get('error')), r.get('error'))
    finally:
        inst.call('debug.qml', {'target': 'timeline', 'expr': 'controller.setTrackLockedState(%s, false)' % tid})
    back = wait_for(lambda: chat.card_eval(cid, 'card.canTrim') is True, 6)
    check('locked: unlocking the track brings the controls back within a few seconds', bool(back))


# ---------------------------------------------------------------------------------------------------------------- discard
def sec_discard(chat):
    seqs = chat.tool('sequence.list', {})['sequences']
    act = [x for x in seqs if x.get('active')] or seqs
    r = chat.tool('proposal.begin', {'request': 'trimfix discard', 'sequence': act[0]['uuid']}, actor='agent', task='trimfix-d')
    copy = r['copy']
    cv = clips(chat, uuid=copy)
    chat.tool('proposal.discard', {'id': r['id']}, actor='user')
    time.sleep(1.5)
    rr = chat.inst.call_raw('sequence.trim', {'sequence': copy, 'clipId': cv[1]['id'], 'edge': 'out', 'by': -1, 'mode': 'ripple'},
                            ctx={'actor': 'user', 'origin': 'qml:trim'})
    check('discard (trim-6): sequence.trim refuses a discarded proposal copy', not rr.get('ok') and 'discarded' in str(rr.get('error')), rr.get('error'))


def main():
    global SHOTS
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='split,timing,aspect,focus,play,expect,edges,speed,locked,discard')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--qml-dir', default='')
    ap.add_argument('--shots', default=os.environ.get('TRIMFIX_SHOTS', ''))
    a = ap.parse_args()
    only = a.only.split(',')
    inst = make_instance('fix-trim')
    SHOTS = a.shots or os.path.join(inst.home, 'shots')
    os.makedirs(SHOTS, exist_ok=True)
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    start_kw = {'qml_dir': a.qml_dir} if a.qml_dir else {}
    inst.start(**start_kw)
    try:
        chat = Chat(inst)
        chat.clear()
        lib = library.synthetic(inst)
        print('library', os.path.basename(lib), flush=True)

        def run(name, fn, *args):
            if name not in only:
                return None
            try:
                return fn(*args)
            except Exception as e:  # noqa: BLE001
                check(name + ': section ran', False, repr(e)[:400])
                return None
        run('split', sec_split, chat, inst)
        tcid = run('timing', sec_timing, chat)
        if tcid:
            run('aspect', sec_aspect, chat, tcid)
        fcid = run('focus', sec_focus, chat)
        if fcid:
            run('play', sec_play, chat, fcid)
            run('expect', sec_expect, chat, fcid)
        run('edges', sec_edges, chat)
        run('speed', sec_speed, chat, inst)
        run('locked', sec_locked, chat, inst)
        run('discard', sec_discard, chat)
    finally:
        if not a.keep:
            inst.stop()
    print('%d failure(s)%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return len(FAILS)


if __name__ == '__main__':
    sys.exit(main())
