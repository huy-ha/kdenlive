#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Automatic, shot-consistent base grade.

  grade.py measure  CACHE OUT [--faces JSONL]     per-clip scene-referred statistics -> OUT/stats.json
  grade.py solve    CACHE OUT                     per-shoot consensus exposure / white balance -> OUT/grades.json
  grade.py bake     CACHE OUT [--size 33]         one .cube per clip -> OUT/luts/<clip>.cube
  grade.py sheets   CACHE OUT                     review sheets (log | ungraded | graded) -> OUT/sheets/
  grade.py all      CACHE OUT [--faces JSONL]

CACHE is the analysis cache (clips.json, frames_log/<clip>/NNNNN.jpg at one frame per second).

How the solve works (everything in scene-linear light, see colorsci.py):
  1. Black point: the darkest half percent of each channel is taken as veiling flare / haze and partly subtracted.
  2. Exposure, per clip: the offset that puts diffuse highlights and the median where a display rendering wants them,
     never brightening by more than half a stop.
  3. Exposure, per shoot: the camera's own exposure settings (aperture, shutter, ISO from the metadata track) say how
     much light each clip received relative to its neighbours. Clips shot in the same light must be rendered with
     the same absolute scene luminance, so the per-clip estimates are replaced by one consensus per lighting group
     plus the exact exposure-value differences. Clips without lens data keep their own estimate.
  4. White balance, per shoot: a robust estimate of the residual cast on near-neutral surfaces. With a fixed camera
     preset every clip gets the same (small) correction; with auto white balance, clip-to-clip drift is evened out.
  5. Skin: where faces were detected, skin chromaticity and luminance are matched across the shoot's clips.
