#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check: deliverables (src/agent/README.md "deliver"; agentic/autoedit/deliver.py, export.py's deliverable, fastexport's
direct smaller size; src/agent/tools_deliver.cpp).

Synthetic only (made on the fly, deleted after): a 30 s and a 12 s 4K 10-bit 4:2:2 shot with fine texture and a
skin-coloured block, camera sound, capture times; preview pictures as the footage arrival makes them; a reference
picture made from one of the shots with a known warm, contrasty change. Then, offline:
  sizes     the ladder: rows measured cold (pieces), every kept step at least 15 % smaller than the one above (the same
            size class is left out), times measured with the state of the Mac; the same again is warm and under 3 s
  deliver   a 1080p deliverable at a lower step with 96k sound made in one pass (the picture at its size, no full-size
            picture file, the sound in the same job), checked; "keeping" at 4K; their actual sizes and times against the
            cold estimates (the error is printed); after the export the size book knows the exact size; "same as last
            time" finds the deliverable in the export's own record
  compare   two rows at actual pixels: same moment and region, the region free of skin-coloured pixels, a smaller size
            also enlarged as on a full-size screen
  listen    the same passage at each sound level, smaller as the level drops
  presets   the export card's three choices: sizes measured; the second time under 3 s
  match     a look fitted to the reference picture: closer than the current grade, validated, three pictures of the
            same height; no person analysis (the code is checked for face / person words)
  prerender the background job: waits while paused (the app's pause file), on a disk floor it would cross, stops on
            request; then fills the store and a later export says it used it; the export time with and without
  near      a recording made during a shot is offered for that shot; one from another day for none
With --socket (an app started with KDL_EXPORT_ROOT=DIR/movies KDL_TRASH_DIR=DIR/trash KDL_PRERENDER=DIR/pre): the
tools: deliver.sizes posts the size card (rows, then ready), deliver.compare, deliver.listen, deliver.choose refused for
an agent and taken from the artist, looks.match_photo offered and looks.use_matched refused for an agent,
prerender.start / state / pause / stop, export.remove asking when "the bigger one" fits several and removing the named
one into the test's own trash folder.

usage: deliver.py --out DIR [--socket S] [--keep]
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

PY = sys.executable
for _n in ('ffmpeg', 'ffprobe'):      # the Craft build has the 10-bit 4:2:2 hardware encoder the material needs
    _c = os.path.expanduser('~/CraftRoot/bin/' + _n)
    if not os.environ.get(_n.upper()) and os.access(_c, os.X_OK):
        os.environ[_n.upper()] = _c
fails = []
NUM = {}


def check(ok, what, detail=''):
    print(('ok   ' if ok else 'FAIL ') + what + ('  (%s)' % detail if detail else ''), flush=True)
    if not ok:
        fails.append(what)


def ffmpeg():
    import export as EX
    return EX.FFMPEG


def make_library(root, ff):
    """two 4K 10-bit 4:2:2 shots (texture + a skin-coloured block), sound, capture times, preview pictures"""
    import datetime as dt
    media = os.path.join(root, 'media')
    os.makedirs(media, exist_ok=True)
    now = dt.datetime.now().astimezone().replace(microsecond=0)
    specs = {'S1': (30, 'testsrc2', 0), 'S2': (12, 'smptehdbars', 120)}
    clips, lib = [], {'clips': [], 'groups': {'shoots': [{'id': 's1', 'title': 'synthetic', 'clips': list(specs), 'scenes': []}]}}
    for cid, (dur, src, ago) in specs.items():
        mp = os.path.join(media, cid + '.mov')
        subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                        '%s=s=3840x2160:r=24000/1001:d=%d,format=yuv422p10le,gblur=sigma=1.0,noise=alls=6:allf=t,'
                        'drawbox=x=2600:y=300:w=700:h=900:color=0xD09070:t=fill' % (src, dur),
                        '-f', 'lavfi', '-i', 'sine=f=300:r=48000:d=%d,volume=0.3' % dur, '-c:v', 'hevc_videotoolbox', '-profile:v', 'main42210',
                        '-pix_fmt', 'p210le', '-q:v', '60', '-g', '24', '-color_range', 'pc', '-colorspace', 'bt709', '-color_primaries', 'bt709',
                        '-color_trc', 'bt709', '-tag:v', 'hvc1', '-c:a', 'pcm_s24le', '-ac', '2', '-shortest', mp], check=True)
        cap = (now - dt.timedelta(minutes=30 + ago)).isoformat()
        clips.append({'clip': cid, 'source_path': mp, 'duration_s': dur, 'width': 3840, 'height': 2160, 'capture_local': cap,
                      'camera_settings_at_start': {'iso': 800}})
        fd = os.path.join('frames', cid)
        os.makedirs(os.path.join(root, fd), exist_ok=True)
        subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-y', '-i', mp, '-vf', 'fps=1:round=down,scale=960:540', '-q:v', '3',
                        os.path.join(root, fd, '%05d.jpg')], check=True)
        n = len(os.listdir(os.path.join(root, fd)))
        lib['clips'].append({'id': cid, 'source': {'path': mp}, 'facts': {'duration_s': dur, 'capture_local': cap},
                             'frames': {'dir': fd, 'count': n, 'step_s': 1, 'times': list(range(n))}})
    json.dump(clips, open(os.path.join(root, 'clips.json'), 'w'))
    json.dump(lib, open(os.path.join(root, 'library.json'), 'w'))
    json.dump({'version': 2, 'grades': {c['clip']: {'exposure': 0.0} for c in clips}}, open(os.path.join(root, 'grades.json'), 'w'))
    return clips


