#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[slowmo] Slow motion as an export: a take shot at a high rate (59.94) played at the film's rate (23.976), every
camera frame kept in order (none blended, none dropped), in ONE encode whose rate control knows the rate the file
really plays at (fastexport options out_fps). README section 34.

The sound of a slowed take is the artist's choice, made per export and remembered per film:
    natural   the camera sound stretched to the slowed length, its pitch kept (voices stay voices, slow)
    deep      the sound slowed with the picture: everything 2.5 x longer and lower (the "slow-motion" sound)
    none      no sound track
Lengths: the sound is made exactly as long as the picture (samples = frames x 48000 / film rate), so it ends within a
sample of the last frame; sync is checked on events (a clap, a door) near the start and the end, not only on durations.

How the natural sound is stretched (measured, tooltests/slowmo.py "method"; nothing here was judged by ear):
the app's ffmpeg (8.1, ~/CraftRoot) has atempo but no rubberband filter; the rubberband PROGRAM may be on the Mac
(Homebrew). Compared at 2.5 x on a click track over a steady tone and on noise bursts ("claps") over two tones, event
onset against where it belongs (ms, 8 events each), 2026-12-14:
    atempo 0.5 x 0.8   clicks -21..-31 (mean -25), claps -19..-40 (mean -28, sd 6): early, and by a varying amount
    rubberband --fine  clicks -6.5..-6.9,          claps -6.3..-6.9 (sd 0.2): a constant small lead
    both: the tone stays at 440 Hz (FFT peak), all of its energy within +-15 Hz, loudness steady (10 ms RMS cv 0.0075);
    a click stays above 10 % of its peak for 7 ms (atempo) / 9 ms (rubberband).
So 'auto' uses rubberband when the Mac has it and atempo otherwise; each is shifted by its own measured mean lead
(SHIFT_MS) so its events land on the picture's: rubberband to within ~0.5 ms, atempo to within ~+-15 ms (under half
a frame at 23.976). The deep sound needs no stretcher: every sample is played 2.5 x slower (exact).

API:
    factor(src_fps, film_fps) -> Fraction (2.5 for 59.94 -> 23.976) or None when the take is not faster than the film
    offer(src_fps, film_fps) -> None | {'factor', 'words'}      what the chat offers on seeing such a take
    slow_sound(source, out_wav, src_fps, film_fps, mode, ss=0, t=None, frames=None, method='auto') -> {...}
    export_slow(source, grade, out, film_fps, sound='natural', look=None, options=None, progress=None, cancel=None)
    measure_sync(path, flash_threshold=0.5) -> events in picture and sound, and their offsets (for checks)
    sound_choice(film_root) / remember_sound(film_root, mode)    the film's remembered choice

usage:
    slowmo.py sound SRC OUT.wav --src-fps 60000/1001 --film-fps 24000/1001 --mode natural [--ss S --t D] [--method M]
    slowmo.py export SRC OUT --grade G.json --film-fps 24000/1001 [--sound natural|deep|none] [--look L] [--ss S --t D]
                     [--quality Q] [--size WxH] [--work DIR]
    slowmo.py sync FILE
    slowmo.py offer ROOT --film-fps 24000/1001 [--clips a,b]     the takes that can be slowed, the offer in words
    slowmo.py remember ROOT natural|deep|none                     the film's sound choice for slowed takes
