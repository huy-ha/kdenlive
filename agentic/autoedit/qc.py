#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Technical QC of rendered video files.

  qc.py FILE... [--render-json render.json] [--json OUT.json] [--step N] [--loudness-target -16] [--strict-loudness]

Checks (see RENDER.md for the reasoning behind every limit):
  tags      container / stream: codec, pixel format, range (tv), primaries / transfer / matrix (bt709 unless the file is a
            declared variant), frame rate 24000/1001, square pixels, display aspect
  levels    EBU R 103 v3.0 (2020) for 10-bit narrow range: Y' and R'G'B' should stay inside the "preferred" range 20..984
            (8-bit 5..246) after the recommended low-pass filter (horizontal 1-2-3-4-3-2-1 /16, vertical 1-2-1 /4); a
            frame is flagged only when the out-of-range area exceeds 1 % of the picture. Hard limit: no Y' code in the
            reserved / unusual region outside 4..1019. Informative: share of raw Y' outside the nominal 64..940 and
            of chroma outside 64..960
  gamut     share of pixels whose R'G'B' (from the decoded Y'CbCr, BT.709 matrix, at chroma resolution) leaves 0..1
            nominal (informative) and the R 103 preferred range (counted with the levels rule)
  shots     with render.json: per segment the clipped (Y' >= 99 %) and crushed (Y' <= 0.5 %) picture area, mean / max
  black     frames whose 99.9th percentile of Y' is below 3 % (fail when not at the very start / end of the file)
  freeze    duplicated frames (mean absolute difference < 0.02 ten-bit codes) anywhere; within +-2 frames of a cut
            they are a fail (a cut that repeats a frame)
  audio     integrated loudness and true peak (ffmpeg ebur128) against a target (warning unless --strict-loudness);
            true peak above -1 dBTP is a fail
  length    audio / video stream duration mismatch above 0.1 s is a fail
Prints a table, writes JSON, exits 1 when any file fails.
Product module: standard library + numpy only.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

import numpy as np

FFMPEG = '/opt/homebrew/bin/ffmpeg'
FFPROBE = '/opt/homebrew/bin/ffprobe'

R103_PREF = (20, 984)          # 10-bit preferred min / max (EBU R 103 v3.0, Table 1; = 8-bit 5..246 x 4)
R103_AREA = 0.01               # flag a frame only when more than 1 % of the picture is outside
RESERVED = (4, 1019)           # 0..3 and 1020..1023 are reserved (timing reference) codes in 10-bit interfaces
NOMINAL_Y = (64, 940)
NOMINAL_C = (64, 960)
CLIP_Y = 64 + 0.99 * 876       # >= 99 % : clipped white
CRUSH_Y = 64 + 0.005 * 876     # <= 0.5 % : crushed black
BLACK_P999 = 64 + 0.03 * 876
FREEZE_MAD = 0.02
TP_MAX = -1.0
LOUD_TARGET = -16.0            # the renderer's default programme target (render.py --loudness)