def make_reference(root, ff):
    """a reference 'photo': a frame of S2, warmer, more contrast, a little darker (a known change to fit back)"""
    out = os.path.join(root, 'pictures', 'reference warm.jpg')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-y', '-ss', '5', '-i', os.path.join(root, 'media', 'S2.mov'), '-frames:v', '1',
                    '-vf', 'scale=1500:1000,eq=contrast=1.25:brightness=-0.04:saturation=1.2,colorbalance=rm=0.08:bm=-0.08:rh=0.05:bh=-0.05',
                    '-q:v', '2', out], check=True)
    return out


def dv(*args, env=None):
    r = subprocess.run([PY, os.path.join(AUTO, 'deliver.py')] + list(args), capture_output=True, text=True, env=env)
    lines = [json.loads(x) for x in r.stdout.splitlines() if x.strip().startswith('{')]
    return lines, r.returncode, r.stderr[-600:]


def export_job(root, name, preset, deliver=None, items=None):
    job = {'title': 'Deliver test', 'id': name, 'dest': os.path.join(root, 'movies', 'Deliver test', name), 'preset': preset, 'mode': 'clips',
           'cache': root, 'grades': os.path.join(root, 'grades.json'),
           'items': items or [{'clip': 'S1', 'name': 'Shot one', 'in_s': 0.0, 'out_s': None, 'grade': 'S1'}]}
    if deliver:
        job['deliver'] = deliver
    jp = os.path.join(root, 'job_%s.json' % name)
    json.dump(job, open(jp, 'w'))
    return jp, job['dest']