"""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fastexport as FX  # noqa: E402

MODES = ('natural', 'deep', 'none')
WORDS = {'natural': 'the camera sound slowed with its pitch kept',
         'deep': 'the sound slowed with the picture, deeper',
         'none': 'no sound'}
SR = 48000
METHOD_DEFAULT = 'auto'
SHIFT_MS = {'atempo': 26.0, 'rubberband': 6.7}     # measured mean lead of each stretcher (see above)
METHOD_NOTE = 'rubberband when the Mac has it (events within about a millisecond), else the app\'s own atempo (within about 15 ms)'
SLOW_MIN = 1.5          # a take at least this much faster than the film is offered as slow motion


def factor(src_fps, film_fps):
    s, f = FX.parse_rate(src_fps), FX.parse_rate(film_fps)
    if not s or not f or s <= f:
        return None
    return s / f


def offer(src_fps, film_fps):
    """the offer the chat makes on seeing a take shot faster than the film (None: nothing to offer)"""
    k = factor(src_fps, film_fps)
    if k is None or k < SLOW_MIN:
        return None
    times = ('%g' % round(float(k), 2))
    return {'factor': float(k),
            'words': 'These moments were filmed fast enough to play %s times slower, smoothly, with every moment kept. '
                     'Want them in slow motion? For the sound: natural (slowed, voices keep their pitch), deep '
                     '(slowed with the picture), or none.' % times}


# --------------------------------------------------------------------------------------------------------- sound

def _have_rubberband():
    return shutil.which('rubberband') or (os.path.exists('/opt/homebrew/bin/rubberband') and '/opt/homebrew/bin/rubberband')


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise FX.ExportError('making the slowed sound failed: ' + r.stderr[-400:])
    return r


def _atempo_chain(tempo):
    """atempo takes 0.5 .. 100 per stage: a chain of 0.5 stages and one remainder (2.5 x slower -> 0.5, 0.8)"""
    parts = []
    t = float(tempo)
    while t < 0.5 - 1e-12:
        parts.append(0.5)
        t /= 0.5
    parts.append(t)
    return ','.join('atempo=%.10f' % x for x in parts)


def slow_sound(source, out_wav, src_fps, film_fps, mode, ss=0.0, t=None, frames=None, method='auto', shift_ms=None):
    """the take's sound (from ss, t seconds of SOURCE time) slowed to the film rate, exactly frames / film_fps long
    (frames: the picture's frame count; default round(t x src_fps)). Writes 48 kHz PCM WAV; None for mode 'none'."""
    if mode not in MODES:
        raise ValueError('sound must be one of %s' % ', '.join(MODES))
    if mode == 'none':
        return None
    k = factor(src_fps, film_fps)
    if k is None:
        raise ValueError('the take is not faster than the film')
    src, film = FX.parse_rate(src_fps), FX.parse_rate(film_fps)
    if frames is None:
        if t is None:
            info = FX.probe(source)
            frames = info['frames'] - math.ceil(float(ss) * src - 1e-6)
        else:
            frames = int(math.ceil((float(ss) + float(t)) * src - 1e-6) - math.ceil(float(ss) * src - 1e-6))
    n_out = int(round(Fraction(frames) / film * SR))          # samples of the slowed picture's length
    # the source span exactly as the picture's frames: frame f0 .. f0 + frames
    f0 = math.ceil(float(ss) * src - 1e-6)
    a0 = float(Fraction(f0) / src)
    dur_src = float(Fraction(frames) / src)
    inp = ['-ss', '%.6f' % a0, '-t', '%.6f' % (dur_src + 0.25), '-i', source]
    os.makedirs(os.path.dirname(os.path.abspath(out_wav)), exist_ok=True)
    tmp = out_wav + '.part.wav'
    used = mode
    if mode == 'deep':
        # every sample kept, played k times slower: the sample rate / k, then back to 48 kHz
        r = Fraction(SR) / k
        if r.denominator != 1:
            raise FX.ExportError('the slowing factor %s does not give a whole sample rate' % k)
        af = 'aresample=%d,asetrate=%d,aresample=%d:filter_size=64:phase_shift=10:cutoff=0.97' % (SR, int(r), SR)
        _run([FX.FFMPEG, '-hide_banner', '-loglevel', 'error', '-y'] + inp + ['-map', '0:a:0', '-af', af, '-c:a', 'pcm_s24le', tmp])
        meth = 'resample'
    else:
        meth = method if method != 'auto' else METHOD_DEFAULT
        if meth == 'auto':
            meth = 'rubberband' if _have_rubberband() else 'atempo'
        if meth == 'rubberband' and not _have_rubberband():
            meth = 'atempo'
        if meth == 'atempo':
            af = 'aresample=%d,%s' % (SR, _atempo_chain(1 / k))
            _run([FX.FFMPEG, '-hide_banner', '-loglevel', 'error', '-y'] + inp + ['-map', '0:a:0', '-af', af, '-c:a', 'pcm_s24le', tmp])
        elif meth == 'rubberband':
            raw = out_wav + '.src.wav'
            _run([FX.FFMPEG, '-hide_banner', '-loglevel', 'error', '-y'] + inp + ['-map', '0:a:0', '-af', 'aresample=%d' % SR, '-c:a', 'pcm_s24le', raw])
            try:
                _run([_have_rubberband(), '-q', '--fine', '-t', '%.10f' % float(k), raw, tmp])
            finally:
                os.remove(raw) if os.path.exists(raw) else None
        else:
            raise ValueError('unknown stretch method %r' % meth)
    # exactly the picture's length: cut or pad (silence) to n_out samples
    shift = int(round(SHIFT_MS.get(meth, 0.0) * SR / 1000.0)) if mode == 'natural' and shift_ms is None else int(round((shift_ms or 0) * SR / 1000.0))
    pre = 'adelay=delays=%dS:all=1,' % shift if shift > 0 else ''
    _run([FX.FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', tmp, '-af', pre + 'apad=whole_len=%d,atrim=end_sample=%d' % (n_out, n_out),
          '-c:a', 'pcm_s24le', '-ar', str(SR), out_wav])
    os.remove(tmp)
    return {'path': out_wav, 'mode': used, 'method': meth, 'samples': n_out, 'seconds': n_out / SR, 'factor': float(k), 'shift_ms': 1000.0 * shift / SR}


# ------------------------------------------------------------------------------------------------------- export

def export_slow(source, grade, out, film_fps, sound='natural', look=None, options=None, progress=None, cancel=None, method='auto'):
    """one take (or a piece: options ss / t) in slow motion at the film's rate, with the chosen sound"""
    o = dict(options or {})
    info = FX.probe(source)
    k = factor(info['fps'], film_fps)
    if k is None:
        raise FX.ExportError('this take was not filmed faster than the film plays: it cannot be slowed without inventing frames')
    o['out_fps'] = FX.parse_rate(film_fps)
    snd = None
    tmpd = None
    if sound == 'none' or not info['audio']:
        o['audio'] = 'none'
    plan = FX.plan_clip(source, grade, look=look, options=dict(o, audio='none') if sound != 'none' and info['audio'] else o)
    if sound != 'none' and info['audio']:
        os.makedirs(plan.work or FX.default_work(), exist_ok=True)
        tmpd = tempfile.mkdtemp(prefix='slowsound-', dir=plan.work or FX.default_work())
        snd = slow_sound(source, os.path.join(tmpd, 'sound.wav'), info['fps'], film_fps, sound, ss=plan.ss,
                         frames=plan.frames, method=method)
        o['sound_file'] = snd['path']
        o.setdefault('audio', 'copy')
        plan = FX.plan_clip(source, grade, look=look, options=o)
    try:
        res = FX.run(plan, out, progress, cancel)
    finally:
        if tmpd:
            shutil.rmtree(tmpd, ignore_errors=True)
    res['slow'] = {'factor': float(k), 'sound': sound if info['audio'] else 'none', 'method': (snd or {}).get('method'),
                   'film_fps': '%d/%d' % (o['out_fps'].numerator, o['out_fps'].denominator)}
    return res


# ---------------------------------------------------------------------------------------------- film's choice

def _choices_path(root):
    return os.path.join(root, 'film-choices.json')


def sound_choice(root, default='natural'):
    try:
        with open(_choices_path(root)) as f:
            v = json.load(f).get('slow_sound')
        return v if v in MODES else default
    except (OSError, ValueError):
        return default


def remember_sound(root, mode):
    if mode not in MODES:
        raise ValueError(mode)
    p = _choices_path(root)
    try:
        with open(p) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d['slow_sound'] = mode
    os.makedirs(root, exist_ok=True)
    tmp = p + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, p)
    return d


