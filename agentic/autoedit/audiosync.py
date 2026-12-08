#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Align a separate sound recording (a phone near the speakers) to a camera take by cross-correlation.

  audiosync.py measure CAMERA RECORDING             -> JSON: offset, clock drift, how sure, coverage, per-window residuals
  audiosync.py match RECORDING CAMERA [CAMERA...]   -> JSON: which take(s) the recording belongs to (by content, never
                                                       by name); a recording may cover part of a take or span several
  audiosync.py apply CAMERA RECORDING OUT.wav       -> RECORDING conformed to the camera's timeline: same start, the
                                                       camera's exact number of samples, drift corrected, silence where
                                                       it has nothing; the result measured again (must sit at 0)
  audiosync.py selftest [CAMERA]                    -> synthetic checks (and, with a camera file, a degraded shifted copy)

Method: both decoded to mono 8 kHz (a stereo file is mixed down for measuring; `apply` keeps its channels), speech band
(200-3400 Hz). Coarse offset by vote: pieces of the recording are each found in the whole camera sound (PHAT-weighted
correlation, robust to different microphones and rooms); the offset most pieces agree on wins (within 0.25 s, so a
drifting clock still agrees). Pieces that cannot lie inside the take at that offset are not counted against it (a
recording that covers only part of the take, or that spans several takes). Then the same in 20 s windows (10 s for
short overlaps) along the overlap, each searched +-0.75 s around the coarse answer, and a robust line through the
confident windows gives the offset at t=0 and the drift (two clocks never agree: tens of ms over 17 minutes is usual).
Convention: offset_s = where the recording's first sample falls on the camera's timeline (positive: it started later);
drift_ppm > 0: the recording's clock runs slow (it lasts longer on the camera's clock).
Unrelated sound finds no agreement and is refused ("not sure"): nothing is ever aligned silently wrong.
"""
import json
import os
import shutil
import subprocess
import sys

import numpy as np
from scipy import signal

HERE = os.path.dirname(os.path.abspath(__file__))


def _ff(name):
    env = os.environ.get('KDL_' + name.upper())
    if env:
        return env
    for c in (os.path.expanduser('~/CraftRoot/bin/' + name), shutil.which(name)):
        if c and os.access(c, os.X_OK):
            return c
    return name


FFMPEG, FFPROBE = _ff('ffmpeg'), _ff('ffprobe')
SR = 8000
BETA = float(os.environ.get('SYNC_BETA', '0.8'))   # 1 = PHAT (whitened), 0 = plain correlation


class SyncError(RuntimeError):
    pass


def decode(path, sr=SR, channels=1):
    r = subprocess.run([FFMPEG, '-v', 'error', '-i', path, '-map', '0:a:0', '-ac', str(channels), '-ar', str(sr), '-f', 'f32le', '-'],
                       capture_output=True)
    if r.returncode or not r.stdout:
        raise SyncError('cannot read sound from %s: %s' % (os.path.basename(path), r.stderr.decode()[-300:]))
    x = np.frombuffer(r.stdout, dtype=np.float32)
    return x.reshape(-1, channels) if channels > 1 else x.astype(np.float64)


def audio_facts(path):
    """sample rate, channels, number of samples (exact: counted from the decoded stream when the container does not say)."""
    r = subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'a:0', '-show_entries',
                        'stream=sample_rate,channels,duration_ts,time_base,duration,codec_name', '-of', 'json', path],
                       capture_output=True, text=True)
    st = (json.loads(r.stdout or '{}').get('streams') or [None])[0]
    if not st:
        return None
    sr = int(st.get('sample_rate') or 48000)
    n = None
    tb = st.get('time_base', '')
    if st.get('duration_ts') and tb == '1/%d' % sr:
        n = int(st['duration_ts'])
    if n is None:                                       # count: decode once to the stream's own rate (exact)
        d = subprocess.run([FFMPEG, '-v', 'error', '-i', path, '-map', '0:a:0', '-ac', '1', '-f', 'u8', '-'], capture_output=True)
        n = len(d.stdout)
    return {'sample_rate': sr, 'channels': int(st.get('channels') or 1), 'samples': n, 'seconds': n / float(sr),
            'codec': st.get('codec_name')}


def band(x, sr=SR):
    sos = signal.butter(4, [200, 3400], btype='band', fs=sr, output='sos')
    return signal.sosfiltfilt(sos, x)


class _Spectrum:
    """The camera sound's FFT, kept for every piece searched in it (one FFT instead of one per piece)."""

    def __init__(self, a):
        self.a = a
        self.cache = {}

    def get(self, nfft):
        if nfft not in self.cache:
            self.cache = {nfft: np.fft.rfft(self.a, nfft)}
        return self.cache[nfft]