def run_export(jp, dest):
    t0 = time.time()
    r = subprocess.run([PY, os.path.join(AUTO, 'export.py'), 'run', jp], capture_output=True, text=True)
    wall = time.time() - t0
    st = json.load(open(os.path.join(dest, '.export', 'state.json'))) if os.path.exists(os.path.join(dest, '.export', 'state.json')) else {}
    return r.returncode, st, wall, r.stderr[-500:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--socket')
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    root = os.path.abspath(a.out)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root)
    os.environ.setdefault('TMPDIR', root)
    os.environ['KDL_PRERENDER'] = os.path.join(root, 'pre')
    os.environ['KDL_EXPORT_SPEED'] = os.path.join(root, 'speed.json')
    os.environ['KDL_EXPORT_WORK'] = os.path.join(root, 'work')
    os.environ.setdefault('KDL_PRERENDER_IGNORE_LOAD', '1')     # the check's own exports make the Mac look busy
    os.environ.setdefault('KDL_PRERENDER_IGNORE_BATTERY', '1')  # on battery the pre-render waits for mains (by design)
    import fastexport as FX
    if not FX.native_tool():
        check(False, 'the native exporter is built (KDL_GRADEEXPORT or KDL_BUILD)')
        return finish(a, root)
    ff = ffmpeg()
    t = time.time()
    make_library(root, ff)
    ref = make_reference(root, ff)
    print('     material made in %.1f s' % (time.time() - t))

    # ---- sizes: cold, then warm
    lines, rc, err = dv('sizes', '--library', root, '--clip', 'S1', '--work', os.path.join(root, 'd', 'S1'))
    lad = next((x['ladder'] for x in lines if 'ladder' in x), None)
    check(rc == 0 and lad is not None, 'sizes: the ladder is measured', err)
    if lad is None:
        return finish(a, root)
    rows = lad['rows']
    NUM['sizes_cold_s'] = lad['took_s']
    first_row_at = None
    check(lad['book'] == 'cold' and all(r['book'] == 'cold' for r in rows), 'sizes: the first time is cold (measured now on pieces)')
    for fr in {r['frame'] for r in rows}:
        b = [r['video_bytes'] for r in rows if r['frame'] == fr]
        check(all(b[i + 1] <= b[i] * 0.85 + 1 for i in range(len(b) - 1)), 'sizes: %s steps are each at least 15 %% smaller (no same size class)' % fr,
              ', '.join('%.0f MB' % (x / 1e6) for x in b))
    check({r['frame'] for r in rows} == {'4K', '1080p'}, 'sizes: the shot\'s own frame size and 1080p')
    check(all(r.get('seconds') and r['seconds_low'] <= r['seconds'] <= r['seconds_high'] for r in rows), 'sizes: every row has a measured time and range')
    check('on mains' in lad['condition']['words'] or 'on battery' in lad['condition']['words'], 'sizes: the state of the Mac is said',
          lad['condition']['words'])
    check([r['words'] for r in rows if r['frame'] == '4K'][:2] == ['4K high', '4K one step down'], 'sizes: rows are named in steps (words)')
    check(len(lad['sound']['rates']) == 4 and lad['sound']['rates'][0]['bytes'] > lad['sound']['rates'][1]['bytes'] > lad['sound']['rates'][3]['bytes'],
          'sizes: the sound levels with their sizes, counted apart')
    t = time.time()
    lines, rc, err = dv('sizes', '--library', root, '--clip', 'S1', '--work', os.path.join(root, 'd', 'S1'))
    lad2 = next((x['ladder'] for x in lines if 'ladder' in x), {})
    warm = time.time() - t
    NUM['sizes_warm_s'] = round(warm, 2)
    check(lad2.get('book') == 'warm' and warm < 3.0, 'sizes: the same again is warm and under 3 s', '%.2f s' % warm)
    check([r['video_bytes'] for r in lad2.get('rows', [])] == [r['video_bytes'] for r in rows], 'sizes: warm gives the same numbers')
    print('     cold %.1f s, warm %.2f s; %s' % (lad['took_s'], warm, lad['line']))
    for r in rows:
        print('     %-26s %8s  %s (%s..%s s)  +-%d %%' % (r['words'], r['size'], r['time'], r['seconds_low'], r['seconds_high'], r['error_pct']))

    # ---- one pass deliverable + keeping: actual against the cold estimates
    import export as EX
    r1080 = next(r for r in rows if r['frame'] == '1080p' and r['step'] == min(2, max(x['step'] for x in rows if x['frame'] == '1080p')))
    d = {'frame': '1080p', 'height': 1080, 'quality': r1080['quality'], 'aac': 96, 'label': '%s, sound 96k' % r1080['words']}
    jp, dest = export_job(root, 'deliver1080', 'deliver', d)
    work_before = set(os.listdir(os.environ['KDL_EXPORT_WORK'])) if os.path.isdir(os.environ['KDL_EXPORT_WORK']) else set()
    rc, st, wall, err = run_export(jp, dest)
    made = next(iter((st.get('done') or {}).values()), {})
    check(rc == 0 and made.get('ok'), 'deliver: a 1080p deliverable made and checked', err or made.get('check'))
    if made.get('path'):
        pr = FX.probe(made['path'])
        aud = subprocess.run([FX.FFPROBE, '-v', 'error', '-select_streams', 'a:0', '-show_entries', 'stream=codec_name,bit_rate', '-of', 'csv=p=0', made['path']],
                             capture_output=True, text=True).stdout.strip()
        check((pr['width'], pr['height']) == (1920, 1080), 'deliver: the picture is made at its size', '%dx%d' % (pr['width'], pr['height']))
        check(aud.startswith('aac') and 80000 <= int(aud.split(',')[1]) <= 112000, 'deliver: the sound at 96k in the same file', aud)
        check(made.get('engine') == 'metal' and made.get('deliverable', {}).get('label') == d['label'], 'deliver: one GPU pass, the deliverable recorded with it')
        leftovers = [f for f in os.listdir(dest) if not f.startswith('.') and f != os.path.basename(made['path'])]
        bigtmp = []
        for dp, _, fs in os.walk(os.path.join(dest, '.export')):
            bigtmp += [f for f in fs if f.endswith(('.mov', '.mp4'))]
        check(not leftovers and not bigtmp, 'deliver: no full-size picture file in between, nothing left beside it', str(leftovers + bigtmp))
        est = r1080['video_bytes'] + lad['sound']['rates'][3]['bytes']
        NUM['err_1080_cold_pct'] = round(100 * (os.path.getsize(made['path']) / est - 1), 1)
        NUM['time_1080'] = {'estimate_s': r1080['seconds'], 'actual_s': round(wall, 2)}
        check(abs(NUM['err_1080_cold_pct']) < 15, 'deliver: the cold size estimate held (within 15 %)', '%+.1f %%' % NUM['err_1080_cold_pct'])
        check(r1080['seconds_low'] * 0.7 <= wall <= r1080['seconds_high'] * 1.3, 'deliver: the time estimate held', '%.1f s said, %.1f s taken' % (r1080['seconds'], wall))
    r4k = rows[0]
    jp2, dest2 = export_job(root, 'keeping', 'keeping')
    shutil.rmtree(os.environ['KDL_PRERENDER'] + '_none', ignore_errors=True)
    rc, st2, wall2, err = run_export(jp2, dest2)
    made2 = next(iter((st2.get('done') or {}).values()), {})
    check(rc == 0 and made2.get('ok'), 'keeping: 4K made and checked', err or made2.get('check'))
    if made2.get('path'):
        est = r4k['video_bytes'] + lad['sound']['rates'][0]['bytes']
        NUM['err_4k_cold_pct'] = round(100 * (os.path.getsize(made2['path']) / est - 1), 1)
        NUM['time_4k'] = {'estimate_s': r4k['seconds'], 'actual_s': round(wall2, 2)}
        NUM['export_4k_no_prerender_s'] = round(wall2, 2)
        check(abs(NUM['err_4k_cold_pct']) < 15, 'keeping: the cold size estimate held (within 15 %)', '%+.1f %%' % NUM['err_4k_cold_pct'])
    # warm after the exports: the book knows the exact size of what was made
    lines, rc, err = dv('sizes', '--library', root, '--clip', 'S1', '--work', os.path.join(root, 'd', 'S1'))
    lad3 = next((x['ladder'] for x in lines if 'ladder' in x), {})
    r4k3 = next((r for r in lad3.get('rows', []) if r['id'] == r4k['id']), {})
    if made2.get('path'):
        est3 = r4k3.get('video_bytes', 0) + lad['sound']['rates'][0]['bytes']
        NUM['err_4k_warm_pct'] = round(100 * (os.path.getsize(made2['path']) / max(est3, 1) - 1), 2)
        check(r4k3.get('basis') == 'measured export' and abs(NUM['err_4k_warm_pct']) < 1.0, 'sizes: after the export the book says its exact size',
              '%+.2f %%' % NUM['err_4k_warm_pct'])
    lines, rc, err = dv('last', os.path.join(root, 'movies'), 'Deliver test')
    last = next((x for x in lines if 'deliverable' in x), {})
    check((last.get('deliverable') or {}).get('label') == d['label'], '"same as last time": the last deliverable from the export\'s own record',
          json.dumps(last)[:200])

    # ---- compare at actual pixels
    lines, rc, err = dv('compare', '--library', root, '--clip', 'S1', '--work', os.path.join(root, 'd', 'S1'), '--a', '4K high', '--b', '1080p high',
                        '--out', os.path.join(root, 'cmp'))
    c = next((x['compare'] for x in lines if 'compare' in x), None)
    check(rc == 0 and c is not None, 'compare: two rows made at the same moment', err)
    if c:
        from PIL import Image
        import numpy as np
        import lookframes as lf
        check(c['a']['crop_px'] == [640, 360] and c['b']['crop_px'] == [320, 180] and c['b'].get('screen'),
              'compare: 100 % pixels of each, the smaller also as on a full-size screen', '%s %s' % (c['a']['crop_px'], c['b']['crop_px']))
        reg = c['region']
        src = Image.open(os.path.join(root, 'frames', 'S1', '%05d.jpg' % (int(reg['time_s']) + 1))).convert('RGB')
        k = 960 / 3840.0
        box = src.crop((int(reg['x'] * k), int(reg['y'] * k), int((reg['x'] + reg['w']) * k), int((reg['y'] + reg['h']) * k)))
        skin = float(lf._skin_mask(np.asarray(box, np.float32) / 255).mean())
        check(skin < 0.02, 'compare: the region was picked free of skin-coloured pixels', '%.3f' % skin)
        NUM['compare_s'] = c['took_s']
        print('     %s (%.1f s)' % (c['line'], c['took_s']))

    # ---- listen
    lines, rc, err = dv('listen', '--library', root, '--clip', 'S1', '--work', os.path.join(root, 'd', 'S1'), '--out', os.path.join(root, 'lis'))
    li = next((x['listen'] for x in lines if 'listen' in x), None)
    check(rc == 0 and li and len(li['files']) == 4 and li['files'][1]['bytes'] > li['files'][2]['bytes'] > li['files'][3]['bytes'],
          'listen: the same passage at each sound level', err)

    # ---- presets: the export card's three choices
    jp3, _ = export_job(root, 'presets', 'keeping', items=[{'clip': 'S2', 'name': 'Shot two', 'in_s': 0.0, 'out_s': None, 'grade': 'S2'}])
    t = time.time()
    lines, rc, err = dv('presets', jp3)
    p1 = next((x['presets'] for x in lines if 'presets' in x), None)
    cold = time.time() - t
    t = time.time()
    lines, rc, err2 = dv('presets', jp3)
    p2 = next((x['presets'] for x in lines if 'presets' in x), None)
    warm = time.time() - t
    NUM['presets_cold_s'], NUM['presets_warm_s'] = round(cold, 2), round(warm, 2)
    check(p1 and all(p1[k]['bytes'] > 0 for k in ('keeping', 'sending', 'master')) and p1['master']['bytes'] > p1['keeping']['bytes'] > p1['sending']['bytes'],
          'presets: each choice has a measured size (master > keeping > sending)', err or json.dumps(p1)[:300])
    check(p2 is not None and warm < 3.0, 'presets: warm under 3 s', '%.2f s (cold %.2f s)' % (warm, cold))
    if p1:
        for name in ('sending', 'master'):
            jp5, dest5 = export_job(root, 'preset-' + name, name, items=[{'clip': 'S2', 'name': 'Shot two', 'in_s': 0.0, 'out_s': None, 'grade': 'S2'}])
            rc, st5, wall5, err = run_export(jp5, dest5)
            m5 = next(iter((st5.get('done') or {}).values()), {})
            if m5.get('path'):
                e = 100 * (os.path.getsize(m5['path']) / p1[name]['bytes'] - 1)
                NUM['err_%s_pct' % name] = round(e, 1)
                check(abs(e) < 25, 'presets: %s, the measured size held (within 25 %%)' % name, '%+.1f %%' % e)
            else:
                check(False, 'presets: %s exported to check its size' % name, err)

    # ---- a look like the reference picture
    lines, rc, err = dv('match', root, '--photo', ref, '--clips', 'S1,S2', '--out', os.path.join(root, 'match'))
    m = next((x['match'] for x in lines if 'match' in x), None)
    check(rc == 0 and m is not None, 'match: a look fitted to the picture', err)
    if m:
        import looks as lk
        from PIL import Image
        check(m['distance']['new'] < m['distance']['current'] * 0.8, 'match: the new look is clearly closer to the picture than the current grade',
              json.dumps(m['distance']))
        held = m['look'].get('strength', 1.0) < 1.0
        check(not held or any('offered at' in x for x in m['cannot']), 'match: a fit held back by the film\'s checks says so',
              '%s %s' % (m['look'].get('strength'), m['cannot']))
        try:
            lk.validate(m['look'])
            ok = True
        except lk.LookError as e:
            ok = str(e)
        check(ok is True, 'match: the look is a valid look of the existing kind', str(ok))
        hs = {Image.open(p).height for p in m['pictures'].values()}
        check(len(hs) == 1 and set(m['pictures']) == {'current', 'new', 'reference'}, 'match: current / new / reference, the same height')
        NUM['match_s'] = m['took_s']
        print('     %s (%.1f s)' % (m['line'], m['took_s']))
    hold_back_checks(root)
    src = open(os.path.join(AUTO, 'deliver.py')).read().lower()
    check(not any(w in src for w in ('import cv2', 'cascadeclassifier', 'vndetect', 'cidetector', 'mediapipe', 'face_recognition', 'landmark')),
          'match: no face or person analysis in the code')

    # ---- background pre-render
    pdir = os.path.join(root, 'prq')
    os.makedirs(pdir, exist_ok=True)
    open(os.path.join(pdir, 'pause'), 'w').write('scrubbing')
    shutil.rmtree(os.environ['KDL_PRERENDER'], ignore_errors=True)
    pr = subprocess.Popen([PY, os.path.join(AUTO, 'deliver.py'), 'prerender', pdir, '--jobs', json.dumps([[jp2, 0]])], stdout=subprocess.DEVNULL, text=True)
    time.sleep(3)
    st = json.load(open(os.path.join(pdir, 'state.json')))
    segs = [f for dp, _, fs in os.walk(os.environ['KDL_PRERENDER']) for f in fs if f.endswith('.mov')]
    check(st['state'] == 'paused' and 'working' in st['line'] and not segs, 'prerender: waits while the artist works (pause file)', st['line'])
    os.remove(os.path.join(pdir, 'pause'))
    try:
        pr.wait(timeout=600)
    except subprocess.TimeoutExpired:
        pr.kill()                       # never leave the helper behind, whatever the outcome
        pr.wait()
    st = json.load(open(os.path.join(pdir, 'state.json')))
    check(st['state'] == 'done' and st['segments_done'] == st['segments_total'] > 0, 'prerender: goes on by itself and fills the store', st['line'])
    jp4, dest4 = export_job(root, 'keeping again', 'keeping')
    rc, st3, wall3, err = run_export(jp4, dest4)
    made3 = next(iter((st3.get('done') or {}).values()), {})
    check(rc == 0 and made3.get('prerendered') and 'background' in st3.get('line', ''), 'prerender: the export says it used the prepared work', st3.get('line'))
    NUM['export_4k_after_prerender_s'] = round(wall3, 2)
    print('     4K export: %.1f s without, %.1f s after the background preparation' % (NUM.get('export_4k_no_prerender_s', -1), wall3))
    # floor and stop
    pdir2 = os.path.join(root, 'prq2')
    shutil.rmtree(os.environ['KDL_PRERENDER'], ignore_errors=True)
    pr = subprocess.Popen([PY, os.path.join(AUTO, 'deliver.py'), 'prerender', pdir2, '--jobs', json.dumps([[jp2, 0]]), '--floor-gb', '100000'],
                          stdout=subprocess.DEVNULL, text=True)
    time.sleep(3)
    st = json.load(open(os.path.join(pdir2, 'state.json')))
    check(st['state'] == 'paused' and 'disk' in st['line'], 'prerender: never goes below the free-space floor', st['line'])
    open(os.path.join(pdir2, 'stop'), 'w').close()
    pr.wait(timeout=30)
    st = json.load(open(os.path.join(pdir2, 'state.json')))
    check(st['state'] == 'stopped', 'prerender: stops on request', st['line'])
    # the app is gone (crash, force quit): its helper ends too, even while it waits for the pause to lift
    pdir3 = os.path.join(root, 'prq3')
    os.makedirs(pdir3, exist_ok=True)
    open(os.path.join(pdir3, 'pause'), 'w').write('scrubbing')
    app = subprocess.Popen([PY, '-c', 'import subprocess,sys,time; subprocess.Popen(sys.argv[1:], stdout=subprocess.DEVNULL); time.sleep(3)',
                            PY, os.path.join(AUTO, 'deliver.py'), 'prerender', pdir3, '--jobs', json.dumps([[jp2, 0]])])
    app.wait(timeout=30)
    hpid = (json.load(open(os.path.join(pdir3, 'state.json'))) if os.path.exists(os.path.join(pdir3, 'state.json')) else {}).get('pid')
    gone = False
    for _ in range(40):
        try:
            os.kill(hpid, 0)
        except (ProcessLookupError, TypeError):
            gone = True
            break
        time.sleep(0.25)
    if not gone and hpid:
        os.kill(hpid, 9)
    check(gone, 'prerender: the helper ends when the app that started it is gone', 'pid %s' % hpid)

    # ---- a recording arrives
    rec = os.path.join(root, 'dl', 'memo.m4a')
    os.makedirs(os.path.dirname(rec), exist_ok=True)
    clips = json.load(open(os.path.join(root, 'clips.json')))
    s1 = next(c for c in clips if c['clip'] == 'S1')
    subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=f=300:d=20', '-metadata', 'creation_time=%s' % s1['capture_local'], '-c:a', 'aac', rec], check=True)
    lines, rc, err = dv('near', root, rec)
    n = next((x['near'] for x in lines if 'near' in x), {})
    check([t['take'] for t in n.get('takes', [])] == ['S1'], 'arrival: a recording made during a shot is offered for that shot', json.dumps(n.get('takes')))
    rec2 = os.path.join(root, 'dl', 'other day.m4a')
    subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=f=300:d=20', '-metadata', 'creation_time=2020-01-01T10:00:00Z', '-c:a', 'aac', rec2], check=True)
    lines, rc, err = dv('near', root, rec2)
    n = next((x['near'] for x in lines if 'near' in x), {})
    check(n.get('takes') == [], 'arrival: a recording from another day is offered for none')
    master_noise(root, ff)

    if a.socket:
        in_app(a, root, ref)
    return finish(a, root)


