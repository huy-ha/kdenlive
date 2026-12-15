#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Correctness items found by a colourist on two shoots (December 2026), each folded into the pipeline, each checked here.

  python3 agentic/dev/tooltests/foldcorrect.py --out DIR [--only a,b] [--footage DIR] [--tool PATH/gradeexport]

Synthetic or generated material only, except the 'real' checks: they take --footage (a folder of camera files) and are
skipped (not failed) when it is absent. Writes OUT/foldcorrect.json; exit code = number of failed checks.

  gain        rtmd gain is a signed number (655.36 - x read unsigned is -x dB); old libraries are read signed too
  clip        a take under the camera's base ISO clips lower on the S-Log3 code; the solver expects it there
  track       item 16/24: the exposure hold comes from the record AND every frame (exposuretrack): on a synthetic take
              whose record flips by 1/3-stop rounding, the record-only hold's largest 3-frame step is > 0.25 stop and the
              shipped track's < 0.12; ingest's path (colour.perframe + rtmd_record) on a generated video file ships the
              picture-based track and never a record-only one (no measurement: no hold, with a note)
  flare       item 17: a veil switching on (sun into the lens) is told from an exposure step
  rotation    item 29: ingest and the exporter agree on a flagged file: both obey the flag (a phone filming upright
              needs it), the native exporter (which cannot turn a picture) hands such a take to the ffmpeg chain; a flag
              declared wrong (options ignore_rotation) is obeyed by neither; the flag is read into the facts
  white       item 42/43: the file's white is measured through the grade and headroom (never 1.0); unclipped camera values
              taken to within 3 % of it are reported; item 33: a technical highlights lift survives a recipe look's
              technical base
  steady      item 20/21: 'already steady' for locked-off takes (shares as measured on C0089 / C0090 / C0080), a verdict
              of what the crop buys at the asked budget, the rolling-shutter threshold scaled with the frame rate (the
              same movement at 59.94p is fitted), and the self-check on the exporter's files by band-passed tremor
              (synthetic shaken / steadied clips)
  plan        items 18/38/14: a held take plans an exact gain with two tables on the native engine (--tool or
              KDL_GRADEEXPORT; skipped without), the node mix with the recipe look's Highlights per pixel on the ffmpeg
              chain, and old baked tables are evicted beyond the budget
  gain        item 18/28: the exporter's exact per-frame gain: shaper tables against the grade's exact math at several
              hold exposures (mean < 0.8 ten-bit codes; the 8-LUT node mix is measured alongside); the clip pin is
              monotonic; a held take plans one gain track with two tables on the native engine
