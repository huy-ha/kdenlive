#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""deliver: what a deliverable will cost (size first, then time) and what it will look and sound like, measured on
THIS shot with its chosen look and sound (src/agent/README.md "deliver"; ASKS 2026-12-07 G10, G12, G13, L).

  sizes     a ladder of options: frame size (the shot's own, 1080p, 720p) x picture quality steps x sound level. Each
            picture row has a projected size measured by encoding short pieces of the shot at that setting
            (fastexport.estimate_size; the per-film size book makes the second question instant: "warm") and a time
            measured by exporting a short trial of the shot at that frame size, with the state of the Mac said (on
            battery / busy: said, and the range widened). Steps the estimate puts in the same size class (less than 15 %
            apart) are left out, so "one step down" always means visibly smaller.
  compare   two rows at actual pixels: the same moment, the same 100 % region (picked by measurement: the most fine
            detail among regions without skin-coloured pixels), each encoded at its row's setting; a smaller frame size
            is also shown enlarged to the full frame's pixels ("on a 4K screen").
  listen    the same 10 s of the shot's chosen sound (the loudest passage) as recorded and at each sound level.
  presets   size (and time, with its basis) of the export card's three choices for an export job.
  match     a look fitted so the chosen shots, graded, match a reference picture's tone and colour statistics
            (Oklab: lightness percentiles, colour of shadows / middle / highlights, colourfulness, a 3x3 grid of
            regions). Whole-frame and region statistics only: no face or person analysis of any kind. Offered, never
            applied: the three-up (current / new / reference) on the same frames is made for the artist to judge.
  prerender the background pre-render of a chosen look: a queue run at low priority while the Mac is on mains and
            idle enough; pauses while the artist scrubs or exports (a pause file the app writes), stops on request.
            Cache budget 20 GB and never less than 20 GB free (fastexport's eviction).
  last      the last deliverable made for the film (read from where exports are recorded: <dest>/.export/state.json).

Inputs: an export job (export.py's job.json: the app's snapshot of the shots, their grades, the library) and an item
index; tests may give --library LIB --clip ID instead (clips.json + grades.json of that library).
Every command prints JSON lines; the last line is the result.
"""
import argparse
import glob
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import export as EX  # noqa: E402
import fastexport as FX  # noqa: E402

FFMPEG, FFPROBE = EX.FFMPEG, EX.FFPROBE
QUALITIES = [82, 76, 70, 64, 58, 52]          # the picture steps tried, highest first ("keeping" is 82)
SAME_CLASS = 0.85                             # a step is kept only when it is at least 15 % smaller than the last kept
RATES = [None, 192, 128, 96]                  # sound: as recorded, then AAC kbps
STEP_WORDS = ['high', 'one step down', 'two steps down', 'three steps down', 'four steps down', 'five steps down']
TRIAL_S = 8.0                                 # the time trial: seconds of the shot exported at each frame size
PIECES = 4                                    # size probe pieces per row (fastexport's default is 8; the ladder has many rows)


def out(d):
    print(json.dumps(d), flush=True)


# --------------------------------------------------------------------------------------------------------- inputs

def job_from_library(lib, clip, work):
    """tests: a one-shot export job from a library's clips.json / grades.json (what the app's snapshot writes)"""
    os.makedirs(work, exist_ok=True)
    clips = {c['clip']: c for c in json.load(open(os.path.join(lib, 'clips.json')))}
    names = [x for x in clip.split(',') if x]
    for n in names:
        if n not in clips:
            raise SystemExit('no shot %r' % n)
    gp = os.path.join(lib, 'grades.json')
    job = {'title': os.path.basename(lib.rstrip('/')) or 'Film', 'preset': 'keeping', 'mode': 'clips', 'cache': lib, 'grades': gp,
           'dest': os.path.join(work, 'dest'), 'items': [{'clip': n, 'name': n, 'in_s': 0.0,
                                                          'out_s': float(clips[n].get('duration_s') or 0) or None, 'grade': n} for n in names]}
    jp = os.path.join(work, 'job.json')
    json.dump(job, open(jp, 'w'))
    return jp


def load_job(job_path, item=0):
    job = EX._prepare(job_path)
    if job['mode'] != 'clips':
        raise SystemExit('a ladder is made for shots (what=clips)')
    it = job['items'][item]
    c = EX._clips(job)[it['clip']]
    return job, it, c


def shot_source(job, it, c):
    src = c['source_path']
    sq = float((job.get('squeeze') or {}).get(it['clip'], 1.0))
    canvas = EX.clip_canvas(*EX.shown_size(src, c.get('width') or 3840, c.get('height') or 2160), sq, widen=False)
    source = {'clip': it['clip'], 'path': src, 'in_s': it['in_s'], 'out_s': it['out_s'], 'fps': EX.source_fps(src), 'squeeze': sq,
              'iso': (c.get('camera_settings_at_start') or {}).get('iso'), 'whole': EX._whole(it, src), 'denoise': EX.denoise_of(job, it['clip'])}
    grade = {'id': it.get('grade') or it['clip'], 'look': job.get('look'), 'look_strength': job.get('look_strength')}
    return source, grade, tuple(canvas)


def frame_words(canvas, height):
    if height:
        return '%dp' % height
    h = min(canvas)
    return '4K' if h >= 2000 else ('%dp' % h if h in (1080, 720, 1440) else 'full size')


def plan_for(job, it, c, height, quality, ss=None, t=None, fx=None):
    source, grade, canvas = shot_source(job, it, c)
    size = EX.deliver_size(canvas, height) if height else None
    if size == canvas:
        size = None
    src = dict(source)
    if ss is not None:
        src.update(in_s=ss, out_s=ss + t, whole=False)
    opts = {'canvas': canvas, 'quality': quality, 'fast': True, 'grades': job['grades'], 'size': size,
            'fast_work': EX.fast_work(job), 'speed_book': EX.speed_book(job), 'fx': dict(fx or {}),
            'stab': (EX.steady_track(job, source['path']) or {}).get('track')}   # [steadyrender] timed and sized steadied
    return FX_plan(src, grade, opts), (size or canvas)


def FX_plan(source, grade, opts):
    try:
        return EX.fast_plan(source, grade, opts)
    except FX.ExportError as e:
        raise SystemExit(str(e))


# ------------------------------------------------------------------------------------------------ machine condition

def condition():
    """power and load now: the estimate says it, and widens when the Mac is on battery or busy"""
    battery = FX._on_battery()
    n = os.cpu_count() or 8
    load = os.getloadavg()[0] / n
    busy = load > 0.5
    words = ['on battery' if battery else 'on mains', 'busy' if busy else 'quiet']
    widen = 1.0
    if battery:
        widen *= 3.0           # 2026-12-06: on battery with other work the same export ran up to ten times slower
    if busy:
        widen *= 1.0 + load
    return {'battery': battery, 'load': round(load, 2), 'busy': busy, 'widen': round(widen, 2), 'words': ', '.join(words)}


# ---------------------------------------------------------------------------------------------------- the ladder

def _time_book(p):
    return os.path.join(FX.cache_dir(p), 'timebook.json')


def measure_time(job, it, c, height, quality=70, cond=None, aac=96):
    """Seconds for the whole deliverable of this shot at this frame size: a trial of TRIAL_S seconds of the shot made
    exactly as the export makes it (picture through the fast exporter, sound joined, the file checked; both encoder
    sessions when the whole export would use them), scaled to the shot's length; remembered per shot / look / frame."""
    dur = float(it['out_s'] - it['in_s'])
    p_whole, size = plan_for(job, it, c, height, quality)
    st = os.stat(p_whole.source)
    key = hashlib.sha1(json.dumps([p_whole.source, st.st_size, int(st.st_mtime), p_whole.kind, list(size), p_whole.engine,
                                   json.dumps(p_whole._grade_spec[0], sort_keys=True, default=str), str(p_whole._grade_spec[1])]).encode()).hexdigest()[:16]
    book = _time_book(p_whole)
    try:
        tb = json.load(open(book))
    except (OSError, ValueError):
        tb = {}
    cond = cond or condition()
    e = tb.get(key)
    warm = bool(e)
    if not e:
        trial = min(TRIAL_S, dur)
        ss = it['in_s'] + max(0.0, (dur - trial) / 2)
        tj = dict(job, preset='deliver', deliver={'height': height, 'quality': quality, 'aac': aac, 'label': 'trial'},
                  fx={'split_min': 0.0 if dur >= 20.0 else 1e9, 'cache': False})
        EX.PRESETS['deliver'] = EX.deliver_preset(tj['deliver'])
        tmpd = tempfile.mkdtemp(prefix='trial_', dir=job['_work'])
        tj['_work'] = tmpd
        piece = dict(it, in_s=ss, out_s=ss + trial)
        outp = os.path.join(tmpd, 'trial' + EX.PRESETS['deliver']['ext'])
        t0 = time.time()
        try:
            EX.render_shot(tj, piece, outp, 'deliver')
            EX.verify(outp, c['source_path'], piece['in_s'], piece['out_s'], untouched=False, squeeze=float((job.get('squeeze') or {}).get(it['clip'], 1.0)),
                      sound=EX.chosen_sound(job, it), size=EX.LAST.get('size'))
            wall = time.time() - t0
            eng = EX.LAST.get('engine') or 'metal'
        finally:
            shutil.rmtree(tmpd, ignore_errors=True)
        e = {'rate': trial / max(wall - START_S, 1e-3), 'trial_s': round(trial, 2), 'wall_s': round(wall, 2), 'engine': eng, 'when': time.time(),
             'condition': cond['words'], 'load': cond['load']}
        tb[key] = e
        os.makedirs(os.path.dirname(book), exist_ok=True)
        json.dump(tb, open(book + '.tmp', 'w'))
        os.replace(book + '.tmp', book)
    secs = START_S + JOB_S + dur / e['rate']
    lo, hi = secs * 0.85, secs * 1.2 * cond['widen']
    return {'seconds': round(secs, 1), 'seconds_low': round(lo, 1), 'seconds_high': round(hi, 1), 'warm': warm,
            'measured_when': e.get('condition'), 'engine': e['engine']}


START_S = 0.6     # a shot's fixed cost besides its length (LUT, process start, the join): part of every trial
JOB_S = 0.4       # the export job itself starting (Python, reading the film's record)


def _size_of(job, it, c, height, quality, pieces):
    p, size = plan_for(job, it, c, height, quality)
    if p.engine == 'metal':
        e = FX.estimate_size(p, pieces=pieces)
        return e, size
    # the ffmpeg chain (a source the GPU path cannot take): short pieces through the real exporter, scaled by length
    t0 = time.time()
    dur = float(it['out_s'] - it['in_s'])
    k = max(1, min(pieces, int(dur // 3)))
    got = []
    for i in range(k):
        ss = it['in_s'] + (i + 0.5) * dur / k - 1.0
        pp, _ = plan_for(job, it, c, height, quality, ss=max(it['in_s'], ss), t=min(2.0, dur), fx={'record': False, 'verify': False, 'cache': False})
        tmp = os.path.join(tempfile.mkdtemp(prefix='size_', dir=job['_work']), 'p.mov')
        try:
            r = FX.run(pp, tmp)
            vb = int(subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=bit_rate', '-of', 'csv=p=0', tmp],
                                    capture_output=True, text=True).stdout.strip() or 0)
            got.append(vb * pp.duration_s / 8 / pp.duration_s)
        finally:
            shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)
    per_s = float(np.mean(got))
    rel = min(0.5, 2 * float(np.std(got) / max(per_s, 1)) / math.sqrt(k) + 0.05)
    v = per_s * dur
    return {'bytes': int(v), 'bytes_low': int(v * (1 - rel)), 'bytes_high': int(v * (1 + rel)), 'video_bytes': int(v), 'audio_bytes': 0,
            'basis': 'pieces', 'seconds': round(time.time() - t0, 2), 'pieces': k}, size


def sound_info(job, it, c):
    """the shot's chosen sound (the mix / the cleaned voice) or the camera's: its words and size as recorded"""
    snd = EX.chosen_sound(job, it)
    f = snd['file'] if snd else c['source_path']
    r = subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'a:0', '-show_entries', 'stream=sample_rate,channels,bits_per_raw_sample,bits_per_sample,codec_name,bit_rate',
                        '-of', 'json', f], capture_output=True, text=True)
    st = (json.loads(r.stdout or '{}').get('streams') or [{}])
    a = st[0] if st else {}
    words = snd['words'] if snd else "the camera's sound"
    if not a:
        return {'words': 'no sound', 'file': None, 'recorded_bps': 0}
    if str(a.get('codec_name', '')).startswith('pcm'):
        bits = int(a.get('bits_per_raw_sample') or a.get('bits_per_sample') or 24)
        if snd:
            bits = 24                                  # a chosen sound is written as 24-bit (export.py)
        bps = int(a.get('sample_rate') or 48000) * int(a.get('channels') or 2) * bits
    else:
        bps = int(a.get('bit_rate') or 0)
    return {'words': words, 'file': f, 'recorded_bps': bps, 'chosen': bool(snd)}