def probe(path):
    r = subprocess.run([FFPROBE, '-v', 'error', '-show_streams', '-show_format', '-of', 'json', path], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError('ffprobe failed on %s: %s' % (path, r.stderr.strip()))
    return json.loads(r.stdout)


def _ratio(s):
    if not s or s in ('0/0', 'N/A'):
        return None
    a, b = s.split('/') if '/' in s else (s, '1')
    return float(a) / float(b) if float(b) else None


def check_tags(info, expect):
    """expect: dict with the expected tag values (variant-specific transfer may be declared by the caller)."""
    v = next((s for s in info['streams'] if s['codec_type'] == 'video'), None)
    a = next((s for s in info['streams'] if s['codec_type'] == 'audio'), None)
    out = {'fail': [], 'warn': []}
    if v is None:
        out['fail'].append('no video stream')
        return out, None, a
    t = {k: v.get(k) for k in ('codec_name', 'profile', 'pix_fmt', 'color_range', 'color_primaries', 'color_transfer', 'color_space',
                               'width', 'height', 'r_frame_rate', 'avg_frame_rate', 'sample_aspect_ratio', 'display_aspect_ratio', 'codec_tag_string')}
    out['tags'] = t
    for k, want in expect.items():
        if want is not None and t.get(k) != want:
            out['fail'].append('%s=%s (expected %s)' % (k, t.get(k), want))
    sar = t.get('sample_aspect_ratio')
    if sar not in (None, '1:1', '0:1'):
        out['fail'].append('non-square pixels (SAR %s)' % sar)
    dar = t.get('display_aspect_ratio')
    if dar not in (None, '0:1', 'N/A') and t.get('width') and t.get('height'):
        dw, dh = (int(x) for x in dar.split(':'))
        if abs(dw / dh - t['width'] / t['height']) > 1e-3:
            out['fail'].append('display aspect %s does not match the %dx%d frame' % (dar, t['width'], t['height']))
    if t.get('pix_fmt') and '10' not in t['pix_fmt'] and t['pix_fmt'] not in ('p010le', 'p210le'):
        out['warn'].append('not a 10-bit pixel format (%s): the levels limits assume 10-bit codes, 8-bit values are scaled x4' % t['pix_fmt'])
    if t.get('codec_name') == 'hevc' and t.get('codec_tag_string') != 'hvc1':
        out['warn'].append('HEVC without the hvc1 tag: QuickTime / Safari will not play it')
    return out, v, a


def _r103_filter(x):
    """EBU R 103 low-pass: horizontal 1,2,3,4,3,2,1 /16, vertical 1,2,1 /4 (edge-replicated)."""
    p = np.pad(x, ((1, 1), (3, 3)), mode='edge')
    h = (p[:, 0:-6] + 2 * p[:, 1:-5] + 3 * p[:, 2:-4] + 4 * p[:, 3:-3] + 3 * p[:, 4:-2] + 2 * p[:, 5:-1] + p[:, 6:]) / 16.0
    return (h[0:-2] + 2 * h[1:-1] + h[2:]) / 4.0


def _rgb_codes(y2, cb, cr):
    """10-bit narrow Y'CbCr (at chroma resolution) -> R'G'B' expressed again as 10-bit narrow codes (64 = 0, 940 = 1)."""
    yn = (y2 - 64.0) / 876.0
    pb = (cb - 512.0) / 896.0
    pr = (cr - 512.0) / 896.0
    r = yn + 1.5748 * pr
    g = yn - 0.18732427 * pb - 0.46812427 * pr
    b = yn + 1.8556 * pb
    return 64.0 + 876.0 * np.stack([r, g, b])


def _read_exact(f, size):
    """Read exactly `size` bytes from a pipe (short reads are possible), None at end of stream."""
    buf = bytearray(size)
    view = memoryview(buf)
    got = 0
    while got < size:
        k = f.readinto(view[got:])
        if not k:
            return None
        got += k
    return bytes(buf)


def frames(path, w, h, pix):
    """Yield (Y, Cb, Cr) float arrays as 10-bit codes for every decoded frame."""
    bits8 = pix is not None and '10' not in pix and pix not in ('p010le', 'p210le')
    fmt = 'yuv420p' if bits8 else 'yuv420p10le'
    dt, scale = (np.uint8, 4.0) if bits8 else (np.uint16, 1.0)
    n = w * h * 3 // 2
    proc = subprocess.Popen([FFMPEG, '-hide_banner', '-loglevel', 'error', '-threads', '4', '-i', path, '-map', '0:v:0', '-f', 'rawvideo',
                             '-pix_fmt', fmt, '-'], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
    bpp = np.dtype(dt).itemsize
    try:
        while True:
            buf = _read_exact(proc.stdout, n * bpp)
            if buf is None:
                break
            a = np.frombuffer(buf, dt).astype(np.float32) * scale
            yield (a[:w * h].reshape(h, w), a[w * h:w * h + w * h // 4].reshape(h // 2, w // 2), a[w * h + w * h // 4:].reshape(h // 2, w // 2))
    finally:
        proc.stdout.close()
        proc.wait()


def measure_video(path, w, h, pix, step=1):
    per = []
    prev = None
    cnt = {'below': 0, 'above': 0, 'total': 0}
    cmin, cmax = 1e9, -1e9
    for i, (y, cb, cr) in enumerate(frames(path, w, h, pix)):
        rec = {'i': i}
        if prev is not None:
            rec['mad'] = float(np.abs(y[::4, ::4] - prev).mean())
        prev = y[::4, ::4].copy()
        if i % step:
            per.append(rec)
            continue
        lo_n, hi_n = int((y < NOMINAL_Y[0]).sum()), int((y > NOMINAL_Y[1]).sum())
        cnt['below'] += lo_n
        cnt['above'] += hi_n
        cnt['total'] += y.size
        cmin, cmax = min(cmin, float(cb.min()), float(cr.min())), max(cmax, float(cb.max()), float(cr.max()))
        ymin, ymax = float(y.min()), float(y.max())
        y2 = (y[0::2, 0::2] + y[1::2, 0::2] + y[0::2, 1::2] + y[1::2, 1::2]) * 0.25
        rgb = _rgb_codes(y2, cb, cr)
        # the low-pass filter cannot create values outside the raw extremes: filter only frames that need it
        r103_y = r103_rgb = 0.0
        if ymin < R103_PREF[0] or ymax > R103_PREF[1]:
            yf = _r103_filter(y)
            r103_y = float(((yf < R103_PREF[0]) | (yf > R103_PREF[1])).mean())
        if rgb.min() < R103_PREF[0] or rgb.max() > R103_PREF[1]:
            rgbf = np.stack([_r103_filter(c) for c in rgb])
            r103_rgb = float(((rgbf < R103_PREF[0]) | (rgbf > R103_PREF[1])).any(0).mean())
        ys = y[::4, ::4]
        rec.update({
            'ymin': ymin, 'ymax': ymax, 'r103_y_out': r103_y, 'r103_rgb_out': r103_rgb,
            'nominal_y_out': (lo_n + hi_n) / y.size,
            'gamut_out': float(((rgb < 64.0 - 0.5) | (rgb > 940.0 + 0.5)).any(0).mean()),
            'clipped': float((y2 >= CLIP_Y).mean()), 'crushed': float((y2 <= CRUSH_Y).mean()),
            'p999': float(np.percentile(ys, 99.9)), 'mean': float(ys.mean()),
        })
        per.append(rec)
    return per, cnt, (cmin, cmax)


def loudness(path):
    out = subprocess.run([FFMPEG, '-hide_banner', '-nostats', '-i', path, '-vn', '-af', 'ebur128=peak=true:framelog=quiet', '-f', 'null', '-'],
                         capture_output=True, text=True).stderr

    def last(p):
        m = re.findall(p, out)
        return float(m[-1]) if m else None
    return {'integrated_lufs': last(r'I:\s+(-?[\d.]+) LUFS'), 'range_lu': last(r'LRA:\s+([\d.]+) LU'), 'true_peak_dbtp': last(r'Peak:\s+(-?[\d.]+) dBFS')}


def qc_file(path, render_json=None, step=1, loud_target=LOUD_TARGET, loud_tol=2.0, strict_loudness=False, expect=None, picture_only=False):
    t0 = time.time()
    try:
        info = probe(path)
    except RuntimeError as e:
        return {'file': path, 'fail': [str(e).splitlines()[0]], 'warn': [], 'tags': None, 'pass': False}
    exp = {'color_range': 'tv', 'color_primaries': 'bt709', 'color_transfer': 'bt709', 'color_space': 'bt709', 'r_frame_rate': '24000/1001'}
    exp.update(expect or {})
    tags, v, a = check_tags(info, exp)
    res = {'file': path, 'fail': list(tags['fail']), 'warn': list(tags['warn']), 'tags': tags.get('tags')}
    if v is None:
        res['pass'] = False
        return res
    w, h = int(v['width']), int(v['height'])
    if w % 2 or h % 2:
        res['fail'].append('odd frame size %dx%d: not supported (4:2:0 chroma siting is ambiguous); the renderer always writes even sizes' % (w, h))
        res['pass'] = False
        return res
    fps = _ratio(v.get('avg_frame_rate')) or 24000 / 1001
    per, cnt, (cmin, cmax) = measure_video(path, w, h, v.get('pix_fmt'), step)
    m = [p for p in per if 'ymin' in p]
    lv = {'frames': len(per), 'frames_measured': len(m),
          'y_min': min(p['ymin'] for p in m), 'y_max': max(p['ymax'] for p in m), 'c_min': cmin, 'c_max': cmax,
          'nominal_y_out_ppm': round(1e6 * (cnt['below'] + cnt['above']) / cnt['total'], 1),
          'below_64_ppm': round(1e6 * cnt['below'] / cnt['total'], 1), 'above_940_ppm': round(1e6 * cnt['above'] / cnt['total'], 1),
          'r103_y_out_max_pct': round(100 * max(p['r103_y_out'] for p in m), 4),
          'r103_rgb_out_max_pct': round(100 * max(p['r103_rgb_out'] for p in m), 4),
          'r103_frames_flagged': sum(1 for p in m if max(p['r103_y_out'], p['r103_rgb_out']) > R103_AREA),
          'gamut_out_mean_pct': round(100 * float(np.mean([p['gamut_out'] for p in m])), 4),
          'gamut_out_max_pct': round(100 * max(p['gamut_out'] for p in m), 4),
          'chroma_outside_nominal': bool(cmin < NOMINAL_C[0] or cmax > NOMINAL_C[1])}
    res['levels'] = lv
    if lv['r103_frames_flagged']:
        res['fail'].append('EBU R 103: %d frame(s) with more than 1 %% of the picture outside 20..984 after the low-pass filter' % lv['r103_frames_flagged'])
    if lv['y_min'] < RESERVED[0] or lv['y_max'] > RESERVED[1]:
        res['fail'].append('Y\' reaches reserved codes (%d..%d)' % (lv['y_min'], lv['y_max']))
    if lv['nominal_y_out_ppm'] > 1000:
        res['warn'].append('%.0f ppm of Y\' samples outside the nominal 64..940' % lv['nominal_y_out_ppm'])

    # black and frozen frames
    n = len(per)
    blacks = [p['i'] for p in m if p['p999'] < BLACK_P999]
    inner_black = [i for i in blacks if 2 < i < n - 3]
    frozen = [p['i'] for p in per if p.get('mad', 1.0) < FREEZE_MAD]
    res['black_frames'] = blacks
    res['frozen_frames'] = frozen
    if inner_black:
        res['fail'].append('%d black frame(s) inside the programme, first at frame %d' % (len(inner_black), inner_black[0]))

    # shots (render.json)
    cuts = []
    if render_json and os.path.exists(render_json):
        rj = json.load(open(render_json))
        shots = []
        for s in rj.get('segments', []):
            if 'start_frame' in s:
                f0, f1 = s['start_frame'], s['start_frame'] + s['frames']
            else:
                f0 = int(round(s.get('start_s', 0) * fps))
                f1 = int(round((s.get('start_s', 0) + s['duration_s']) * fps))
            cuts.append(f0)
            fs = [p for p in m if f0 <= p['i'] < f1]
            if not fs:
                continue
            shots.append({'n': s.get('n'), 'clip': s.get('clip'), 'grade': s.get('grade', s.get('clip')), 'frames': [f0, f1],
                          'clipped_mean_pct': round(100 * float(np.mean([p['clipped'] for p in fs])), 3),
                          'clipped_max_pct': round(100 * max(p['clipped'] for p in fs), 3),
                          'crushed_mean_pct': round(100 * float(np.mean([p['crushed'] for p in fs])), 3),
                          'crushed_max_pct': round(100 * max(p['crushed'] for p in fs), 3),
                          'y_min': min(p['ymin'] for p in fs), 'y_max': max(p['ymax'] for p in fs),
                          'gamut_out_max_pct': round(100 * max(p['gamut_out'] for p in fs), 3)})
        res['shots'] = shots
        cuts = cuts[1:]
        cut_frozen = sorted({i for i in frozen for c in cuts if abs(i - c) <= 2})
        res['frozen_at_cuts'] = cut_frozen
        if cut_frozen:
            res['fail'].append('duplicated frame(s) at cuts: %s' % cut_frozen)
        expected = rj.get('frames')
        if expected and abs(expected - n) > 0:
            res['fail'].append('frame count %d differs from render.json (%d)' % (n, expected))
    elif len(frozen) > 0:
        res['warn'].append('%d duplicated frame(s) (no render.json: cuts unknown)' % len(frozen))

    # audio / length
    vdur = n / fps
    res['video_s'] = round(vdur, 3)
    if a is None:
        res['warn'].append('no audio stream')
    else:
        adur = float(a.get('duration') or 0)
        res['audio_s'] = round(adur, 3)
        if abs(adur - vdur) > 0.1:
            res['fail'].append('audio %.3f s vs video %.3f s' % (adur, vdur))
        if not picture_only:
            ld = loudness(path)
            res['loudness'] = ld
            if ld['true_peak_dbtp'] is not None and ld['true_peak_dbtp'] > TP_MAX:
                res['fail'].append('true peak %.1f dBTP above %.1f' % (ld['true_peak_dbtp'], TP_MAX))
            if ld['integrated_lufs'] is not None and abs(ld['integrated_lufs'] - loud_target) > loud_tol:
                msg = 'integrated loudness %.1f LUFS, target %.1f +- %.1f' % (ld['integrated_lufs'], loud_target, loud_tol)
                (res['fail'] if strict_loudness else res['warn']).append(msg)
    res['pass'] = not res['fail']
    res['qc_seconds'] = round(time.time() - t0, 1)
    return res


def table(results):
    rows = [('file', 'res', 'Y min..max', 'out64-940 ppm', 'R103 max% Y/RGB', 'gamut max%', 'LUFS', 'dBTP', 'A-V s', 'result')]
    for r in results:
        lv = r.get('levels', {})
        ld = r.get('loudness', {})
        t = r.get('tags') or {}
        rows.append((os.path.basename(r['file'])[:34], '%sx%s' % (t.get('width'), t.get('height')),
                     '%d..%d' % (lv.get('y_min', -1), lv.get('y_max', -1)), '%g' % lv.get('nominal_y_out_ppm', -1),
                     '%.3f/%.3f' % (lv.get('r103_y_out_max_pct', -1), lv.get('r103_rgb_out_max_pct', -1)), '%.3f' % lv.get('gamut_out_max_pct', -1),
                     '%s' % ld.get('integrated_lufs'), '%s' % ld.get('true_peak_dbtp'),
                     '%.3f' % (r['audio_s'] - r['video_s']) if 'audio_s' in r and 'video_s' in r else '-', 'PASS' if r['pass'] else 'FAIL'))
    wd = [max(len(str(x[i])) for x in rows) for i in range(len(rows[0]))]
    lines = ['  '.join(str(c).ljust(wd[i]) for i, c in enumerate(x)) for x in rows]
    for r in results:
        for f in r['fail']:
            lines.append('FAIL %s: %s' % (os.path.basename(r['file']), f))
        for f in r['warn']:
            lines.append('warn %s: %s' % (os.path.basename(r['file']), f))
        for s in r.get('shots', []):
            if s['clipped_max_pct'] > 2 or s['crushed_max_pct'] > 5:
                lines.append('note %s shot %s %s: clipped max %.2f %%, crushed max %.2f %%' % (
                    os.path.basename(r['file']), s['n'], s['clip'], s['clipped_max_pct'], s['crushed_max_pct']))
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('files', nargs='+')
    ap.add_argument('--render-json', action='append', default=[], help='render.json per file (same order), for per-shot figures and cut checks')
    ap.add_argument('--json', default=None, help='write the results here')
    ap.add_argument('--step', type=int, default=1, help='measure levels on every Nth frame (default: all). Every frame is still decoded at full size for the '
                    'freeze check, so this saves the level maths only (about 1.5-2x), not the decode: 4K QC stays near or below realtime')
    ap.add_argument('--loudness-target', type=float, default=LOUD_TARGET)
    ap.add_argument('--loudness-tol', type=float, default=2.0)
    ap.add_argument('--strict-loudness', action='store_true')
    ap.add_argument('--expect-transfer', default=None, help='expected color_transfer tag (default bt709)')
    a = ap.parse_args()
    results = []
    for i, f in enumerate(a.files):
        rj = a.render_json[i] if i < len(a.render_json) else None
        exp = {'color_transfer': a.expect_transfer} if a.expect_transfer else None
        results.append(qc_file(f, rj, a.step, a.loudness_target, a.loudness_tol, a.strict_loudness, exp))
        print('measured %s in %.0f s' % (f, results[-1].get('qc_seconds', 0)), file=sys.stderr)
    print(table(results))
    if a.json:
        json.dump(results, open(a.json, 'w'), indent=1)
    sys.exit(0 if all(r['pass'] for r in results) else 1)


if __name__ == '__main__':
    main()
