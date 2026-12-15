#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Render an edit decision list from the camera originals with the grade (see RENDER.md for every option and the
measurements behind the defaults).

  render.py EDL.json --cache CACHE --grades GRADES.json --out OUTDIR [--squeeze SQUEEZE.json]
            [--look NAME|FILE] [--look-strength S] [--variant master|apple] [--display-gamma G]
            [--half] [--stills] [--only 2,5,7-9] [--codec hevc|prores] [--quality 70]
            [--denoise auto|off] [--deband auto|on|off] [--grain N] [--headroom on|off] [--loudness -16|off] [--no-qc]
            [--fps 24000/1001]

Per segment (one chain each, then concat):
  [denoise: 16-bit, ISO dependent] -> crop / anamorphic de-squeeze -> scale to the canvas, full-range 8-bit log ->
  16-bit RGB -> [deband, 16-bit] -> grade (+ look colour) as ONE tetrahedral 3D LUT -> [look spatial snippet: glow /
  grain] -> BT.709 10-bit video range -> [fine grain] -> exactly N frames (N = round(duration x 24000/1001)).
Audio: gain from the measured loudness, 30 ms fades at every cut, padded / trimmed to the exact video length, limiter;
then one programme gain towards --loudness (default -16 LUFS, at most +12 dB, -2 dBFS limiter), video stream copied.