def hold_back_checks(root):
    """A look held back in strength (looks.match_photo's hold-back) is checked and applied at that strength: the film's
    checks take a look by reference ({'file', 'strength': 1.0}); the look's own strength used to be ignored there, so
    "shadows crush" stayed the same at every hold-back strength and the fit was refused (agent probe p-deliver-03)."""
    import numpy as np
    import looks as lk
    import lookauthor as la
    crushing = {'name': 'crushing', 'version': 1, 'tone': {'contrast': 1.8, 'pivot': 0.42, 'black': 0.1, 'ceiling': 1.0, 'mid_lift': -0.1}}
    tmp = os.path.join(root, 'held.json')
    rgb = np.random.default_rng(3).random((32, 32, 3)) ** 2.2
    for st in (1.0, 0.25):
        json.dump(dict(crushing, strength=st), open(tmp, 'w'))
        os.utime(tmp, (time.time() + st, time.time() + st))       # a new modification time: the look cache reloads it
        byref = lk.apply_look(rgb, {'file': tmp, 'strength': 1.0})
        want = lk.apply_look(rgb, crushing, strength=st)
        d = float(np.abs(byref - want).max())
        check(d < 1e-9, 'hold-back: a look kept at %d %% applies at %d %% through a reference' % (100 * st, 100 * st), 'max diff %.4g' % d)
    frames = la.default_frames(root, {'for': {'clips': ['S1', 'S2']}}, wait=0)
    _, ck0, bad0 = la.check(root, dict(crushing, strength=0.0), frames)
    check(ck0.get('crush') <= ck0.get('crush_base') and ck0.get('clip') <= ck0.get('clip_base') and not bad0,
          'hold-back: a look at strength 0 is never blamed for the pipeline (the base includes the same pipeline)',
          json.dumps({k: ck0.get(k) for k in ('crush', 'crush_base', 'clip', 'clip_base')}) + ' ' + str(bad0))
    cl = {}
    for st in (1.0, 0.25):
        cl[st] = la.check(root, dict(crushing, strength=st), frames)[1]
    NUM['holdback'] = {str(k): {x: v.get(x) for x in ('crush', 'clip')} for k, v in cl.items()}
    check(cl[1.0] != cl[0.25], 'hold-back: the film\'s checks measure a look differently at 25 % and at full strength', json.dumps(NUM['holdback']))


