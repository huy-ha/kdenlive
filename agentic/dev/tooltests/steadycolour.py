#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The steady white balance for auto-white-balance footage (agentic/autoedit/wbsteady.py, src/agent/README.md section 14).

    steadycolour.py --socket S --out DIR      (a fresh instance; synthetic media only)
    steadycolour.py --out DIR --offline       (the measurement and the export filter only, no application)

1. The measurement (wbsteady.py selftest): a known drift and jump inside a take are held to the take's reference
   within 0.02 log2 (p90), a lamp reaching part of the frame and a whole-frame change of light while the camera's
   Kelvin tag never moved are left alone, a fixed white balance gets nothing, the cross-clip match recovers a known
   camera difference within 0.02.
2. The library pass the arrival runs (solve_library): synthetic cached frames (JPEG, one per second) and a Sony-style
   metadata track (Kelvin change) -> a track whose correction holds the injected drift within 0.03 (JPEG noise), the
   other shot of the same light matched to the hero, a take with a constant Kelvin and a lamp left alone.
3. Export (render.py's filters): ffmpeg's colorlevels driven by the sendcmd script gives the same code values as
   apply_code (what the cards' and scopes' frames get) within 1/255.
4. The set-up line: "Kept the colour steady across the shots" with grade.steady as its undo / redo.
5. In the application: grade.set with a wb_track puts the "steady" colorlevels effect IN FRONT of the LUT; the frame the
   viewer renders (MLT, quality full) moves by what the track says (checked against colorsci through the same LUT,
   within 3/255) and does not move where the track is 0; the LUT file is shared with the same grade without a track;
   grade.steady off / on and setup.state follow; grade.remove_base takes it off with the base and grade.apply_base
   brings it back; grade.remove removes it with the grade; the colour card's frames carry their time.
Exit code 0 when every check passed.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
AUTOEDIT = os.path.normpath(os.path.join(HERE, '..', '..', 'autoedit'))
FIXTURES = os.path.normpath(os.path.join(HERE, '..', '..', '..', 'src', 'agent', 'qml', 'dev', 'fixtures', 'ingest-setup'))
sys.path.insert(0, AUTOEDIT)
sys.path.insert(0, HERE)
import numpy as np  # noqa: E402
import wbsteady as ws  # noqa: E402

FAILS = []


def check(cond, what, detail=''):
    print(('PASS ' if cond else 'FAIL ') + what + (('  -- %s' % (detail,)) if detail != '' else ''), flush=True)
    if not cond:
        FAILS.append(what)


def ffmpeg_bin():
    for p in (os.environ.get('FFMPEG'), '/opt/homebrew/bin/ffmpeg', os.path.expanduser('~/CraftRoot/bin/ffmpeg')):
        if p and os.path.exists(p):
            return p
    return 'ffmpeg'


def part1():
    r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'wbsteady.py'), 'selftest'], capture_output=True, text=True)
    print(r.stdout.strip())
    check(r.returncode == 0, 'measurement self-test (drift, jump, real light change, fixed WB, cross-clip)', r.stdout.strip().splitlines()[-1] if r.stdout else r.stderr[-300:])


def write_clip(root, cid, frames, kelvin, auto=True, packets_per_s=695.0):
    from PIL import Image
    d = os.path.join(root, 'frames_log', cid)
    os.makedirs(d, exist_ok=True)
    for i, f in enumerate(frames):
        Image.fromarray((np.clip(f, 0, 1) * 255 + 0.5).astype(np.uint8)).save(os.path.join(d, '%05d.jpg' % (i + 1)), quality=95)
    dur = float(len(frames))
    series = {'wb_mode': [[0, 'auto' if auto else 'preset']], 'wb_kelvin': [[int(t * packets_per_s), k] for t, k in kelvin]}
    os.makedirs(os.path.join(root, 'rtmd'), exist_ok=True)
    json.dump({'clip': cid, 'packets': int(dur * packets_per_s), 'series': series}, open(os.path.join(root, 'rtmd', cid + '.json'), 'w'))
    return {'id': cid, 'facts': {'log': {'gamma': 'S-Log3'}, 'duration_s': dur, 'video': {'fps': 23.976},
                                 'camera': {'settings': {'wb_mode': 'auto' if auto else 'preset'}}},
            'frames': {'dir': 'frames_log/' + cid, 'count': len(frames), 'step_s': 1.0},
            'analysis': {'rtmd': {'path': 'rtmd/%s.json' % cid}}, 'grade': {'params': {}}}


