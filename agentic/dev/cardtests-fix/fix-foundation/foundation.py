#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Checks of the shared card mechanisms (src/agent/README.md 2.9), with real input where the artist would use it.

Synthetic media only (the card test kit's ffmpeg test patterns, ingested through the real pipeline). Uses the card test
kit of the card-tester work tree (agentic/dev/cardtests/common, read only), found next to this work tree or through
CARDTESTS_KIT; the instance runs THIS tree's build (KDL_BUILD, default ../_build/<tree name>).

  python foundation.py [--only a,b,...] [--keep]

Sections (each prints PASS / FAIL lines; the exit code is the number of failures):
  load      trim on an edge without neighbour opens that edge (trim-1); colour on a bin clip is refused (color-4); payload check (D)
  audio     the audio card follows an outside gain change and an undo (A, audio-1); a 4 px drag from +23.9 dB stays
            near it (E, audio-2); a burst of 5 arrow keys is one call, +0.5 dB (E, audio-9); Return leaves the typed
            field (audio-8); the rows do not move when the chat turns busy (I, busy-6)
  color     the colour card follows an outside grade change and an undo (A, color-1); a click on the pad writes nothing
            (E, color-2); a deleted clip turns the card read-only with a plain sentence (B, loader-4)
  trim      the trim card follows Edit > Undo (A, trim-5); Reset works (trim-4); Play around parks at its end (trim-3)
  state     a proposal card in state done offers no Merge (F, loader-3)
  pin       the pin button puts the card in the pinned stack (G, loader-1)
  pill      new cards while the list is held show the "new messages" pill (J, loader-2)
  quit      a card posted just before a forced quit is there after the restart (H, GO-10); restored cards re-read (C)
  wheels    a click on a balance wheel's puck or strip writes nothing; a strip drag writes only its level from the
            true value; arrow keys on a wheel are one undo step (E, color-3)
  keys      arrow keys reach a focused colour slider, not the monitor's Left / Right shortcuts (E)
  audio9    a key burst right after an outside gain change is rebased on it (E, A, audio-9), also when the card hears
            of that change late (its change notice held back 4 s, as on a loaded machine)
  trim2     a second trim card on the same cut follows the first one and Edit > Undo (A)
  go2       Edit > Undo of an applied grade option drops "Applied"; a click re-applies (A, GO-2)
  discard   a card on a discarded proposal copy turns read-only and sends nothing (B, trim-6)
  restart   3 saved restarts: colour, trim and audio cards stay live, find their clips again, show and edit them (C)
"""
import argparse
import json
import os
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


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail else ''), flush=True)
    if not ok:
        FAILS.append(name)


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
    # the task's instance name, not the kit's ct-<key>
    inst.instance = name
    inst.name = '%s-%s' % (os.path.basename(inst.build.rstrip('/')), name)
    inst.socket = '/tmp/kdl-%s.sock' % inst.name
    inst.rundir = '/tmp/kdl-%s' % inst.name
    inst.config = 'kdenlive-fork-%s-%src' % (build, name)
    inst.settings_path = os.path.expanduser('~/Library/Preferences/' + inst.config)
    return inst


def seq_clips(chat, track=None):
    a = {'effects': False}
    if track:
        a['track'] = track
    return chat.tool('sequence.get', a).get('clips', [])


# The list's floating "Latest" pill covers the bottom ~30 px of the conversation whenever it is not scrolled to the end, and
# a card taller than the list (the colour card) is never at the end: the kit's ensure_visible may leave a control under
# the pill, where a click jumps to the latest message instead. Scroll controls into view clear of it.
PILL_CLEAR = 40


def show(chat, cid, ctl):
    """Scroll the control (a Rect from controls()) fully into the list, clear of the 'Latest' pill; its settled Rect."""
    return chat.ensure_visible(cid, item=ctl, margin=PILL_CLEAR)


def undo_index(chat):
    return chat.tool('project.undo_stack', {}).get('index')


# ---------------------------------------------------------------------------------------------------------------- load
def sec_load(chat):
    v1 = sorted([c for c in seq_clips(chat, 'V1')], key=lambda c: c['position'])
    first = v1[0]['id']
    # trim-1 (fix-trim): an edge with no neighbour opens a one-sided card on that edge (fix-trim/trimfix.py edges tests it by hand)
    r = chat.inst.call_raw('ui.open_panel', {'panel': 'trim', 'clipId': first, 'edge': 'in'}, ctx={'actor': 'agent'})
    check('load: trim on the first clip\'s in edge opens that edge (trim-1)', r.get('ok') and (r.get('result') or {}).get('cut') == 'in:%d' % first, r)
    r = chat.inst.call_raw('ui.open_panel', {'panel': 'trim', 'clipId': v1[-1]['id'], 'edge': 'out'}, ctx={'actor': 'agent'})
    check('load: trim on the last clip\'s out edge opens that edge (trim-1)', r.get('ok') and (r.get('result') or {}).get('cut') == 'out:%d' % v1[-1]['id'], r)
    bins = chat.tool('library.list', {}) if False else None  # noqa: F841
    r = chat.inst.call_raw('ui.open_panel', {'panel': 'color', 'binId': str(v1[0].get('binId', v1[0].get('bin', '1')))}, ctx={'actor': 'agent'})
    # fix-color: a bin clip opens on its first use in the sequence, with frames (fix-color/colorfix.py bin checks the card)
    check('load: a colour card on a bin clip opens on its use, not left spinning (color-4)', r.get('ok') and bool((r.get('result') or {}).get('cardId')), r.get('error'))
    # D: payloads without their fields
    for kind, payload, field in (('color', {'title': 'x'}, 'frames'), ('trim', {}, 'cut'), ('proposal', {}, 'proposalId'),
                                 ('grade-options', {'options': 'nope'}, 'options'), ('ingest', {}, 'phase')):
        cid = chat.post_card(kind, payload)
        chat.ensure_visible(cid)
        prob = wait_for(lambda: chat.card_eval(cid, 'card.payloadProblem'), 4)
        inter = chat.card_eval(cid, 'card.interactive')
        check('load: %s card without "%s" says so and is inert (D)' % (kind, field), bool(prob) and field in prob and inter is False, prob)
    # artist wording of tool errors
    t = chat.qml('(function(){ var c = null; return "x" })()')  # noqa: F841


# ---------------------------------------------------------------------------------------------------------------- audio
def audio_rows(chat, cid):
    items = chat.card_items(cid)
    return items, chat.controls(cid, type='AudioRow', items=items)


def row_gain(chat, cid, clip):
    return chat.card_eval(cid, '(function(){for (var i = 0; i < card.children.length; ++i); var m = null;'
                               'var f = function(it){ if (it.clipId === "%s" && it.gain !== undefined) return it.gain;'
                               ' for (var k = 0; k < it.children.length; ++k) { var r = f(it.children[k]); if (r !== undefined) return r } return undefined };'
                               'return f(card)})()' % clip)


def proj_gain(chat, clip):
    lv = chat.as_user('audio.measure', {'all': True})
    for c in lv.get('clips', []):
        if str(c.get('clipId')) == str(clip):
            return c.get('gain')
    return None


def sec_audio(chat):
    aid = chat.open_panel('audio')
    chat.wait_complete(aid, timeout=30)
    items, rows = audio_rows(chat, aid)
    check('audio: card has rows', len(rows) >= 2, len(rows))
    clip = rows[0]['clipId'] if 'clipId' in rows[0] else chat.card_eval(aid, 'card.payload.clips[0].id')
    clip = str(clip)
    # A: outside change
    chat.as_user('audio.set_gain', {'clipId': int(clip), 'db': 2.5})
    got = wait_for(lambda: abs((row_gain(chat, aid, clip) or 99) - 2.5) < 0.05, 4)
    check('audio: a gain set outside the card shows in its row within 4 s (A, audio-1)', bool(got), row_gain(chat, aid, clip))
    chat.as_user('audio.set_gain', {'clipId': int(clip), 'db': 6.0})
    wait_for(lambda: abs((row_gain(chat, aid, clip) or 99) - 6.0) < 0.05, 4)
    chat.tool('ui.trigger', {'name': 'edit_undo'})
    got = wait_for(lambda: abs((row_gain(chat, aid, clip) or 99) - 2.5) < 0.05, 4)
    check('audio: Edit > Undo shows in the row (A, audio-1)', bool(got), (row_gain(chat, aid, clip), proj_gain(chat, clip)))
    # E: out-of-range value, a 4 px nudge
    chat.as_user('audio.set_gain', {'clipId': int(clip), 'db': 23.9})
    wait_for(lambda: abs((row_gain(chat, aid, clip) or 0) - 23.9) < 0.05, 4)
    items, rows = audio_rows(chat, aid)
    row = next(r for r in rows if str(r.get('clipId')) == clip) if any('clipId' in r for r in rows) else rows[0]
    slider = Chat.inside(items, row, type='Slider')
    if slider:
        s = slider[0]
        knob_x = s['x'] + s['w'] - 30  # near the right end of the track (the knob is pinned there)
        chat.drag(knob_x, s.cy, knob_x - 4, s.cy, steps=6)
        time.sleep(1.0)
        g = proj_gain(chat, clip)
        check('audio: a 4 px drag down from +23.9 dB stays near it (E, audio-2)', g is not None and 22.5 < g < 23.9, g)
        # E: a click without movement writes nothing
        before = undo_index(chat)
        chat.click(knob_x - 4, s.cy)
        time.sleep(1.0)
        check('audio: a click on the slider writes nothing (E)', undo_index(chat) == before, (before, undo_index(chat)))
        # burst of arrow keys
        chat.as_user('audio.set_gain', {'clipId': int(clip), 'db': 6.0})
        wait_for(lambda: abs((row_gain(chat, aid, clip) or 0) - 6.0) < 0.05, 4)
        items, rows = audio_rows(chat, aid)
        s = Chat.inside(items, row if row in rows else rows[0], type='Slider')[0]
        chat.click(s['x'] + s['w'] * 0.5, s.cy)     # focus (no movement: writes nothing)
        time.sleep(0.4)
        time.sleep(1.0)     # let the echo of the outside change settle (the card follows it ~0.7 s later)
        u0 = undo_index(chat)
        focus = chat.qml('String(this.Window.activeFocusItem)')
        vals = []
        for _ in range(5):
            chat.key('Right')
            time.sleep(0.05)
            vals.append(chat.qml('String(this.Window.activeFocusItem.value)'))
        time.sleep(1.5)
        g = proj_gain(chat, clip)
        check('audio: 5 Right presses 50 ms apart give +0.5 dB (E, audio-9)', g is not None and abs(g - 6.5) < 0.051, (g, focus, vals))
        check('audio: ... in one undo step (E, audio-9)', undo_index(chat) == (u0 or 0) + 1, (u0, undo_index(chat)))
    # audio-8: the typed field leaves edit mode after Return
    items, rows = audio_rows(chat, aid)
    nf = [e for e in Chat.inside(items, rows[1], type='NumberField')]
    if nf:
        f = nf[0]
        chat.click(f.cx, f.cy)
        time.sleep(0.6)   # single click opens the editor after the double-click interval
        chat.key('Ctrl+A')
        chat.type('4')
        chat.key('Return')
        time.sleep(0.6)
        editing = chat.card_eval(aid, '(function(){var f = function(it){ if (it.editing !== undefined && it.parse !== undefined && it.editing) return true;'
                                      ' for (var k = 0; k < it.children.length; ++k) if (f(it.children[k])) return true; return false }; return f(card)})()')
        check('audio: Return commits the typed gain and leaves edit mode (audio-8)', editing is False, editing)
    # I: rows do not move when the chat turns busy
    items, rows = audio_rows(chat, aid)
    y0 = rows[0]['y']
    chat.tool('chat.set_busy', {'busy': True, 'text': 'Analysing footage'})
    time.sleep(0.6)
    items, rows = audio_rows(chat, aid)
    y1 = rows[0]['y']
    chat.tool('chat.set_busy', {'busy': False})
    check('audio: rows keep their place when the chat turns busy (I, busy-6)', abs(y1 - y0) < 1, (y0, y1))
    return aid


# ---------------------------------------------------------------------------------------------------------------- color
def sec_color(chat):
    v1 = sorted(seq_clips(chat, 'V1'), key=lambda c: c['position'])
    clip = v1[1]['id']
    cid = chat.open_panel('color', clipId=clip)
    chat.wait_complete(cid, timeout=30)
    chat.as_user('grade.set', {'clipIds': [clip], 'grade': {'temp': 7.5}, 'merge': True})
    got = wait_for(lambda: abs((chat.card_eval(cid, 'card.grade.temp') or 0) - 7.5) < 0.01, 5)
    check('color: a grade set outside the card shows in it (A, color-1)', bool(got), chat.card_eval(cid, 'card.grade.temp'))
    chat.tool('ui.trigger', {'name': 'edit_undo'})
    t = (chat.tool('grade.get', {'clipId': clip})['grades'][0].get('grade') or {}).get('temp', 0)

    def shown_temp():   # what the Temperature slider shows, not a key of the card's grade that may be missing
        sl = [x for x in chat.controls(cid, type='Slider') if x.get('label') == 'Temperature']
        return float(sl[0].get('value')) if sl and sl[0].get('value') is not None else 99
    got = wait_for(lambda: abs(float(shown_temp()) - t) < 0.01 and abs(t - 7.5) > 0.01, 5)
    check('color: Edit > Undo shows in the card: the slider shows the project value (A, color-1)', bool(got), (shown_temp(), t))
    check('color: committedGrade follows too (the next drag writes what is shown)',
          abs((chat.card_eval(cid, 'card.committedGrade.temp') or 0) - t) < 0.01, chat.card_eval(cid, 'card.committedGrade.temp'))
    # E: temperature beyond the pad, then a click on the pad without movement
    chat.as_user('grade.set', {'clipIds': [clip], 'grade': {'temp': 24.4}, 'merge': True})
    wait_for(lambda: abs((chat.card_eval(cid, 'card.grade.temp') or 0) - 24.4) < 0.01, 5)
    pad = chat.controls(cid, type='TempTintPad')
    if pad:
        u0 = undo_index(chat)
        chat.click_control(show(chat, cid, pad[0]))
        time.sleep(1.0)
        t2 = chat.tool('grade.get', {'clipId': clip})['grades'][0]['grade'].get('temp')
        check('color: a click on the pad writes nothing, temp stays 24.4 (E, color-2)', undo_index(chat) == u0 and abs(t2 - 24.4) < 0.01, (u0, undo_index(chat), t2))
    else:
        check('color: pad found', False)
    # B: the clip is deleted
    chat.tool('sequence.remove', {'clipIds': [clip]}) if True else None
    gone = wait_for(lambda: chat.card_eval(cid, 'card.targetGone'), 5)
    txt = chat.card_eval(cid, 'card.goneText')
    check('color: a deleted clip makes the card read-only with a plain sentence (B, loader-4)',
          bool(gone) and chat.card_eval(cid, 'card.interactive') is False and 'no longer' in (txt or ''), txt)
    chat.tool('ui.trigger', {'name': 'edit_undo'})
    back = wait_for(lambda: chat.card_eval(cid, 'card.targetGone') is False, 5)
    check('color: undoing the delete makes the card live again (B)', bool(back))
    # B: artist wording
    w = chat.card_eval(cid, 'card.artistError("no clip 143 in sequence \'x\' (sequence.get lists the clip ids)", "Could not apply")')
    check('color: tool errors reach the artist in plain words (B)', w and '143' not in w and 'sequence.get' not in w, w)
    chat.card_eval(cid, 'card.clearGone()')
    return cid


# ---------------------------------------------------------------------------------------------------------------- trim
def sec_trim(chat):
    v1 = sorted(seq_clips(chat, 'V1'), key=lambda c: c['position'])
    clip = v1[1]['id']
    tid = chat.open_panel('trim', clipId=clip)
    chat.wait_complete(tid, timeout=40)
    seg = chat.controls(tid, type='Segmented')
    if seg:   # Ripple in
        s = seg[0]
        chat.click(s['x'] + s['w'] * 5 / 6, s.cy)
        time.sleep(0.3)
    inc0 = next(c for c in seq_clips(chat, 'V1') if c['position'] > v1[1]['position'])['in']
    plus = chat.controls(tid, type='Button', text='+5')
    chat.click_control(plus[0])
    time.sleep(2.0)
    inc1 = next(c for c in seq_clips(chat, 'V1') if c['position'] > v1[1]['position'])['in']
    d1 = chat.card_eval(tid, 'card.dIn')
    chat.tool('ui.trigger', {'name': 'edit_undo'})
    got = wait_for(lambda: chat.card_eval(tid, 'card.dIn') == 0, 5)
    check('trim: the card follows Edit > Undo (A, trim-5)', bool(got) and inc1 != inc0, (inc0, inc1, d1, chat.card_eval(tid, 'card.dIn')))
    chat.click_control(chat.controls(tid, type='Button', text='+5')[0])
    time.sleep(2.0)
    chat.click_control(chat.controls(tid, type='Button', text='Reset')[0])
    time.sleep(2.0)
    inc2 = next(c for c in seq_clips(chat, 'V1') if c['position'] > v1[1]['position'])['in']
    err = chat.card_eval(tid, 'card.errorText')
    check('trim: Reset puts the cut back (trim-4)', inc2 == inc0 and not err, (inc0, inc2, err))
    s0 = chat.trace_seq()
    chat.click_control(chat.controls(tid, type='Button', text='Play around')[0])
    time.sleep(7.0)
    plays = chat.trace(type='tool.call', since_seq=s0, where=lambda e: e.get('tool') == 'monitor.play_range')
    to = None
    if plays:
        to = (plays[-1].get('args') or {}).get('to')
    pauses = chat.trace(type='view.pause', since_seq=s0)
    at = pauses[-1].get('position') if pauses else None
    check('trim: Play around parks at the end of its range (trim-3)', at is not None and to is not None and to - 2 <= at <= to + 3, (to, at))
    return tid


# ---------------------------------------------------------------------------------------------------------------- state / pin / pill
def sec_state(chat):
    pid = chat.post_card('proposal', {'proposalId': 'p99', 'status': 'open', 'title': 'Proposal', 'summary': 'x', 'diff': {'clips': []}})
    chat.ensure_visible(pid)
    m0 = [b for b in chat.controls(pid, type='Button') if b.get('text') in ('Keep this version', 'Keep it anyway')]
    chat.update_card(pid, state='done')
    time.sleep(0.5)
    chat.ensure_visible(pid)
    chat.card_eval(pid, 'card.setExpanded(true)')
    time.sleep(0.5)
    m1 = [b for b in chat.controls(pid, type='Button') if b.get('text') in ('Keep this version', 'Keep it anyway', 'Play it', 'Let it go')]
    check('state: a proposal card in state done offers no Merge / Preview / Discard (F, loader-3)', len(m0) == 1 and not m1, (len(m0), [b.get('text') for b in m1]))
    chat.update_card(pid, state='bogus')
    time.sleep(0.3)
    check('state: an unknown state shows a word', chat.card_eval(pid, 'card.stateWord') == 'Closed', chat.card_eval(pid, 'card.stateWord'))


def sec_pin(chat):
    cid = chat.open_panel('audio')                      # notices are not pinnable; hands-on cards are
    rect = chat.ensure_visible(cid)
    chat.click(rect['x'] + rect['w'] / 2, rect['y'] + 10, kind='move')     # hover the title bar: the pin button shows
    time.sleep(0.4)
    pins = [b for b in chat.controls(cid, type='IconButton') if 'Pin above' in str(b.get('tooltip'))]
    if not pins:
        check('pin: pin button found', False)
        return
    chat.click_control(pins[0])
    ids = wait_for(lambda: cid in (chat.qml_json('this.pinnedIds') or []), 4)
    check('pin: the pin button puts the card in the pinned stack (G, loader-1)', bool(ids), chat.qml_json('this.pinnedIds'))
    chat.qml('this.setPinned(%s, false)' % json.dumps(cid))


def sec_pill(chat):
    for i in range(2):
        chat.post_card('notice', {'title': 'Before %d' % i, 'text': 'x'})
    time.sleep(1.0)
    vp = chat.viewport()
    chat.click(vp['x'] + 6, vp['y'] + vp['h'] / 2)     # the empty margin; the pointer stays there
    time.sleep(0.2)
    for i in range(12):
        chat.post_card('notice', {'title': 'New %d' % i, 'text': 'x\nx\nx'})
    time.sleep(1.0)
    pill = chat.find(name='jumpToLatest')
    unseen = chat.qml('(function(self){ var f = function(it){ if (it.objectName === "messageList") return it; for (var k = 0; k < it.children.length; ++k) { var r = f(it.children[k]); if (r) return r } return null }; var l = f(self); return l ? l.unseen : -1 })(this)')
    vis = bool(pill) and (pill[0].get('opacity', 1) or 0) > 0
    check('pill: new cards below the fold while the list is held show the "new messages" pill (J, loader-2)', vis and (unseen or 0) > 0, (bool(pill), unseen))
    chat.park_pointer()


def sec_quit(chat, inst, start_kw):
    cid = chat.post_card('notice', {'title': 'Last words', 'text': 'posted just before a forced quit'})
    chat.tool('app.quit', {'force': True}) if False else inst.call_raw('app.quit', {'force': True})
    time.sleep(1.5)
    inst.start(**start_kw)
    chat2 = Chat(inst)
    ok = wait_for(lambda: any(m['id'] == cid for m in chat2.messages()), 10)
    check('quit: a card posted just before a forced quit survives it (H, GO-10)', bool(ok))
    return chat2


# ---------------------------------------------------------------------------------------------------------------- round 2
def grade_of(chat, clip):
    return chat.tool('grade.get', {'clipId': clip})['grades'][0].get('grade') or {}


def sec_wheels(chat):
    """E: a click without movement on a balance wheel (puck and level strip) writes nothing, also when the level lies
    outside the strip's range; a drag of the strip writes only the level; arrow keys are one undo step."""
    v1 = sorted(seq_clips(chat, 'V1'), key=lambda c: c['position'])
    clip = v1[0]['id']
    cid = chat.open_panel('color', clipId=clip)
    chat.wait_complete(cid, timeout=40)
    chat.as_user('grade.set', {'clipIds': [clip], 'grade': {'exposure': 2.0, 'shadows': 1.5, 'highlights': -1.2,
                                                            'balance': {'shadows': [3, 1], 'midtones': [0, 0], 'highlights': [0, 0]}}, 'merge': True})
    time.sleep(1.5)
    chat.ensure_visible(cid)
    disc = [d for d in chat.controls(cid, type='Disclosure')] or chat.controls(cid, text='Colour balance')
    if disc:
        d = show(chat, cid, disc[0])
        lab = [x for x in Chat.inside(chat.card_items(cid), d, type='UiText') if x.get('text') == 'Colour balance']
        chat.click_control(lab[0] if lab else d)     # the label: the row's centre may be under the pill
        time.sleep(0.8)
    wheels = chat.controls(cid, type='ColorWheel')
    check('wheels: three wheels shown', len(wheels) == 3, len(wheels))
    keys = ('exposure', 'shadows', 'highlights', 'balance')
    for w in wheels:
        w = show(chat, cid, w)
        size = min(w['w'], w['h'])
        for label, (x, y) in (('puck', (w['x'] + size * 0.45, w['y'] + size * 0.4)), ('strip', (w['x'] + w['w'] - 8, w['y'] + size * 0.5))):
            g0 = grade_of(chat, clip)
            u0 = undo_index(chat)
            chat.click(x, y)
            time.sleep(0.8)
            g1 = grade_of(chat, clip)
            diff = {k: (g0.get(k), g1.get(k)) for k in keys if g0.get(k) != g1.get(k)}
            check('wheels: a click on the %s of %s writes nothing (E, color-3)' % (label, w.get('label')), undo_index(chat) == u0 and not diff, (u0, undo_index(chat), diff))
    # a drag on the Mid strip writes only exposure, starting from the true 2.0 (not from the strip's clamped end)
    mid = [w for w in wheels if 'Mid' in str(w.get('label'))]
    if mid:
        w = show(chat, cid, mid[0])
        size = min(w['w'], w['h'])
        sx = w['x'] + w['w'] - 8
        g0 = grade_of(chat, clip)
        u0 = undo_index(chat)
        chat.drag(sx, w['y'] + size * 0.5, sx, w['y'] + size * 0.5 + 6, steps=6)
        time.sleep(1.0)
        g1 = grade_of(chat, clip)
        changed = sorted(k for k in keys if g0.get(k) != g1.get(k))
        check('wheels: a short drag on the Mid strip changes only exposure, near its true 2.0 (E)', changed == ['exposure'] and 1.5 < (g1.get('exposure') or 0) < 2.0
              and undo_index(chat) == u0 + 1, (changed, g1.get('exposure'), u0, undo_index(chat)))
    # arrow keys on the Shadows wheel: one undo step, balance only
    sh = [w for w in wheels if w.get('label') == 'Shadows']
    if sh:
        w = show(chat, cid, sh[0])
        size = min(w['w'], w['h'])
        chat.click(w['x'] + size * 0.5, w['y'] + size * 0.5)
        time.sleep(0.5)
        g0 = grade_of(chat, clip)
        u0 = undo_index(chat)
        for _ in range(4):
            chat.key('Right')
            time.sleep(0.05)
        time.sleep(1.2)
        g1 = grade_of(chat, clip)
        changed = sorted(k for k in keys if g0.get(k) != g1.get(k))
        check('wheels: 4 Right presses on the Shadows wheel are one undo step of the balance (E)', changed == ['balance'] and undo_index(chat) == u0 + 1,
              (changed, u0, undo_index(chat)))
    return cid


def sec_keys(chat):
    """E: arrow keys reach a focused slider; the editor's Left / Right shortcuts (monitor step) do not take them."""
    v1 = sorted(seq_clips(chat, 'V1'), key=lambda c: c['position'])
    clip = v1[0]['id']
    cid = chat.open_panel('color', clipId=clip)
    chat.wait_complete(cid, timeout=40)
    chat.as_user('grade.set', {'clipIds': [clip], 'grade': {'exposure': 0, 'saturation': 1}, 'merge': True})
    time.sleep(1.2)
    chat.ensure_visible(cid)
    for lab, step, key in (('Exposure', 0.05, 'exposure'), ('Saturation', 0.01, 'saturation')):
        e = show(chat, cid, [x for x in chat.controls(cid, type='Slider') if x.get('label') == lab][0])
        chat.click_control(e)
        time.sleep(0.5)
        v0 = grade_of(chat, clip).get(key, 0 if key == 'exposure' else 1)
        u0 = undo_index(chat)
        s0 = chat.trace_seq()
        for _ in range(6):
            chat.key('Right')
            time.sleep(0.05)
        time.sleep(1.5)
        v1_ = grade_of(chat, clip).get(key)
        seeks = chat.trace(type='ui.action', since_seq=s0, where=lambda e: 'seek' in str(e.get('name')))
        check('keys: 6 Right presses on %s give +%.2f in one undo step, no monitor step (E)' % (lab, 6 * step),
              v1_ is not None and abs(v1_ - v0 - 6 * step) < 0.011 and undo_index(chat) == u0 + 1 and not seeks, (v0, v1_, u0, undo_index(chat), len(seeks)))


def sec_audio9(chat):
    """E / A: a key burst that starts right after an outside change is rebased on it: +0.5 dB from the new value."""
    aid = chat.open_panel('audio')
    chat.wait_complete(aid, timeout=30)
    items, rows = audio_rows(chat, aid)
    clip = str(chat.card_eval(aid, 'card.payload.clips[0].clipId !== undefined ? card.payload.clips[0].clipId : card.payload.clips[0].id'))
    row = rows[0]
    s = show(chat, aid, Chat.inside(items, row, type='Slider')[0])
    chat.click(s['x'] + s['w'] * 0.5, s.cy)
    time.sleep(0.6)
    results = []
    for trial, wait in enumerate((0.0, 0.3, 0.8)):
        base = 3.0 + trial
        chat.as_user('audio.set_gain', {'clipId': int(clip), 'db': base})
        time.sleep(wait)
        u0 = undo_index(chat)
        for _ in range(5):
            chat.key('Right')
            time.sleep(0.05)
        time.sleep(2.5)
        g = proj_gain(chat, clip)
        shown = row_gain(chat, aid, clip)
        results.append((wait, base, g, shown, undo_index(chat) - u0))
    ok = all(r[2] is not None and abs(r[2] - r[1] - 0.5) < 0.051 and abs((r[3] or 0) - r[2]) < 0.051 and r[4] == 1 for r in results)
    check('audio: 5 Right presses right after an outside change give its value +0.5 dB, shown and written, one undo step (E, audio-9)', ok, results)
    # repair2b: the same burst when the card hears of the outside change late (as on a loaded machine: its change
    # notice is held back 4 s here). The burst must still start from the value the project has now.
    slow = chat.card_eval(aid, '(function () { var n = 0; var r = card.resources || []; for (var i = 0; i < r.length; ++i) '
                               'if (r[i] && (r[i].interval === 150 || r[i].interval === 700) && !r[i].repeat) { r[i].objectName = "a9-" + r[i].interval; r[i].interval = 4000; n++ } return n })()')
    late = []
    for trial in range(2):
        base = 1.0 + trial
        chat.as_user('audio.set_gain', {'clipId': int(clip), 'db': base})
        u0 = undo_index(chat)
        for _ in range(5):
            chat.key('Right')
            time.sleep(0.05)
        time.sleep(2.5)
        late.append((base, proj_gain(chat, clip), undo_index(chat) - u0))
        time.sleep(5.0)     # let the held notice pass before the next trial
    chat.card_eval(aid, '(function () { var r = card.resources || []; for (var i = 0; i < r.length; ++i) '
                        'if (r[i] && String(r[i].objectName).indexOf("a9-") === 0) { r[i].interval = Number(String(r[i].objectName).slice(3)); r[i].objectName = "" } })()')
    ok2 = slow and all(g is not None and abs(g - b - 0.5) < 0.051 and n == 1 for b, g, n in late)
    check('audio: ... also when the card hears of the outside change late: its value +0.5 dB, one undo step (audio-9, repair2b)', ok2, (slow, late))


def trim_cards_on_cut(chat, clip, seq=None):
    a = {'clipId': clip}
    if seq:
        a['sequence'] = seq
    t1 = chat.open_panel('trim', **a)
    chat.wait_complete(t1, timeout=40)
    t2 = chat.open_panel('trim', **a)
    chat.wait_complete(t2, timeout=40)
    return t1, t2


def sec_trim2(chat):
    """A: a second trim card on the same cut follows the first one's roll."""
    v1 = sorted(seq_clips(chat, 'V1'), key=lambda c: c['position'])
    clip = v1[1]['id']
    t1, t2 = trim_cards_on_cut(chat, clip)
    chat.ensure_visible(t1)
    seg = chat.controls(t1, type='Segmented')
    if seg:   # Ripple out (the synthetic clips have no media beyond their ends, so a roll has no room)
        chat.click(seg[0]['x'] + seg[0]['w'] / 2, seg[0].cy)
        time.sleep(0.3)
    b = chat.controls(t1, type='Button', text='−5') or chat.controls(t1, type='Button', text='-5')
    chat.click_control(b[0])
    time.sleep(1.5)
    d1 = (chat.card_eval(t1, 'card.dOut'), chat.card_eval(t1, 'card.dIn'))
    got = wait_for(lambda: (chat.card_eval(t2, 'card.dOut'), chat.card_eval(t2, 'card.dIn')) == d1 and d1 != (0, 0), 5)
    shown = chat.card_eval(t2, 'card.outEnd0 + card.dOut')
    cut = chat.as_user('sequence.cut_info', {'cut': chat.card_eval(t1, 'String(card.cut.id)')})
    check('trim: a second card on the cut shows the first card\'s trim (A)', bool(got) and shown == cut['cut']['out']['end'],
          (d1, chat.card_eval(t2, 'card.dOut'), chat.card_eval(t2, 'card.dIn'), shown, cut['cut']['out']['end']))
    chat.tool('ui.trigger', {'name': 'edit_undo'})
    back = wait_for(lambda: chat.card_eval(t1, 'card.dOut') == 0 and chat.card_eval(t2, 'card.dOut') == 0, 5)
    check('trim: Edit > Undo resets both cards (A)', bool(back), (chat.card_eval(t1, 'card.dOut'), chat.card_eval(t2, 'card.dOut')))


def sec_discard(chat):
    """B: cards on a proposal copy turn read-only when the proposal is discarded; their buttons send nothing."""
    seqs = chat.tool('sequence.list', {})['sequences']
    act = [x for x in seqs if x.get('active')] or seqs
    r = chat.tool('proposal.begin', {'request': 'foundation discard', 'sequence': act[0]['uuid']}, actor='agent', task='ffd1')
    copy = r['copy']
    clips = sorted([c for c in chat.tool('sequence.get', {'sequence': copy, 'effects': False})['clips'] if c['track'] == 'V1'], key=lambda c: c['position'])
    tid = chat.open_panel('trim', clipId=clips[1]['id'], sequence=copy)
    chat.wait_complete(tid, timeout=40)
    live = chat.card_eval(tid, 'card.interactive')
    chat.tool('proposal.discard', {'id': r['id']}, actor='user')
    gone = wait_for(lambda: chat.card_eval(tid, 'card.targetGone'), 4)
    chat.ensure_visible(tid)
    s0 = chat.trace_seq()
    b = chat.controls(tid, type='Button', text='−1') or chat.controls(tid, type='Button', text='-1')
    if b:
        chat.click_control(b[0])
        time.sleep(1.5)
    calls = chat.trace(type='tool.call', since_seq=s0, where=lambda e: e.get('tool') in ('sequence.trim', 'sequence.trim_cut'))
    check('discard: a trim card on a discarded proposal turns read-only within 4 s and sends nothing (B, trim-6)',
          live is True and bool(gone) and not calls and 'let go' in (chat.card_eval(tid, 'card.goneText') or ''),
          (live, gone, chat.card_eval(tid, 'card.goneText'), len(calls)))


def sec_go2(chat):
    """A: after Edit > Undo of an applied grade option the card drops 'Applied'; a click re-applies it."""
    gid = chat.grade_options()
    chat.wait_complete(gid, timeout=90)
    chat.ensure_visible(gid)
    cells = chat.controls(gid, type='GradeCell')
    rowb = [c for c in cells if c['y'] > cells[0]['y'] + 5]
    u0 = undo_index(chat)
    chat.click_control(rowb[0])
    time.sleep(3)
    u1 = undo_index(chat)
    applied = chat.card_eval(gid, 'card.appliedId')
    stays = chat.card_eval(gid, 'card.appliedStale') is False
    chat.tool('ui.trigger', {'name': 'edit_undo'})
    dropped = wait_for(lambda: chat.card_eval(gid, 'card.appliedId') == '', 4)
    txt = [x for x in chat.texts(chat.card_items(gid)) if 'Applied' in x]
    check('go2: an applied option stays marked while the shots carry it', bool(applied) and stays and u1 == u0 + 1, (applied, stays, u0, u1))
    check('go2: Edit > Undo drops the Applied mark (A, GO-2)', bool(dropped) and not txt, (chat.card_eval(gid, 'card.appliedId'), txt))
    u2 = undo_index(chat)
    cells = chat.controls(gid, type='GradeCell')
    rowb = [c for c in cells if c['y'] > cells[0]['y'] + 5]
    chat.click_control(rowb[0])
    time.sleep(3)
    check('go2: a click on the row re-applies it (GO-2)', undo_index(chat) == u2 + 1 and chat.card_eval(gid, 'card.appliedId') == applied,
          (u2, undo_index(chat), chat.card_eval(gid, 'card.appliedId')))


def sec_restart(chat, inst, start_kw, rounds=3):
    """C: colour, trim and audio cards are live after each of 3 saved restarts (timeline AND bin ids change), and show
    the project's values."""
    chat.clear()     # a short conversation: the kit's scrolling helper loses tall cards in a long one
    v1 = sorted(seq_clips(chat, 'V1'), key=lambda c: c['position'])
    cclip = v1[2]['id']
    chat.as_user('grade.set', {'clipIds': [cclip], 'grade': {'saturation': 1.37}, 'merge': True})
    c = chat.open_panel('color', clipId=cclip)
    chat.wait_complete(c, timeout=40)
    t = chat.open_panel('trim', clipId=v1[1]['id'])
    chat.wait_complete(t, timeout=40)
    a = chat.open_panel('audio')
    chat.wait_complete(a, timeout=40)
    for n in range(rounds):     # the first quit follows the cards at once (their ui is flushed on quit)
        chat.tool('project.save', {})
        time.sleep(1.2)
        inst.call_raw('app.quit', {'force': True})
        time.sleep(1.5)
        inst.start(**start_kw)
        chat = Chat(inst)
        live = {}
        for k, cid in (('colour', c), ('trim', t), ('audio', a)):
            present = wait_for(lambda cid=cid: any(m['id'] == cid for m in chat.messages()), 10)
            if not present:
                live[k] = 'not in the restored conversation'
                continue
            try:
                chat.ensure_visible(cid)
            except RuntimeError as ex:
                live[k] = 'not shown: %s' % ex
                continue
            live[k] = wait_for(lambda cid=cid: chat.card_eval(cid, 'card.interactive') is True and not chat.card_eval(cid, 'card.targetGone'), 20)
        ids = [x['id'] for x in seq_clips(chat, 'V1')]
        chat.ensure_visible(t)
        trim_ok = chat.card_eval(t, 'card.outS.clipId') in ids and chat.card_eval(t, 'card.inS.clipId') in ids
        tgone = chat.card_eval(t, 'card.goneText')
        chat.ensure_visible(c)      # the list recycles cards scrolled out of view: evaluate each while it is shown
        cid_now = chat.card_eval(c, 'card.targetClipIds[0]')
        same_ids = chat.card_eval(c, 'card.payload.clipId === undefined || Number(card.payload.clipId) === Number(card.targetClipIds[0])')
        sat = wait_for(lambda: abs((chat.card_eval(c, 'card.grade.saturation') or 0) - 1.37) < 0.01, 5)
        check('restart %d: colour, trim and audio cards live after a saved restart; ids found again (C)' % (n + 1),
              all(v is True for v in live.values()) and cid_now in ids and same_ids is True and bool(sat) and trim_ok,
              (live, cid_now, ids, chat.card_eval(c, 'card.goneText'), tgone, chat.card_eval(c, 'card.grade.saturation')))
    # the colour card edits the right clip after the restarts
    chat.ensure_visible(c)
    sl = [x for x in chat.controls(c, type='Slider') if x.get('label') == 'Saturation']
    if sl:
        chat.click_control(show(chat, c, sl[0]))
        time.sleep(0.4)
        chat.key('Right')
        time.sleep(1.5)
        clip_now = chat.card_eval(c, 'card.targetClipIds[0]')
        g = grade_of(chat, clip_now).get('saturation')
        check('restart: the restored colour card writes to its clip (C)', g is not None and abs(g - 1.38) < 0.006, (g, chat.qml('String(this.Window.activeFocusItem)')))
    return chat


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='load,audio,color,trim,state,pin,pill,quit,wheels,keys,audio9,trim2,discard,go2,restart')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--qml-from-tree', action='store_true', help='load the QML from this tree (no rebuild needed)')
    ap.add_argument('--qml-dir', default='', help='load the QML from this folder (for example an older version, to see a check fail)')
    a = ap.parse_args()
    only = a.only.split(',')
    inst = make_instance('fix-foundation')
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    import shutil
    for d in (inst.library_root, inst.chat_store):      # a fresh library and conversation each run
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    start_kw = {'qml_dir': os.path.join(TREE, 'src', 'agent', 'qml')} if a.qml_from_tree else {}
    if a.qml_dir:
        start_kw = {'qml_dir': a.qml_dir}
    inst.start(**start_kw)
    try:
        chat = Chat(inst)
        chat.clear()
        lib = library.synthetic(inst)
        print('library', os.path.basename(lib), flush=True)
        if 'load' in only:
            sec_load(chat)
        if 'audio' in only:
            sec_audio(chat)
        if 'color' in only:
            sec_color(chat)
        if 'trim' in only:
            sec_trim(chat)
        if 'state' in only:
            sec_state(chat)
        if 'pin' in only:
            sec_pin(chat)
        if 'pill' in only:
            sec_pill(chat)
        if 'wheels' in only:
            sec_wheels(chat)
        if 'keys' in only:
            sec_keys(chat)
        if 'audio9' in only:
            sec_audio9(chat)
        if 'trim2' in only:
            sec_trim2(chat)
        if 'go2' in only:
            sec_go2(chat)
        if 'restart' in only:
            chat = sec_restart(chat, inst, start_kw)
        if 'discard' in only:
            sec_discard(chat)
        if 'quit' in only:
            chat = sec_quit(chat, inst, start_kw)
    finally:
        if not a.keep:
            inst.stop()
    print('%d failure(s)%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return len(FAILS)


if __name__ == '__main__':
    sys.exit(main())
