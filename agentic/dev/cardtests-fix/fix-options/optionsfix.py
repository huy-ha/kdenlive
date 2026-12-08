# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Checks for the grade-options card fixes and the remaining colour-control findings (fix-options), with real clicks,
drags and keys on SYNTHETIC media only (synth.py: eight test-pattern clips, one 1.6x anamorphic).

    /path/to/_venv/bin/python optionsfix.py [--only a,b,...] [--keep] [--reuse]

Uses the card test kit (CARDTESTS_KIT, default ../mac-perf/agentic/dev/cardtests next to this tree) and THIS tree's
build (KDL_BUILD, default ../_build/<tree name>) and launcher. Instance: fix-options (hidden). --reuse keeps a running
instance and its library (iterating by hand); --keep leaves it running at the end.

  neutral  GO-1: row A of a card posted after a look was chosen carries no look; a click on A removes the look
  undo     GO-2: a click on row B, then Edit > Undo: the 'Applied' mark goes; a click on B applies it again (one step)
  adjust   GO-3: Adjust on the applied row of a card showing 3 of 8 shots targets all 8 clips; a real Temperature drag
           writes one grade.set on all 8; the options row follows (adjusted, still applied)
  more     GO-6: More options adds two rows, the button stops spinning, a second click adds two more
  refine   GO-7 / G6-14: words the refine tool does not know: the row says so, the footer lists the words it knows,
           no 'Ask again', the x takes the footer line with it; 'warmer' makes a row and leaves no placeholder
  only     GO-8 / GO-13: grade.options with clipIds shows those shots, applies to them only; an unknown argument is an
           error; the reply says '1 shot'
  framing  GO-9 / GO-4: cells have the document's frame aspect; a one-shot card draws it larger; a shot that fills the
           frame in the sequence is cropped like the viewer (monitor.frame), not letterboxed
  pager    G6-13: 'More shots' shows every shot whole on some page
  large    G6-12: the eye button gives the grid the keys (Escape closes); L, Right / Left, Down; frames fill the area
  stall    G6-11: the colour service paused (SIGSTOP of this instance's own child): after a refine the cells say the
           previews are late (no endless spinner), the footer says why; Try again restarts it and the row renders
  keys     G6-09: pad and balance-wheel arrow keys: a burst is one grade.set and one undo step; a click on the puck or
           the neutral centre writes nothing
  beyond   stage-1 fix without a check: a 4 px drag on the white-balance pad / a balance-wheel puck whose value lies
           beyond the control's span moves the value by the drag (no jump to the edge)
  scene    G6-10: a colour card opened on a shot of a scene offers 'This scene'; its frames are the scene's shots; a
           Temperature drag writes one grade.set on the scene's clips, one undo step
  restart  GO-10: Refine + More options, then an immediate quit (force): every row comes back after the restart
  noservice GO-5: an instance whose colour service cannot start: the cells say 'No preview' within seconds, the footer
           says why (runs last: restarts the instance)
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
KIT = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
sys.path.insert(0, KIT)
sys.path.insert(0, HERE)
import common.instance as kit_instance  # noqa: E402
from common.instance import Instance, scratch_dir  # noqa: E402
from common.cards import Chat  # noqa: E402
import synth  # noqa: E402
sys.path.insert(0, os.path.dirname(HERE))
from chatwin import size_window  # noqa: E402  (this tree's override: the chat window, not the engine's)

kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
FAILS = []
OUT = ''
PILL_CLEAR = 56
ROWS = 'card.opts.map(function(o){return [o.letter||"", o.state||"", String(o.id)]})'


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)
    return ok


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


def undo_index(chat):
    return chat.undo_stack()['index']


def calls(chat, s0, tool):
    return chat.trace(type='tool.call', since_seq=s0, where=lambda e: e.get('tool') == tool)


def v_clips(chat):
    return sorted([c for c in chat.tool('sequence.get', {'track': 'V1', 'effects': False}).get('clips', [])], key=lambda c: c['position'])


def grades(chat, ids):
    r = chat.tool('grade.get', {'clipIds': ids})
    return {g['clipId']: (g.get('grade') or {}) for g in r.get('grades', [])}


def look_of(g):
    return ((g or {}).get('look') or {}).get('name', '')


def tip(chat, cid, t):
    c = [i for i in chat.card_items(cid) if (i.get('tooltip') or '') == t]
    return c[0] if c else None


def show(chat, cid, ctl):
    """Scroll the control fully into the list, clear of the 'Latest' pill (at the list's end the pill is gone, and a
    control near the end cannot scroll further: then a small margin is enough)."""
    try:
        return chat.ensure_visible(cid, item=ctl, margin=PILL_CLEAR) or ctl
    except RuntimeError:
        return chat.ensure_visible(cid, item=ctl, margin=8) or ctl


def cells(chat, cid):
    return [i for i in chat.card_items(cid) if i['type'] == 'GradeCell']


def cell_of(chat, cid, row, col=0):
    """The grid cell of a row (0 = A) and column (sorted by y then x)."""
    cs = cells(chat, cid)
    ys = sorted({c['y'] for c in cs})
    r = sorted([c for c in cs if c['y'] == ys[row]], key=lambda c: c['x'])
    return r[col]


def click_cell(chat, cid, row, col=0):
    c = cell_of(chat, cid, row, col)
    c = show(chat, cid, c)
    c = cell_of(chat, cid, row, col)
    chat.click_control(c)


def post_options(chat, timeout=240, **args):
    cid = chat.grade_options(**args)
    try:
        chat.wait_complete(cid, timeout=timeout)
    except TimeoutError as e:
        print('   (card not complete: %s)' % str(e)[:300])
    chat.park_pointer()
    return cid


