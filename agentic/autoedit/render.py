#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Render an edit decision list from the camera originals with the automatic grade.

  render.py EDL.json --cache CACHE --grades GRADES.json --out OUTDIR [--squeeze SQUEEZE.json] [--half] [--lut-size 65]

Per segment: optional noise reduction (by ISO), crop / anamorphic de-squeeze to the sequence canvas, conversion of the
full-range 8-bit log picture to 16-bit RGB, the per-clip grade as a tetrahedral 3D LUT, conversion to 10-bit BT.709
video range; audio gain from the measured loudness, short fades at every cut and a limiter on the result.
Canvas: 3840x2160 when every clip is spherical; 3840x1608 (2.39:1) as soon as one anamorphic clip is in the cut
(spherical clips are cropped top and bottom, anamorphic clips are de-squeezed and cropped at the sides).
Writes OUTDIR/cut.mp4 (HEVC 10-bit, BT.709 tagged), OUTDIR/sheet.jpg, OUTDIR/render.json (segments, levels, QC).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import colorsci as cs  # noqa: E402

FFMPEG = '/opt/homebrew/bin/ffmpeg'
FPS = '24000/1001'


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


PROGRAM_FLOOR_LUFS = -27.0   # a sequence quieter than this overall (ambience only) is raised as a whole
PROGRAM_GAIN_MAX = 14.0


def measure_loudness(path):
    out = subprocess.run([FFMPEG, '-hide_banner', '-nostats', '-i', path, '-vn', '-af', 'ebur128=peak=true:framelog=quiet', '-f', 'null', '-'],
                         capture_output=True, text=True).stderr

    def last(pattern):
        m = re.findall(pattern, out)
        return float(m[-1]) if m else None
    return {'integrated_lufs': last(r'I:\s+(-?[\d.]+) LUFS'), 'range_lu': last(r'LRA:\s+([\d.]+) LU'), 'true_peak_dbfs': last(r'Peak:\s+(-?[\d.]+) dBFS')}


def raise_program_loudness(path):
    """If the whole sequence is very quiet, apply one master gain (video stream copied, audio re-encoded). Returns (gain, loudness)."""
    loud = measure_loudness(path)
    lufs, peak = loud['integrated_lufs'], loud['true_peak_dbfs']
    if lufs is None or lufs >= PROGRAM_FLOOR_LUFS:
        return 0.0, loud
    gain = min(PROGRAM_FLOOR_LUFS - lufs, PROGRAM_GAIN_MAX)
    tmp = path + '.tmp.mp4'
    r = subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', path, '-map', '0:v', '-map', '0:a', '-c:v', 'copy',
                        '-af', 'volume=%.2fdB,alimiter=limit=0.891:attack=5:release=50:level=false' % gain, '-c:a', 'aac', '-b:a', '256k',
                        '-movflags', '+faststart', tmp], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        return 0.0, loud
    os.replace(tmp, path)
    return round(gain, 2), measure_loudness(path)


