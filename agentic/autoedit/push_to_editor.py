#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Build a rendered cut inside the running editor through the automation socket.

  push_to_editor.py RENDER.json --luts DIR --project OUT.kdenlive [--socket PATH] [--profile NAME_OR_PATH] [--shots DIR]

RENDER.json is the report written by render.py (canvas, segments with clip, in/out, squeeze factor, audio gain); DIR
holds <clip>.cube. Steps: new project whose profile matches the render canvas (UHD 16:9, or a 2.39:1 profile that is
created in the application's profile folder when missing), import the source clips, mark anamorphic clips with their
pixel aspect ratio so that they display de-squeezed, insert every segment on V1 in order, scale each picture so that
it fills the frame (the same crop as the renderer), add the grade (3D LUT) to the video part and the audio gain to
the audio part of each timeline clip, save the project. Every step is an undoable edit in the app.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import kdlctl  # noqa: E402


def _userhome(p):
    """[testhome] ~ under a test instance's own home (CFFIXED_USER_HOME, agentic/run-dev.sh), else the user's: a test
    never writes the real stores (only Apple's frameworks honour CFFIXED_USER_HOME by themselves)"""
    h = os.environ.get('CFFIXED_USER_HOME')
    return os.path.join(h, p[2:]) if h and p.startswith('~/') else os.path.expanduser(p)

FPS = 24000 / 1001


def custom_profile(width, height):
    """A project profile for a non-standard frame, in the application's profile folder (created when missing).
    The application reads that folder at start-up, so a newly written profile needs a restart to be seen."""
    folder = _userhome('~/Library/Application Support/kdenlive/profiles')
    path = os.path.join(folder, 'agentic_%dx%d_2398' % (width, height))
    if not os.path.exists(path):
        from math import gcd
        g = gcd(width, height)
        os.makedirs(folder, exist_ok=True)
        with open(path, 'w') as f:
            f.write('description=%dx%d 23.98 fps\nframe_rate_num=24000\nframe_rate_den=1001\nwidth=%d\nheight=%d\nprogressive=1\n'
                    'sample_aspect_num=1\nsample_aspect_den=1\ndisplay_aspect_num=%d\ndisplay_aspect_den=%d\ncolorspace=709\n'
                    % (width, height, width, height, width // g, height // g))
        print('wrote profile', path, '(restart the application if the new project does not get it)')
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('render_json')
    ap.add_argument('--luts', required=True)
    ap.add_argument('--project', required=True)
    ap.add_argument('--cache', required=True, help='analysis cache with clips.json (source paths)')
    ap.add_argument('--socket', default=os.environ.get('KDENLIVE_AUTOMATION_SOCKET', '/tmp/kdl-dev.sock'))
    ap.add_argument('--profile', default=None, help='profile name or path; default: chosen from the render canvas')
    ap.add_argument('--no-audio-gain', action='store_true')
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

    cw, ch = report.get('canvas', [3840, 2160])
    profile = a.profile or ('uhd_2160p_2398' if (cw, ch) == (3840, 2160) else custom_profile(cw, ch))
    call('newproject', profile=profile)
    wait_for(lambda: (lambda p: p['url'] == '' and not p['binClips'][1:] and abs(p['profile']['fps'] - FPS) < 0.01 and p)(call('project', clips=False)), 'the new project')
    got = call('project', clips=False)['profile']
    if (got.get('width'), got.get('height')) != (cw, ch):
        sys.exit('the project profile is %sx%s, expected %dx%d: restart the application so that it sees the new profile %s' % (got.get('width'), got.get('height'), cw, ch, profile))
    print('new project:', call('project', clips=False)['profile'])

    paths = [clips[c]['source_path'] for c in used]
    call('import', paths=paths)

    def loaded():
        bins = {b['url']: b for b in call('project', clips=False)['binClips']}
        return bins if all(p in bins and bins[p]['frames'] > 1 for p in paths) else None
    bins = wait_for(loaded, 'the clips to load', timeout=300)
    bin_id = {c: bins[clips[c]['source_path']]['binId'] for c in used}
    print('imported %d clips' % len(used))

    # anamorphic clips: pixel aspect ratio = squeeze factor, so that every view shows them de-squeezed
    squeezed = {s['clip']: float(s.get('squeeze') or 1.0) for s in segs if float(s.get('squeeze') or 1.0) > 1.01}
    if squeezed:
        # Changing a clip property reloads the clip. Doing that while the application's background tasks for the
        # same clip (thumbnails, audio levels) are still finishing has crashed it (a race in its task manager), so
        # let the import settle first and change one clip at a time.
        time.sleep(6.0)
    for c, sq in squeezed.items():
        call('clip_property', binId=bin_id[c], props={'force_aspect_ratio': '%.6f' % sq})
        time.sleep(1.0)
        wait_for(loaded, 'clip %s to reload de-squeezed' % c, timeout=120)
        time.sleep(0.5)
    if squeezed:
        print('de-squeezed %d clips' % len(squeezed))
    canvas_aspect = cw / ch

    def audio_partner(video_id, pos, bid):
        for tl in call('project', clips=True)['timelines']:
            if not tl.get('active'):
                continue
            for tr in tl['tracks']:
                if tr['audio']:
                    for c in tr.get('clips', []):
                        if c['position'] == pos and str(c['binId']) == str(bid) and c['id'] != video_id:
                            return c['id']
        return None

    position = 0
    for s in segs:
        fin = int(round(s['in_s'] * FPS))
        fout = int(round(s['out_s'] * FPS)) - 1
        r = call('timeline_insert', binId=bin_id[s['clip']], track='V1', position=position, **{'in': fin, 'out': fout})
        # render.py (v2) names one LUT per segment grade in its report; older reports have one LUT per clip
        lut = os.path.abspath(os.path.join(a.luts, s.get('lut') or (s['clip'] + '.cube')))
        if not os.path.exists(lut):
            sys.exit('missing LUT for segment %s: %s' % (s['n'], lut))
        call('effect_add', clipId=r['clipId'], effect='avfilter.lut3d', params={'av.file': lut, 'av.interp': 'tetrahedral'})
        extras = ['grade']
        # fill the frame: the transform effect keeps the source's aspect inside its rectangle, so a rectangle of the
        # frame's shape scaled about the centre by the aspect mismatch crops exactly what the renderer crops
        src = clips[s['clip']]
        true_aspect = src['width'] * float(s.get('squeeze') or 1.0) / src['height']
        f = max(true_aspect / canvas_aspect, canvas_aspect / true_aspect)
        if f > 1.002:
            w, h = cw * f, ch * f
            rect = '0=%d %d %d %d 1' % (round((cw - w) / 2), round((ch - h) / 2), round(w), round(h))
            call('effect_add', clipId=r['clipId'], effect='qtblend', params={'rect': rect})
            extras.append('fill x%.3f' % f)
        gain = s.get('audio_gain_db')
        if not a.no_audio_gain:
            aid = audio_partner(r['clipId'], r['position'], bin_id[s['clip']])
            if aid is None:
                extras.append('NO AUDIO PART FOUND')
            else:
                level = -100.0 if gain is None else float(gain)
                call('effect_add', clipId=aid, effect='volume', params={'level': '0=%.2f' % level})
                extras.append('audio %s dB' % ('muted' if gain is None else '%+.1f' % level))
        print('segment %2d %s frames %d-%d at %d (clip id %d, %d frames) + %s' % (s['n'], s['clip'], fin, fout, r['position'], r['clipId'], r['duration'], ', '.join(extras)))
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
