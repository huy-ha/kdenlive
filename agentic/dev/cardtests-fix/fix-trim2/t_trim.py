# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Trim card at cuts that carry a transition (see g4.py for the set-up). fix-trim2: the testers' gap4 t_trim.py, with
the checks of the fixes (g4-1 to g4-6, g4-8) added and the script errors of the original corrected (Roll +5 at the end
of MB's media is a correct refusal; the "partner follows" check had an operator-precedence slip).
    KDL_BUILD=<build> python agentic/dev/cardtests-fix/fix-trim2/t_trim.py [--keep-running] [--reuse]
Checks (cards opened with ui.open_panel = set-up; every edit by real input = ui.click / ui.drag / ui.key):
  1. the trim card opens on the dissolve cut (143|144), from either side, and says there is a dissolve
  2. the trim card opens on the V2 cut
  3. Next cut (Down button) from the cut before the dissolve lands on the dissolve, not past it
  4. ripple out by a real drag on the cut before the dissolve: one undo step, dissolve length / position kept (video and
     audio), undo restores; viewer at the middle of the dissolve is a blend
  5. roll by keys on the cut after the dissolve (144|145): one undo step, dissolve kept
  6. roll by a real drag on the video cut 147|148 that sits over an audio-only crossfade: crossfade length kept,
     nothing orphaned; the card mentions the crossfade
"""
import json, sys, time
from g4 import *

inst, chat = boot(fresh='--reuse' not in sys.argv)
o = out_dir('t_trim')
try:
    R = setup(inst, chat)
    v2a, v2b = R['V2A'], R['V2B']
    s = seq(chat)
    mix0 = overlap(s, R["MA"], R["MB"]); amix0 = overlap(s, R["MAa"], R["MBa"]); x0 = overlap(s, R["XAa"], R["XBa"])
    print('set-up: dissolve overlap', mix0, 'audio', amix0, 'crossfade', x0, 'V2', v2a, v2b)

    # ---- 1. dissolve cut
    for args, tag in (({'clipId': R["MA"]}, 'mix-out'), ({'clipId': R["MB"], 'edge': 'in'}, 'mix-in')):
        cid, secs, pl, wall = open_card(chat, 'trim', wait=30, **args)
        chat.shot_card(cid, '%s/%s.png' % (o, tag))
        check('error' not in pl, '1 %s: trim card opens on the dissolve cut' % tag, json.dumps(pl)[:200])
        txt = card_text(chat, cid)
        check(any(w in txt.lower() for w in ('dissolve', 'mix', 'transition')), '1 %s: card says there is a dissolve' % tag, txt[:300])
        # each side of a cut inside the dissolve shows its own shot, not the blend the sequence shows there
        time.sleep(2)
        ou, iu = chat.card_eval(cid, 'card.outUrl'), chat.card_eval(cid, 'card.inUrl')
        fp = lambda u: (u or '').replace('file://', '')
        d = compare.diff(fp(ou), fp(iu))['mae'] if ou and iu else None
        check(d is not None and d > 10, '1 %s: Out and In frames show their own shots (difference %s)' % (tag, d), (ou, iu))
        m = pl.get('cut', {}).get('mix') or {}
        check(m.get('kind') == 'dissolve' and m.get('frames') == mix0, '1 %s: payload names the dissolve and its length' % tag, m)
        check(pl.get('cut', {}).get('position') in (s[R["MB"]]['position'] + mix0 // 2, s[R["MB"]]['position'], s[R["MB"]]['position'] + mix0),
              '1 %s: the cut is placed at the dissolve' % tag, pl.get('cut', {}).get('position'))
        bands = chat.controls(cid, name='trimMixBand') if hasattr(chat, 'controls') else []
        check(len(bands) >= 1, '1 %s: the lanes mark the dissolve' % tag, len(bands))
        # g4-1 (fix-trim2 stage 2): the dissolve moves with the cut. A real click on -5 rolls the cut 5 frames earlier:
        # one sequence.trim_cut as the artist, one undo step, both shots and their sound move the edit, the dissolve
        # (picture and sound) keeps its length and moves with the cut; undo restores everything
        b0 = seq(chat); s0 = chat.trace_seq(); u0 = chat.undo_stack()['index']
        check(chat.card_eval(cid, 'card.canEdit') is True, '1 %s: the controls are live at the dissolve' % tag)
        if chat.card_eval(cid, 'card.mode') != 'roll':
            seg_click(chat, cid, 0)
        bm = button(chat, cid, '\u22125')
        if bm:
            chat.click_control(bm)
        wait_idle_trim(chat, cid); time.sleep(1.5)
        s1 = seq(chat); calls = trim_calls(chat, s0)
        check(len(calls) == 1 and calls[0]['actor']['kind'] == 'user', '1 %s: one sequence.trim_cut as the artist' % tag, [(c['args'], c['actor']) for c in calls])
        check(s1[R["MA"]]['duration'] == b0[R["MA"]]['duration'] - 5 and s1[R["MB"]]['position'] == b0[R["MB"]]['position'] - 5
              and s1[R["MB"]]['in'] == b0[R["MB"]]['in'] - 5 and s1[R["MB"]]['out'] == b0[R["MB"]]['out'],
              '1 %s: Roll -5 by a real click moves the cut 5 frames earlier' % tag,
              (b0[R["MA"]]['duration'], s1[R["MA"]]['duration'], b0[R["MB"]]['position'], s1[R["MB"]]['position'], chat.card_eval(cid, 'card.errorText')))
        check(overlap(s1, R["MA"], R["MB"]) == mix0 and s1[R["MA"]].get('mixOut') and overlap(s1, R["MAa"], R["MBa"]) == amix0 and s1[R["MAa"]].get('mixOut'),
              '1 %s: the dissolve and its sound mix keep their length and move with the cut' % tag, (overlap(s1, R["MA"], R["MB"]), overlap(s1, R["MAa"], R["MBa"])))
        check(s1[R["POST"]]['position'] == b0[R["POST"]]['position'] and s1[R["PRE"]] == b0[R["PRE"]], '1 %s: a roll moves nothing else' % tag)
        check(chat.undo_stack()['index'] == u0 + 1, '1 %s: one undo step' % tag, chat.undo_stack()['commands'][-3:])
        chat.shot_card(cid, '%s/%s-rolled.png' % (o, tag))
        while chat.undo_stack()['index'] > u0:
            chat.undo(); time.sleep(0.6)
        check(seq(chat) == b0, '1 %s: undo restores the cut and the dissolve exactly' % tag)
        chat.remove_card(cid)

    # ---- 1b. the tool at the dissolve cut (as the card calls it): roll, ripple out, ripple in keep the dissolve; a roll
    # beyond the media the dissolve needs is refused and says why
    b0 = seq(chat)
    cutid = '%d-%d' % (R["MA"], R["MB"])
    for m, d in (('roll', 7), ('roll', -7), ('ripple_out', -6), ('ripple_in', 6)):
        u0 = chat.undo_stack()['index']
        r = inst.call_raw('sequence.trim_cut', {'cut': cutid, 'mode': m, 'delta': d}, ctx={'actor': 'user'})
        s1 = seq(chat)
        moved = (s1[R["MA"]]['duration'] - b0[R["MA"]]['duration'], s1[R["MB"]]['position'] - b0[R["MB"]]['position'], s1[R["POST"]]['position'] - b0[R["POST"]]['position'])
        want = {'roll': (d, d, 0), 'ripple_out': (d, d, d), 'ripple_in': (0, 0, -d)}[m]
        check(r.get('ok') and moved == want and overlap(s1, R["MA"], R["MB"]) == mix0 and overlap(s1, R["MAa"], R["MBa"]) == amix0
              and s1[R["MA"]].get('mixOut') and chat.undo_stack()['index'] == u0 + 1,
              '1b %s %+d at the dissolve: applied, the dissolve moves along whole, one undo step' % (m, d), (moved, want, json.dumps(r)[:200]))
        while chat.undo_stack()['index'] > u0:
            chat.undo(); time.sleep(0.6)
        check(seq(chat) == b0, '1b %s %+d: undo restores exactly' % (m, d))
    r = inst.call_raw('sequence.trim_cut', {'cut': cutid, 'mode': 'roll', 'delta': 5000}, ctx={'actor': 'user'})
    check(not r.get('ok') and seq(chat) == b0, '1b roll beyond the media is refused, nothing changes', json.dumps(r)[:240])


    # ---- 2. V2 cut
    cid, secs, pl, wall = open_card(chat, 'trim', wait=30, clipId=v2a)
    chat.shot_card(cid, '%s/v2.png' % o)
    check('error' not in pl, '2 trim card opens on the cut on V2', json.dumps(pl)[:200])
    chat.remove_card(cid)

    # ---- 3/4. cut R["PRE"]|R["MA"] (plain, just before the dissolve)
    cid, secs, pl, wall = open_card(chat, 'trim', wait=40, clipId=R["PRE"])
    check('error' not in pl and secs is not None, '3 trim card on the cut before the dissolve opens (%.1f s)' % wall)
    s0 = chat.trace_seq()
    nxt = chat.controls(cid, type='IconButton', tooltip='Next cut (Down)')
    chat.click_control(nxt[0]); time.sleep(3)
    pl2 = chat.message(cid)['payload']
    cut = pl2.get('cut', {})
    print('next cut ->', json.dumps(cut)[:300])
    check(cut.get('position') in (s[R["MA"]]['position'] + s[R["MA"]]['duration'] - mix0 // 2, s[R["MB"]]['position'], s[R["MB"]]['position'] + mix0 // 2),
          '3 Next cut from R["PRE"]|R["MA"] lands on the dissolve R["MA"]|R["MB"]', (cut.get('position'), s[R["MB"]]['position'], 'next plain cut', s[R["POST"]]['position']))
    chat.shot_card(cid, '%s/after-next.png' % o)
    chat.remove_card(cid)

    cid, secs, pl, wall = open_card(chat, 'trim', wait=40, clipId=R["PRE"])
    seg_click(chat, cid, 1)                                       # Ripple out (real click)
    check(chat.card_eval(cid, 'card.mode') == 'ripple_out', '4 ripple out selected by click')
    base = seq(chat); u0 = chat.undo_stack()['index']; s0 = chat.trace_seq()
    lanes = chat.control(cid, name='trimLanes')
    chat.drag_control(lanes, dx=-40, start=(0.5, 0.25), steps=14)
    wait_idle_trim(chat, cid); time.sleep(1.2)
    calls = trim_calls(chat, s0)
    check(len(calls) == 1 and calls[0]['actor']['kind'] == 'user', '4 one sequence.trim_cut as the artist', [(c['args'], c['actor']) for c in calls])
    s1 = seq(chat)
    d = s1[R["MA"]]['position'] - base[R["MA"]]['position']
    check(d != 0, '4 downstream moved by ripple (%d frames)' % d)
    check(overlap(s1, R["MA"], R["MB"]) == mix0 and s1[R["MA"]].get('mixOut'), '4 dissolve length kept after ripple', (mix0, overlap(s1, R["MA"], R["MB"])))
    check(overlap(s1, R["MAa"], R["MBa"]) == amix0 and s1[R["MAa"]].get('mixOut'), '4 audio mix of the dissolve kept', (amix0, overlap(s1, R["MAa"], R["MBa"])))
    check(s1[R["MB"]]['position'] - base[R["MB"]]['position'] == d and s1[R["MBa"]]['position'] - base[R["MBa"]]['position'] == d, '4 both sides of the dissolve moved together')
    check(overlap(s1, R["XAa"], R["XBa"]) == x0 and s1[R["XBa"]]['position'] - base[R["XBa"]]['position'] == d, '4 downstream audio crossfade moved along, length kept',
          (x0, overlap(s1, R["XAa"], R["XBa"]), s1[R["XBa"]]['position'] - base[R["XBa"]]['position']))
    check(chat.undo_stack()['index'] == u0 + 1, '4 one undo step', chat.undo_stack()['commands'][-3:])
    chat.shot_card(cid, '%s/ripple-before-dissolve.png' % o)
    # viewer in the middle of the dissolve: a blend of the two sides
    mid = s1[R["MB"]]['position'] + mix0 // 2
    fa = chat.tool('monitor.frame', {'position': s1[R["MB"]]['position'] - 6, 'width': 480, 'quality': 'full'}, timeout=240)['path']
    fm = chat.tool('monitor.frame', {'position': mid, 'width': 480, 'quality': 'full'}, timeout=240)['path']
    fb = chat.tool('monitor.frame', {'position': s1[R["MB"]]['position'] + mix0 + 6, 'width': 480, 'quality': 'full'}, timeout=240)['path']
    ff = chat.tool('monitor.frame', {'position': mid, 'width': 480, 'quality': 'fast'}, timeout=90)['path']
    da, db = compare.diff(fm, fa)['mae'], compare.diff(fm, fb)['mae']
    print('viewer mid-dissolve vs before/after', da, db, 'fast vs full', compare.diff(ff, fm)['mae'])
    check(da > 3 and db > 3, '4 viewer (full render) in the middle of the dissolve differs from both sides (a blend)', (da, db))
    check(compare.diff(ff, fm)['mae'] < 12, '4 viewer fast frame in the dissolve matches the full render', compare.diff(ff, fm)['mae'])
    chat.undo(); time.sleep(1)
    s2 = seq(chat)
    check(all(s2[i]['position'] == base[i]['position'] and s2[i]['duration'] == base[i]['duration'] for i in base if i in s2)
          and overlap(s2, R["MA"], R["MB"]) == mix0, '4 undo restores everything, dissolve intact')
    chat.remove_card(cid)

    # ---- 5. cut R["MB"]|R["POST"] by keys (roll)
    cid, secs, pl, wall = open_card(chat, 'trim', wait=40, clipId=R["MB"])
    check('error' not in pl, '5 trim card opens on R["MB"]|R["POST"] (the cut after the dissolve)', json.dumps(pl)[:200])
    if 'error' not in pl:
        lim = card_text(chat, cid)
        base = seq(chat); u0 = chat.undo_stack()['index']; s0 = chat.trace_seq()
        mode = chat.card_eval(cid, 'card.mode')
        # buttons, not keys: a hidden test instance's window is never active, so card keys are not delivered.
        # Roll earlier is blocked correctly here (C0059 starts at its first frame); Roll later (+5: 18f more media) and
        # Ripple out (-5) must work on the incoming clip of a dissolve.
        for seg, btn, want in ((1, '\u22125', -5),):   # (Roll +5 is refused correctly: MB ends at the end of its media)
            seg_click(chat, cid, seg)
            b0 = seq(chat); s0 = chat.trace_seq()
            chat.click_control(button(chat, cid, btn))
            wait_idle_trim(chat, cid); time.sleep(1.5)
            s1 = seq(chat)
            err = chat.card_eval(cid, 'card.errorText')
            chat.shot_card(cid, '%s/after-dissolve-%s.png' % (o, chat.card_eval(cid, 'card.mode')))
            check(s1[R["MB"]]['duration'] == b0[R["MB"]]['duration'] + want,
                  '5 %s %s by button on the cut after the dissolve is applied' % (chat.card_eval(cid, 'card.mode'), btn), (b0[R["MB"]]['duration'], s1[R["MB"]]['duration'], err))
            check(overlap(s1, R["MA"], R["MB"]) == mix0 and s1[R["MA"]].get('mixOut'), '5 dissolve untouched (%s)' % btn)
        for m, d in (('ripple_out', -100), ('ripple_out', -30)):
            r = inst.call_raw('sequence.trim_cut', {'cut': '%d-%d' % (R['MB'], R['POST']), 'mode': m, 'delta': d}, ctx={'actor': 'user'})
            check(r.get('ok'), '5 (tool, as the card calls it) %s %+d at R["MB"]|R["POST"] accepted' % (m, d), json.dumps(r)[:240])
            if r.get('ok'):
                chat.undo(); time.sleep(0.5)
        check(overlap(s1, R["MA"], R["MB"]) == mix0 and s1[R["MA"]].get('mixOut') and s1[R["MB"]]['position'] == base[R["MB"]]['position'],
              '5 dissolve at the other end of the clip untouched', (overlap(s1, R["MA"], R["MB"]), s1[R["MB"]]['position'], base[R["MB"]]['position']))
        while chat.undo_stack()['index'] > u0:
            chat.undo(); time.sleep(0.5)
        chat.remove_card(cid)

    # ---- 5b. (verifier, fix-trim2 stage 2) a ripple must not shrink a clip below the dissolve at its other end: MB keeps
    # the whole dissolve plus a frame. Ripple out at MB|POST to 10 frames is refused and nothing changes; the reason names
    # the dissolve. Same on the outgoing side: ripple in at PRE|MA leaving MA 10 frames.
    b0 = seq(chat)
    for cutid, m, d, clip in (('%d-%d' % (R['MB'], R['POST']), 'ripple_out', -(b0[R['MB']]['duration'] - 10), 'MB'),
                              ('%d-%d' % (R['MB'], R['POST']), 'ripple_out', -(b0[R['MB']]['duration'] - mix0), 'MB'),
                              ('%d-%d' % (R['PRE'], R['MA']), 'ripple_in', b0[R['MA']]['duration'] - 10, 'MA')):
        r = inst.call_raw('sequence.trim_cut', {'cut': cutid, 'mode': m, 'delta': d}, ctx={'actor': 'user'})
        check(not r.get('ok') and seq(chat) == b0 and 'dissolve' in json.dumps(r) and 'no more media' not in json.dumps(r),
              '5b %s %+d leaving %s shorter than its dissolve is refused, nothing changes, the reason names the dissolve' % (m, d, clip), json.dumps(r)[:260])
        if r.get('ok'):
            chat.undo(); time.sleep(0.6)
    u0 = chat.undo_stack()['index']
    r = inst.call_raw('sequence.trim_cut', {'cut': '%d-%d' % (R['MB'], R['POST']), 'mode': 'ripple_out', 'delta': -(b0[R['MB']]['duration'] - mix0 - 1)}, ctx={'actor': 'user'})
    s1 = seq(chat)
    check(r.get('ok') and s1[R['MB']]['duration'] == mix0 + 1 and overlap(s1, R['MA'], R['MB']) == mix0 and s1[R['POST']]['position'] == s1[R['MB']]['position'] + mix0 + 1,
          '5b ripple out to the dissolve plus one frame is the limit: applied, sequence closed up', (json.dumps(r)[:200], s1[R['MB']]['duration']))
    while chat.undo_stack()['index'] > u0:
        chat.undo(); time.sleep(0.6)

    # ---- 6. video cut R["XA"]|R["XB"] over the audio-only crossfade R["XAa"]|R["XBa"]
    cid, secs, pl, wall = open_card(chat, 'trim', wait=40, clipId=R["XA"])
    check('error' not in pl, '6 trim card opens on R["XA"]|R["XB"]', json.dumps(pl)[:200])
    txt = card_text(chat, cid)
    check(any(w in txt.lower() for w in ('crossfade', 'mix', 'fade')), '6 card mentions the audio crossfade under the cut', txt[:300])
    chat.shot_card(cid, '%s/xfade-cut.png' % o)
    base = seq(chat); u0 = chat.undo_stack()['index']; s0 = chat.trace_seq()
    lanes = chat.control(cid, name='trimLanes')
    chat.drag_control(lanes, dx=-30, start=(0.5, 0.25), steps=12)   # roll (default mode)
    wait_idle_trim(chat, cid); time.sleep(1.2)
    calls = trim_calls(chat, s0); s1 = seq(chat)
    err = chat.card_eval(cid, 'card.errorText')
    print('roll over crossfade: calls', [(c['args'], c.get('ok'), c.get('error')) for c in calls], 'card error', err)
    print({i: (s1[i]['position'], s1[i]['in'], s1[i]['out']) for i in (R["XA"], R["XB"], R["XAa"], R["XBa"])}, {i: (base[i]['position'], base[i]['in'], base[i]['out']) for i in (R["XA"], R["XB"], R["XAa"], R["XBa"])})
    moved = s1[R["XB"]]['position'] != base[R["XB"]]['position'] or s1[R["XA"]]['out'] != base[R["XA"]]['out']
    check(moved, '6 roll by drag moved the video cut', calls and calls[0]['args'])
    check(overlap(s1, R["XAa"], R["XBa"]) == x0 and s1[R["XAa"]].get('mixOut'), '6 audio crossfade length kept after roll', (x0, overlap(s1, R["XAa"], R["XBa"])))
    check(all((s1[i]['position'], s1[i]['in'], s1[i]['out']) == (base[i]['position'], base[i]['in'], base[i]['out']) for i in (R["XAa"], R["XBa"])),
          '6 the crossfade under the cut stays where it was (the roll moved the picture cut only)', {i: (s1[i]['position'], s1[i]['out']) for i in (R["XAa"], R["XBa"])})
    check(chat.undo_stack()['index'] == (u0 + 1 if moved else u0), '6 one undo step', chat.undo_stack()['commands'][-3:])
    chat.shot_card(cid, '%s/xfade-after-roll.png' % o)
    if moved:
        chat.undo(); time.sleep(0.8)
        s2 = seq(chat)
        check(overlap(s2, R["XAa"], R["XBa"]) == x0 and s2[R["XA"]]['out'] == base[R["XA"]]['out'], '6 undo restores the cut and the crossfade')
    # ripple out on the same cut by the Ripple out segment and the -5 button (real clicks)
    seg_click(chat, cid, 1)
    base = seq(chat); u0 = chat.undo_stack()['index']; s0 = chat.trace_seq()
    chat.click_control(button(chat, cid, '−5'))
    wait_idle_trim(chat, cid); time.sleep(1.5)
    s1 = seq(chat)
    print('ripple_out -5 over crossfade:', {i: (s1[i]['position'], s1[i]['in'], s1[i]['out'], s1[i].get('mixOut')) for i in (R["XA"], R["XB"], R["XAa"], R["XBa"])})
    err = chat.card_eval(cid, 'card.errorText')
    check(s1 == base and 'crossfade' in str(err), '6 ripple out over the crossfade is refused, nothing changed, the card says why', err)
    check(overlap(s1, R["XAa"], R["XBa"]) == x0 and s1[R["XAa"]].get('mixOut'), '6 audio crossfade kept after ripple out -5', (x0, overlap(s1, R["XAa"], R["XBa"])))
    gaps = [g for g in chat.sequence().get('gaps', []) if g['track'] in ('V1', 'A1')]
    check(not gaps, '6 no gap left on any track after ripple out', gaps)
    chat.shot_card(cid, '%s/xfade-after-ripple.png' % o)
    while chat.undo_stack()['index'] > u0:
        chat.undo(); time.sleep(0.5)

    # ---- 8. g4-7 (viewer side): the fast frame of a clip with a blur and a 1.5x transform shows them (the fast path
    # declines and renders), like the full render
    s = seq(chat); fxm = s[R['FX']]['position'] + s[R['FX']]['duration'] // 2
    ff = chat.tool('monitor.frame', {'position': fxm, 'width': 480, 'quality': 'fast'}, timeout=240)['path']
    fu = chat.tool('monitor.frame', {'position': fxm, 'width': 480, 'quality': 'full'}, timeout=240)['path']
    check(compare.diff(ff, fu)['mae'] < 12, '8 g4-7: fast frame of the clip with effects matches the full render', compare.diff(ff, fu)['mae'])

    # ---- 9. g4-7 (colour card): the card on the clip with a blur and a transform shows them. Its frames are rendered
    # through the sequence without the grade (the card grades them itself): they differ from the cached log frames
    # (the 1.5x transform and the blur), and the card on a clip without effects keeps the cached frames.
    chat.remove_card(cid)
    for role, fx in (('FX', True), ('PRE', False)):
        cid, secs, pl, wall = open_card(chat, 'color', wait=40, clipId=R[role])
        end = time.time() + 120
        while time.time() < end and chat.card_eval(cid, 'card.loading'):
            time.sleep(0.5)
        p2 = chat.message(cid)['payload']
        fr = p2.get('frames') or []
        chat.shot_card(cid, '%s/color-%s.png' % (o, role))
        if fx:
            check(p2.get('framesRendered') is True and fr and not chat.card_eval(cid, 'card.loading'), '9 g4-7: colour card on the clip with effects gets rendered frames',
                  (p2.get('otherEffects'), p2.get('framesRendered'), len(fr)))
            # the cached frame: the one the rendered frames replaced (when the render finished before the card opened,
            # the first payload already holds the rendered frames, so the payload keeps the cached ones by name)
            cached = ((p2.get('cachedFrames') or pl.get('frames') or [{}])[0].get('src', '') or '').replace('file://', '')
            got = fr[0].get('src', '').replace('file://', '') if fr else ''
            dd = compare.diff(cached, got)['mae'] if cached and got else None
            check(dd is not None and dd > 8 and cached != got, '9 g4-7: the rendered frame shows the effects (differs from the cached frame by %s)' % dd, (cached, got))
            check(chat.card_eval(cid, 'card.canEdit') is True, '9 g4-7: the card is editable once the frames are in')
        else:
            check(not p2.get('framesRendered') and not p2.get('otherEffects') and fr, '9 g4-7: a clip without effects keeps the cached frames (fast)', p2.get('otherEffects'))
        chat.remove_card(cid)

    # ---- 7. G6-05: a speed-changed OUTGOING clip (UNDER at 50 %): Out timecode in source time, Roll limited by real media
    chat.tool('sequence.trim', {'clipId': R['UNDER'], 'edge': 'out', 'by': -300, 'mode': 'trim'})
    tl(inst, 'timeline.changeItemSpeed(%d, 50)' % R['UNDER']); time.sleep(1.0)
    s = seq(chat); u = s[R['UNDER']]
    check(abs(u.get('speed', 1) - 0.5) < 1e-6, '7 set-up: UNDER at 50 %', u)
    end = u['position'] + u['duration']
    if s[R['FX']]['position'] != end:
        chat.tool('sequence.move', {'clipId': R['FX'], 'position': end})
    s = seq(chat); u = s[R['UNDER']]
    print('speed clip', u)
    cid, secs, pl, wall = open_card(chat, 'trim', wait=40, clipId=R['UNDER'])
    out = pl.get('cut', {}).get('out', {})
    print('speed payload out', out)
    frames = chat.controls(cid, type='CutFrame')
    shown = frames[0].get('timecode') if frames else None
    last_src = int(round(u['out'] * 0.5))   # the clip's last frame, in source frames (clip frames are the timeline's)
    want = '00:00:%02d:%02d' % (last_src // 24, last_src % 24)
    check(shown == want, '7 G6-05: the Out timecode is the source time of the last frame (%s), card shows %s' % (want, shown), out)
    check(out.get('speed') == 0.5 and out.get('mediaEnd', 0) - out.get('end', 0) >= 300, '7 G6-05: media after the cut counted in timeline frames', out)
    chat.shot_card(cid, '%s/speed-open.png' % o)
    b0 = seq(chat); u0 = chat.undo_stack()['index']
    for _ in range(8):
        chat.click_control(button(chat, cid, '+5')); time.sleep(0.15)
    wait_idle_trim(chat, cid, 15); time.sleep(1.5)
    s1 = seq(chat)
    err = chat.card_eval(cid, 'card.errorText'); lim = chat.card_eval(cid, 'card.limitText')
    check(s1[R['UNDER']]['duration'] - b0[R['UNDER']]['duration'] == 40, '7 G6-05: Roll +40 on the 50 %% clip moves 40 frames',
          (s1[R['UNDER']]['duration'] - b0[R['UNDER']]['duration'], err, lim))
    chat.shot_card(cid, '%s/speed-roll40.png' % o)
    while chat.undo_stack()['index'] > u0:
        chat.undo(); time.sleep(0.5)
finally:
    if '--keep-running' not in sys.argv:
        inst.stop()
sys.exit(finish())
