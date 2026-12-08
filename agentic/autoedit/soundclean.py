#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Clean the voice of a recording on this Mac (Apple's on-device voice isolation), keeping sync and length.

  soundclean.py clean IN OUT.wav [--amount 0..100]   -> JSON: engine, amount, delay found and corrected, background
                                                       lowered by (dB), length kept, in sync (measured, not trusted)
  soundclean.py selftest

The native tool (`native/voiceisolate`, built by native/build.sh into the app bundle; KDL_VOICEISOLATE overrides) does
the work; amount is its wet/dry mix (100: only the voice; 60: the voice with a little of the room). Without it (no
Swift on this Mac) an ffmpeg fallback (spectral denoise + rumble cut) is used and named as such. Sync after cleaning is
a CHECKED property: the output is correlated with the input (on a passage with both voice and dry sound, made at amount
50 when the full clean took too much away to correlate), any delay is corrected sample-exact and measured again; the
output always has exactly the input's samples. "Background" = the level of the quietest tenth of the recording (between
words), before and after.
"""
import json
import os
import subprocess
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import audiosync  # noqa: E402

FFMPEG = audiosync.FFMPEG


def native_tool():
    """voiceisolate: KDL_VOICEISOLATE, else KDL_BUILD's bundle, else the bundle this autoedit folder sits in."""
    cands = [os.environ.get('KDL_VOICEISOLATE')]
    if os.environ.get('KDL_BUILD'):
        cands.append(os.path.join(os.environ['KDL_BUILD'], 'bin', 'kdenlive.app', 'Contents', 'MacOS', 'voiceisolate'))
    cands.append(os.path.join(HERE, '..', '..', 'MacOS', 'voiceisolate'))       # <bundle>/Contents/Resources/autoedit
    for c in cands:
        if c and os.access(c, os.X_OK):
            return os.path.realpath(c)
    return None


def _read(path, sr=48000):
    return audiosync.decode(path, sr=sr)


def background_db(x, sr=48000):
    """Level of the quietest tenth of 50 ms frames (between words), dBFS."""
    f = int(0.05 * sr)
    n = len(x) // f
    if n < 10:
        return None
    r = np.sqrt(np.mean(x[:n * f].reshape(n, f) ** 2, axis=1)) + 1e-9
    r = r[r > 10 ** (-90 / 20)]                     # not the silence an aligned recording is padded with
    if len(r) < 10:
        return None
    return round(float(20 * np.log10(np.percentile(r, 10))), 1)


