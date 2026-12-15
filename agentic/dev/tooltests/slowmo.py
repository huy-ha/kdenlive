#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Slow motion as an export and its sound (agentic/autoedit/slowmo.py, fastexport out_fps / audio none / sound_file).

  python3 agentic/dev/tooltests/slowmo.py --out DIR [--tool PATH/gradeexport]

SYNTHETIC media only: a 59.94 take (10-bit 4:2:2 HEVC, full range, as the camera writes) whose picture flashes white on
frame 15 of every second and whose sound has a click at exactly that frame's time over a steady 440 Hz tone. Checked:
  method     the natural-pitch stretchers on the click track and on noise bursts ("claps"): onset against where it
             belongs (mean, spread), the tone's pitch and purity, how long a click rings; rubberband only when present
  export     the take slowed 2.5 x to 23.976 with each sound choice (natural (auto and atempo), deep, none): every source frame in the
             file, plays at 24000/1001, one encode told the real rate (retime native); sound as long as the picture
             (end within one frame); each flash and its click within 20 ms at the start, the end and throughout
  rate       a bit-rate export of the slowed take lands at the asked bit rate AS PLAYED (the by-hand re-timing lands
             2.5 x under it); in quality mode the bits are the same either way (stated, not a failure)
  nosound    a normal-speed export with no sound: no sound track, all frames
  job        export.py (the chat's export) with a slowed take (deep sound) and with no sound
  memory     the film remembers the sound choice; the offer appears for 59.94 in a 23.976 film and not for 23.976
The native exporter: --tool, else the KDL_BUILD bundle's when it knows out_fps, else built from the tree into DIR
(native/build.sh, ~5 s). Writes DIR/slowmo.json. Exit code 0 when every check passed.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
AUTOEDIT = os.path.abspath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTOEDIT)
FAILS, RESULTS = [], {}
FRAME_MS = 1000.0 * 1001 / 24000


def check(name, ok, detail=''):
    print('%s %s %s' % ('PASS' if ok else 'FAIL', name, detail), flush=True)
    RESULTS.setdefault('checks', []).append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:3000]})
    if not ok:
        FAILS.append(name)


def click(expr_t):
    return "if(lt(mod(%s*60000/1001-15\\,60)\\,0.24)*gte(%s\\,0.2)\\,0.9*sin(2*PI*2000*%s)\\,0)" % (expr_t, expr_t, expr_t)


def make_media(d, ff, seconds=8):
    src = os.path.join(d, 'take5994.mov')
    c = click('t')
    tone = '0.08*sin(2*PI*440*t)+' + c
    subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    "testsrc2=s=1280x720:rate=60000/1001:d=%d,lutyuv=y=val*0.35,drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='eq(mod(n\\,60)\\,15)'" % seconds,
                    '-f', 'lavfi', '-i', "aevalsrc='%s|%s':s=48000:d=%d" % (tone, tone, seconds),
                    '-map', '0:v', '-map', '1:a', '-c:v', 'hevc_videotoolbox', '-profile:v', 'rext', '-pix_fmt', 'p210le', '-q:v', '60',
                    '-tag:v', 'hvc1', '-color_range', 'pc', '-c:a', 'pcm_s16le', '-shortest', src], check=True)
    clap = os.path.join(d, 'claps.wav')
    subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    "aevalsrc='0.05*sin(2*PI*220*t)+0.03*sin(2*PI*1330*t)+if(lt(mod(t*60000/1001-15\\,60)\\,1.2)*gte(t\\,0.2)\\,0.8*(random(0)*2-1)*exp(-(mod(t*60000/1001-15\\,60))*3)\\,0)':s=48000:d=%d" % seconds,
                    '-c:a', 'pcm_s16le', clap], check=True)
    return src, clap


def find_tool(out, given):
    import fastexport as FX
    if given:
        return given
    if os.environ.get('KDL_BUILD'):
        t = os.path.join(os.environ['KDL_BUILD'], 'bin', 'kdenlive.app', 'Contents', 'MacOS', 'gradeexport')
        if os.path.exists(t) and FX.tool_has(t, 'out_fps'):
            return t
    nd = os.path.join(out, 'native')
    subprocess.run(['bash', os.path.join(AUTOEDIT, 'native', 'build.sh'), nd], check=True, capture_output=True)
    return os.path.join(nd, 'gradeexport')