def payload(chat, cid):
    return chat.message(cid)['payload']


def reset_grades(chat):
    """Every clip back to its technical grade without a look (as the artist would through grade.set)."""
    ids = [c['id'] for c in v_clips(chat)]
    chat.as_user('grade.set', {'clipIds': ids, 'look': {}, 'label': 'test reset'})


def shot(chat, cid, name):
    try:
        chat.park_pointer()
        chat.shot_card(cid, os.path.join(OUT, name))
    except Exception as e:  # noqa: BLE001
        print('   (screenshot failed: %s)' % e)


# --------------------------------------------------------------------------------------------------------- neutral
def sec_neutral(chat):
    ids = [c['id'] for c in v_clips(chat)]
    cid = post_options(chat, shots=4)
    p = payload(chat, cid)
    look_b = p['options'][1]['id']
    r = chat.as_user('grade.apply_option', {'option': look_b, 'card': cid})
    check('neutral: set-up, a look applied to all clips', r.get('clips') == len(ids), r)
    chat.clear()
    cid = post_options(chat, shots=4)
    p = payload(chat, cid)
    a = p['options'][0]
    looks = [look_of(g) for g in a['grades'].values()]
    check('neutral: row A of a new card carries no look (GO-1)', a['id'] == 'neutral' and not any(looks), looks)
    u0 = undo_index(chat)
    click_cell(chat, cid, 0)
    wait_for(lambda: chat.card_eval(cid, 'card.appliedId') == 'neutral', 15)
    g = grades(chat, ids)
    check('neutral: a click on row A removes the look from every clip (GO-1)', all(not look_of(x) for x in g.values()),
          [look_of(x) for x in g.values()])
    check('neutral: one undo step', undo_index(chat) == u0 + 1, undo_index(chat) - u0)
    shot(chat, cid, 'neutral.png')


# ------------------------------------------------------------------------------------------------------------ undo
def sec_undo(chat):
    chat.clear()
    ids = [c['id'] for c in v_clips(chat)]
    cid = post_options(chat, shots=4)
    p = payload(chat, cid)
    b = p['options'][1]
    u0 = undo_index(chat)
    click_cell(chat, cid, 1, 1)
    ok = wait_for(lambda: chat.card_eval(cid, 'card.appliedId') == b['id'], 20)
    check('undo: a click on row B applies it (one undo step)', ok and undo_index(chat) == u0 + 1)
    chat.undo()
    ok = wait_for(lambda: chat.card_eval(cid, 'card.appliedId') == '', 10)
    g = grades(chat, ids)
    check('undo: after Edit > Undo the card drops "Applied" (GO-2)', ok and not any(look_of(x) == b['look']['name'] for x in g.values()),
          chat.card_eval(cid, '[card.appliedId, card.appliedStale]'))
    txt = chat.texts(chat.card_items(cid))
    check('undo: no "Applied" text left on the card', not any(t.startswith('Applied') for t in txt), [t for t in txt if 'Applied' in t])
    shot(chat, cid, 'undo-after.png')
    u1 = undo_index(chat)
    click_cell(chat, cid, 1, 0)
    ok = wait_for(lambda: chat.card_eval(cid, 'card.appliedId') == b['id'], 20)
    g = grades(chat, ids)
    check('undo: a second click on B applies it again (GO-2)', ok and undo_index(chat) == u1 + 1 and all(look_of(x) == b['look']['name'] for x in g.values()),
          (undo_index(chat) - u1, [look_of(x) for x in g.values()]))
    chat.undo()
    time.sleep(1)
    # GO-14: a card whose sequence is gone (as a restored card can be) does not keep saying "Applied"
    q = dict(payload(chat, cid))
    q['target'] = dict(q['target'], id='{00000000-0000-0000-0000-000000000000}', sequence='{00000000-0000-0000-0000-000000000000}')
    q['sequence'] = q['target']['sequence']
    q['applied'] = {'option': b['id'], 'clips': 8}
    gone = chat.post_card('grade-options', q)
    chat.ensure_visible(gone)
    ok = wait_for(lambda: chat.card_eval(gone, 'card.appliedId') == '', 6)
    check('undo: a card whose sequence is gone drops its "Applied" mark (GO-14)', ok, chat.card_eval(gone, '[card.appliedId, card.appliedStale]'))


