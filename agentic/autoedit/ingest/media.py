# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[rotation] Every decode here ignores a rotation flag (display matrix), as the exporter does: both halves of the
pipeline show the picture as recorded. Sony cameras set the flag from an orientation sensor that is wrong after a
shot pointed straight down (C0121); the flag is kept in facts.video.rotation_flag and reported, never applied.

Stage b (pictures) and stage e (sound): ffmpeg child processes, nothing decoded on the caller's thread.

thumbnail()   one representative frame: a fast keyframe seek to the middle of the clip, display-transformed, de-squeezed
decode_pass() ONE decode of the clip feeding three outputs at once:
              - log frames for the colour solver: 960 px wide, one per second (one per K s for long clips), as recorded
              - skim strip frames: N frames across the clip, 240 px wide, display-transformed, de-squeezed -> one sprite
              - motion samples: 128 px grey, raw to a temporary file that is read back as a uint8 memory map (memory
                does not grow with clip length)
              When the clip has short GOPs (a keyframe at least every second, as Sony XAVC S: 12 frames) only the
              keyframes are decoded (-skip_frame nokey): about a tenth of the work, ~5 s for a minute of 4K on
              VideoToolbox instead of ~21 s; motion is then sampled at the keyframe rate (~2/s, whole-clip statistics)
              plus an 'ends' pass at 4/s over the first and last 4 s (start / end shake needs the finer rate). Otherwise
              every frame is decoded, motion at 4/s. VideoToolbox first, software as fallback.
loudness()    EBU R128 integrated loudness, range, true peak and the 400 ms momentary series (audio only, no video decode)