def method_check(S, src, clap, d):
    events = [(15 + 60 * k) * 1001 / 60000 * 2.5 for k in range(7)]
    methods = ['atempo'] + (['rubberband'] if S._have_rubberband() else [])
    res = {}
    for name, inp in (('clicks', src), ('claps', clap)):
        for m in methods:
            r = S.slow_sound(inp, os.path.join(d, 'm-%s-%s.wav' % (name, m)), '60000/1001', '24000/1001', 'natural', frames=479, method=m, shift_ms=0)
            x = S._audio(r['path'])
            on = S.onsets(x)
            offs = [1000 * (min(on, key=lambda o: abs(o - e)) - e) for e in events]
            env = np.abs(x)
            ring = []
            for e in events:
                w = env[int((e - 0.15) * 48000):int((e + 0.15) * 48000)]
                ring.append(1000 * np.count_nonzero(w > 0.1 * w.max()) / 48000)
            row = {'samples': r['samples'], 'onset_ms': [round(o, 2) for o in offs], 'mean_ms': round(float(np.mean(offs)), 2),
                   'sd_ms': round(float(np.std(offs)), 2), 'ring_ms': round(float(np.mean(ring)), 1)}
            if name == 'clicks':
                pk, pur = [], []
                for e in events[:-1]:
                    seg = x[int((e + 0.35) * 48000):int((e + 0.35) * 48000) + 32768]
                    if len(seg) < 32768:
                        continue
                    sp = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
                    f = np.fft.rfftfreq(len(seg), 1 / 48000.0)
                    pk.append(float(f[np.argmax(sp)]))
                    pur.append(float(sp[(f > 425) & (f < 455)].sum() / sp.sum()))
                row.update(tone_hz=round(float(np.median(pk)), 1), tone_purity=round(float(np.min(pur)), 4))
                check('method %s keeps the pitch' % m, abs(row['tone_hz'] - 440) < 3 and row['tone_purity'] > 0.98, row)
            check('method %s %s: constant length' % (m, name), r['samples'] == int(round(479 / (24000 / 1001.0) * 48000)), r['samples'])
            res['%s/%s' % (m, name)] = row
            print(m, name, row, flush=True)
    for m in methods:
        mean = np.mean([res['%s/%s' % (m, n)]['mean_ms'] for n in ('clicks', 'claps')])
        check('method %s: measured lead matches the compensation in slowmo.SHIFT_MS (within 5 ms)' % m, abs(-mean - S.SHIFT_MS[m]) < 5,
              'measured %.1f ms, compensation %.1f ms' % (-mean, S.SHIFT_MS[m]))
    RESULTS['method'] = res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--tool')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    os.environ['KDL_EXPORT_WORK'] = os.path.join(out, 'work')
    os.environ['KDL_PRERENDER'] = os.path.join(out, 'pre')
    os.environ['KDL_EXPORT_SPEED'] = os.path.join(out, 'speed.json')
    import fastexport as FX
    tool = find_tool(out, a.tool)
    os.environ['KDL_GRADEEXPORT'] = tool
    FX._NATIVE.clear()
    import slowmo as S
    d = os.path.join(out, 'media')
    os.makedirs(d, exist_ok=True)
    src, clap = make_media(d, FX.FFMPEG)
    check('native exporter knows out_fps', FX.tool_has(tool, 'out_fps'), tool)
    method_check(S, src, clap, d)

    g = {'version': 2, 'gamma': 'S-Log3', 'gamut': 'S-Gamut3.Cine', 'exposure': 0.0, 'saturation': 1.0}
    info = FX.probe(src)
    for mode in ('natural', 'natural-atempo', 'deep', 'none'):
        o = os.path.join(d, 'slow-%s.mov' % mode)
        r = S.export_slow(src, g, o, '24000/1001', sound=mode.split('-')[0], options={'record': False, 'size_book': False},
                          method=(mode.split('-') + ['auto'])[1])
        m = S.measure_sync(o)
        offs = [p['offset_ms'] for p in m['pairs']]
        row = {'retime': r.get('retime'), 'frames': m['frames'], 'fps': m['fps'], 'video_s': m['video_s'], 'audio_s': m['audio_s'],
               'end_gap_ms': m['end_gap_ms'], 'offsets_ms': offs, 'method': r['slow']['method'], 'checks': r['checks']['pass']}
        RESULTS['export/' + mode] = row
        check('slow %s: every source frame, plays at 24000/1001, one encode' % mode,
              m['frames'] == info['frames'] and abs(m['fps'] - 24000 / 1001.0) < 1e-6 and r.get('retime') == 'native' and r['checks']['pass'], row)
        if mode == 'none':
            check('slow none: no sound track', m['audio_s'] is None, row)
            continue
        check('slow %s: sound as long as the picture (within one frame)' % mode, m['end_gap_ms'] is not None and abs(m['end_gap_ms']) <= FRAME_MS, row)
        check('slow %s: in sync at the start, the end and throughout (every flash vs its click within 20 ms)' % mode,
              len(offs) >= 7 and abs(offs[0]) <= 20 and abs(offs[-1]) <= 20 and max(abs(x) for x in offs) <= 20, row)
        os.remove(o)

    # rate control: a bit-rate export of the slowed take, as played
    rate = {}
    for name, use in (('native', tool), ('by-hand re-timing', None)):
        o = {'audio': 'none', 'out_fps': '24000/1001', 'cache': False, 'record': False, 'size_book': False, 'bitrate': 4000000, 'size': (640, 360)}
        p = FX.plan_clip(src, g, options=o)
        if use is None:
            p.retime = 'copy'
        rr = FX.run(p, os.path.join(d, 'rate.mov'))
        rate[name] = round(rr['bytes'] * 8 / rr['out_duration_s'] / 1e6, 2)
        os.remove(os.path.join(d, 'rate.mov'))
    RESULTS['rate_mbps_as_played_asked_4'] = rate
    check('rate: the slowed file lands at the asked bit rate as played (within 20 %; the by-hand way well under it)',
          abs(rate['native'] - 4.0) < 0.8 and rate['by-hand re-timing'] < 0.6 * rate['native'], rate)

    # no sound at normal speed
    o = os.path.join(d, 'nosound.mov')
    r = FX.run(FX.plan_clip(src, g, options={'audio': 'none', 'record': False, 'size_book': False, 'cache': False}), o)
    pr = FX.probe(o)
    check('no sound at normal speed: no sound track, every frame', pr['audio'] is None and pr['frames'] == info['frames'] and r['checks']['pass'],
          {'audio': pr['audio'], 'frames': pr['frames']})
    os.remove(o)

    # the export from the chat (export.py): a job with the take slowed, deep sound; and a job with no sound
    cache = os.path.join(d, 'cache')
    os.makedirs(cache, exist_ok=True)
    json.dump([{'clip': 'T1', 'duration_s': info['frames'] / float(info['fps']), 'width': 1280, 'height': 720,
                'camera_settings_at_start': {'iso': 800}, 'source_path': src}], open(os.path.join(cache, 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {'T1': g}}, open(os.path.join(d, 'grades.json'), 'w'))
    for name, extra in (('slow-deep', {'slow': True, 'slow_sound': 'deep'}), ('no-sound', {'no_sound': True})):
        dest = os.path.join(d, 'job-' + name)
        j = dict({'title': 'Test film', 'dest': dest, 'preset': 'keeping', 'mode': 'clips', 'cache': cache, 'fps': '24000/1001',
                  'grades': os.path.join(d, 'grades.json'), 'items': [{'clip': 'T1', 'name': 'Swing', 'in_s': 1.0, 'out_s': 5.0}],
                  'id': name}, **extra)
        jp = os.path.join(d, 'job-%s.json' % name)
        json.dump(j, open(jp, 'w'))
        r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', jp], capture_output=True, text=True)
        made = [f for f in os.listdir(dest) if f.endswith('.mov')] if os.path.isdir(dest) else []
        st = json.load(open(os.path.join(dest, '.export', 'state.json'))) if os.path.exists(os.path.join(dest, '.export', 'state.json')) else {}
        row = {'rc': r.returncode, 'made': made, 'state': st.get('state'), 'err': r.stderr[-600:], 'line': str(st)[-600:]}
        if made:
            f = os.path.join(dest, made[0])
            m = S.measure_sync(f)
            row.update(frames=m['frames'], fps=m['fps'], video_s=m['video_s'], audio_s=m['audio_s'], end_gap_ms=m['end_gap_ms'],
                       offsets=[p['offset_ms'] for p in m['pairs']])
        RESULTS['job/' + name] = row
        want = int(round(4.0 * float(info['fps'])))
        if name == 'slow-deep':
            check('chat export, slowed: every frame of the piece at the film rate, sound to the frame, in sync',
                  r.returncode == 0 and row.get('frames') in (want, want + 1) and abs(row.get('fps', 0) - 24000 / 1001.0) < 1e-6
                  and row.get('end_gap_ms') is not None and abs(row['end_gap_ms']) <= FRAME_MS and row.get('offsets')
                  and max(abs(x) for x in row['offsets']) <= 20, row)
        else:
            check('chat export, no sound: no sound track, the camera rate', r.returncode == 0 and row.get('audio_s') is None
                  and abs(row.get('fps', 0) - 60000 / 1001.0) < 1e-6, row)

    film = os.path.join(out, 'film')
    check('the film starts with natural sound', S.sound_choice(film) == 'natural')
    S.remember_sound(film, 'deep')
    check('the film remembers its sound choice', S.sound_choice(film) == 'deep')
    of = S.offer('60000/1001', '24000/1001')
    check('offer for 59.94 in a 23.976 film (2.5 x), none for the same rate', of and abs(of['factor'] - 2.5) < 1e-9 and S.offer('24000/1001', '24000/1001') is None, of)
    for w in ('fps', 'frame rate', 'codec', 'file', '59.94', '23.976'):
        check('offer words: no "%s"' % w, w not in of['words'].lower())

    RESULTS['failed'] = FAILS
    with open(os.path.join(out, 'slowmo.json'), 'w') as f:
        json.dump(RESULTS, f, indent=1)
    shutil.rmtree(os.path.join(out, 'work'), ignore_errors=True)
    print('slowmo: %d checks, %d failed' % (len(RESULTS['checks']), len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
