#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Export from the chat (README section 15): the filmmaker's "i just want the clips colorgraded then exported", from the
chat, with the same control as asking the engineer, and no file management.

Checks (PASS / FAIL lines; exit code = failures), on a fresh hidden instance with synthetic footage (the kit's ingest),
its results in this check's scratch (KDL_EXPORT_ROOT) and no Finder or QuickTime window (KDL_EXPORT_NO_OPEN=<log>):
  wiring   the tools are registered; the chat prompt routes "export ..." to export_plan; the chat role offers it; the
           card exists; the toolbar's Share is hooked
  plan     export.plan as the chat agent (every shot, whole) posts an export card drawn by ExportCard; it measures and
           says what, how big, how long and where in one line ("Movies > ..."), and nothing is made before Export
  guard    the agent cannot start an export or open the result
  run      the artist's click on Export: shot n of m with the time left; an edit made meanwhile does not disturb it;
           Stop (a click) keeps the finished shots and leaves nothing half made; Resume (a click) finishes the rest
           without making the finished ones again; "All 4 made and checked."
  result   4 whole graded 4K clips: frames as the camera's, plays in QuickTime (hvc1), Rec.709 tags, the camera's sound
           identical (decoded and compared here, independently of the app's own check)
  open     Show in Finder and Play (clicks) open the made film (recorded, not opened)
  share    /share (the instant layer) posts the card for the open cut; a click on Master and on For sending plans again
           in the same card; Export makes the cut at the film's rate with the frames of the cut, checked
  toolbar  the toolbar's Share (its action) in the Chat workspace posts the export card, not the render window
  height   the live card keeps its height when the chat turns busy and from planning to running to done
  agent    (--agent, the real chat agent claude-sonnet-5-5, about $0.03) "export the picnic clips" (a shoot titled
           "Picnic at the lake") posts the card for that shoot's shots; "export this cut for sending" the cut, for sending;
           nothing is started by the agent

  KDL_BUILD=<build dir> python export.py [--keep] [--agent]
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
KIT = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
sys.path.insert(0, KIT)
from common.instance import Instance, scratch_dir  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from chatwin import click_clear  # noqa: E402  (a control clear of the "Latest" band, not only its card in view)
import common.instance as kit_instance  # noqa: E402
kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')     # this tree's launcher and colour engine (not the kit's tree)
from common.cards import Chat  # noqa: E402
from common import library  # noqa: E402

FFMPEG = os.path.expanduser('~/CraftRoot/bin/ffmpeg')
FFPROBE = os.path.expanduser('~/CraftRoot/bin/ffprobe')
FAILS = []
PASSES = []


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)[:600]) if detail and not ok else ''), flush=True)
    (PASSES if ok else FAILS).append(name)


def wait_for(fn, timeout=6.0, poll=0.2):
    t0 = time.time()
    v = None
    while time.time() - t0 < timeout:
        try:
            v = fn()
        except Exception:  # noqa: BLE001
            v = None
        if v:
            return v
        time.sleep(poll)
    return v


def make_instance(name):
    build = os.path.basename(os.environ['KDL_BUILD'].rstrip('/'))
    inst = Instance(name, scratch=os.path.join(os.path.dirname(scratch_dir(name)), '%s-%s' % (name, build), 'inst'))
    inst.instance = name
    inst.name = '%s-%s' % (os.path.basename(inst.build.rstrip('/')), name)
    inst.socket = '/tmp/kdl-%s.sock' % inst.name
    inst.rundir = '/tmp/kdl-%s' % inst.name
    inst.config = 'kdenlive-fork-%s-%src' % (build, name)
    inst.settings_path = os.path.expanduser('~/Library/Preferences/' + inst.config)
    return inst


def probe(path):
    r = subprocess.run([FFPROBE, '-v', 'error', '-show_entries', 'stream=codec_type,codec_name,codec_tag_string,nb_frames,width,height,'
                        'avg_frame_rate,color_primaries,color_transfer,color_space:format=duration', '-of', 'json', path], capture_output=True, text=True)
    return json.loads(r.stdout or '{}')