"""
import argparse
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AUTOEDIT = os.path.abspath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTOEDIT)

import numpy as np  # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append({'check': name, 'ok': bool(ok), 'detail': detail})
    print('%s  %s  %s' % ('PASS' if ok else 'FAIL', name, detail), flush=True)


# ------------------------------------------------------------------------------------------------------------- gain
def t_gain(a):
    from ingest import probe
    import exposurehold as EH
    # the camera's two bytes for -12 dB (-1200 = 0xFB50) and -1 dB, +14 dB
    for raw, want in ((b'\xfb\x50', -12.0), (b'\xff\x9c', -1.0), (b'\x05\x78', 14.0)):
        got = probe.decode_rtmd({0x810a: raw}).get('gain_db')
        check('gain: field %s reads %+.2f dB' % (raw.hex(), want), got == want, 'got %r' % got)
    check('gain: an old library value 643.36 is -12 dB', probe.signed_gain(643.36) == -12.0, repr(probe.signed_gain(643.36)))
    # a take whose gain steps 0 -> -1 -> -2 dB (as C0097): the hold stays within a few stops (was -108.7 .. +0.7)
    fps, ppf, nfr = 24000 / 1001.0, 29, 480
    s = {'gain_db': [[0, 0.0], [160 * ppf, 654.36], [320 * ppf, 653.36]], 'shutter_s': [[0, 1 / 48.0]]}
    h = EH.hold_track(s, nfr * ppf, nfr / fps, fps)
    check('gain: hold of a -1 / -2 dB take stays small', h is not None and max(abs(x) for x in h['range']) < 0.5,
          'range %s' % (h and h['range']))


# ------------------------------------------------------------------------------------------------------------- clip
def t_clip(a):
    import grade
    import colorsci as cs
    check('clip: ISO 160 (-12 dB) is 2 stops under base', abs(grade.stops_below_base(-12.0) - 1.993) < 0.01, '%.3f' % grade.stops_below_base(-12.0))
    check('clip: an unsigned old value counts the same', abs(grade.stops_below_base(643.36) - grade.stops_below_base(-12.0)) < 1e-9)
    e = grade.expected_clip_code(0.8824, -12.0)
    check('clip: expected clip code at ISO 160 near the measured 0.727 (8-bit cache)', abs(e - 0.727) < 0.01, '%.4f' % e)
    check('clip: at or above base nothing changes', grade.expected_clip_code(0.8824, 14.0) == 0.8824)
    check('clip: scene_white below 0.5 is a valid grade (a low clip pushed through a dark exposure)',
          not cs.validate_grade({'version': 2, 'scene_white': 0.3})[0].get('_errors'))


# ------------------------------------------------------------------------------------------------------------ track
def _synth_video(path, frames, w=192, h=108):
    import subprocess
    k = w // 96
    raw = b''.join((np.repeat(np.repeat(f.reshape(54, 96, 3), k, 0), k, 1) * 65535).astype('<u2').tobytes() for f in frames)
    r = subprocess.run([_ffmpeg(), '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-s', '%dx%d' % (w, h), '-r', '60000/1001',
                        '-i', '-', '-c:v', 'prores_ks', '-profile:v', '3', '-pix_fmt', 'yuv422p10le', '-color_range', 'pc', path],
                       input=raw, capture_output=True)
    if r.returncode:
        raise RuntimeError(r.stderr.decode()[-400:])


def _ffmpeg():
    for c in (os.environ.get('KDL_FFMPEG'), os.path.expanduser('~/CraftRoot/bin/ffmpeg'), 'ffmpeg'):
        if c and (os.path.exists(c) or c == 'ffmpeg'):
            return c


def t_track(a):
    import exposuretrack as ET
    fps = 60000 / 1001.0
    frames, rec, true = ET.synth(fps=fps)
    M = ET.measure_frames(frames)
    S = ET.solve(rec, M, fps)
    c = S['check']
    check('track: record-only hold jumps at the rounding flips (synthetic)', c['record_only_max3'] > 0.25, str(c))
    check('track: the picture-based track does not', c['held_max3'] < 0.12, str(c))
    check('track: the check refuses a track worse than as shot', not ET.check_ok({'as_shot_max3': 0.03, 'held_max3': 0.39}))
    # ingest's path on a generated file: an rtmd record whose f-number flips by rounding
    from ingest import colour
    root = os.path.join(a.out, 'lib')
    os.makedirs(os.path.join(root, 'rtmd'), exist_ok=True)
    src = os.path.join(a.out, 'synth.mov')
    _synth_video(src, frames)
    ppf = 1
    fnum = 2.0 ** (-rec / 2.0) * 1.4                     # level = -2 log2(f): the record's rounded levels as f-numbers
    series = {'f_number': [[i * ppf, round(float(v), 4)] for i, v in enumerate(fnum)], 'shutter_s': [[0, 1 / 120.0]], 'gain_db': [[0, 0.0]]}
    json.dump({'clip': 'S1', 'packets': len(frames) * ppf, 'series': series}, open(os.path.join(root, 'rtmd', 'S1.json'), 'w'))
    clip = {'id': 'S1', 'source': {'path': src}, 'facts': {'duration_s': len(frames) / fps, 'video': {'fps': fps}},
            'analysis': {'rtmd': {'path': 'rtmd/S1.json', 'packets': len(frames) * ppf}}}
    rr = colour.rtmd_record(clip, root)
    check('track: without the per-frame measurement ingest ships no hold', rr and rr['hold'] is None and rr.get('hold_note'), str(rr and rr.get('hold_note')))
    pf = colour.perframe(clip, root, _ffmpeg(), hw=False)
    clip['analysis']['perframe'] = pf
    rr = colour.rtmd_record(clip, root)
    h = rr and rr['hold']
    check('track: ingest measures every frame of a take whose record moved', pf.get('frames') == len(frames), str(pf))
    check('track: ingest ships the picture-based track (v2, one point per frame)', bool(h) and h['v'] == 2 and len(h['e']) == len(frames)
          and h['basis'].startswith('camera record + measured'), str(h and {k: h[k] for k in ('v', 'basis', 'range', 'check')}))
    st = colour.refresh_hold({'frame_times': [0.0, 5.0, 9.0], 'exposure_hold': {'v': 1, 'e': [9.0]}}, clip, root)
    check('track: statistics taken before the measurement get the picture-based hold at solve time',
          st['exposure_hold'] is h or (st['exposure_hold'] and st['exposure_hold']['v'] == 2 and len(st['hold_e']) == 3), str(st.get('hold_e')))
    check('track: its check on the generated file (held < record-only)', bool(h) and h['check']['held_max3'] < 0.12 < h['check']['record_only_max3'],
          str(h and h['check']))


def t_flare(a):
    import exposuretrack as ET
    fps = 60000 / 1001.0
    frames, rec, true = ET.synth(fps=fps)
    M = ET.measure_frames(frames)
    ev = ET.find_events(M, fps)
    kinds = {e['frame']: e['kind'] for e in ev}
    check('flare: the veil at frame 450 is light, not exposure', any(abs(k - 450) <= 3 and v == 'light' for k, v in kinds.items()), str(kinds))
    check('flare: the 1.5-stop iris ramp at frame 300 is exposure', any(295 <= k <= 325 and v == 'exposure' for k, v in kinds.items()), str(kinds))


def t_exactgain(a):
    import colorsci as cs
    import exposurehold as EH
    import fastexport as fx
    g0 = {'version': 2, 'gamma': 'S-Log3', 'gamut': 'S-Gamut3.Cine', 'black': [0.012, 0.012, 0.012], 'exposure': -0.5,
          'neutral': [0.0, -0.02], 'saturation': 1.1, 'scene_white': 5.9, 'clip_code': 0.8824}
    hi = 3.7
    rng = np.random.default_rng(0)
    lin = 2.0 ** rng.uniform(-9, 4.2, (30000, 1)) * rng.uniform(.8, 1.2, (30000, 3))
    code = np.clip(cs.linear_to_slog3(lin), 0, 0.95)
    sh = {'eps': fx.GAIN_EPS, 'u0': math.log2(fx.GAIN_EPS * 0.05), 'u1': math.log2(float(cs.slog3_to_linear(1.0)) * 2 ** hi + fx.GAIN_EPS)}
    tabs = []
    for k in (0, 1):
        with cs.fixed_clip_desat(float(k)):
            tabs.append(cs.grade_transform(fx.shaper_codes(sh, g0['black']), g0))
    N = fx.GAIN_LUT
    wd = cs._smoothstep(0.8824 - 0.12, 0.8824, cs.clip_norm(code))
    nodes = np.linspace(hi, 0.0, 8)
    worst, worst_mix = 0.0, 0.0
    for e in (0.0, 0.4, 1.2, 2.2, 3.0, 3.7):
        ge = dict(g0, exposure=g0['exposure'] + e, black=[b * 2 ** -e for b in g0['black']])
        ex = cs.grade_transform(code, ge) * 1023
        l = cs.slog3_to_linear(code) * 2.0 ** e - np.array(g0['black'])
        u = np.clip((np.log2(np.maximum(l + sh['eps'], sh['eps'] * 0.05)) - sh['u0']) / (sh['u1'] - sh['u0']), 0, 1)
        o = ((1 - wd[:, None]) * cs.apply_lut_tetrahedral(u, tabs[0], N) + wd[:, None] * cs.apply_lut_tetrahedral(u, tabs[1], N)) * 1023
        worst = max(worst, float(np.abs(o - ex).mean()))
        w = EH._bracket(list(nodes), e)
        mix = sum(wi * cs.apply_lut_tetrahedral(code, cs.bake_lut(dict(g0, exposure=g0['exposure'] + float(x), black=[b * 2 ** -float(x) for b in g0['black']]), 65), 65)
                  for wi, x in zip(w, nodes) if wi) * 1023
        worst_mix = max(worst_mix, float(np.abs(mix - ex).mean()))
    check('gain: shaper tables within 0.8 ten-bit codes (mean) of the exact grade at every hold exposure', worst < 0.8,
          'worst mean %.2f (8-LUT node mix: %.2f)' % (worst, worst_mix))
    # the pin, in the kernel's arithmetic: a darkening gain keeps the clip, monotonic in the camera code
    c = np.linspace(0.6, 0.95, 400)
    lo_, hi_ = 0.8824 - fx.GAIN_PIN, 0.8824
    lin1 = cs.slog3_to_linear(c)
    for gm in (0.25, 0.7):
        lg = lin1 * gm
        w = cs._smoothstep(lo_, hi_, c)
        out = lg + w * (lin1 - lg)
        check('gain: the clip pin is monotonic at gain %.2f and keeps the clip' % gm, bool(np.all(np.diff(out) >= -1e-12)) and abs(out[-1] - lin1[-1]) < 1e-9)


def t_rotation(a):
    import subprocess
    import fastexport as fx
    from ingest import media, probe
    src = os.path.join(a.out, 'rot.mov')
    base = os.path.join(a.out, 'rot0.mov')
    # top half white, bottom half black, 10-bit 4:2:2 (the native path's format); flagged as rotated 180 degrees
    r = subprocess.run([_ffmpeg(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=black:s=320x184:d=1,drawbox=x=0:y=0:w=320:h=92:color=white:t=fill',
                        '-c:v', 'prores_ks', '-pix_fmt', 'yuv422p10le', base], capture_output=True)
    r2 = subprocess.run([_ffmpeg(), '-v', 'error', '-y', '-display_rotation', '180', '-i', base, '-c', 'copy', src], capture_output=True)
    if r.returncode or r2.returncode:
        check('rotation: test file', False, (r.stderr + r2.stderr).decode()[-300:])
        return
    info = probe.ffprobe(_ffmpeg().replace('ffmpeg', 'ffprobe'), src)
    v = [s_ for s_ in info['streams'] if s_.get('codec_type') == 'video'][0]
    check('rotation: the flag is read into the facts', probe._rotation(v) == 180, str(probe._rotation(v)))
    os.makedirs(os.path.join(a.out, 'thumbs'), exist_ok=True)
    media.thumbnail(_ffmpeg(), src, a.out, 'thumbs/rot.jpg', 1.0, 160, 92, at=0.5)
    raw = subprocess.run([_ffmpeg(), '-v', 'error', '-i', os.path.join(a.out, 'thumbs', 'rot.jpg'), '-vf', 'format=gray', '-f', 'rawvideo', '-'],
                         capture_output=True).stdout
    img = np.frombuffer(raw, np.uint8).reshape(92, 160).astype(float)
    check('rotation: ingest obeys the flag (picture turned: bottom white)', img[52:].mean() > 200 and img[:40].mean() < 50,
          'top %.0f bottom %.0f' % (img[:40].mean(), img[52:].mean()))
    real_probe = fx.probe
    fx.probe = lambda path: dict(real_probe(path), color_range='pc')
    try:
        g = {'version': 2, 'gamma': 'S-Log3', 'gamut': 'S-Gamut3.Cine'}
        p = fx.plan_clip(src, g, options={'work': os.path.join(a.out, 'work')})
        check('rotation: the exporter turns a flagged take like ingest (ffmpeg chain, never the native path that ignores the flag)',
              p.engine == 'ffmpeg' and any('rotation flag' in x for x in p.reasons), str(p.reasons))
        p2 = fx.plan_clip(src, g, options={'work': os.path.join(a.out, 'work'), 'ignore_rotation': True})
        check('rotation: a flag declared wrong is not obeyed by the exporter', not any('rotation flag' in x for x in p2.reasons), str(p2.reasons))
    finally:
        fx.probe = real_probe


def t_white(a):
    import checks
    import recipe
    g = {'version': 2, 'gamma': 'S-Log3', 'gamut': 'S-Gamut3.Cine', 'exposure': 0.0, 'neutral': [0.0, 0.0], 'clip_code': 0.8824}
    w = checks.file_white(g)
    check('white: the file white is under 1.0 (headroom)', 0.95 < w < 0.99, '%.4f' % w)
    rng = np.random.default_rng(3)
    import colorsci as cs
    skin = cs.linear_to_slog3(np.full((4000, 3), 1.0) * np.array([1.0, 0.8, 0.65]) * rng.uniform(0.9, 1.1, (4000, 1)))
    dark = cs.linear_to_slog3(np.full((20000, 3), 0.05) * rng.uniform(0.5, 1.5, (20000, 1)))
    code = np.concatenate([skin, dark])
    calm = checks.near_white(code, g)
    hot = checks.near_white(code, dict(g, exposure=2.5))
    check('white: skin 2 stops over grey under a normal grade is not flagged', calm['warn'] is None, str(calm))
    check('white: the same skin pushed 2.5 stops is flagged, with its distance to the clip', bool(hot['warn']) and hot['stops_under_clip'] > 1.5, str(hot))
    tb = recipe.technical_base({'highlights': 0.8, 'technical': ['highlights'], 'contrast': 1.3})
    check('white: a technical highlights lift stays under a recipe look; creative trims go', tb['highlights'] == 0.8 and tb['contrast'] == 1.0, str(tb))


def t_steady(a):
    import steady
    lock = {'steady': 0.9444, 'mild': 0.0556, 'shaky': 0.0, 'heavy': 0.0}
    bump = {'steady': 0.875, 'mild': 0.0, 'shaky': 0.125, 'heavy': 0.0}
    walk = {'steady': 0.0, 'mild': 0.2432, 'shaky': 0.1622, 'heavy': 0.5946}
    check('steady: a locked-off take is already steady (leave it)', steady.verdict_of(lock) == 'already steady' and steady.verdict_of(bump) == 'already steady')
    check('steady: a hand-held walk is not', steady.verdict_of(walk) == 'too shaky')
    gw = steady.gain_words(1.58, 1.46, 7.0)
    check('steady: 1.58 -> 1.46 at 7 % is "no measurable gain"', gw['budgetVerdict'] == 'no measurable gain', str(gw))
    check('steady: 0.234 -> 0.172 at 4 % is "a small gain"', steady.gain_words(0.234, 0.172, 4)['budgetVerdict'] == 'a small gain')
    # rolling shutter: the same sideways shake filmed at 23.976 and 59.94 fps
    for fps in (24000 / 1001.0, 60000 / 1001.0):
        n = int(fps * 10)
        t = np.arange(n) / fps
        x = 0.004 * np.sin(2 * np.pi * 2.5 * t) + 0.002 * np.sin(2 * np.pi * 5.3 * t)
        P = np.zeros((n, 3))
        P[:, 0] = x
        v = steady.velocity(x)
        acc = np.diff(v, prepend=v[0])
        skew = 0.5 * 0.6 * acc + np.random.default_rng(1).normal(0, 2e-6, n)
        r = steady.readout(P, skew, None, fps)
        check('steady: rolling shutter fitted at %.2f fps' % fps, r['used'] and abs(r['readout'] - 0.6) < 0.1, str(r))
    # self-check on files: a textured picture shaken by 0.6 % of the width, and the same shaken by 0.1 %
    import subprocess
    rng = np.random.default_rng(2)
    tex = (rng.random((240, 400)) * 255).astype(np.uint8)
    from scipy.ndimage import gaussian_filter, shift as nshift
    tex = gaussian_filter(tex.astype(float), 1.5)
    fps = 24.0
    paths = []
    for amp in (0.006, 0.001):
        frames = []
        for i in range(96):
            dx = amp * 400 * math.sin(2 * math.pi * 4 * i / fps)
            fr = nshift(tex, (0, dx), order=1, mode='nearest')[20:200, 40:360]
            frames.append(np.clip(fr, 0, 255).astype(np.uint8))
        pth = os.path.join(a.out, 'shake_%g.mov' % amp)
        rr = subprocess.run([_ffmpeg(), '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'gray', '-s', '320x180', '-r', '24', '-i', '-',
                             '-c:v', 'libx264', '-qp', '10', '-pix_fmt', 'yuv420p', pth], input=b''.join(f.tobytes() for f in frames), capture_output=True)
        paths.append(pth)
    c = steady.self_check(paths[0], paths[1:], fps, 16 / 9.0, [0.1], [1.0])
    check('steady: the self-check sees the smaller shake on the files', c['ok'] and c['after'][0] < 0.5 * c['before'], str(c))


def t_plan(a):
    import exposuretrack as ET
    import fastexport as fx
    fps = 60000 / 1001.0
    frames, rec, true = ET.synth(nfr=120, fps=fps)
    src = os.path.join(a.out, 'plan.mov')
    _synth_video(src, frames, 384, 216)
    real_probe = fx.probe
    fx.probe = lambda path: dict(real_probe(path), color_range='pc')    # the test file is tagged video range by the encoder
    e = list(np.linspace(0, 1.5, 120))
    hold = {'v': 2, 'on': True, 't': [i / fps for i in range(120)], 'e': e, 'range': [0.0, 1.5], 'reference': 0.0}
    g = {'version': 2, 'gamma': 'S-Log3', 'gamut': 'S-Gamut3.Cine', 'exposure': -0.3, 'black': [0.01] * 3, 'exposure_hold': hold}
    look = {'name': 'photo', 'type': 'recipe', 'version': 1, 'strength': 1.0, 'recipe': {'highlights': -40.0},
            'spatial': {'local_highlights': {'amount': -0.4, 'radius': 0.0208, 'eps': 0.001}}}
    work = os.path.join(a.out, 'work')
    p = fx.plan_clip(src, g, options={'engine': 'ffmpeg', 'work': work})
    check('plan: ffmpeg chain keeps the node mix for a hold', p.gains is None and p.wb_nodes >= 3, 'nodes %d' % p.wb_nodes)
    p2 = fx.plan_clip(src, g, look=look, options={'engine': 'ffmpeg', 'work': work})
    check('plan: a held take under a recipe look on the ffmpeg chain gets Highlights per pixel (item 38)',
          getattr(p2, 'highlights_per_pixel', False) and 'guided=' not in p2.chain, p2.chain[:160])
    p3 = fx.plan_clip(src, dict(g, exposure_hold=None), look=look, options={'engine': 'ffmpeg', 'work': work})
    check('plan: without a hold the area-wise step stays', 'guided=' in p3.chain)
    lk2 = fx.per_pixel_highlights(look)
    check('plan: the per-pixel form of a recipe look has no area-wise step', lk2 and 'spatial' not in lk2 and lk2['recipe'] == look['recipe'])
    tool = a.tool or os.environ.get('KDL_GRADEEXPORT')
    if tool and os.path.exists(tool):
        os.environ['KDL_GRADEEXPORT'] = tool
        fx._NATIVE.clear()
        p = fx.plan_clip(src, g, options={'work': work})
        luts = fx._bake(p, work, {})
        cfg = fx.metal_config(p, luts)
        check('plan: native engine plans the exact gain (one track, two shaper tables)', p.engine == 'metal' and p.gains and len(luts) == 2
              and len(cfg['gains']) >= p.frames and abs(cfg['gains'][-3] - e[-1]) < 0.05, '%s %s' % (p.engine, p.reasons))
    else:
        check('plan: native engine (skipped: no --tool)', True, 'skipped')
    d = os.path.join(a.out, 'luts')
    os.makedirs(d, exist_ok=True)
    for i in range(6):
        with open(os.path.join(d, 'x%d.cube' % i), 'wb') as f:
            f.write(b'0' * 1000)
        os.utime(os.path.join(d, 'x%d.cube' % i), (1000 + i, 1000 + i))
    gone = fx.evict_luts(d, keep=[os.path.join(d, 'x0.cube')], budget_gb=3500 / 1e9)
    left = sorted(os.listdir(d))
    fx.probe = real_probe
    check('plan: old tables evicted beyond the budget, the ones in use kept', gone == 3 and left == ['x0.cube', 'x4.cube', 'x5.cube'], str(left))


TESTS = {'plan': t_plan, 'steady': t_steady, 'white': t_white, 'rotation': t_rotation, 'gain': t_gain, 'clip': t_clip, 'track': t_track, 'flare': t_flare, 'exactgain': t_exactgain}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--only', default='')
    ap.add_argument('--footage', default=os.environ.get('KDL_FOOTAGE', ''))
    ap.add_argument('--tool', default='')
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    only = [x for x in a.only.split(',') if x]
    for name, fn in TESTS.items():
        if only and name not in only:
            continue
        try:
            fn(a)
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            check('%s: raised' % name, False, repr(e)[:300])
    json.dump(RESULTS, open(os.path.join(a.out, 'foldcorrect.json'), 'w'), indent=1)
    bad = sum(1 for r in RESULTS if not r['ok'])
    print('%d checks, %d failed' % (len(RESULTS), bad))
    return bad


if __name__ == '__main__':
    sys.exit(main())
