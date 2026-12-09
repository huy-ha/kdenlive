#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check of export from the chat (agentic/autoedit/export.py) on synthetic media, offline:

1. plan: what will be made, a measured size and time, the free disk, a line in film words.
2. run "for keeping": every shot a whole graded clip; frames, duration, Rec.709 tags, hvc1, and the sound identical
   to the camera's (decoded PCM compared), also for a shot trimmed inside the clip and an anamorphic one.
3. stop and resume: SIGTERM during shot 2 keeps shot 1 (not made again on resume), and the resume finishes the rest.
4. the check catches a wrong sound (a copy with the volume changed) and a missing hvc1 tag.
5. "for sending": smaller (half size), AAC, still checked.
6. frame rates: a clip keeps its own rate (25, 29.97, 50, 59.94, 119.88): rate, exact frame count, the sound bit for bit;
   the check catches a clip made at the wrong rate.
7. a cut ("mode": "cut", what export.plan writes for the open cut or a version): one file at the film's rate with
   the frames of its segments, checked; a whole clip (no out_s) is as long as the camera file.
8. the estimate is measured apart for a shot the artist chose to denoise.
9. another export into the same place does not resume the first one's state.
10. a camera that records compressed sound (a phone's AAC): the whole clip keeps its own sound stream, checked.
11. a whole clip keeps its own frame (a vertical phone clip, a 4:3 one): never cropped to 16:9; the check compares
    the shape with the source's and catches a cropped copy.
12. a failure is told in one film sentence with what to do (no file path, no ffmpeg text); the raw cause is kept apart
    (state "details", for the card's Details and the trace).
13. re-scoping while it runs (control.json, export.change): "just these", "these first", "stop after this one";
    finished shots are kept, the rest is made on Resume.
14. the app that started it dies (a forced kill): the export and everything it started stop within seconds, no
    orphan; its state says stopped "when the app closed", and it resumes.
15. presets ("for keeping" constant quality 82, the fast encoder mode, no added grain); the picture step is one
    function with a stable signature (make_picture); the measured speed is remembered per engine and used next time.

  exportclips.py --out DIR
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
AUTOEDIT = os.path.normpath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTOEDIT)
import export as ex  # noqa: E402

FAILS = []
PASSES = 0


def check(ok, what, detail=''):
    global PASSES
    if ok:
        PASSES += 1
        print('PASS', what)
    else:
        FAILS.append(what)
        print('FAIL', what, detail)


def make_media(d):
    os.makedirs(os.path.join(d, 'cache'), exist_ok=True)
    clips = []
    for k, (col, f, dur, w, h) in enumerate((('0x6b5a4a', 440, 3.0, 640, 360), ('0x4a5a6b', 550, 2.5, 640, 360), ('0x5a6b4a', 660, 3.0, 640, 480))):
        p = os.path.join(d, 'C%02d.mov' % (k + 1))
        subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=%dx%d:rate=24000/1001:d=%.3f' % (w, h, dur),
                        '-f', 'lavfi', '-i', 'sine=f=%d:d=%.3f:sample_rate=48000' % (f, dur), '-f', 'lavfi', '-i',
                        'anoisesrc=d=%.3f:a=0.05:r=48000' % dur, '-filter_complex', '[1][2]amerge=inputs=2[a]', '-map', '0:v', '-map', '[a]',
                        '-c:v', 'prores_ks', '-profile:v', '3', '-pix_fmt', 'yuv422p10le', '-c:a', 'pcm_s16be', '-shortest', p], check=True)
        clips.append({'clip': 'C%02d' % (k + 1), 'duration_s': dur, 'width': w, 'height': h,
                      'camera_settings_at_start': {'iso': 800}, 'source_path': p})
    json.dump(clips, open(os.path.join(d, 'cache', 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {c['clip']: {'exposure': 0.2} for c in clips}}, open(os.path.join(d, 'grades.json'), 'w'))
    return clips


def job(d, clips, preset, dest):
    items = [{'clip': 'C01', 'name': 'Lake at the window', 'in_s': 0.0, 'out_s': 3.0},
             {'clip': 'C02', 'name': 'C02', 'in_s': 0.5, 'out_s': 2.0},                       # trimmed inside the clip
             {'clip': 'C03', 'name': 'Wide', 'in_s': 0.0, 'out_s': 3.0}]                      # anamorphic
    j = {'title': 'Test film', 'dest': dest, 'preset': preset, 'mode': 'clips', 'cache': os.path.join(d, 'cache'),
         'grades': os.path.join(d, 'grades.json'), 'squeeze': {'C03': 1.6}, 'items': items}
    p = os.path.join(d, 'job_%s.json' % preset)
    json.dump(j, open(p, 'w'))
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    d = os.path.abspath(a.out)
    os.makedirs(d, exist_ok=True)
    os.environ['KDL_EXPORT_SPEED'] = os.path.join(d, 'exportspeed.json')     # fastexport's speed book: this check's own
    os.environ['KDL_EXPORT_WORK'] = os.path.join(d, 'fastwork')
    clips = make_media(d)
    src = {c['clip']: c['source_path'] for c in clips}

    check(ex.default_dest('My film', 'keeping').endswith('Movies/My film/For keeping'), 'the default place is Movies > film > For keeping')

    # 1. plan
    dest = os.path.join(d, 'keeping')
    jp = job(d, clips, 'keeping', dest)
    p = ex.plan(jp)
    check(p['count'] == 3 and p['bytes'] and p['seconds'] and p['fits'], 'plan: 3 shots with a measured size and time', json.dumps(p))
    check(p['line'].startswith('Will make 3 shots, about') and '.export' not in p['line'], 'plan says it in one line', p['line'])
    check(not [f for f in os.listdir(dest) if not f.startswith('.')], 'the sample leaves nothing behind')
    import shutil
    real_usage = shutil.disk_usage
    shutil.disk_usage = lambda _p: real_usage(_p)._replace(free=1000)
    p2 = ex.plan(jp, sample=True)
    shutil.disk_usage = real_usage
    check(not p2['fits'] and p2.get('warning', '').startswith('Not enough room'), 'a full disk is told in one line', json.dumps(p2))

    # 3. stop during shot 2, then resume
    st_path = os.path.join(dest, '.export', 'state.json')
    proc = subprocess.Popen([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', jp], stdout=subprocess.PIPE, text=True)
    t0 = time.time()
    while time.time() - t0 < 120:
        if os.path.exists(st_path):
            s = json.load(open(st_path))
            if s.get('n') == 2 and s.get('state') == 'running':
                break
        time.sleep(0.1)
    time.sleep(0.5)
    proc.send_signal(signal.SIGTERM)
    proc.wait(60)
    s = json.load(open(st_path))
    first = os.path.join(dest, 'Lake at the window.mov')
    check(s['state'] == 'stopped' and list(s['done']) == ['Lake at the window.mov'] and os.path.exists(first),
          'stop keeps the finished shot', json.dumps(s)[:400])
    check(s['line'].startswith('Stopped after 1 of 3'), 'stop is told plainly', s['line'])
    check(not [f for f in os.listdir(dest) if 'partial' in f] and not os.path.exists(os.path.join(dest, 'C02.mov')),
          'nothing half made is left', str(os.listdir(dest)))
    m1 = os.path.getmtime(first)
    r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', jp], capture_output=True, text=True)
    s = json.load(open(st_path))
    check(r.returncode == 0 and s['state'] == 'done' and s['line'] == 'All 3 made and checked.', 'resume finishes the rest', r.stderr[-400:] + json.dumps(s)[:400])
    check(os.path.getmtime(first) == m1, 'resume does not make the finished shot again')
    check(s.get('work_s', 0) > 0 and s.get('film_s', 0) > 0, 'measured speed is kept for the time left')

    # 2. what was made
    for name, it in (('Lake at the window.mov', ('C01', 0.0, 3.0)), ('C02.mov', ('C02', 0.5, 2.0)), ('Wide.mov', ('C03', 0.0, 3.0))):
        out = os.path.join(dest, name)
        v = ex.verify(out, src[it[0]], it[1], it[2], untouched=True, squeeze=1.6 if it[0] == 'C03' else 1.0)
        check(v['ok'] and v['sound_identical'], '%s: frames, length, Rec.709, hvc1, the camera\'s sound bit for bit' % name, json.dumps(v))
        pr = ex._probe(out)
        vs = [x for x in pr['streams'] if x['codec_type'] == 'video'][0]
        au = [x for x in pr['streams'] if x['codec_type'] == 'audio'][0]
        check(vs['width'] == (1024 if name == 'Wide.mov' else 640) and vs['codec_tag_string'] == 'hvc1' and au['codec_name'].startswith('pcm_s16'),
              '%s: its own size (not cropped or blown up to a 16:9 canvas), HEVC hvc1 with PCM sound' % name, json.dumps(vs) + json.dumps(au))
        if name == 'Wide.mov':
            check(vs['height'] == 480, 'the anamorphic 4:3 shot for keeping is de-squeezed whole, every line kept (640x480 at 1.6x -> 1024x480)', str(vs['height']))
            check(ex.clip_canvas(640, 480, 1.6) == (640, 300) and ex.clip_canvas(3840, 2160, 1.6, widen=True) == (6144, 2160),
                  'de-squeeze: for sending the height is divided (640x300), for keeping the width grows (3840x2160 -> 6144x2160)')
    check(ex.verify(os.path.join(dest, 'C02.mov'), src['C02'], 0.5, 2.0)['frames'] == 36, 'a trimmed shot has exactly its frames')

    # 4. the check catches mistakes
    bad = os.path.join(d, 'bad.mov')
    subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-i', first, '-c:v', 'copy', '-tag:v', 'hvc1', '-af', 'volume=0.9', '-c:a', 'pcm_s16le', bad], check=True)
    v = ex.verify(bad, src['C01'], 0.0, 3.0)
    check(not v['ok'] and 'sound' in v['line'] and v['line'].startswith('Something is wrong'), 'a changed sound is caught', v['line'])
    subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-i', first, '-c', 'copy', '-tag:v', 'hev1', bad], check=True)
    v = ex.verify(bad, src['C01'], 0.0, 3.0)
    check(not v['ok'] and 'QuickTime' in v['line'], 'a file QuickTime will not play is caught', v['line'])
    os.remove(bad)

    # 5. for sending
    dest2 = os.path.join(d, 'sending')
    jp2 = job(d, clips, 'sending', dest2)
    r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', jp2], capture_output=True, text=True)
    out = os.path.join(dest2, 'Lake at the window.mp4')
    ok = r.returncode == 0 and os.path.exists(out)
    check(ok, 'for sending is made', r.stderr[-400:])
    if ok:
        pr = ex._probe(out)
        vs = [x for x in pr['streams'] if x['codec_type'] == 'video'][0]
        au = [x for x in pr['streams'] if x['codec_type'] == 'audio'][0]
        check(vs['width'] == 320 and au['codec_name'] == 'aac' and os.path.getsize(out) < os.path.getsize(first),
              'for sending is smaller, AAC', json.dumps(vs))

    # 6. frame rates: the clip's own rate is kept (the FX3 shoots 25 / 29.97 / 50 / 59.94 / 119.88)
    rates = (('25', 25.0), ('30000/1001', 29.97), ('50', 50.0), ('60000/1001', 59.94), ('120000/1001', 119.88))
    rclips = []
    for k, (rate, words) in enumerate(rates):
        pth = os.path.join(d, 'R%d.mov' % k)
        subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=640x360:rate=%s:d=1.5' % rate, '-f', 'lavfi', '-i',
                        'sine=f=500:d=1.5:sample_rate=48000', '-c:v', 'prores_ks', '-profile:v', '0', '-c:a', 'pcm_s24le', '-shortest', pth], check=True)
        rclips.append({'clip': 'R%d' % k, 'duration_s': 1.5, 'width': 640, 'height': 360, 'camera_settings_at_start': {'iso': 800}, 'source_path': pth})
    rd = os.path.join(d, 'rates')
    os.makedirs(os.path.join(rd, 'cache'), exist_ok=True)
    json.dump(rclips, open(os.path.join(rd, 'cache', 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {c['clip']: {} for c in rclips}}, open(os.path.join(rd, 'grades.json'), 'w'))
    rj = os.path.join(rd, 'job.json')
    json.dump({'title': 'Rates', 'dest': os.path.join(rd, 'out'), 'preset': 'sending', 'mode': 'clips', 'cache': os.path.join(rd, 'cache'),
               'grades': os.path.join(rd, 'grades.json'), 'items': [{'clip': c['clip'], 'name': c['clip']} for c in rclips]}, open(rj, 'w'))
    r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', rj], capture_output=True, text=True)
    check(r.returncode == 0, 'clips at five frame rates are made', r.stderr[-400:])
    for c, (rate, words) in zip(rclips, rates):
        out = os.path.join(rd, 'out', c['clip'] + '.mp4')
        if not os.path.exists(out):
            check(False, '%s fps: made' % words)
            continue
        vs = [x for x in ex._probe(out)['streams'] if x['codec_type'] == 'video'][0]
        v = ex.verify(out, c['source_path'], 0.0, 1.5, untouched=False, half=True)
        from fractions import Fraction
        cam = int([x for x in ex._probe(c['source_path'])['streams'] if x['codec_type'] == 'video'][0]['nb_frames'])
        check(abs(float(Fraction(vs['avg_frame_rate'])) - float(Fraction(rate))) < 0.01 and v['ok'] and v['frames'] == int(vs['nb_frames']) == cam,
              '%s fps: the clip keeps its rate and every frame (%s frames)' % (words, vs.get('nb_frames')), json.dumps(v) + vs['avg_frame_rate'] + ' camera %d' % cam)
    # keeping at 50 fps: the sound is still the camera's, bit for bit (24-bit PCM)
    kj = os.path.join(rd, 'job_keep.json')
    json.dump({'title': 'Rates', 'dest': os.path.join(rd, 'keep'), 'preset': 'keeping', 'mode': 'clips', 'cache': os.path.join(rd, 'cache'),
               'grades': os.path.join(rd, 'grades.json'), 'items': [{'clip': 'R2', 'name': 'Fifty'}]}, open(kj, 'w'))
    subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', kj], capture_output=True, text=True)
    fifty = os.path.join(rd, 'keep', 'Fifty.mov')
    v = ex.verify(fifty, rclips[2]['source_path'], 0.0, 1.5) if os.path.exists(fifty) else {'ok': False}
    check(v['ok'] and v.get('sound_identical') and v.get('frames') == 75, '50 fps for keeping: 75 frames and the 24-bit sound bit for bit', json.dumps(v))
    # the check catches a clip made at the film's rate instead of the camera's
    wrong = os.path.join(d, 'wrong.mp4')
    subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-i', rclips[2]['source_path'], '-vf', 'fps=24000/1001', '-c:v', 'hevc_videotoolbox', '-tag:v', 'hvc1',
                    '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-c:a', 'aac', wrong], check=True)
    v = ex.verify(wrong, rclips[2]['source_path'], 0.0, 1.5, untouched=False)
    check(not v['ok'] and 'frames a second' in v['line'], 'a clip made at the wrong rate is caught', v['line'])
    os.remove(wrong)

    # 7. a cut: segments of two clips at the film's rate, whole clip lengths from the camera file
    edl = os.path.join(d, 'cut_edl.json')
    # grades per use in the cut (what export.plan writes: <clip>@<use>), not per clip
    json.dump({'version': 2, 'grades': {'C01@7': {'exposure': 0.3}, 'C02@9': {}}}, open(os.path.join(d, 'grades_cut.json'), 'w'))
    json.dump({'title': 'The picnic', 'segments': [{'clip': 'C01', 'in_s': 0.5, 'out_s': 2.0, 'grade': 'C01@7'},
                                                   {'clip': 'C02', 'in_s': 0.0, 'out_s': 1.25, 'grade': 'C02@9'}]}, open(edl, 'w'))
    cj = os.path.join(d, 'job_cut.json')
    json.dump({'title': 'The picnic', 'dest': os.path.join(d, 'cut'), 'preset': 'keeping', 'mode': 'cut', 'cache': os.path.join(d, 'cache'),
               'grades': os.path.join(d, 'grades_cut.json'), 'edl': edl, 'fps': '24000/1001', 'id': 'cut1'}, open(cj, 'w'))
    pc = ex.plan(cj)
    check(pc['count'] == 1 and pc['line'].startswith('Will make the cut, about') and pc['seconds'], 'plan of a cut', pc['line'])
    r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', cj], capture_output=True, text=True)
    st = json.load(open(os.path.join(d, 'cut', '.export', 'state.json')))
    cut = os.path.join(d, 'cut', 'The picnic.mov')
    want = round(1.5 * 24000 / 1001) + round(1.25 * 24000 / 1001)
    vc = ex.verify_cut(cut, want, Fraction(24000, 1001)) if os.path.exists(cut) else {'ok': False}
    check(r.returncode == 0 and st['state'] == 'done' and vc['ok'] and vc['frames'] == want and st['line'].startswith('Made and checked'),
          'a cut is made with exactly its frames, checked (%d frames)' % want, r.stderr[-300:] + json.dumps(st)[:300] + json.dumps(vc))
    wj = os.path.join(d, 'job_whole.json')
    json.dump({'title': 'Whole', 'dest': os.path.join(d, 'whole'), 'preset': 'sending', 'mode': 'clips', 'cache': os.path.join(d, 'cache'),
               'grades': os.path.join(d, 'grades.json'), 'items': [{'clip': 'C02'}]}, open(wj, 'w'))
    pw = ex.plan(wj, sample=False)
    check(abs(pw['seconds_of_film'] - 2.5) < 0.01 and pw['files'] == ['C02.mp4'], 'a whole clip is as long as the camera file', json.dumps(pw))

    # 8. per noise clean-up: a shot the artist chose to denoise is measured on its own (denoise is a choice, not by ISO)
    hd = os.path.join(d, 'iso')
    os.makedirs(os.path.join(hd, 'cache'), exist_ok=True)
    hc = [dict(clips[0], clip='LOW', camera_settings_at_start={'iso': 800}), dict(clips[1], clip='HIGH', camera_settings_at_start={'iso': 12800})]
    json.dump(hc, open(os.path.join(hd, 'cache', 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {'LOW': {}, 'HIGH': {}}}, open(os.path.join(hd, 'grades.json'), 'w'))
    hj = os.path.join(hd, 'job.json')
    json.dump({'title': 'Iso', 'dest': os.path.join(hd, 'out'), 'preset': 'keeping', 'mode': 'clips', 'cache': os.path.join(hd, 'cache'),
               'grades': os.path.join(hd, 'grades.json'), 'items': [{'clip': 'LOW'}, {'clip': 'HIGH'}], 'denoise': {'HIGH': 'medium'}}, open(hj, 'w'))
    ph = ex.plan(hj)
    t0 = time.time()
    subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', hj], capture_output=True, text=True)
    took = time.time() - t0
    check((ph['classes'] == 2 or (ph['classes'] >= 1 and 'speed book' in ph['measured'])) and abs(ph['seconds'] - took) / took < 0.5,
          'the estimate measures the denoised shot apart (estimated %.1f s, took %.1f s)' % (ph['seconds'], took), json.dumps(ph))

    # 9. a new export into a place that holds another export's state starts afresh
    jp3 = os.path.join(d, 'job_again.json')
    j3 = json.load(open(jp))
    j3['id'] = 'second'
    j3['items'] = j3['items'][:1]
    json.dump(j3, open(jp3, 'w'))
    m0 = os.path.getmtime(first)
    subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', jp3], capture_output=True, text=True)
    s3 = json.load(open(st_path))
    check(s3.get('job') == 'second' and os.path.getmtime(first) > m0 and list(s3['done']) == ['Lake at the window.mov'],
          'another export in the same place does not reuse the first one\'s state', json.dumps(s3)[:300])

    # 10. compressed camera sound, whole clip: copied untouched
    ad = os.path.join(d, 'aac')
    os.makedirs(os.path.join(ad, 'cache'), exist_ok=True)
    ap_ = os.path.join(ad, 'P.mov')
    subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=640x360:rate=30000/1001:d=2', '-f', 'lavfi', '-i',
                    'sine=f=440:d=2:sample_rate=48000', '-c:v', 'libx264', '-c:a', 'aac', '-shortest', ap_], check=True)
    json.dump([{'clip': 'P', 'duration_s': 2.0, 'width': 640, 'height': 360, 'camera_settings_at_start': {}, 'source_path': ap_}],
              open(os.path.join(ad, 'cache', 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {'P': {}}}, open(os.path.join(ad, 'g.json'), 'w'))
    aj = os.path.join(ad, 'job.json')
    json.dump({'title': 'Phone', 'dest': os.path.join(ad, 'out'), 'preset': 'keeping', 'mode': 'clips', 'cache': os.path.join(ad, 'cache'),
               'grades': os.path.join(ad, 'g.json'), 'items': [{'clip': 'P'}]}, open(aj, 'w'))
    subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', aj], capture_output=True, text=True)
    po = os.path.join(ad, 'out', 'P.mov')
    v = ex.verify(po, ap_, 0.0, 2.0) if os.path.exists(po) else {'ok': False}
    au = [x for x in ex._probe(po)['streams'] if x['codec_type'] == 'audio'][0] if os.path.exists(po) else {}
    check(v['ok'] and v.get('sound_identical') and au.get('codec_name') == 'aac', 'a phone\'s compressed sound is kept as it was recorded', json.dumps(v))

    # 11. a silent take (no sound in the camera file) is made, without sound
    sp_ = os.path.join(ad, 'S.mov')
    subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=640x360:rate=24000/1001:d=1.5', '-c:v', 'prores_ks', sp_], check=True)
    json.dump([{'clip': 'S', 'duration_s': 1.5, 'width': 640, 'height': 360, 'camera_settings_at_start': {}, 'source_path': sp_}],
              open(os.path.join(ad, 'cache', 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {'S': {}}}, open(os.path.join(ad, 'g.json'), 'w'))
    json.dump({'title': 'Silent', 'dest': os.path.join(ad, 'out2'), 'preset': 'keeping', 'mode': 'clips', 'cache': os.path.join(ad, 'cache'),
               'grades': os.path.join(ad, 'g.json'), 'items': [{'clip': 'S'}]}, open(aj, 'w'))
    r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', aj], capture_output=True, text=True)
    so = os.path.join(ad, 'out2', 'S.mov')
    v = ex.verify(so, sp_, 0.0, 1.5) if os.path.exists(so) else {'ok': False}
    check(r.returncode == 0 and v['ok'], 'a silent take is made and checked', r.stderr[-300:] + json.dumps(v))

    # 11. a whole clip keeps its own frame shape and size
    vd = os.path.join(d, 'shape')
    os.makedirs(os.path.join(vd, 'cache'), exist_ok=True)
    vclips = []
    for name, (w, h) in (('PHONE', (360, 640)), ('FOURBYTHREE', (480, 360))):
        pth = os.path.join(vd, name + '.mov')
        subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=%dx%d:rate=30000/1001:d=1.0' % (w, h), '-f', 'lavfi', '-i',
                        'sine=f=300:d=1.0:sample_rate=48000', '-c:v', 'prores_ks', '-profile:v', '0', '-c:a', 'pcm_s16le', '-shortest', pth], check=True)
        vclips.append({'clip': name, 'duration_s': 1.0, 'width': w, 'height': h, 'camera_settings_at_start': {'iso': 800}, 'source_path': pth})
    json.dump(vclips, open(os.path.join(vd, 'cache', 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {c['clip']: {'exposure': 0.1} for c in vclips}}, open(os.path.join(vd, 'grades.json'), 'w'))
    vj = os.path.join(vd, 'job.json')
    json.dump({'title': 'Shapes', 'dest': os.path.join(vd, 'out'), 'preset': 'keeping', 'mode': 'clips', 'cache': os.path.join(vd, 'cache'),
               'grades': os.path.join(vd, 'grades.json'), 'items': [{'clip': c['clip'], 'name': c['clip']} for c in vclips]}, open(vj, 'w'))
    r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', vj], capture_output=True, text=True)
    for c in vclips:
        out = os.path.join(vd, 'out', c['clip'] + '.mov')
        vs = [x for x in ex._probe(out)['streams'] if x['codec_type'] == 'video'][0] if os.path.exists(out) else {}
        v = ex.verify(out, c['source_path'], 0.0, 1.0) if os.path.exists(out) else {'ok': False}
        check(r.returncode == 0 and (vs.get('width'), vs.get('height')) == (c['width'], c['height']) and v['ok'],
              '%s: a %dx%d clip is made %dx%d (its own frame), checked' % (c['clip'], c['width'], c['height'], c['width'], c['height']),
              r.stderr[-300:] + json.dumps(vs) + json.dumps(v))
    cropped = os.path.join(d, 'cropped.mov')
    subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-i', os.path.join(vd, 'out', 'PHONE.mov'), '-vf', 'crop=360:202,scale=640:360',
                    '-c:v', 'hevc_videotoolbox', '-tag:v', 'hvc1', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709',
                    '-c:a', 'copy', cropped], check=True)
    v = ex.verify(cropped, vclips[0]['source_path'], 0.0, 1.0)
    check(not v['ok'] and 'frame is 640x360' in v['line'], 'a vertical clip cropped to 16:9 is caught by the check', v['line'])
    os.remove(cropped)
    # a phone filming upright: the frame stored 640x360 with a 90-degree turn tag (how phones write it)
    rd = os.path.join(d, 'rot')
    os.makedirs(os.path.join(rd, 'cache'), exist_ok=True)
    flat = os.path.join(rd, 'flat.mov')
    rp = os.path.join(rd, 'UPRIGHT.mov')
    subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=640x360:rate=30000/1001:d=1.0', '-f', 'lavfi', '-i',
                    'sine=f=300:d=1.0:sample_rate=48000', '-c:v', 'prores_ks', '-profile:v', '0', '-c:a', 'pcm_s16le', '-shortest', flat], check=True)
    subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-display_rotation', '90', '-i', flat, '-c', 'copy', rp], check=True)
    rot_ok = ex.rotation(rp) in (90, 270)
    json.dump([{'clip': 'UPRIGHT', 'duration_s': 1.0, 'width': 640, 'height': 360, 'camera_settings_at_start': {'iso': 800}, 'source_path': rp}],
              open(os.path.join(rd, 'cache', 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {'UPRIGHT': {'exposure': 0.1}}}, open(os.path.join(rd, 'grades.json'), 'w'))
    rj = os.path.join(rd, 'job.json')
    json.dump({'title': 'Upright', 'dest': os.path.join(rd, 'out'), 'preset': 'keeping', 'mode': 'clips', 'cache': os.path.join(rd, 'cache'),
               'grades': os.path.join(rd, 'grades.json'), 'items': [{'clip': 'UPRIGHT', 'name': 'UPRIGHT'}]}, open(rj, 'w'))
    r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', rj], capture_output=True, text=True)
    ro = os.path.join(rd, 'out', 'UPRIGHT.mov')
    vs = [x for x in ex._probe(ro)['streams'] if x['codec_type'] == 'video'][0] if os.path.exists(ro) else {}
    shown = ex.shown_size(ro, vs.get('width') or 0, vs.get('height') or 0) if vs else (0, 0)
    v = ex.verify(ro, rp, 0.0, 1.0) if os.path.exists(ro) else {'ok': False}
    check(rot_ok and r.returncode == 0 and shown == (360, 640) and v['ok'],
          'a phone clip filmed upright (stored 640x360, turned 90) is made upright 360x640, checked', r.stderr[-300:] + json.dumps(vs) + json.dumps(v))
    # the cropped landscape copy of it (what the old export made) is caught
    bad = os.path.join(rd, 'bad.mov')
    subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-i', flat, '-c:v', 'hevc_videotoolbox', '-tag:v', 'hvc1', '-color_primaries', 'bt709',
                    '-color_trc', 'bt709', '-colorspace', 'bt709', '-c:a', 'copy', bad], check=True)
    v = ex.verify(bad, rp, 0.0, 1.0)
    check(not v['ok'] and 'frame is 640x360' in v['line'], 'an upright phone clip made as a 640x360 landscape frame is caught', v['line'])
    shutil.rmtree(rd, ignore_errors=True)

    # 12. a failure in film words; the raw cause apart
    fd = os.path.join(d, 'fail')
    os.makedirs(os.path.join(fd, 'cache'), exist_ok=True)
    gone = dict(vclips[1], clip='GONE', source_path=os.path.join(fd, 'moved away', 'GONE.mov'))
    json.dump([vclips[1], gone], open(os.path.join(fd, 'cache', 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {}}, open(os.path.join(fd, 'grades.json'), 'w'))
    for label, items, look, want in (('a camera file that moved', [{'clip': 'GONE', 'name': 'By the lake'}], None, 'Put the footage back'),
                                     ('a picture that fails', [{'clip': 'FOURBYTHREE', 'name': 'By the lake'}], 'no-such-look-anywhere', 'Press Resume')):
        fj = os.path.join(fd, 'job.json')
        shutil.rmtree(os.path.join(fd, 'out'), ignore_errors=True)
        json.dump({'title': 'Fail', 'dest': os.path.join(fd, 'out'), 'preset': 'keeping', 'mode': 'clips', 'cache': os.path.join(fd, 'cache'),
                   'grades': os.path.join(fd, 'grades.json'), 'look': look, 'items': [dict(it, in_s=0.0, out_s=1.0) for it in items]}, open(fj, 'w'))
        r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', fj], capture_output=True, text=True)
        sf = json.load(open(os.path.join(fd, 'out', '.export', 'state.json')))
        line = sf.get('line', '')
        check(r.returncode == 1 and sf['state'] == 'failed' and want in line and '“By the lake”' in line and '/' not in line
              and 'ffmpeg' not in line.lower() and 'error' not in line.lower() and len(line) < 160,
              '%s: one film sentence with what to do' % label, line)
        check(bool(sf.get('details')) and sf.get('reason') in ('source', 'picture'), '%s: the raw cause is kept apart (Details, trace)' % label,
              json.dumps(sf)[:300])

    # 13. re-scoping: only some, some first, stop after this one
    cd_ = os.path.join(d, 'scope')
    cj = json.load(open(jp))
    cj.update(id='scope', dest=os.path.join(cd_, 'out'))
    os.makedirs(os.path.join(cd_, 'out', '.export'), exist_ok=True)
    sj = os.path.join(cd_, 'job.json')
    json.dump(cj, open(sj, 'w'))
    ctl = os.path.join(cd_, 'out', '.export', 'control.json')
    json.dump({'job': 'scope', 'stop_after': True}, open(ctl, 'w'))
    r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', sj], capture_output=True, text=True)
    s1 = json.load(open(os.path.join(cd_, 'out', '.export', 'state.json')))
    check(s1['state'] == 'stopped' and len(s1['done']) == 1 and 'as asked' in s1['line'] and not json.load(open(ctl)).get('stop_after'),
          '"stop after this one": one shot made, stopped as asked, the wish used up', json.dumps(s1)[:300])
    json.dump({'job': 'scope', 'only': ['C01', 'C03'], 'first': ['C03']}, open(ctl, 'w'))
    r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', sj], capture_output=True, text=True)
    s2 = json.load(open(os.path.join(cd_, 'out', '.export', 'state.json')))
    made = sorted(s2['done'])
    check(s2['state'] == 'done' and made == ['Lake at the window.mov', 'Wide.mov'] and 'C02.mov' in s2.get('left_out', [])
          and 'left out as asked' in s2['line'], '"just these": the others are left out, the finished one kept', json.dumps(s2)[:400])
    json.dump({'job': 'scope', 'first': ['C03']}, open(ctl, 'w'))
    shutil.rmtree(os.path.join(cd_, 'out'), ignore_errors=True)
    os.makedirs(os.path.join(cd_, 'out', '.export'))
    json.dump({'job': 'scope', 'first': ['C03']}, open(ctl, 'w'))
    subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', sj], capture_output=True, text=True)
    o = os.path.join(cd_, 'out')
    mt = {f: os.path.getmtime(os.path.join(o, f)) for f in os.listdir(o) if not f.startswith('.')}
    check(len(mt) == 3 and min(mt, key=mt.get) == 'Wide.mov', '"do these first": the asked shot is made first', json.dumps(mt))

    # 14. the app dies: no orphan, stopped, resumable
    od = os.path.join(d, 'orphan')
    os.makedirs(os.path.join(od, 'cache'), exist_ok=True)
    big = os.path.join(od, 'LONG.mov')
    subprocess.run([ex.FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=1920x1080:rate=24000/1001:d=12', '-f', 'lavfi', '-i',
                    'sine=f=300:d=12:sample_rate=48000', '-c:v', 'prores_ks', '-profile:v', '0', '-c:a', 'pcm_s16le', '-shortest', big], check=True)
    oc = [{'clip': 'L%d' % k, 'duration_s': 12.0, 'width': 1920, 'height': 1080, 'camera_settings_at_start': {'iso': 800}, 'source_path': big}
          for k in range(3)]
    json.dump(oc, open(os.path.join(od, 'cache', 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {c['clip']: {} for c in oc}}, open(os.path.join(od, 'grades.json'), 'w'))
    oj = os.path.join(od, 'job.json')
    json.dump({'id': 'orphan', 'title': 'Orphan', 'dest': os.path.join(od, 'out'), 'preset': 'keeping', 'mode': 'clips', 'cache': os.path.join(od, 'cache'),
               'grades': os.path.join(od, 'grades.json'), 'items': [{'clip': c['clip']} for c in oc]}, open(oj, 'w'))
    # a stand-in for the app: starts the export as the app does, then is killed with SIGKILL (no chance to clean up)
    app = subprocess.Popen([sys.executable, '-c', 'import subprocess,sys,time; subprocess.Popen([sys.executable, "-u", %r, "run", %r]); time.sleep(600)'
                            % (os.path.join(AUTOEDIT, 'export.py'), oj)])
    osp = os.path.join(od, 'out', '.export', 'state.json')

    def pids():
        # what the export started names this check's folder, or the export scratch (KDL_EXPORT_WORK: the regression
        # runner puts it in the check's own roots, outside od), or the pre-render cache (KDL_PRERENDER: a whole clip on the
        # native exporter is made as cached segments, whose configs live there; without it the check saw only export.py)
        out = set()
        for pat in [od] + [os.environ[k] for k in ('KDL_EXPORT_WORK', 'KDL_PRERENDER') if os.environ.get(k)]:
            r = subprocess.run(['pgrep', '-f', pat], capture_output=True, text=True)
            out |= {int(x) for x in r.stdout.split() if int(x) != app.pid}
        return sorted(out)
    t0 = time.time()
    running = []
    # the snapshot is the one that satisfied the wait: the export's children are short-lived (one segment run, one join
    # after another), and a second pgrep a moment later could find only export.py between two of them
    while time.time() - t0 < 60:
        running = pids()
        if os.path.exists(osp) and len(running) >= 2:
            break
        time.sleep(0.3)
    os.kill(app.pid, signal.SIGKILL)
    app.wait()
    t0 = time.time()
    while time.time() - t0 < 15 and pids():
        time.sleep(0.3)
    left = pids()
    check(len(running) >= 2 and not left, 'a forced kill of the app: the export and what it started (render, ffmpeg) are gone within %.0f s'
          % (time.time() - t0), 'before %s after %s' % (running, left))
    so = json.load(open(osp)) if os.path.exists(osp) else {}
    check(so.get('state') == 'stopped' and 'when the app closed' in so.get('line', ''), 'its state says stopped when the app closed', json.dumps(so)[:300])
    check(not [f for f in os.listdir(os.path.join(od, 'out')) if 'partial' in f], 'nothing half made is left after the kill')
    for pid in left:
        os.kill(pid, signal.SIGKILL)
    shutil.rmtree(od, ignore_errors=True)

    # 15. presets, the engine function, speed remembered per engine
    import inspect
    check(ex.PRESETS['keeping']['quality'] == 82 and ex.PRESETS['keeping']['fast'] and '--grain' not in ex._preset_args('keeping'),
          '"for keeping": constant quality 82, the fast mode, no added grain', json.dumps(ex.PRESETS['keeping']))
    check(list(inspect.signature(ex.make_picture).parameters) == ['source', 'grade', 'out', 'options', 'progress', 'cancel'],
          'the picture step is one function: make_picture(source, grade, out, options, progress, cancel)')
    sp_path = ex._speeds_path(json.load(open(hj)) | {'dest': os.path.join(hd, 'out')})
    speeds = json.load(open(sp_path)) if os.path.exists(sp_path) else {}
    book = json.load(open(os.environ['KDL_EXPORT_SPEED'])) if os.path.exists(os.environ['KDL_EXPORT_SPEED']) else {}
    check(any(k.startswith(ex.ENGINE + '|keeping|') for k in speeds) and len(book.get('samples', [])) > 0,
          'the measured speed is remembered per engine (and in fastexport\'s speed book)', json.dumps(speeds)[:300])
    t0 = time.time()
    ph2 = ex.plan(hj)
    check(ph2['measured'] in ('remembered', 'speed book', 'remembered + speed book') and ph2['seconds'] and time.time() - t0 < 2.0,
          'the next plan reads the remembered speed (no sample, %.1f s)' % (time.time() - t0), json.dumps(ph2)[:300])

    fast_path(d)

    print('\n%d passed, %d failed' % (PASSES, len(FAILS)))
    sys.exit(1 if FAILS else 0)


def _frame_rgb(path, t, w=64, h=36):
    """One frame of a file at time t, small, as floats 0..1 (H, W, 3)."""
    import numpy as np
    r = subprocess.run([ex.FFMPEG, '-v', 'error', '-ss', '%.3f' % t, '-i', path, '-frames:v', '1', '-vf', 'scale=%d:%d' % (w, h),
                        '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-'], capture_output=True)
    return np.frombuffer(r.stdout, dtype='<u2').reshape(h, w, 3).astype(float) / 65535.0


def fast_path(d):
    """16. the fast exporter really makes the shots (the engine is in the state, per shot) and, through it: a look with
    the photo recipe's local Highlights, a clip without sound, a drifting white balance kept steady, an anamorphic clip."""
    import shutil
    import numpy as np
    sys.path.insert(0, AUTOEDIT)
    import fastexport as fx
    fd = os.path.join(d, 'fast')
    os.makedirs(os.path.join(fd, 'cache'), exist_ok=True)

    def make(name, w, h, dur, sound=True, extra=''):
        p = os.path.join(fd, name)
        cmd = [fx.FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
               'testsrc2=s=%dx%d:r=24000/1001:d=%.3f,format=yuv422p10le,gblur=sigma=1.2%s' % (w, h, dur, extra)]
        if sound:
            cmd += ['-f', 'lavfi', '-i', 'sine=f=440:r=48000:d=%.3f' % dur]
        cmd += ['-c:v', 'hevc_videotoolbox', '-profile:v', 'main42210', '-pix_fmt', 'p210le', '-q:v', '60', '-g', '24', '-color_range', 'pc',
                '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-tag:v', 'hvc1']
        cmd += (['-c:a', 'pcm_s16le', '-shortest'] if sound else []) + [p]
        subprocess.run(cmd, check=True)
        return p
    # FX3-like sources (10-bit 4:2:2 HEVC, full range): what the Metal path is exact for
    srcs = {'F1': make('F1.mov', 1920, 1080, 2.0), 'F2': make('F2.mov', 1920, 1080, 2.0, sound=False),
            'F3': make('F3.mov', 1920, 1080, 2.0, extra=',drawbox=x=600:y=300:w=700:h=500:color=white:t=fill'),
            'F4': make('F4.mov', 1440, 1080, 2.0)}
    clips = [{'clip': k, 'duration_s': 2.0, 'width': 1440 if k == 'F4' else 1920, 'height': 1080, 'camera_settings_at_start': {'iso': 800},
              'source_path': v} for k, v in srcs.items()]
    json.dump(clips, open(os.path.join(fd, 'cache', 'clips.json'), 'w'))
    track = {'on': True, 't': [0.0, 2.0], 'r': [0.0, 0.6], 'b': [0.0, -0.6]}          # the white balance drifts over the shot
    grades = {'F1': {'exposure': 0.2}, 'F2': {'exposure': 0.2}, 'F3': {}, 'F4': {'exposure': 0.2},
              'F1steady': {'exposure': 0.2, 'wb_track': track}}
    json.dump({'version': 2, 'grades': grades}, open(os.path.join(fd, 'grades.json'), 'w'))
    look = os.path.join(fd, 'photo-recipe.json')
    json.dump({'name': 'photo', 'type': 'recipe', 'version': 1, 'description': 'synthetic photo recipe',
               'recipe': {'highlights': -100.0, 'shadows': 16.0, 'blacks': -13.0, 'saturation': -10.0},
               'spatial': {'local_highlights': {'amount': -1.0, 'radius': 0.0208, 'eps': 0.003}}}, open(look, 'w'))

    def run_job(name, items, look_file=None, squeeze=None):
        dest = os.path.join(fd, name)
        j = {'title': name, 'dest': dest, 'preset': 'keeping', 'mode': 'clips', 'cache': os.path.join(fd, 'cache'),
             'grades': os.path.join(fd, 'grades.json'), 'items': items, 'squeeze': squeeze or {}}
        if look_file:
            j['look'] = look_file
        jp = os.path.join(fd, 'job_%s.json' % name)
        json.dump(j, open(jp, 'w'))
        r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', jp], capture_output=True, text=True)
        st = json.load(open(os.path.join(dest, '.export', 'state.json'))) if os.path.exists(os.path.join(dest, '.export', 'state.json')) else {}
        return r, st, dest

    have_metal = fx.native_tool() is not None
    r, st, dest = run_job('plain', [{'clip': 'F1', 'name': 'F1', 'in_s': 0.0, 'out_s': 2.0}, {'clip': 'F2', 'name': 'F2', 'in_s': 0.0, 'out_s': 2.0},
                                    {'clip': 'F4', 'name': 'F4 wide', 'in_s': 0.0, 'out_s': 2.0}], squeeze={'F4': 1.33})
    eng = {k: v.get('engine') for k, v in st.get('done', {}).items()}
    check(r.returncode == 0 and st.get('state') == 'done' and st.get('engine') == 'fast' and set(eng.values()) <= {'metal', 'ffmpeg'} and len(eng) == 3,
          'fast path: every shot made by fastexport, its engine in the state (%s)' % eng, r.stderr[-400:] + json.dumps(st)[:400])
    check(not have_metal or eng.get('F1.mov') == 'metal', 'fast path: an FX3-like shot with a plain grade runs on the GPU (metal)', eng)
    v = ex.verify(os.path.join(dest, 'F2.mov'), srcs['F2'], 0.0, 2.0)
    pr = ex._probe(os.path.join(dest, 'F2.mov'))
    check(v['ok'] and not [x for x in pr.get('streams', []) if x['codec_type'] == 'audio'], 'fast path: a clip without sound is made and checked, still without sound', v['line'])
    vw = ex.verify(os.path.join(dest, 'F4 wide.mov'), srcs['F4'], 0.0, 2.0, squeeze=1.33)
    check(vw['ok'] and eng.get('F4 wide.mov') in ('metal', 'ffmpeg'), 'fast path: an anamorphic clip is de-squeezed whole and checked (%s)' % eng.get('F4 wide.mov'), vw['line'])
    v1 = ex.verify(os.path.join(dest, 'F1.mov'), srcs['F1'], 0.0, 2.0)
    check(v1['ok'] and v1['sound_identical'], 'fast path: the camera sound is kept bit for bit', v1['line'])
    plain1 = os.path.join(dest, 'F1.mov')

    # the steady white balance through the fast path: the drift is taken out at the end of the shot, not at its start
    r, st2, dest2 = run_job('steady', [{'clip': 'F1', 'grade': 'F1steady', 'name': 'F1', 'in_s': 0.0, 'out_s': 2.0}])
    e2 = (st2.get('done') or {}).get('F1.mov', {}).get('engine')
    sfile = os.path.join(dest2, 'F1.mov')
    ok = r.returncode == 0 and os.path.exists(sfile)
    if ok:
        a0, b0 = _frame_rgb(plain1, 0.05), _frame_rgb(sfile, 0.05)
        a1, b1 = _frame_rgb(plain1, 1.9), _frame_rgb(sfile, 1.9)
        start = float(np.abs(a0 - b0).mean())
        rb_end = float(((b1[..., 0] - b1[..., 2]) - (a1[..., 0] - a1[..., 2])).mean())
    os.environ['KDL_EXPORT_ENGINE'] = 'ffmpeg'
    r_old, st_old, dest_old = run_job('steady-old', [{'clip': 'F1', 'grade': 'F1steady', 'name': 'F1', 'in_s': 0.0, 'out_s': 2.0}])
    os.environ.pop('KDL_EXPORT_ENGINE')
    same = float(np.abs(_frame_rgb(sfile, 1.9, 192, 108) - _frame_rgb(os.path.join(dest_old, 'F1.mov'), 1.9, 192, 108)).mean()) * 1023 \
        if ok and r_old.returncode == 0 else 99.0
    check(ok and e2 in ('metal', 'ffmpeg') and start < 0.002 and rb_end > 0.005 and same < 2.0,
          'fast path: a drifting white balance is held steady (%s; start diff %.4f, end red-blue shift %.3f, vs render.py %.2f codes)'
          % (e2, start if ok else -1, rb_end if ok else -1, same), r.stderr[-400:] + json.dumps(st2)[:300])

    # a photo-recipe look with its local Highlights: made through the fast path, the bright box brought down
    r, st3, dest3 = run_job('recipe', [{'clip': 'F3', 'name': 'F3', 'in_s': 0.0, 'out_s': 2.0}], look_file=look)
    e3 = (st3.get('done') or {}).get('F3.mov', {}).get('engine')
    v3 = ex.verify(os.path.join(dest3, 'F3.mov'), srcs['F3'], 0.0, 2.0) if r.returncode == 0 else {'ok': False, 'line': r.stderr[-300:]}
    p_hl = fx.plan_clip(srcs['F3'], grades['F3'], look=look, options={'record': False})
    check(v3['ok'] and e3 in ('metal', 'ffmpeg') and 'guided=' in p_hl.chain,
          'fast path: a look with the recipe\'s local Highlights is made through it (%s), its pre-LUT stage in the chain' % e3, v3['line'])
    check(not have_metal or e3 == 'metal', 'fast path: the local Highlights run on the GPU for an FX3-like clip', e3)
    os.environ['KDL_EXPORT_ENGINE'] = 'ffmpeg'
    r, st4, dest4 = run_job('recipe-old', [{'clip': 'F3', 'name': 'F3', 'in_s': 0.0, 'out_s': 2.0}], look_file=look)
    os.environ.pop('KDL_EXPORT_ENGINE')
    if r.returncode == 0:
        f_new, f_old = _frame_rgb(os.path.join(dest3, 'F3.mov'), 1.0, 192, 108), _frame_rgb(os.path.join(dest4, 'F3.mov'), 1.0, 192, 108)
        diff = float(np.abs(f_new - f_old).mean()) * 1023
    check(r.returncode == 0 and (st4.get('done') or {}).get('F3.mov', {}).get('engine') == 'render' and diff < 4.0,
          'fast path: the recipe look matches render.py\'s chain (mean %.2f ten-bit codes)' % (diff if r.returncode == 0 else -1), r.stderr[-300:])

    # progress: the state file reported a fraction within the shot and the engine while it ran (checked on the trace of
    # the run's stdout lines)
    jp = os.path.join(fd, 'job_plain.json')
    shutil.rmtree(os.path.join(fd, 'plain'), ignore_errors=True)
    out = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', jp], capture_output=True, text=True).stdout
    lines = [json.loads(x) for x in out.splitlines() if x.startswith('{')]
    fr = [x for x in lines if x.get('state') == 'running' and x.get('fraction') and 0 < x['fraction'] <= 1 and x.get('engine_now') in ('metal', 'ffmpeg')]
    check(len(fr) >= 1, 'fast path: progress within a shot and its engine reach the app (%d lines)' % len(fr), out[-400:])
    shutil.rmtree(fd, ignore_errors=True)


if __name__ == '__main__':
    main()