Paths: ffmpeg treats '%' in image outputs as a pattern and ', ; [ ] : \\ '' in filter arguments as syntax, so it never
sees a library path in either place: image outputs are written relative to the library folder (cwd) under clip ids that
are plain (see ingest.py safe_id), and LUTs go through proc.safe_lut.
"""
import math
import os
import shutil
import uuid

import numpy as np

from . import proc

STRIP_W = 240
LOG_W = 960
MOTION_W = 128
MOTION_FPS = 4.0                # motion sample rate of a full decode and of the ends pass
KEY_MAX_INTERVAL = 1.0          # keyframe-only decoding when keyframes are at most this far apart
KEY_MIN_DURATION = 12.0         # shorter clips are decoded fully (cheap, and keyframes would be too few)
ENDS_S = 4.0                    # the ends pass: full-rate motion over the first and last 4 s (record-button shake)


def strip_count(duration_s):
    """Frames in the skim strip: about one per 1.5 s, at least 8 (a short clip still skims), at most 48."""
    return int(min(48, max(8, math.ceil(duration_s / 1.5))))


def log_step(duration_s):
    """Seconds between log frames: 1 s up to five minutes, then sparser so that a clip never has more than 300."""
    return 1 if duration_s <= 300 else int(math.ceil(duration_s / 300.0))


def display_size(width, height, sar, squeeze, target_w):
    aspect = (width * (sar or 1.0) * (squeeze or 1.0)) / float(height)
    h = int(round(target_w / aspect / 2.0)) * 2
    return target_w, max(2, h), aspect


def _lut_filter(lut):
    return (',format=rgb24,lut3d=file=%s:interp=tetrahedral' % proc.safe_lut(lut)) if lut else ',format=rgb24'


def thumbnail(ffmpeg_bin, src, root, out_rel, duration_s, w, h, lut=None, at=None):
    t = max(0.0, (duration_s * 0.5) if at is None else at)
    os.makedirs(os.path.join(root, os.path.dirname(out_rel)), exist_ok=True)
    tmp_rel = os.path.join(os.path.dirname(out_rel), '.%s.part.jpg' % uuid.uuid4().hex)
    cmd = [ffmpeg_bin, '-hide_banner', '-loglevel', 'error', '-y', '-threads', '2', '-ss', '%.3f' % t, '-noautorotate', '-i', src,
           '-frames:v', '1', '-an', '-vf', 'scale=%d:%d:flags=area%s' % (w, h, _lut_filter(lut)), '-q:v', '3', tmp_rel]
    rc, _, err = proc.run(cmd, timeout=60, cwd=root)
    tmp = os.path.join(root, tmp_rel)
    if rc != 0 or not os.path.exists(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError('thumbnail: ' + err.strip()[-300:])
    os.replace(tmp, os.path.join(root, out_rel))
    return {'w': w, 'h': h, 't': round(t, 3)}


def keyframe_interval(ffprobe_bin, src):
    """Largest distance between keyframes over the first ~6 s (None if it cannot be told)."""
    rc, out, _ = proc.run([ffprobe_bin, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'packet=pts_time,flags',
                           '-read_intervals', '%+6', '-of', 'csv=p=0', src], timeout=30, text=True)
    if rc != 0:
        return None
    ks = []
    for line in out.splitlines():
        p = line.split(',')
        if len(p) >= 2 and 'K' in p[1]:
            try:
                ks.append(float(p[0]))
            except ValueError:
                pass
    ks.sort()
    if len(ks) < 3:
        return None
    return round(max(b - a for a, b in zip(ks, ks[1:])), 4)


def log_frame_times(ffprobe_bin, src, step, n, keyframes=False):
    """The source time (s) of each cached log frame, the moment its picture really shows. The frames are written by
    fps=1/step:round=down, which keeps for file i (from 0) the LAST frame before (i + 1) x step: frame
    ceil((i + 1) x step x fps) - 1 (measured on synthetic takes: file 3 of a 23.976 fps take is frame 71, 2.961 s), or,
    when only keyframes were decoded, the last keyframe before that time. Not i x step (one step early)."""
    fps = None
    rc, out, _ = proc.run([ffprobe_bin, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=r_frame_rate',
                           '-of', 'csv=p=0', src], timeout=30, text=True)
    try:
        a, b = out.strip().split('\n')[0].split(',')[0].split('/')
        fps = float(a) / float(b) if float(b) else None
    except (ValueError, ZeroDivisionError):
        fps = None
    keys = []
    if keyframes:
        rc, out, _ = proc.run([ffprobe_bin, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'packet=pts_time,flags',
                               '-of', 'csv=p=0', src], timeout=120, text=True)
        for line in (out or '').splitlines():
            q = line.split(',')
            if len(q) >= 2 and 'K' in q[1]:
                try:
                    keys.append(float(q[0]))
                except ValueError:
                    pass
        keys.sort()
    times = []
    for i in range(n):
        end = (i + 1) * step
        if keys:
            before = [k for k in keys if k < end - 1e-6]
            t = before[-1] if before else keys[0]
        elif fps:
            t = max(0, math.ceil(end * fps - 1e-6) - 1) / fps
        else:
            t = i * step
        times.append(round(t, 4))
    return times


def decode_pass(ffmpeg_bin, ffprobe_bin, src, duration_s, root, frames_rel, strip_rel, src_w, src_h, disp_w, disp_h, lut=None, hw=True):
    """Returns (log_frames, strip, motion, motion_fps); motion is a uint8 memory map (n, h, w), deleted with its file."""
    step = log_step(duration_s)
    n_strip = strip_count(duration_s)
    frames_dir = os.path.join(root, frames_rel)
    strip_tmp_rel = strip_rel + '.d'
    strip_tmp = os.path.join(root, strip_tmp_rel)
    log_h = int(round(LOG_W * src_h / float(src_w) / 2.0)) * 2
    mo_h = int(round(MOTION_W * disp_h / float(disp_w) / 2.0)) * 2
    strip_fps = n_strip / max(duration_s, 0.05)
    ki = keyframe_interval(ffprobe_bin, src) if duration_s >= KEY_MIN_DURATION else None
    keyonly = bool(ki and ki <= KEY_MAX_INTERVAL and strip_fps <= 0.8 / ki)
    lut_f = _lut_filter(lut)
    motion_path = os.path.join(proc.tmpdir(), uuid.uuid4().hex + '.raw')

    def graph(key):
        mo = '[c]scale=%d:%d:flags=area,format=gray[mo]' % (MOTION_W, mo_h) if key else \
             '[c]fps=%g,scale=%d:%d:flags=area,format=gray[mo]' % (MOTION_FPS, MOTION_W, mo_h)
        return ('[0:v]split=3[a][b][c];'
                '[a]fps=1/%d:round=down,scale=%d:%d:flags=area:out_range=full,format=yuvj420p[lo];'
                '[b]fps=%.6f:round=down,scale=%d:%d:flags=area%s[st];%s') % (step, LOG_W, log_h, strip_fps, disp_w, disp_h, lut_f, mo)

    attempts = []
    for key in ([True] if keyonly else []) + [False]:
        if hw:
            attempts.append((key, True))
        attempts.append((key, False))
    expected = max(1, int(duration_s // step))
    err, used = '', None
    for key, vt in attempts:
        for d in (frames_dir, strip_tmp):
            if os.path.isdir(d):
                shutil.rmtree(d)
            os.makedirs(d)
        cmd = [ffmpeg_bin, '-hide_banner', '-loglevel', 'error', '-y'] + (['-skip_frame', 'nokey'] if key else []) + \
              (['-hwaccel', 'videotoolbox'] if vt else ['-threads', '4']) + \
              ['-noautorotate', '-i', src, '-filter_complex', graph(key), '-an',
               '-map', '[lo]', '-q:v', '3', os.path.join(frames_rel, '%05d.jpg'),
               '-map', '[st]', '-q:v', '4', os.path.join(strip_tmp_rel, '%03d.jpg'),
               '-map', '[mo]', '-fps_mode', 'passthrough', '-f', 'rawvideo', 'pipe:1']
        try:
            rc, _, e = proc.run(cmd, timeout=(1.0 if key else 3.0) * duration_s + 120, stdout_path=motion_path, cwd=root)
        except TimeoutError as te:
            rc, e = -1, str(te)
        got = len(os.listdir(frames_dir))
        if rc == 0 and got >= max(1, int(expected * 0.9)) and os.listdir(strip_tmp):
            used = ('videotoolbox' if vt else 'software') + (' keyframes' if key else '')
            break
        err = e.strip()[-300:]
    if used is None:
        _rm(motion_path)
        raise RuntimeError('decode failed: ' + err)
    n = os.path.getsize(motion_path) // (MOTION_W * mo_h)
    mfps = (n / duration_s if duration_s > 0 else 1.0) if used.endswith('keyframes') else MOTION_FPS
    motion = {'main': _map(motion_path, MOTION_W, mo_h), 'fps': round(mfps, 3), 'head': None, 'tail': None, 'paths': [motion_path]}
    if used.endswith('keyframes'):
        motion.update(_ends(ffmpeg_bin, src, mo_h, hw))
    names = sorted(os.listdir(frames_dir))
    log_frames = {'dir': frames_rel, 'count': len(names), 'step_s': step, 'w': LOG_W, 'h': log_h,
                  'times': log_frame_times(ffprobe_bin, src, step, len(names), used.endswith('keyframes')),
                  'times_basis': 'frame', 'look': 'camera (as recorded)'}
    strip = compose_strip(strip_tmp, os.path.join(root, strip_rel), disp_w, disp_h, duration_s)
    shutil.rmtree(strip_tmp, ignore_errors=True)
    strip['decoder'] = used
    return log_frames, strip, motion


def _map(path, w, h):
    n = os.path.getsize(path) // (w * h) if os.path.exists(path) else 0
    return np.memmap(path, np.uint8, 'r', shape=(n, h, w)) if n else np.zeros((0, h, w), np.uint8)


def _ends(ffmpeg_bin, src, mo_h, hw):
    """Full-rate motion of the first and last ENDS_S seconds (one ffmpeg, two inputs). Missing on failure: the caller
    then uses the keyframe samples for the ends too."""
    hp = os.path.join(proc.tmpdir(), uuid.uuid4().hex + '.head.raw')
    tp = os.path.join(proc.tmpdir(), uuid.uuid4().hex + '.tail.raw')
    f = 'fps=%g,scale=%d:%d:flags=area,format=gray' % (MOTION_FPS, MOTION_W, mo_h)
    for vt in ([True] if hw else []) + [False]:
        acc = ['-hwaccel', 'videotoolbox'] if vt else ['-threads', '2']
        cmd = [ffmpeg_bin, '-hide_banner', '-loglevel', 'error', '-y'] + acc + ['-t', '%g' % ENDS_S, '-noautorotate', '-i', src] + acc + \
              ['-sseof', '-%g' % ENDS_S, '-noautorotate', '-i', src, '-filter_complex', '[0:v]%s[h];[1:v]%s[t]' % (f, f),
               '-map', '[h]', '-f', 'rawvideo', hp, '-map', '[t]', '-f', 'rawvideo', tp]
        try:
            rc, _, _ = proc.run(cmd, timeout=120)
        except TimeoutError:
            rc = -1
        if rc == 0 and os.path.exists(hp) and os.path.exists(tp):
            return {'head': _map(hp, MOTION_W, mo_h), 'tail': _map(tp, MOTION_W, mo_h), 'extra_paths': [hp, tp]}
    for p in (hp, tp):
        _rm(p)
    return {}


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def release_motion(m):
    paths = m.get('paths', []) + m.get('extra_paths', [])
    m.clear()
    for p in paths:
        _rm(p)


def compose_strip(frame_dir, out, w, h, duration_s):
    from PIL import Image
    names = sorted(os.listdir(frame_dir))
    n = len(names)
    sheet = Image.new('RGB', (w * max(n, 1), h), (0, 0, 0))
    for i, nm in enumerate(names):
        with Image.open(os.path.join(frame_dir, nm)) as im:
            sheet.paste(im.convert('RGB').resize((w, h)), (i * w, 0))
    tmp = out + '.part.jpg'
    sheet.save(tmp, quality=82)
    os.replace(tmp, out)
    dt = duration_s / max(n, 1)
    return {'count': n, 'cols': n, 'rows': 1, 'frame_w': w, 'frame_h': h,
            'times': [round(i * dt, 3) for i in range(n)]}


def loudness(ffmpeg_bin, src, duration_s):
    import re
    rc, _, t = proc.run([ffmpeg_bin, '-hide_banner', '-nostats', '-i', src, '-vn', '-sn', '-dn', '-map', '0:a:0',
                         '-af', 'ebur128=peak=true:framelog=info', '-f', 'null', '-'], timeout=2.0 * duration_s + 120)
    t = t if isinstance(t, str) else t.decode('utf8', 'replace')
    summ = t[t.rfind('Summary:'):] if 'Summary:' in t else ''
    if rc != 0 and not summ:
        raise RuntimeError('loudness: ' + t.strip()[-300:])

    def g(p):
        m = re.findall(p, summ)
        try:
            return float(m[-1]) if m else None
        except ValueError:
            return None
    mre = re.compile(r'M:\s*(-?[\d.]+|-inf)')
    mom = []
    for line in t[:len(t) - len(summ)].splitlines():
        if 'Parsed_ebur128' in line and ' M:' in line:
            m = mre.search(line)
            if m:
                mom.append(-120.0 if m.group(1) == '-inf' else float(m.group(1)))
    return {'integrated_lufs': g(r'I:\s+(-?[\d.]+) LUFS'), 'range_lu': g(r'LRA:\s+([\d.]+) LU'),
            'true_peak_dbtp': g(r'Peak:\s+(-?[\d.]+|-inf) dBFS'), 'momentary': mom}
