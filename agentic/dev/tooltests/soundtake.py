#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check: a better sound recording for a take (README "sound"; agentic/autoedit/audiosync.py, soundclean.py, soundmix.py,
soundtake.py; src/agent/tools_sound.cpp; export.py's chosen sound).

Synthetic only: a 70 s take (picture + a far voice in a noisy room), an unrelated second take, and a "phone recording"
made from the take's sound: near and degraded, started 15 s late, its clock 40 ppm off, handled for its first 6 s, AAC
in an .m4a, dropped in a Downloads folder. Then:
  1. the three self-tests (alignment cases, cleaning with sync checked, handover / mix / samples);
  2. offline steps through soundtake.py: arrival matched by content to the right take only, aligned (offset, drift,
     sync and length after), the handover within 1 s of the end of the handling, a move, the mix, samples, the
     artist's choice (refused when not the artist's), an export for keeping carrying the mix sample-exact and one for
     sending carrying it compressed and in sync;
  3. with --socket (a running app): the same through the tools (sound.arrived with the recording named in words,
     sound.clean_voice, sound.handover with a move, sound.mix, sound.samples posting the card, sound.use refused for an
     agent and taken from the artist, sound.state), and export.remove naming the candidates when two exports differ only
     in sound ("the bigger one"), then moving the named one to the Trash.

usage: soundtake.py --out DIR [--socket S] [--skip-selftests] [--keep]
(with --socket, start the app with KDL_DOWNLOADS=DIR/dl and KDL_EXPORT_ROOT=DIR)
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
AUTO = os.path.join(HERE, '..', '..', 'autoedit')
sys.path.insert(0, AUTO)
sys.path.insert(0, HERE)
import audiosync  # noqa: E402
import soundmix  # noqa: E402
import numpy as np  # noqa: E402

PY = sys.executable
FF = audiosync.FFMPEG
fails = []


def check(ok, what, detail=''):
    print(('ok   ' if ok else 'FAIL ') + what + ('  (%s)' % detail if detail else ''))
    if not ok:
        fails.append(what)


def run(*args, env=None):
    r = subprocess.run([PY, os.path.join(AUTO, 'soundtake.py')] + list(args), capture_output=True, text=True, env=env)
    return (json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None), r.stderr.strip()