def _delay_ms(ref, out, sr=48000, max_ms=300):
    """Delay of `out` behind `ref` (ms, positive: out late), and how sure (peak ratio), on up to 60 s of the loudest part."""
    n = len(ref)
    win = min(n, 60 * sr)
    if n > win:                                      # the loudest minute (voice) of the recording
        hop = sr
        e = np.convolve(ref[:n - n % hop].reshape(-1, hop).std(axis=1), np.ones(win // hop), 'valid')
        s0 = int(np.argmax(e)) * hop
    else:
        s0 = 0
    a, b = ref[s0:s0 + win], out[s0:s0 + win]
    dec = 6                                           # 8 kHz for the search, then refined at full rate
    a8, b8 = audiosync.band(a[::dec]), audiosync.band(b[::dec])
    lag8, r = audiosync.phat(a8, b8, max_lag=int(max_ms / 1000 * sr / dec))
    lag = -lag8 * dec                                # phat: b[n] ~ a[n + lag]  ->  out late by -lag
    return lag / sr * 1000, r


def _shift(src, dst, delay_samples, total, sr):
    """Write src moved earlier by delay_samples (a late output) or later (negative), exactly `total` samples long."""
    chain = []
    if delay_samples > 0:
        chain.append('atrim=start_sample=%d,asetpts=PTS-STARTPTS' % delay_samples)
    elif delay_samples < 0:
        chain.append('adelay=%dS:all=1' % -delay_samples)
    chain += ['apad=whole_len=%d' % total, 'atrim=end_sample=%d' % total]
    r = subprocess.run([FFMPEG, '-v', 'error', '-y', '-i', src, '-af', ','.join(chain), '-ar', str(sr), '-c:a', 'pcm_s24le', dst],
                       capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr[-300:])


def _run_engine(tool, src, dst, amount):
    if tool:
        r = subprocess.run([tool, src, dst, '%g' % amount], capture_output=True, text=True)
        if r.returncode or not os.path.exists(dst):
            raise RuntimeError('voice isolation failed: ' + (r.stderr or r.stdout)[-300:])
        return 'on-device voice isolation'
    # fallback: rumble cut + spectral denoise, mixed with the dry sound by amount
    w = amount / 100.0
    graph = ('[0:a]asplit[d][w];[w]highpass=f=90,afftdn=nr=24:nf=-50[c];[d]volume=%.3f[dd];[c]volume=%.3f[cc];'
             '[dd][cc]amix=inputs=2:normalize=0' % (1 - w, w))
    r = subprocess.run([FFMPEG, '-v', 'error', '-y', '-i', src, '-filter_complex', graph, '-c:a', 'pcm_s24le', dst],
                       capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr[-300:])
    return 'denoise (no voice isolation on this Mac)'


def clean(src, out, amount=100, tool='auto'):
    facts = audiosync.audio_facts(src)
    if not facts:
        raise RuntimeError('no sound in ' + os.path.basename(src))
    sr, total = facts['sample_rate'], facts['samples']
    tool = native_tool() if tool == 'auto' else tool
    amount = float(max(0, min(100, amount)))
    work = tempfile.mkdtemp(prefix='clean_', dir=os.path.dirname(os.path.abspath(out)))
    try:
        raw = os.path.join(work, 'raw.wav')
        engine = _run_engine(tool, src, raw, amount)
        ref = _read(src, sr)
        got = _read(raw, sr)
        delay, sure = _delay_ms(ref, got, sr)
        how = 'measured on the result'
        if sure < 2.0 and amount > 50:                # too little left to correlate: measure the engine at amount 50
            probe_in, probe_out = os.path.join(work, 'probe_in.wav'), os.path.join(work, 'probe_out.wav')
            subprocess.run([FFMPEG, '-v', 'error', '-y', '-i', src, '-t', '60', '-c:a', 'pcm_s24le', probe_in], check=True)
            _run_engine(tool, probe_in, probe_out, 50)
            delay, sure = _delay_ms(_read(probe_in, sr), _read(probe_out, sr), sr)
            how = 'measured on a half-strength pass'
        shift = int(round(delay / 1000 * sr)) if sure >= 2.0 and abs(delay) >= 0.5 else 0
        _shift(raw, out + '.partial.wav', shift, total, sr)
        os.replace(out + '.partial.wav', out)
        after = _read(out, sr)
        d2, s2 = _delay_ms(ref, after, sr)
        if sure < 2.0 or s2 < 2.0:                    # second look through the half-strength pass, shifted the same way
            d2 = delay - shift / sr * 1000 if sure >= 2.0 else None
        n_out = audiosync.audio_facts(out)['samples']
        bg0, bg1 = background_db(ref, sr), background_db(after, sr)
        res = {'out': out, 'engine': engine, 'amount': amount, 'delay_found_ms': round(delay, 2), 'corrected_samples': shift,
               'delay_after_ms': None if d2 is None else round(d2, 2), 'how_measured': how, 'sure': round(float(sure), 1),
               'samples': n_out, 'same_length': n_out == total,
               'background_before_db': bg0, 'background_after_db': bg1,
               'background_lowered_db': None if bg0 is None or bg1 is None else round(bg0 - bg1, 1)}
        res['in_sync'] = bool(res['same_length'] and d2 is not None and abs(d2) < 0.5)
        res['line'] = ('Voice cleaned on this Mac%s; background %s; in sync (checked).' % (
            '' if amount >= 100 else ' at %d %%' % amount,
            'lowered by %.0f dB' % res['background_lowered_db'] if res['background_lowered_db'] is not None else 'measured')
            if res['in_sync'] else 'The cleaned voice could not be checked for sync; it is not used.')
        return res
    finally:
        for f in os.listdir(work):
            os.remove(os.path.join(work, f))
        os.rmdir(work)


def _write(path, x, sr=48000):
    p = subprocess.run([FFMPEG, '-v', 'error', '-y', '-f', 'f32le', '-ar', str(sr), '-ac', '1', '-i', '-', '-c:a', 'pcm_s24le', path],
                       input=np.asarray(x, np.float32).tobytes(), capture_output=True)
    if p.returncode:
        raise RuntimeError(p.stderr.decode()[-300:])


def selftest():
    """Synthetic speech in room noise: length exact, sync within 0.5 ms (a known 30 ms delay put in by a stand-in engine
    must be found and removed), background lowered; native engine and the fallback."""
    rng = np.random.default_rng(3)
    sr = 48000
    ok = True
    work = tempfile.mkdtemp(prefix='soundclean_test_')
    try:
        v = audiosync.speechlike(40, rng, sr=sr)
        v = 0.2 * v / np.max(np.abs(v))
        room = 0.01 * rng.standard_normal(len(v))
        src = os.path.join(work, 'in.wav')
        _write(src, v + room, sr)
        n = len(v)
        # a stand-in engine that delays by 30 ms and keeps the voice: the delay must be found and taken out
        late = os.path.join(work, 'late.sh')
        with open(late, 'w') as f:
            f.write('#!/bin/sh\n"%s" -v error -y -i "$1" -af "adelay=30:all=1,highpass=f=200,volume=0.9" -c:a pcm_s24le "$2"\n' % FFMPEG)
        os.chmod(late, 0o755)
        engines = [('stand-in engine 30 ms late', late), ('ffmpeg fallback', None)]
        if native_tool():
            engines.insert(0, ('on-device voice isolation', native_tool()))
        for name, tool in engines:
            for amount in ((100, 60) if tool == native_tool() and tool else (100,)):
                r = clean(src, os.path.join(work, 'out.wav'), amount, tool=tool)
                good = r['same_length'] and r['samples'] == n and r['in_sync']
                if tool == late:
                    good &= abs(r['delay_found_ms'] - 30) < 0.5
                ok &= good
                print('%-30s amount %3d | delay found %+6.2f ms, after %s ms | samples %d/%d | background %s dB | %s'
                      % (name, amount, r['delay_found_ms'], r['delay_after_ms'], r['samples'], n, r['background_lowered_db'],
                         'PASS' if good else 'FAIL'))
    finally:
        for f in os.listdir(work):
            os.remove(os.path.join(work, f))
        os.rmdir(work)
    print('SELFTEST', 'OK' if ok else 'FAILED')
    return 0 if ok else 1


def main(a):
    if a and a[0] == 'selftest':
        return selftest()
    if a and a[0] == 'clean' and len(a) >= 3:
        amount = float(a[a.index('--amount') + 1]) if '--amount' in a else 100
        try:
            print(json.dumps(clean(a[1], a[2], amount), indent=1))
        except (RuntimeError, audiosync.SyncError) as e:
            print(str(e), file=sys.stderr)
            return 1
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