EDL segment keys: clip, in_s, out_s, and optional grade (grade id, default the clip id), look (name or file, or
"none"), look_strength, audio (keep / lower / mute), note, role.
Canvas: 3840x2160, or 3840x1608 (2.39:1) as soon as one anamorphic clip is in the cut.
Writes OUTDIR/cut.mp4 (cut_apple.mp4 / cut_g<G>.mp4 for variants, .mov for ProRes, _seg.. / _half suffixes),
OUTDIR/render.json (or <stem>.render.json: segments with exact frame ranges, settings, per-shot levels and the qc.py
result), a contact sheet; with --stills only OUTDIR/stills/*.png (+ stills.json).
Exit status 3 when the written file fails QC.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from fractions import Fraction

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import colorsci as cs  # noqa: E402
import wbsteady  # noqa: E402
from filterpath import fpath  # noqa: E402  (no artist-named folder inside a filter string)

FFMPEG = '/opt/homebrew/bin/ffmpeg'
FPS = '24000/1001'
FPS_F = Fraction(24000, 1001)
APPLE_GAMMA = 1.961            # Apple TN2257: AV Foundation / QuickTime / Safari decode BT.709-tagged video with ~1.961

# --- encoder: see RENDER.md "Video levels" for the measurements behind these
HEVC_Q = 70                    # VideoToolbox constant quality; 62 (v1) left Y' 25..981 on the worst night shot
HEADROOM_KNEE = 0.94           # code value above which max(R,G,B) is compressed softly ...
HEADROOM_MAX = 0.985           # ... towards this ceiling (Y' <= 927 instead of 940): room for the codec's ringing

# --- noise / banding: see RENDER.md "Noise" and "Banding"
STILL_WARMUP_S = 1.0           # stills of denoised segments: decode this much before the frame (hqdn3d temporal state)
DEBAND = 'deband=1thr=0.006:2thr=0.006:3thr=0.006:range=12:blur=1'


def has_audio(path):
    """True when the camera file has a sound stream."""
    probe = os.path.join(os.path.dirname(FFMPEG), 'ffprobe')
    r = subprocess.run([probe if os.path.exists(probe) else 'ffprobe', '-v', 'error', '-select_streams', 'a', '-show_entries', 'stream=index',
                        '-of', 'csv=p=0', path], capture_output=True, text=True)
    return bool(r.stdout.strip())


def denoise_choice(iso, mode):
    """[noise] auto / off as denoise_filter; a level the artist chose (words or an amount) as the fast exporter's ffmpeg
    chain applies it (fastexport.ffmpeg_denoise), so a ProRes master follows the same choice as the HEVC files"""
    if mode in ('auto', 'off'):
        return denoise_filter(iso, mode)
    import fastexport as FX
    return FX.ffmpeg_denoise(FX.denoise_amount(mode), iso)


def denoise_filter(iso, mode='auto'):
    """16-bit, light spatial / moderate temporal hqdn3d by ISO (v1 ran 8-bit hqdn3d 1.5..3 spatial / 3..6 temporal
    BEFORE the grade, which re-quantised the log picture and removed the sensor noise that dithers it)."""
    if mode == 'off' or not iso or iso < 3200:
        return ''
    if iso < 6400:
        p = '1:1:3:3'
    elif iso < 12800:
        p = '1:1:4:4'
    else:
        p = '1:1:5:5'
    return 'format=yuv444p16le,hqdn3d=%s' % p


# ---------------------------------------------------------------------------------------------------------------------
# audio


def audio_gain(clip, mode):
    """Static gain in dB from the clip's integrated loudness: speech-level clips towards -20 LUFS, ambience towards -34 LUFS,
    with caps so that a quiet room is not turned into noise."""
    if mode == 'mute':
        return None
    lufs = (clip.get('loudness') or {}).get('integrated_lufs')
    if lufs is None:
        return 0.0
    if lufs >= -32.0:
        gain = min(max(-20.0 - lufs, -12.0), 12.0)
    else:
        gain = min(max(-34.0 - lufs, -12.0), 8.0)
    peak = (clip.get('loudness') or {}).get('true_peak_dbfs')
    if peak is not None:
        gain = min(gain, -1.5 - peak)          # leave the limiter little to do
    if mode == 'lower':
        gain -= 6.0
    return round(gain, 2)


PROGRAM_TARGET_LUFS = -16.0  # programme loudness for laptop / phone / web playback (Apple and most streaming players: -16)
PROGRAM_GAIN_MAX = 12.0      # never raise a quiet (ambience-only) cut by more than this: the rest stays a QC warning
PROGRAM_LIMIT = 0.794        # sample-peak limiter ceiling (-2 dBFS) so that the true peak stays below -1 dBTP after AAC


def measure_loudness(path):
    out = subprocess.run([FFMPEG, '-hide_banner', '-nostats', '-i', path, '-vn', '-af', 'ebur128=peak=true:framelog=quiet', '-f', 'null', '-'],
                         capture_output=True, text=True).stderr

    def last(pattern):
        m = re.findall(pattern, out)
        return float(m[-1]) if m else None
    return {'integrated_lufs': last(r'I:\s+(-?[\d.]+) LUFS'), 'range_lu': last(r'LRA:\s+([\d.]+) LU'), 'true_peak_dbfs': last(r'Peak:\s+(-?[\d.]+) dBFS')}


def normalise_program_loudness(path, target=PROGRAM_TARGET_LUFS, gain_max=PROGRAM_GAIN_MAX, hevc=True):
    """One master gain towards `target` LUFS for the whole file (video stream copied, audio re-encoded once more, then a
    -2 dBFS limiter). The gain is capped at +gain_max dB so that an ambience-only cut is not pumped up into hiss.
    Returns a dict (before, gain_db, capped, after)."""
    loud = measure_loudness(path)
    lufs = loud['integrated_lufs']
    res = {'target_lufs': target, 'before': loud, 'gain_db': 0.0, 'capped': False, 'after': loud}
    if lufs is None or lufs < -70:
        return res
    gain = target - lufs
    if gain > gain_max:
        gain, res['capped'] = gain_max, True
    if abs(gain) < 0.3:
        return res
    tmp = path + '.tmp' + os.path.splitext(path)[1]
    r = subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', path, '-map', '0:v', '-map', '0:a', '-c:v', 'copy']
                       + (['-tag:v', 'hvc1'] if hevc else []) +
                       ['-af', 'volume=%.2fdB,alimiter=limit=%.3f:attack=5:release=50:level=false' % (gain, PROGRAM_LIMIT),
                        '-c:a', 'aac', '-b:a', '256k', '-movflags', '+faststart', tmp], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        res['error'] = r.stderr[-500:]
        return res
    os.replace(tmp, path)
    res['gain_db'] = round(gain, 2)
    res['after'] = measure_loudness(path)
    return res


# ---------------------------------------------------------------------------------------------------------------------
# grade + look -> LUT


def headroom(table, on=True):
    """Soft ceiling on the baked display code values: max(R,G,B) above HEADROOM_KNEE is compressed (tanh, C1 at the knee)
    towards HEADROOM_MAX, all three channels scaled together (hue kept). Leaves the codec room for ringing."""
    if not on:
        return table
    t = np.clip(table, 0.0, 1.0)
    m = t.max(axis=1, keepdims=True)
    k, top = HEADROOM_KNEE, HEADROOM_MAX
    mn = np.where(m > k, k + (top - k) * np.tanh((m - k) / (top - k)), m)
    return np.where(m > k, t * mn / np.where(m > 0, m, 1.0), t)


def load_look(spec):
    """Look name or file -> validated look dict (looks.load_look). Integration point with looks.py."""
    return cs.load_look_module().load_look(spec)


def effective_grade(grades, seg, cut_look, cut_strength, display_gamma):
    """Grade dict for a segment: the grade id (seg['grade'] or the clip id), with the look (segment over cut) folded in
    as the grade's 'look' entry (colorsci layer E), and the display gamma of the variant. Returns (gid, grade, look)."""
    gid = seg.get('grade', seg['clip'])
    if gid not in grades:
        sys.exit('segment %s: no grade %r in the grades file' % (seg['clip'], gid))
    g = dict(grades[gid])
    look_spec = seg.get('look', cut_look)
    strength = seg.get('look_strength', cut_strength)
    look = None
    if look_spec and look_spec != 'none':
        look = dict(load_look(look_spec))
        if strength is not None:
            look['strength'] = float(strength)
        g['look'] = look           # the full look dict: colorsci passes it unchanged to looks.apply_look()
    elif look_spec == 'none':
        g['look'] = None
    elif g.get('look'):            # a look stored in the grade itself: load it if it is only a reference
        lk = g['look']
        look = dict(load_look(lk.get('file') or lk['name'])) if len(set(lk) - {'name', 'file', 'strength'}) == 0 else dict(lk)
        look['strength'] = float(strength if strength is not None else lk.get('strength', 1.0))
        g['look'] = look
    if display_gamma is not None and abs(display_gamma - 2.4) > 1e-6:
        g['display_gamma'] = display_gamma
    return gid, g, look


def lut_for(outdir, gid, grade, look, size, head, cache):
    key = json.dumps(grade, sort_keys=True, default=str) + str(size) + str(head)
    tag = gid
    if look is not None:
        tag += '__%s-%.2f' % (str(look.get('name', 'look')), float(look.get('strength', 1.0)))
    if abs(grade.get('display_gamma', 2.4) - 2.4) > 1e-6:
        tag += '__g%.3f' % grade['display_gamma']
    if not head:
        tag += '__nohr'
    tag += '__' + hashlib.sha1(key.encode()).hexdigest()[:8]     # distinct grades never share a file name
    path = os.path.join(outdir, 'luts', re.sub(r'[^A-Za-z0-9_.@-]', '_', tag) + '.cube')
    if cache.get(path) != key:
        table = headroom(cs.bake_lut(grade, size), head)
        cs.write_cube(path, table, size, title='%s render grade' % tag)
        cache[path] = key
    return path


# ---------------------------------------------------------------------------------------------------------------------
# chains


_turns = {}


def rotation(path):
    """The camera file's display rotation in degrees (a phone filming upright stores a landscape frame tagged 90 or
    270); ffmpeg turns the picture upright when it decodes, so every size the chain works with must be the shown one."""
    if path not in _turns:
        probe = os.path.join(os.path.dirname(FFMPEG), 'ffprobe')
        r = subprocess.run([probe if os.path.exists(probe) else 'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                            'stream_side_data=rotation:stream_tags=rotate', '-of', 'json', path], capture_output=True, text=True)
        deg = 0
        try:
            st = (json.loads(r.stdout or '{}').get('streams') or [{}])[0]
            for sd in st.get('side_data_list') or []:
                if 'rotation' in sd:
                    deg = int(round(float(sd['rotation'])))
            if not deg and (st.get('tags') or {}).get('rotate'):
                deg = int(st['tags']['rotate'])
        except (ValueError, TypeError, IndexError):
            deg = 0
        _turns[path] = deg % 360
    return _turns[path]


def shown_size(path, w, h):
    """(width, height) as the picture is shown: swapped for a file turned 90 or 270 degrees."""
    return (int(h), int(w)) if path and rotation(path) in (90, 270) else (int(w), int(h))


def crop_filter(w, h, sq, canvas_aspect):
    true_aspect = w * sq / h
    if true_aspect > canvas_aspect + 1e-6:       # wider than the canvas: crop the sides
        crop_w = int(round(h * canvas_aspect / sq / 2)) * 2
        return 'crop=%d:%d:%d:0' % (crop_w, h, (w - crop_w) // 2)
    if true_aspect < canvas_aspect - 1e-6:       # taller: crop top and bottom
        crop_h = int(round(w * sq / canvas_aspect / 2)) * 2
        return 'crop=%d:%d:0:%d' % (w, crop_h, (h - crop_h) // 2)
    return ''


def picture_chain(dn, crop, cw, ch, deband, lut, snippet, grain, head=True, steady='', pre=''):
    """Everything from the decoded log picture to 10-bit BT.709 video-range Y'CbCr. `snippet` is looks.filtergraph()
    output ('' or ',...,'), spliced verbatim after lut3d where frames are gbrp16le display code values. `steady`: the
    grade's steady white balance (wbsteady.py) as filters on the log code in front of lut3d ('' when none). `pre` is
    looks.prefilter() output ('' or '...,'), spliced verbatim before lut3d on the gbrp16le log picture, after the
    steady white balance ([recipe])."""
    parts = [p for p in (dn, crop) if p]
    parts.append('scale=%d:%d:flags=lanczos+accurate_rnd+full_chroma_int+full_chroma_inp:in_color_matrix=bt709:in_range=pc:out_range=pc' % (cw, ch))
    parts.append('format=gbrp16le')
    if deband:
        parts.append(DEBAND)
    if steady:
        parts.append(steady)
    chain_head = ','.join(parts) + ',' + (pre or '') + 'lut3d=file=%s:interp=tetrahedral' % (fpath(lut) if lut and os.path.exists(lut) else lut)
    tail = 'scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd+full_chroma_int,format=yuv420p10le'
    if grain:
        tail += ',noise=c0s=%d:allf=t' % grain
    if snippet and head:
        # the look's glow / grain is capped at the look's own white, which knows nothing of the render headroom:
        # clamp it again to the headroom ceiling so that it cannot bring back codec overshoot above 940
        # (the same tanh knee curve as headroom(), but applied PER CHANNEL by lutrgb, whereas headroom() scales by max(R,G,B):
        # unchanged below the knee, but a saturated glow pixel above 94 % can shift hue slightly)
        k, top = HEADROOM_KNEE * 65535, HEADROOM_MAX * 65535
        e = "if(lt(val\\,%.1f)\\,val\\,%.1f+%.1f*tanh((val-%.1f)/%.1f))" % (k, k, top - k, k, top - k)
        snippet = snippet.rstrip(',') + ",lutrgb=r='%s':g='%s':b='%s'," % (e, e, e)
    return chain_head + (snippet if snippet else ',') + tail


def loudness_arg(v):
    """argparse type for --loudness: a number in LUFS (e.g. -16) or 'off'; validated before any work is done."""
    if v.strip().lower() == 'off':
        return 'off'
    try:
        x = float(v)
    except ValueError:
        raise argparse.ArgumentTypeError('expected a number in LUFS (e.g. --loudness=-16) or "off", got %r' % v)
    if not -40.0 <= x <= -5.0:
        raise argparse.ArgumentTypeError('loudness target %.1f LUFS is outside -40..-5' % x)
    return x


def parse_only(s, n):
    if not s:
        return list(range(n))
    out = []
    for part in s.split(','):
        if '-' in part:
            a, b = part.split('-')
            out += list(range(int(a) - 1, int(b)))
        else:
            out.append(int(part) - 1)
    bad = [i + 1 for i in out if not 0 <= i < n]
    if bad:
        sys.exit('--only: no segment(s) %s (the cut has %d)' % (bad, n))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('edl')
    ap.add_argument('--cache', required=True)
    ap.add_argument('--grades', required=True, help='grades file (version 1 or 2)')
    ap.add_argument('--out', required=True)
    ap.add_argument('--squeeze', default=None, help='JSON object {clip: squeeze factor}')
    ap.add_argument('--look', default=None, help='look name (looks/NAME.json) or file for the whole cut; a segment "look" overrides')
    ap.add_argument('--look-strength', type=float, default=None, help='look strength for the whole cut (default: the look\'s own)')
    ap.add_argument('--variant', choices=('master', 'apple'), default='master',
                    help='master: BT.1886 2.4 (default). apple: pre-compensated for macOS QuickTime / Safari (encode gamma 1.961)')
    ap.add_argument('--display-gamma', type=float, default=None, help='encode for a display of this gamma (overrides --variant)')
    ap.add_argument('--half', action='store_true', help='half resolution preview')
    ap.add_argument('--stills', action='store_true', help='only the first and last frame of every (selected) segment as 16-bit PNG')
    ap.add_argument('--only', default=None, help='render only these segments (1-based: "2,5,7-9")')
    ap.add_argument('--codec', choices=('hevc', 'prores'), default='hevc', help='hevc: HEVC Main10 VideoToolbox .mp4; prores: ProRes 422 HQ .mov master')
    ap.add_argument('--quality', type=int, default=HEVC_Q, help='VideoToolbox HEVC constant quality (1-100), default %d' % HEVC_Q)
    ap.add_argument('--canvas', default=None, help='WxH: the output frame instead of the cut canvas (export.py: a whole clip keeps its own '
                    'frame shape and size; --half halves it)')
    ap.add_argument('--fast', action='store_true', help='VideoToolbox HEVC: prioritise encoding speed (prio_speed)')
    ap.add_argument('--lut-size', type=int, default=65)
    ap.add_argument('--denoise', default='auto', help="auto (by ISO) | off | a little | medium | strong | an amount 0.25..2 (the artist's choice)")
    ap.add_argument('--deband', choices=('auto', 'on', 'off'), default='auto', help='auto: only on denoised segments')
    ap.add_argument('--grain', type=int, default=0, help='temporal luma noise after the grade (ffmpeg noise c0s, 10-bit); 0 = off')
    ap.add_argument('--headroom', choices=('on', 'off'), default='on', help='soft ceiling: max(R,G,B) above %.0f %%%% code is compressed towards %.1f %%%%' % (100 * HEADROOM_KNEE, 100 * HEADROOM_MAX))
    ap.add_argument('--loudness', type=loudness_arg, default=PROGRAM_TARGET_LUFS,
                    help='programme loudness target in LUFS, a plain number (write negative values as --loudness=-16), or "off" '
                         '(one master gain, at most +%.0f dB, limiter at -2 dBFS)' % PROGRAM_GAIN_MAX)
    ap.add_argument('--no-qc', action='store_true')
    ap.add_argument('--fps', default=None, help='frame rate of the output as a fraction (e.g. 25, 30000/1001, 120000/1001); '
                    'default 24000/1001. Export keeps a clip\'s own rate (export.py)')
    a = ap.parse_args()
    global FPS, FPS_F
    if a.fps:
        FPS_F = Fraction(a.fps)
        FPS = '%d/%d' % (FPS_F.numerator, FPS_F.denominator)

    edl = json.load(open(a.edl))
    clips = {r['clip']: r for r in json.load(open(os.path.join(a.cache, 'clips.json')))}
    grades = cs.load_grades(a.grades)
    squeeze = json.load(open(a.squeeze)) if a.squeeze else {}
    all_segs = edl['segments']
    sel = parse_only(a.only, len(all_segs))
    gamma = a.display_gamma if a.display_gamma is not None else (APPLE_GAMMA if a.variant == 'apple' else 2.4)
    os.makedirs(os.path.join(a.out, 'luts'), exist_ok=True)

    scope = any(float(squeeze.get(s['clip'], 1.0)) > 1.01 for s in all_segs)     # canvas from the WHOLE cut
    cw, ch = (3840, 1608) if scope else (3840, 2160)
    if a.canvas:
        cw, ch = (int(v) for v in a.canvas.lower().split('x'))
    if a.half:
        cw, ch = cw // 4 * 2, ch // 4 * 2
    canvas_aspect = cw / ch
    lut_cache = {}
    look_mod = None

    plan, inputs, chains, labels = [], [], [], ''
    start_frame = 0
    for k, i in enumerate(sel):
        s = all_segs[i]
        c = clips[s['clip']]
        if not (0 <= s['in_s'] < s['out_s'] <= c['duration_s'] + 0.05):
            sys.exit('segment %d: %s %.2f-%.2f is outside the clip (%.2f s)' % (i + 1, s['clip'], s['in_s'], s['out_s'], c['duration_s']))
        nfr = int(round((s['out_s'] - s['in_s']) * FPS_F))
        dur = float(nfr / FPS_F)
        gid, g, look = effective_grade(grades, s, a.look, a.look_strength, gamma)
        lut = lut_for(a.out, gid, g, look, a.lut_size, a.headroom == 'on', lut_cache)
        snippet = pre = ''
        if look is not None:
            look_mod = look_mod or cs.load_look_module()
            snippet = look_mod.filtergraph(look, cw, ch)      # integration point: looks.filtergraph(look, width, height)
            if hasattr(look_mod, 'prefilter'):
                pre = look_mod.prefilter(look, g, cw, ch)     # [recipe] the photo recipe's local Highlights (before the LUT)
        sq = float(squeeze.get(s['clip'], 1.0))
        iso = (c.get('camera_settings_at_start') or {}).get('iso')
        dn = denoise_choice(iso, a.denoise)
        deband = a.deband == 'on' or (a.deband == 'auto' and bool(dn))
        # the steady white balance (wbsteady.py, the grade's wb_track): colorlevels on the log code in front of the LUT,
        # driven per quarter second by sendcmd (segment time 0 = in_s); stills get the static value at their time
        track = g.get('wb_track') if wbsteady.is_active(g.get('wb_track')) else None
        steady = ''
        if track:
            cmd = os.path.join(a.out, 'luts', 'steady_%02d_%s.cmd' % (i + 1, re.sub(r'[^A-Za-z0-9_-]', '_', s['clip'])))
            os.makedirs(os.path.dirname(cmd), exist_ok=True)
            with open(cmd, 'w') as fh:
                fh.write(wbsteady.sendcmd_script(track, s['in_s'], s['out_s'] + 0.25))
            steady = 'sendcmd=f=%s,%s' % (fpath(cmd).replace('\\', '/').replace(':', '\\:'), wbsteady.levels_filter(track, s['in_s']))
        chain = picture_chain(dn, crop_filter(*shown_size(c.get('source_path'), c['width'], c['height']), sq, canvas_aspect), cw, ch, deband, lut, snippet, a.grain,
                              a.headroom == 'on', steady, pre=pre)
        still_chain = (lambda t, dn=dn, sq=sq, c=c, lut=lut, snippet=snippet, deband=deband, track=track, pre=pre: picture_chain(
            dn, crop_filter(*shown_size(c.get('source_path'), c['width'], c['height']), sq, canvas_aspect), cw, ch, deband, lut, snippet, a.grain, a.headroom == 'on',
            wbsteady.levels_filter(track, t) if track else '', pre=pre))
        gain = audio_gain(c, s.get('audio', 'keep'))
        gd = cs.validate_grade(g)[0]
        plan.append({'n': i + 1, 'clip': s['clip'], 'grade': gid, 'in_s': s['in_s'], 'out_s': s['out_s'], 'frames': nfr, 'start_frame': start_frame,
                     'start_s': round(float(start_frame / FPS_F), 4), 'duration_s': round(dur, 4), 'squeeze': sq, 'iso': iso,
                     'denoise': dn, 'deband': deband, 'look': None if look is None else {'name': look.get('name'), 'strength': look.get('strength', 1.0)},
                     'look_spatial': bool(snippet), 'lut': os.path.basename(lut), 'exposure_stops': gd.get('exposure'), 'audio_gain_db': gain,
                     'note': s.get('note', ''), 'role': s.get('role', ''), '_chain': chain, '_still': still_chain, '_src': c['source_path'],
                     'steady': bool(track)})
        start_frame += nfr
        if not a.stills:
            inputs += ['-ss', '%.3f' % s['in_s'], '-t', '%.3f' % (dur + 0.25), '-noautorotate', '-i', c['source_path']]
            chains.append('[%d:v]%s,setsar=1,fps=%s,trim=end_frame=%d,setpts=PTS-STARTPTS[v%d]' % (k, chain, FPS, nfr, k))
            vol = 'volume=0' if gain is None else 'volume=%.2fdB' % gain
            # a camera file without sound (a silent take): silence of the segment's length in its place
            src_a = '[%d:a]' % k if has_audio(c['source_path']) else 'anullsrc=r=48000:cl=stereo,'
            chains.append(src_a + 'aresample=48000,%s,apad=whole_dur=%.6f,atrim=end=%.6f,afade=t=in:st=0:d=0.03,afade=t=out:st=%.6f:d=0.03,'
                          'asetpts=PTS-STARTPTS[a%d]' % (vol, dur, dur, max(dur - 0.03, 0), k))
            labels += '[v%d][a%d]' % (k, k)

    settings = {'variant': a.variant if a.display_gamma is None else 'gamma %.3f' % gamma, 'display_gamma': gamma, 'canvas': [cw, ch],
                'codec': a.codec, 'quality': a.quality if a.codec == 'hevc' else 'prores 422 HQ', 'headroom': a.headroom, 'denoise': a.denoise,
                'deband': a.deband, 'grain': a.grain, 'look': a.look, 'look_strength': a.look_strength, 'lut_size': a.lut_size,
                'loudness_target': a.loudness, 'segments_selected': [i + 1 for i in sel]}

    if a.stills:
        sd = os.path.join(a.out, 'stills')
        os.makedirs(sd, exist_ok=True)
        t0 = time.time()
        for p in plan:
            for which, t in (('in', p['in_s']), ('out', p['in_s'] + (p['frames'] - 1) / float(FPS_F))):
                o = os.path.join(sd, '%02d_%s_%s.png' % (p['n'], p['clip'], which))
                # hqdn3d is temporal (recursive). The render starts every segment cold at in_s, so the 'in' still is decoded
                # cold as well; for the 'out' still decode up to STILL_WARMUP_S earlier and keep the frame at t, so that it
                # carries the same settled denoise state as the video (a cold one-frame decode is noisier)
                pre = min(t - p['in_s'], STILL_WARMUP_S) if (p['denoise'] and which == 'out') else 0.0
                skip = int(round(pre * float(FPS_F)))
                vf = p['_still'](t) + (",select='gte(n\\,%d)'" % skip if skip else '') + \
                    ',scale=in_color_matrix=bt709:in_range=tv:out_range=pc:flags=accurate_rnd+full_chroma_int,format=rgb48be'
                r = subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-ss', '%.4f' % (t - pre), '-noautorotate', '-i', p['_src'], '-frames:v', '1',
                                    '-vf', vf, o], capture_output=True, text=True, stdin=subprocess.DEVNULL)
                if r.returncode != 0:
                    sys.exit('ffmpeg failed on %s:\n%s' % (o, r.stderr[-2000:]))
                p.setdefault('stills', []).append(o)
        for p in plan:
            p.pop('_chain'), p.pop('_src'), p.pop('_still')
        json.dump({'title': edl.get('title'), 'settings': settings, 'segments': plan, 'seconds': round(time.time() - t0, 1)},
                  open(os.path.join(sd, 'stills.json'), 'w'), indent=1)
        print('%d stills in %s (%.0f s)' % (2 * len(plan), sd, time.time() - t0))
        return

    graph = ';'.join(chains) + (';%sconcat=n=%d:v=1:a=1[vc][ac];'
                                 '[vc]setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv[v];'
                                 '[ac]alimiter=limit=0.891:attack=5:release=50:level=false[a]') % (labels, len(plan))
    stem = 'cut' if abs(gamma - 2.4) < 1e-6 else ('cut_apple' if abs(gamma - APPLE_GAMMA) < 1e-6 else 'cut_g%.2f' % gamma)
    if a.only:
        stem += '_seg' + a.only.replace(',', '+')
    if a.half:
        stem += '_half'
    out = os.path.join(a.out, stem + ('.mov' if a.codec == 'prores' else '.mp4'))
    if a.codec == 'prores':
        venc = ['-c:v', 'prores_videotoolbox', '-profile:v', 'hq', '-pix_fmt', 'p210le']
    else:
        venc = ['-c:v', 'hevc_videotoolbox', '-profile:v', 'main10', '-q:v', str(a.quality), '-tag:v', 'hvc1'] + (['-prio_speed', '1'] if a.fast else [])
    cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-filter_threads', '4'] + inputs + [
        '-filter_complex', graph, '-map', '[v]', '-map', '[a]'] + venc + [
        '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv',
        '-c:a', 'aac', '-b:a', '256k', '-movflags', '+faststart', out]
    # encode to a temporary name; only a finished file (encode + loudness pass) is renamed to the final name, so an
    # interrupted or failed run never leaves something in OUT that looks like a result (an older result is removed first)
    part = out[:-4] + '.partial' + out[-4:]
    cmd[-1] = part
    rj_path = os.path.join(a.out, 'render.json' if stem == 'cut' else stem + '.render.json')
    for old in (out, rj_path, os.path.join(a.out, 'sheet.jpg' if stem == 'cut' else stem + '_sheet.jpg')):
        if os.path.exists(old):
            os.remove(old)
    t0 = time.time()
    loud_pass = None
    import signal
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))     # SIGTERM -> SystemExit, so the cleanup below runs
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise RuntimeError('ffmpeg failed:\n' + r.stderr[-3000:])
        elapsed = time.time() - t0
        if a.loudness != 'off':
            loud_pass = normalise_program_loudness(part, a.loudness, hevc=a.codec == 'hevc')
            b, f = loud_pass['before']['integrated_lufs'], loud_pass['after']['integrated_lufs']
            print('programme loudness %s -> %s LUFS (gain %+.1f dB%s)' % (b, f, loud_pass['gain_db'], ', capped' if loud_pass['capped'] else ''))
        os.replace(part, out)
    except BaseException as e:
        if os.path.exists(part):
            os.remove(part)
        if isinstance(e, RuntimeError):
            sys.exit(str(e))
        raise
    for p in plan:
        p.pop('_chain'), p.pop('_src'), p.pop('_still')
    total_frames = start_frame
    total = float(total_frames / FPS_F)

    report = {'title': edl.get('title'), 'logline': edl.get('logline'), 'video': out, 'canvas': [cw, ch], 'fps': FPS, 'frames': total_frames,
              'duration_s': round(total, 4), 'render_seconds': round(elapsed, 1), 'realtime_factor': round(total / elapsed, 2),
              'settings': settings, 'loudness_pass': loud_pass, 'segments': plan}
    json.dump(report, open(rj_path, 'w'), indent=1)

    # --- verification of the written file (qc.py): tags, EBU R 103 levels, gamut, cuts, length, loudness
    status = 0
    if not a.no_qc:
        import qc
        expect = {'codec_name': 'prores' if a.codec == 'prores' else 'hevc', 'width': cw, 'height': ch}
        if a.codec == 'prores':
            expect['color_range'] = None     # ProRes is always video range; the mov 'colr' atom has no range field
        target = a.loudness if a.loudness != 'off' else qc.LOUD_TARGET
        q = qc.qc_file(out, rj_path, step=1, loud_target=target, expect=expect)
        if loud_pass and loud_pass['capped']:
            q['warn'].append('programme gain capped at +%.0f dB (quiet, ambience-only cut): below the target by design' % PROGRAM_GAIN_MAX)
        report['qc'] = q
        for p, s in zip(plan, q.get('shots', [])):
            p['levels'] = {k: s[k] for k in ('y_min', 'y_max', 'clipped_max_pct', 'crushed_max_pct', 'gamut_out_max_pct')}
        report['loudness'] = q.get('loudness')
        json.dump(report, open(rj_path, 'w'), indent=1)
        print(qc.table([q]))
        if not q['pass']:
            status = 3

    # --- contact sheet: the middle frame of every segment
    tmp = os.path.join(a.out, '_sheet')
    os.makedirs(tmp, exist_ok=True)
    cells = []
    for p in plan:
        o = os.path.join(tmp, '%02d.png' % p['n'])
        subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-ss', '%.3f' % (p['start_s'] + p['duration_s'] / 2), '-i', out, '-frames:v', '1',
                        '-vf', 'scale=420:-2', o], check=True)
        cells += ['-label', '%d  %s  %.1f-%.1f s' % (p['n'], p['grade'], p['in_s'], p['out_s']), o]
    subprocess.run(['montage'] + cells + ['-tile', '3x', '-geometry', '+3+3', '-background', '#1c1c1c', '-fill', 'white', '-pointsize', '13',
                                          os.path.join(a.out, 'sheet.jpg' if stem == 'cut' else stem + '_sheet.jpg')], check=True)
    print('%s: %d segments, %d frames (%.2f s), %dx%d, gamma %.3f, rendered in %.0f s (%.2fx realtime)%s' % (
        out, len(plan), total_frames, total, cw, ch, gamma, elapsed, total / elapsed, '' if a.no_qc else ', QC %s' % ('PASS' if status == 0 else 'FAIL')))
    sys.exit(status)


if __name__ == '__main__':
    main()
