#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The assistant's own checks of the footage (README 18), end to end in the application, with real clicks.

Synthetic media with KNOWN faults (agentic/dev/tooltests/checkmedia.py): a scene of four shots where one is warmer
(+5 steps) and brighter (+0.35 stop) and one is out of focus; the same scene hand-held at four strengths (steady,
light, heavy jitter, a smooth pan); four sound shots (one 10 dB louder, one hard-clipped). They arrive through the real
footage arrival; then:

  idle      the checks are due but the artist is dragging: nothing runs; when the input stops, ONE pass runs by itself
            and posts ONE card with one line (never a pile of cards)
  found     each check's finding on exactly the faulty shots: match on the warm shot with the injected numbers, shake on
            the light jitter only (not steady, not heavy, not the pan), the louder shot, the distorted sound (told, no
            fix), soft focus (told); a level nobody set is evened by itself (sound hygiene) and listed with its own undo,
            off the artist's undo
  evidence  the match finding's before / after pictures at the cut, the shake finding's steadied preview
  fix       "Even the levels" (real click): exactly the shown gain, ONE step of the artist's undo, Command-Z takes it back;
            the row keeps its height when the answer arrives
  steady    "Steady it a little" (real click): the stabiliser with its analysis on that shot only, one undo step
  notnow    "Not now" (real click): the finding does not come back on the next pass; it does when that shot's range
            in the cut changes
  always    "Always do this" on the match (real click): fixed now; a new mismatch later is fixed by itself (not on the
            artist's undo), listed under Took care of, and its Undo takes it back for good
  words     checks turned off per kind (stop checking for shake): the next pass has no shake finding
  cost      the idle ticks' cost on the interface thread and the pass time

  python checksfix.py [--keep]          exit code = number of failures; screenshots under the instance's scratch
"""
import argparse
import json
import re
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'fix-foundation'))
import foundation as F  # noqa: E402
from foundation import check, wait_for, show, undo_index, seq_clips  # noqa: E402
from common.cards import Chat  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import chatwin  # noqa: E402,F401  (card queries bring the card into view first)

TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
PY = sys.executable


def findings(chat):
    return chat.tool('checks.list', {}).get('findings', [])


def by_kind(fs, kind, label=None):
    return [f for f in fs if f['kind'] == kind and (label is None or any(label in s.get('label', '') for s in f.get('shots', [])))]


def fx(chat, clip_id):
    """The effects summary of a timeline clip (sequence.get with effects)."""
    for c in chat.tool('sequence.get', {'effects': True}).get('clips', []):
        if c['id'] == clip_id:
            return str(c.get('effects') or '')
    return ''


def colour_fx(chat, clip_id):
    """How many colour corrections a clip carries: the match fix is a grade (grade.set, README 18.3), never an effect of its own."""
    e = fx(chat, clip_id)
    return e.count('grade') + e.count('lut')


def card_ids(chat):
    return [m['id'] for m in chat.messages() if m.get('card') == 'checks']


def row_of(chat, cid, sentence_part):
    """The ColumnLayout of the row whose sentence contains sentence_part, and the items below it."""
    items = chat.card_items(cid)
    texts = [e for e in items if e['type'] == 'UiText' and sentence_part in str(e.get('text', ''))]
    if not texts:
        return None, items
    path = texts[0]['path']
    row_path = path.rsplit('/', 2)[0]            # UiText -> RowLayout -> the row's ColumnLayout
    row = [e for e in items if e['path'] == row_path]
    return (row[0] if row else None), items


def click_in_row(chat, cid, sentence_part, text):
    row, items = row_of(chat, cid, sentence_part)
    if row is None:
        raise LookupError('no row with %r' % sentence_part)
    ctl = [e for e in Chat.inside(items, row) if e['type'] == 'Button' and str(e.get('text', '')).startswith(text) and e['w'] > 0]
    if not ctl:
        raise LookupError('no button %r in row %r' % (text, sentence_part))
    r = show(chat, cid, ctl[0])
    chat.click_control(r)
    return row


def caption(chat, path_part):
    """The caption (label) the arrival gave the shot made from a file of ours."""
    for c in seq_clips(chat, 'V1'):
        if path_part in str(c.get('file', '')):
            return c.get('name'), c['id']
    return None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    inst = F.make_instance('checks')
    base = os.path.dirname(inst.library_root)
    out = os.path.join(base, 'shots')
    os.makedirs(out, exist_ok=True)
    media = os.path.join(base, 'checks-media')
    subprocess.run([PY, os.path.join(TREE, 'agentic', 'dev', 'tooltests', 'checkmedia.py'), media], check=True, capture_output=True)
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    import shutil
    for d in (inst.library_root, inst.chat_store, os.path.join(base, 'film')):
        shutil.rmtree(d, ignore_errors=True)
    inst.start()
    chat = Chat(inst)
    try:
        run(chat, media, out)
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        check('the test ran to its end', False, repr(e))
    finally:
        if not a.keep:
            inst.stop()
    print('screenshots in', out)
    print('%d failure(s)%s' % (len(F.FAILS), (': ' + ', '.join(F.FAILS)) if F.FAILS else ''))
    return len(F.FAILS)


def run(chat, media, out):
    chat.clear()
    chat.tool('project.new', {'discard': True, 'width': 640, 'height': 360, 'fps': '25'}, actor='system')
    n0 = len([m for m in chat.messages() if m.get('card') == 'ingest'])
    chat.tool('library.ingest', {'paths': [os.path.join(media, d) for d in ('garden', 'walk', 'sound')], 'library': os.path.join(os.path.dirname(out), 'film')}, actor='user')
    done = wait_for(lambda: [m for m in chat.messages() if m.get('card') == 'ingest'][n0:] and
                    [m for m in chat.messages() if m.get('card') == 'ingest'][-1]['payload'].get('phase') in ('done', 'failed') and
                    not chat.tool('chat.view', {}).get('busy'), 400, 1.0)
    check('the footage arrived', bool(done))
    time.sleep(1.5)
    chat.tool('checks.schedule', {'reset': True, 'auto': False})
    v1 = {c['id']: c for c in seq_clips(chat, 'V1')}
    clips = seq_clips(chat)
    partner = {c['id']: c.get('partner') for c in clips}
    names = {}
    for cid, c in v1.items():
        names[os.path.basename(str(c.get('file', '')))] = (c.get('name'), cid, partner.get(cid))
    check('twelve shots in the cut', len(v1) == 12, len(v1))
    # the artist raised the louder shot (6.5 dB); somebody reset one shot's level to nothing (0 dB, sound hygiene's case)
    loud = names.get('loud.mov')
    s1 = names.get('s1.mov')
    chat.tool('audio.set_gain', {'clipId': loud[2], 'db': 6.5}, actor='user')
    chat.tool('audio.set_gain', {'clipId': s1[2], 'db': 0.0}, actor='system')

    # ---- idle: due while the artist drags; nothing runs until the input stops
    nc0 = len(card_ids(chat))
    chat.tool('checks.schedule', {'auto': True, 'dueNow': True})
    t_drag = time.time()
    states = []
    while time.time() - t_drag < 8.0:
        chat.inst.call('ui.drag', {'target': 'main', 'from': [900, 300], 'to': [960, 320], 'steps': 20, 'stepMs': 25, 'holdMs': 200})
        st = chat.tool('checks.state', {})
        states.append(st)
    check('nothing ran while the artist was dragging', all(s['passes'] == 0 and not s['running'] for s in states), [(s['passes'], s['running']) for s in states][-3:])
    check('the pass was held back for the input', any(s['deferredForInput'] > 0 for s in states), states[-1].get('deferredForInput'))
    t_idle = time.time()
    ok = wait_for(lambda: chat.tool('checks.state', {})['passes'] >= 1 and not chat.tool('checks.state', {})['running'], 90, 0.5)
    check('one pass ran by itself once the input stopped', bool(ok), '%.1f s after the last input' % (time.time() - t_idle))
    time.sleep(3.0)    # the level fix waits for an idle tick
    st = chat.tool('checks.state', {})
    chat.tool('checks.schedule', {'auto': False})
    cards_now = card_ids(chat)
    check('ONE card for the batch', len(cards_now) - nc0 == 1, len(cards_now) - nc0)
    cid = cards_now[-1] if cards_now else None
    msg = [m for m in chat.messages() if m['id'] == cid][0] if cid else {}
    line = msg.get('payload', {}).get('line', '')
    check('one short line says how many and where', line.startswith('I noticed') and len(line) < 140, line)
    print('pass', json.dumps({k: st[k] for k in ('lastPassMs', 'tickMeanUs', 'tickMaxUs', 'ticks', 'deferredForInput')}), json.dumps(st.get('lastStats')))

    # ---- found
    fs = findings(chat)
    m = by_kind(fs, 'match')
    check('match: exactly the warm shot', len(m) == 1 and m[0]['shots'][0]['clipId'] == names['g3.mov'][1], [(f['shots'][0]['label'], f['numbers']) for f in m])
    if m:
        n = m[0]['numbers']
        check('match: the injected offset is measured (+5 temp, +0.35 stop)', abs(n['temp'] - 5.0) < 1.0 and abs(n['exposure'] - 0.35) < 0.1, n)
        check('match: the fix is the opposite', abs(n['correction']['temp'] + n['temp']) < 0.2 and abs(n['correction']['exposure'] + n['exposure']) < 0.02, n['correction'])
    sh = by_kind(fs, 'shake')
    check('shake: exactly the light jitter (not steady, heavy or the pan)', len(sh) == 1 and sh[0]['shots'][0]['clipId'] == names['light.mov'][1],
          [(f['shots'][0]['label'], f['numbers']) for f in sh])
    lv = by_kind(fs, 'levels')
    loud_f = [f for f in lv if f['shots'][0]['clipId'] == loud[1] and f['canFix']]
    check('levels: the louder shot is offered with the gain that brings it to the cut', len(loud_f) == 1 and loud_f[0]['status'] == 'ready' and
          abs(loud_f[0]['numbers']['gainAfter'] - (6.5 - (loud_f[0]['numbers']['before'] - loud_f[0]['numbers']['cutLevel']))) < 0.2, loud_f and loud_f[0]['numbers'])
    clipped = [f for f in lv if f['shots'][0]['clipId'] == names['clipped.mov'][1] and 'distorted' in f['sentence']]
    check('levels: the distorted sound is told, not fixed', len(clipped) == 1 and not clipped[0]['canFix'], clipped and clipped[0]['sentence'])
    s1_f = [f for f in lv if f['shots'][0]['clipId'] == s1[1]]
    check('levels: the level nobody set was evened by itself', len(s1_f) == 1 and s1_f[0]['status'] == 'auto', s1_f and s1_f[0]['status'])
    check('levels: ... to the cut\'s level', s1_f and ('%g' % s1_f[0]['numbers']['gainAfter']) in fx(chat, s1[2]), (fx(chat, s1[2]), s1_f and s1_f[0]['numbers']))
    fo = by_kind(fs, 'focus')
    g3n = m[0]['sentence'] if m else '?'
    g4n = fo[0]['sentence'] if fo else '?'
    lightn = sh[0]['sentence'] if sh else '?'
    loudn = loud_f[0]['sentence'] if loud_f else '?'
    check('focus: the soft shot is told', len(fo) == 1 and fo[0]['shots'][0]['clipId'] == names['g4.mov'][1] and not fo[0]['canFix'], [(f['shots'][0]['label']) for f in fo])
    check('no faces, names or files in the sentences', all('.mov' not in f['sentence'] and '/' not in f['sentence'] for f in fs))
    check('shots are named by where they sit in their scene, never by a bare number',
          fs and all(not re.search(r'\bshot \d+\b', f['sentence']) for f in fs) and all(' shot of ' in f['sentence'] or '“' in f['sentence'] for f in fs) and
          not any(re.search(r'\bthe (your|the|my|our) ', f['sentence'], re.I) for f in fs),
          [f['sentence'] for f in fs])
    took = msg.get('payload', {}).get('tookCareOf', [])
    chat.ensure_visible(cid)
    check('the evened level is listed under Took care of', wait_for(lambda: any(t['id'] == s1_f[0]['id'] for t in
          ([mm for mm in chat.messages() if mm['id'] == cid][0]['payload'].get('tookCareOf', []))), 5) if s1_f else False, len(took))
    took = [mm for mm in chat.messages() if mm['id'] == cid][0]['payload'].get('tookCareOf', [])
    check('what was taken care of reads as a past-tense sentence', took and all((t.get('done') or '').startswith(('Evened', 'Matched', 'Steadied', 'Brought'))
          for t in took if t.get('status') == 'auto'), [t.get('done') for t in took])

    # ---- evidence
    full = {f['id']: f for f in chat.tool('checks.run', {'kinds': ['match', 'shake']}).get('findings', [])}
    mf = full.get(m[0]['id']) if m else None
    ev = (mf or {}).get('evidence', {})
    check('match evidence: before / after pictures at the cut', ev.get('kind') == 'cut' and os.path.exists(ev.get('before', '')) and os.path.exists(ev.get('after', '')), ev)
    shf = full.get(sh[0]['id']) if sh else None
    check('shake evidence: the steadied preview of the worst two seconds', shf and os.path.exists(shf['evidence'].get('gif', '')), shf and shf['evidence'])
    row, _ = row_of(chat, cid, g3n)
    chat.click_control(show(chat, cid, [e for e in Chat.inside(chat.card_items(cid), row) if e['type'] == 'Button' and e.get('text') == 'Look'][0]))
    time.sleep(1.0)
    chat.shot_card(cid, os.path.join(out, 'checks-match-open.png'))
    row, _ = row_of(chat, cid, lightn)
    chat.click_control(show(chat, cid, [e for e in Chat.inside(chat.card_items(cid), row) if e['type'] == 'Button' and e.get('text') == 'Look'][0]))
    time.sleep(1.0)
    chat.shot_card(cid, os.path.join(out, 'checks-shake-open.png'))

    # ---- fix: Even the levels (real click), one undo step, the row keeps its height
    row = click_in_row(chat, cid, loudn, 'Look')
    time.sleep(0.6)
    row, _ = row_of(chat, cid, loudn)
    h0 = row['h']
    u0 = undo_index(chat)
    click_in_row(chat, cid, loudn, 'Even the levels')
    ok = wait_for(lambda: [f for f in findings(chat) if f['id'] == loud_f[0]['id']][0]['status'] == 'done', 10)
    check('fix: the level fix applied as the artist\'s act', bool(ok))
    check('fix: exactly the gain that was shown', ('%g dB' % loud_f[0]['numbers']['gainAfter']) in fx(chat, loud[2]), (fx(chat, loud[2]), loud_f[0]['numbers']['gainAfter']))
    check('fix: one step of the artist\'s undo', undo_index(chat) == u0 + 1, (u0, undo_index(chat)))
    time.sleep(0.5)
    row, _ = row_of(chat, cid, loudn)
    check('fix: the row keeps its height when the answer arrives', row and abs(row['h'] - h0) <= 1, (h0, row and row['h']))
    chat.tool('project.undo_stack', {'do': 'undo'}, actor='user')
    check('fix: Command-Z takes it back', '6.5 dB' in fx(chat, loud[2]), fx(chat, loud[2]))
    chat.tool('project.undo_stack', {'do': 'redo'}, actor='user')

    # ---- steady (real click)
    u0 = undo_index(chat)
    click_in_row(chat, cid, lightn, 'Steady it a little')
    ok = wait_for(lambda: [f for f in findings(chat) if f['id'] == sh[0]['id']][0]['status'] == 'done', 15)
    e = fx(chat, names['light.mov'][1]).lower()
    check('steady: the stabiliser is on that shot', bool(ok) and 'stab' in e, e)
    others = [c for c in chat.tool('sequence.get', {'effects': True}).get('clips', []) if c['id'] != names['light.mov'][1] and 'stab' in str(c.get('effects', '')).lower()]
    check('steady: on no other shot', not others, [c['id'] for c in others])
    check('steady: one undo step', undo_index(chat) == u0 + 1, (u0, undo_index(chat)))

    # ---- not now (real click) on the soft shot; not back on the next pass; back when its range changes
    click_in_row(chat, cid, g4n, 'Look')
    time.sleep(0.5)
    click_in_row(chat, cid, g4n, 'Not now')
    ok = wait_for(lambda: [f for f in findings(chat) if f['id'] == fo[0]['id']][0]['status'] == 'declined', 10)
    check('not now: recorded', bool(ok))
    r = chat.tool('checks.run', {'kinds': ['focus']})
    nc1 = len(card_ids(chat))
    check('not now: it does not come back', r.get('new') == 0 and r.get('declined') == 1, {k: r.get(k) for k in ('new', 'declined', 'repeated')})
    g4id = names['g4.mov'][1]
    g4 = [c for c in seq_clips(chat, 'V1') if c['id'] == g4id][0]
    chat.tool('sequence.trim', {'clipId': g4id, 'edge': 'out', 'by': -10}, actor='user')
    r = chat.tool('checks.run', {'kinds': ['focus']})
    check('not now: back when the shot changed in the cut', r.get('new') == 1, {k: r.get(k) for k in ('new', 'declined')})
    cid = card_ids(chat)[-1]
    check('a new batch supersedes the card (still one live card)', len([m for m in chat.messages() if m.get('card') == 'checks' and m.get('state') in ('', 'live', None)]) == 1,
          [(m['id'], m.get('state')) for m in chat.messages() if m.get('card') == 'checks'])

    # ---- always (real click) on the match: fixed now; a later mismatch fixes itself, off the artist's undo, with its own Undo
    u0 = undo_index(chat)
    chat.ensure_visible(cid)
    click_in_row(chat, cid, g3n, 'Look')
    time.sleep(0.5)
    click_in_row(chat, cid, g3n, 'Always do this')
    ok = wait_for(lambda: [f for f in findings(chat) if f['id'] == m[0]['id']][0]['status'] == 'done', 10)
    check('always: this one fixed now (one undo step)', bool(ok) and undo_index(chat) == u0 + 1 and colour_fx(chat, names['g3.mov'][1]) >= 1,
          (undo_index(chat) - u0, fx(chat, names['g3.mov'][1])))
    settings = chat.tool('checks.list', {}).get('checks', {})
    check('always: the preference is recorded', settings.get('match', {}).get('always') is True, settings.get('match'))
    # the same warm shot used again later in the cut, a different part of it: a new mismatch
    end = max(c['position'] + c['duration'] for c in seq_clips(chat, 'V1'))
    r = chat.tool('sequence.append', {'items': [{'binId': str(v1[names['g3.mov'][1]]['bin']), 'in': 20, 'out': 80}]}, actor='user')
    u1 = undo_index(chat)
    r = chat.tool('checks.run', {'kinds': ['match']})
    ok = wait_for(lambda: any(f['kind'] == 'match' and f['status'] == 'auto' for f in findings(chat)), 15)
    check('always: the next mismatch was fixed by itself', bool(ok), [(f['status'], f['shots'][0]['clipId']) for f in by_kind(findings(chat), 'match')])
    check('always: ... and not on the artist\'s undo', undo_index(chat) == u1, (u1, undo_index(chat)))
    auto = [f for f in by_kind(findings(chat), 'match') if f['status'] == 'auto']
    cid = card_ids(chat)[-1]
    chat.ensure_visible(cid)
    time.sleep(0.8)
    chat.shot_card(cid, os.path.join(out, 'checks-took-care.png'))
    if auto:
        items = chat.card_items(cid)
        line = [e for e in items if e['type'] == 'UiText' and str(e.get('text', '')).startswith('Matched ')]
        before = fx(chat, auto[0]['shots'][0]['clipId'])
        before_n = colour_fx(chat, auto[0]['shots'][0]['clipId'])
        if line:
            rowp = line[0]['path'].rsplit('/', 1)[0]
            undos = [e for e in items if e['type'] == 'Button' and e.get('text') == 'Undo' and e['path'].startswith(rowp + '/')]
            if undos:
                chat.click_control(show(chat, cid, undos[0]))
        ok = wait_for(lambda: [f for f in findings(chat) if f['id'] == auto[0]['id']][0]['status'] == 'auto-undone', 10)
        after = fx(chat, auto[0]['shots'][0]['clipId'])
        check('always: its own Undo takes it back', bool(ok) and colour_fx(chat, auto[0]['shots'][0]['clipId']) < before_n, (before, after))
        chat.tool('checks.run', {'kinds': ['match']})
        time.sleep(2.0)
        st = [f for f in findings(chat) if f['id'] == auto[0]['id']]
        check('always: an undone fix is not applied again', not st or st[0]['status'] == 'auto-undone', st and st[0]['status'])

    # ---- words: per-kind on / off
    chat.tool('checks.set', {'kind': 'shake', 'on': False}, actor='agent')
    r = chat.tool('checks.run', {})
    check('stop checking for shake: no shake finding in the next pass', not any(f['kind'] == 'shake' and f['status'] == 'ready' for f in r.get('findings', [])) and
          chat.tool('checks.list', {})['checks']['shake']['on'] is False)
    refused = chat.inst.call_raw('call', {'tool': 'checks.set', 'args': {'kind': 'match', 'always': True}, 'ctx': {'actor': 'agent'}})
    check('the chat agent cannot make a picture fix automatic', not refused.get('ok') or 'error' in json.dumps(refused.get('result', {})), refused)
    chat.tool('checks.set', {'kind': 'shake', 'on': True}, actor='user')

    # ---- a pass still running when another version of the cut becomes active is dropped, not merged into it
    seqs = chat.tool('sequence.list', {})
    seql = seqs.get('sequences', seqs if isinstance(seqs, list) else [])
    orig = next((q['uuid'] for q in seql if q.get('active') or q.get('current')), seql[0]['uuid'] if seql else None)
    wait_for(lambda: not any(f['status'] == 'auto-pending' for f in findings(chat)), 15, 0.5)   # earlier fixes settle first
    before = {f['id']: f['status'] for f in findings(chat)}
    st0 = chat.tool('checks.state', {})
    chat.tool('checks.schedule', {'holdMs': 4000, 'auto': True, 'dueNow': True})
    started = wait_for(lambda: chat.tool('checks.state', {})['running'], 15, 0.2)
    chat.tool('checks.schedule', {'auto': False})   # only the running pass: no new one on the other version
    dup = chat.tool('sequence.duplicate', {'sequence': orig, 'name': 'Other version'}, actor='user')
    chat.tool('sequence.activate', {'sequence': dup.get('uuid')}, actor='user')
    wait_for(lambda: not chat.tool('checks.state', {})['running'], 30, 0.3)
    st1 = chat.tool('checks.state', {})
    chat.tool('checks.schedule', {'holdMs': 0, 'auto': False})
    check('a pass that ends after the version changed is dropped', started and st1['stalePasses'] == st0['stalePasses'] + 1 and st1['passes'] == st0['passes'],
          (started, st0['stalePasses'], st1['stalePasses'], st0['passes'], st1['passes']))
    after_f = {f['id']: f['status'] for f in findings(chat)}
    check('... and leaves the findings as they were', after_f == before, {k: (before.get(k), after_f.get(k)) for k in set(before) | set(after_f) if before.get(k) != after_f.get(k)})
    chat.tool('sequence.activate', {'sequence': orig}, actor='user')

    # ---- cost
    chat.tool('checks.schedule', {'auto': True})
    time.sleep(12)
    st = chat.tool('checks.state', {})
    chat.tool('checks.schedule', {'auto': False})
    check('idle ticks are cheap on the interface thread (mean < 2 ms, max < 30 ms)', st['tickMeanUs'] < 2000 and st['tickMaxUs'] < 30000, (st['tickMeanUs'], st['tickMaxUs'], st['ticks']))
    print('cost', json.dumps({k: st[k] for k in ('tickMeanUs', 'tickMaxUs', 'ticks', 'lastPassMs', 'passes')}))


if __name__ == '__main__':
    sys.exit(main())