def pcm_md5(path):
    r = subprocess.run([FFMPEG, '-v', 'error', '-i', path, '-map', '0:a:0', '-c:a', 'pcm_f32le', '-f', 'md5', '-'], capture_output=True, text=True)
    return r.stdout.strip()


def payload(chat, cid):
    m = chat.message(cid)
    return (m or {}).get('payload') or {}


def wait_phase(chat, cid, phases, timeout):
    return wait_for(lambda: (lambda p: p if p.get('phase') in phases else None)(payload(chat, cid)), timeout=timeout, poll=0.4)


def click(chat, cid, name):
    chat.ensure_visible(cid)
    c = wait_for(lambda: [x for x in chat.controls(cid, name=name) if x.get('visible', True)])
    if not c:
        return False
    click_clear(chat, cid, c[0])
    return True


def height(chat, cid):
    return chat.card_eval(cid, 'card.height')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true', help='leave the instance running')
    ap.add_argument('--agent', action='store_true', help='also ask the real chat agent (claude-sonnet-5-5, a few cents)')
    a = ap.parse_args()

    # ---- wiring (static)
    prompt = open(os.path.join(TREE, 'src', 'agent', 'prompts', 'chat_system.md')).read()
    check('wiring: the chat prompt routes an export to export_plan', 'export_plan' in prompt and 'the picnic clips' in prompt)
    roles = open(os.path.join(TREE, 'src', 'agent', 'agentroles.cpp')).read()
    check('wiring: the chat role offers export.plan', '"export.plan"' in roles.split('chatTools()')[1].split('return t;')[0])
    check('wiring: the card exists', os.path.exists(os.path.join(TREE, 'src', 'agent', 'qml', 'cards', 'ExportCard.qml')))
    mw = open(os.path.join(TREE, 'src', 'mainwindow.cpp')).read()
    check('wiring: the toolbar Share is hooked in the Chat workspace', 'export.share' in mw)

    inst = make_instance('share-export')
    root = os.path.dirname(inst.home)
    movies = os.path.join(root, 'movies')
    jobs = os.path.join(root, 'jobs')
    opened = os.path.join(root, 'opened.jsonl')
    for d in (movies, jobs):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
    if os.path.exists(opened):
        os.remove(opened)
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    env = {'KDL_EXPORT_ROOT': movies, 'KDL_EXPORT_JOBS': jobs, 'KDL_EXPORT_NO_OPEN': opened}
    if a.agent:
        env.update({'KDL_CHAT_MODEL': 'claude-sonnet-5-5', 'KDL_EDITOR_MODEL': 'claude-opus-5-5'})
    inst.start(env=env)
    chat = Chat(inst, origin='export')
    try:
        lib = library.synthetic(inst)
        print('library', os.path.basename(lib), flush=True)
        chat.clear()
        time.sleep(0.5)
        names = chat.tool('app.tools', {}).get('tools', [])
        check('wiring: the export tools are registered',
              all(t in names for t in ('export.plan', 'export.start', 'export.stop', 'export.status', 'export.show', 'export.share')))
        src = {os.path.splitext(os.path.basename(p))[0]: p for p in glob.glob(os.path.join(os.path.dirname(inst.library_root), 'synthetic-media', '*.mov'))}

        # ---- plan, as the chat agent would for "export every shot, just graded"
        r = chat.tool('export.plan', {'what': 'clips', 'all': True}, actor='agent')
        cid = r.get('cardId')
        check('plan: an export card is posted', bool(cid) and (chat.message(cid) or {}).get('card') == 'export', r)
        check('plan: it says what in words', 'every shot' in r.get('what', '') and r.get('started') is False, r)
        chat.ensure_visible(cid)
        check('plan: drawn by ExportCard (Export, How), not the placeholder',
              bool(wait_for(lambda: chat.controls(cid, name='exportStart'))) and bool(chat.controls(cid, name='exportHow')))
        h_plan = height(chat, cid)
        p = wait_phase(chat, cid, ('ready', 'failed'), 180)
        check('plan: measured, one line with what, size, time and where',
              bool(p) and p['phase'] == 'ready' and p['line'].startswith('Will make 4 shots, about') and 'Movies >' in p['line'], p)
        check('plan: the place is told in film words', bool(p) and p.get('where', '').startswith('Movies > ') and '/' not in p.get('where', ''), p.get('where') if p else '')
        made_dirs = [d for d in glob.glob(os.path.join(movies, '*', '*')) if os.path.isdir(d)]
        dest = made_dirs[0] if made_dirs else ''
        check('plan: nothing is made before Export', bool(dest) and not [f for f in os.listdir(dest) if not f.startswith('.')], made_dirs)
        h_ready = height(chat, cid)

        # ---- noise: "clean up the noise" is the artist's click only; the plan is measured again with it
        check('noise: the card offers it, off by default ("As shot")', chat.card_eval(cid, 'card.exRequest.noise || "off"') == 'off'
              and bool(wait_for(lambda: chat.controls(cid, name='exportNoise'))))
        line0 = (p or {}).get('line', '')
        seg = wait_for(lambda: [x for x in chat.controls(cid, text='Clean a little') if x.get('visible', True)])
        if seg:
            click_clear(chat, cid, seg[0])
        q = wait_for(lambda: (lambda x: x if (x.get('request') or {}).get('noise') == 'a little' and x.get('phase') == 'ready' else None)(payload(chat, cid)), 240, 0.4)
        check('noise: a click on "Clean a little" plans the export with the noise cleaned', bool(q), payload(chat, cid).get('request'))
        # (these 8-bit synthetic shots: the export's estimate may stay the same; the size change is checked on 10-bit
        # takes by tooltests/realfilm.py)
        check('noise: the export is planned again with it (a new plan, measured: size and time in the line)',
              bool(q) and q.get('jobId') != (p or {}).get('jobId') and 'about' in q.get('line', ''), (line0, q and q.get('line')))
        seg = wait_for(lambda: [x for x in chat.controls(cid, text='As shot') if x.get('visible', True)])
        if seg:
            click_clear(chat, cid, seg[0])
        p = wait_for(lambda: (lambda x: x if (x.get('request') or {}).get('noise') == 'off' and x.get('phase') == 'ready' else None)(payload(chat, cid)), 240, 0.4) or p
        check('noise: "As shot" by a click goes back', bool(p) and (p.get('request') or {}).get('noise') == 'off', p and p.get('line'))
        h_ready = height(chat, cid)

        # ---- guard
        for tool, args in (('export.start', {'jobId': p.get('jobId', '')}), ('export.show', {'jobId': p.get('jobId', '')})):
            try:
                chat.tool(tool, args, actor='agent')
                check('guard: the agent cannot call %s' % tool, False)
            except Exception:  # noqa: BLE001
                check('guard: the agent cannot call %s' % tool, True)

        # ---- busy
        chat.tool('chat.set_busy', {'busy': True})
        time.sleep(0.6)
        h_busy = height(chat, cid)
        chat.tool('chat.set_busy', {'busy': False})
        check('height: the card keeps its height when the chat turns busy, and from planning to ready', h_plan == h_ready == h_busy,
              (h_plan, h_ready, h_busy))

        # ---- run: Export by a click, an edit meanwhile, Stop by a click
        check('run: Export is clicked', click(chat, cid, 'exportStart'))
        run = wait_for(lambda: (lambda q: q if q.get('phase') == 'running' and (q.get('n') or 0) >= 2 else None)(payload(chat, cid)), 120, 0.3)
        check('run: shot n of m with the time left', bool(run) and run['line'].startswith('Shot 2 of 4') and 'left' in run['line'], run and run.get('line'))
        h_run = height(chat, cid)
        clips = chat.tool('sequence.get', {'effects': False}).get('clips', [])
        audio = [c for c in clips if str(c.get('track', '')).startswith('A')]
        if audio:
            chat.as_user('audio.mute', {'clipId': audio[0]['id'], 'mute': True})     # the artist edits meanwhile
        check('run: Stop is clicked', click(chat, cid, 'exportStop'))
        st = wait_phase(chat, cid, ('stopped', 'done', 'failed'), 60)
        made = [f for f in os.listdir(dest) if not f.startswith('.')]
        check('stop: stopped, the finished shots kept', bool(st) and st['phase'] == 'stopped' and st['line'].startswith('Stopped after')
              and len(made) >= 1 and len(made) == len(st.get('made', [])), (st, made))
        check('stop: nothing half made is left', not [f for f in made if 'partial' in f], made)
        kept = {f: os.path.getmtime(os.path.join(dest, f)) for f in made}
        check('stop: Resume is offered', bool(wait_for(lambda: chat.card_eval(cid, 'card.exPhase') == 'stopped'))
              and chat.card_eval(cid, 'card.exPhase === "stopped" ? "Resume" : ""') == 'Resume')
        check('run: Resume is clicked', click(chat, cid, 'exportStart'))
        done = wait_phase(chat, cid, ('done', 'problem', 'failed'), 300)
        check('resume: all made and checked', bool(done) and done['phase'] == 'done' and done['line'] == 'All 4 made and checked.', done)
        check('resume: the finished shots were not made again', all(os.path.getmtime(os.path.join(dest, f)) == t for f, t in kept.items()))
        time.sleep(0.5)
        h_done = height(chat, cid)
        check('height: the same from planning to running to done', h_ready == h_run == h_done, (h_ready, h_run, h_done))
        check('result: one line says what the check found', bool(done) and done.get('check', '').startswith('Checked: all'), done and done.get('check'))

        # ---- result, checked here independently
        outs = sorted(f for f in os.listdir(dest) if not f.startswith('.'))
        check('result: 4 whole shots', len(outs) == 4, outs)
        n_sound = 0
        for f in outs:
            pr = probe(os.path.join(dest, f))
            v = [s for s in pr['streams'] if s['codec_type'] == 'video'][0]
            au = [s for s in pr['streams'] if s['codec_type'] == 'audio']
            # which camera file: the shot's caption is a name; match by frame count and sound against every source
            cands = [s for s in src.values() if [x for x in probe(s)['streams'] if x['codec_type'] == 'video'][0]['nb_frames'] == v['nb_frames']]
            sv = [x for x in probe(cands[0])['streams'] if x['codec_type'] == 'video'][0] if cands else {}
            # its own frame: the camera's size (1920x1080 here), never cropped or blown up to a 16:9 4K canvas; the
            # anamorphic one de-squeezed whole (for keeping 1920x1080 at 1.6x -> 3072x1080; for sending -> 1920x676)
            own = (v['width'], v['height']) in ((sv.get('width'), sv.get('height')), (sv.get('width'), int(round(sv.get('height', 0) / 1.6)) // 2 * 2),
                                                (int(round(sv.get('width', 0) * 1.6)) // 2 * 2, sv.get('height')))
            ok = v['codec_tag_string'] == 'hvc1' and own and all(v.get(k) == 'bt709' for k in ('color_primaries', 'color_transfer', 'color_space'))
            check('result: %s keeps its own frame (%sx%s), plays in QuickTime, Rec.709, every frame of the camera file' % (f, v['width'], v['height']),
                  ok and bool(cands), v)
            if au:
                same = any(pcm_md5(s) == pcm_md5(os.path.join(dest, f)) for s in cands)
                n_sound += same
                check('result: %s has the camera\'s sound, identical when decoded' % f, same)
        check('result: three shots with sound compared (the fourth is silent)', n_sound == 3, n_sound)

        # ---- open
        for name, how in (('exportShow', 'finder'), ('exportPlay', 'play')):
            click(chat, cid, name)
            rec = wait_for(lambda: [json.loads(x) for x in open(opened)] if os.path.exists(opened) else None, 5)
            hit = [x for x in (rec or []) if x.get('how') == how]
            check('open: %s opens the made film' % name, bool(hit) and os.path.exists(hit[-1]['opened']) and hit[-1]['opened'].startswith(dest), rec)

        # ---- /share: the cut, choices by clicks, made at the film's rate
        before = len(chat.cards('export'))
        r = chat.tool('instant.run', {'command': 'share'}, actor='user')
        c2 = wait_for(lambda: (lambda cs: cs[-1]['id'] if len(cs) > before else None)(chat.cards('export')), 10)
        check('share: /share posts the export card for the open cut', bool(c2) and 'the cut' in payload(chat, c2).get('whatWords', ''), r)
        wait_phase(chat, c2, ('ready',), 120)
        chat.ensure_visible(c2)
        job1 = payload(chat, c2).get('jobId')
        m = wait_for(lambda: [x for x in chat.controls(c2, text='Master') if x.get('visible', True)])
        if m:
            click_clear(chat, c2, m[0])
        q = wait_for(lambda: (lambda q: q if q.get('preset') == 'master' and q.get('jobId') != job1 else None)(payload(chat, c2)), 10)
        check('share: a click on Master plans again in the same card', bool(q) and q.get('presetWords') == 'master', payload(chat, c2))
        wait_phase(chat, c2, ('ready',), 120)
        sn = wait_for(lambda: [x for x in chat.controls(c2, text='For sending') if x.get('visible', True)])
        if sn:
            click_clear(chat, c2, sn[0])
        q = wait_for(lambda: (lambda q: q if q.get('preset') == 'sending' and q.get('phase') == 'ready' else None)(payload(chat, c2)), 120)
        check('share: For sending is chosen and measured', bool(q) and q['line'].startswith('Will make the cut'), q)
        click(chat, c2, 'exportStart')
        d2 = wait_phase(chat, c2, ('done', 'problem', 'failed'), 300)
        check('share: the cut is made and checked', bool(d2) and d2['phase'] == 'done' and d2['line'].startswith('Made and checked'), d2)
        cutdir = [x for x in glob.glob(os.path.join(movies, '*', 'For sending'))]
        files = [os.path.join(cutdir[0], f) for f in os.listdir(cutdir[0]) if not f.startswith('.')] if cutdir else []
        info = chat.tool('project.info')
        if files:
            v = [s for s in probe(files[0])['streams'] if s['codec_type'] == 'video'][0]
            seq = chat.tool('sequence.get', {'effects': False})
            vids = [c for c in seq.get('clips', []) if str(c.get('track', '')).startswith('V')]
            want = sum(c['duration'] for c in vids)
            rate = eval(v['avg_frame_rate'] + '.0')
            check('share: the cut has the frames of the cut at the film\'s rate (%s frames)' % want,
                  int(v['nb_frames']) == want and abs(rate - float(info.get('profile', {}).get('fps') or rate)) < 0.01, (v, want, info.get('profile')))
        else:
            check('share: the cut file exists', False, cutdir)

        # ---- toolbar Share
        before = len(chat.cards('export'))
        chat.tool('ui.trigger', {'name': 'project_render'})
        c3 = wait_for(lambda: len(chat.cards('export')) > before, 10)
        wins = chat.tool('ui.windows', {})
        check('toolbar: Share in the Chat workspace posts the export card', bool(c3), wins)
        check('toolbar: the render window does not open', 'Render' not in json.dumps(wins), wins)

        # ---- the real chat agent, from words
        if a.agent:
            chat.tool('library.title_shoot', {'shoot': 'shoot-01', 'title': 'Picnic at the lake'})
            for words, want in (("export the picnic clips", lambda q: 'picnic' in q.get('whatWords', '').lower() and q.get('what') == 'clips'),
                                ('export this cut for sending', lambda q: q.get('what') == 'cut' and q.get('preset') == 'sending')):
                before = [c['id'] for c in chat.cards('export')]
                chat.tool('chat.send', {'text': words}, actor='user')
                new = wait_for(lambda: [c for c in chat.cards('export') if c['id'] not in before], 90, 1.0)
                q = (new[-1].get('payload') or {}) if new else {}
                check('agent: "%s" posts the right export card' % words, bool(new) and want(q), q)
                check('agent: "%s" does not start it' % words, bool(new) and q.get('phase') in ('planning', 'ready'), q.get('phase'))
                wait_phase(chat, new[-1]['id'], ('ready', 'failed'), 120) if new else None
            replies = [m.get('text', '') for m in chat.messages() if m.get('kind') == 'agent' or m.get('role') == 'assistant']
            check('agent: never says it was exported', not [r for r in replies if 'exported' in r.lower() or 'has started' in r.lower()], replies[-4:])
    finally:
        if not a.keep:
            inst.stop()
    print('%d passed, %d failed' % (len(PASSES), len(FAILS)))
    return len(FAILS)


if __name__ == '__main__':
    sys.exit(main())