def phat(a, b, max_lag=None, inside=False, spec=None):
    """Lag (samples) of b inside a: b[n] ~ a[n + lag]. Returns (lag with sub-sample refinement, peak / next-best ratio)."""
    n = len(a) + len(b)
    nfft = 1 << (n - 1).bit_length()
    A = spec.get(nfft) if spec is not None else np.fft.rfft(a, nfft)
    B = np.fft.rfft(b, nfft)
    X = A * np.conj(B)
    X /= (np.abs(X) + 1e-9 * np.max(np.abs(X)) + 1e-30) ** BETA
    c = np.fft.irfft(X, nfft)
    lags = np.concatenate([np.arange(0, len(a)), np.arange(-len(b) + 1, 0)])
    vals = np.concatenate([c[:len(a)], c[nfft - len(b) + 1:]])
    if inside:                                         # b wholly inside a
        keep = (lags >= 0) & (lags <= len(a) - len(b))
        lags, vals = lags[keep], vals[keep]
    if max_lag is not None:
        keep = np.abs(lags) <= max_lag
        lags, vals = lags[keep], vals[keep]
    if not len(vals):
        return 0.0, 0.0
    i = int(np.argmax(vals))
    peak = vals[i]
    mask = np.abs(lags - lags[i]) > SR // 100          # next best peak at least 10 ms away
    second = np.max(vals[mask]) if mask.any() else 0.0
    frac = 0.0
    order = np.argsort(lags)
    ls, vs = lags[order], vals[order]
    j = int(np.searchsorted(ls, lags[i]))
    if 0 < j < len(ls) - 1 and ls[j - 1] == ls[j] - 1 and ls[j + 1] == ls[j] + 1:
        d = vs[j - 1] - 2 * vs[j] + vs[j + 1]
        if d < 0:
            frac = 0.5 * (vs[j - 1] - vs[j + 1]) / d
    return lags[i] + frac, float(peak / (abs(second) + 1e-12))


def _rms(x):
    return float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0


