#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[latency] A plain grade step typed in the chat ("brighter", "a bit warmer", "make the second shot a little darker") is
done at once without the chat model, with its picture (the colour card on that shot) before the words; anything
ambiguous still goes to the chat agent (agentinstant.cpp gradeStep).

  python3 agentic/dev/tooltests/gradestep.py --socket S --out DIR

1. The recogniser (instant.recognise, synthetic views): the local forms, their steps (exposure +-0.3 stop, white
   balance +-6; "a bit" halves, "much" doubles) and target (named shot, the one selected shot, else the shot under the
   playhead); deferred: "make it brighter", two shots, the whole cut, a typo, an earlier message still answered, a
   running task, a looks choice or a question open, several shots selected, "brighter and warmer".
2. Live on one synthetic two-shot cut: "a bit brighter" is answered locally (route local), the colour card is posted
   within 1.5 s of sending and before the words, only the selected shot's exposure moved by +0.15, one undo step puts it
   back. Exit code 0 when every check passed.
"""
import argparse
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenario import Editor, FAILS, check, ffmpeg  # noqa: E402

VIEW = {'clips': [{'id': 10, 'start': 0, 'frames': 48}, {'id': 11, 'start': 48, 'frames': 48}, {'id': 12, 'start': 96, 'frames': 48}],
        'selected': [11], 'playhead': 100}


def recogniser(ed):
    def rec(text, **over):
        v = dict(VIEW)
        v.update(over)
        return ed.ok('instant.recognise', {'text': text, 'view': v})

    local = [
        ('brighter', 11, {'exposure': 0.3}),
        ('a bit warmer', 11, {'temp': 3.0}),
        ('make the second shot a little darker', 11, {'exposure': -0.15}),
        ('make shot 3 much cooler', 12, {'temp': -12.0}),
        ('slightly brighter please', 11, {'exposure': 0.15}),
        ('make the shot under the playhead brighter', 12, {'exposure': 0.3}),
    ]
    for text, cid, off in local:
        r = rec(text)
        ok = r.get('local') is True and r.get('intent') == 'direct.grade' and r.get('args', {}).get('clipIds') == [cid] \
            and all(abs(r['args']['offset'].get(k, 99) - v) < 1e-9 for k, v in off.items())
        check(ok, 'local: "%s" -> shot id %d %s' % (text, cid, off) + ('' if ok else '  got %s' % r))
    r = rec('brighter', selected=[])
    check(r.get('local') is True and r.get('args', {}).get('clipIds') == [12], 'nothing selected: "brighter" is the shot under the playhead (%s)' % r.get('args'))
    deferred = [
        ('make it brighter', {}), ('make shots 1 and 2 brighter', {}), ('make the whole timeline brighter', {}),
        ('a bit brigter', {}), ('brighter', {'chatPending': True}), ('brighter', {'running': {'id': 't1', 'words': 'x'}}),
        ('warmer', {'choiceOpen': True}), ('brighter', {'selected': [10, 11]}), ('brighter and warmer', {}),
        ('brighter than the last one', {}), ('not brighter', {}),
    ]
    for text, over in deferred:
        r = rec(text, **over)
        check(r.get('local') is not True, 'goes to the chat agent: "%s" %s (%s)' % (text, over or '', r.get('reason')))
    r = rec('warmer', choiceOpen=True)
    r2 = rec('make the second shot warmer', choiceOpen=True)
    check(r2.get('local') is True, 'a named shot is not ambiguous even with a choice open (%s)' % r2.get('reason'))
    # [latency] a pronoun / "undo that" right after a direct step on one shot (lastStepClip): exactly one referent
    r = rec('make it warmer', lastStepClip=10)
    check(r.get('local') is True and r.get('args', {}).get('clipIds') == [10], '"make it warmer" right after a step on shot 1 is shot 1 (%s)' % r.get('args'))
    r = rec('make it warmer')
    check(r.get('local') is not True, '"make it warmer" with nothing just answered goes to the chat agent')
    r = rec('undo that', lastStepClip=10)
    check(r.get('local') is True and r.get('intent') == 'direct.undo', '"undo that" right after a step undoes it (%s)' % r.get('intent'))
    check(rec('put it back').get('local') is not True, '"put it back" with nothing just answered goes to the chat agent')
    t = [rec('a bit warmer')['us'] for _ in range(5)]
    check(min(t) < 20000, 'recognised in %d us' % min(t))


def live(ed, out):
    clip = os.path.join(out, 'pattern.mp4')
    if not os.path.exists(clip):
        subprocess.run([ffmpeg(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=24000/1001', '-t', '3',
                        '-pix_fmt', 'yuv420p', '-c:v', 'libx264', clip], check=True)
    ed.ok('project.create', {'width': 1920, 'height': 1080, 'fps': '24000/1001', 'discard': True})
    ed.ok('library.import', {'paths': [clip], 'timeoutMs': 120000})
    items = ed.ok('library.list', {'limit': 50})
    items = items.get('clips') or items.get('items') or []
    bin_id = [str(i['bin']) for i in items if i.get('type') != 'Timeline'][0]
    seq = ed.ok('sequence.create', {'name': 'grade step', 'videoTracks': 1, 'audioTracks': 1})
    sid = seq.get('uuid') or seq.get('sequence')
    ed.ok('sequence.append', {'sequence': sid, 'items': [{'binId': bin_id, 'in': 0, 'out': 23}, {'binId': bin_id, 'in': 24, 'out': 47}]})
    ed.ok('sequence.activate', {'sequence': sid})
    clips = sorted([c for c in ed.ok('sequence.get', {'sequence': sid})['clips'] if str(c.get('track', '')).upper().startswith('V')],
                   key=lambda c: c['position'])
    ed.ok('ui.select', {'sequence': sid, 'clipIds': [clips[1]['id']]})
    exp = lambda cid: (ed.ok('grade.get', {'sequence': sid, 'clipId': cid})['grades'][0].get('grade') or {}).get('exposure', 0.0)  # noqa: E731
    e0, f0 = exp(clips[1]['id']), exp(clips[0]['id'])
    g0 = ed.ok('grade.get', {'sequence': sid, 'clipId': clips[1]['id']})['grades'][0].get('grade') or {}
    undo0 = ed.ok('project.undo_stack', {'last': 3})['index']
    ed.call('chat.clear', {})
    time.sleep(0.5)
    mid = ed.ok('chat.send', {'text': 'a bit brighter'}, ctx={'actor': 'user', 'origin': 'gradestep'})['id']
    m = {}
    t0 = time.time()
    while time.time() - t0 < 20:
        m = ed.ok('agent.metrics', {'message': mid})
        if 'reply_complete' in m and m.get('cards'):
            break
        time.sleep(0.1)
    cards = [c for c in m.get('cards', []) if c.get('card') != 'task']
    check(m.get('route') == 'local', 'answered without the chat model (route %s)' % m.get('route'))
    check(bool(cards) and cards[0]['t'] < 1500, 'the picture (colour card) is on screen %s ms after sending' % (cards[0]['t'] if cards else None))
    check(bool(cards) and cards[0]['t'] <= m.get('first_text', 1e9), 'the picture comes before the words (card %s, words %s ms)'
          % (cards[0]['t'] if cards else None, m.get('first_text')))
    check(abs(exp(clips[1]['id']) - e0 - 0.15) < 1e-6, 'the selected shot is 0.15 stop brighter (%s -> %s)' % (e0, exp(clips[1]['id'])))
    check(abs(exp(clips[0]['id']) - f0) < 1e-9, 'the other shot is unchanged')
    check(not any(w in (m.get('reply_text') or '').lower() for w in ('file', 'lut', 'clip id', 'track')), 'the words: %r' % m.get('reply_text'))
    full = lambda cid: ed.ok('grade.get', {'sequence': sid, 'clipId': cid})['grades'][0].get('grade') or {}  # noqa: E731
    reply = m.get('reply_text') or ''
    check('brighter' in reply and ('shot 2' in reply or 'shot (2)' in reply), 'the words say what changed: %r' % reply)
    g1 = full(clips[1]['id'])
    # "make it warmer" right after: the same shot, at once
    mid = ed.ok('chat.send', {'text': 'make it warmer'}, ctx={'actor': 'user', 'origin': 'gradestep'})['id']
    m2 = {}
    t0 = time.time()
    while time.time() - t0 < 20 and 'reply_complete' not in m2:
        m2 = ed.ok('agent.metrics', {'message': mid})
        time.sleep(0.1)
    g2 = full(clips[1]['id'])
    check(m2.get('route') == 'local' and abs(g2.get('temp', 0) - g1.get('temp', 0) - 6) < 1e-6, '"make it warmer" warms that shot by one step (%s)' % m2.get('reply_text'))
    # "undo that" in the chat puts back exactly the step before (the whole grade, not only the moved value)
    mid = ed.ok('chat.send', {'text': 'undo that'}, ctx={'actor': 'user', 'origin': 'gradestep'})['id']
    m3 = {}
    t0 = time.time()
    while time.time() - t0 < 20 and 'reply_complete' not in m3:
        m3 = ed.ok('agent.metrics', {'message': mid})
        time.sleep(0.1)
    check(m3.get('route') == 'local' and full(clips[1]['id']) == g1, '"undo that" in the chat puts the grade back exactly (%r)' % m3.get('reply_text'))
    check('put back' in (m3.get('reply_text') or '').lower(), 'and says what it put back: %r' % m3.get('reply_text'))
    # the key: the chat window's Edit > Undo (Command-Z) calls project.undo_stack undo as the artist (chatwindow.cpp);
    # a synthetic key press does not reach a hidden window's menu shortcut, so the same call is made here
    ed.ok('project.undo_stack', {'do': 'undo'}, ctx={'actor': 'user', 'origin': 'gradestep:key'})
    time.sleep(0.5)
    check(full(clips[1]['id']) == g0 and abs(exp(clips[1]['id']) - e0) < 1e-9, 'one Command-Z (Edit > Undo) puts the first step back exactly')
    check(ed.ok('project.undo_stack', {'last': 3})['index'] == undo0, 'and the undo history is where it was')
    return sid, clips[1]['id']


def stale_ids(ed):
    """[latency] an effect on a clip id the active sequence does not hold (a version's copy, a stale id) is refused in
    words; it used to abort the application (seen twice under an editor task, 3 of 3 with this call)"""
    r = ed.call('sequence.add_effect', {'clipId': 99999, 'effect': 'avfilter.lut3d'}, timeout=20)
    check(r.get('ok') is False and 'no clip' in str(r.get('error')), 'an effect on a missing clip is refused (%s)' % r.get('error'))
    check(ed.call('project.info', {}, timeout=20).get('ok') is True, 'and the application is still there')


def helper_dies(ed, sid, cid, app_pid):
    """[latency] the table bake of a step dies mid-way: the artist is told in plain words, nothing changes, and the next
    step still lands (grade changes apply in call order; a failed bake must not hold the ones behind it)"""
    import threading
    full = lambda: ed.ok('grade.get', {'sequence': sid, 'clipId': cid})['grades'][0].get('grade') or {}  # noqa: E731
    g0 = full()
    killed = []

    def killer():
        t0 = time.time()
        while time.time() - t0 < 10 and not killed:
            # only this instance's own children whose command line is the table bake
            out = subprocess.run(['pgrep', '-P', str(app_pid), '-f', 'colorsci'], capture_output=True, text=True).stdout.split()
            for pid in out:
                if pid:
                    subprocess.run(['kill', '-9', pid])
                    killed.append(pid)
            time.sleep(0.005)
    th = threading.Thread(target=killer)
    th.start()
    time.sleep(0.05)
    # a grade never baked before (odd step), so a helper must run
    mid = ed.ok('chat.send', {'text': 'much darker'}, ctx={'actor': 'user', 'origin': 'gradestep'})['id']
    th.join()
    m = {}
    t0 = time.time()
    while time.time() - t0 < 20 and 'reply_complete' not in m:
        m = ed.ok('agent.metrics', {'message': mid})
        time.sleep(0.1)
    said = m.get('reply_text') or ''
    check(bool(killed), 'the table bake was stopped mid-way (%d helper)' % len(killed))
    check(full() == g0 and "didn't" in said and not any(w in said.lower() for w in ('lut', 'python', 'exit', 'process', 'file')),
          'nothing changed and the artist is told plainly: %r' % said)
    mid = ed.ok('chat.send', {'text': 'a bit warmer'}, ctx={'actor': 'user', 'origin': 'gradestep'})['id']
    m = {}
    t0 = time.time()
    while time.time() - t0 < 20 and 'reply_complete' not in m:
        m = ed.ok('agent.metrics', {'message': mid})
        time.sleep(0.1)
    check(abs(full().get('temp', 0) - g0.get('temp', 0) - 3) < 1e-6, 'the next step still lands (%r)' % m.get('reply_text'))
    ed.ok('project.undo_stack', {'do': 'undo'})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--socket', required=True)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)
    recogniser(ed)
    sid, cid = live(ed, os.path.abspath(a.out))
    pidfile = a.socket[:-5] + '/pid' if a.socket.endswith('.sock') else ''
    if pidfile and os.path.exists(pidfile):
        helper_dies(ed, sid, cid, int(open(pidfile).read().strip()))
    else:
        check(False, 'the instance pid is known (run-dev.sh pid file)')
    stale_ids(ed)
    print('%d failed' % len(FAILS))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
