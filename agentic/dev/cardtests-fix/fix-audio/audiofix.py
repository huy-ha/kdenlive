#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Checks of the audio card and the tools under it (audio.set_gain, audio.mute, audio.measure, audio.normalize), with
real input where the artist would use the mouse or keyboard.

Synthetic media only: the card test kit's ffmpeg test patterns ingested through the real pipeline, plus a long sine
tone and a short tone made here with ffmpeg. Uses the card test kit (agentic/dev/cardtests/common of the card-tester
work tree, read only; CARDTESTS_KIT to point elsewhere) through fix-foundation's helpers; the instance runs THIS
tree's build (KDL_BUILD, default ../_build/<tree name>) as instance "fix-audio".

  python audiofix.py [--only a,b,...] [--keep]

Sections (PASS / FAIL lines; the exit code is the number of failures):
  payload   ui.open_panel audio: rows in timeline order with their track (audio-11), seconds and thumbnails
            (audio-5, audio-12); the estimate is weighted by duration (audio-5)
  tip       the slider tooltip of a row at the card's right edge stays inside the window (audio-13)
  play      the Play button plays the clip's range (monitor.play_range) and flags nothing (audio-7)
  measure   an unmeasured long clip: rows say Measuring while cached rows show their level at once, the status line
            counts, Normalise all waits; rows do not move when it ends (audio-4)
  mix       "Measure mix" (real click): the status line says so with the seconds while it runs, the figure turns
            measured; the render covers the sequence only, per call, audio only, faster than real time, leaves no file
            (audio-5, audio-6, g4-9); rows never move meanwhile
  normal    Normalise all (real click) offers the card's Undo (audio-10), which restores the gains in one step
  mute      the mute undo step reads "Mute clip" (audio-13)
  gone      a deleted clip's row turns into a record (no slider, no mute, no play); Edit > Undo brings it back live
  xfade     two clips that overlap in a crossfade: the rows say so; the overlap's loudness can be measured (g4-9)
  restart   three cards (drag; drag + undo; Broadcast + Normalise all), saved restart: rows show the project's gains,
            the outcome line and target are kept (audio-3)
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'fix-foundation'))
import foundation as F  # noqa: E402  (sets up the kit path and KDL_BUILD)
from foundation import check, wait_for, show, undo_index, seq_clips  # noqa: E402
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)
from common import library  # noqa: E402

FFMPEG = library.FFMPEG
CACHE = os.path.expanduser('~/Library/Caches/kdenlive/agentic/audio')


# ---------------------------------------------------------------------------------------------------------------- helpers
def rows_of(chat, cid):
    """[{clipId, gain, muted, measured, note, error, gone, meta, position}] as the card's model holds them."""
    js = ("(function(){var m=null;function f(o){if(!o||m)return;if(o.count!==undefined&&o.get&&o.count>=0&&o.get(0)&&o.get(0).clipId!==undefined){m=o;return}"
          "var c=o.children||[];for(var i=0;i<c.length;i++)f(c[i]);var d=o.data||[];for(var j=0;j<d.length;j++)if(d[j]&&d[j].get)f(d[j])}f(card);"
          "if(!m)return '[]';var r=[];for(var k=0;k<m.count;k++){var x=m.get(k);r.push({clipId:x.clipId,gain:x.gain,muted:x.muted,"
          "measured:isNaN(x.measured)?null:x.measured,note:x.note,error:x.error,gone:x.gone,meta:x.meta,position:x.position,name:x.name,thumb:x.thumb})}"
          "return JSON.stringify(r)})()")
    import json
    return json.loads(chat.card_eval(cid, js) or '[]')


def project_gains(chat):
    return {str(c['clipId']): c.get('gain') for c in chat.as_user('audio.measure', {'all': True}).get('clips', [])}


def audio_rows(chat, cid):
    items = chat.card_items(cid)
    return items, chat.controls(cid, type='AudioRow', items=items)


def row_ctl(chat, cid, clip):
    items, rs = audio_rows(chat, cid)
    for r in rs:
        if str(r.get('clipId')) == str(clip):
            return items, r
    return items, None