def coarse(cam_b, ext_b, chunks=12):
    """Vote of pieces of the recording found in the whole camera sound. Returns (offset_s, agreeing, possible, piece_s):
    `possible` = pieces that would lie inside the take at that offset (the others cannot agree and are not counted)."""
    w = int(min(20.0 * SR, len(cam_b) // 2, len(ext_b) // 2))
    if w < 2 * SR:
        return 0.0, 0, 0, w / SR
    n = min(chunks, max(1, len(ext_b) // w))
    starts = np.linspace(0, len(ext_b) - w, n).astype(int) if n > 1 else np.array([0])
    spec = _Spectrum(cam_b)
    floor = 1e-4 * (_rms(ext_b) + 1e-12)
    cands = []
    for s0 in starts:
        seg = ext_b[s0:s0 + w]
        if _rms(seg) < floor:
            continue
        l, r = phat(cam_b, seg, inside=True, spec=spec)
        cands.append(((l - s0) / SR, r, s0))
    if not cands:
        return 0.0, 0, 0, w / SR
    offs = np.array([c[0] for c in cands])
    best = max(range(len(offs)), key=lambda i: (np.sum(np.abs(offs - offs[i]) < 0.25), cands[i][1]))
    agree = np.abs(offs - offs[best]) < 0.25
    off = float(np.median(offs[agree]))
    # pieces that would fall inside the camera's sound at this offset (a partial recording: the rest is elsewhere)
    possible = sum(1 for c in cands if off + c[2] / SR >= -0.3 and off + (c[2] + w) / SR <= len(cam_b) / SR + 0.3)
    return off, int(agree.sum()), max(int(possible), int(agree.sum())), w / SR


def measure_arrays(cam, ext, search_s=0.75):
    cam_b, ext_b = band(cam), band(ext)
    offset0, n_agree, possible, piece_s = coarse(cam_b, ext_b)
    # the overlap on the recording's own clock
    e0 = max(0.0, -offset0)
    e1 = min(len(ext) / SR, len(cam) / SR - offset0)
    overlap = max(0.0, e1 - e0)
    win_s = 20.0 if overlap >= 120 else 5.0
    w = int(win_s * SR)
    pad = int(search_s * SR)
    lag = offset0 * SR
    pts = []
    floor = 1e-4 * (_rms(ext_b) + 1e-12)
    for s in range(int(e0 * SR), int(e1 * SR) - w + 1, w):
        seg = ext_b[s:s + w]
        if _rms(seg) < floor:
            continue
        c0 = s + int(round(lag)) - pad
        c1 = c0 + w + 2 * pad
        if c0 < 0 or c1 > len(cam_b):
            continue
        l, r = phat(cam_b[c0:c1], seg, max_lag=2 * pad)
        pts.append(((s + w / 2) / SR, (c0 + l - s) / SR, r))
    res = {'offset_s': round(offset0, 5), 'drift_ppm': 0.0, 'pieces_agreeing': n_agree, 'pieces_possible': possible,
           'windows': len(pts), 'windows_used': 0, 'residual_ms_p90': None, 'drift_over_take_ms': 0.0}
    good = [(t, o, r) for t, o, r in pts if r >= 1.3 and abs(o - offset0) < search_s * 0.95]
    need = 4 if len(pts) >= 6 else 3
    if len(good) >= need:
        t = np.array([g[0] for g in good])
        o = np.array([g[1] for g in good])
        keep = np.ones(len(t), bool)
        for _ in range(4):                               # robust line: drop windows more than 3 MAD (or 15 ms) away
            b, a = np.polyfit(t[keep], o[keep], 1)
            resid = o - (a + b * t)
            mad = np.median(np.abs(resid[keep])) + 1e-6
            keep = np.abs(resid) < max(3 * 1.4826 * mad, 0.015)
            if keep.sum() < need:
                break
        if keep.sum() >= need:
            b, a = np.polyfit(t[keep], o[keep], 1)
            if keep.sum() < 6 and overlap < 120:
                b = 0.0                                   # too short to see a clock: offset only
                a = float(np.median(o[keep]))
            resid = (o - (a + b * t))[keep]
            res.update(offset_s=round(float(a), 5), drift_ppm=round(float(b) * 1e6, 1), windows_used=int(keep.sum()),
                       residual_ms_p90=round(float(np.percentile(np.abs(resid), 90)) * 1000, 2),
                       drift_over_take_ms=round(float(b) * overlap * 1000, 1))
    frac = n_agree / float(possible or 1)
    res['ok'] = bool(n_agree >= 2 and frac >= 0.5 and res['windows_used'] >= need and res['residual_ms_p90'] is not None and res['residual_ms_p90'] < 10
                     and (n_agree >= 3 or res['windows_used'] >= 4 or overlap < 6 * piece_s))
    off = res['offset_s']
    stretch = 1 + res['drift_ppm'] * 1e-6
    res['covers'] = [round(max(0.0, off), 3), round(min(len(cam) / SR, off + len(ext) / SR * stretch), 3)]
    res['overlap_s'] = round(overlap, 2)
    res['sure'] = 'sure' if res['ok'] else 'not sure'
    res['line'] = words(res, len(cam) / SR)
    return res


def words(res, cam_s=None):
    """One quiet line: "Starts 43 s after the camera; clocks drift 18 ms over the take; sure." """
    if not res.get('ok'):
        return 'This recording does not match the take: not sure where it belongs, so nothing was aligned.'
    off = res['offset_s']
    lead = ('Starts %s after the camera' % _secs(off)) if off >= 0.05 else ('Starts %s before the camera' % _secs(-off)) if off <= -0.05 \
        else 'Starts with the camera'
    d = abs(res.get('drift_over_take_ms') or 0.0)
    drift = 'clocks drift %.0f ms over the take' % d if d >= 1 else 'clocks agree'
    part = ''
    if cam_s:
        c0, c1 = res['covers']
        if c1 < cam_s - 1:
            part = '; it ends %s before the take does' % _secs(cam_s - c1)
    return '%s; %s%s; sure.' % (lead, drift, part)


def _secs(s):
    s = abs(s)
    if s < 60:
        return ('%.1f s' % s).replace('.0 s', ' s')
    if s < 120:
        return '%.0f s' % s
    return '%d min %02d s' % (int(s) // 60, int(s) % 60)


def measure(camera, recording):
    cam, ext = decode(camera), decode(recording)
    res = measure_arrays(cam, ext)
    res.update(camera_s=round(len(cam) / SR, 2), recording_s=round(len(ext) / SR, 2))
    f = audio_facts(recording) or {}
    res['recording_channels'] = f.get('channels')
    return res


def match(recording, cameras):
    """Which take(s) the recording belongs to: every camera file measured, those it is sure of kept, in camera order of
    where the recording passes through them. Returns {matches: [{camera, ...measure}], line}."""
    ext = decode(recording)
    out = []
    for cpath in cameras:
        try:
            cam = decode(cpath)
        except SyncError:
            continue
        if len(cam) < 2 * SR:
            continue
        r = measure_arrays(cam, ext)
        r.update(camera=cpath, camera_s=round(len(cam) / SR, 2))
        out.append(r)
    sure = [r for r in out if r['ok']]
    sure.sort(key=lambda r: -r['offset_s'])         # where the recording passes through them: its own time order
    names = [os.path.splitext(os.path.basename(r['camera']))[0] for r in sure]
    if not sure:
        line = 'This recording matches none of the takes; nothing was aligned.'
    elif len(sure) == 1:
        line = 'It belongs to %s. %s' % (names[0], sure[0]['line'])
    else:
        line = 'It runs through %d takes: %s.' % (len(sure), ', '.join(names))
    return {'matches': sure, 'tried': [{'camera': r['camera'], 'ok': r['ok'], 'pieces_agreeing': r['pieces_agreeing'],
                                        'pieces_possible': r['pieces_possible']} for r in out],
            'recording_s': round(len(ext) / SR, 2), 'line': line}


def apply(camera, recording, out, res=None):
    """RECORDING on the camera's clock: recording time te maps to camera time offset + te * (1 + drift). The output has
    the camera's sample rate and exact number of samples, the recording's channels; measured again afterwards."""
    res = res or measure(camera, recording)
    if not res['ok']:
        raise SyncError('not sure of the alignment: ' + res['line'])
    cf = audio_facts(camera)
    sr = cf['sample_rate']
    stretch = 1.0 + res['drift_ppm'] * 1e-6
    off = res['offset_s']
    hi = sr * 8                                        # asetrate takes whole numbers: at 384 kHz one step is 2.6 ppm
    chain = ['aresample=%d' % hi, 'asetrate=%d' % round(hi / stretch), 'aresample=%d' % sr]
    if off >= 0:
        chain.append('adelay=%dS:all=1' % round(off * sr))
    else:
        chain.append('atrim=start_sample=%d,asetpts=PTS-STARTPTS' % round(-off * sr))
    chain += ['apad=whole_len=%d' % cf['samples'], 'atrim=end_sample=%d' % cf['samples']]
    tmp = out + '.partial.wav'
    r = subprocess.run([FFMPEG, '-v', 'error', '-y', '-i', recording, '-map', '0:a:0', '-af', ','.join(chain), '-c:a', 'pcm_s24le', tmp],
                       capture_output=True, text=True)
    if r.returncode:
        raise SyncError(r.stderr[-400:])
    os.replace(tmp, out)
    check = measure(camera, out)                       # the conformed file must sit at 0 with no drift
    got = audio_facts(out)
    res['after'] = {'offset_ms': round(check['offset_s'] * 1000, 2), 'drift_ppm': check['drift_ppm'], 'ok': check['ok'],
                    'samples': got['samples'], 'same_length': got['samples'] == cf['samples']}
    res['in_sync'] = bool(check['ok'] and abs(check['offset_s']) < 0.002 and abs(check['drift_ppm']) < 5 and got['samples'] == cf['samples'])
    res['out'] = out
    return res


# ---------------------------------------------------------------------------------------------- synthetic material

def speechlike(seconds, rng, sr=SR):
    """Speech-like synthetic sound: syllable-rhythm bursts of band noise and voiced (harmonic) vowels, varying pitch."""
    n = int(seconds * sr)
    env = np.clip(signal.sosfilt(signal.butter(2, 4, fs=sr, output='sos'), rng.standard_normal(n)) * 40, 0, None)
    noise = signal.sosfilt(signal.butter(2, [150, 3000], btype='band', fs=sr, output='sos'), rng.standard_normal(n))
    f0 = 140 + 40 * np.sin(2 * np.pi * 0.3 * np.arange(n) / sr) + 20 * signal.sosfilt(signal.butter(1, 1, fs=sr, output='sos'), rng.standard_normal(n))
    ph = 2 * np.pi * np.cumsum(f0) / sr
    voiced = sum(np.sin(k * ph) / k for k in range(1, 12))
    voiced = signal.sosfilt(signal.butter(2, [300, 2500], btype='band', fs=sr, output='sos'), voiced)
    return env * (0.6 * noise / (np.std(noise) + 1e-9) + voiced / (np.std(voiced) + 1e-9))


def degrade(x, rng, sr=SR):
    """A phone in another spot of the room: different tone, a little echo, its own noise, compression."""
    y = signal.sosfilt(signal.butter(2, [300, min(2800, sr / 2 - 100)], btype='band', fs=sr, output='sos'), x)
    echo = np.zeros_like(y)
    d = int(0.037 * sr)
    echo[d:] = 0.4 * y[:-d]
    y = np.tanh(3 * (y + echo) / (np.max(np.abs(y)) + 1e-9))
    return y + 0.25 * np.std(y) * rng.standard_normal(len(y))


def shifted(cam, true_off, ppm, sr=SR, length_s=None):
    """What a second recorder would hear: started true_off s into the camera (negative: before), clock off by ppm."""
    stretch = 1 + ppm * 1e-6
    total = length_s if length_s is not None else (len(cam) / sr - max(true_off, 0) - 1) / stretch
    t_ext = np.arange(0, total, 1 / sr)
    return np.interp(true_off + t_ext * stretch, np.arange(len(cam)) / sr, cam, left=0, right=0)


def selftest(camera=None):
    rng = np.random.default_rng(7)
    ok = True

    def case(name, cam, true_off, ppm, length_s=None, expect_ok=True):
        nonlocal ok
        ext = degrade(shifted(cam, true_off, ppm, length_s=length_s), rng)
        r = measure_arrays(cam + 0.02 * np.std(cam) * rng.standard_normal(len(cam)), ext)
        e_off = abs(r['offset_s'] - true_off) * 1000
        e_ppm = abs(r['drift_ppm'] - ppm)
        good = r['ok'] and e_off < 5 and (e_ppm < 8 or r['overlap_s'] < 120)
        ok &= good
        print('%-38s true %+8.3f s %+5.0f ppm | got %+8.3f s %+6.1f ppm | err %.2f ms | %d/%d pieces | %s'
              % (name, true_off, ppm, r['offset_s'], r['drift_ppm'], e_off, r['pieces_agreeing'], r['pieces_possible'],
                 'PASS' if good else 'FAIL'))
        return r

    synth = speechlike(600, rng)
    case('starts 30 s late', synth, 30.213, 0)
    case('late + clock drift', synth, 31.5, 40)
    case('late + drift the other way', synth, 12.04, -65)
    case('starts before the camera', synth, -7.5, 20)
    case('covers only the middle of the take', synth, 200.0, 15, length_s=150)
    # spanning several takes: one long recording, two takes cut out of it
    rec = speechlike(400, rng)
    take_a, take_b = rec[int(20 * SR):int(140 * SR)], rec[int(210 * SR):int(330 * SR)]
    ext = degrade(rec, rng)
    ra, rb = measure_arrays(take_a, ext), measure_arrays(take_b, ext)
    good = ra['ok'] and rb['ok'] and abs(ra['offset_s'] + 20) < 0.005 and abs(rb['offset_s'] + 210) < 0.005
    ok &= good
    print('%-38s take A %+8.3f s, take B %+8.3f s | %s' % ('one recording across two takes', ra['offset_s'], rb['offset_s'],
                                                            'PASS' if good else 'FAIL'))
    # unrelated sound must NOT be accepted
    other = speechlike(200, np.random.default_rng(99))
    r = measure_arrays(synth, degrade(other, rng))
    bad = not r['ok']
    ok &= bad
    print('%-38s refused: %s (%d/%d pieces agree)' % ('unrelated recording', bad, r['pieces_agreeing'], r['pieces_possible']))
    print('%-38s %s' % ('the refusal in words', r['line']))
    if camera:
        cam = decode(camera)
        d = len(cam) / SR
        case('camera sound, late', cam, min(30.4, d * 0.2), 0)
        if d > 200:
            case('camera sound, late + drift', cam, 28.77, 35)
    print('SELFTEST', 'OK' if ok else 'FAILED')
    return 0 if ok else 1


def main(a):
    try:
        if a and a[0] == 'measure' and len(a) == 3:
            print(json.dumps(measure(a[1], a[2]), indent=1))
        elif a and a[0] == 'match' and len(a) >= 3:
            print(json.dumps(match(a[1], a[2:]), indent=1))
        elif a and a[0] == 'apply' and len(a) == 4:
            print(json.dumps(apply(a[1], a[2], a[3]), indent=1))
        elif a and a[0] == 'selftest':
            return selftest(a[1] if len(a) > 1 else None)
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except SyncError as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