def in_app(a, root, ref):
    from scenario import Editor
    ed = Editor(a.socket)

    def c(tool, args, ctx, timeout=900):
        r = ed.call(tool, args, ctx, timeout=timeout)
        return r.get('result') if r.get('ok') else {'_error': r.get('error')}
    user, agent = {'actor': 'user'}, {'actor': 'agent', 'role': 'chat'}
    t = time.time()
    r = c('deliver.sizes', {'library': root, 'clip': 'S2'}, user)   # 'library' is test-only: the agent's path policy refuses it
    ok = isinstance(r, dict) and r.get('cardId') and len(r.get('rows') or []) >= 4
    check(ok, 'app: deliver.sizes posts the size card and names the rows in words', json.dumps(r)[:300])
    NUM['app_sizes_s'] = round(time.time() - t, 2)
    card = (r or {}).get('cardId')
    if not card:
        return
    rows = r['rows']
    r = c('deliver.compare', {'cardId': card, 'a': rows[0]['row'], 'b': rows[2]['row']}, agent)
    check(isinstance(r, dict) and 'fine detail' in (r.get('line') or ''), 'app: deliver.compare "current vs two steps down"', json.dumps(r)[:200])
    r = c('deliver.listen', {'cardId': card}, agent)
    check(isinstance(r, dict) and r.get('line'), 'app: deliver.listen', json.dumps(r)[:200])
    r = c('deliver.choose', {'cardId': card, 'row': rows[0]['row']}, agent)
    check(isinstance(r, dict) and '_error' in r, 'app: deliver.choose refused for an agent', json.dumps(r)[:200])
    r = c('deliver.choose', {'cardId': card, 'row': '1080p-0', 'sound': '96'}, user)
    check(isinstance(r, dict) and (r.get('chosen') or {}).get('quality'), 'app: deliver.choose, the artist\'s click', json.dumps(r)[:200])
    r = c('looks.match_photo', {'library': root, 'clips': ['S1', 'S2'], 'photo': ref}, user)
    check(isinstance(r, dict) and r.get('cardId') and r.get('applied') is False, 'app: looks.match_photo offers, applies nothing', json.dumps(r)[:300])
    if isinstance(r, dict) and r.get('cardId'):
        r2 = c('looks.use_matched', {'cardId': r['cardId']}, agent)
        check(isinstance(r2, dict) and '_error' in r2, 'app: looks.use_matched refused for an agent', json.dumps(r2)[:200])
    r = c('prerender.start', {'library': root, 'clip': 'S2'}, user)
    check(isinstance(r, dict) and r.get('running'), 'app: prerender.start', json.dumps(r)[:200])
    r = c('prerender.pause', {'on': True}, agent)
    time.sleep(1.5)
    r = c('prerender.state', {}, agent)
    check(isinstance(r, dict) and r.get('userPaused') and ('paused' in (r.get('line') or '').lower() or r.get('pausedBecause')), 'app: prerender.pause, state says why',
          json.dumps(r)[:300])
    r = c('prerender.stop', {}, agent)
    check(isinstance(r, dict) and r.get('stopped') and not r.get('running'), 'app: prerender.stop', json.dumps(r)[:200])
    c('prerender.pause', {'on': False}, agent)
    # export.remove: the exports made offline above (KDL_EXPORT_ROOT=DIR/movies)
    r = c('export.remove', {'which': 'bigger', 'name': 'shot one'}, agent)
    cands = (r or {}).get('candidates') or []
    check(isinstance(r, dict) and r.get('removed') is False and len(cands) >= 2 and ' MB' in (r.get('line') or '') + json.dumps(cands),
          'app: "remove the bigger one" names the candidates with their sizes and removes nothing', (r or {}).get('line'))
    r = c('export.remove', {'name': 'deliver1080'}, agent)
    trash = os.environ.get('KDL_TRASH_DIR_CHECK') or os.path.join(root, 'trash')
    check(isinstance(r, dict) and r.get('removed') is True and os.path.isdir(trash) and os.listdir(trash),
          'app: the named one is removed (into the test\'s own trash folder)', (r or {}).get('line') or json.dumps(r))