def row_ys(chat, cid):
    return [round(r['y'], 1) for r in audio_rows(chat, cid)[1]]


def tone(path, seconds, freq=500, volume=0.3):
    if not os.path.exists(path):
        subprocess.run([FFMPEG, '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'sine=frequency=%d:sample_rate=48000' % freq,
                        '-t', str(seconds), '-af', 'volume=%s' % volume, '-c:a', 'pcm_s16le', path], check=True)
    return path


def import_clip(chat, path):
    r = chat.as_user('library.import', {'paths': [path]}, timeout=180)
    got = (r.get('clips') or []) + (r.get('existing') or [])
    return str(got[0].get('bin') if isinstance(got[0], dict) else got[0])


def programme_dirs():
    return glob.glob(os.path.join(CACHE, 'programme*'))


# ---------------------------------------------------------------------------------------------------------------- sections
def sec_payload(chat, media):
    a2 = [c for c in seq_clips(chat) if c['track'] == 'A1']
    # a music bed on A2 under the first clip (audio-11)
    have = [c for c in seq_clips(chat) if c['track'] == 'A2']
    if have:     # --reuse: placed by an earlier run
        ins = have[0]
    else:
        bid = import_clip(chat, tone(os.path.join(media, 'music_bed.wav'), 8, 300, 0.1))
        ins = chat.as_user('sequence.insert', {'binId': bid, 'track': 'A2', 'position': 0})
    music = ins.get('id') or (ins.get('clip') or {}).get('id')
    check('payload: a music clip goes on A2 (set-up)', music is not None, ins)
    cid = chat.open_panel('audio')
    chat.wait_complete(cid, timeout=60)
    p = chat.message(cid)['payload']
    clips = p.get('clips', [])
    pos = [(c['position'], c['track']) for c in clips]
    check('payload: rows in timeline order, A1 before A2 at the same place (audio-11)', pos == sorted(pos), pos)
    rs = rows_of(chat, cid)
    mrow = [r for r in rs if r['clipId'] == str(music)]
    check('payload: the A2 clip is the second row and says A2 (audio-11)', bool(mrow) and rs.index(mrow[0]) == 1 and mrow[0]['meta'].startswith('A2'),
          [(r['name'], r['meta']) for r in rs])
    check('payload: every row has its length in seconds (audio-5)', all(c.get('duration_s') for c in clips), [c.get('duration_s') for c in clips])
    video = [c for c in clips if c['track'] == 'A1']
    check('payload: clips from the ingest have their thumbnail (audio-12)', all(str(c.get('thumb', '')).startswith('file://') for c in video),
          [c.get('thumb') for c in video])
    # the estimate is weighted by duration: compare with a weighted sum over the card's own figures
    import json
    import math
    prog = json.loads(chat.card_eval(cid, 'JSON.stringify(card.programme)'))
    rs = rows_of(chat, cid)
    dur = {str(c['clipId']): c['duration_s'] for c in clips}
    e = d = 0.0
    for r in rs:
        if r['measured'] is None or r['muted']:
            continue
        e += dur[r['clipId']] * 10 ** ((r['measured'] + r['gain']) / 10)
        d += dur[r['clipId']]
    w = 10 * math.log10(e / d) if d else float('nan')
    check('payload: the programme estimate is weighted by clip length (audio-5)', abs(prog['lufs'] - w) < 0.15, (prog['lufs'], w))
    unweighted = 10 * math.log10(sum(10 ** ((r['measured'] + r['gain']) / 10) for r in rs if r['measured'] is not None) / len(rs))
    print('    estimate %.2f, weighted %.2f, unweighted %.2f' % (prog['lufs'], w, unweighted))
    chat.park_pointer()
    chat.shot_card(cid, os.path.join(OUT, 'payload.png'))
    return cid, music