def part2(out):
    root = os.path.join(out, 'lib')

    def drift(t):                      # the camera's AWB: steady, a slow move 8..14 s, steady again
        f = min(max((t - 8) / 6.0, 0.0), 1.0)
        return 0.15 * f, -0.246 * f
    a = ws.synth_take(30, drift, seed=11)
    # the same light, framed differently, camera 0.10 / -0.164 warmer all through (its Kelvin tag says 3000, the hero's 4000 after its move)
    b = ws.synth_take(20, lambda t: (0.25, -0.41), seed=11)
    b = [f[:, ::-1] for f in b]

    def lamp(t, img):
        if t >= 6:
            img[:, :100, 0] *= 2.0 ** 0.4
            img[:, :100, 2] *= 2.0 ** -0.5
        return img
    c = ws.synth_take(16, None, lamp, seed=12)
    lib = {'clips': [write_clip(root, 'A001', a, [(0, 5000), (11.0, 4000)]),
                     write_clip(root, 'A002', b, [(0, 3000)]),
                     write_clip(root, 'A003', c, [(0, 5000)])]}
    tracks, report = ws.solve_library(lib, root, [['A001', 'A002'], ['A003']])
    print('\n'.join('   ' + x for x in report))
    tr = tracks.get('A001')
    check(tr is not None, 'the drifting take gets a track', sorted(tracks))
    if tr:
        ref = drift(tr['ref_s'])
        err = [max(abs(drift(t)[0] + ws.track_at(tr, t)[0] - tr['match'][0] - ref[0]),
                   abs(drift(t)[1] + ws.track_at(tr, t)[1] - tr['match'][1] - ref[1])) for t in range(30)]
        check(np.percentile(err, 90) < 0.03 and max(err) < 0.06, 'the drift is held to the reference through JPEG frames (p90 < 0.03, max < 0.06 log2)',
              'p90 %.4f max %.4f, %d keyframes' % (np.percentile(err, 90), max(err), len(tr['t'])))
    tb = tracks.get('A002')
    # A001 (30 frames) is the hero; its reference holds the post-move state (0.15, -0.246) -> A002 needs (-0.10, +0.164)
    if tb and tr:
        hero_state = drift(tr['ref_s'])
        want = (hero_state[0] - 0.25, hero_state[1] + 0.41)
        got = tb['match']
        check(abs(got[0] - want[0]) < 0.03 and abs(got[1] - want[1]) < 0.04, 'the other shot of the same light is brought to the hero (within 0.03 / 0.04)',
              'got %s want %+.3f %+.3f' % (got, want[0], want[1]))
    else:
        check(False, 'the other shot of the same light is brought to the hero', sorted(tracks))
    check('A003' not in tracks, 'a lamp in a take whose Kelvin never changed is left alone', tracks.get('A003', {}).get('r'))
    return tracks


def part3(out):
    tr = {'t': [0, 1, 2], 'r': [0, 0.4, 0.4], 'b': [0, -0.3, -0.3], 'on': True, 'v': 1}
    cmd = os.path.join(out, 'steady.cmd')
    open(cmd, 'w').write(ws.sendcmd_script(tr, 0, 2.5))
    code = np.array([0.30, 0.42, 0.55])
    hexc = '0x%02x%02x%02x' % tuple(int(round(v * 255)) for v in code)
    r = subprocess.run([ffmpeg_bin(), '-v', 'error', '-f', 'lavfi', '-i', 'color=c=%s:s=32x32:d=2.5:r=24' % hexc,
                        '-vf', 'format=gbrp16le,sendcmd=f=%s,%s,format=rgb48le' % (cmd, ws.levels_filter(tr, 0)), '-f', 'rawvideo', '-'],
                       capture_output=True)
    a = np.frombuffer(r.stdout, '<u2').reshape(-1, 32, 32, 3) / 65535.0 if r.returncode == 0 else None
    if a is None:
        check(False, 'export filter runs', r.stderr[-300:])
        return
    worst = 0.0
    for fi, t in ((0, 0.0), (12, 0.5), (48, 2.0)):
        src = np.round(code * 255) / 255
        want = ws.apply_code(src[None, :], tr, t)[0]
        worst = max(worst, float(np.abs(a[fi, 5, 5] - want).max()))
    check(worst < 1.0 / 255, 'export (colorlevels + sendcmd) equals apply_code within 1/255', '%.5f' % worst)