def make_library(root):
    rng = np.random.default_rng(21)
    os.makedirs(os.path.join(root, 'dl'))
    cp, pp, truth = soundmix.synth_take(root, rng, seconds=70, late=15.0, ppm=40, handled_for=6.0, knock_at=50.0)
    other = os.path.join(root, 'other.wav')
    x = audiosync.speechlike(40, np.random.default_rng(2), sr=48000)
    soundmix._write(other, (0.1 * x / np.abs(x).max())[:, None].astype('float32'), 48000)
    clips = []
    for cid, snd, dur in (('C0024', cp, 70), ('C0025', other, 40)):
        mov = os.path.join(root, cid + '.mov')
        subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=640x360:rate=25:d=%d' % dur, '-i', snd, '-map', '0:v', '-map', '1:a',
                        '-c:v', 'prores_ks', '-profile:v', '0', '-pix_fmt', 'yuv422p10le', '-c:a', 'pcm_s24le', '-shortest', mov], check=True)
        clips.append({'clip': cid, 'duration_s': dur, 'width': 640, 'height': 360, 'camera_settings_at_start': {'iso': 800}, 'source_path': mov})
    rec = os.path.join(root, 'dl', 'Porch voice memo.m4a')
    subprocess.run([FF, '-v', 'error', '-y', '-i', pp, '-c:a', 'aac', '-b:a', '128k', rec], check=True)
    os.remove(pp)
    json.dump(clips, open(os.path.join(root, 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {c['clip']: {'exposure': 0.0} for c in clips}}, open(os.path.join(root, 'grades.json'), 'w'))
    return clips, rec, truth


def export(root, preset, dest):
    job = {'title': 'Sound test', 'dest': dest, 'preset': preset, 'mode': 'clips', 'cache': root, 'grades': os.path.join(root, 'grades.json'),
           'items': [{'clip': 'C0024', 'name': 'By the porch', 'in_s': 0.0, 'out_s': 70.0}]}
    jp = os.path.join(root, 'job_%s.json' % preset)
    json.dump(job, open(jp, 'w'))
    env = dict(os.environ, KDL_EXPORT_ENGINE='ffmpeg')
    r = subprocess.run([PY, os.path.join(AUTO, 'export.py'), 'run', jp], capture_output=True, text=True, env=env)
    st = json.load(open(os.path.join(dest, '.export', 'state.json'))) if os.path.exists(os.path.join(dest, '.export', 'state.json')) else {}
    return r.returncode, st, r.stderr[-400:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--socket')
    ap.add_argument('--skip-selftests', action='store_true')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    root = os.path.abspath(a.out)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root)
    os.environ.setdefault('TMPDIR', root)

    # 1. self-tests
    if not a.skip_selftests:
        for mod in ('audiosync.py', 'soundclean.py', 'soundmix.py'):
            r = subprocess.run([PY, os.path.join(AUTO, mod), 'selftest'], capture_output=True, text=True)
            check(r.returncode == 0 and 'SELFTEST OK' in r.stdout, 'self-test %s' % mod,
                  '; '.join(l for l in r.stdout.splitlines() if 'FAIL' in l)[:300])

    # 2. offline, through soundtake.py
    clips, rec, truth = make_library(root)
    env = dict(os.environ, KDL_DOWNLOADS=os.path.join(root, 'dl'))
    t0 = time.time()
    r, err = run('arrived', root, env=env)
    check(r is not None and [t['take'] for t in r['takes']] == ['C0024'], 'arrival: matched by content to its take only', err or r['line'])
    if r is None:
        return finish(a, root)
    print('     line: %s  (%.1f s)' % (r['line'], time.time() - t0))
    check(r['line'].startswith('Starts 15 s after the camera') and r['line'].endswith('sure.'), 'arrival: one quiet line in words', r['line'])
    st = json.load(open(os.path.join(root, 'sound', 'C0024', 'state.json')))
    al = st['align']
    check(abs(al['offset_s'] - truth['late']) < 0.003, 'align: offset within 3 ms', '%.4f s' % al['offset_s'])
    check(abs(al['drift_ppm'] - truth['ppm']) < 15, 'align: drift found', '%.1f ppm' % al['drift_ppm'])
    check(al['in_sync'] and al['after']['same_length'], 'align: in sync and the camera\'s exact length after', json.dumps(al['after']))
    check(os.path.exists(os.path.join(root, 'sound', 'recordings', 'Porch voice memo.m4a')) and os.path.exists(rec),
          'arrival: the recording kept with the film, the original left where it was')
    h = st['handover']
    check(h['at'] is not None and -0.2 <= h['at'] - truth['handled_until'] <= 1.0, 'handover: handling at the start found within 1 s',
          'proposed %s, handled until %s' % (h['at'], truth['handled_until']))
    check(any(abs(k - truth['knock_at']) <= 1 for k in h['knocks']), 'handover: the later knock reported', h['line'])
    r, err = run('clean', root, '--take', 'C0024')
    check(r is not None and r['clean']['in_sync'], 'clean: in sync (checked), length kept', err or r['clean']['line'])
    proposed = h['at']
    r, err = run('handover', root, '--take', 'C0024', '--move', '2')
    check(r is not None and abs(r['handover']['at'] - proposed - 2) < 0.01 and 'later' in r['handover']['line'],
          'handover: "two seconds later" moves it', err or r['handover']['line'])
    r, err = run('mix', root, '--take', 'C0024', '--room', '40')
    m = (r or {}).get('mix') or {}
    check(r is not None and m.get('in_sync') and m.get('matched_within_lu', 9) < 0.5 and m.get('true_peak_db', 0) <= -0.9,
          'mix: in sync, loudness matched, peaks held', err or m.get('line'))
    n_cam = audiosync.audio_facts(clips[0]['source_path'])['samples']
    check(r is not None and audiosync.audio_facts(m['file'])['samples'] == n_cam, 'mix: the camera\'s exact length')
    r, err = run('samples', root, '--take', 'C0024')
    smp = ((r or {}).get('samples') or {}).get('samples') or []
    check(len(smp) == 5 and all(os.path.exists(s['file']) for s in smp), 'samples: four versions of the same passage and the handover', err)
    r, err = run('use', root, '--take', 'C0024', '--choice', 'mix', '--by', 'agent')
    check(r is None and 'only the artist' in err, 'choice: an agent cannot choose', err)
    r, err = run('use', root, '--take', 'C0024', '--choice', 'mix', '--by', 'user', '--words', 'use the phone mix', '--aac', '96')
    check(r is not None and r['choice']['use'] == 'mix', 'choice: the artist\'s word chooses the mix', err)

    # export carries the chosen sound
    rc, st1, e1 = export(root, 'keeping', os.path.join(root, 'exports', 'For keeping'))
    d1 = (st1.get('done') or {})
    v1 = next(iter(d1.values()), {})
    check(rc == 0 and v1.get('ok') and 'exactly as made' in v1.get('check', ''), 'export for keeping: the mix, sample-exact', e1 or v1.get('check'))
    rc, st2, e2 = export(root, 'sending', os.path.join(root, 'exports', 'For sending'))
    v2 = next(iter((st2.get('done') or {}).values()), {})
    check(rc == 0 and v2.get('ok') and 'in sync (checked)' in v2.get('check', ''), 'export for sending: the mix compressed, in sync', e2 or v2.get('check'))
    if v2.get('path'):
        br = subprocess.run([audiosync.FFPROBE, '-v', 'error', '-select_streams', 'a:0', '-show_entries', 'stream=bit_rate', '-of', 'csv=p=0', v2['path']],
                            capture_output=True, text=True).stdout.strip()
        check(br.isdigit() and 80000 <= int(br) <= 112000, 'export for sending: at the chosen level (96k)', br)
    # the camera's sound again: exports go back to the camera's exact sound
    run('use', root, '--take', 'C0024', '--choice', 'camera', '--by', 'user')
    rc, st3, e3 = export(root, 'keeping', os.path.join(root, 'exports', 'For keeping cam'))
    v3 = next(iter((st3.get('done') or {}).values()), {})
    check(rc == 0 and v3.get('ok') and "camera's sound exactly as recorded" in v3.get('check', ''), 'export: "keep the camera\'s sound" is honoured',
          e3 or v3.get('check'))
    run('use', root, '--take', 'C0024', '--choice', 'mix', '--by', 'user')

    # 3. in the app
    if a.socket:
        in_app(a, root)
    return finish(a, root)


def in_app(a, root):
    from scenario import Editor
    ed = Editor(a.socket)

    def c(tool, args, ctx):
        r = ed.call(tool, args, ctx, timeout=900)
        return r.get('result') if r.get('ok') else {'_error': r.get('error')}
    user, agent = {'actor': 'user'}, {'actor': 'agent', 'role': 'chat'}
    shutil.rmtree(os.path.join(root, 'sound'), ignore_errors=True)
    t = time.time()
    r = c('sound.arrived', {'library': root, 'words': 'the porch memo'}, user)
    ok = isinstance(r, dict) and r.get('takes') and r['takes'][0]['take'] == 'C0024'
    check(ok, 'app: sound.arrived, the recording named in words, matched and aligned', json.dumps(r)[:300])
    print('     app line: %s (%.1f s)' % ((r or {}).get('line'), time.time() - t))
    r = c('sound.clean_voice', {'library': root, 'take': 'C0024'}, user)
    check(isinstance(r, dict) and 'in sync' in (r.get('line') or ''), 'app: sound.clean_voice', json.dumps(r)[:300])
    r0 = c('sound.handover', {'library': root, 'take': 'C0024'}, user)
    r = c('sound.handover', {'library': root, 'take': 'C0024', 'move': 2}, user)
    check(isinstance(r, dict) and abs(((r or {}).get('handover') or {}).get('at', 0) - ((r0 or {}).get('handover') or {}).get('at', 0) - 2) < 0.01, 'app: sound.handover moved two seconds later', (r or {}).get('line'))
    r = c('sound.samples', {'library': root, 'take': 'C0024'}, user)
    check(isinstance(r, dict) and r.get('cardId'), 'app: sound.samples posts the sound card', json.dumps(r)[:200])
    card = (r or {}).get('cardId')
    if card:
        q = c('debug.qml', {'target': 'name:chatView', 'expr': 'chat.messages.count'}, user)
        print('     messages: %s' % json.dumps(q)[:120])
    r = c('sound.mix', {'library': root, 'take': 'C0024', 'room': 50, 'cardId': card or ''}, user)
    check(isinstance(r, dict) and r.get('mix', {}).get('room') == 50, 'app: sound.mix with more room, card refreshed', json.dumps(r)[:200])
    r = c('sound.use', {'library': root, 'take': 'C0024', 'choice': 'mix'}, agent)
    check(isinstance(r, dict) and '_error' in r, 'app: sound.use refused for an agent', json.dumps(r)[:200])
    r = c('sound.use', {'library': root, 'take': 'C0024', 'choice': 'mix', 'cardId': card or ''}, user)
    check(isinstance(r, dict) and r.get('choice', {}).get('use') == 'mix', 'app: sound.use, the artist\'s click', json.dumps(r)[:200])
    r = c('sound.state', {'library': root}, user)
    check(isinstance(r, dict) and r['takes'] and r['takes'][0]['choice']['use'] == 'mix', 'app: sound.state', json.dumps(r)[:200])
    r = c('sound.listen', {'stop': True}, user)
    check(isinstance(r, dict) and r.get('playing') is False, 'app: sound.listen stops')
    # export.remove: two exports of the same shot differing only in sound (made offline above under KDL_EXPORT_ROOT)
    r = c('export.remove', {'which': 'bigger', 'name': 'by the porch'}, agent)
    cands = (r or {}).get('candidates') or []
    check(isinstance(r, dict) and r.get('removed') is False and len(cands) >= 2 and "camera's sound" in r.get('line', ''),
          'app: "remove the bigger one" names the candidates in the artist\'s terms', (r or {}).get('line'))
    r = c('export.remove', {'sound': 'camera', 'name': 'by the porch'}, agent)
    check(isinstance(r, dict) and r.get('removed') is True and 'Trash' in r.get('line', ''), 'app: "the camera sound version" goes to the Trash',
          (r or {}).get('line'))


def finish(a, root):
    if not a.keep:
        shutil.rmtree(root, ignore_errors=True)
    print('\n%d failure(s)' % len(fails) if fails else '\nall checks passed')
    for f in fails:
        print('  - ' + f)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