def sec_play(chat, cid):
    items, rs = audio_rows(chat, cid)
    r = rs[0]
    play = [b for b in Chat.inside(items, r, type='IconButton') if 'Play' in (b.get('tooltip') or '')]
    s0 = chat.trace_seq()
    chat.click_control(show(chat, cid, play[0]))
    time.sleep(1.5)
    calls = [e for e in chat.trace(type='tool.call', since_seq=s0) if str(e.get('tool', '')).startswith('monitor')]
    check('play: the Play button plays the clip\'s range (audio-7)', any(e['tool'] == 'monitor.play_range' for e in calls), [e['tool'] for e in calls])
    rr = rows_of(chat, cid)[0]
    check('play: the row says nothing and nothing is flagged (audio-7)', not rr['note'] and chat.card_eval(cid, 'card.flaggedCount') == 0,
          (rr['note'], chat.card_eval(cid, 'card.flaggedCount')))
    chat.tool('monitor.pause', {})


def sec_tip(chat, cid):
    """audio-13: the slider tooltip of a row at the card's right edge stays inside the window."""
    items, rs = audio_rows(chat, cid)
    sl = Chat.inside(items, rs[-1], type='Slider')
    sl = show(chat, cid, sl[0])
    chat.click(sl['x'] + sl['w'] - 6, sl.cy, kind='move')
    js = ("(function(){var t=null;function f(o,d){if(!o||t||d>60)return;if(o.delay!==undefined&&o.shown!==undefined&&o.visible&&o.opened){t=o;return}"
          "var c=o.children||[];for(var i=0;i<c.length;i++)f(c[i],d+1);var a=o.data||[];for(var j=0;j<a.length;j++)if(a[j]&&a[j]!==o)f(a[j],d+1)}f(card,0);"
          "if(!t)return '';var pi=t.contentItem.parent;var p=pi.mapToItem(null,0,0);return JSON.stringify([p.x,pi.width,card.Window.width,t.text])})()")
    import json
    got = wait_for(lambda: chat.card_eval(cid, js), 4, 0.2)
    v = json.loads(got) if got else None
    check('tip: the last row\'s slider tooltip stays inside the window (audio-13)', bool(v) and v[0] >= 0 and v[0] + v[1] <= v[2] + 0.5, v)
    chat.shot_window(os.path.join(OUT, 'tip.png'))
    chat.park_pointer()


def sec_measure(chat, media):
    """audio-4: a never-measured long clip next to cached ones."""
    bid = import_clip(chat, tone(os.path.join(media, 'long_tone.wav'), 15 * 60, 500, 0.2))
    end = max(c['position'] + c['duration'] for c in seq_clips(chat))
    ins = chat.as_user('sequence.insert', {'binId': bid, 'track': 'A1', 'position': end + 24})
    long_id = str(ins.get('id') or (ins.get('clip') or {}).get('id'))
    cid = chat.post_card('audio', {'sequence': chat.tool('project.info')['activeSequence'], 'sequenceName': 'synthetic',
                                   'clips': [{'clipId': int(c['id']), 'name': c.get('name', '')} for c in seq_clips(chat) if c['track'] == 'A1']})
    chat.ensure_visible(cid)
    seen = {}
    t0 = time.time()
    y0 = None
    while time.time() - t0 < 60:
        rs = rows_of(chat, cid)
        measuring = chat.card_eval(cid, 'card.measuring')
        if y0 is None:
            y0 = row_ys(chat, cid)
        cached = [r for r in rs if r['clipId'] != long_id]
        lr = [r for r in rs if r['clipId'] == long_id]
        if measuring and lr and lr[0]['measured'] is None and cached and all(r['measured'] is not None for r in cached):
            seen['partial'] = True
            items = chat.card_items(cid)
            txt = ' | '.join(chat.texts(items))
            seen['rowsay'] = 'Measuring' in txt and 'Not measured' not in txt
            seen['count'] = ('Measuring %d of %d shots' % (len(cached), len(rs))) in txt or ('of %d shots' % len(rs)) in txt
            btn = chat.controls(cid, type='Button', text='Even all levels', items=items)
            seen['normwait'] = bool(btn) and btn[0].get('enabled') is False
            chat.park_pointer()
            chat.shot_card(cid, os.path.join(OUT, 'measuring.png'))
            break
        time.sleep(0.15)
    check('measure: cached clips show their level while a long clip is still measured (audio-4)', seen.get('partial'), seen)
    check('measure: ... the long clip\'s row says Measuring, no row says Not measured (audio-4)', seen.get('rowsay'), seen)
    check('measure: ... the status line counts the clips measured (audio-4)', seen.get('count'), seen)
    check('measure: ... Normalise all waits (audio-4)', seen.get('normwait'), seen)
    done = wait_for(lambda: not chat.card_eval(cid, 'card.measuring') and rows_of(chat, cid)[-1]['measured'] is not None, 120, 0.5)
    check('measure: the long clip gets its level (audio-4)', bool(done), rows_of(chat, cid)[-1])
    check('measure: the rows did not move when measuring ended', row_ys(chat, cid) == y0, (y0, row_ys(chat, cid)))
    chat.as_user('sequence.remove', {'clipIds': [int(long_id)]})
    chat.remove_card(cid)