def part4():
    sys.path.insert(0, FIXTURES)
    try:
        import make_fixtures as mf
        src = open(mf.__file__).read()
    except Exception as e:  # noqa: BLE001
        check(False, 'set-up line builder importable', e)
        return
    check('"tool": "grade.steady", "args": {"on": False}' in src, 'the set-up line undoes with grade.steady')
    prompt = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'src', 'agent', 'prompts', 'editor_system.md')).read()
    check('grade.steady {on:true}' in prompt and 'grade.steady {on:false}' in prompt,
          'the editor knows the chat words for it ("keep the colour steady", "leave the colour as shot")')
    import re
    said = {}
    for across in (True, False):
        p = mf.setup_payload({'documents': []}, {'clips': []}, docs=[], applied={
            'lens': [], 'look': [], 'levels': [], 'cuts': [], 'steady': [{'document': 'd1', 'clip': 'C1', 'n': 1, 'across': across}]})
        said[across] = re.findall(r'Kept the colour[^"]*', json.dumps(p))
    check(said[True] == ['Kept the colour steady across the shots'] and said[False] == ['Kept the colour steady within each shot'],
          'the set-up line says what was done: across the shots only when shots were brought together', said)


class Ed:
    def __init__(self, path):
        from scenario import Editor
        self.e = Editor(path)

    def ok(self, tool, args=None, actor='user'):
        return self.e.ok(tool, args or {})


