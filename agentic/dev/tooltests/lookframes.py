#!/usr/bin/env python3
"""Check: informative frames and their full-quality originals (agentic/autoedit/lookframes.py).

Builds a synthetic film library (two synthetic 4K 10-bit HEVC clips: a dark-to-bright long take and a colourful
one with a skin-coloured patch near the centre), then checks: pick returns 5 distinct sharp frames with the expected
roles, picks in < 1 s, the second pick reads from the measures cache, full decodes the exact frames to 16-bit PNG at
full resolution in the content-addressed cache, and a second full is a cache hit.

With --socket, the same through the app's tools grade.frames and grade.frames_full (worker process, interface free).

usage: lookframes.py --out DIR [--socket S] [--keep]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'autoedit'))
import lookframes  # noqa: E402

FF = lookframes._ff('ffmpeg')
fails = []


def check(ok, what):
    print(('ok   ' if ok else 'FAIL ') + what)
    if not ok:
        fails.append(what)


def make_clip(path, vf, dur):
    cmd = [FF, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', vf + ':s=3840x2160:r=25:d=%d' % dur,
           '-pix_fmt', 'p010le', '-c:v', 'hevc_videotoolbox', '-b:v', '20M', '-tag:v', 'hvc1', path]
    if subprocess.run(cmd).returncode != 0:
        cmd[cmd.index('hevc_videotoolbox')] = 'libx265'
        subprocess.run(cmd + [], check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--socket')
    a = ap.parse_args()
    root = os.path.abspath(a.out)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(os.path.join(root, 'media'))
    specs = {
        # long take whose light rises from dark to bright
        'C1': ('testsrc2', 'eq=brightness=-0.45+0.9*t/48', 48),
        # colourful frames with a skin-coloured block in the centre
        'C2': ('smptehdbars', 'drawbox=x=1400:y=700:w=1000:h=800:color=0xD09070:t=fill', 12),
    }
    lib = {'clips': [], 'groups': {'shoots': [{'id': 's1', 'title': 'synthetic', 'clips': list(specs), 'scenes': []}]}}
    for cid, (src, filt, dur) in specs.items():
        mp = os.path.join(root, 'media', cid + '.mov')
        subprocess.run([FF, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi',
                        '-i', '%s=s=3840x2160:r=25:d=%d' % (src, dur), '-vf', filt + ',format=p010le',
                        '-c:v', 'hevc_videotoolbox', '-b:v', '20M', '-tag:v', 'hvc1', mp], check=True)
        fd = os.path.join('frames', cid)
        os.makedirs(os.path.join(root, fd))
        subprocess.run([FF, '-hide_banner', '-loglevel', 'error', '-y', '-i', mp, '-vf',
                        'fps=1:round=down,scale=960:540', '-q:v', '3', os.path.join(root, fd, '%05d.jpg')], check=True)
        n = len(os.listdir(os.path.join(root, fd)))
        lib['clips'].append({'id': cid, 'source': {'path': mp}, 'facts': {'duration_s': dur},
                             'frames': {'dir': fd, 'count': n, 'step_s': 1, 'times': list(range(n))}})
    with open(os.path.join(root, 'library.json'), 'w') as f:
        json.dump(lib, f)

    t = time.time()
    r = lookframes.pick(root, shoot='s1', n=5)
    first = time.time() - t
    fr = r['frames']
    check(len(fr) == 5, 'pick returns 5 frames (%d)' % len(fr))
    check(len({(f['clip'], f['time_s']) for f in fr}) == len(fr), 'the frames are distinct')
    roles = [f['role'] for f in fr]
    print('     roles:', roles, 'first pick %.3f s' % first)
    check(first < 1.0, 'first pick under 1 s (%.3f)' % first)
    check('skin' in roles and next(f for f in fr if f['role'] == 'skin')['clip'] == 'C2', 'the skin frame is the skin-coloured clip')
    b = next((f for f in fr if f['role'] == 'bright'), None)
    d = next((f for f in fr if f['role'] == 'dark'), None)
    check(b is not None and d is not None and b['measures']['luma'] > d['measures']['luma'], 'brightest is brighter than darkest')
    check(d is not None and d['clip'] == 'C1' and d['time_s'] < 12, 'darkest is early in the rising take')
    check(os.path.exists(os.path.join(root, 'lookframes', 'measures.json')), 'measures are cached in the film data')
    t = time.time()
    r2 = lookframes.pick(root, shoot='s1', n=5)
    second = time.time() - t
    check([(f['clip'], f['time_s']) for f in r2['frames']] == [(f['clip'], f['time_s']) for f in fr], 'pick is stable')
    check(second < 0.2, 'second pick from cache under 0.2 s (%.3f)' % second)
    check(len(lookframes.pick(root, shoot='s1', n=20)['frames']) <= 9, 'at most 9 frames')

    t = time.time()
    f1 = lookframes.full(root, fr)
    dt = time.time() - t
    from PIL import Image
    oks = [x for x in f1['frames'] if x.get('full')]
    check(len(oks) == 5, 'all 5 decoded at full quality (%.2f s)' % dt)
    if oks:
        with Image.open(oks[0]['full']) as im:
            check(im.size == (3840, 2160), 'full resolution %s' % (im.size,))
            check(im.mode.startswith('I;16') or im.mode in ('I', 'I;16B') or 'RGB' in im.mode, 'mode %s' % im.mode)
        # the exact frame: compare brightness of the decoded frame with the cached small one (rising take)
        x = next((x for x in oks if x['clip'] == 'C1'), None)
        if x:
            import numpy as np
            big = np.asarray(Image.open(x['full']).convert('RGB').resize((96, 54)), np.float32).mean() / 255
            small = np.asarray(Image.open(x['small']).convert('RGB').resize((96, 54)), np.float32).mean() / 255
            check(abs(big - small) < 0.06, 'decoded frame matches the cached frame at that time (%.3f vs %.3f)' % (big, small))
    t = time.time()
    f2 = lookframes.full(root, fr)
    check(all(x.get('cached') for x in f2['frames']) and time.time() - t < 0.5, 'second full is a cache hit')
    # the two lines per look (README 16): measured on the same frames, distinct, one recommended (never the base)
    names = ['filmic-soft', 'warm-pastel', 'soft-coral', 'sunlit-olive']
    req = {'frames': fr, 'options': [{'id': 'neutral', 'kind': 'technical', 'look': {}, 'grades': {}}] +
           [{'id': 'look:' + n, 'kind': 'look', 'look': {'name': n, 'strength': 1.0}, 'grades': {}} for n in names]}
    t = time.time()
    d = lookframes.describe(root, req)
    dt = time.time() - t
    per = d['options']
    check(all(per[o['id']].get('feel') and per[o['id']].get('technical') for o in req['options']),
          'describe: every look has a feel line and a technical line (%.2f s)' % dt)
    check(dt < 2.0, 'describe: under 2 s (%.2f)' % dt)
    check(len({per[k]['feel'] for k in per}) == len(per), 'describe: the feel lines differ')
    check(d.get('recommended') in per and d['recommended'] != 'neutral', 'describe: one look recommended, never the base (%s)' % d.get('recommended'))
    check(all(per['look:' + n]['spatial'].get('glow') for n in names), 'describe: the looks carry their glow and grain')
    check('contrast' in per['look:filmic-soft']['technical'].lower(), 'describe: the technical line names the contrast change')
    for k, v in per.items():
        print('     %-18s %s | %s' % (k, v['feel'], v['technical']))
    # a shoot named in words ("the synthetic shoot") is found by its title
    check(len(lookframes.pick(root, shoot='the synthetic shoot'.replace('the ', ''), n=5)['frames']) == 5, 'pick: a shoot named "synthetic shoot" is found')
    if a.socket:
        from scenario import Editor
        ed = Editor(a.socket)
        shutil.rmtree(os.path.join(root, 'lookframes'), ignore_errors=True)
        t = time.time()
        r = ed.call('grade.frames', {'library': root, 'shoot': 's1', 'n': 5}, {'actor': 'user'})
        dt = time.time() - t
        res = r.get('result', r)
        print('     app reply', json.dumps(res)[:200])
        got = res.get('frames') or []
        check(len(got) == 5 and res.get('fullPending'), 'grade.frames in the app returns 5 frames (%.2f s)' % dt)
        check(dt < 1.5, 'grade.frames answers in under 1.5 s with the worker start (%.2f)' % dt)
        # the interface stays free while the full-quality decode runs: a read tool answers at once
        t = time.time()
        ed.call('project.info', {}, {'actor': 'user'})
        check(time.time() - t < 0.5, 'the app answers while frames decode (%.3f s)' % (time.time() - t))
        r = ed.call('grade.frames_full', {'library': root, 'frames': got}, {'actor': 'user'})
        res = r.get('result', r)
        full_ok = [x for x in res.get('frames') or [] if x.get('full') and os.path.exists(x['full'])]
        check(len(full_ok) == 5, 'grade.frames_full returns 5 full-quality files')
    print('\n%d failed' % len(fails))
    if not a.keep:
        shutil.rmtree(root, ignore_errors=True)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