def sec_mix(chat, cid):
    for d in programme_dirs():
        shutil.rmtree(d, ignore_errors=True) if os.path.isdir(d) else os.remove(d)
    chat.ensure_visible(cid)
    btn = chat.controls(cid, name='measureMix')
    check('mix: the card offers "Measure mix" (audio-5)', bool(btn), btn)
    if not btn:
        return
    check('mix: before, the figure is an estimate', chat.card_eval(cid, 'card.programme.measured') is False)
    y0 = row_ys(chat, cid)
    t0 = time.time()
    chat.click_control(show(chat, cid, btn[0]))
    status = wait_for(lambda: chat.card_eval(cid, 'card.measuringMix') and 'Measuring the mix' in ' '.join(chat.texts(chat.card_items(cid))), 3, 0.05)
    check('mix: while it runs the status line says so (g4-9)', bool(status) or chat.card_eval(cid, 'card.programme.measured'), status)
    y1 = row_ys(chat, cid)
    ok = wait_for(lambda: chat.card_eval(cid, 'card.programme.measured') is True, 120, 0.2)
    secs = time.time() - t0
    s = chat.sequence()
    seq_s = max(c['position'] + c['duration'] for c in s['clips']) / s['fps']
    check('mix: the figure turns measured', bool(ok), chat.card_eval(cid, 'JSON.stringify(card.programme)'))
    check('mix: measuring is faster than real time (audio-6)', secs < max(4.0, seq_s), '%.1f s for %.1f s' % (secs, seq_s))
    check('mix: rows never move while the mix is measured', y0 == y1 == row_ys(chat, cid), (y0, y1, row_ys(chat, cid)))
    r = chat.as_user('audio.measure', {'programme': True}, timeout=120)
    check('mix: the render covers the sequence only (audio-6)', abs(r.get('seconds', 0) - seq_s) < 0.2 and r.get('to') == max(c['position'] + c['duration'] for c in s['clips']),
          (r.get('seconds'), r.get('to'), seq_s))
    check('mix: no file is left behind, no fixed path is used (audio-6)', not programme_dirs(), programme_dirs())
    log = open(chat.inst.log_path()).read() if os.path.exists(chat.inst.log_path()) else ''
    del log
    prog = chat.card_eval(cid, 'JSON.stringify(card.programme)')
    print('    measured mix', r.get('lufs'), 'card', prog)
    chat.park_pointer()
    chat.shot_card(cid, os.path.join(OUT, 'mix.png'))


