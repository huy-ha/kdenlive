#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Export from the chat, the verifier's findings fixed (README 15.5.4 to 15.5.7), in the app, on synthetic footage:

  quit     the app quits while an export runs: nothing it started is left running; after a restart the card says it
           stopped when the app closed (not "Shot 2 of 4 · about 31 s left"), offers Resume, and Resume finishes it
           without making the finished shots again
  kill     the app is killed (SIGKILL, no chance to clean up) while an export runs: export.py and what it started are
           gone within seconds; after a restart the card is stopped with Resume
  failure  a camera file that moved: the card and export.status say one film sentence with what to do (no path, no
           ffmpeg text); the raw cause is behind the card's Details (and in the trace); the card keeps its height
  change   export.change while it runs: "stop after this one" stops after the shot in progress; "just these"
           (only=[one shot]) and Resume makes only that one and says the rest were left out
  after    "grade them, then export": export.after_look (as the chat agent) is remembered; when the artist chooses a
           look (grade.apply_option, the artist's click) the export card appears by itself with its plan, not started
  agent    (--agent, the real chat agent claude-sonnet-5-5 with the editor claude-opus-5-5, under $1) "i just want the
           clips colorgraded then exported": the look options are offered AND the export is remembered without asking
           again; choosing a look brings the export card

  KDL_BUILD=<build dir> python sharefix.py [--keep] [--agent]
"""
import argparse
import glob
import json
import os
import shutil
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import export as fx  # noqa: E402  (the export check's helpers: instance, kit, waits)

check, wait_for, payload, wait_phase, click, height = fx.check, fx.wait_for, fx.payload, fx.wait_phase, fx.click, fx.height
Chat, library = fx.Chat, fx.library


def ours(root):
    """Processes started for this check's exports (export.py, render.py, ffmpeg): their command lines name its folders."""
    r = subprocess.run(['pgrep', '-fl', root], capture_output=True, text=True)
    return [ln for ln in r.stdout.splitlines() if ln.strip() and 'pgrep' not in ln and ('export.py' in ln or 'render.py' in ln or 'ffmpeg' in ln)]


def wait_running(chat, cid, n=1, timeout=180):
    return wait_for(lambda: (lambda q: q if q.get('phase') == 'running' and (q.get('n') or 0) >= n else None)(payload(chat, cid)), timeout, 0.3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--agent', action='store_true')
    ap.add_argument('--only', default='quit,kill,failure,change,after', help='sections to run (comma separated)')
    a = ap.parse_args()

    inst = fx.make_instance('sharefix')
    root = os.path.dirname(inst.home)
    movies, jobs, opened = os.path.join(root, 'movies'), os.path.join(root, 'jobs'), os.path.join(root, 'opened.jsonl')
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (movies, jobs, inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    env = {'KDL_EXPORT_ROOT': movies, 'KDL_EXPORT_JOBS': jobs, 'KDL_EXPORT_NO_OPEN': opened}
    if a.agent:
        env.update({'KDL_CHAT_MODEL': 'claude-sonnet-5-5', 'KDL_EDITOR_MODEL': 'claude-opus-5-5', 'KDL_AGENT_MAX_BUDGET_USD': '1.0'})
    inst.start(env=env)
    chat = Chat(inst, origin='sharefix')
    try:
        lib = library.synthetic(inst)
        print('library', os.path.basename(lib), flush=True)
        chat.clear()
        time.sleep(0.5)

        do = set(a.only.split(','))
        if 'quit' in do:
            # ---- quit while it runs
            r = chat.tool('export.plan', {'what': 'clips', 'all': True}, actor='agent')
            cid, job = r['cardId'], r['jobId']
            wait_phase(chat, cid, ('ready', 'failed'), 180)
            click(chat, cid, 'exportStart')
            run = wait_running(chat, cid, 2)
            check('quit: it runs (shot 2 of 4)', bool(run), payload(chat, cid))
            before = ours(root)
            inst.stop()
            time.sleep(1.0)
            left = ours(root)
            check('quit: nothing the export started is left running', bool(before) and not left, (before, left))
            inst.start(env=env)
            chat = Chat(inst, origin='sharefix')
            p = wait_for(lambda: (lambda q: q if q.get('phase') == 'stopped' else None)(payload(chat, cid)), 20, 0.5)
            check('quit: after a restart the card says it stopped when the app closed', bool(p) and 'when the app closed' in p.get('line', ''), payload(chat, cid))
            st = chat.tool('export.status', {'jobId': job})
            check('quit: export.status tells the real state (stopped)', st.get('state') == 'stopped', st)
            chat.ensure_visible(cid)
            if os.environ.get('SHAREFIX_SHOTS'):
                chat.shot(os.path.join(os.environ['SHAREFIX_SHOTS'], 'after_restart.png'))
            check('quit: Resume is offered', bool(wait_for(lambda: chat.card_eval(cid, 'card.exPhase') == 'stopped'))
                  and bool(wait_for(lambda: [x for x in chat.controls(cid, name='exportStart') if x.get('visible', True)])))
            dest = st.get('dest', '')
            kept = {f: os.path.getmtime(os.path.join(dest, f)) for f in os.listdir(dest) if not f.startswith('.')} if dest else {}
            click(chat, cid, 'exportStart')
            done = wait_phase(chat, cid, ('done', 'problem', 'failed'), 400)
            check('quit: Resume finishes it', bool(done) and done['phase'] == 'done' and done['line'] == 'All 4 made and checked.', done)
            check('quit: the shots finished before the quit were not made again (%d)' % len(kept),
                  all(os.path.getmtime(os.path.join(dest, f)) == t for f, t in kept.items()))

        if 'kill' in do:
            # ---- a forced kill
            r = chat.tool('export.plan', {'what': 'clips', 'all': True, 'preset': 'sending'}, actor='agent')
            cid2, job2 = r['cardId'], r['jobId']
            wait_phase(chat, cid2, ('ready', 'failed'), 180)
            chat.ensure_visible(cid2)
            click(chat, cid2, 'exportStart')
            check('kill: it runs', bool(wait_running(chat, cid2, 1)), payload(chat, cid2))
            time.sleep(1.0)
            before = ours(root)
            os.kill(inst.pid(), signal.SIGKILL)
            t0 = time.time()
            while time.time() - t0 < 15 and ours(root):
                time.sleep(0.3)
            left = ours(root)
            check('kill: export.py and what it started are gone within %.1f s of a forced kill' % (time.time() - t0), bool(before) and not left, (before, left))
            for ln in left:
                os.kill(int(ln.split()[0]), signal.SIGKILL)
            inst.stop()
            inst.start(env=env)
            chat = Chat(inst, origin='sharefix')
            p = wait_for(lambda: (lambda q: q if q.get('phase') == 'stopped' else None)(payload(chat, cid2)), 20, 0.5)
            check('kill: after a restart the card is stopped, with Resume', bool(p) and 'Resume' in p.get('line', ''), payload(chat, cid2))

        if 'failure' in do:
            # ---- a failure, in film words
            srcs = sorted(glob.glob(os.path.join(os.path.dirname(inst.library_root), 'synthetic-media', '*.mov')))
            moved = srcs[0] + '.away'
            r = chat.tool('export.plan', {'what': 'clips', 'all': True}, actor='agent')
            cid3, job3 = r['cardId'], r['jobId']
            wait_phase(chat, cid3, ('ready', 'failed'), 180)
            chat.ensure_visible(cid3)
            h0 = height(chat, cid3)
            os.rename(srcs[0], moved)
            try:
                click(chat, cid3, 'exportStart')
                f = wait_phase(chat, cid3, ('failed', 'done', 'problem'), 300)
            finally:
                os.rename(moved, srcs[0])
            line = (f or {}).get('line', '')
            check('failure: the card says one film sentence with what to do', bool(f) and f['phase'] == 'failed' and 'Put the footage back' in line
                  and '/' not in line and 'ffmpeg' not in line.lower(), f)
            st = chat.tool('export.status', {'jobId': job3})
            check('failure: export.status (what the chat agent reads) has no path or raw text', st.get('state') == 'failed' and '/' not in json.dumps(st.get('line'))
                  and 'details' not in st, st)
            check('failure: the raw cause is kept for the Details', bool((f or {}).get('details')), f)
            h1 = height(chat, cid3)
            ok = click(chat, cid3, 'exportDetails')
            time.sleep(0.4)
            shown = chat.card_eval(cid3, 'card.exDetails')
            h2 = height(chat, cid3)
            check('failure: Details shows the raw cause in the line\'s place', ok and shown is True, shown)
            if os.environ.get('SHAREFIX_SHOTS'):
                chat.shot(os.path.join(os.environ['SHAREFIX_SHOTS'], 'failed_details.png'))
                click(chat, cid3, 'exportDetails')
                time.sleep(0.4)
                chat.shot(os.path.join(os.environ['SHAREFIX_SHOTS'], 'failed.png'))
                click(chat, cid3, 'exportDetails')
            check('failure: the card keeps its height (ready, failed, details)', h0 == h1 == h2, (h0, h1, h2))
            tr = chat.tool('trace.tail', {'n': 200})
            check('failure: the raw cause goes to the trace', 'export.failed' in json.dumps(tr), str(tr)[:300])
            click(chat, cid3, 'exportStart')            # Resume: the footage is back
            d3 = wait_phase(chat, cid3, ('done', 'problem', 'failed'), 400)
            check('failure: Resume after the footage is back finishes it', bool(d3) and d3['phase'] == 'done', d3)

        if 'change' in do:
            # ---- re-scoping while it runs
            r = chat.tool('export.plan', {'what': 'clips', 'all': True, 'preset': 'master'}, actor='agent')
            cid4, job4 = r['cardId'], r['jobId']
            wait_phase(chat, cid4, ('ready', 'failed'), 180)
            chat.ensure_visible(cid4)
            time.sleep(0.6)
            check('change: Export is clicked', click(chat, cid4, 'exportStart'))
            if not wait_running(chat, cid4, 1, timeout=15):
                # a click that landed while the conversation was still moving (seen once after two restarts): the
                # artist would click again; say what the card showed
                print('note: Export clicked again; the card showed', chat.card_eval(cid4, '[card.exStatus, card.interactive, card.pending, card.exPhase]'),
                      flush=True)
                btn = [x for x in chat.controls(cid4, name='exportStart') if x.get('visible', True)]
                print('note: the button was at', btn[:1], flush=True)
                # the button's own handler (the same exStart() the click runs): the long conversation of this check
                # (three earlier export cards and two restarts) can leave the button under the composer
                chat.card_eval(cid4, 'card.exStart()')
            check('change: it runs', bool(wait_running(chat, cid4, 1)),
                  (payload(chat, cid4), chat.card_eval(cid4, '[card.exStatus, card.interactive, card.pending, card.exPhase]')))
            c = chat.tool('export.change', {'stopAfterCurrent': True}, actor='agent')
            check('change: "stop after this one" is told plainly', 'stops after the shot' in c.get('changed', ''), c)
            s4 = wait_phase(chat, cid4, ('stopped', 'done', 'failed'), 300)
            check('change: it stopped after one shot, as asked', bool(s4) and s4['phase'] == 'stopped' and 'as asked' in s4['line'] and len(s4.get('made', [])) == 1, s4)
            made1 = [m['name'] for m in s4.get('made', [])] if s4 else []
            items = json.load(open(os.path.join(jobs, job4, 'job.json')))['items']
            last = items[-1]['clip']
            c = chat.tool('export.change', {'jobId': job4, 'only': [last]}, actor='agent')
            check('change: "just this one" is told plainly', 'only 1 shot will be made' in c.get('changed', '').lower(), c)
            chat.ensure_visible(cid4)
            time.sleep(0.6)                          # let the scroll settle before the click
            click(chat, cid4, 'exportStart')
            if not wait_for(lambda: payload(chat, cid4).get('phase') != 'stopped', 15, 0.5):
                print('note: Resume pressed through the card\'s own handler after a missed click', flush=True)
                chat.card_eval(cid4, 'card.exStart()')
            d4 = wait_phase(chat, cid4, ('done', 'problem', 'failed'), 300)
            names = [m['name'] for m in (d4 or {}).get('made', [])]
            check('change: only the asked shot is made, the finished one kept, the rest left out',
                  bool(d4) and d4['phase'] == 'done' and len(names) == 2 and set(made1) <= set(names) and 'left out as asked' in d4['line'], d4)

        if 'after' in do:
            # ---- "grade, then export": the second half carried by itself
            # an older looks card, already chosen on: a look chosen there again must not bring the export
            old = chat.grade_options(timeout=180)
            oopts = payload(chat, old).get('options', [])
            chat.tool('grade.apply_option', {'card': old, 'option': oopts[0]['id']}, actor='user')
            time.sleep(1.0)
            r = chat.tool('export.after_look', {'what': 'clips', 'all': True}, actor='agent')
            check('after: export.after_look is remembered', r.get('remembered') is True, r)
            before = [x['id'] for x in chat.cards('export')]
            chat.tool('grade.apply_option', {'card': old, 'option': oopts[-1]['id']}, actor='user')
            time.sleep(3.0)
            st_after = chat.tool('export.status', {})
            check('after: a look chosen on an older looks card does not bring the export', not [x for x in chat.cards('export') if x['id'] not in before]
                  and st_after.get('afterLook') == 1, (len(before), [(x['id'], (x.get('payload') or {}).get('what')) for x in chat.cards('export')], st_after.get('afterLook')))
            gid = chat.grade_options(timeout=180)
            opts = payload(chat, gid).get('options', [])
            # by id: an older export card leaving the list (folded away) is not a new one
            check('after: no export card before a look is chosen', not [x for x in chat.cards('export') if x['id'] not in before],
                  [(x['id'], (x.get('payload') or {}).get('what'), (x.get('payload') or {}).get('phase'), (x.get('payload') or {}).get('line')) for x in chat.cards('export') if x['id'] not in before])
            chat.tool('grade.apply_option', {'card': gid, 'option': opts[0]['id']}, actor='user')
            new = wait_for(lambda: [x for x in chat.cards('export') if x['id'] not in before], 15, 0.5)
            q = (new[-1].get('payload') or {}) if new else {}
            check('after: choosing the look brings the export card by itself', bool(new) and q.get('what') == 'clips', q)
            if new:
                q = wait_phase(chat, new[-1]['id'], ('ready', 'failed'), 180) or {}
                check('after: with its plan, not started', q.get('phase') == 'ready' and q.get('line', '').startswith('Will make 4 shots'), q)
            check('after: it is used once', chat.tool('export.status', {}).get('afterLook') == 0)
            # asked for directly while one waits (export as it is): the card comes now, the waiting one is dropped
            chat.tool('export.after_look', {'what': 'clips', 'all': True}, actor='agent')
            b2 = [x['id'] for x in chat.cards('export')]
            chat.tool('export.plan', {'what': 'clips', 'all': True}, actor='agent')
            check('after: an export asked for directly replaces the waiting one', chat.tool('export.status', {}).get('afterLook') == 0)
            g3 = chat.grade_options(timeout=180)
            chat.tool('grade.apply_option', {'card': g3, 'option': payload(chat, g3)['options'][0]['id']}, actor='user')
            time.sleep(3.0)
            check('after: no second export card comes later', len([x for x in chat.cards('export') if x['id'] not in b2]) == 1)

        if a.agent:
            before = [x['id'] for x in chat.cards('export')]
            gbefore = [x['id'] for x in chat.cards('grade-options')]
            chat.tool('chat.send', {'text': 'i just want the clips colorgraded then exported'}, actor='user')
            g = wait_for(lambda: [x for x in chat.cards('grade-options') if x['id'] not in gbefore], 400, 2.0)
            st = chat.tool('export.status', {})
            check('agent: looks are offered for the artist to choose', bool(g))
            check('agent: the export half is remembered without asking again', st.get('afterLook', 0) >= 1, st)
            if g:
                gp = payload(chat, g[-1]['id'])
                chat.tool('grade.apply_option', {'card': g[-1]['id'], 'option': gp['options'][0]['id']}, actor='user')
                new = wait_for(lambda: [x for x in chat.cards('export') if x['id'] not in before], 20, 0.5)
                check('agent: choosing the look brings the export card', bool(new), new)
            replies = [m.get('text', '') for m in chat.messages() if m.get('kind') == 'agent' or m.get('role') == 'assistant']
            print('agent said:', replies[-3:], flush=True)
    finally:
        if not a.keep:
            inst.stop()
        for ln in ours(root):
            try:
                os.kill(int(ln.split()[0]), signal.SIGKILL)
            except (OSError, ValueError):
                pass
        shutil.rmtree(movies, ignore_errors=True)
    print('%d passed, %d failed' % (len(fx.PASSES), len(fx.FAILS)))
    return len(fx.FAILS)


if __name__ == '__main__':
    sys.exit(main())