# ------------------------------------------------------------------------------------------------ measurements

def _audio(path, sr=SR):
    r = subprocess.run([FX.FFMPEG, '-hide_banner', '-loglevel', 'error', '-i', path, '-map', '0:a:0', '-ac', '1', '-ar', str(sr),
                        '-f', 'f32le', '-'], capture_output=True)
    return np.frombuffer(r.stdout, np.float32)


def _picture_means(path, w=64, h=36):
    r = subprocess.run([FX.FFMPEG, '-hide_banner', '-loglevel', 'error', '-i', path, '-map', '0:v:0', '-vf', 'scale=%d:%d' % (w, h),
                        '-pix_fmt', 'gray', '-f', 'rawvideo', '-'], capture_output=True)
    a = np.frombuffer(r.stdout, np.uint8)
    return a.reshape(-1, h * w).mean(1) / 255.0


def onsets(x, sr=SR, thresh=None, hold=0.25):
    """times (s) where the sound's envelope first rises over a threshold (a click, a clap), at least `hold` apart"""
    env = np.abs(x)
    thresh = thresh if thresh is not None else 0.5 * float(np.max(env) if len(env) else 0)
    idx = np.flatnonzero(env > thresh)
    out, last = [], -1e9
    for i in idx:
        if i - last > hold * sr:
            out.append(i / sr)
        last = i if i - last > hold * sr else last
    return out


def flashes(m, fps, thresh=None):
    """times (s) of frames that turn bright against the take's own level (the start of a flash)"""
    m = np.asarray(m, float)
    if not len(m):
        return []
    if thresh is None:
        med = float(np.median(m))
        thresh = med + 0.5 * (float(m.max()) - med)
        if m.max() - med < 0.1:
            return []
    b = m > thresh
    return [i / float(fps) for i in range(len(b)) if b[i] and (i == 0 or not b[i - 1])]