def sec_normal(chat, cid):
    chat.ensure_visible(cid)
    g0 = project_gains(chat)
    u0 = undo_index(chat)
    btn = chat.controls(cid, type='Button', text='Even all levels')
    chat.click_control(show(chat, cid, btn[0]))
    wait_for(lambda: chat.card_eval(cid, 'card.lastNote'), 30, 0.2)
    time.sleep(0.5)
    g1 = project_gains(chat)
    check('normal: Normalise all changed the gains in one step', g1 != g0 and undo_index(chat) == u0 + 1, (g0, g1, u0, undo_index(chat)))
    undo = [b for b in chat.controls(cid, type='Button', text='Undo') if b.get('visible', True)]
    check('normal: the card offers its Undo after Normalise all (audio-10)', bool(undo) and chat.card_eval(cid, 'card.canUndoNormalise') is True,
          chat.card_eval(cid, 'card.undoIndex'))
    chat.park_pointer()
    chat.shot_card(cid, os.path.join(OUT, 'normalised.png'))
    if undo:
        chat.click_control(show(chat, cid, undo[0]))
        ok = wait_for(lambda: project_gains(chat) == g0, 8, 0.3)
        time.sleep(0.6)
        rows = {r['clipId']: r['gain'] for r in rows_of(chat, cid)}
        check('normal: the card\'s Undo restores the gains, in the project and in the rows (audio-10)',
              bool(ok) and all(abs(rows[k] - g0[k]) < 0.05 for k in rows if k in g0), (g0, rows))
        time.sleep(1.0)
        check('normal: ... and its outcome line goes (it does not come back)', not chat.card_eval(cid, 'card.lastNote') and chat.card_eval(cid, 'card.undoSnapshot') is None,
              chat.card_eval(cid, 'card.lastNote'))
    # Edit > Undo of a normalisation made here: the rows follow and the outcome line goes
    chat.click_control(show(chat, cid, chat.controls(cid, type='Button', text='Even all levels')[0]))
    wait_for(lambda: chat.card_eval(cid, 'card.lastNote'), 30, 0.2)
    time.sleep(0.5)
    chat.tool('ui.trigger', {'name': 'edit_undo'})
    ok = wait_for(lambda: not chat.card_eval(cid, 'card.lastNote'), 6, 0.2)
    rows = {r['clipId']: r['gain'] for r in rows_of(chat, cid)}
    check('normal: Edit > Undo of the normalisation: rows show the gains before and the outcome line goes (audio-1)',
          bool(ok) and all(abs(rows[k] - g0[k]) < 0.05 for k in rows if k in g0), (chat.card_eval(cid, 'card.lastNote'), g0, rows))


def sec_mute(chat, cid):
    items, rs = audio_rows(chat, cid)
    mute = [b for b in Chat.inside(items, rs[0], type='IconButton') if (b.get('tooltip') or '') == 'Mute']
    chat.click_control(show(chat, cid, mute[0]))
    time.sleep(1.0)
    st = chat.tool('project.undo_stack', {})
    cmds = [str(c).strip() for c in st.get('commands', [])]
    top = cmds[st['index'] - 1] if cmds and st.get('index') else ''
    check('mute: the undo step reads "Mute clip" (audio-13)', top.endswith('Mute clip'), cmds[-3:])
    check('mute: the row shows it muted', rows_of(chat, cid)[0]['muted'] is True)
    chat.tool('ui.trigger', {'name': 'edit_undo'})
    ok = wait_for(lambda: rows_of(chat, cid)[0]['muted'] is False, 5, 0.2)
    check('mute: Edit > Undo of the mute shows in the row (audio-1)', bool(ok), rows_of(chat, cid)[0])


def sec_gone(chat, cid, victim):
    chat.as_user('sequence.remove', {'clipIds': [int(victim)]})
    gone = wait_for(lambda: any(r['clipId'] == str(victim) and r['gone'] for r in rows_of(chat, cid)), 6)
    check('gone: the deleted clip\'s row turns into a record', bool(gone), [(r['clipId'], r['gone'], r['error']) for r in rows_of(chat, cid)])
    items, r = row_ctl(chat, cid, victim)
    if r:
        sl = Chat.inside(items, r, type='Slider')
        btns = {b.get('tooltip'): b.get('enabled') for b in Chat.inside(items, r, type='IconButton')}
        check('gone: ... no gain slider, mute and play disabled', not [s for s in sl if s.get('visible', True)] and not any(btns.values()), (sl, btns))
        u0 = undo_index(chat)
        chat.drag(r['x'] + r['w'] - 60, r['y'] + r['h'] * 0.75, r['x'] + r['w'] - 90, r['y'] + r['h'] * 0.75, steps=6)
        time.sleep(0.8)
        check('gone: ... a drag on it writes nothing', undo_index(chat) == u0, (u0, undo_index(chat)))
        chat.park_pointer()
        chat.shot_card(cid, os.path.join(OUT, 'gone.png'))
    chat.tool('ui.trigger', {'name': 'edit_undo'})
    back = wait_for(lambda: any(r['clipId'] == str(victim) and not r['gone'] and not r['error'] for r in rows_of(chat, cid)), 6)
    check('gone: Edit > Undo brings the row back live', bool(back), [(r['clipId'], r['gone'], r['error']) for r in rows_of(chat, cid)])