"""
import argparse
import datetime
import json
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import colorsci as cs  # noqa: E402

FFMPEG = '/opt/homebrew/bin/ffmpeg'
W, H = 480, 270
NEAR_CLIP_CODE = 0.865      # S-Log3 code value above which the a6500 sensor is at or near saturation

# solver constants (stops relative to 18 % grey unless stated)
T35 = -0.80                 # where the 35th percentile should render: the middle of everything but the brightest third, so that a
                            # bright sky or back-light does not drag the subject down (equals a median near -0.55 in even light)
Q_FLOOR = -1.45             # highlights are never protected at the price of a 35th percentile below this
H_MAX = 3.8                 # diffuse highlights (95th percentile of unclipped pixels) should not render above this (about 86 % on the display)
H_HARD = 4.4                # per-clip ceiling for the same percentile after shot matching
E_BRIGHTEN_MAX = 0.5        # never brighten by more than this
E_MIN = -3.2
MATCH_DOWN = 0.8            # within a camera set-up: how far a brighter-than-typical clip is pulled towards its own estimate
MATCH_UP = 0.3              # ... and how far a darker-than-typical clip is lifted (dark shots in the same light stay darker)
FLARE_FLOOR = 0.06          # real scene content is assumed to reach at least 4 stops below the median (6 %); only light above that is veil
FLARE_STRENGTH = 0.8        # fraction of the excess veil that is subtracted
FLARE_MAX = 0.12            # never subtract more than this much linear light
SHADOW_P25 = -1.9           # lower quartile darker than this (after exposure) gets a shadow lift ...
SHADOW_GAIN, SHADOW_MAX = 0.6, 0.9   # ... of this many stops per stop of shortfall, at most SHADOW_MAX
WB_ALPHA_PRESET = 0.35      # share of the shoot's residual cast that is removed when the camera used a fixed preset
WB_ALPHA_AUTO = 0.7         # ... with auto white balance and a small cast
WB_ALPHA_AMBIENCE = 0.45    # ... with auto white balance and a strong cast (warm practicals: that is the mood, keep most of it)
WB_BETA = 0.4               # share of a clip's deviation from its shoot that is removed (auto white balance, well-supported estimates)
WB_CLIP_DEV_MAX = 0.08      # log2 units
WB_MAX = 0.35
SKIN_CHROMA_GAIN, SKIN_CHROMA_MAX = 0.4, 0.06
SKIN_LEVEL_GAIN, SKIN_LEVEL_MAX = 0.5, 0.35
SESSION_GAP_S = 2 * 3600


def load_frames(frames_dir, n_frames):
    step = 1 if n_frames <= 14 else (2 if n_frames <= 60 else 3)
    cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-framerate', '1', '-i', os.path.join(frames_dir, '%05d.jpg'),
           '-vf', "select='not(mod(n,%d))',scale=%d:%d:flags=area" % (step, W, H), '-fps_mode', 'passthrough', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-']
    raw = subprocess.run(cmd, capture_output=True).stdout
    n = len(raw) // (W * H * 3)
    return np.frombuffer(raw[:n * W * H * 3], np.uint8).reshape(n, H, W, 3), step


def robust_neutral(work, stops, clipped):
    """Mean-shift estimate of the chromaticity of near-neutral surfaces: (log2 R/G, log2 B/G, support)."""
    ok = (stops > -3.5) & (stops < 3.0) & (~clipped) & (work.min(-1) > 1e-4)
    if ok.sum() < 500:
        return 0.0, 0.0, 0.0
    px = work[ok]
    a = np.log2(px[:, 0] / px[:, 1])
    b = np.log2(px[:, 2] / px[:, 1])
    ca, cb, sigma = 0.0, 0.0, 0.18
    support = 0.0
    for _ in range(6):
        w = np.exp(-((a - ca) ** 2 + (b - cb) ** 2) / (2 * sigma * sigma))
        sw = w.sum()
        if sw < 50:
            break
        ca, cb = float((w * a).sum() / sw), float((w * b).sum() / sw)
        support = float((w > 0.5).mean())
    return ca, cb, support


def skin_stats(frames_code, frame_indices, faces_by_file, black, m_cam):
    """Median skin chromaticity / luminance inside detected face boxes (scene-linear working space)."""
    samples = []
    for k, idx in enumerate(frame_indices):
        faces = faces_by_file.get('%05d.jpg' % (idx + 1), [])
        for f in faces:
            x, y, w, h = f['box']
            if w * h < 0.004 or f.get('conf', 0) < 0.3:
                continue
            x0, x1 = int((x + 0.25 * w) * W), int((x + 0.75 * w) * W)
            y0, y1 = int((y + 0.30 * h) * H), int((y + 0.80 * h) * H)
            x0, x1, y0, y1 = max(x0, 0), min(x1, W), max(y0, 0), min(y1, H)
            if x1 - x0 < 3 or y1 - y0 < 3:
                continue
            code = frames_code[k, y0:y1, x0:x1].reshape(-1, 3).astype(np.float64) / 255.0
            lin = (cs.slog3_to_linear(code) - black) @ m_cam.T
            lum = lin @ cs.LUMA_WORK
            good = (lin.min(-1) > 1e-4) & (lin[:, 0] > lin[:, 1]) & (lin[:, 1] > lin[:, 2] * 0.9) & (code.max(-1) < NEAR_CLIP_CODE) & (lum > 0.18 * 2.0 ** -2.5)
            if good.sum() < 8:
                continue
            lin, lum = lin[good], lum[good]
            samples.append((float(np.median(np.log2(lin[:, 0] / lin[:, 1]))), float(np.median(np.log2(lin[:, 2] / lin[:, 1]))),
                            float(np.median(np.log2(lum / 0.18))), float(w * h)))
    if len(samples) < 2:
        return None
    s = np.array(samples)
    return {'rg': float(np.median(s[:, 0])), 'bg': float(np.median(s[:, 1])), 'stops': float(np.median(s[:, 2])), 'n': len(samples),
            'area': float(np.median(s[:, 3]))}


def measure_clip(rec, faces):
    frames, step = load_frames(rec['frames_log_dir'], rec['n_cached_frames'])
    if len(frames) == 0:
        return None
    gamma_gamut = (rec['camera_settings_at_start'].get('gamma') or 'S-Gamut3/S-Log3')
    gamut = 'S-Gamut3.Cine' if 'Cine' in gamma_gamut else 'S-Gamut3'
    m_cam = cs.conversion_matrix(gamut, cs.WORKING)
    code = frames.astype(np.float64) / 255.0
    lin_cam = cs.slog3_to_linear(code)
    # black point / veiling flare: darkest half percent per channel (frames are already area-averaged, which tames noise)
    veil = np.array([np.percentile(lin_cam[..., c], 0.5) for c in range(3)])
    mid = np.array([np.percentile(lin_cam[..., c], 50) for c in range(3)])
    # a scene always has something darker than 6 % of its median; darkest pixels well above that mean veiling flare or haze
    black = np.clip((veil - FLARE_FLOOR * mid) * FLARE_STRENGTH, 0.0, FLARE_MAX)
    work = (lin_cam - black) @ m_cam.T
    lum = np.maximum(work @ cs.LUMA_WORK, 1e-5)
    stops = np.log2(lum / 0.18)
    clipped = code.max(-1) >= NEAR_CLIP_CODE
    pct = {('p%g' % p).replace('.', '_'): float(np.percentile(stops, p)) for p in (0.5, 1, 5, 25, 35, 50, 75, 90, 95, 98, 99, 99.9)}
    unclipped = stops[~clipped] if (~clipped).sum() > 1000 else stops
    for q in (50, 90, 95):
        pct['p%du' % q] = float(np.percentile(unclipped, q))   # light sources and blown areas excluded
    per_frame_median = [float(np.median(s)) for s in stops]
    rg, bg, support = robust_neutral(work, stops, clipped)
    idx = [i * step for i in range(len(frames))]
    skin = skin_stats(frames, idx, faces.get(rec['clip'], {}), black, m_cam) if faces else None
    cset = rec['camera_settings_at_start']
    ev = None
    if cset.get('f_number') and cset.get('shutter_s') and cset.get('iso'):
        ev = float(np.log2(cset['f_number'] ** 2 / cset['shutter_s']) - np.log2(cset['iso'] / 100.0))
    return {
        'clip': rec['clip'], 'gamut': gamut, 'frames_measured': int(len(frames)),
        'veil': [float(v) for v in veil], 'black': [float(v) for v in black],
        'stops': pct, 'clip_frac': float(clipped.mean()),
        'median_drift': float(max(per_frame_median) - min(per_frame_median)),
        'neutral': {'rg': rg, 'bg': bg, 'support': support},
        'skin': skin,
        'ev100': ev, 'iso': cset.get('iso'), 'shutter': cset.get('shutter'), 'f_number': cset.get('f_number'),
        'awb': cset.get('awb_mode'), 'settings_changed': rec.get('camera_settings_changed_during_clip', []),
    }


def load_faces(path):
    faces = {}
    if not path or not os.path.exists(path):
        return faces
    for line in open(path):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get('faces'):
            faces.setdefault(d['clip'], {})[d['file']] = d['faces']
    return faces


def sessions_of(clips):
    """Group clips into shoots by the idle gap between the end of one clip and the start of the next."""
    def start(r):
        return datetime.datetime.fromisoformat(r['creation_time_utc_container'].replace('Z', '+00:00'))
    ordered = sorted(clips, key=start)
    groups, prev_end = [], None
    for r in ordered:
        s = start(r)
        if prev_end is None or (s - prev_end).total_seconds() > SESSION_GAP_S:
            groups.append([])
        groups[-1].append(r['clip'])
        prev_end = s + datetime.timedelta(seconds=r['duration_s'])
    return groups


def own_exposure(st):
    """Exposure offset a clip would get on its own: 35th percentile at T35, unless that leaves diffuse highlights too hot, in
    which case go darker, but never below Q_FLOOR (light sources and back-light are allowed to clip)."""
    p = st['stops']
    e = min(T35 - p['p35'], max(H_MAX - p['p95u'], Q_FLOOR - p['p35']))
    return float(np.clip(e, E_MIN, E_BRIGHTEN_MAX))


def setups_of(sts):
    """Runs of consecutive clips recorded with identical exposure settings: the same light can be assumed within a run
    (a variable ND filter or a lens change shows up as a change of settings or of lens data)."""
    runs, prev = [], None
    for s in sts:
        key = (s['iso'], s['shutter'], s['f_number'])
        if key != prev:
            runs.append([])
        runs[-1].append(s)
        prev = key
    return runs


def solve(stats, sessions):
    grades = {}
    report = []
    for si, members in enumerate(sessions):
        sts = [stats[c] for c in members if c in stats]
        if not sts:
            continue
        own = {s['clip']: own_exposure(s) for s in sts}
        exposure = {}
        notes = {s['clip']: [] for s in sts}
        # --- exposure: one base per camera set-up, asymmetric adaptation to the clip, highlight ceiling
        shoot_base = float(np.median(list(own.values())))
        for run in setups_of(sts):
            base = float(np.median([own[s['clip']] for s in run])) if len(run) > 1 else 0.5 * (own[run[0]['clip']] + shoot_base)
            for s in run:
                c = s['clip']
                d = own[c] - base
                e = base + (MATCH_DOWN * max(d, -1.5) if d < 0 else MATCH_UP * min(d, 1.0))
                ceiling = max(H_HARD - s['stops']['p95u'], Q_FLOOR - s['stops']['p35'])
                if e > ceiling:
                    e = ceiling
                    notes[c].append('held down to keep diffuse highlights')
                exposure[c] = float(np.clip(e, E_MIN, E_BRIGHTEN_MAX))
                notes[c].append('set-up of %d clip(s) (ISO %s, %s, %s): base %+.2f, own %+.2f' % (
                    len(run), s['iso'], s['shutter'], ('f/%.1f' % s['f_number']) if s['f_number'] else 'no lens data', base, own[c]))
        # --- white balance
        w = np.array([max(s['neutral']['support'], 1e-3) * s['frames_measured'] for s in sts])
        rg = np.array([s['neutral']['rg'] for s in sts])
        bg = np.array([s['neutral']['bg'] for s in sts])

        def wmedian(v):
            o = np.argsort(v)
            cw = np.cumsum(w[o])
            return float(v[o][np.searchsorted(cw, cw[-1] / 2.0)])
        n_rg, n_bg = wmedian(rg), wmedian(bg)
        auto = any(s['awb'] == 'Automatic' for s in sts)
        cast = float(np.hypot(n_rg, n_bg))
        if auto:
            alpha = WB_ALPHA_AUTO + (WB_ALPHA_AMBIENCE - WB_ALPHA_AUTO) * float(np.clip((cast - 0.1) / 0.2, 0.0, 1.0))
        else:
            alpha = WB_ALPHA_PRESET
        neutral = {}
        for s in sts:
            c = s['clip']
            d_rg = d_bg = 0.0
            if auto and s['neutral']['support'] > 0.3:
                d_rg = WB_BETA * float(np.clip(s['neutral']['rg'] - n_rg, -WB_CLIP_DEV_MAX, WB_CLIP_DEV_MAX))
                d_bg = WB_BETA * float(np.clip(s['neutral']['bg'] - n_bg, -WB_CLIP_DEV_MAX, WB_CLIP_DEV_MAX))
            neutral[c] = [float(np.clip(alpha * n_rg + d_rg, -WB_MAX, WB_MAX)), float(np.clip(alpha * n_bg + d_bg, -WB_MAX, WB_MAX))]
        # --- skin matching across the shoot (after the corrections above)
        skins = [s for s in sts if s['skin'] and s['skin']['n'] >= 3]
        if len(skins) >= 2:
            def corrected(s):
                c = s['clip']
                return (s['skin']['rg'] - neutral[c][0], s['skin']['bg'] - neutral[c][1], s['skin']['stops'] + exposure[c])
            vals = np.array([corrected(s) for s in skins])
            target = np.median(vals, axis=0)
            for s, v in zip(skins, vals):
                c = s['clip']
                neutral[c][0] += SKIN_CHROMA_GAIN * float(np.clip(v[0] - target[0], -SKIN_CHROMA_MAX, SKIN_CHROMA_MAX))
                neutral[c][1] += SKIN_CHROMA_GAIN * float(np.clip(v[1] - target[1], -SKIN_CHROMA_MAX, SKIN_CHROMA_MAX))
                exposure[c] += SKIN_LEVEL_GAIN * float(np.clip(target[2] - v[2], -SKIN_LEVEL_MAX, SKIN_LEVEL_MAX))
                notes[c].append('skin matched to the shoot (level %+.2f -> target %+.2f)' % (v[2], target[2]))
            # keep faces in a sensible range on the display: about 0 to +1 stop over mid grey
            level = float(np.median([s['skin']['stops'] + exposure[s['clip']] for s in skins]))
            shift = float(np.clip(np.clip(level, -0.1, 1.0) - level, -0.5, 0.5))
            if abs(shift) > 0.05:
                for s in sts:
                    exposure[s['clip']] += shift
                report.append('shoot %d: all clips shifted %+.2f stops to bring skin (median %+.2f) into range' % (si + 1, shift, level))
        for s in sts:
            c = s['clip']
            grades[c] = {'gamma': 'S-Log3', 'gamut': s['gamut'], 'black': s['black'], 'exposure': round(exposure[c], 3),
                         'neutral': [round(neutral[c][0], 4), round(neutral[c][1], 4)], 'contrast': 1.0, 'saturation': 1.0,
                         # only for bright scenes that had to be brought down (back-light); night and dim interiors keep their shadows
                         'shadows': round(float(np.clip(SHADOW_GAIN * (SHADOW_P25 - (s['stops']['p25'] + exposure[c])), 0.0, SHADOW_MAX)
                                                * np.clip((-exposure[c] - 0.5) / 1.5, 0.0, 1.0)), 3),
                         'session': si + 1, 'own_exposure': round(own[c], 3), 'notes': notes[c]}
        report.append('shoot %d (%s..%s): %d clips, white balance %s (cast %.2f, removing %.0f%%), shoot neutral rg %+.3f bg %+.3f, exposure %+.2f..%+.2f'
                      % (si + 1, members[0], members[-1], len(sts), 'auto' if auto else 'preset', cast, alpha * 100, n_rg, n_bg,
                         min(exposure.values()), max(exposure.values())))
    return grades, report


def cmd_measure(a):
    clips = json.load(open(os.path.join(a.cache, 'clips.json')))
    faces = load_faces(a.faces)
    stats = {}
    for rec in clips:
        st = measure_clip(rec, faces)
        if st:
            stats[rec['clip']] = st
            p = st['stops']
            print('%s veil %.3f p50 %+.2f p95 %+.2f p99.9 %+.2f clip %.3f neutral %+.3f %+.3f (%.2f) skin %s ev %s' % (
                rec['clip'], max(st['veil']), p['p50'], p['p95'], p['p99_9'], st['clip_frac'], st['neutral']['rg'], st['neutral']['bg'],
                st['neutral']['support'], ('%+.2f' % st['skin']['stops']) if st['skin'] else '-', ('%.1f' % st['ev100']) if st['ev100'] is not None else '-'), flush=True)
    os.makedirs(a.out, exist_ok=True)
    json.dump({'stats': stats, 'sessions': sessions_of(clips)}, open(os.path.join(a.out, 'stats.json'), 'w'), indent=1)


def cmd_solve(a):
    d = json.load(open(os.path.join(a.out, 'stats.json')))
    grades, report = solve(d['stats'], d['sessions'])
    json.dump({'grades': grades, 'sessions': d['sessions'], 'report': report}, open(os.path.join(a.out, 'grades.json'), 'w'), indent=1)
    print('\n'.join(report))
    for c in sorted(grades):
        g = grades[c]
        print('%s s%d exp %+.2f (own %+.2f) neutral %+.3f %+.3f black %.3f  %s' % (c, g['session'], g['exposure'], g['own_exposure'], g['neutral'][0],
                                                                                 g['neutral'][1], max(g['black']), '; '.join(g['notes'])))


def cmd_bake(a):
    d = json.load(open(os.path.join(a.out, 'grades.json')))
    os.makedirs(os.path.join(a.out, 'luts'), exist_ok=True)
    for c, g in sorted(d['grades'].items()):
        cs.write_cube(os.path.join(a.out, 'luts', '%s.cube' % c), cs.bake_lut(g, a.size), a.size, title='%s auto grade' % c)
    print('baked %d LUTs (%d^3) into %s' % (len(d['grades']), a.size, os.path.join(a.out, 'luts')))


def cmd_sheets(a):
    clips = {r['clip']: r for r in json.load(open(os.path.join(a.cache, 'clips.json')))}
    d = json.load(open(os.path.join(a.out, 'grades.json')))
    sq = set(a.squeezed.split(',')) if a.squeezed else set()
    tmp = os.path.join(a.out, 'sheets', '_tmp')
    os.makedirs(tmp, exist_ok=True)
    preview_lut = os.path.join(a.cache, 'lut', 'slog3_sgamut3_to_rec709_preview.cube')
    for si, members in enumerate(d['sessions']):
        graded_cells, compare_cells = [], []
        for c in members:
            if c not in d['grades']:
                continue
            n = clips[c]['n_cached_frames']
            src = os.path.join(clips[c]['frames_log_dir'], '%05d.jpg' % max(1, (n + 1) // 2))
            wide = 512 if c in sq else 320
            lut = os.path.join(a.out, 'luts', '%s.cube' % c)
            g = d['grades'][c]
            label = '%s  %+.2f st  sh %.1f  wb %+.2f %+.2f' % (c, g['exposure'], g.get('shadows', 0), g['neutral'][0], g['neutral'][1])
            outs = {}
            for kind, vf in (('log', ''), ('asis', 'lut3d=file=%s:interp=tetrahedral,' % preview_lut), ('graded', 'lut3d=file=%s:interp=tetrahedral,' % lut)):
                o = os.path.join(tmp, '%s_%s.png' % (c, kind))
                subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', src, '-vf', 'format=rgb24,%sscale=%d:180' % (vf, wide), o], check=True)
                outs[kind] = o
            graded_cells += ['-label', label, outs['graded']]
            compare_cells += ['-label', c + ' log', outs['log'], '-label', 'display transform only', outs['asis'], '-label', label, outs['graded']]
        common = ['-background', '#1c1c1c', '-fill', 'white', '-pointsize', '12']
        subprocess.run(['montage'] + graded_cells + ['-tile', '4x', '-geometry', '+3+3'] + common + [os.path.join(a.out, 'sheets', 'shoot%d_graded.jpg' % (si + 1))], check=True)
        subprocess.run(['montage'] + compare_cells + ['-tile', '3x', '-geometry', '+3+3'] + common + [os.path.join(a.out, 'sheets', 'shoot%d_compare.jpg' % (si + 1))], check=True)
        print('wrote sheets for shoot', si + 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=['measure', 'solve', 'bake', 'sheets', 'all'])
    ap.add_argument('cache')
    ap.add_argument('out')
    ap.add_argument('--faces', default=None, help='JSON-lines face detections (clip, file, faces[box])')
    ap.add_argument('--size', type=int, default=33)
    ap.add_argument('--squeezed', default='', help='comma-separated clips stored 1.6x anamorphic (for sheet geometry only)')
    a = ap.parse_args()
    steps = ['measure', 'solve', 'bake', 'sheets'] if a.command == 'all' else [a.command]
    for s in steps:
        {'measure': cmd_measure, 'solve': cmd_solve, 'bake': cmd_bake, 'sheets': cmd_sheets}[s](a)


if __name__ == '__main__':
    main()