def master_noise(root, ff):
    """the ProRes master follows the artist's noise choice: cleaned up when chosen, never by itself ("As shot" = off,
    whatever the ISO; render.py's own default would clean a high-ISO shot)"""
    import render as R
    check(all(R.denoise_choice(iso, 'off') == '' for iso in (None, 100, 800, 3200, 6400, 12800, 51200, 409600)),
          'master noise: "As shot" adds no clean-up at any ISO')
    cp = os.path.join(root, 'clips.json')
    keep = open(cp).read()

    def master(name, noise, iso):
        clips = json.loads(keep)
        for c in clips:
            c['camera_settings_at_start'] = {'iso': iso}
        json.dump(clips, open(cp, 'w'))
        jp, dest = export_job(root, name, 'master', items=[{'clip': 'S2', 'name': 'Shot two', 'in_s': 2.0, 'out_s': 3.0, 'grade': 'S2'}])
        job = json.load(open(jp))
        job['denoise'] = noise
        json.dump(job, open(jp, 'w'))
        rc, st, wall, err = run_export(jp, dest)
        movs = [os.path.join(dp, f) for dp, _, fs in os.walk(dest) if '.export' not in dp for f in fs if f.endswith('.mov')]
        if rc or not movs:
            return None, err
        raw = subprocess.run([ff, '-v', 'error', '-i', movs[0], '-frames:v', '6', '-vf', 'scale=960:540', '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-'],
                             capture_output=True).stdout
        shutil.rmtree(dest, ignore_errors=True)
        return raw, ''
    try:
        off, e1 = master('noise-off', 'off', 12800)
        med, e2 = master('noise-medium', 'medium', 12800)
        low, e3 = master('noise-off-800', 'off', 800)
    finally:
        open(cp, 'w').write(keep)
    import numpy as np
    if off is None or med is None or low is None:
        check(False, 'master noise: the masters are made', e1 or e2 or e3)
        return
    a16 = lambda b: np.frombuffer(b, dtype='<u2').astype(np.float64)  # noqa: E731
    d = float(np.mean(np.abs(a16(off) - a16(med)))) / 65535 * 255
    check(len(off) == len(med) and d > 0.3, 'master noise: a master with the noise cleaned up differs from one without', '%.2f of 255' % d)
    check(off == low, 'master noise: "As shot" at ISO 12800 is the same picture as at ISO 800 (no clean-up by ISO)')
    NUM['master_noise_diff'] = round(d, 2)


def finish(a, root):
    print('\nnumbers: ' + json.dumps(NUM))
    if not a.keep:
        shutil.rmtree(root, ignore_errors=True)
    print('\n%d failure(s)' % len(fails) if fails else '\nall checks passed')
    for f in fails:
        print('  - ' + f)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