# ---------------------------------------------------------------------------------------------------------- adjust
def sec_adjust(chat):
    chat.clear()
    ids = sorted(c['id'] for c in v_clips(chat))
    cid = post_options(chat, shots=3)
    p = payload(chat, cid)
    check('adjust: the card shows 3 of the %d clips' % len(ids), len(p['clips']) == 3 and sorted(p['target'].get('allClipIds') or []) == ids,
          (len(p['clips']), p['target'].get('allClipIds')))
    c = p['options'][2]
    click_cell(chat, cid, 2)
    wait_for(lambda: chat.card_eval(cid, 'card.appliedId') == c['id'], 20)
    t0 = {k: v.get('temp', 0) for k, v in grades(chat, ids).items()}
    adj = [i for i in chat.card_items(cid) if (i.get('tooltip') or '').startswith('Adjust') and i['type'] in ('IconButton', 'Button')]
    before = {m['id'] for m in chat.messages()}
    lab = sorted(adj, key=lambda i: i['y'])
    # the third row's Adjust button
    rows_y = sorted({x['y'] for x in lab})
    btn = [x for x in lab if x['y'] == rows_y[2]][0] if len(rows_y) > 2 else None
    if not btn:
        chat.card_eval(cid, 'card.adjust(2)')
    else:
        btn = show(chat, cid, btn)
        btn = [x for x in chat.card_items(cid) if (x.get('tooltip') or '').startswith('Adjust') and x['type'] in ('IconButton', 'Button')]
        btn = sorted(btn, key=lambda i: i['y'])[2]
        chat.click_control(btn)
    col = chat.wait_new_card('color', before, 30)
    chat.wait_complete(col, timeout=120)
    cp = payload(chat, col)
    tids = sorted(cp['targets'][0]['clipIds'])
    check('adjust: the colour card targets every clip the option was applied to (GO-3)', tids == ids, (tids, cp['targets'][0]['label']))
    sl = chat.controls(col, type='Slider', label='Temperature')[0]
    sl = show(chat, col, sl)
    sl = chat.controls(col, type='Slider', label='Temperature')[0]
    s0 = chat.trace_seq()
    u0 = undo_index(chat)
    chat.drag(sl.cx, sl.cy, sl.cx + 30, sl.cy, steps=15)
    time.sleep(3)
    sets = calls(chat, s0, 'grade.set')
    t1 = {k: v.get('temp', 0) for k, v in grades(chat, ids).items()}
    check('adjust: one grade.set on all %d clips, one undo step (GO-3)' % len(ids),
          len(sets) == 1 and sorted(sets[0]['args'].get('clipIds') or []) == ids and undo_index(chat) == u0 + 1,
          [(e['args'].get('clipIds'), e['args'].get('offset')) for e in sets])
    check('adjust: every clip got warmer', all(t1[k] > t0[k] for k in ids), (t0, t1))
    shot(chat, col, 'adjust-color.png')
    ok = wait_for(lambda: (payload(chat, cid)['options'][2].get('adjusted') is True), 10)
    row = payload(chat, cid)['options'][2]
    key = p['clips'][0]['id']
    check('adjust: the options row shows the adjustment and stays applied (GO-3)',
          ok and abs(row['grades'][key].get('temp', 0) - t1[p['clips'][0]['clipIds'][0]]) < 1e-3 and chat.card_eval(cid, 'card.appliedId') == c['id'],
          (row.get('adjusted'), row['grades'][key].get('temp'), chat.card_eval(cid, 'card.appliedId')))
    shot(chat, cid, 'adjust-options.png')
    chat.undo()
    time.sleep(0.8)
    chat.undo()
    time.sleep(0.8)


# ------------------------------------------------------------------------------------------------------------ more
def sec_more(chat):
    chat.clear()
    cid = post_options(chat, shots=4)
    n0 = len(chat.card_eval(cid, ROWS))
    b = [i for i in chat.card_items(cid) if i['type'] == 'Button' and i.get('text') == 'More options'][0]
    b = show(chat, cid, b)
    chat.click_control(b)
    wait_for(lambda: len(chat.card_eval(cid, ROWS)) >= n0 + 2, 10)
    time.sleep(0.6)
    n1 = len(chat.card_eval(cid, ROWS))
    busy = chat.card_eval(cid, 'card.localRows.filter(function(l){return l.state==="pending"}).length')
    check('more: two rows arrive and no placeholder keeps spinning (GO-6)', n1 == n0 + 2 and busy == 0, (n0, n1, busy))
    b = [i for i in chat.card_items(cid) if i['type'] == 'Button' and i.get('text') == 'More options']
    check('more: the button shows its text again', bool(b))
    if b:
        b = show(chat, cid, b[0])
        b = [i for i in chat.card_items(cid) if i['type'] == 'Button' and i.get('text') == 'More options'][0]
        chat.click_control(b)
        wait_for(lambda: len(chat.card_eval(cid, ROWS)) >= n1 + 2, 10)
        check('more: a second click adds two more (GO-6)', len(chat.card_eval(cid, ROWS)) == n1 + 2, len(chat.card_eval(cid, ROWS)))
    shot(chat, cid, 'more.png')


# ---------------------------------------------------------------------------------------------------------- refine
def refine(chat, cid, row_letter, text):
    rb = tip(chat, cid, 'Refine %s with a prompt' % row_letter)
    rb = show(chat, cid, rb)
    rb = tip(chat, cid, 'Refine %s with a prompt' % row_letter)
    chat.click_control(rb)
    time.sleep(0.5)
    chat.type(text)
    chat.key('Return')


def sec_refine(chat):
    chat.clear()
    u0 = undo_index(chat)
    cid = post_options(chat, shots=4)
    refine(chat, cid, 'C', 'make it feel like a seventies film')
    rows = wait_for(lambda: [r for r in chat.card_eval(cid, ROWS) if r[1] == 'error'], 10)
    check('refine: unknown words give a failed row', bool(rows), chat.card_eval(cid, ROWS))
    msg = chat.card_eval(cid, 'card.message') or ''
    check('refine: the footer says which words refine understands, not that the agent failed (GO-7, G6-14)',
          'warmer' in msg and 'agent could not' not in msg, msg)
    ask = [i for i in chat.card_items(cid) if i['type'] == 'Button' and i.get('text') == 'Ask again']
    check('refine: no "Ask again" for words that fail the same way every time (G6-14)', not ask)
    shot(chat, cid, 'refine-failed.png')
    x = tip(chat, cid, 'Dismiss this row')
    if x:
        x = show(chat, cid, x)
        x = tip(chat, cid, 'Dismiss this row')
        chat.click_control(x)
        time.sleep(0.6)
    check('refine: the x removes the row and its footer line (G6-14)',
          not [r for r in chat.card_eval(cid, ROWS) if r[1] == 'error'] and not chat.card_eval(cid, 'card.message'),
          chat.card_eval(cid, 'card.message'))
    n0 = len(chat.card_eval(cid, ROWS))
    refine(chat, cid, 'C', 'warmer, softer blacks')
    wait_for(lambda: len(chat.card_eval(cid, ROWS)) == n0 + 1 and not chat.card_eval(cid, 'card.localRows.length'), 10)
    rows = chat.card_eval(cid, ROWS)
    check('refine: known words make one new row, no placeholder left (GO-6 for Refine)',
          len(rows) == n0 + 1 and rows[-1][1] == '' and not chat.card_eval(cid, 'card.localRows.length'), rows)
    check('refine: nothing changed in the project', undo_index(chat) == u0)