def denoise_filter(iso):
    if not iso or iso < 3200:
        return ''
    if iso < 6400:
        return 'hqdn3d=1.5:1.5:3:3,'
    if iso < 12800:
        return 'hqdn3d=2:2:4:4,'
    return 'hqdn3d=3:3:6:6,'


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('edl')
    ap.add_argument('--cache', required=True)
    ap.add_argument('--grades', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--squeeze', default=None, help='JSON object {clip: squeeze factor}')
    ap.add_argument('--half', action='store_true', help='render at half resolution (quick look)')
    ap.add_argument('--lut-size', type=int, default=65)
    ap.add_argument('--quality', type=int, default=62, help='VideoToolbox constant quality (1-100)')
    a = ap.parse_args()

    edl = json.load(open(a.edl))
    clips = {r['clip']: r for r in json.load(open(os.path.join(a.cache, 'clips.json')))}
    grades = json.load(open(a.grades))['grades']
    squeeze = json.load(open(a.squeeze)) if a.squeeze else {}
    segs = edl['segments']
    os.makedirs(os.path.join(a.out, 'luts'), exist_ok=True)

    scope = any(squeeze.get(s['clip'], 1.0) > 1.01 for s in segs)
    cw, ch = (3840, 1608) if scope else (3840, 2160)
    if a.half:
        cw, ch = cw // 2, ch // 2
    canvas_aspect = cw / ch

    inputs, chains, labels, plan = [], [], '', []
    for i, s in enumerate(segs):
        c = clips[s['clip']]
        dur = round(s['out_s'] - s['in_s'], 3)
        if not (0 <= s['in_s'] < s['out_s'] <= c['duration_s'] + 0.05):
            sys.exit('segment %d: %s %.2f-%.2f is outside the clip (%.2f s)' % (i + 1, s['clip'], s['in_s'], s['out_s'], c['duration_s']))
        lut = os.path.join(a.out, 'luts', '%s.cube' % s['clip'])
        if not os.path.exists(lut):
            cs.write_cube(lut, cs.bake_lut(grades[s['clip']], a.lut_size), a.lut_size, title='%s auto grade' % s['clip'])
        sq = float(squeeze.get(s['clip'], 1.0))
        w, h = c['width'], c['height']
        true_aspect = w * sq / h
        if true_aspect > canvas_aspect:       # wider than the canvas: crop the sides
            crop_w = int(round(h * canvas_aspect / sq / 2)) * 2
            crop = 'crop=%d:%d:%d:0,' % (crop_w, h, (w - crop_w) // 2)
        elif true_aspect < canvas_aspect:     # taller: crop top and bottom
            crop_h = int(round(w * sq / canvas_aspect / 2)) * 2
            crop = 'crop=%d:%d:0:%d,' % (w, crop_h, (h - crop_h) // 2)
        else:
            crop = ''
        iso = c['camera_settings_at_start'].get('iso')
        chains.append(
            '[%d:v]%s%sscale=%d:%d:flags=lanczos+accurate_rnd+full_chroma_int+full_chroma_inp:in_color_matrix=bt709:in_range=pc:out_range=pc,'
            'format=gbrp16le,lut3d=file=%s:interp=tetrahedral,'
            'scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd+full_chroma_int,format=yuv420p10le,setsar=1,fps=%s,setpts=PTS-STARTPTS[v%d]'
            % (i, denoise_filter(iso), crop, cw, ch, lut, FPS, i))
        gain = audio_gain(c, s.get('audio', 'keep'))
        vol = 'volume=0' if gain is None else 'volume=%.2fdB' % gain
        chains.append('[%d:a]aresample=48000,%s,afade=t=in:st=0:d=0.03,afade=t=out:st=%.3f:d=0.03,asetpts=PTS-STARTPTS[a%d]' % (i, vol, max(dur - 0.03, 0), i))
        inputs += ['-ss', '%.3f' % s['in_s'], '-t', '%.3f' % dur, '-i', c['source_path']]
        labels += '[v%d][a%d]' % (i, i)
        g = grades[s['clip']]
        plan.append({'n': i + 1, 'clip': s['clip'], 'in_s': s['in_s'], 'out_s': s['out_s'], 'duration_s': dur, 'squeeze': sq, 'iso': iso,
                     'denoise': denoise_filter(iso).rstrip(','), 'exposure_stops': g['exposure'], 'neutral': g['neutral'], 'black': g['black'],
                     'shadows': g.get('shadows', 0), 'audio_gain_db': gain, 'note': s.get('note', ''), 'role': s.get('role', '')})
    graph = ';'.join(chains) + (';%sconcat=n=%d:v=1:a=1[vc][ac];'
                                 # tag the frames: BT.709 primaries / transfer / matrix, video range ("1-1-1"), so that players do not have to guess
                                 '[vc]setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv[v];'
                                 '[ac]alimiter=limit=0.891:attack=5:release=50:level=false[a]') % (labels, len(segs))
    out = os.path.join(a.out, 'cut.mp4')
    cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-y'] + inputs + [
        '-filter_complex', graph, '-map', '[v]', '-map', '[a]',
        '-c:v', 'hevc_videotoolbox', '-profile:v', 'main10', '-q:v', str(a.quality), '-tag:v', 'hvc1',
        '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv',
        '-c:a', 'aac', '-b:a', '256k', '-movflags', '+faststart', out]
    t0 = time.time()
    r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        sys.exit('ffmpeg failed:\n' + r.stderr[-3000:])
    elapsed = time.time() - t0
    total = sum(p['duration_s'] for p in plan)

    # --- QC: levels per segment from the rendered file, loudness of the mix
    stats = subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-i', out, '-vf', 'fps=4,signalstats,metadata=print:file=-', '-an', '-f', 'null', '-'],
                           capture_output=True, text=True).stdout
    frames, cur = [], {}
    for line in stats.splitlines():
        m = re.match(r'frame:(\d+)\s+pts:\S+\s+pts_time:(\S+)', line)
        if m:
            if cur:
                frames.append(cur)
            cur = {'t': float(m.group(2))}
            continue
        m = re.match(r'lavfi\.signalstats\.(\w+)=(\S+)', line)
        if m and cur is not None:
            cur[m.group(1)] = float(m.group(2))
    if cur:
        frames.append(cur)
    t = 0.0
    for p in plan:
        fs = [f for f in frames if t + 0.1 <= f['t'] < t + p['duration_s'] - 0.1] or [f for f in frames if t <= f['t'] < t + p['duration_s']]
        if fs:
            pct = lambda v: round((v - 64.0) / 876.0 * 100.0, 1)      # 10-bit video range -> per cent
            p['levels'] = {'black_pct': pct(min(f['YMIN'] for f in fs)), 'low_pct': pct(sum(f['YLOW'] for f in fs) / len(fs)),
                           'mean_pct': pct(sum(f['YAVG'] for f in fs) / len(fs)), 'high_pct': pct(sum(f['YHIGH'] for f in fs) / len(fs)),
                           'white_pct': pct(max(f['YMAX'] for f in fs)), 'u_mean': round(sum(f['UAVG'] for f in fs) / len(fs), 1),
                           'v_mean': round(sum(f['VAVG'] for f in fs) / len(fs), 1), 'sat_mean': round(sum(f['SATAVG'] for f in fs) / len(fs), 1)}
        p['start_s'] = round(t, 3)
        t += p['duration_s']
    loud = subprocess.run([FFMPEG, '-hide_banner', '-nostats', '-i', out, '-vn', '-af', 'ebur128=peak=true:framelog=quiet', '-f', 'null', '-'],
                          capture_output=True, text=True).stderr

    def last(pattern):
        m = re.findall(pattern, loud)
        return float(m[-1]) if m else None
    report = {'title': edl.get('title'), 'logline': edl.get('logline'), 'video': out, 'canvas': [cw, ch], 'fps': FPS, 'duration_s': round(total, 2),
              'render_seconds': round(elapsed, 1), 'realtime_factor': round(total / elapsed, 2), 'lut_size': a.lut_size,
              'loudness': {'integrated_lufs': last(r'I:\s+(-?[\d.]+) LUFS'), 'range_lu': last(r'LRA:\s+([\d.]+) LU'), 'true_peak_dbfs': last(r'Peak:\s+(-?[\d.]+) dBFS')},
              'segments': plan}
    json.dump(report, open(os.path.join(a.out, 'render.json'), 'w'), indent=1)

    # --- contact sheet: the middle frame of every segment
    tmp = os.path.join(a.out, '_sheet')
    os.makedirs(tmp, exist_ok=True)
    cells = []
    for p in plan:
        o = os.path.join(tmp, '%02d.png' % p['n'])
        subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-ss', '%.3f' % (p['start_s'] + p['duration_s'] / 2), '-i', out, '-frames:v', '1',
                        '-vf', 'scale=420:-2', o], check=True)
        cells += ['-label', '%d  %s  %.1f-%.1f s  (%+.2f st)' % (p['n'], p['clip'], p['in_s'], p['out_s'], p['exposure_stops']), o]
    subprocess.run(['montage'] + cells + ['-tile', '3x', '-geometry', '+3+3', '-background', '#1c1c1c', '-fill', 'white', '-pointsize', '13',
                                          os.path.join(a.out, 'sheet.jpg')], check=True)
    print('%s: %d segments, %.1f s, %dx%d, rendered in %.0f s (%.2fx realtime), loudness %s LUFS, true peak %s dBFS' % (
        out, len(plan), total, cw, ch, elapsed, total / elapsed, report['loudness']['integrated_lufs'], report['loudness']['true_peak_dbfs']))


if __name__ == '__main__':
    main()