def sec_xfade(chat):
    tl = lambda e: chat.inst.call('debug.qml', {'target': 'timeline', 'expr': e})  # noqa: E731  (set-up only)
    a1 = sorted([c for c in seq_clips(chat) if c['track'] == 'A1'], key=lambda c: c['position'])
    xa, xb = a1[0], a1[1]
    chat.as_user('sequence.trim', {'clipId': xa['partner'], 'edge': 'out', 'by': -24, 'mode': 'ripple'})
    chat.as_user('sequence.trim', {'clipId': xb['partner'], 'edge': 'in', 'by': 24, 'mode': 'ripple'})
    tl('timeline.unGroupSelection(%d)' % xb['id'])
    tl('timeline.mixClip(%d, -1)' % xb['id'])
    s = {c['id']: c for c in seq_clips(chat)}
    ov = s[xa['id']]['position'] + s[xa['id']]['duration'] - s[xb['id']]['position']
    check('xfade: set-up, the two audio clips overlap', ov > 0 and s[xa['id']].get('mixOut'), (ov, s[xa['id']]))
    cid = chat.open_panel('audio', clipIds=[xa['id'], xb['id']])
    chat.wait_complete(cid, timeout=60)
    rs = rows_of(chat, cid)
    check('xfade: both rows say they crossfade, and with which clip (g4-9)', len(rs) == 2 and 'crossfades into' in rs[0]['meta'] and 'crossfades from' in rs[1]['meta'] and rs[0]['meta'].endswith('1.0 s'),
          [r['meta'] for r in rs])
    x = chat.message(cid)['payload']['clips'][0].get('crossfadeOut') or {}
    t0 = time.time()
    m = chat.as_user('audio.measure', {'programme': True, 'from': x.get('from', 0), 'to': x.get('to', 0)}, timeout=120)
    check('xfade: the overlap\'s loudness can be measured on its own (g4-9)', m.get('range') is True and abs(m.get('seconds', 0) - x.get('seconds', -1)) < 0.06
          and isinstance(m.get('lufs'), (int, float)), (m, x, '%.1f s' % (time.time() - t0)))
    chat.park_pointer()
    chat.shot_card(cid, os.path.join(OUT, 'xfade.png'))