def human_size(b):
    if b is not None and b < 10e6:
        return '%.1f MB' % (b / 1e6)
    return EX._size(b)


ROUGH_PCT = 30      # [polish] above this spread a size is shown as a plain range, never as an absurd percentage


def size_words(vb, lo, hi, err):
    """a row's size: "18 MB" when it is close, a plain range "9–40 MB" when the estimate is rough"""
    if err <= ROUGH_PCT or not lo or not hi:
        return human_size(vb)
    a, b = human_size(lo), human_size(hi)
    ua, ub = a.split()[-1], b.split()[-1]
    return ('%s–%s' % (a.split()[0], b)) if ua == ub else '%s–%s' % (a, b)


def human_time(s):
    if s is None:
        return 'an unknown time'
    if s < 90:
        return '%d s' % max(1, round(s))
    m = int(round(s / 60.0))
    return '%d min' % m if s < 3600 else '%d h %02d min' % (m // 60, m % 60)


SAMPLE_SHOTS = 40   # a ladder for more shots than this measures this many (spread over them, the longest first) and scales by length
PIECE_FRAMES = 24   # [sizecard] frames of each sample piece (two of the encoder's 12-frame groups)
PIECE_LEAD = int(os.environ.get('KDL_SIZES_LEAD', 12))   # [sizecard] frames encoded before a piece is counted: the encoder's first group is larger than in a whole export
FILM_PIECES = int(os.environ.get('KDL_SIZES_FILM_PIECES', 20))   # [sizecard] sample pieces for a ladder of several shots, shared by length (at least one per shot)


def measure_ladder(job, sample, heights, qs, pieces=PIECES, total_s=None):
    """[sizecard] every (frame size, picture step) of the ladder for these shots: {(height, quality): (video bytes, low,
    high, warm, bases, probe seconds, size)}. Each shot's sample pieces are decoded and graded once and encoded at
    every step of every frame size in the same pass (fastexport.estimate_ladder); several shots are measured two at a
    time, each with a share of FILM_PIECES by its length. The film's range is the sum of the shots' ranges (their errors
    were seen to lean the same way, so they are not taken as independent)."""
    keys = [(h, q) for h in heights for q in qs]
    total_s = total_s or sum(float(it['out_s'] - it['in_s']) for it, _ in sample)
    per = [None] * len(sample)

    def one(k):
        it, c = sample[k]
        plans = [plan_for(job, it, c, h, q) for h, q in keys]
        if len(sample) == 1:
            n = pieces
        else:
            n = max(1, int(round(FILM_PIECES * float(it['out_s'] - it['in_s']) / max(total_s, 1e-6))))
        if all(p.engine == 'metal' for p, _ in plans):
            es = FX.estimate_ladder([p for p, _ in plans], pieces=n, piece_frames=PIECE_FRAMES + PIECE_LEAD, workers=2 if len(sample) == 1 else 1,
                                    lead=PIECE_LEAD)
        else:   # the ffmpeg chain (a source the GPU path cannot take): each step on its own
            es = [_size_of(job, it, c, h, q, n)[0] for h, q in keys]
        per[k] = [(e, sz) for e, (_, sz) in zip(es, plans)]

    ths, nxt, lock = [], [0], threading.Lock()

    def worker():
        while True:
            with lock:
                if nxt[0] >= len(sample):
                    return
                k = nxt[0]
                nxt[0] += 1
            one(k)
    for _ in range(min(2, len(sample))):
        t = threading.Thread(target=worker, daemon=True)
        t.start()
        ths.append(t)
    for t in ths:
        t.join()
    if any(x is None for x in per):
        raise SystemExit('the sizes could not be measured')
    out = {}
    for j, key in enumerate(keys):
        vb = var = 0.0
        warm, basis, probe_s, size = True, set(), 0.0, None
        for k in range(len(sample)):
            e, sz = per[k][j]
            size = size or sz
            v = float(e['video_bytes'])
            half = max(e['bytes_high'] - e['audio_bytes'] - v, v - (e['bytes_low'] - e['audio_bytes']))
            vb += v
            var += half
            warm = warm and not e['basis'].startswith('pieces')
            basis.add(e['basis'])
            probe_s += e['seconds']
        half = var
        out[key] = (vb, vb - half, vb + half, warm, basis, probe_s, size)
    return out



def sizes(job_path, item=None, frames=None, qualities=None, pieces=PIECES, emit=out, with_time=True):
    """the ladder for the job's shots; rows are emitted one by one as they are measured ({'row': ...}), then the whole
    ({'ladder': ...}). With several shots every shot is measured (at most SAMPLE_SHOTS: then a stated sample, scaled
    by length); item names one shot."""
    t0 = time.time()
    job = EX._prepare(job_path)
    if job['mode'] == 'cut':
        return sizes_cut(job, frames, qualities, emit, with_time, t0)
    clips = EX._clips(job)
    idx = [item] if item is not None else list(range(len(job['items'])))
    shots = [(job['items'][i], clips[job['items'][i]['clip']]) for i in idx]
    total = sum(float(it['out_s'] - it['in_s']) for it, _ in shots)
    if len(shots) > SAMPLE_SHOTS:
        order = sorted(range(len(shots)), key=lambda k: -(shots[k][0]['out_s'] - shots[k][0]['in_s']))
        pick = sorted({order[0]} | {int(k * len(shots) / SAMPLE_SHOTS) for k in range(SAMPLE_SHOTS)})[:SAMPLE_SHOTS]
        sample = [shots[k] for k in pick]
    else:
        sample = shots
    sample_s = sum(float(it['out_s'] - it['in_s']) for it, _ in sample)
    scale = total / max(sample_s, 1e-6)
    names = [EX.shot_words(it, c) for it, c in sample]
    which = ('this shot' if len(shots) == 1 else 'all %d shots' % len(shots) if sample is shots
             else '%d of the %d shots (%s), scaled by length' % (len(sample), len(shots), ', '.join(names)))
    it0, c0 = max(sample, key=lambda x: x[0]['out_s'] - x[0]['in_s'])
    _, _, canvas = shot_source(job, it0, c0)
    cond = condition()
    heights = [None]
    for h in (frames or [1080]):
        if h and min(canvas) > h:
            heights.append(h)
    rec_b = 0
    words = set()
    for it, c in shots:
        si = sound_info(job, it, c)
        words.add(si['words'])
        rec_b += int(si['recorded_bps'] * float(it['out_s'] - it['in_s']) / 8)
    snd = {'words': ' and '.join(sorted(words))}
    rates = []
    for r in RATES:
        b = rec_b if r is None else int(r * 1000 * total / 8)
        rates.append({'key': 'recorded' if r is None else str(r), 'kbps': r, 'words': 'as recorded' if r is None else '%dk' % r,
                      'bytes': b, 'size': human_size(b)})
    emit({'sound': {'words': snd['words'], 'rates': rates}, 'condition': cond, 'seconds_of_film': round(total, 2), 'measured_on': which})
    rows, all_warm = [], True
    measured = measure_ladder(job, sample, heights, list(qualities or QUALITIES), pieces, total_s=sample_s)
    for h in heights:
        fw = frame_words(canvas, h)
        tm = None
        if with_time:
            try:
                # the trial on the longest shot measured, its speed applied to every shot (a start-up cost per shot)
                t1 = measure_time(job, it0, c0, h, 70, cond)
                d0 = float(it0['out_s'] - it0['in_s'])
                rate = d0 / max(t1['seconds'] - START_S - JOB_S, 1e-3)
                secs = JOB_S + sum(START_S + float(it['out_s'] - it['in_s']) / rate for it, _ in shots)
                k = secs / max(t1['seconds'], 1e-3)
                tm = {'seconds': round(secs, 1), 'seconds_low': round(t1['seconds_low'] * k, 1), 'seconds_high': round(t1['seconds_high'] * k, 1),
                      'warm': t1['warm']}
            except (FX.ExportError, SystemExit) as e:
                tm = {'error': str(e)}
        kept_bytes = None
        step = 0
        qs = list(qualities or QUALITIES)

        def read(q):
            return measured[(h, q)]
        for q in qs:
            vb, lo, hi, warm, basis, probe_s, size = read(q)
            vb, lo, hi = vb * scale, lo * scale, hi * scale
            if sample is not shots:
                lo, hi = lo * 0.85, hi * 1.15            # shots not measured: the spread says so
            if kept_bytes is not None and vb > kept_bytes * SAME_CLASS:
                emit({'skipped': {'frame': fw, 'quality': q, 'bytes': int(vb), 'why': 'the same size class as the step above'}})
                continue
            kept_bytes = vb
            all_warm = all_warm and warm
            rel = max(hi - vb, vb - lo) / max(vb, 1)
            row = {'id': '%s-%d' % (fw, step), 'frame': fw, 'height': h, 'step': step,
                   'words': '%s %s' % (fw, STEP_WORDS[min(step, len(STEP_WORDS) - 1)]), 'quality': q, 'size_px': list(size),
                   'video_bytes': int(vb), 'video_low': int(lo), 'video_high': int(hi),
                   'size': size_words(vb, lo, hi, round(100 * rel)), 'error_pct': round(100 * rel), 'rough': round(100 * rel) > ROUGH_PCT, 'book': 'warm' if warm else 'cold', 'basis': ', '.join(sorted(basis)),
                   'probe_s': round(probe_s, 2)}
            if tm and 'seconds' in tm:
                row.update(seconds=tm['seconds'], seconds_low=tm['seconds_low'], seconds_high=tm['seconds_high'], time=human_time(tm['seconds']),
                           time_warm=tm['warm'])
            elif with_time:
                row.update(time='no time')
            rows.append(row)
            emit({'row': row})
            step += 1
    took = round(time.time() - t0, 2)
    lad = {'rows': rows, 'sound': {'words': snd['words'], 'rates': rates}, 'condition': cond, 'book': 'warm' if all_warm else 'cold',
           'took_s': took, 'seconds_of_film': round(total, 2), 'shot': EX.shot_words(it0, c0), 'clip': it0['clip'],
           'shots': len(shots), 'measured': names, 'measured_on': which,
           'line': ladder_line(rows, cond, all_warm, which)}
    st = [x for x in EX.steadied_shots(job) if x['name'] in {EX.shot_words(it, c) for it, c in shots}]
    if st:                                     # [steadyrender] the times above are of the steadied render
        lad['steadied'] = st
        lad['line'] += ' ' + EX.steadied_words(st) + ' The times include the steadying.'
    json.dump(lad, open(os.path.join(job['_work'], 'ladder.json'), 'w'))
    emit({'ladder': lad})
    return lad


def sizes_cut(job, frames=None, qualities=None, emit=out, with_time=True, t0=None):
    """[cutexport] the ladder for a whole cut: each row's size from every shot's own short pieces at that setting (with
    its look, steadying, in / out points), its time from the shots' estimates on the path the cut takes. The line says
    which path the cut takes (one pass, or the slower way and why) and so why the times are what they are."""
    t0 = t0 or time.time()
    path, why, shots = EX.cut_path(job)
    if not shots:
        raise SystemExit('the cut could not be read')
    clips = EX._clips(job)
    total = sum(sh['out_s'] - sh['in_s'] for sh in shots)
    info = FX.probe(shots[0]['source'])
    canvas = (int(info['width']), int(info['height']))
    cond = condition()
    rec_b = 0
    words = set()
    for sh in shots:
        si = sound_info(dict(job, mode='clips'), {'clip': sh['clip'], 'in_s': sh['in_s'], 'out_s': sh['out_s']}, clips[sh['clip']])
        words.add(si['words'])
        rec_b += int(si['recorded_bps'] * (sh['out_s'] - sh['in_s']) / 8)
    rates = []
    for r in RATES:
        b = rec_b if r is None else int(r * 1000 * total / 8)
        rates.append({'key': 'recorded' if r is None else str(r), 'kbps': r, 'words': 'as recorded' if r is None else '%dk' % r,
                      'bytes': b, 'size': human_size(b)})
    which = 'the cut (%d shots)' % len(shots)
    emit({'sound': {'words': ' and '.join(sorted(words)), 'rates': rates}, 'condition': cond, 'seconds_of_film': round(total, 2),
          'measured_on': which, 'path': path})
    slow_secs = None
    if path != 'one pass' and with_time:
        try:
            slow_secs = EX.plan(job['_job_path'], sample=True).get('seconds') if job.get('_job_path') else None
        except Exception as e:  # noqa: BLE001  (said on the card as "no time"; the reason to the log)
            print('deliver: the slower way\'s trial failed: %s' % str(e)[-400:], file=sys.stderr, flush=True)
            slow_secs = None
    heights = [None] + [h for h in (frames or [1080]) if h and min(canvas) > h]
    rows, kept, all_warm = [], None, True
    o0 = EX.cut_options(job, shots)
    # the slower way's shots can include ones the native exporter cannot read: those are sized by the speed book
    for h in heights:
        fw = frame_words(canvas, h)
        size = EX.deliver_size(canvas, h) if h else canvas
        kept = None
        step = 0
        tt = None
        if with_time and path == 'one pass':
            # [polish] the time of the one pass from a short real trial at this size (once per size, the top quality)
            try:
                tt = FX.cut_trial_time(shots, dict(o0, size=None if size == canvas else size, quality=(qualities or QUALITIES)[0]), cond['widen'])
            except FX.ExportError as ex:
                print('deliver: the cut\'s trial failed: %s' % str(ex)[-400:], file=sys.stderr, flush=True)
        for q in (qualities or QUALITIES):
            o = dict(o0, size=None if size == canvas else size, quality=q)
            try:
                e = FX.estimate_cut(shots, o, size_pieces=2)
            except FX.ExportError as ex:
                emit({'skipped': {'frame': fw, 'quality': q, 'why': str(ex)}})
                continue
            vb = e['bytes'] - e['audio_bytes']
            if kept is not None and vb > kept * SAME_CLASS:
                emit({'skipped': {'frame': fw, 'quality': q, 'bytes': int(vb), 'why': 'the same size class as the step above'}})
                continue
            kept = vb
            warm = all('pieces' not in b for b in e['basis'])
            all_warm = all_warm and warm
            lo, hi = e['bytes_low'] - e['audio_bytes'], e['bytes_high'] - e['audio_bytes']
            row = {'id': '%s-%d' % (fw, step), 'frame': fw, 'height': h, 'step': step,
                   'words': '%s %s' % (fw, STEP_WORDS[min(step, len(STEP_WORDS) - 1)]), 'quality': q, 'size_px': list(size),
                   'video_bytes': int(vb), 'video_low': int(lo), 'video_high': int(hi),
                   'error_pct': round(100 * max(hi - vb, vb - lo) / max(vb, 1)), 'book': 'warm' if warm else 'cold',
                   'basis': ', '.join(e['basis']), 'probe_s': 0.0, 'path': path}
            row.update(size=size_words(vb, lo, hi, row['error_pct']), rough=row['error_pct'] > ROUGH_PCT)
            if with_time:
                te = tt or e
                secs = te['seconds'] if path == 'one pass' else slow_secs
                if secs is not None:
                    w = cond['widen']
                    row.update(seconds=round(secs, 1), seconds_low=round(te['seconds_low'] if path == 'one pass' else secs * 0.8, 1),
                               seconds_high=round((te['seconds_high'] if path == 'one pass' and tt else
                                                   (e['seconds_high'] * w if path == 'one pass' else secs * 1.25 * w)), 1), time=human_time(secs),
                               time_warm=bool(tt and tt['warm']))
                    if tt:
                        row['basis'] = ', '.join([b for b in row['basis'].split(', ') if not b.startswith('time ')] + ['time ' + tt['basis']])
                else:
                    row.update(time='no time')     # the measurement ended without one: never "measuring" after it
            rows.append(row)
            emit({'row': row})
            step += 1
    st = EX.steadied_shots(job)
    path_line = EX.cut_path_words(path, why, st if path != 'one pass' else None)
    line = ladder_line(rows, cond, all_warm, which) + ' ' + path_line
    if path == 'one pass':
        tb = {b for r in rows for b in r['basis'].split(', ') if b.startswith('time ')}
        line += (' Times are of that one pass, from a short trial of it at each size on this Mac.' if tb and all('trial' in b for b in tb)
                 else ' Times are of that one pass, from what this Mac has measured before.' if tb and all('measured' in b for b in tb)
                 else ' Times are of that one pass, from the exporter\'s usual speeds: this Mac has not timed such a cut yet.')
        if st:
            line += ' ' + EX.steadied_words(st) + ' The times include the steadying.'
    else:
        line += (' Times are of the slower way, measured on a short piece of the cut.' if slow_secs is not None
                 else ' The time of the slower way could not be measured, so no time is given.')
    lad = {'rows': rows, 'sound': {'words': ' and '.join(sorted(words)), 'rates': rates}, 'condition': cond, 'book': 'warm' if all_warm else 'cold',
           'took_s': round(time.time() - t0, 2), 'seconds_of_film': round(total, 2), 'shot': 'the cut', 'clip': None, 'shots': len(shots),
           'measured': [sh['name'] for sh in shots], 'measured_on': which, 'path': path, 'why': why, 'path_line': path_line, 'line': line}
    if st:
        lad['steadied' if path == 'one pass' else 'unsteadied'] = st
    json.dump(lad, open(os.path.join(job['_work'], 'ladder.json'), 'w'))
    emit({'ladder': lad})
    return lad


def ladder_line(rows, cond, warm, which='this shot'):
    if not rows:
        return 'Nothing could be measured.'
    err = max(r['error_pct'] for r in rows)
    how = 'remembered from an earlier measurement of' if warm else 'measured just now on short pieces of'
    s = ('Sizes %s %s (within about %d %%). ' % (how, which, err) if err <= ROUGH_PCT else
         'Sizes %s %s, roughly: some could only be guessed from what this Mac has made before, so they are given as ranges. ' % (how, which))
    if cond['battery'] or cond['busy']:
        s += 'The Mac is %s, so the times may run longer; the ranges say how much.' % cond['words']
    else:
        s += 'Times measured with the Mac %s.' % cond['words']
    return s


def resolve_row(ladder, words):
    """'1080p high', '4K two steps down', 'one step down' (from the top row of the first frame size), a row id"""
    w = (words or '').lower().strip()
    rows = ladder['rows']
    for r in rows:
        if w in (r['id'].lower(), r['words'].lower()):
            return r
    frame = next((r['frame'] for r in rows if r['frame'].lower() in w), rows[0]['frame'] if rows else None)
    step = next((i for i, s in sorted(enumerate(STEP_WORDS), key=lambda x: -len(x[1])) if s in w), 0)
    for k, num in (('1 step', 1), ('2 steps', 2), ('3 steps', 3), ('4 steps', 4)):
        if k in w:
            step = num
    cand = [r for r in rows if r['frame'] == frame]
    if not cand:
        return None
    return cand[min(step, len(cand) - 1)] if step < len(cand) else None


# --------------------------------------------------------------------------------------------------- compare

def _decode(path, t, scale=None, frame_index=None, w=None, h=None):
    vf = []
    if frame_index is not None:
        vf.append('select=eq(n\\,%d)' % frame_index)
    if scale:
        vf.append('scale=%d:%d:flags=area' % scale)
    cmd = [FFMPEG, '-v', 'error', '-y']
    if t is not None:
        cmd += ['-ss', '%.4f' % t]
    cmd += ['-noautorotate', '-i', path, '-frames:v', '1'] + (['-vf', ','.join(vf)] if vf else []) + ['-pix_fmt', 'rgb24', '-f', 'rawvideo', '-']
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError('could not read a frame: ' + r.stderr.decode()[-300:])
    if scale:
        w, h = scale
    if w is None:
        pr = FX.probe(path)
        w, h = pr['width'], pr['height']
    return np.frombuffer(r.stdout, np.uint8)[:w * h * 3].reshape(h, w, 3)


def pick_region(src, in_s, out_s, canvas, crop=(640, 360), candidates=8):
    """The moment and the 100 % region with the most fine detail among regions without skin-coloured pixels (measured
    colour only, never who): where compression shows first and a viewer judges texture, not a face."""
    import lookframes as lf
    W, H = canvas
    qs = (max(1, W // 4 // 2 * 2), max(1, H // 4 // 2 * 2))
    tw, th = crop[0] // 4, crop[1] // 4
    best = None
    dur = out_s - in_s
    for i in range(candidates):
        t = in_s + dur * (0.08 + 0.84 * (i + 0.5) / candidates)
        img = _decode(src, t, scale=qs).astype(np.float32) / 255.0
        g = np.abs(np.diff(img.mean(-1), axis=1))[:-1, :] + np.abs(np.diff(img.mean(-1), axis=0))[:, :-1]
        skin = lf._skin_mask(img)[:-1, :-1]
        for y in range(0, g.shape[0] - th + 1, max(1, th // 2)):
            for x in range(0, g.shape[1] - tw + 1, max(1, tw // 2)):
                if skin[y:y + th, x:x + tw].mean() > 0.01:
                    continue
                d = float(g[y:y + th, x:x + tw].mean())
                if best is None or d > best[0]:
                    best = (d, t, x * 4, y * 4)
    if best is None:
        best = (0.0, in_s + dur / 2, (W - crop[0]) // 2, (H - crop[1]) // 2)
    d, t, x, y = best
    return {'time_s': round(t, 3), 'x': int(min(x, W - crop[0])), 'y': int(min(y, H - crop[1])), 'w': crop[0], 'h': crop[1], 'detail': round(d, 5),
            'why': 'the moment and place with the most fine detail and no skin-coloured pixels'}


def _png(arr, path):
    from PIL import Image
    Image.fromarray(arr).save(path)


def compare(job_path, a, b, outdir, item=0, ladder=None):
    """two rows at actual pixels; a / b: row words or ids from the ladder (or {'height', 'quality'})"""
    t0 = time.time()
    job, it, c = load_job(job_path, item)
    lad = ladder or json.load(open(os.path.join(job['_work'], 'ladder.json')))
    rows = []
    for w in (a, b):
        r = w if isinstance(w, dict) else resolve_row(lad, w)
        if r is None:
            raise SystemExit('no row %r in the ladder' % (w,))
        rows.append(r)
    source, grade, canvas = shot_source(job, it, c)
    reg = pick_region(source['path'], it['in_s'], it['out_s'], canvas)
    fps = float(source['fps'])
    tm = reg['time_s']
    ss = max(it['in_s'], math.floor((tm - 0.5) * fps / 24.0) * 24.0 / fps)
    os.makedirs(outdir, exist_ok=True)
    made = []
    for r in rows:
        pp, size = plan_for(job, it, c, r.get('height'), r['quality'], ss=ss, t=1.2, fx={'record': False, 'verify': False, 'cache': False})
        tmp = os.path.join(tempfile.mkdtemp(prefix='cmp_', dir=job['_work']), 'piece.mov')
        try:
            FX.run(pp, tmp)
            f0 = math.ceil(pp.ss * fps - 1e-6)
            k = int(round(tm * fps)) - f0
            img = _decode(tmp, None, frame_index=max(0, k), w=size[0], h=size[1])
        finally:
            shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)
        sx, sy = size[0] / float(canvas[0]), size[1] / float(canvas[1])
        x, y, w, h = int(reg['x'] * sx), int(reg['y'] * sy), max(2, int(reg['w'] * sx)), max(2, int(reg['h'] * sy))
        crop = img[y:y + h, x:x + w]
        name = '%s.png' % r['id']
        _png(np.ascontiguousarray(crop), os.path.join(outdir, name))
        entry = {'row': r['id'], 'words': r['words'], 'crop': os.path.join(outdir, name), 'crop_px': [int(crop.shape[1]), int(crop.shape[0])],
                 'size': r.get('size')}
        if (w, h) != (reg['w'], reg['h']):
            from PIL import Image
            up = np.asarray(Image.fromarray(np.ascontiguousarray(crop)).resize((reg['w'], reg['h']), Image.LANCZOS))
            _png(up, os.path.join(outdir, r['id'] + '-screen.png'))
            entry['screen'] = os.path.join(outdir, r['id'] + '-screen.png')
            entry['screen_words'] = 'enlarged as it would show on a %s screen' % frame_words(canvas, None)
        made.append((entry, crop if (w, h) == (reg['w'], reg['h']) else up))
    ga, gb = [np.abs(np.diff(m.astype(np.float32).mean(-1), axis=1)).mean() for _, m in made]
    diff = float(np.abs(made[0][1].astype(np.float32) - made[1][1].astype(np.float32)).mean())
    kept = gb / max(ga, 1e-6)
    res = {'a': made[0][0], 'b': made[1][0], 'region': reg, 'detail_kept_pct': round(100 * kept), 'difference': round(diff, 2),
           'took_s': round(time.time() - t0, 2),
           'line': '%s keeps about %d %% of the fine detail of %s at the same place (100 %% pixels).' % (
               made[1][0]['words'][:1].upper() + made[1][0]['words'][1:], round(100 * kept), made[0][0]['words'])}
    out({'compare': res})
    return res


# -------------------------------------------------------------------------------------------------------- listen

def listen(job_path, outdir, item=0, seconds=10.0):
    job, it, c = load_job(job_path, item)
    snd = sound_info(job, it, c)
    if not snd['file']:
        raise SystemExit('this shot has no sound')
    sr = 8000
    r = subprocess.run([FFMPEG, '-v', 'error', '-ss', '%.3f' % it['in_s'], '-t', '%.3f' % (it['out_s'] - it['in_s']), '-i', snd['file'],
                        '-map', '0:a:0', '-ac', '1', '-ar', str(sr), '-f', 'f32le', '-'], capture_output=True)
    x = np.frombuffer(r.stdout, np.float32)
    win = int(sr * 0.5)
    n = len(x) // win
    e = (x[:n * win].reshape(n, win) ** 2).mean(1) if n else np.zeros(1)
    k = max(1, int(seconds / 0.5))
    if n > k:
        s = np.convolve(e, np.ones(k), 'valid')
        start = int(np.argmax(s)) * 0.5
    else:
        start = 0.0
    seconds = min(seconds, it['out_s'] - it['in_s'])
    t0 = it['in_s'] + start
    os.makedirs(outdir, exist_ok=True)
    files = []
    for rate in RATES:
        name = ('recorded.wav' if rate is None else '%dk.m4a' % rate)
        p = os.path.join(outdir, name)
        codec = ['-c:a', 'pcm_s24le'] if rate is None else ['-c:a', 'aac', '-b:a', '%dk' % rate]
        subprocess.run([FFMPEG, '-v', 'error', '-y', '-ss', '%.3f' % t0, '-t', '%.3f' % seconds, '-i', snd['file'], '-map', '0:a:0'] + codec + [p], check=True)
        files.append({'key': 'recorded' if rate is None else str(rate), 'words': 'as recorded' if rate is None else '%dk' % rate, 'file': p,
                      'bytes': os.path.getsize(p)})
    res = {'files': files, 'from_s': round(start, 2), 'seconds': round(seconds, 2), 'sound': snd['words'],
           'line': 'The same %d s of %s, from %s into the shot: the loudest passage.' % (round(seconds), snd['words'], human_time(start) if start else 'the start')}
    out({'listen': res})
    return res


# ------------------------------------------------------------------------------------------------------- presets

def presets(job_path, pieces=3):
    """size of each of the export card's choices for this job (and its time with what it rests on)"""
    t0 = time.time()
    job = EX._prepare(job_path)
    clips = EX._clips(job) if job['mode'] == 'clips' else {}
    if job['mode'] == 'cut':
        segs = json.load(open(job['edl']))['segments']
        clips = EX._clips(job)
        items = [{'clip': s['clip'], 'in_s': s['in_s'], 'out_s': s['out_s'], 'grade': s.get('grade')} for s in segs]
    else:
        items = job['items']
    res = {}
    total_s = sum(i['out_s'] - i['in_s'] for i in items)
    if job['mode'] == 'clips' and total_s <= SHORT_S:
        # short: each choice is made whole, exactly as the export makes it, and measured (pieces of a 12 s shot were
        # off by -9 % / +11 %); remembered, so the second time is instant
        return _presets_whole(job, items, t0)
    probe = items if len(items) <= 6 else [items[int(k * len(items) / 6)] for k in range(6)]
    probe_s = sum(i['out_s'] - i['in_s'] for i in probe)
    for name in ('keeping', 'sending', 'master'):
        pr = EX.PRESETS[name]
        vb = 0
        secs = 0.0
        basis = set()
        lo = hi = 0
        for i in probe:
            c = clips[i['clip']]
            whole = job['mode'] == 'clips'
            src, grade, canvas = shot_source(job, i, c)
            if name == 'keeping':
                canvas = EX.clip_canvas(*EX.shown_size(c['source_path'], c.get('width') or 3840, c.get('height') or 2160), src['squeeze'], widen=True)
            if name == 'master':
                b, s_ = _prores_size(c['source_path'], canvas, i, job)
                vb += b
                lo += b * 0.9
                hi += b * 1.1
                secs += s_
                basis.add('measured')
                continue
            size = (canvas[0] // 4 * 2, canvas[1] // 4 * 2) if pr['half'] else None
            fx = {} if whole else {}
            s2 = dict(src)
            if not whole:
                s2['whole'] = False
            opts = {'canvas': canvas, 'quality': pr['quality'], 'fast': True, 'grades': job['grades'], 'size': size,
                    'fast_work': EX.fast_work(job), 'speed_book': EX.speed_book(job), 'fx': fx}
            try:
                p = EX.fast_plan(s2, grade, opts)
                if p.engine == 'metal':
                    e = FX.estimate_size(p, pieces=pieces, piece_frames=min(72, max(24, p.frames // 24 * 24)) if p.frames >= 24 else 24)
                    vb += e['video_bytes']
                    lo += e['bytes_low'] - e['audio_bytes']
                    hi += e['bytes_high'] - e['audio_bytes']
                    basis.add('warm' if not e['basis'].startswith('pieces') else 'cold')
                else:
                    est = p.estimate
                    vb += est['bytes']
                    lo += est['bytes_low']
                    hi += est['bytes_high']
                    basis.add('speed book')
                secs += p.estimate['seconds']
            except (FX.ExportError, EX.ExportError, SystemExit) as e:
                basis.add('unknown')
        k = total_s / max(probe_s, 1e-6)
        snd = 0
        for i in items:
            c = clips[i['clip']]
            si = sound_info(job, i, c)
            dur = i['out_s'] - i['in_s']
            snd += int((si['recorded_bps'] if pr['audio'] == 'pcm' else 192000) * dur / 8)
        b = int(vb * k + snd)
        res[name] = {'bytes': b, 'bytes_low': int(lo * k + snd), 'bytes_high': int(hi * k + snd), 'size': human_size(b), 'seconds': round(secs * k, 1),
                     'time': human_time(secs * k), 'basis': sorted(basis),
                     # measured against real exports (2026-12-08): pieces held within 1 % for keeping; sending and master
                     # (other chains than the pieces) within about 12 %: said as such
                     'error_pct': max(int(round(100 * max(hi * k + snd - b, b - lo * k - snd) / max(b, 1))), 3 if name == 'keeping' else 12)}
    res['took_s'] = round(time.time() - t0, 2)
    out({'presets': res})
    return res


SHORT_S = 20.0


def _presets_whole(job, items, t0):
    h = hashlib.sha1()
    h.update(open(job['grades'], 'rb').read())
    for i in items:
        src = EX._clips(job)[i['clip']]['source_path']
        st = os.stat(src)
        h.update(json.dumps([src, st.st_size, int(st.st_mtime), i['in_s'], i['out_s'], job.get('squeeze'), job.get('look')]).encode())
    book = os.path.join(os.path.dirname(EX.fast_work(job)), 'presets-whole.json')
    try:
        known = json.load(open(book))
    except (OSError, ValueError):
        known = {}
    key = h.hexdigest()[:20]
    res = known.get(key)
    if not res:
        res = {}
        for name in ('keeping', 'sending', 'master'):
            tmpd = tempfile.mkdtemp(prefix='whole_', dir=job['_work'])
            b = secs = 0.0
            try:
                tj = dict(job, preset=name, _work=tmpd)
                for n, it in enumerate(items):
                    o = os.path.join(tmpd, '%d%s' % (n, EX.PRESETS[name]['ext']))
                    t1 = time.time()
                    EX.render_shot(tj, it, o, name)
                    secs += time.time() - t1
                    b += os.path.getsize(o)
            finally:
                shutil.rmtree(tmpd, ignore_errors=True)
            res[name] = {'bytes': int(b), 'bytes_low': int(b), 'bytes_high': int(b), 'size': human_size(b), 'seconds': round(secs + JOB_S, 1),
                         'time': human_time(secs + JOB_S), 'basis': ['made whole'], 'error_pct': 0}
        known[key] = res
        os.makedirs(os.path.dirname(book), exist_ok=True)
        json.dump(known, open(book + '.tmp', 'w'))
        os.replace(book + '.tmp', book)
    res = dict(res, took_s=round(time.time() - t0, 2))
    out({'presets': res})
    return res


def _prores_size(src, canvas, it, job):
    """ProRes 422 HQ is close to a constant bit rate: one second of the shot encoded at the export's frame, measured"""
    tmp = os.path.join(tempfile.mkdtemp(prefix='pr_', dir=job['_work']), 'p.mov')
    try:
        dur = it['out_s'] - it['in_s']
        t = min(1.0, dur)
        t0 = time.time()
        subprocess.run([FFMPEG, '-v', 'error', '-y', '-ss', '%.3f' % (it['in_s'] + max(0, dur / 2 - t / 2)), '-t', '%.3f' % t, '-noautorotate', '-i', src, '-an',
                        '-vf', 'scale=%d:%d' % tuple(canvas), '-c:v', 'prores_videotoolbox', '-profile:v', 'hq', tmp],
                       capture_output=True)
        if not os.path.exists(tmp) or os.path.getsize(tmp) == 0:
            subprocess.run([FFMPEG, '-v', 'error', '-y', '-ss', '%.3f' % (it['in_s'] + max(0, dur / 2 - t / 2)), '-t', '%.3f' % t, '-noautorotate', '-i', src, '-an',
                            '-vf', 'scale=%d:%d' % tuple(canvas), '-c:v', 'prores_ks', '-profile:v', '3', tmp], capture_output=True)
        took = time.time() - t0
        b = os.path.getsize(tmp) if os.path.exists(tmp) else 0
        return int(b / t * dur), took / t * dur
    finally:
        shutil.rmtree(os.path.dirname(tmp), ignore_errors=True)


# ------------------------------------------------------------------------------------------------- the last one

def last_deliverable(export_root, film):
    """the newest finished deliverable of this film, from the exports' own records"""
    best = None
    for sp in glob.glob(os.path.join(export_root, glob.escape(film), '*', '.export', 'state.json')):
        try:
            st = json.load(open(sp))
        except (OSError, ValueError):
            continue
        d = st.get('deliverable')
        if d and st.get('state') == 'done' and (best is None or st.get('updated', 0) > best[0]):
            best = (st.get('updated', 0), d, os.path.dirname(os.path.dirname(sp)))
    if not best:
        return {'deliverable': None}
    r = {'deliverable': best[1], 'made_in': best[2]}
    out(r)
    return r


# ------------------------------------------------------------------------------------------------ match a photo

def _srgb_to_linear(v):
    return np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)


def photo_lab(path, width=320):
    from PIL import Image, ImageOps
    import colorsci as cs
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert('RGB')
        im.thumbnail((width, width))
        a = np.asarray(im, np.float64) / 255.0
    return cs.linear709_to_oklab(_srgb_to_linear(a))


def lab_stats(lab):
    """tone and colour statistics of a picture in Oklab: lightness percentiles, the mean colour (a, b) of the shadows,
    middle and highlights, colourfulness, and the lightness / colour of a 3x3 grid of regions"""
    L, A, B = lab[..., 0], lab[..., 1], lab[..., 2]
    C = np.hypot(A, B)
    pct = np.percentile(L, [2, 10, 25, 50, 75, 90, 98])
    q1, q2 = np.percentile(L, [33, 67])
    bands = []
    for m in (L <= q1, (L > q1) & (L <= q2), L > q2):
        bands += [float(A[m].mean()) if m.any() else 0.0, float(B[m].mean()) if m.any() else 0.0]
    h, w = L.shape
    reg = []
    for i in range(3):
        for j in range(3):
            s = (slice(i * h // 3, (i + 1) * h // 3), slice(j * w // 3, (j + 1) * w // 3))
            reg += [float(L[s].mean()), float(A[s].mean()), float(B[s].mean())]
    return {'L': [float(v) for v in pct], 'ab': bands, 'C': [float(np.percentile(C, 50)), float(np.percentile(C, 90))], 'regions': reg}


def _dist(s, r, w_regions=0.15):
    d = 4.0 * np.sum((np.array(s['L']) - r['L']) ** 2)
    d += 25.0 * np.sum((np.array(s['ab']) - r['ab']) ** 2)
    d += 25.0 * np.sum((np.array(s['C']) - r['C']) ** 2)
    rs, rr = np.array(s['regions']).reshape(9, 3), np.array(r['regions']).reshape(9, 3)
    # regions: the layout of light and colour, relative to the frame's own mean (a different scene still has a sky above)
    d += w_regions * (np.sum(((rs - rs.mean(0)) - (rr - rr.mean(0)))[:, 0] ** 2) + 10 * np.sum(((rs - rs.mean(0)) - (rr - rr.mean(0)))[:, 1:] ** 2))
    return float(d)


def look_from_params(x):
    contrast, black, ceiling, mid, sat, sa, sb, ma, mb, ha, hb = x
    pts = []
    for at, a_, b_ in ((0.15, sa, sb), (0.5, ma, mb), (0.85, ha, hb)):
        ch = float(min(math.hypot(a_, b_), 0.05))
        hue = float(math.degrees(math.atan2(b_, a_)) % 360.0)
        pts.append({'at': at, 'hue': round(hue, 2), 'chroma': round(ch, 5)})
    s = float(np.clip(sat, 0.3, 1.8))
    return {'name': 'like-the-picture', 'description': 'fitted to a reference picture', 'version': 1,
            'tone': {'contrast': round(float(np.clip(contrast, 0.6, 1.8)), 4), 'pivot': 0.42, 'black': round(float(np.clip(black, 0, 0.1)), 4),
                     'ceiling': round(float(np.clip(ceiling, 0.8, 1.0)), 4), 'mid_lift': round(float(np.clip(mid, -0.12, 0.12)), 4)},
            'tint': {'strength': 1.0, 'points': pts},
            'saturation': {'strength': 1.0, 'vs_lum': [[0.0, round(s, 4)], [1.0, round(s, 4)]]}}


def _frames_for(root, clips):
    import lookauthor as la
    return la.default_frames(root, {'for': {'clips': clips}}, wait=0)


def _graded(root, f, grade, size=None):
    import lookframes as lf
    import service as sv
    from PIL import Image
    p = f['small'][7:] if f['small'].startswith('file://') else f['small']
    if size:
        with Image.open(p) as im:
            code = np.asarray(im.convert('RGB'), np.float32) / 255.0
    else:
        code = lf._small(p)
    return np.clip(lf.cs_apply(code, sv.bake_table(grade, 33 if size else 17, exact=bool(size)), 33 if size else 17), 0, 1)


def match_photo(root, photo, clips, outdir, current_look=None):
    """fit a look so these shots, graded, match the reference picture's statistics; three-up pictures for the artist"""
    import colorsci as cs
    import looks as lk
    import lookframes as lf
    from scipy.optimize import minimize
    t0 = time.time()
    lib = lf._load(root)
    frames = _frames_for(root, clips)
    if not frames:
        raise SystemExit('these shots have no pictures yet')
    ref = lab_stats(photo_lab(photo))
    bases = []
    for f in frames:
        base = f.get('base') or lf._library_base(lib, f['clip'])
        d = _graded(root, f, base)
        bases.append((f, base, cs.bt1886_decode(d)))

    def stats_with(look):
        ss = [lab_stats(lk.linear709_to_oklab(lk.apply_look(lin, look) if look else lin)) for _, _, lin in bases]
        return {k: list(np.mean([s[k] for s in ss], 0)) for k in ss[0]}

    def cost(x):
        return _dist(stats_with(look_from_params(x)), ref) + 0.02 * float(np.sum(np.array(x[5:]) ** 2)) / 0.001

    x0 = np.array([1.0, 0.0, 1.0, 0.0, 1.0, 0, 0, 0, 0, 0, 0], float)
    before = cost(x0)
    r = minimize(cost, x0, method='Powell', options={'maxiter': 3000, 'xtol': 1e-3, 'ftol': 1e-5})
    look = look_from_params(r.x)
    lk.validate(look)
    # the same checks every new look of the film meets (lookauthor: levels, clipping, colour-only skin swatches): a fit that
    # fails them is protected (the looks' own skin-tone band), then held back in strength until it passes; said plainly
    import lookauthor as la
    held = None
    _, ck, bad = la.check(root, look, frames)
    if bad:
        look['skin'] = {'strength': 1.0}
        _, ck, bad = la.check(root, look, frames)
    why = list(bad)
    st = 1.0
    while bad and st > 0.25:
        st = round(st - 0.15, 2)
        look['strength'] = st
        _, ck, bad = la.check(root, look, frames)
        held = st
    if bad:
        raise SystemExit('no look that passes the film\'s checks could be fitted to that picture')
    cur = current_look
    s_cur = stats_with(lk.resolve_look(cur)[0] if cur else None) if cur else stats_with(None)
    s_new = stats_with(look)
    # the frame of these shots closest to the reference under the new look: the three-up is made on it
    dists = []
    for f, base, lin in bases:
        dists.append(_dist(lab_stats(lk.linear709_to_oklab(lk.apply_look(lin, look))), ref))
    k = int(np.argmin(dists))
    f, base, _ = bases[k]
    os.makedirs(outdir, exist_ok=True)
    from PIL import Image
    pics = {}
    for name, g in (('current', dict(base, **({'look': cur} if cur else {}))), ('new', dict(base, version=2, look=look))):
        d = _graded(root, f, g, size=True)
        pth = os.path.join(outdir, name + '.png')
        Image.fromarray((d * 255 + 0.5).astype(np.uint8)).save(pth)
        pics[name] = pth
    hh = Image.open(pics['new']).height
    with Image.open(photo) as im:
        from PIL import ImageOps
        im = ImageOps.exif_transpose(im).convert('RGB')
        im = im.resize((max(1, int(im.width * hh / float(im.height))), hh), Image.LANCZOS)
        pics['reference'] = os.path.join(outdir, 'reference.png')
        im.save(pics['reference'])
    cannot = _cannot_match(s_new, ref)
    if held is not None:
        keep = [w for k, w in (('shadows', 'the shadows keep their detail'), ('highlights', 'the highlights keep their detail'),
                               ('skin', 'skin tones stay natural'), ('levels', 'the levels stay legal')) if any(k in b for b in why)]
        cannot.append('It is offered at %d %% of the full match so %s.' % (round(100 * held), ' and '.join(keep or ['the film\'s checks pass'])))
    res = {'look': look, 'frame': {'clip': f['clip'], 'time_s': f.get('time_s')}, 'pictures': pics,
           'distance': {'current': round(_dist(s_cur, ref), 4), 'new': round(_dist(s_new, ref), 4), 'start': round(before, 4)},
           'numbers': _numbers(s_cur, s_new, ref), 'cannot': cannot, 'took_s': round(time.time() - t0, 2), 'frames': len(frames),
           'line': 'A look fitted to the picture on %d moments of these shots: closer in tone and colour (%s).%s' % (
               len(frames), _closer_words(s_cur, s_new, ref), (' ' + ' '.join(cannot)) if cannot else '')}
    json.dump(look, open(os.path.join(outdir, 'look.json'), 'w'), indent=1)
    out({'match': res})
    return res


def _numbers(cur, new, ref):
    def row(s):
        return {'middle': round(s['L'][3], 3), 'darks': round(s['L'][1], 3), 'brights': round(s['L'][5], 3),
                'warmth': round(float(np.mean(s['ab'][1::2])), 4), 'colour': round(s['C'][0], 4)}
    return {'current': row(cur), 'new': row(new), 'reference': row(ref)}


def _closer_words(cur, new, ref):
    parts = []
    for i, w in ((3, 'middle tones'), (1, 'darks'), (5, 'brights')):
        a, b = abs(cur['L'][i] - ref['L'][i]), abs(new['L'][i] - ref['L'][i])
        if a - b > 0.01:
            parts.append(w)
    if abs(np.mean(cur['ab'][1::2]) - np.mean(ref['ab'][1::2])) - abs(np.mean(new['ab'][1::2]) - np.mean(ref['ab'][1::2])) > 0.002:
        parts.append('warmth')
    if abs(cur['C'][0] - ref['C'][0]) - abs(new['C'][0] - ref['C'][0]) > 0.003:
        parts.append('colourfulness')
    return ', '.join(parts) if parts else 'little change was needed'


def _cannot_match(new, ref):
    out_ = []
    if ref['L'][6] - new['L'][6] > 0.06:
        out_.append('The brightest parts of the picture are brighter than anything in these shots.')
    if new['L'][0] - ref['L'][0] > 0.06:
        out_.append('The picture has deeper blacks than these shots can reach without crushing them.')
    if abs(ref['C'][1] - new['C'][1]) > 0.03:
        out_.append('Its strongest colours differ: the light and the things in it are not the same.')
    return out_


# ------------------------------------------------------------------------------------------------- pre-render job

def _pr_dir(d):
    os.makedirs(d, exist_ok=True)
    return d


def _pr_state(d):
    try:
        return json.load(open(os.path.join(d, 'state.json')))
    except (OSError, ValueError):
        return {}


def _pr_save(d, st):
    st['updated'] = time.time()
    tmp = os.path.join(d, 'state.json.tmp')
    json.dump(st, open(tmp, 'w'), indent=1)
    os.replace(tmp, os.path.join(d, 'state.json'))
    out({'prerender': {k: st.get(k) for k in ('state', 'line', 'done', 'total', 'segments_done', 'segments_total')}})


def prerender_run(d, jobs, budget_gb=20.0, floor_gb=20.0, idle_load=0.6):
    """Run the queue: each (job.json, item) is pre-rendered (fastexport.prerender: low priority, segments). Pauses while
    <d>/pause exists (the app writes it while the artist scrubs or exports) or the Mac is on battery or busy; stops when
    <d>/stop appears. Never below floor_gb free; the cache is kept within budget_gb."""
    _pr_dir(d)
    for f in ('stop',):
        if os.path.exists(os.path.join(d, f)):
            os.remove(os.path.join(d, f))
    st = {'state': 'running', 'pid': os.getpid(), 'jobs': [list(x) for x in jobs], 'done': 0, 'total': len(jobs), 'segments_done': 0,
          'segments_total': 0, 'started': time.time(), 'pauses': 0, 'line': 'Preparing the chosen look in the background.'}
    _pr_save(d, st)
    stop = threading.Event()
    # the app that started this helper: when it is gone (crash, force quit), the helper stops too (its parent becomes
    # launchd / init and getppid() changes); KDL_PRERENDER_PARENT names the app's pid when it is not the direct parent
    parent = int(os.environ.get('KDL_PRERENDER_PARENT') or 0) or os.getppid()

    def parent_gone():
        if os.getppid() != parent and not os.environ.get('KDL_PRERENDER_PARENT'):
            return True
        try:
            os.kill(parent, 0)
            return False
        except ProcessLookupError:
            return True
        except PermissionError:
            return False

    def why_wait():
        if parent_gone():
            stop.set()
            return 'stop'
        if os.path.exists(os.path.join(d, 'stop')):
            stop.set()
            return 'stop'
        if os.path.exists(os.path.join(d, 'pause')):
            return 'you are working'
        if FX._on_battery():
            return 'the Mac is on battery'
        if os.getloadavg()[0] / (os.cpu_count() or 8) > idle_load and not os.environ.get('KDL_PRERENDER_IGNORE_LOAD'):
            return 'the Mac is busy'
        free = shutil.disk_usage(os.path.dirname(FX.default_cache()) if os.path.exists(os.path.dirname(FX.default_cache())) else d).free
        if free < floor_gb * 1e9:
            return 'the disk is nearly full'
        return None

    for n, (jp, item) in enumerate(jobs):
        while True:
            w = why_wait()
            if w == 'stop' or stop.is_set():
                st.update(state='stopped', line='Stopped as asked. What was prepared is kept for the export.')
                _pr_save(d, st)
                return st
            if w is None:
                break
            if st['state'] != 'paused' or st.get('why') != w:
                st.update(state='paused', why=w, line='Paused: %s. It goes on by itself.' % w)
                st['pauses'] += 1
                _pr_save(d, st)
            time.sleep(0.5)
        st.update(state='running', why=None, line='Preparing the chosen look in the background (%d of %d).' % (n + 1, len(jobs)))
        _pr_save(d, st)
        try:
            job = EX._prepare(jp)
            it = job['items'][item]
            c = EX._clips(job)[it['clip']]
            pr = EX.PRESETS.get(job['preset']) or EX.PRESETS['keeping']
            source, grade, canvas = shot_source(job, it, c)
            canvas = EX.clip_canvas(*EX.shown_size(c['source_path'], c.get('width') or 3840, c.get('height') or 2160), source['squeeze'],
                                    widen=not pr['half'] and not pr.get('deliver'))
            size = None
            if pr.get('deliver'):
                size = EX.deliver_size(canvas, pr['deliver'].get('height'))
                size = None if size == tuple(canvas) else size
            opts = {'canvas': canvas, 'quality': pr['quality'], 'fast': pr['fast'], 'grades': job['grades'], 'size': size,
                    'fast_work': EX.fast_work(job), 'speed_book': EX.speed_book(job), 'fx': {'cache_gb': budget_gb}}
            p = EX.fast_plan(source, grade, opts)
        except Exception as e:  # noqa: BLE001  (a shot that cannot be prepared is skipped and said)
            st.setdefault('skipped', []).append({'job': jp, 'why': str(e)[-300:]})
            continue
        if not FX._cache_ok(p):
            st.setdefault('skipped', []).append({'job': jp, 'why': 'this shot cannot be prepared ahead (engine %s)' % p.engine})
            continue
        st['segments_total'] += len(FX.segments(p))

        def pause():
            return why_wait() is not None

        failed = 0
        while True:
            try:
                res = FX.prerender(p, cancel=lambda: stop.is_set() or parent_gone(), pause=pause, workers=1)
            except FX.ExportError as e:
                res = {'complete': False, 'reused': 0, 'rendered': 0, 'error': str(e)[-300:]}
            if res['complete']:
                st['segments_done'] += res['segments']
                break
            w = why_wait()
            if w is None:
                # not paused, not stopped, yet not complete: a segment failed. A few tries, then the shot is skipped
                # (the export makes it itself); never an endless loop
                failed += 1
                if failed >= 3:
                    st['segments_done'] += res['reused'] + res['rendered']
                    st.setdefault('skipped', []).append({'job': jp, 'why': res.get('error') or 'some pieces could not be prepared ahead'})
                    break
                continue
            if w == 'stop' or stop.is_set():
                st['segments_done'] += res['reused'] + res['rendered']
                st.update(state='stopped', line='Stopped as asked. What was prepared is kept for the export.')
                _pr_save(d, st)
                return st
            st.update(state='paused', why=w, line='Paused: %s. It goes on by itself.' % w)
            st['pauses'] += 1
            _pr_save(d, st)
            while why_wait() not in (None, 'stop'):
                time.sleep(0.5)
            st.update(state='running', why=None)
            _pr_save(d, st)
        st['done'] = n + 1
        _pr_save(d, st)
    st.update(state='done', line='The chosen look is prepared: an export now starts from what was made in the background.')
    _pr_save(d, st)
    return st


# ------------------------------------------------------------------------------------------- a recording arrives

def _iso(s):
    import datetime as dt
    try:
        t = dt.datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.astimezone()
    return t.timestamp()


def recording_span(path):
    """(start, end) in seconds since the epoch: the recording's own start time when it carries one, else it ended when
    the file was last written"""
    r = subprocess.run([FFPROBE, '-v', 'error', '-show_entries', 'format=duration:format_tags=creation_time', '-of', 'json', path],
                       capture_output=True, text=True)
    f = json.loads(r.stdout or '{}').get('format') or {}
    dur = float(f.get('duration') or 0)
    start = _iso((f.get('tags') or {}).get('creation_time')) if (f.get('tags') or {}).get('creation_time') else None
    if start is None:
        end = os.path.getmtime(path)
        return end - dur, end
    return start, start + dur


def footage_spans(lib):
    """{take: (start, end)} from the capture times the footage arrived with (clips.json, else library.json)"""
    spans = {}
    try:
        for c in json.load(open(os.path.join(lib, 'clips.json'))):
            t = _iso(c.get('capture_local') or c.get('captured') or '') if (c.get('capture_local') or c.get('captured')) else None
            if t is not None:
                spans[c['clip']] = (t, t + float(c.get('duration_s') or 0))
    except (OSError, ValueError):
        pass
    try:
        for c in json.load(open(os.path.join(lib, 'library.json'))).get('clips', []):
            f = c.get('facts') or {}
            stamp = f.get('capture_local') or f.get('creation_time_utc')
            t = _iso(stamp) if stamp else None
            dur = float(f.get('duration_s') or 0)
            src = (c.get('source') or {}).get('path')
            if t is None and src and os.path.exists(src):
                t = os.path.getmtime(src) - dur          # no recorded time: the camera wrote the file when it stopped
            if t is not None and c.get('id') not in spans:
                spans[c['id']] = (t, t + dur)
    except (OSError, ValueError, AttributeError):
        pass
    return spans


def near(lib, path, slack=180.0):
    """the takes whose time span the recording shares (within slack seconds: clocks differ): offered, never applied"""
    a, b = recording_span(path)
    takes = []
    for k, (s, e) in sorted(footage_spans(lib).items()):
        ov = min(b, e) - max(a, s)
        if ov > -slack:
            takes.append({'take': k, 'overlap_s': round(max(ov, 0.0), 1)})
    r = {'file': path, 'start': a, 'end': b, 'takes': takes}
    out({'near': r})
    return r


# ----------------------------------------------------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name in ('sizes', 'compare', 'listen', 'presets'):
        s = sub.add_parser(name)
        s.add_argument('job', nargs='?')
        s.add_argument('--library')
        s.add_argument('--clip')
        s.add_argument('--work')
        s.add_argument('--item', type=int, default=None if name == 'sizes' else 0)
        if name == 'sizes':
            s.add_argument('--frames', default='1080')
            s.add_argument('--qualities')
            s.add_argument('--pieces', type=int, default=PIECES)
            s.add_argument('--no-time', action='store_true')
        if name == 'compare':
            s.add_argument('--a', required=True)
            s.add_argument('--b', required=True)
            s.add_argument('--out', required=True)
        if name == 'listen':
            s.add_argument('--out', required=True)
    m = sub.add_parser('match')
    m.add_argument('library')
    m.add_argument('--photo', required=True)
    m.add_argument('--clips', required=True)
    m.add_argument('--out', required=True)
    m.add_argument('--current-look')
    p = sub.add_parser('prerender')
    p.add_argument('dir')
    p.add_argument('--jobs', help='JSON list of [job.json, item]')
    p.add_argument('--library', help='tests: these shots of a library (--clips a,b)')
    p.add_argument('--clips')
    p.add_argument('--budget-gb', type=float, default=20.0)
    p.add_argument('--floor-gb', type=float, default=20.0)
    nr = sub.add_parser('near')
    nr.add_argument('library')
    nr.add_argument('file')
    lst = sub.add_parser('last')
    lst.add_argument('root')
    lst.add_argument('film')
    a = ap.parse_args(argv)
    if a.cmd in ('sizes', 'compare', 'listen', 'presets'):
        job = a.job
        if not job:
            if not (a.library and a.clip):
                raise SystemExit('give a job or --library and --clip')
            job = job_from_library(a.library, a.clip, a.work or os.path.join(a.library, 'deliver', a.clip))
        if a.cmd == 'sizes':
            sizes(job, a.item, frames=[int(x) for x in a.frames.split(',') if x], pieces=a.pieces,
                  qualities=[int(x) for x in a.qualities.split(',')] if a.qualities else None, with_time=not a.no_time)
        elif a.cmd == 'compare':
            compare(job, a.a, a.b, a.out, a.item)
        elif a.cmd == 'listen':
            listen(job, a.out, a.item)
        else:
            presets(job)
    elif a.cmd == 'match':
        cur = json.loads(a.current_look) if a.current_look and a.current_look.startswith('{') else ({'name': a.current_look} if a.current_look else None)
        match_photo(a.library, a.photo, a.clips.split(','), a.out, cur)
    elif a.cmd == 'prerender':
        signal_stop(a.dir)
        jobs = json.loads(a.jobs) if a.jobs else [[job_from_library(a.library, c, os.path.join(a.dir, 'jobs', c)), 0] for c in a.clips.split(',')]
        prerender_run(a.dir, jobs, a.budget_gb, a.floor_gb)
    elif a.cmd == 'near':
        near(a.library, a.file)
    elif a.cmd == 'last':
        r = last_deliverable(a.root, a.film)
        if not r.get('deliverable'):
            out(r)
    return 0


def signal_stop(d):
    import signal

    def on_term(*_):
        _pr_dir(d)
        open(os.path.join(d, 'stop'), 'w').close()
    signal.signal(signal.SIGTERM, on_term)


if __name__ == '__main__':
    sys.exit(main())