# ------------------------------------------------------------------------------------------------------------ only
def sec_only(chat):
    chat.clear()
    v = v_clips(chat)
    ids = [c['id'] for c in v]
    pick = [v[1]['id'], v[5]['id']]
    r = chat.inst.call_raw('grade.options', {'clipIds': [pick[0]], 'clipId': 3}, ctx={'actor': 'agent'})
    check('only: an unknown argument is an error, not the whole sequence (GO-8)', not r.get('ok') and 'clipId' in (r.get('error') or ''), r.get('error'))
    r = chat.tool('grade.options', {'clipIds': [pick[0]]}, actor='agent')
    check('only: the reply says "1 shot" (GO-13)', ' 1 shot ' in r.get('text', '') or ' 1 shot of' in r.get('text', ''), r.get('text'))
    chat.clear()
    before = {m['id'] for m in chat.messages()}
    r = chat.tool('grade.options', {'clipIds': pick}, actor='agent')
    cid = r.get('cardId') or chat.wait_new_card('grade-options', before)
    try:
        chat.wait_complete(cid, timeout=120)
    except TimeoutError:
        pass
    p = payload(chat, cid)
    check('only: the card shows the two clips asked for (GO-8)', sorted(x['clipIds'][0] for x in p['clips']) == sorted(pick),
          [x['clipIds'] for x in p['clips']])
    reset_grades(chat)
    g0 = grades(chat, ids)
    click_cell(chat, cid, 1)
    wait_for(lambda: chat.card_eval(cid, 'card.appliedId') == p['options'][1]['id'], 20)
    g1 = grades(chat, ids)
    changed = sorted(i for i in ids if look_of(g1[i]) != look_of(g0[i]))
    check('only: choosing a row applies to those two clips only (GO-8)', changed == sorted(pick), changed)
    shot(chat, cid, 'only.png')
    chat.undo()
    time.sleep(0.6)


# --------------------------------------------------------------------------------------------------------- framing
def sec_framing(chat):
    chat.clear()
    cid = post_options(chat, shots=4)
    p = payload(chat, cid)
    fa = p.get('frameAspect') or 0
    c = cell_of(chat, cid, 0, 0)
    check('framing: the payload carries the document frame aspect', abs(fa - 16 / 9) < 0.01, fa)
    check('framing: cells have the document aspect (GO-9)', abs(c['w'] / c['h'] - fa) < 0.06, (c['w'], c['h']))
    # a 2.39:1 document is simulated by the payload (the card follows payload.frameAspect)
    pp = dict(p)
    pp['frameAspect'] = 2.39
    c2 = chat.post_card('grade-options', pp)
    time.sleep(1.5)
    chat.ensure_visible(c2)
    cc = cell_of(chat, c2, 0, 0)
    check('framing: a 2.39:1 document gives 2.39:1 cells, no bars (GO-9)', abs(cc['w'] / cc['h'] - 2.39) < 0.08, (cc['w'], cc['h']))
    shot(chat, c2, 'framing-239.png')
    chat.clear()
    one = post_options(chat, shots=1)
    c1 = cell_of(chat, one, 0, 0)
    w0 = c['w']
    check('framing: a one-shot card draws its shot larger than one of four (GO-9)', c1['w'] > w0 * 1.5, (c1['w'], w0))
    shot(chat, one, 'framing-one.png')
    # GO-4: a shot that fills the frame is framed as the sequence shows it (cropped)
    fills = [x for x in p['clips'] if x.get('fill')]
    modes = chat.card_eval(cid, 'card.clips.map(function(c){return card.fillOf(c)})') if False else None  # noqa: F841
    pf = chat.card_eval(one, 'card.clips.map(function(c){return [c.fill === true, card.fillOf(c)]})')
    check('framing: the payload says per shot whether it fills the frame', all('fill' in x for x in p['clips']), [x.get('fill') for x in p['clips']])
    check('framing: a filling shot is cropped (PreserveAspectCrop), a fitted one letterboxed (GO-4)',
          all((m == 2) == f for f, m in pf), pf)
    # GO-4: the card's picture of the anamorphic shot (a file that declares 1.6x pixels) and of a spherical one is the
    # viewer's picture: the same framing (picture aspect) and the same colours, with the row the sequence carries
    v = v_clips(chat)
    for c in (v[3], v[0]):
        chat.clear()
        r = chat.tool('grade.options', {'clipIds': [c['id']]}, actor='agent')
        k = r['cardId']
        try:
            chat.wait_complete(k, timeout=120)
        except TimeoutError:
            pass
        click_cell(chat, k, 0)
        wait_for(lambda: chat.card_eval(k, 'card.appliedId') == 'neutral', 20)
        time.sleep(1.5)
        chat.park_pointer()
        cell = cell_of(chat, k, 0, 0)
        gf = [i for i in chat.card_items(k) if i['type'] == 'GradedFrame' and abs(i['x'] - cell['x']) < 4 and abs(i['y'] - cell['y']) < 4][0]
        pc = os.path.join(OUT, 'go4-card-%s.png' % c['name'].split('.')[0])
        chat.shot_card(k, pc, item=gf, pad=0)
        pos = c['position'] + (c['in'] + c['out']) // 2 - c['in']
        mf = chat.tool('monitor.frame', {'position': pos, 'quality': 'fast', 'width': 960})
        a_card, m_card = picture_facts(pc)
        a_view, m_view = picture_facts(mf['path'])
        print('   %s: card picture %.2f:1 mean %s; viewer %.2f:1 mean %s' % (c['name'], a_card, m_card, a_view, m_view))
        check('framing: %s on the card has the viewer\'s framing (GO-4)' % c['name'], abs(a_card - a_view) < 0.15, (a_card, a_view))
        check('framing: %s on the card has the viewer\'s colours within 8/255 (GO-4)' % c['name'],
              max(abs(x - y) for x, y in zip(m_card, m_view)) < 8, (m_card, m_view))
        chat.undo()
        time.sleep(0.6)