def sec_restart(chat, inst, start_kw):
    chat.clear()
    time.sleep(0.3)
    seqs = chat.tool('project.info').get('activeSequence')
    cards = []
    for _ in range(3):
        c = chat.open_panel('audio')
        chat.wait_complete(c, timeout=60)
        cards.append(c)
    A, B, C = cards
    # A: a drag
    items, rs = audio_rows(chat, A)
    sl = Chat.inside(items, rs[0], type='Slider')[0]
    chat.drag_control(show(chat, A, sl), dx=-25)
    time.sleep(1.0)
    # B: a drag then Edit > Undo
    items, rs = audio_rows(chat, B)
    sl = Chat.inside(items, rs[1], type='Slider')[0]
    chat.drag_control(show(chat, B, sl), dx=-25)
    time.sleep(1.0)
    chat.tool('ui.trigger', {'name': 'edit_undo'})
    time.sleep(1.5)
    # C: Broadcast + Normalise all
    seg = chat.controls(C, type='Segmented')[0]
    seg = show(chat, C, seg)
    chat.click(seg['x'] + seg['w'] * 5 / 6, seg.cy)
    time.sleep(0.5)
    chat.click_control(show(chat, C, chat.controls(C, type='Button', text='Even all levels')[0]))
    wait_for(lambda: chat.card_eval(C, 'card.lastNote'), 30, 0.2)
    note = chat.card_eval(C, 'card.lastNote')
    time.sleep(2.0)
    chat.tool('project.save', {})
    time.sleep(1.2)
    inst.call_raw('app.quit', {'force': True})
    time.sleep(1.5)
    inst.start(**start_kw)
    chat = Chat(inst)
    wait_for(lambda: all(any(m['id'] == c for m in chat.messages()) for c in cards), 20)
    pg = wait_for(lambda: project_gains(chat), 30, 1.0) or {}
    print('    active sequence before / after:', seqs, chat.tool('project.info').get('activeSequence'))
    for c, name in zip(cards, 'ABC'):
        try:
            chat.ensure_visible(c)
        except RuntimeError as ex:
            check('restart: card %s is shown' % name, False, ex)
            continue
        ok = wait_for(lambda c=c: all(abs(r['gain'] - pg.get(r['clipId'], 99)) < 0.05 for r in rows_of(chat, c)), 10, 0.3)
        check('restart: card %s shows the project\'s gains (audio-3)' % name, bool(ok), [(r['clipId'], r['gain'], pg.get(r['clipId'])) for r in rows_of(chat, c)])
    check('restart: card C keeps its outcome line and target (audio-3)', chat.card_eval(C, 'card.lastNote') == note and chat.card_eval(C, 'card.target.id') == 'broadcast',
          (note, chat.card_eval(C, 'card.lastNote'), chat.card_eval(C, 'card.target.id')))
    chat.ensure_visible(C)
    chat.park_pointer()
    chat.shot_card(C, os.path.join(OUT, 'restored-C.png'))
    return chat


OUT = ''


def main():
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='payload,tip,play,measure,mix,normal,mute,gone,xfade,restart')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--reuse', action='store_true', help='use the running instance (no fresh library)')
    a = ap.parse_args()
    only = a.only.split(',')
    inst = F.make_instance('fix-audio')
    OUT = os.path.join(os.path.dirname(inst.library_root), 'shots')
    os.makedirs(OUT, exist_ok=True)
    media = os.path.join(os.path.dirname(inst.library_root), 'audiofix-media')
    os.makedirs(media, exist_ok=True)
    if not (a.reuse and inst.running()):
        try:
            inst.stop()
        except Exception:  # noqa: BLE001
            pass
        for d in (inst.library_root, inst.chat_store):
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d, exist_ok=True)
        inst.start()
        chat = Chat(inst)
        chat.clear()
        print('library', os.path.basename(library.synthetic(inst)), flush=True)
    chat = Chat(inst)
    try:
        chat.clear()
        time.sleep(0.3)
        cid = None
        if any(s in only for s in ('payload', 'tip', 'play', 'mix', 'normal', 'mute', 'gone')):
            cid, music = sec_payload(chat, media)
        if 'tip' in only:
            sec_tip(chat, cid)
        if 'play' in only:
            sec_play(chat, cid)
        if 'mix' in only:
            sec_mix(chat, cid)
        if 'normal' in only:
            sec_normal(chat, cid)
        if 'mute' in only:
            sec_mute(chat, cid)
        if 'gone' in only:
            sec_gone(chat, cid, music)
        if 'measure' in only:
            sec_measure(chat, media)
        if 'xfade' in only:
            sec_xfade(chat)
        if 'restart' in only:
            chat = sec_restart(chat, inst, {})
    finally:
        if not a.keep:
            inst.stop()
    print('screenshots in', OUT)
    print('%d failure(s)%s' % (len(F.FAILS), (': ' + ', '.join(F.FAILS)) if F.FAILS else ''))
    return len(F.FAILS)


if __name__ == '__main__':
    sys.exit(main())