def frame_px(ed, sid, pos, out, name):
    p = os.path.join(out, name)
    ed.ok('monitor.frame', {'sequence': sid, 'position': pos, 'width': 320, 'quality': 'full', 'path': p})
    from PIL import Image
    im = np.asarray(Image.open(p).convert('RGB'), np.float64) / 255.0
    h, w = im.shape[:2]
    return im[h // 2 - 20:h // 2 + 20, w // 2 - 20:w // 2 + 20].reshape(-1, 3).mean(0)


def part5(sock, out):
    import colorsci as cs
    from scenario import Editor
    ed = Editor(sock)
    clip = os.path.join(out, 'grey.mov')
    if not os.path.exists(clip):
        # a flat log-like grey (code ~0.42 when decoded full range): the colour of the frame is all there is to read
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0x6b6b6b:s=640x360:rate=24000/1001:d=6',
                        '-c:v', 'prores_ks', '-profile:v', '3', '-pix_fmt', 'yuv422p10le', '-color_range', 'pc', clip], check=True)
    ed.ok('project.create', {'width': 640, 'height': 360, 'fps': '24000/1001', 'discard': True})
    ed.ok('library.import', {'paths': [clip], 'timeoutMs': 120000})
    items = ed.ok('library.list', {'limit': 50}).get('clips') or []
    bin_id = [str(i['bin']) for i in items if i.get('type') != 'Timeline'][0]
    seq = ed.ok('sequence.create', {'name': 'steady test', 'videoTracks': 1, 'audioTracks': 0})
    sid = seq.get('uuid') or seq.get('sequence')
    ed.ok('sequence.append', {'sequence': sid, 'items': [{'binId': bin_id, 'in': 24, 'out': 119}]})     # in point 1 s
    got = ed.ok('sequence.get', {'sequence': sid})
    cid = [c for c in got['clips'] if str(c.get('track', '')).upper().startswith('V')][0]['id']
    target = {'sequence': sid, 'clipId': cid}
    raw = frame_px(ed, sid, 10, out, 'raw.png')                       # the log picture as the LUT will see it
    base = {'exposure': 0.0}
    track = {'v': 1, 'on': True, 't': [1.0, 2.0, 3.0, 5.0], 'r': [0.0, 0.0, 0.6, 0.6], 'b': [0.0, 0.0, -0.5, -0.5]}
    plain = ed.ok('grade.set', dict(target, grade=base))['graded'][0]['lut']
    res = ed.ok('grade.set', dict(target, grade=dict(base, wb_track=track)))
    check(res['graded'][0]['lut'] == plain, 'the table is shared with the same grade without a track (one bake)', os.path.basename(res['graded'][0]['lut']))
    st = ed.ok('grade.get', target)['grades'][0]
    check((st.get('steady') or {}).get('on') is True and st['steady'].get('before_lut') is True,
          'the steady effect is on and in front of the LUT', st.get('steady'))
    check(st.get('grade', {}).get('wb_track', {}).get('t') == track['t'], 'grade.get reports the track in the grade data')
    # source 1.0 s = clip start (sequence frame 0): correction 0; source 4.0 s (sequence frame 72): +0.6 / -0.5 stops
    a0 = frame_px(ed, sid, 2, out, 'a0.png')
    a1 = frame_px(ed, sid, 72, out, 'a1.png')
    pred0 = np.clip(cs.grade_transform(raw[None, :], base)[0], 0, 1)
    pred1 = np.clip(cs.grade_transform(ws.apply_code(raw[None, :], track, 4.0), base)[0], 0, 1)
    check(np.abs(a0 - pred0).max() < 3 / 255.0, 'where the track is 0 the picture is the base grade alone (3/255)', '%s vs %s' % (a0.round(3), pred0.round(3)))
    check(np.abs(a1 - pred1).max() < 3 / 255.0 and a1[0] - a0[0] > 0.02 and a0[2] - a1[2] > 0.02,
          'the viewer applies the track in front of the LUT, as colorsci predicts (3/255)', '%s vs %s' % (a1.round(3), pred1.round(3)))
    # the fast frames (cards, trim strip, the assistant's looks) apply the same track
    def fast_px(pos, name):
        p = os.path.join(out, name)
        r = ed.ok('monitor.frame', {'sequence': sid, 'position': pos, 'width': 320, 'quality': 'fast', 'path': p})
        from PIL import Image
        im = np.asarray(Image.open(p).convert('RGB'), np.float64) / 255.0
        h, w = im.shape[:2]
        return im[h // 2 - 20:h // 2 + 20, w // 2 - 20:w // 2 + 20].reshape(-1, 3).mean(0), r
    f0, r0 = fast_px(2, 'f0.png')
    f1, _ = fast_px(72, 'f1.png')
    check(np.abs((f1 - f0) - (a1 - a0)).max() < 4 / 255.0 and f1[0] - f0[0] > 0.02,
          'the fast frames move with the track as the viewer does (4/255)', '%s vs %s (%s)' % ((f1 - f0).round(3), (a1 - a0).round(3),
                                                                                           {k: v for k, v in r0.items() if k != 'image'} if isinstance(r0, dict) else ''))
    # off / on, and the set-up state
    s0 = ed.ok('setup.state').get('steady')
    check(s0 == {'on': 1, 'off': 0}, 'setup.state counts the shot kept steady', s0)
    ed.ok('grade.steady', {'on': False})
    off = frame_px(ed, sid, 72, out, 'off.png')
    check(np.abs(off - a0).max() < 3 / 255.0 and ed.ok('setup.state').get('steady') == {'on': 0, 'off': 1},
          'grade.steady off: the picture is the base alone and the set-up line reads undone')
    ed.ok('grade.steady', {'on': True})
    check(ed.ok('setup.state').get('steady') == {'on': 1, 'off': 0}, 'grade.steady on brings it back')
    # merge keeps the track; the artist's own white balance works on top
    ed.ok('grade.set', dict(target, grade={'temp': 5}, merge=True))
    st = ed.ok('grade.get', target)['grades'][0]
    check(st['grade'].get('wb_track', {}).get('r') == track['r'] and (st.get('steady') or {}).get('on') is True,
          'a merge (the colour card) keeps the steady white balance under the artist\'s change')
    # saved and opened again: the effect, its keyframes and the picture are the same
    doc = os.path.join(out, 'steady.kdenlive')
    ed.ok('project.save', {'path': doc})
    ed.ok('project.open', {'path': doc, 'discard': True})
    seqs = [q for q in ed.ok('sequence.list').get('sequences', []) if q.get('name') == 'steady test']
    if seqs:
        sid = seqs[0].get('uuid')
        got = ed.ok('sequence.get', {'sequence': sid})
        cid = [c for c in got['clips'] if str(c.get('track', '')).upper().startswith('V')][0]['id']
        target = {'sequence': sid, 'clipId': cid}
    st = ed.ok('grade.get', target)['grades'][0]
    a2 = frame_px(ed, sid, 72, out, 'reopened.png')
    check((st.get('steady') or {}).get('on') is True and np.abs(a2 - frame_px(ed, sid, 72, out, 'x.png')).max() < 1e-9
          and abs(a2[0] - a1[0]) < 0.06 and a2[0] - frame_px(ed, sid, 2, out, 'y.png')[0] > 0.02,
          'saved and opened again, the steady white balance is still there and still moves the picture', st.get('steady'))
    ed.ok('grade.remove_base')
    s1 = ed.ok('setup.state').get('steady')
    ed.ok('grade.apply_base')
    s2 = ed.ok('setup.state').get('steady')
    check(s1 == {'on': 0, 'off': 1} and s2 == {'on': 1, 'off': 0}, 'the steady white balance goes off and on with the technical base', '%s %s' % (s1, s2))
    ed.ok('grade.steady', {'on': False})
    ed.ok('grade.remove_base')
    ed.ok('grade.apply_base')
    check(ed.ok('setup.state').get('steady') == {'on': 0, 'off': 1}, 'switched off by the artist, it stays off when the base comes back')
    ed.ok('grade.steady', {'on': True})
    ed.ok('grade.set', dict(target, grade={'exposure': 0.2}))
    st = ed.ok('grade.get', target)['grades'][0]
    check((st.get('steady') or {}).get('on') is True and st['grade'].get('wb_track', {}).get('r') == track['r'],
          'a new grade that does not name it keeps the measured steady white balance (technical)', st.get('steady'))
    ed.ok('grade.set', dict(target, grade={'exposure': 0.0, 'wb_track': {}}))
    st = ed.ok('grade.get', target)['grades'][0]
    check('steady' not in st and 'wb_track' not in st.get('grade', {}), 'wb_track {} takes the steady effect away', st.get('steady'))
    # the assistant changes the colour only inside a version: grade.steady (and the base switches) as the editor agent
    # outside any task is refused; inside a version they change the version's cut, never the artist's own
    ed.ok('grade.set', dict(target, grade=dict(base, wb_track=track)))
    agent = {'actor': 'agent', 'role': 'editor'}
    for tool, args in (('grade.steady', {'on': False}), ('grade.remove_base', {}), ('grade.apply_base', {})):
        r = ed.call(tool, args, ctx=agent)
        err = str(r.get('error') or '')
        check(not r.get('ok') and ('version' in err or 'proposal' in err), '%s as the editor agent outside a version is refused' % tool,
              err[:120] or r)
    check(ed.ok('setup.state').get('steady') == {'on': 1, 'off': 0}, 'the artist\'s cut is untouched by the refused calls')
    try:
        pr = ed.ok('proposal.begin', {'sequence': sid, 'request': 'steady probe'})
        pid = pr['proposalId']
        r = ed.ok('grade.steady', {'on': False}, dict(agent, taskId='t-steady', proposalId=pid))
        orig = ed.ok('grade.get', target)['grades'][0]
        check(r.get('changed') == 1 and (orig.get('steady') or {}).get('on') is True,
              'inside a version grade.steady changes the version only (the artist\'s cut keeps it on)', '%s / %s' % (r, orig.get('steady')))
        ed.ok('proposal.discard', {'id': pid})
    except Exception as e:  # noqa: BLE001
        check(False, 'inside a version grade.steady changes the version only', str(e)[:200])
    ed.ok('grade.remove', target)
    st = ed.ok('grade.get', target)['grades'][0]
    check('steady' not in st and not st.get('graded'), 'grade.remove removes it with the grade')


def part7_offline():
    """[nightpipe] the set-up card: the hold line (grade.hold undo / redo) and the "lift it" offer, never applied."""
    sys.path.insert(0, FIXTURES)
    import make_fixtures as mf
    import exposurehold
    p = mf.setup_payload({'documents': []}, {'clips': []}, docs=[], applied={
        'lens': [], 'look': [], 'levels': [], 'cuts': [], 'steady': [],
        'hold': [{'document': 'd1', 'clip': 'C1', 'n': 1}, {'document': 'd1', 'clip': 'C2', 'n': 2}],
        'offers': [{'document': 'd1', 'kind': 'lift', 'sequence': 'S', 'clip': 'C1', 'clipIds': [3], 'from': 0.1, 'to': 1.2}]})
    hold = [i for i in p['items'] if i.get('kind') == 'hold']
    want = exposurehold.sentence(2).rstrip('.')
    check(len(hold) == 1 and hold[0]['text'] == want and hold[0]['undo'] == {'tool': 'grade.hold', 'args': {'on': False}},
          'set-up line: "Kept the brightness steady in N shots ..." with grade.hold as its undo', hold)
    rows = [r for g in p['groups'] if g['id'] == 'offers' for r in g['rows']]
    ok = (len(rows) == 1 and rows[0]['control']['checked'] is False and
          rows[0]['control']['on']['args']['steps'][0]['args']['grade'] == {'exposure': 1.2} and
          rows[0]['control']['off']['args']['steps'][0]['args']['grade'] == {'exposure': 0.1})
    check(ok, 'the "lift it" offer is a row the artist can switch on, off by default (not applied)', rows)
    shown = ' '.join(str(rows[0].get(k, '')) for k in ('label', 'value', 'why')) + ' ' + rows[0]['control']['onValue'] if rows else ''
    check(rows and not any(w in shown.lower() for w in ('stop', 'iso', 'gain', 'exposure', 'log', 'lut')),
          'the offer is said in film words', shown)
    nofs = mf.setup_payload({'documents': []}, {'clips': []}, docs=[], applied={'lens': [], 'look': [], 'levels': [], 'cuts': []})
    check(not any(g['id'] == 'offers' for g in nofs['groups']) and not any(i.get('kind') == 'hold' for i in nofs['items']),
          'no hold line and no offer when nothing was held or offered')


def part7(sock, out):
    """[nightpipe] the exposure hold in the application: its own effect in front of the LUT, the table shared, the viewer
    and the fast frames brighten by the hold, grade.hold off / on, setup.state, grade.remove."""
    import colorsci as cs
    from scenario import Editor
    ed = Editor(sock)
    clip = os.path.join(out, 'grey.mov')
    if not os.path.exists(clip):
        subprocess.run([ffmpeg_bin(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0x6b6b6b:s=640x360:rate=24000/1001:d=6',
                        '-c:v', 'prores_ks', '-profile:v', '3', '-pix_fmt', 'yuv422p10le', '-color_range', 'pc', clip], check=True)
    ed.ok('project.create', {'width': 640, 'height': 360, 'fps': '24000/1001', 'discard': True})
    ed.ok('library.import', {'paths': [clip], 'timeoutMs': 120000})
    items = ed.ok('library.list', {'limit': 50}).get('clips') or []
    bin_id = [str(i['bin']) for i in items if i.get('type') != 'Timeline'][0]
    seq = ed.ok('sequence.create', {'name': 'hold test', 'videoTracks': 1, 'audioTracks': 0})
    sid = seq.get('uuid') or seq.get('sequence')
    ed.ok('sequence.append', {'sequence': sid, 'items': [{'binId': bin_id, 'in': 24, 'out': 119}]})
    got = ed.ok('sequence.get', {'sequence': sid})
    cid = [c for c in got['clips'] if str(c.get('track', '')).upper().startswith('V')][0]['id']
    target = {'sequence': sid, 'clipId': cid}
    raw = frame_px(ed, sid, 10, out, 'hraw.png')
    base = {'exposure': 0.0}
    hold = {'v': 1, 'on': True, 't': [1.0, 2.0, 2.04, 5.0], 'e': [0.0, 0.0, 1.0, 1.0], 'changes': [], 'range': [0.0, 1.0]}
    plain = ed.ok('grade.set', dict(target, grade=base))['graded'][0]['lut']
    res = ed.ok('grade.set', dict(target, grade=dict(base, exposure_hold=hold, light_change={'fade': [3.0, 4.0], 'after': {'exposure': 0.2}})))
    check(res['graded'][0]['lut'] == plain, 'hold: the table is shared with the same grade without hold / light change', os.path.basename(res['graded'][0]['lut']))
    st = ed.ok('grade.get', target)['grades'][0]
    check((st.get('hold') or {}).get('on') is True and st['hold'].get('before_lut') is True, 'hold: its effect is on and in front of the LUT', st.get('hold'))
    # a later grade without them keeps them (technical, measured on arrival)
    ed.ok('grade.set', dict(target, grade={'exposure': 0.0, 'saturation': 1.0}))
    st = ed.ok('grade.get', target)['grades'][0]
    check(st['grade'].get('exposure_hold', {}).get('e') == hold['e'] and 'light_change' in st['grade'],
          'hold: a new grade keeps exposure_hold and light_change unless it names them')
    a0 = frame_px(ed, sid, 2, out, 'h0.png')
    a1 = frame_px(ed, sid, 72, out, 'h1.png')
    pred1 = np.clip(cs.grade_transform(np.clip(raw[None, :] + ws.STOP_CODE * 1.0, 0, 1), {'exposure': 0.0, 'saturation': 1.0})[0], 0, 1)
    check(np.abs(a1 - pred1).max() < 4 / 255.0 and (a1 - a0).mean() > 0.03,
          'hold: the viewer brightens by the hold where it is +1 stop, as colorsci predicts (4/255)', '%s vs %s (at 0: %s)' % (a1.round(3), pred1.round(3), a0.round(3)))
    p = os.path.join(out, 'hf0.png'); ed.ok('monitor.frame', {'sequence': sid, 'position': 2, 'width': 320, 'quality': 'fast', 'path': p})
    q = os.path.join(out, 'hf1.png'); ed.ok('monitor.frame', {'sequence': sid, 'position': 72, 'width': 320, 'quality': 'fast', 'path': q})
    from PIL import Image
    f0 = np.asarray(Image.open(p).convert('RGB'), np.float64).mean((0, 1)) / 255
    f1 = np.asarray(Image.open(q).convert('RGB'), np.float64).mean((0, 1)) / 255
    check(np.abs((f1 - f0) - (a1 - a0)).max() < 5 / 255.0, 'hold: the fast frames (cards) brighten with it as the viewer does (5/255)',
          '%s vs %s' % ((f1 - f0).round(3), (a1 - a0).round(3)))
    check(ed.ok('setup.state').get('hold') == {'on': 1, 'off': 0}, 'hold: setup.state counts the shot', ed.ok('setup.state').get('hold'))
    ed.ok('grade.hold', {'on': False})
    off = frame_px(ed, sid, 72, out, 'hoff.png')
    check(np.abs(off - a0).max() < 3 / 255.0 and ed.ok('setup.state').get('hold') == {'on': 0, 'off': 1},
          'hold: grade.hold off shows the shot as the camera exposed it and the line reads undone')
    ed.ok('grade.hold', {'on': True})
    check(ed.ok('setup.state').get('hold') == {'on': 1, 'off': 0}, 'hold: grade.hold on brings it back')
    ed.ok('grade.set', dict(target, grade={'exposure': 0.0, 'exposure_hold': {}, 'light_change': {}}))
    st = ed.ok('grade.get', target)['grades'][0]
    check('hold' not in st and 'exposure_hold' not in st.get('grade', {}) and 'light_change' not in st.get('grade', {}),
          'hold: {} takes it away', st.get('hold'))
    ed.ok('grade.set', dict(target, grade=dict(base, exposure_hold=hold)))
    ed.ok('grade.remove', target)
    st = ed.ok('grade.get', target)['grades'][0]
    check('hold' not in st and not st.get('graded'), 'hold: grade.remove removes it with the grade')


def part6(out):
    """render.py end to end (the export): a short cut of one grey shot with a track; frames before and after the move
    are what colorsci predicts through apply_code (within 4/255 after the 10-bit encode)."""
    import colorsci as cs
    d = os.path.join(out, 'render')
    os.makedirs(d, exist_ok=True)
    src = os.path.join(d, 'grey.mov')
    ff = ffmpeg_bin()
    subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0x6b6b6b:s=640x360:rate=24000/1001:d=6',
                    '-f', 'lavfi', '-i', 'sine=f=440:d=6', '-shortest', '-c:v', 'prores_ks', '-profile:v', '3',
                    '-pix_fmt', 'yuv422p10le', '-color_range', 'pc', '-c:a', 'pcm_s16le', src], check=True)
    os.makedirs(os.path.join(d, 'cache'), exist_ok=True)
    json.dump([{'clip': 'G1', 'duration_s': 6.0, 'width': 640, 'height': 360, 'camera_settings_at_start': {}, 'source_path': src}],
              open(os.path.join(d, 'cache', 'clips.json'), 'w'))
    track = {'v': 1, 'on': True, 't': [1.0, 2.0, 3.0, 5.0], 'r': [0.0, 0.0, 0.6, 0.6], 'b': [0.0, 0.0, -0.5, -0.5]}
    base = {'exposure': 0.0}
    json.dump({'version': 2, 'grades': {'G1': dict(base, wb_track=track)}}, open(os.path.join(d, 'grades.json'), 'w'))
    json.dump({'title': 'steady', 'segments': [{'clip': 'G1', 'in_s': 1.0, 'out_s': 5.0}]}, open(os.path.join(d, 'edl.json'), 'w'))
    r = subprocess.run([sys.executable, os.path.join(AUTOEDIT, 'render.py'), os.path.join(d, 'edl.json'), '--cache', os.path.join(d, 'cache'),
                        '--grades', os.path.join(d, 'grades.json'), '--out', d, '--half', '--codec', 'prores', '--no-qc',
                        '--denoise', 'off', '--headroom', 'off', '--loudness', 'off'], capture_output=True, text=True)
    mov = os.path.join(d, 'cut_half.mov')
    check(r.returncode == 0 and os.path.exists(mov), 'render.py exports a cut with a steady white balance', r.stderr[-400:])
    if not os.path.exists(mov):
        return
    raw = np.array([[0x6b / 255.0] * 3])
    seen = []
    for t_cut, t_src in ((0.3, 1.3), (2.8, 3.8)):
        png = os.path.join(d, 'f%.1f.png' % t_cut)
        subprocess.run([ff, '-v', 'error', '-y', '-ss', '%.3f' % t_cut, '-i', mov, '-frames:v', '1', '-vf',
                        'scale=in_color_matrix=bt709:in_range=tv:out_range=pc,format=rgb24', png], check=True)
        from PIL import Image
        got = np.asarray(Image.open(png).convert('RGB'), np.float64)[200:300, 400:500].reshape(-1, 3).mean(0) / 255.0
        want = np.clip(cs.grade_transform(ws.apply_code(raw, track, t_src), base)[0], 0, 1)
        check(np.abs(got - want).max() < 5 / 255.0, 'the export at source %.1f s is the grade through the track (5/255)' % t_src,
              '%s vs %s' % (got.round(3), want.round(3)))
        seen.append((got, want))
    if len(seen) == 2:
        dg, dw = seen[1][0] - seen[0][0], seen[1][1] - seen[0][1]
        check(np.abs(dg - dw).max() < 3 / 255.0 and dg[0] > 0.05 and dg[2] < -0.05,
              'the export moves with the track as colorsci predicts (3/255)', '%s vs %s' % (dg.round(3), dw.round(3)))
    shutil.rmtree(d, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--socket')
    ap.add_argument('--out', required=True)
    ap.add_argument('--offline', action='store_true')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    part1()
    part2(out)
    part3(out)
    part4()
    part6(out)
    part7_offline()
    if not a.offline:
        if not a.socket:
            check(False, '--socket is needed for the application part (or --offline)')
        else:
            part5(a.socket, out)
            part7(a.socket, out)
    print('%d failed' % len(FAILS))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