def picture_facts(path):
    """(picture aspect, mean RGB of its inner half) of a frame shown with bars or matte: the picture is the band of rows
    and columns that are not flat."""
    from PIL import Image
    import numpy as np
    im = np.asarray(Image.open(path).convert('RGB')).astype(float)
    g = im.mean(axis=2)
    rows = np.where(g.std(axis=1) > 6)[0]
    cols = np.where(g.std(axis=0) > 6)[0]
    if not len(rows) or not len(cols):
        return 0, (0, 0, 0)
    y0, y1, x0, x1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    h, w = y1 - y0, x1 - x0
    inner = im[y0 + h // 4:y1 - h // 4, x0 + w // 4:x1 - w // 4]
    return w / max(1, h), tuple(round(float(x), 1) for x in inner.reshape(-1, 3).mean(axis=0))


# ----------------------------------------------------------------------------------------------------------- pager
def sec_pager(chat):
    # the chat window's conversation is wider than the old chat dock: a window of 1100 points gives a conversation
    # about as wide as the dock was (README 23), so 8 shots do not fit and the pager is needed
    size_window(chat.inst, 1100, 945)
    try:
        _pager(chat)
    finally:
        size_window(chat.inst, 1720, 1080)


def _pager(chat):
    chat.clear()
    cid = post_options(chat, shots=8)
    n = len(payload(chat, cid)['clips'])

    def strip():
        return chat.card_eval(cid, '(function(){var it=null;function f(o){if(o.objectName==="gradeStrip")it=o;for(var i=0;i<o.children.length;i++)f(o.children[i])}'
                                   'f(card);return [it.contentX, it.width, it.contentWidth, card.cellW + card.gap]})()')
    x, w, cw, pitch = strip()
    check('pager: 8 shots do not fit (set-up)', cw > w + 1, (w, cw))
    seen = set()

    def whole():
        x, w, _, pitch = strip()
        return {i for i in range(n) if i * pitch >= x - 1 and i * pitch + (pitch - 6) <= x + w + 1}
    seen |= whole()
    pages = [sorted(whole())]
    for k in range(8):
        b = tip(chat, cid, 'More shots')
        if not b or not b.get('enabled', True):
            break
        chat.click_control(b)
        time.sleep(0.7)
        seen |= whole()
        pages.append(sorted(whole()))
        x, w, cw, _ = strip()
        if x + w >= cw - 1:
            break
    check('pager: every shot is shown whole on some page (G6-13)', seen == set(range(n)), pages)
    shot(chat, cid, 'pager.png')


# ----------------------------------------------------------------------------------------------------------- large
def sec_large(chat):
    chat.clear()
    cid = post_options(chat, shots=4)
    n = len(payload(chat, cid)['clips'])
    u0 = undo_index(chat)
    eyes = [i for i in chat.card_items(cid) if i.get('tooltip') == 'Show this row large']
    eyes = sorted(eyes, key=lambda i: i['y'])
    e = show(chat, cid, eyes[1])
    eyes = sorted([i for i in chat.card_items(cid) if i.get('tooltip') == 'Show this row large'], key=lambda i: i['y'])
    chat.click_control(eyes[1])
    ok = wait_for(lambda: chat.card_eval(cid, 'card.largeRow') == 1, 3)
    check('large: the eye button of row B opens it large', ok)
    time.sleep(0.5)
    # the largest cells are the large view's (with the wider default chat, the grid's own cells are taller than 80 px too)
    big = sorted([i for i in chat.card_items(cid) if i['type'] == 'GradeCell' and i['h'] > 80], key=lambda i: -i['h'])
    gh = chat.card_eval(cid, 'card.gridH')
    check('large: the frames fill the area (at least half its height) (G6-12)', big and big[0]['h'] >= 0.5 * gh,
          ([(b['w'], b['h']) for b in big[:2]], gh))
    shot(chat, cid, 'large-B.png')
    chat.key('Escape')
    ok = wait_for(lambda: chat.card_eval(cid, 'card.largeRow') == -1, 2)
    check('large: Escape closes it right after the eye button (the grid has the keys) (G6-12)', ok)
    chat.card_eval(cid, 'card.setCursor(0, 0)')
    chat.card_eval(cid, '(function(){var it=null;function f(o){if(o.objectName==="gradeGrid")it=o;for(var i=0;i<o.children.length;i++)f(o.children[i])}f(card);it.forceActiveFocus();return 1})()')
    chat.key('l')
    ok = wait_for(lambda: chat.card_eval(cid, 'card.largeRow') == 0, 2)
    check('large: L opens the cursor row large (G6-12)', ok)

    def first():
        return chat.card_eval(cid, '(function(){var it=null;function f(o){if(o.objectName==="largeView")it=o;for(var i=0;i<o.children.length;i++)f(o.children[i])}f(card);return it?it.first:-1})()')
    f0 = first()
    chat.key('Right')
    time.sleep(0.4)
    f1 = first()
    chat.key('Left')
    time.sleep(0.4)
    f2 = first()
    check('large: Right / Left page the shots (G6-12)', n > 1 and f1 > f0 and f2 == f0, (f0, f1, f2))
    chat.key('Down')
    ok = wait_for(lambda: chat.card_eval(cid, 'card.largeRow') == 1, 2)
    check('large: Down moves to the next option (G6-12)', ok)
    chat.key('Escape')
    wait_for(lambda: chat.card_eval(cid, 'card.largeRow') == -1, 2)
    check('large: viewing changes nothing in the project', undo_index(chat) == u0)


# ----------------------------------------------------------------------------------------------------------- stall
def service_pid(inst):
    me = int(open(os.path.join(inst.rundir, 'pid')).read().strip())
    out = subprocess.run(['ps', '-A', '-o', 'pid=,ppid=,command='], capture_output=True, text=True).stdout.splitlines()
    k = [int(line.split()[0]) for line in out if int(line.split()[1]) == me and 'autoedit/service.py' in line]
    return k[0] if k else None


def sec_stall(chat):
    chat.clear()
    # grades no earlier card had: the service's tables are cached by content, a repeat would need no service at all
    import random
    ids = [c['id'] for c in v_clips(chat)]
    chat.as_user('grade.set', {'clipIds': ids, 'offset': {'tint': round(random.uniform(-3, 3), 3)}, 'label': 'test set-up'})
    cid = post_options(chat, shots=4)
    pid = service_pid(chat.inst)
    check('stall: found this instance\'s colour service', pid is not None)
    if not pid:
        return
    os.kill(pid, signal.SIGSTOP)
    try:
        refine(chat, cid, 'B', 'warmer')
        time.sleep(14)
        st = chat.card_state(cid)
        msg = ' '.join(t for t in chat.texts(chat.card_items(cid)) if 'review' in t)
        shot(chat, cid, 'stall.png')
        check('stall: after 14 s the cells say the previews are late, no endless spinner (G6-11)', not st['busy'], len(st['busy']))
        check('stall: the footer says why', 'late' in msg, msg)
        b = [i for i in chat.card_items(cid) if i['type'] == 'Button' and i.get('text') == 'Try again']
        check('stall: Try again is offered', bool(b))
        if b:
            b = show(chat, cid, b[0])
            b = [i for i in chat.card_items(cid) if i['type'] == 'Button' and i.get('text') == 'Try again'][0]
            chat.click_control(b)
    finally:
        try:
            os.kill(pid, signal.SIGCONT)
        except ProcessLookupError:
            pass
    t0 = time.time()

    def rendered():
        st = chat.card_state(cid)
        return st['graded'] == st['gradedReady'] and not st['busy'] and not chat.card_eval(cid, 'card.previewTrouble')
    ok = wait_for(rendered, 120, 1)      # a new service imports its numerical modules first: slow on a loaded machine
    print('   rendered again after %.1f s' % (time.time() - t0))
    check('stall: Try again restarts the colour service and every cell renders (G6-11)', ok and service_pid(chat.inst) not in (None, pid),
          (chat.card_state(cid), service_pid(chat.inst), pid))
    shot(chat, cid, 'stall-retried.png')


# ------------------------------------------------------------------------------------------------------------ keys
def open_color(chat, clip):
    cid = chat.open_panel('color', clipId=clip)
    chat.wait_complete(cid, timeout=120)
    return cid


def sec_keys(chat):
    chat.clear()
    clip = v_clips(chat)[0]['id']
    cid = open_color(chat, clip)
    pad = chat.controls(cid, type='TempTintPad')[0]
    pad = show(chat, cid, pad)
    pad = chat.controls(cid, type='TempTintPad')[0]
    span = chat.card_eval(cid, '(function(){var it=null;function f(o){if(o.toString().indexOf("TempTintPad")===0)it=o;for(var i=0;i<o.children.length;i++)f(o.children[i])}f(card);return [it.temp,it.tint]})()')
    u0, s0 = undo_index(chat), chat.trace_seq()
    chat.click(pad['x'] + (span[0] + 1) / 2 * pad['w'], pad['y'] + (1 - (span[1] + 1) / 2) * pad['h'])
    time.sleep(1)
    check('keys: a click on the pad\'s puck writes nothing (G6-09)', undo_index(chat) == u0 and not calls(chat, s0, 'grade.set'))
    g0 = grades(chat, [clip])[clip]
    u1, s1 = undo_index(chat), chat.trace_seq()
    for k in ('Right', 'Right', 'Right', 'Up', 'Up'):
        chat.key(k)
    time.sleep(2)
    g1 = grades(chat, [clip])[clip]
    sets = calls(chat, s1, 'grade.set')
    check('keys: 5 arrow keys on the pad: warmer and more magenta', g1.get('temp', 0) > g0.get('temp', 0) and g1.get('tint', 0) > g0.get('tint', 0))
    check('keys: a burst on the pad is ONE grade.set and ONE undo step (G6-09)', len(sets) == 1 and undo_index(chat) == u1 + 1,
          (len(sets), undo_index(chat) - u1))
    shot(chat, cid, 'keys-pad.png')
    chat.undo()
    time.sleep(1)
    dc = chat.controls(cid, type='Disclosure')[0]
    dc = show(chat, cid, dc)
    dc = chat.controls(cid, type='Disclosure')[0]
    if not dc.get('expanded'):
        chat.click(dc['x'] + 40, dc.cy)
        time.sleep(1.2)
    w = chat.controls(cid, type='ColorWheel', label='Shadows')[0]
    w = show(chat, cid, w)
    w = chat.controls(cid, type='ColorWheel', label='Shadows')[0]
    u0, s0 = undo_index(chat), chat.trace_seq()
    chat.click(w['x'] + w['w'] / 2 - 3 * 0, w['y'] + w['w'] / 2 - 3 * 0)
    time.sleep(1)
    check('keys: a click on a neutral wheel\'s centre writes nothing (G6-09)', undo_index(chat) == u0 and not calls(chat, s0, 'grade.set'),
          undo_index(chat) - u0)
    b0 = (grades(chat, [clip])[clip].get('balance') or {}).get('shadows', [0, 0])
    u1, s1 = undo_index(chat), chat.trace_seq()
    for k in ('Right', 'Right', 'Up'):
        chat.key(k)
    time.sleep(2)
    b1 = (grades(chat, [clip])[clip].get('balance') or {}).get('shadows', [0, 0])
    sets = calls(chat, s1, 'grade.set')
    check('keys: arrow keys move the Shadows balance', b1 != b0, (b0, b1))
    check('keys: a burst on a wheel is ONE grade.set and ONE undo step (G6-09)', len(sets) == 1 and undo_index(chat) == u1 + 1,
          (len(sets), undo_index(chat) - u1))
    shot(chat, cid, 'keys-wheel.png')
    chat.undo()
    time.sleep(1)


# ---------------------------------------------------------------------------------------------------------- beyond
def find_item(chat, cid, typ, js):
    return chat.card_eval(cid, '(function(){var r=[];function f(o){if(o.toString().indexOf("%s")===0)r.push(o);for(var i=0;i<o.children.length;i++)f(o.children[i])}f(card);'
                               'return r.map(function(it){return %s})})()' % (typ, js))


def sec_beyond(chat):
    chat.clear()
    clip = v_clips(chat)[1]['id']
    # temperature and tint beyond the pad's span, a shadows balance beyond the wheel's reach (valid in the engine)
    chat.as_user('grade.set', {'clipIds': [clip], 'grade': {'temp': 45, 'tint': -30, 'balance': {'shadows': [18, 6], 'midtones': [0, 0], 'highlights': [0, 0]}},
                               'merge': True, 'label': 'test set-up'})
    cid = open_color(chat, clip)
    g0 = grades(chat, [clip])[clip]
    pad = show(chat, cid, chat.controls(cid, type='TempTintPad')[0])
    pad = chat.controls(cid, type='TempTintPad')[0]
    s0 = chat.trace_seq()
    x0, y0 = pad['x'] + pad['w'] * 0.4, pad['y'] + pad['h'] * 0.5
    chat.drag(x0, y0, x0 - 4, y0 - 3, steps=4)
    time.sleep(2)
    g1 = grades(chat, [clip])[clip]
    span = find_item(chat, cid, 'TempTintPad', '[it.width]')[0][0]
    print('   pad: temp %.2f -> %.2f, tint %.2f -> %.2f (pad %d px)' % (g0['temp'], g1.get('temp', 0), g0['tint'], g1.get('tint', 0), span))
    check('beyond: a 4 px drag on the pad moves temperature a little from 45, no jump to the pad\'s edge',
          40 < g1.get('temp', 0) < 45 and abs(g1.get('temp', 0) - 45) < 3, g1.get('temp'))
    check('beyond: tint moves a little from -30 (no jump)', -30 < g1.get('tint', 0) < -27, g1.get('tint'))
    check('beyond: the drag is one grade.set', len(calls(chat, s0, 'grade.set')) == 1)
    dc = show(chat, cid, chat.controls(cid, type='Disclosure')[0])
    dc = chat.controls(cid, type='Disclosure')[0]
    if not dc.get('expanded'):
        chat.click(dc['x'] + 40, dc.cy)
        time.sleep(1.2)
    w = show(chat, cid, chat.controls(cid, type='ColorWheel', label='Shadows')[0])
    w = chat.controls(cid, type='ColorWheel', label='Shadows')[0]
    pos = find_item(chat, cid, 'ColorWheel', '[it.label, it.bx, it.by, it.r]')
    sh = [p for p in pos if p[0] == 'Shadows'][0]
    # press on the puck (drawn pinned at the rim) and move 4 px
    r = sh[3]
    h = max(1e-6, (sh[1] ** 2 + sh[2] ** 2) ** 0.5)
    reach = r - 12
    px, py = w['x'] + r + sh[1] / h * reach, w['y'] + r - sh[2] / h * reach
    s0 = chat.trace_seq()
    chat.drag(px, py, px - 4, py, steps=4)
    time.sleep(2)
    b1 = (grades(chat, [clip])[clip].get('balance') or {}).get('shadows')
    print('   wheel shadows', g0['balance']['shadows'], '->', b1)
    import math
    m0 = math.hypot(*g0['balance']['shadows'])
    m1 = math.hypot(*b1) if b1 else 0
    check('beyond: a 4 px drag on a puck beyond the wheel\'s reach moves the balance a little (no jump to the rim)',
          b1 is not None and abs(m1 - m0) < 2.5 and m1 > 10.5 and b1 != g0['balance']['shadows'], (g0['balance']['shadows'], b1))
    check('beyond: the wheel drag is one grade.set', len(calls(chat, s0, 'grade.set')) == 1)
    shot(chat, cid, 'beyond.png')
    for _ in range(3):
        chat.undo()
        time.sleep(0.5)


# ----------------------------------------------------------------------------------------------------------- scene
def sec_scene(chat):
    chat.clear()
    v = v_clips(chat)
    clip = v[0]['id']
    cid = open_color(chat, clip)
    tg = payload(chat, cid).get('targets') or []
    sc = [t for t in tg if t.get('id') == 'scene']
    check('scene: a colour card opened on a shot of a scene offers "This scene" (G6-10)', bool(sc), [t.get('label') for t in tg])
    if not sc:
        return
    ids = sorted(sc[0]['clipIds'])
    check('scene: the scene target holds the scene\'s clips (3 shots)', len(ids) == 3, ids)
    seg = show(chat, cid, chat.controls(cid, type='Segmented')[0])
    seg = chat.controls(cid, type='Segmented')[0]
    chat.click(seg['x'] + seg['w'] * 0.75, seg.cy)
    ok = wait_for(lambda: chat.card_eval(cid, 'card.target.id') == 'scene', 3)
    check('scene: "This scene" by click', ok)
    time.sleep(1.5)
    keys = chat.card_eval(cid, 'card.frames.map(function(f){return card.clipKey(f)})')
    check('scene: the frames are the scene\'s shots, not one shot three times (G6-10)', len(set(keys)) == 3, keys)
    t0 = {k: g.get('temp', 0) for k, g in grades(chat, ids).items()}
    sl = show(chat, cid, chat.controls(cid, type='Slider', label='Temperature')[0])
    sl = chat.controls(cid, type='Slider', label='Temperature')[0]
    u0, s0 = undo_index(chat), chat.trace_seq()
    chat.drag(sl.cx, sl.cy, sl.cx + 30, sl.cy, steps=15)
    time.sleep(3)
    sets = calls(chat, s0, 'grade.set')
    t1 = {k: g.get('temp', 0) for k, g in grades(chat, ids).items()}
    check('scene: one grade.set on the scene\'s clips, one undo step', len(sets) == 1 and sorted(sets[0]['args'].get('clipIds') or []) == ids
          and undo_index(chat) == u0 + 1, [(e['args'].get('clipIds')) for e in sets])
    check('scene: every shot of the scene got warmer', all(t1[k] > t0[k] for k in ids), (t0, t1))
    shot(chat, cid, 'scene.png')
    chat.undo()
    time.sleep(1)
    t2 = {k: g.get('temp', 0) for k, g in grades(chat, ids).items()}
    check('scene: undo restores all three', all(abs(t2[k] - t0[k]) < 1e-6 for k in ids), t2)


# --------------------------------------------------------------------------------------------------------- restart
def sec_restart(chat, inst):
    chat.clear()
    cid = post_options(chat, shots=4)
    refine(chat, cid, 'B', 'warmer')
    wait_for(lambda: len(payload(chat, cid)['options']) == 7, 10)
    b = show(chat, cid, [i for i in chat.card_items(cid) if i['type'] == 'Button' and i.get('text') == 'More options'][0])
    b = [i for i in chat.card_items(cid) if i['type'] == 'Button' and i.get('text') == 'More options'][0]
    chat.click_control(b)
    wait_for(lambda: len(payload(chat, cid)['options']) == 9, 10)
    n = len(payload(chat, cid)['options'])
    inst.call('app.quit', {'force': True})
    time.sleep(2)
    inst.stop()
    inst.start()
    chat = Chat(inst)
    wait_for(lambda: v_clips(chat), 90, 1)
    m = wait_for(lambda: chat.message(cid), 30)
    n2 = len((m or {}).get('payload', {}).get('options', []))
    check('restart: every row made just before an immediate quit comes back (GO-10)', n == 9 and n2 == 9, (n, n2))
    return chat


# ------------------------------------------------------------------------------------------------------- noservice
def sec_noservice(inst):
    inst.stop()
    inst.start(env={'KDL_GRADE_SERVICE': '/nonexistent/service.py'})
    chat = Chat(inst)
    wait_for(lambda: v_clips(chat), 90, 1)
    chat.clear()
    cid = chat.grade_options(shots=4)
    chat.ensure_visible(cid)
    ok = wait_for(lambda: chat.card_eval(cid, 'card.previewTrouble') == 'failed' and not chat.card_state(cid)['busy'], 12, 0.5)
    msg = chat.card_eval(cid, 'card.previewTrouble')
    txt = ' '.join(chat.texts(chat.card_items(cid)))
    shot(chat, cid, 'noservice.png')
    check('noservice: within seconds the cells stop spinning and say "No preview" (GO-5)', ok and 'No preview' in txt, (msg, chat.card_state(cid)['busy'][:2]))
    check('noservice: the footer says the previews are not available and why', 'colour engine did not start' in txt)
    return chat


def main():
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='neutral,undo,adjust,more,refine,only,framing,pager,large,keys,beyond,scene,stall,restart,noservice')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--reuse', action='store_true')
    a = ap.parse_args()
    only = a.only.split(',')
    inst = make_instance('fix-options')
    OUT = os.path.join(os.path.dirname(inst.library_root), 'optionsfix')
    os.makedirs(OUT, exist_ok=True)
    if a.reuse and inst.running():
        chat = Chat(inst)
    else:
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
        lib = synth.ingest(inst)
        print('library', os.path.basename(lib), flush=True)
    wait_for(lambda: v_clips(chat), 90, 1)        # a restored document fills its timeline after the start
    try:
        for name, fn in (('neutral', sec_neutral), ('undo', sec_undo), ('adjust', sec_adjust), ('more', sec_more), ('refine', sec_refine),
                         ('only', sec_only), ('framing', sec_framing), ('pager', sec_pager), ('large', sec_large), ('keys', sec_keys),
                         ('beyond', sec_beyond), ('scene', sec_scene), ('stall', sec_stall), ('restart', None), ('noservice', None)):
            if name not in only:
                continue
            try:
                if name == 'restart':
                    chat = sec_restart(chat, inst)
                elif name == 'noservice':
                    chat = sec_noservice(inst)
                else:
                    reset_grades(chat)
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


if __name__ == '__main__':
    sys.exit(main())
