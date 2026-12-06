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
8. the estimate is measured per ISO class (a denoised high-ISO shot costs more than a low-ISO one).
9. another export into the same place does not resume the first one's state.
10. a camera that records compressed sound (a phone's AAC): the whole clip keeps its own sound stream, checked.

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
    items = [{'clip': 'C01', 'name': 'Kiro at the window', 'in_s': 0.0, 'out_s': 3.0},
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
    first = os.path.join(dest, 'Kiro at the window.mov')
    check(s['state'] == 'stopped' and list(s['done']) == ['Kiro at the window.mov'] and os.path.exists(first),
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
    for name, it in (('Kiro at the window.mov', ('C01', 0.0, 3.0)), ('C02.mov', ('C02', 0.5, 2.0)), ('Wide.mov', ('C03', 0.0, 3.0))):
        out = os.path.join(dest, name)
        v = ex.verify(out, src[it[0]], it[1], it[2], untouched=True)
        check(v['ok'] and v['sound_identical'], '%s: frames, length, Rec.709, hvc1, the camera\'s sound bit for bit' % name, json.dumps(v))
        pr = ex._probe(out)
        vs = [x for x in pr['streams'] if x['codec_type'] == 'video'][0]
        au = [x for x in pr['streams'] if x['codec_type'] == 'audio'][0]
        check(vs['width'] == 3840 and vs['codec_tag_string'] == 'hvc1' and au['codec_name'].startswith('pcm_s16'),
              '%s: 4K HEVC hvc1 with PCM sound' % name, json.dumps(vs) + json.dumps(au))
        if name == 'Wide.mov':
            check(vs['height'] == 1608, 'the anamorphic shot is de-squeezed to 2.39:1', str(vs['height']))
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
    out = os.path.join(dest2, 'Kiro at the window.mp4')
    ok = r.returncode == 0 and os.path.exists(out)
    check(ok, 'for sending is made', r.stderr[-400:])
    if ok:
        pr = ex._probe(out)
        vs = [x for x in pr['streams'] if x['codec_type'] == 'video'][0]
        au = [x for x in pr['streams'] if x['codec_type'] == 'audio'][0]
        check(vs['width'] == 1920 and au['codec_name'] == 'aac' and os.path.getsize(out) < os.path.getsize(first),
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
        v = ex.verify(out, c['source_path'], 0.0, 1.5, untouched=False)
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

    # 8. per ISO class: a denoised high-ISO shot is measured on its own
    hd = os.path.join(d, 'iso')
    os.makedirs(os.path.join(hd, 'cache'), exist_ok=True)
    hc = [dict(clips[0], clip='LOW', camera_settings_at_start={'iso': 800}), dict(clips[1], clip='HIGH', camera_settings_at_start={'iso': 12800})]
    json.dump(hc, open(os.path.join(hd, 'cache', 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': {'LOW': {}, 'HIGH': {}}}, open(os.path.join(hd, 'grades.json'), 'w'))
    hj = os.path.join(hd, 'job.json')
    json.dump({'title': 'Iso', 'dest': os.path.join(hd, 'out'), 'preset': 'keeping', 'mode': 'clips', 'cache': os.path.join(hd, 'cache'),
               'grades': os.path.join(hd, 'grades.json'), 'items': [{'clip': 'LOW'}, {'clip': 'HIGH'}]}, open(hj, 'w'))
    ph = ex.plan(hj)
    t0 = time.time()
    subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', hj], capture_output=True, text=True)
    took = time.time() - t0
    check(ph['classes'] == 2 and abs(ph['seconds'] - took) / took < 0.5,
          'the estimate measures each ISO class (estimated %.1f s, took %.1f s)' % (ph['seconds'], took), json.dumps(ph))

    # 9. a new export into a place that holds another export's state starts afresh
    jp3 = os.path.join(d, 'job_again.json')
    j3 = json.load(open(jp))
    j3['id'] = 'second'
    j3['items'] = j3['items'][:1]
    json.dump(j3, open(jp3, 'w'))
    m0 = os.path.getmtime(first)
    subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'export.py'), 'run', jp3], capture_output=True, text=True)
    s3 = json.load(open(st_path))
    check(s3.get('job') == 'second' and os.path.getmtime(first) > m0 and list(s3['done']) == ['Kiro at the window.mov'],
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

    print('\n%d passed, %d failed' % (PASSES, len(FAILS)))
    sys.exit(1 if FAILS else 0)


if __name__ == '__main__':
    main()
