#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Build a rendered cut inside the running editor through the automation socket.

  push_to_editor.py RENDER.json --luts DIR --project OUT.kdenlive [--socket PATH] [--profile uhd_2160p_2398] [--shots DIR]

RENDER.json is the report written by render.py (segments with clip, in/out, audio gain); DIR holds <clip>.cube.
Steps: new project with the given profile, import the source clips, insert every segment on V1 in order, add the
grade (3D LUT) and the audio gain to each timeline clip, save the project. Every step is an undoable edit in the app.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import kdlctl  # noqa: E402

FPS = 24000 / 1001


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('render_json')
    ap.add_argument('--luts', required=True)
    ap.add_argument('--project', required=True)
    ap.add_argument('--cache', required=True, help='analysis cache with clips.json (source paths)')
    ap.add_argument('--socket', default=os.environ.get('KDENLIVE_AUTOMATION_SOCKET', '/tmp/kdl-dev.sock'))
    ap.add_argument('--profile', default='uhd_2160p_2398')
    ap.add_argument('--shots', default=None, help='directory for screenshots of the result')
    a = ap.parse_args()

    def call(cmd, **args):
        res = kdlctl.call(a.socket, cmd, args, timeout=120)
        if not res.get('ok'):
            sys.exit('%s failed: %s' % (cmd, res.get('error')))
        return res['result']

    def wait_for(pred, what, timeout=180):
        t0 = time.time()
        while time.time() - t0 < timeout:
            v = pred()
            if v:
                return v
            time.sleep(0.5)
        sys.exit('timed out waiting for ' + what)

    report = json.load(open(a.render_json))
    clips = {r['clip']: r for r in json.load(open(os.path.join(a.cache, 'clips.json')))}
    segs = report['segments']
    used = []
    for s in segs:
        if s['clip'] not in used:
            used.append(s['clip'])

    call('newproject', profile=a.profile)
    wait_for(lambda: (lambda p: p['url'] == '' and not p['binClips'][1:] and abs(p['profile']['fps'] - FPS) < 0.01 and p)(call('project', clips=False)), 'the new project')
    print('new project:', call('project', clips=False)['profile'])

    paths = [clips[c]['source_path'] for c in used]
    call('import', paths=paths)

    def loaded():
        bins = {b['url']: b for b in call('project', clips=False)['binClips']}
        return bins if all(p in bins and bins[p]['frames'] > 1 for p in paths) else None
    bins = wait_for(loaded, 'the clips to load', timeout=300)
    bin_id = {c: bins[clips[c]['source_path']]['binId'] for c in used}
    print('imported %d clips' % len(used))

    position = 0
    for s in segs:
        fin = int(round(s['in_s'] * FPS))
        fout = int(round(s['out_s'] * FPS)) - 1
        r = call('timeline_insert', binId=bin_id[s['clip']], track='V1', position=position, **{'in': fin, 'out': fout})
        lut = os.path.abspath(os.path.join(a.luts, s['clip'] + '.cube'))
        call('effect_add', clipId=r['clipId'], effect='avfilter.lut3d', params={'av.file': lut, 'av.interp': 'tetrahedral'})
        print('segment %2d %s frames %d-%d at %d (clip id %d, %d frames) + grade' % (s['n'], s['clip'], fin, fout, r['position'], r['clipId'], r['duration']))
        position = r['position'] + r['duration']
    print('timeline length: %d frames (%.1f s)' % (position, position / FPS))

    os.makedirs(os.path.dirname(os.path.abspath(a.project)), exist_ok=True)
    print('saved:', call('save', path=os.path.abspath(a.project)))
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
        for k, s in enumerate(segs):
            mid = int(round((s['start_s'] + s['duration_s'] / 2) * FPS))
            call('seek', position=mid)
            time.sleep(1.2)
            if k in (0, len(segs) // 2, len(segs) - 1):
                call('screenshot', target='main', path=os.path.join(a.shots, 'editor_%02d.png' % s['n']))
        print('screenshots in', a.shots)
    print('undo stack:', call('undostack', last=4))


if __name__ == '__main__':
    main()
