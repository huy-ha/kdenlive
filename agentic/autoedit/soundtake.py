#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""A better sound recording for a take: the steps the app's sound.* tools run (README "sound"). Prints one JSON object.

  soundtake.py arrived ROOT [--file F] [--takes a,b] -> a recording arrives (a file, else the newest sound in Downloads):
                                                       matched to its take(s) by content, aligned, handover proposed
  soundtake.py align ROOT --take T [--file F]
  soundtake.py clean ROOT --take T [--amount 0..100]
  soundtake.py handover ROOT --take T [--move S | --at S] [--back S|none]
  soundtake.py mix ROOT --take T [--room 0..100]
  soundtake.py samples ROOT --take T
  soundtake.py use ROOT --take T --choice camera|mix|clean [--words W] [--by user] [--aac KBPS]
  soundtake.py state ROOT [--take T]
  soundtake.py chosen ROOT T                         -> the sound an export of take T carries (export.py reads it)

ROOT is the film's library (clips.json: the takes, `clip` and `source_path`). Everything for a take lives in
ROOT/sound/<take>/ (state.json, aligned.wav, clean.wav, mix.wav, mix-clean.wav, samples/). Every step keeps the
camera's exact length and is measured for sync; the choice of sound is the artist's (`--by user`), never an agent's.
"""
import glob
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import audiosync  # noqa: E402
import soundclean  # noqa: E402
import soundmix  # noqa: E402

AUDIO_EXT = ('.m4a', '.wav', '.mp3', '.aac', '.caf', '.aif', '.aiff', '.flac', '.mp4', '.mov')
CHOICES = {'camera': "the camera's sound", 'mix': 'the mix (cleaned voice with the room)', 'clean': 'the fully cleaned voice'}


class Problem(RuntimeError):
    pass


def _takes(root):
    p = os.path.join(root, 'clips.json')
    if not os.path.exists(p):
        raise Problem('your footage has not arrived yet')
    return {r['clip']: r for r in json.load(open(p)) if r.get('source_path')}


def _dir(root, take):
    d = os.path.join(root, 'sound', take)
    os.makedirs(d, exist_ok=True)
    return d


def load(root, take):
    p = os.path.join(root, 'sound', take, 'state.json')
    return json.load(open(p)) if os.path.exists(p) else {'take': take}


def save(root, take, st):
    p = os.path.join(_dir(root, take), 'state.json')
    st['updated'] = time.strftime('%Y-%m-%dT%H:%M:%S')
    json.dump(st, open(p + '.tmp', 'w'), indent=1)
    os.replace(p + '.tmp', p)
    return st


def _camera(root, take):
    t = _takes(root).get(take)
    if not t:
        raise Problem('there is no take called %s' % take)
    if not os.path.exists(t['source_path']):
        raise Problem('the camera file of %s is not where it was' % take)
    return t['source_path']


def newest_download(max_age_h=72):
    d = os.environ.get('KDL_DOWNLOADS') or os.path.expanduser('~/Downloads')
    files = [f for f in glob.glob(os.path.join(d, '*')) if f.lower().endswith(AUDIO_EXT) and os.path.isfile(f)]
    files = [f for f in files if time.time() - os.path.getmtime(f) < max_age_h * 3600 and not f.lower().endswith(('.mp4', '.mov'))]
    return max(files, key=os.path.getmtime) if files else None


def _keep(root, src):
    """The recording kept with the film (a copy; the original stays where it was), checked by size."""
    d = os.path.join(root, 'sound', 'recordings')
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, os.path.basename(src))
    if os.path.realpath(src) != os.path.realpath(dst):
        if not (os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(src)):
            shutil.copy2(src, dst + '.partial')
            os.replace(dst + '.partial', dst)
        if os.path.getsize(dst) != os.path.getsize(src):
            raise Problem('the copy of the recording is not complete')
    return dst


def align(root, take, recording, measured=None):
    cam = _camera(root, take)
    out = os.path.join(_dir(root, take), 'aligned.wav')
    r = audiosync.apply(cam, recording, out, measured)
    st = load(root, take)
    for k in ('clean', 'mix', 'samples'):                  # made from an older alignment: no longer true
        st.pop(k, None)
    st['recording'] = {'file': recording, 'name': os.path.basename(recording)}
    st['align'] = {k: r.get(k) for k in ('offset_s', 'drift_ppm', 'drift_over_take_ms', 'covers', 'overlap_s', 'pieces_agreeing',
                                          'pieces_possible', 'windows_used', 'residual_ms_p90', 'after', 'in_sync', 'line', 'ok')}
    st['align']['file'] = out
    h = soundmix.handover(cam, out)
    st['handover'] = _hv(h)
    save(root, take, st)
    return st


def _hv(h):
    return {k: h.get(k) for k in ('at', 'back', 'back_why', 'knocks', 'handled_until', 'starts_at', 'crossfade_s', 'line', 'seconds')} | {
        'proposed_at': h.get('at'), 'proposed_back': h.get('back'), 'table': h.get('table')}


def arrived(root, file=None, takes=None):
    src = file or newest_download()
    if not src or not os.path.exists(src):
        raise Problem('no new sound recording was found in Downloads')
    allt = _takes(root)
    names = [t for t in (takes or allt.keys()) if t in allt and os.path.exists(allt[t]['source_path'])]
    if not names:
        raise Problem('there are no takes to match it with')
    kept = _keep(root, src)
    m = audiosync.match(kept, [allt[t]['source_path'] for t in names])
    by_path = {allt[t]['source_path']: t for t in names}
    done = []
    for r in m['matches']:
        take = by_path[r['camera']]
        st = align(root, take, kept, r)
        done.append({'take': take, 'line': st['align']['line'], 'handover': st['handover']['line'], 'in_sync': st['align']['in_sync']})
    if not done:
        line = 'This recording (%s) matches none of the takes; nothing was aligned.' % os.path.basename(src)
    elif len(done) == 1:
        line = done[0]['line']
    else:
        line = 'It runs through %d takes (%s); each aligned.' % (len(done), ', '.join(d['take'] for d in done))
    return {'recording': os.path.basename(src), 'takes': done, 'line': line, 'tried': len(names)}


def _need(st, key, what):
    if not st.get(key):
        raise Problem(what)


def clean(root, take, amount=100):
    st = load(root, take)
    _need(st, 'align', 'no recording is aligned with this take yet')
    out = os.path.join(_dir(root, take), 'clean.wav')
    r = soundclean.clean(st['align']['file'], out, amount)
    if not r['in_sync']:
        os.remove(out)
        raise Problem(r['line'])
    st['clean'] = {k: r[k] for k in ('engine', 'amount', 'delay_found_ms', 'corrected_samples', 'delay_after_ms', 'background_lowered_db',
                                     'background_before_db', 'background_after_db', 'in_sync', 'line')} | {'file': out}
    st.pop('mix', None)
    st.pop('samples', None)
    return save(root, take, st)


def handover(root, take, move=None, at=None, back='keep'):
    st = load(root, take)
    _need(st, 'handover', 'no recording is aligned with this take yet')
    h = st['handover']
    n = h.get('seconds') or 0
    if move is not None:
        h['at'] = round(max(0.0, (h['at'] or 0) + move), 2)
    if at is not None:
        h['at'] = round(max(0.0, at), 2)
    if back != 'keep':
        h['back'] = None if back in (None, 'none') else round(float(back), 2)
    if h.get('starts_at') is not None and h['at'] is not None and h['at'] < h['starts_at']:
        h['at'] = float(h['starts_at'])
    if h.get('back') is not None and h['at'] is not None and h['back'] < h['at'] + h['crossfade_s']:
        raise Problem('the camera cannot take back before the recording has taken over')
    if n and h['at'] is not None and h['at'] > n - h['crossfade_s']:
        raise Problem('that is after the end of the take')
    moved = h['at'] != h.get('proposed_at')
    h['line'] = (soundmix.handover_words(h) if not moved else
                 'It takes over at %s (you moved it %s from the proposed %s).' % (
                     audiosync._secs(h['at']), 'later' if h['at'] > (h.get('proposed_at') or 0) else 'earlier',
                     audiosync._secs(h.get('proposed_at') or 0)))
    h['moved_by_artist'] = moved
    st['handover'] = h
    st.pop('mix', None)
    st.pop('samples', None)
    return save(root, take, st)


def mix(root, take, room=None):
    st = load(root, take)
    _need(st, 'align', 'no recording is aligned with this take yet')
    if not st.get('clean'):
        st = clean(root, take, 100)
    h = st['handover']
    if h.get('at') is None:
        raise Problem(h.get('line') or 'the recording never takes over')
    room = float(room if room is not None else (st.get('mix') or {}).get('room', 30))
    cam = _camera(root, take)
    d = _dir(root, take)
    r = soundmix.mix(cam, st['align']['file'], st['clean']['file'], os.path.join(d, 'mix.wav'), h['at'], h.get('back'), h['crossfade_s'], room)
    r0 = soundmix.mix(cam, st['align']['file'], st['clean']['file'], os.path.join(d, 'mix-clean.wav'), h['at'], h.get('back'), h['crossfade_s'], 0)
    if not (r['in_sync'] and r0['in_sync']):
        raise Problem('the mix could not be checked for sync; it is not used')
    keep = ('room', 'at', 'back', 'crossfade_s', 'gain_db_passes', 'loudness_camera_lufs', 'matched_within_lu', 'true_peak_db',
            'limiter_most_db', 'in_sync', 'line', 'sync')
    st['mix'] = {k: r[k] for k in keep} | {'file': r['out'], 'clean_file': r0['out']}
    st.pop('samples', None)
    return save(root, take, st)


def samples(root, take):
    st = load(root, take)
    if not st.get('mix'):
        st = mix(root, take)
    h = st['handover']
    r = soundmix.samples(_camera(root, take), st['align']['file'], st['clean']['file'], st['mix']['file'],
                         os.path.join(_dir(root, take), 'samples'), h['at'], h.get('back'), h['crossfade_s'], st['mix']['room'])
    st['samples'] = r
    return save(root, take, st)


def use(root, take, choice, words='', by='user', aac=None):
    if choice not in CHOICES:
        raise Problem('the choices are: the camera, the mix, the fully cleaned voice')
    if by != 'user':
        raise Problem('only the artist chooses the sound of a take')
    st = load(root, take)
    if choice != 'camera':
        if not st.get('mix'):
            st = mix(root, take)
        f = st['mix']['file'] if choice == 'mix' else st['mix']['clean_file']
        if not os.path.exists(f):
            raise Problem('that sound is no longer there; make the mix again')
    st['choice'] = {'use': choice, 'words': words, 'by': by, 'at': time.strftime('%Y-%m-%dT%H:%M:%S'), 'aac_kbps': aac,
                    'line': 'From now on this take uses %s.' % CHOICES[choice]}
    return save(root, take, st)


def chosen(root, take):
    """What an export of the take carries: {use, file (None = the camera's), words, aac_kbps}."""
    st = load(root, take)
    c = st.get('choice') or {}
    if c.get('use') in ('mix', 'clean') and st.get('mix'):
        f = st['mix']['file'] if c['use'] == 'mix' else st['mix']['clean_file']
        if os.path.exists(f):
            return {'use': c['use'], 'file': f, 'words': CHOICES[c['use']], 'aac_kbps': c.get('aac_kbps')}
    return {'use': 'camera', 'file': None, 'words': CHOICES['camera'], 'aac_kbps': c.get('aac_kbps')}


def state(root, take=None):
    base = os.path.join(root, 'sound')
    names = [take] if take else sorted(d for d in os.listdir(base) if os.path.exists(os.path.join(base, d, 'state.json'))) if os.path.isdir(base) else []
    out = []
    for t in names:
        st = load(root, t)
        st.get('handover', {}).pop('table', None)
        out.append(st)
    return {'takes': out}


def _opt(a, k, d=None, f=str):
    return f(a[a.index(k) + 1]) if k in a else d


def main(a):
    try:
        if len(a) < 2:
            raise Problem(__doc__)
        cmd, root = a[0], a[1]
        take = _opt(a, '--take')
        if cmd == 'arrived':
            takes = _opt(a, '--takes')
            r = arrived(root, _opt(a, '--file'), takes.split(',') if takes else None)
        elif cmd == 'align':
            f = _opt(a, '--file') or (load(root, take).get('recording') or {}).get('file')
            if not f:
                raise Problem('which recording? none has arrived for this take')
            r = align(root, take, _keep(root, f))
        elif cmd == 'clean':
            r = clean(root, take, _opt(a, '--amount', 100, float))
        elif cmd == 'handover':
            r = handover(root, take, _opt(a, '--move', None, float), _opt(a, '--at', None, float), _opt(a, '--back', 'keep'))
        elif cmd == 'mix':
            r = mix(root, take, _opt(a, '--room', None, float))
        elif cmd == 'samples':
            r = samples(root, take)
        elif cmd == 'use':
            r = use(root, take, _opt(a, '--choice'), _opt(a, '--words', ''), _opt(a, '--by', 'agent'), _opt(a, '--aac', None, int))
        elif cmd == 'state':
            r = state(root, take)
        elif cmd == 'chosen':
            r = chosen(root, a[2])
        else:
            raise Problem('unknown step ' + cmd)
        if isinstance(r, dict) and 'handover' in r and isinstance(r['handover'], dict):
            r['handover'] = {k: v for k, v in r['handover'].items() if k != 'table'}
        print(json.dumps(r))
        return 0
    except (Problem, audiosync.SyncError, RuntimeError) as e:
        print(str(e).strip().splitlines()[-1] if str(e).strip() else 'failed', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