def measure_sync(path, flash_threshold=None, sound_threshold=None):
    """events in the picture (flash starts) and in the sound (onsets), paired in order; offsets sound - picture (ms)"""
    p = FX.probe(path)
    fps = float(p['fps'])
    pic = flashes(_picture_means(path), fps, flash_threshold)
    snd = onsets(_audio(path), thresh=sound_threshold) if p['audio'] else []
    pairs = []
    for t in pic:
        near = [s for s in snd if abs(s - t) < 0.5]
        if near:
            s = min(near, key=lambda s: abs(s - t))
            pairs.append({'picture_s': round(t, 4), 'sound_s': round(s, 5), 'offset_ms': round(1000 * (s - t), 2)})
    r = subprocess.run([FX.FFPROBE, '-v', 'error', '-show_entries', 'stream=codec_type,duration', '-of', 'json', path], capture_output=True, text=True)
    d = {s['codec_type']: float(s.get('duration') or 0) for s in json.loads(r.stdout).get('streams', [])}
    return {'fps': fps, 'frames': p['frames'], 'picture_events': pic, 'sound_events': snd, 'pairs': pairs,
            'video_s': d.get('video'), 'audio_s': d.get('audio'),
            'end_gap_ms': round(1000 * (d['audio'] - d['video']), 2) if 'audio' in d and 'video' in d else None}


def offer_for(root, film_fps, clips=None):
    """the takes of the film's library filmed fast enough to slow, and the offer in words (None when there are none)"""
    import ast
    with open(os.path.join(root, 'library.json')) as f:
        lib = json.load(f)
    takes, k = [], None
    for c in lib.get('clips', []):
        if clips and c.get('id') not in clips:
            continue
        fa = c.get('facts') or {}
        if isinstance(fa, str):
            fa = ast.literal_eval(fa)
        v = fa.get('video') or {}
        rate = v.get('fps_rational') or v.get('fps')
        kk = factor(rate, film_fps) if rate else None
        if kk is not None and kk >= SLOW_MIN:
            takes.append(c['id'])
            k = kk if k is None else max(k, kk)
    if not takes:
        return {'takes': [], 'offer': None, 'sound': sound_choice(root)}
    of = offer(FX.parse_rate(film_fps) * k, film_fps)
    return {'takes': takes, 'factor': float(k), 'offer': of['words'], 'sound': sound_choice(root),
            'sound_words': {m: WORDS[m] for m in MODES}}


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('sound')
    s.add_argument('src')
    s.add_argument('out')
    s.add_argument('--src-fps', required=True)
    s.add_argument('--film-fps', required=True)
    s.add_argument('--mode', default='natural', choices=MODES)
    s.add_argument('--ss', type=float, default=0.0)
    s.add_argument('--t', type=float)
    s.add_argument('--method', default='auto')
    e = sub.add_parser('export')
    e.add_argument('src')
    e.add_argument('out')
    e.add_argument('--grade', required=True)
    e.add_argument('--film-fps', required=True)
    e.add_argument('--sound', default='natural', choices=MODES)
    e.add_argument('--look')
    e.add_argument('--ss', type=float)
    e.add_argument('--t', type=float)
    e.add_argument('--quality', type=int)
    e.add_argument('--size')
    e.add_argument('--work')
    e.add_argument('--method', default='auto')
    y = sub.add_parser('sync')
    y.add_argument('file')
    of = sub.add_parser('offer')
    of.add_argument('root')
    of.add_argument('--film-fps', required=True)
    of.add_argument('--clips')
    rm = sub.add_parser('remember')
    rm.add_argument('root')
    rm.add_argument('mode', choices=MODES)
    a = ap.parse_args(argv)
    if a.cmd == 'sound':
        print(json.dumps(slow_sound(a.src, a.out, a.src_fps, a.film_fps, a.mode, a.ss, a.t, method=a.method)))
    elif a.cmd == 'sync':
        print(json.dumps(measure_sync(a.file)))
    elif a.cmd == 'offer':
        print(json.dumps(offer_for(a.root, a.film_fps, a.clips.split(',') if a.clips else None)))
    elif a.cmd == 'remember':
        remember_sound(a.root, a.mode)
        print(json.dumps({'sound': a.mode, 'line': 'Slowed takes in this film will have %s.' % WORDS[a.mode]}))
    else:
        with open(a.grade) as f:
            g = json.load(f)
        o = {k: v for k, v in (('ss', a.ss), ('t', a.t), ('quality', a.quality), ('work', a.work)) if v is not None}
        if a.size:
            o['size'] = tuple(int(v) for v in a.size.lower().split('x'))
        r = export_slow(a.src, g, a.out, a.film_fps, a.sound, a.look, o, method=a.method)
        print(json.dumps({k: v for k, v in r.items() if k != 'estimate'}, default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main())
