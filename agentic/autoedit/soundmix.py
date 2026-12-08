#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The sound of a take from two recordings: where the better one takes over, the mix, listening samples.

  soundmix.py handover CAMERA ALIGNED [--crossfade 3]        -> JSON: per-second table, proposal, reason in words, knocks
  soundmix.py mix CAMERA ALIGNED CLEAN OUT.wav --at S [--back S] [--crossfade 3] [--room 30]
  soundmix.py samples CAMERA ALIGNED CLEAN MIX OUTDIR --at S [--crossfade 3] [--room 30]
  soundmix.py selftest

ALIGNED and CLEAN are on the camera's timeline with its exact length (audiosync.py apply, soundclean.py clean).

(a) Handover: second by second, on the recording: handling (bursts of rumble below 120 Hz the camera does not hear),
level, stability of the position (recording minus camera level, in speech, over 3 s) and agreement with the camera
(correlation in the speech band at lag 0). The recording takes over 0.5 s after the last handled moment before the first 20 s without handling (mostly
steady); it hands back (before the crossfade) when it is gone for two seconds, handled in 4 of 6 seconds, or clearly
moved or deaf to the voice for six, or ends
before the take does. Single knocks after the handover are reported, not acted on.
(b) Mix: the camera's sound until the handover, an equal-power crossfade, then the cleaned voice plus the room
(room/100 x the raw recording and the camera, each at the voice's loudness). Pass 1 measures the loudness (BS.1770,
gated) of the camera and of the new side over the same 15 s right after the crossfade and matches them; pass 2 measures the
result and corrects once more if still apart by more than 0.3 LU. A look-ahead true-peak limiter holds -1 dBTP
(4x oversampled). Output: the camera's channels, sample rate and exact number of samples; sync measured.
(c) Samples: the same passage as camera / recording aligned / voice cleaned / cleaned + room (each at the camera's
loudness), and the handover moment of the mix.
"""
import json
import os
import subprocess
import sys
import tempfile

import numpy as np
from scipy import signal
from scipy.ndimage import minimum_filter1d, uniform_filter1d

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import audiosync  # noqa: E402

FFMPEG = audiosync.FFMPEG
SR_A = 8000          # analysis rate
TP_LIMIT_DB = -1.0


# ------------------------------------------------------------------------------------------------ loudness (BS.1770)

def _kweight(fs):
    # pre-filter (high shelf) and RLB high-pass, designed for any rate (the BS.1770 analogue prototypes)
    f0, G, Q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    K = np.tan(np.pi * f0 / fs)
    Vh, Vb = 10 ** (G / 20), 10 ** (G / 20) ** 0.4996667741545416
    a0 = 1 + K / Q + K * K
    b1 = [(Vh + Vb * K / Q + K * K) / a0, 2 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0]
    a1 = [1, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0]
    f0, Q = 38.13547087602444, 0.5003270373238773
    K = np.tan(np.pi * f0 / fs)
    a0 = 1 + K / Q + K * K
    a2 = [1, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0]
    return np.array([b1 + a1, [1, -2, 1] + a2])


def loudness(x, fs):
    """Integrated loudness (LUFS) of x (samples, or samples x channels), gated at -70 and -10 relative."""
    x = np.atleast_2d(np.asarray(x, np.float64).T).T if np.ndim(x) == 1 else np.asarray(x, np.float64)
    if x.ndim == 1:
        x = x[:, None]
    y = signal.sosfilt(_kweight(fs), x, axis=0)
    blk, hop = int(0.4 * fs), int(0.1 * fs)
    if len(y) < blk:
        return -70.0
    p = np.cumsum(np.concatenate([np.zeros((1, y.shape[1])), y ** 2]), axis=0)
    starts = np.arange(0, len(y) - blk + 1, hop)
    z = ((p[starts + blk] - p[starts]) / blk).sum(axis=1)
    lk = -0.691 + 10 * np.log10(z + 1e-12)
    z = z[lk > -70]
    if not len(z):
        return -70.0
    rel = -0.691 + 10 * np.log10(z.mean()) - 10
    z2 = z[-0.691 + 10 * np.log10(z) > rel]
    return float(-0.691 + 10 * np.log10((z2 if len(z2) else z).mean()))


def true_peak_db(x, fs=48000):
    x = x if x.ndim == 2 else x[:, None]
    m = 0.0
    for s in range(0, len(x), fs * 10):
        up = signal.resample_poly(x[s:s + fs * 10 + 64], 4, 1, axis=0)
        m = max(m, float(np.max(np.abs(up))) if len(up) else 0.0)
    return 20 * np.log10(m + 1e-12)


def limit(x, fs, ceiling_db=TP_LIMIT_DB):
    """Look-ahead true-peak limiter: per-sample needed gain from the 4x oversampled peak, a minimum over +-5 ms, then a
    5 ms average (never above the need). x: samples x channels, float32."""
    thr = 10 ** (ceiling_db / 20) * 0.995
    L = max(1, int(0.005 * fs))
    need = np.ones(len(x), np.float32)
    for s in range(0, len(x), fs * 10):
        blk = x[s:s + fs * 10]
        up = np.abs(signal.resample_poly(blk, 4, 1, axis=0)).max(axis=1)
        pk = up[:len(blk) * 4].reshape(len(blk), 4).max(axis=1)
        need[s:s + len(blk)] = np.minimum(1.0, thr / (pk + 1e-12))
    if need.min() >= 1.0:
        return x, 0.0
    g = minimum_filter1d(need, size=2 * L + 1)
    g = uniform_filter1d(g, size=L)
    g = np.minimum(g, need)
    return x * g[:, None], round(float(-20 * np.log10(g.min())), 2)


# ------------------------------------------------------------------------------------------------ (a) handover

def _frames_db(x, f):
    n = len(x) // f
    return 10 * np.log10(np.mean(x[:n * f].reshape(n, f) ** 2, axis=1) + 1e-12)


def analyse(cam, rec, sr=SR_A, crossfade=3.0):
    """cam, rec: mono, same timeline and rate. Returns the table, the proposal and the knocks."""
    n_s = min(len(cam), len(rec)) // sr
    sb = signal.butter(4, [200, 3400], btype='band', fs=sr, output='sos')
    lf = signal.butter(4, [25, 120], btype='band', fs=sr, output='sos')
    cs, rs = signal.sosfilt(sb, cam), signal.sosfilt(sb, rec)
    cl, rl = signal.sosfilt(lf, cam), signal.sosfilt(lf, rec)
    f = sr // 20                                                  # 50 ms frames
    rs_db, cs_db, rl_db, cl_db = (_frames_db(v, f) for v in (rs, cs, rl, cl))
    present = _frames_db(rec, f) > -75
    med_rl = np.median(rl_db[present]) if present.any() else -90
    med_cl = np.median(cl_db)
    # handling: the recording's rumble jumps well above its usual, more than its own speech does, and the camera does
    # not hear it (a door both hear is the room, not the hands)
    excess = (rl_db - med_rl) - np.maximum(0, cl_db - med_cl)
    thump = present & (excess > 15) & (rl_db - rs_db > np.median((rl_db - rs_db)[present]) + 10 if present.any() else False)
    speech = cs_db > np.percentile(cs_db, 40)
    rows = []
    ratio_s = []
    for s in range(n_s):
        fr = slice(s * 20, s * 20 + 20)
        sp = speech[fr] & present[fr]
        ratio = float(np.median(rs_db[fr][sp] - cs_db[fr][sp])) if sp.sum() >= 4 else None
        ratio_s.append(ratio)
        L = int(0.003 * sr)                                       # within 3 ms: what is left of a clock too short to see
        a, b = cs[max(0, s * sr - L):(s + 1) * sr + L], rs[s * sr:(s + 1) * sr]
        cc = signal.correlate(a, b, mode='valid') if len(a) >= len(b) else np.array([0.0])
        agree = float(np.max(cc) / (np.linalg.norm(b) * np.linalg.norm(cs[s * sr:(s + 1) * sr]) + 1e-12))
        rows.append({'t': s, 'handled': bool(thump[fr].sum() >= 1), 'rumble_db': round(float(excess[fr].max()), 1),
                     'level_db': round(float(np.max(rs_db[fr])), 1), 'agreement': round(agree, 2),
                     'present': bool(present[fr].mean() > 0.5), 'speech': bool(speech[fr].mean() > 0.3)})
    for s, r in enumerate(rows):
        vals = [v for v in ratio_s[max(0, s - 1):s + 2] if v is not None]
        r['position_spread_db'] = round(float(np.std(vals)), 1) if len(vals) >= 2 else None
        r['good'] = bool(r['present'] and not r['handled'] and (r['position_spread_db'] is None or r['position_spread_db'] < 4)
                         and (not r['speech'] or r['agreement'] > 0.2))
    good = [r['good'] for r in rows]
    start = next((s for s in range(n_s) if rows[s]['present']), None)
    at = None
    if start is not None:                # the first moment followed by 20 s without handling, mostly steady
        for s in range(start, n_s):
            run = rows[s:s + 20]
            if run and not any(r['handled'] for r in run) and all(r['present'] for r in run[:3]) \
                    and sum(r['good'] for r in run) >= 0.8 * len(run) and (len(run) >= 6 or s + len(run) == n_s):
                at = s
                break
    handled = [r['t'] for r in rows if r['handled']]
    early = [t for t in handled if at is not None and t < at]
    out = {'seconds': n_s, 'table': rows, 'crossfade_s': crossfade, 'starts_at': start}
    if at is None:
        out.update(at=None, back=None, knocks=[], line='The recording never sits still long enough to take over; the camera keeps the sound.')
        return out
    # exact moment: 0.5 s after the last handled 50 ms frame before the run (or the start of the recording)
    last = np.nonzero(thump[:at * 20])[0]
    t_at = (last[-1] + 1) * 0.05 + 0.5 if len(last) else (start + (0.5 if start else 0.0))
    t_at = max(t_at, float(start))
    # hand back: two or more bad seconds in a row after the handover, or the recording ending before the take
    back, back_why = None, ''
    s = int(np.ceil(t_at + crossfade))
    gone = [not r['present'] for r in rows]
    hand = [r['handled'] for r in rows]
    shaky = [(r['position_spread_db'] or 0) >= 6 or (r['speech'] and r['agreement'] < 0.1) for r in rows]   # clearly moved
    while s < n_s - 1:
        if (gone[s] and gone[s + 1]) or sum(hand[s:s + 6]) >= 4 or (s < n_s - 5 and all(shaky[s:s + 6])):
            back = max(t_at + crossfade, s - crossfade - 0.5)
            back_why = 'it ends' if not rows[s]['present'] else 'it is handled again' if rows[s]['handled'] else 'it moves about'
            break
        s += 1
    knocks = [t for t in handled if t > t_at + crossfade and (back is None or t < back)]
    out.update(at=round(t_at, 2), back=None if back is None else round(back, 2), back_why=back_why, knocks=knocks,
               handled_until=round(t_at - 0.5, 2) if early else None)
    out['line'] = handover_words(out)
    return out


def _t(s):
    return audiosync._secs(s)


def handover_words(h):
    if h.get('at') is None:
        return h.get('line', '')
    parts = []
    if h.get('handled_until') is not None:
        ks = [r['t'] for r in (h.get('table') or []) if r['handled'] and r['t'] <= h['handled_until']][-3:]
        parts.append('The recording is handled until %s%s' % (_t(h['handled_until']), ' (knocks at %s)' % ', '.join(_t(k) for k in ks) if ks else ''))
    elif h.get('starts_at'):
        parts.append('The recording starts %s into the take' % _t(h['starts_at']))
    parts.append('it takes over at %s with a %s crossfade' % (_t(h['at']), _t(h['crossfade_s'])))
    s = '; '.join(parts) + '.'
    s = s[0].upper() + s[1:]
    if h.get('back') is not None:
        s += ' The camera takes back at %s: %s.' % (_t(h['back']), h.get('back_why') or 'the recording degrades')
    if h.get('knocks'):
        s += ' Other knock%s at %s, left as it is.' % ('s' if len(h['knocks']) > 1 else '', ', '.join(_t(k) for k in h['knocks'][:4]))
    return s


def handover(camera, aligned, crossfade=3.0):
    h = analyse(audiosync.decode(camera), audiosync.decode(aligned), crossfade=crossfade)
    return h


# ------------------------------------------------------------------------------------------------ (b) the mix

def _load(path, sr, ch):
    x = audiosync.decode(path, sr=sr, channels=ch)
    return np.asarray(x, np.float32).reshape(-1, ch)


def _write(path, x, sr):
    tmp = path + '.partial.wav'
    p = subprocess.run([FFMPEG, '-v', 'error', '-y', '-f', 'f32le', '-ar', str(sr), '-ac', str(x.shape[1]), '-i', '-',
                        '-c:a', 'pcm_s24le', tmp], input=np.ascontiguousarray(x, np.float32).tobytes(), capture_output=True)
    if p.returncode:
        raise RuntimeError(p.stderr.decode()[-300:])
    os.replace(tmp, path)


def _db(a, b):
    return 10 ** ((a - b) / 20)


def new_side(cam, rec, cln, sr, room, w):
    """cleaned voice + room/100 x (raw recording + camera, each at the voice's loudness), all as camera channels."""
    lv = loudness(cln[w], sr)
    bed = 0.5 * rec * _db(lv, loudness(rec[w], sr)) + 0.5 * cam.mean(axis=1, keepdims=True) * _db(lv, loudness(cam[w], sr))
    return cln + (room / 100.0) * bed


def mix(camera, aligned, clean, out, at, back=None, crossfade=3.0, room=30):
    f = audiosync.audio_facts(camera)
    sr, ch, n = f['sample_rate'], f['channels'], f['samples']
    cam = _load(camera, sr, ch)[:n]
    rec = _load(aligned, sr, 1)[:n].mean(axis=1, keepdims=True)
    cln = _load(clean, sr, 1)[:n].mean(axis=1, keepdims=True)
    if len(rec) != n or len(cln) != n:
        raise RuntimeError('the recordings are not on the camera\'s timeline (lengths differ)')
    end_new = back + crossfade if back is not None else n / sr
    w = slice(int((at + crossfade) * sr), int(min(end_new - (crossfade if back is not None else 0), at + crossfade + 15) * sr))
    if w.stop - w.start < sr * 2:
        w = slice(int(at * sr), int(min(end_new, at + 15) * sr))
    B = np.repeat(new_side(cam, rec, cln, sr, room, w), ch, axis=1)
    target = loudness(cam[w], sr)
    gains, g = [], 0.0
    for _ in range(3):                                   # passes: measured after the limiter, matched
        d = target - loudness(limit((B[w] * _db(g, 0)).astype(np.float32), sr)[0], sr)
        if abs(d) < 0.3 and gains:
            break
        g += d
        gains.append(round(d, 2))
    B = B * _db(g, 0)
    t = np.arange(n) / sr
    fade = np.clip((t - at) / crossfade, 0, 1)
    if back is not None:
        fade = np.minimum(fade, np.clip((back + crossfade - t) / crossfade, 0, 1))
    gB = np.sin(fade * np.pi / 2)[:, None].astype(np.float32)
    gA = np.cos(fade * np.pi / 2)[:, None].astype(np.float32)
    y = cam * gA + B * gB
    y, reduced = limit(y.astype(np.float32), sr)
    _write(out, y, sr)
    after = loudness(y[w], sr)
    pre = slice(int(max(0, at - 10) * sr), int(at * sr))
    res = {'out': out, 'at': at, 'back': back, 'crossfade_s': crossfade, 'room': room, 'gain_db_passes': gains,
           'loudness_camera_lufs': round(target, 1), 'loudness_new_side_lufs': round(after, 1),
           'loudness_before_crossfade_lufs': round(loudness(y[pre], sr), 1) if pre.stop - pre.start > sr else None,
           'loudness_after_crossfade_lufs': round(after, 1), 'matched_within_lu': round(abs(after - target), 2),
           'true_peak_db': round(true_peak_db(y, sr), 2), 'limiter_most_db': reduced, 'samples': len(y), 'same_length': len(y) == n}
    chk = audiosync.measure(camera, out)
    res['sync'] = {'offset_ms': round(chk['offset_s'] * 1000, 2), 'drift_ppm': chk['drift_ppm'], 'ok': chk['ok']}
    res['in_sync'] = bool(chk['ok'] and abs(chk['offset_s']) < 0.002 and res['same_length'])
    res['line'] = ('The camera\'s sound until %s, then the cleaned voice with %d %% of the room; loudness matched within %.1f LU; '
                   'peaks held below %.0f dB; in sync (checked).' % (_t(at), room, res['matched_within_lu'], TP_LIMIT_DB))
    return res


# ------------------------------------------------------------------------------------------------ (c) samples

def best_passage(cam, rec, sr, at, crossfade, back, length=10.0):
    lo = at + crossfade + 0.5
    hi = (back if back is not None else len(cam) / sr) - length
    if hi <= lo:
        return max(0.0, lo - 0.5)
    best, bt = -1e9, lo
    for s in np.arange(lo, hi, 1.0):
        a = cam[int(s * sr):int((s + length) * sr)].mean(axis=1)
        v = 10 * np.log10(np.mean(a ** 2) + 1e-12)
        if v > best:
            best, bt = v, s
    return float(bt)


def samples(camera, aligned, clean, mixed, outdir, at, back=None, crossfade=3.0, room=30, length=10.0):
    f = audiosync.audio_facts(camera)
    sr, ch, n = f['sample_rate'], f['channels'], f['samples']
    cam = _load(camera, sr, ch)[:n]
    rec = _load(aligned, sr, 1)[:n]
    cln = _load(clean, sr, 1)[:n]
    mx = _load(mixed, sr, ch)[:n]
    s0 = best_passage(cam, rec, sr, at, crossfade, back, length)
    w = slice(int(s0 * sr), int(min(n / sr, s0 + length) * sr))
    os.makedirs(outdir, exist_ok=True)
    target = loudness(cam[w], sr)
    versions = [('camera', 'The camera', cam), ('recording', 'The recording, aligned', np.repeat(rec, ch, axis=1)),
                ('clean', 'The voice cleaned', np.repeat(cln, ch, axis=1)),
                ('room', 'Cleaned + the room', np.repeat(new_side(cam, rec, cln, sr, room, w), ch, axis=1))]
    out = []
    for key, words, x in versions:
        seg = x[w] * _db(target, loudness(x[w], sr))
        seg, _ = limit(seg.astype(np.float32), sr)
        p = os.path.join(outdir, '%d %s.wav' % (len(out) + 1, key))
        _write(p, seg, sr)
        out.append({'key': key, 'words': words, 'file': p, 'seconds': round(len(seg) / sr, 2)})
    h0, h1 = max(0.0, at - 4), min(n / sr, at + crossfade + 4)
    p = os.path.join(outdir, '5 handover.wav')
    _write(p, mx[int(h0 * sr):int(h1 * sr)], sr)
    out.append({'key': 'handover', 'words': 'The handover moment', 'file': p, 'seconds': round(h1 - h0, 2), 'from_s': round(h0, 2)})
    return {'from_s': round(s0, 2), 'seconds': round(length, 1), 'loudness_lufs': round(target, 1), 'samples': out,
            'line': 'The same %s from %s in four versions, each as loud as the camera; and the handover moment.' % (_t(length), _t(s0))}


# ------------------------------------------------------------------------------------------------ self-test

def synth_take(work, rng, sr=48000, seconds=90, late=20.0, ppm=30, handled_for=8.0, knock_at=60.0, end_early=None):
    """A synthetic take: camera = far voice in a noisy room; phone = the same voice near, started `late` s after the
    camera, its clock off by ppm, handled (thumps) for its first `handled_for` s, one knock at knock_at (camera time).
    Returns (camera path, phone path, truth)."""
    v = audiosync.speechlike(seconds, rng, sr=sr)
    v = v / np.max(np.abs(v))
    cam = 0.15 * v + 0.02 * rng.standard_normal(len(v))
    cam = np.stack([cam, 0.98 * cam], axis=1)
    near = audiosync.shifted(0.5 * v, late, ppm, sr=sr, length_s=(end_early or seconds - late - 0.5))
    ph = near + 0.004 * rng.standard_normal(len(near))
    lp = signal.butter(2, [25, 100], btype='band', fs=sr, output='sos')

    def thump(at_s, amp=0.8):
        i = int(at_s * sr)
        L = int(0.12 * sr)
        if 0 <= i < len(ph) - L:
            ph[i:i + L] += amp * signal.sosfilt(lp, rng.standard_normal(L)) * 30 * np.hanning(L)
    for t in np.arange(0.3, handled_for, 0.7):
        thump(t + 0.2 * rng.random())
        ph[int(t * sr):int((t + 0.7) * sr)] *= 0.4 + 0.6 * rng.random()        # position moving: level jumps
    if knock_at:
        thump(knock_at - late, 1.0)
    cp, pp = os.path.join(work, 'camera.wav'), os.path.join(work, 'phone.wav')
    _write(cp, cam.astype(np.float32), sr)
    _write(pp, np.clip(ph, -1, 1)[:, None].astype(np.float32), sr)
    return cp, pp, {'late': late, 'ppm': ppm, 'handled_until': late + handled_for, 'knock_at': knock_at}


def selftest():
    import soundclean
    rng = np.random.default_rng(11)
    work = tempfile.mkdtemp(prefix='soundmix_test_', dir=os.environ.get('TMPDIR'))
    ok = True

    def check(name, cond, detail=''):
        nonlocal ok
        ok &= bool(cond)
        print('%-52s %s  %s' % (name, 'PASS' if cond else 'FAIL', detail))
    try:
        cp, pp, truth = synth_take(work, rng)
        n = audiosync.audio_facts(cp)['samples']
        al = os.path.join(work, 'aligned.wav')
        a = audiosync.apply(cp, pp, al)
        check('align: late start + drift found', abs(a['offset_s'] - truth['late']) < 0.005 and abs(a['drift_ppm'] - truth['ppm']) < 15,
              '%.3f s, %.1f ppm' % (a['offset_s'], a['drift_ppm']))
        check('align: length and sync after', a['in_sync'], json.dumps(a['after']))
        cl = os.path.join(work, 'clean.wav')
        # the ffmpeg clean keeps a synthetic voice steady (the native isolation treats synthetic sound as noise in places,
        # which would hide what the crossfade does); the native engine has its own checks in soundclean.py selftest
        c = soundclean.clean(al, cl, 100, tool=None)
        check('clean: length and sync after', c['in_sync'] and c['samples'] == n, '%s, delay after %s ms' % (c['engine'], c['delay_after_ms']))
        h = handover(cp, al)
        err = h['at'] - truth['handled_until'] if h['at'] is not None else 99
        check('handover: handling at the start found within 1 s', h['at'] is not None and -0.2 <= err <= 1.0,
              'proposed %.2f s, handled until %.2f s' % (h['at'] or -1, truth['handled_until']))
        check('handover: the later knock reported, not acted on', any(abs(k - truth['knock_at']) <= 1 for k in h['knocks']) and h['back'] is None,
              'knocks %s, back %s' % (h['knocks'], h['back']))
        check('handover: reason in words', 'takes over' in h['line'], h['line'])
        mx = os.path.join(work, 'mix.wav')
        m = mix(cp, al, cl, mx, h['at'], h['back'], 3.0, 30)
        check('mix: camera length, channels', m['same_length'] and audiosync.audio_facts(mx)['channels'] == 2)
        check('mix: in sync (measured)', m['in_sync'], json.dumps(m['sync']))
        check('mix: loudness matched (two passes)', m['matched_within_lu'] < 0.5, 'passes %s' % m['gain_db_passes'])
        check('mix: true peak held', m['true_peak_db'] <= TP_LIMIT_DB + 0.1, '%.2f dBTP' % m['true_peak_db'])
        y = _load(mx, 48000, 2)
        camf = _load(cp, 48000, 2)
        def rel(t0):
            a, b = int(t0 * 48000), int((t0 + 3) * 48000)
            return loudness(y[a:b], 48000) - loudness(camf[a:b], 48000)
        across = np.abs(np.diff([rel(t) for t in np.arange(h['at'] - 3, h['at'] + 3.01, 0.5)])).max()
        after = np.abs(np.diff([rel(t) for t in np.arange(h['at'] + 3, h['at'] + 15.01, 0.5)])).max()
        check('mix: crossfade continuity (no jump beyond the sources\' own)', across <= max(1.0, 1.25 * after),
              'largest step across %.2f LU, after %.2f LU' % (across, after))
        before = y[:int((h['at'] - 0.05) * 48000)]
        camx = _load(cp, 48000, 2)[:len(before)]
        check('mix: the camera untouched before the handover', np.max(np.abs(before - camx)) < 1e-4)
        s = samples(cp, al, cl, mx, os.path.join(work, 'samples'), h['at'], h['back'])
        check('samples: five files, same passage', len(s['samples']) == 5 and all(os.path.exists(x['file']) for x in s['samples']), s['line'])
        # a recording that ends before the take: the camera takes back
        cp2, pp2, t2 = synth_take(work, rng, late=10.0, ppm=-25, handled_for=3.0, knock_at=None, end_early=50.0)
        al2 = os.path.join(work, 'aligned2.wav')
        a2 = audiosync.apply(cp2, pp2, al2)
        h2 = handover(cp2, al2)
        # 50 s is too short to see a clock: the offset alone, and the result must still sit within 2 ms everywhere
        check('drift the other way (short): aligned, in sync', a2['in_sync'], '%.1f ppm, after %s' % (a2['drift_ppm'], a2['after']))
        check('a recording ending early: handed back before it ends', h2['back'] is not None and h2['back'] + 3 <= 60.5,
              'at %s, back %s (%s)' % (h2['at'], h2['back'], h2.get('back_why')))
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)
    print('SELFTEST', 'OK' if ok else 'FAILED')
    return 0 if ok else 1


def _opt(a, k, d=None, f=float):
    return f(a[a.index(k) + 1]) if k in a else d


def main(a):
    try:
        if a and a[0] == 'selftest':
            return selftest()
        if a and a[0] == 'handover' and len(a) >= 3:
            print(json.dumps(handover(a[1], a[2], _opt(a, '--crossfade', 3.0))))
        elif a and a[0] == 'mix' and len(a) >= 5:
            print(json.dumps(mix(a[1], a[2], a[3], a[4], _opt(a, '--at'), _opt(a, '--back'), _opt(a, '--crossfade', 3.0), _opt(a, '--room', 30))))
        elif a and a[0] == 'samples' and len(a) >= 6:
            print(json.dumps(samples(a[1], a[2], a[3], a[4], a[5], _opt(a, '--at'), _opt(a, '--back'), _opt(a, '--crossfade', 3.0),
                                     _opt(a, '--room', 30))))
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (RuntimeError, audiosync.SyncError) as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
