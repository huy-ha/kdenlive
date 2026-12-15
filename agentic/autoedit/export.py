#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Export from the chat: whole graded shots (or a cut) from the camera originals, in the background, resumable.

  export.py plan JOB.json        -> JSON on stdout: what will be made, how big, how long (from fastexport's speed book when it
                                    has measured that engine, look kind and format on this Mac, else from two measured samples
                                    per ISO class), whether the disk can hold it
  export.py run JOB.json         -> makes it; progress in <dest>/.export/state.json (shot n of m, seconds left);
                                    SIGTERM stops cleanly (finished shots are kept); run again to resume
  export.py verify OUT SRC IN_S OUT_S [--untouched]   -> one-line check of one written shot (JSON)

The picture of a shot goes through fastexport.py (make_picture): the GPU path (Metal) when the source and the look allow
it, else the same chain as render.py (the grade's LUT, the look's glow and grain, the recipe's local Highlights,
anamorphic de-squeeze, denoise by ISO, the steady white balance); ProRes masters, a turned phone frame and a cut go
through render.py. Each shot's engine is kept in the state (done[name].engine, engines). The sound is NOT render.py's (gain, fades, limiter, loudness): for
"keeping" and "master" the camera's PCM is re-wrapped sample-exact (same bits, checked by comparing decoded PCM);
for "sending" it is encoded to AAC without any gain. A cut ("mode": "cut") is render.py's programme, sound mixed.

JOB.json: {"title": film name, "dest": folder, "preset": "keeping" | "sending" | "master", "mode": "clips" | "cut",
           "cache": analysis cache (clips.json), "grades": grades file, "squeeze": {clip: factor}, "look": name|null,
           "look_strength": s|null,
           "items": [{"clip": id, "name": shown name, "in_s": s, "out_s": s}]   (clips; out_s missing = the whole clip)
           "edl": EDL file, "fps": the film's rate ("24000/1001")                (cut)
           "id": the job's id (a state of another job in the same place is not resumed),
           [slowmo] "slow": true | [clip ids]  (those takes filmed faster than the film, played at the film's rate "fps":
                    every frame kept), "slow_sound": "natural" | "deep" | "none" (default: the film's remembered choice),
                    "no_sound": true (no sound track at all, any speed)}

Frame rate: a clip keeps its own rate (read from the camera file: 23.976, 25, 29.97, 50, 59.94, 119.88 ...); a cut is
made at the film's rate (job "fps", default 24000/1001).
"""
import hashlib
import copy
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from fractions import Fraction


def _userhome(p):
    """[testhome] ~ under a test instance's own home (CFFIXED_USER_HOME, agentic/run-dev.sh), else the user's: a test
    never writes the real stores (only Apple's frameworks honour CFFIXED_USER_HOME by themselves)"""
    h = os.environ.get('CFFIXED_USER_HOME')
    return os.path.join(h, p[2:]) if h and p.startswith('~/') else os.path.expanduser(p)

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
FPS_F = Fraction(24000, 1001)


def _bin(name):
    for p in (os.environ.get(name.upper()), '/opt/homebrew/bin/' + name, os.path.expanduser('~/CraftRoot/bin/' + name)):
        if p and os.access(p, os.X_OK):
            return p
    return name


FFMPEG, FFPROBE = _bin('ffmpeg'), _bin('ffprobe')

PRESETS = {
    # words the artist reads -> picture options; ext; audio handling. "keeping": constant quality 82 (the session of
    # 2026-12-05 measured about 45 to 60 Mb/s at 4K24 on clean pictures, against 16 Mb/s at 70, too thin to keep a
    # 135 Mb/s camera file), the encoder's fast mode (the filmmaker: "fast encode looks very very similar to me"), no
    # added grain. A look that adds noise-like texture (grain) keeps 82 too: lowering it is the artist's call.
    'keeping': {'words': 'for keeping', 'codec': 'hevc', 'quality': 82, 'fast': True, 'half': False, 'ext': '.mov', 'audio': 'pcm'},
    'sending': {'words': 'for sending', 'codec': 'hevc', 'quality': 60, 'fast': True, 'half': True, 'ext': '.mp4', 'audio': 'aac'},
    'master': {'words': 'master', 'codec': 'prores', 'quality': None, 'fast': False, 'half': False, 'ext': '.mov', 'audio': 'pcm'},
}
# the picture engine (see make_picture): 'fast' = fastexport.py (it chooses Metal when the source and the look allow
# it, else its ffmpeg chain); 'ffmpeg' = render.py's chain for every shot (the engine before fastexport)
ENGINE = os.environ.get('KDL_EXPORT_ENGINE', 'fast')
LAST = {}    # the picture step's report on the shot just made: engine, and fastexport's plan and result
FOLDER = {'keeping': 'For keeping', 'sending': 'For sending', 'master': 'Master'}


def default_dest(title, preset):
    return os.path.join(_userhome('~/Movies'), re.sub(r'[/:]', '-', title or 'Film'), FOLDER.get(preset, 'To show'))


# [deliver] a deliverable: one frame size x one picture quality x one sound level, chosen by the artist from the size
# ladder (deliver.py) or named in words ("1080p high quality 96k"). job['deliver'] = {'frame': '4K' | '1080p' | '720p',
# 'height': lines or None (the shot's own), 'quality': VideoToolbox 1..100, 'aac': kbps or None (sound as recorded),
# 'label': the artist's words for it}. Picture graded at that size in one pass; the chosen sound muxed in the same job.
def deliver_preset(d):
    return {'words': d.get('label') or 'to show', 'codec': 'hevc', 'quality': int(d.get('quality') or 70), 'fast': True, 'half': False,
            'ext': '.mp4' if d.get('aac') else '.mov', 'audio': 'aac' if d.get('aac') else 'pcm', 'aac_kbps': d.get('aac'), 'deliver': d}


def deliver_size(canvas, height):
    """the deliverable's frame: the shot's own frame fitted inside a box of `height` lines (1920x1080 for 1080p; an
    upright frame inside 1080x1920), even numbers, never larger than the shot's own"""
    w, h = int(canvas[0]), int(canvas[1])
    if not height or min(w, h) <= height:
        return (w, h)
    box = (height * 16 // 9, height) if w >= h else (height, height * 16 // 9)
    k = min(box[0] / float(w), box[1] / float(h), 1.0)
    return (max(2, int(round(w * k / 2.0)) * 2), max(2, int(round(h * k / 2.0)) * 2))


def _safe(name):
    return re.sub(r'[/:\\]', '-', name).strip() or 'shot'



_FILE_EXT = re.compile(r'\.(mp4|mov|mts|m4v|mxf|avi|mkv)$', re.I)


def shot_words(it, c=None):
    """[polish] the shot as the artist reads it: the name the app gave it, unless that is still the camera file (a
    library without shot names), then the library's caption, then its number; never a file name or stem."""
    c = c or {}
    stem = it.get('clip') or c.get('clip') or ''
    src = os.path.basename(c.get('source_path') or '')
    for n in (it.get('name'), c.get('name'), c.get('caption')):
        if n and n not in (stem, src, os.path.splitext(src)[0]) and not _FILE_EXT.search(n):
            return n
    num = c.get('shot')
    return 'shot %d' % num if isinstance(num, int) and num > 0 else 'this shot'


def _clips(job):
    return {r['clip']: r for r in json.load(open(os.path.join(job['cache'], 'clips.json')))}


def _probe(path, entries='stream=codec_type,codec_name,codec_tag_string,sample_fmt,bits_per_raw_sample,sample_rate,channels,nb_frames,'
                        'width,height,r_frame_rate,avg_frame_rate,color_primaries,color_transfer,color_space:format=duration'):
    # [sizecard] remembered per file version: a ladder plans every step of every shot and asked the same file again and again
    try:
        st = os.stat(path)
        key = (path, entries, st.st_size, st.st_mtime_ns)
    except OSError:
        key = None
    if key in _PROBED:
        return copy.deepcopy(_PROBED[key])
    r = subprocess.run([FFPROBE, '-v', 'error', '-show_entries', entries, '-of', 'json', path], capture_output=True, text=True)
    j = json.loads(r.stdout or '{}')
    if key is not None and r.returncode == 0:
        _PROBED[key] = copy.deepcopy(j)
    return j


_PROBED = {}


def _audio_codec(src):
    a = [s for s in _probe(src).get('streams', []) if s.get('codec_type') == 'audio']
    return a[0].get('codec_name') if a else None


def _whole(item, src):
    """True when the item is the whole camera file (its sound can then be the camera's own stream, copied)."""
    return item['in_s'] <= 1e-6 and item['out_s'] >= float(_probe(src).get('format', {}).get('duration') or 0) - 0.05


def _pcm_codec(src):
    a = [s for s in _probe(src).get('streams', []) if s.get('codec_type') == 'audio']
    if not a:
        return None
    fmt = a[0].get('sample_fmt', '')
    return 'pcm_s24le' if fmt.startswith('s32') or (a[0].get('bits_per_raw_sample') or '') == '24' else 'pcm_s16le'


def _frames(in_s, out_s, fps=FPS_F):
    return int(round((out_s - in_s) * fps))


_rates = {}


def source_fps(src):
    """The camera file's own frame rate as a Fraction (r_frame_rate), 24000/1001 when it cannot be read."""
    if src not in _rates:
        r = subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=r_frame_rate', '-of', 'csv=p=0', src],
                           capture_output=True, text=True)
        try:
            f = Fraction(r.stdout.strip().split('\n')[0].split(',')[0].strip())   # a turned file adds a side-data column
            _rates[src] = f if 1 <= f <= 1000 else FPS_F
        except (ValueError, ZeroDivisionError):
            _rates[src] = FPS_F
    return _rates[src]


def _fps_arg(f):
    return '%d/%d' % (f.numerator, f.denominator)


def _iso_class(clip):
    """Shots that cost the same per second: the denoise strength render.py picks by ISO (render.denoise_filter)."""
    iso = (clip or {}).get('camera_settings_at_start', {}).get('iso')
    if not iso or iso < 3200:
        return 0
    return 1 if iso < 6400 else 2 if iso < 12800 else 3


def _preset_args(preset, canvas=None):
    p = PRESETS[preset]
    args = ['--codec', p['codec']] + (['--quality', str(p['quality'])] if p['quality'] else []) + (['--fast'] if p['fast'] else [])
    if canvas:
        args += ['--canvas', '%dx%d' % canvas]
    return args + (['--half'] if p['half'] else [])


_turns = {}


def rotation(path):
    """The file's display rotation in degrees: a phone filming upright stores a landscape frame tagged 90 or 270, and
    ffmpeg turns the picture upright when it decodes (render.rotation is the same reading for the picture chain)."""
    if path not in _turns:
        r = subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream_side_data=rotation:stream_tags=rotate',
                            '-of', 'json', path], capture_output=True, text=True)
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


def clip_canvas(width, height, squeeze=1.0, widen=False):
    """The frame of a whole clip: its own shape and size, an anamorphic one de-squeezed, never cropped to 16:9.
    widen (for keeping, master): every line the sensor recorded is kept and the width grows by the squeeze
    (3840x2160 at 1.6x -> 6144x2160); otherwise (for sending) the width is kept and the height divided
    (3840x2160 at 1.6x -> 3840x1350). Both are the 2.84:1 the lens saw."""
    sq = float(squeeze or 1.0)
    w, h = int(width), int(height)
    if sq > 1.01:
        if widen:
            w = int(round(w * sq))
        else:
            h = int(round(h / sq))
    return w // 2 * 2, h // 2 * 2


def _render_args(job, preset, canvas=None):
    args = ['--cache', job['cache'], '--grades', job['grades'], '--no-qc', '--loudness', 'off'] + _preset_args(preset, canvas)
    if job.get('squeeze'):
        sq = os.path.join(job['_work'], 'squeeze.json')
        json.dump(job['squeeze'], open(sq, 'w'))
        args += ['--squeeze', sq]
    if job.get('look'):
        args += ['--look', job['look']]
        if job.get('look_strength') is not None:
            args += ['--look-strength', str(job['look_strength'])]
    return args


_child = None


def _kill_child(sig=signal.SIGTERM):
    """The running step and everything it started (render.py's ffmpeg): its own process group."""
    if _child is not None:
        try:
            os.killpg(_child.pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def _run(cmd, cancel=None):
    global _child
    _child = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL, start_new_session=True)
    if cancel is None:
        out, err = _child.communicate()
    else:
        while True:
            try:
                out, err = _child.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if cancel():
                    _kill_child()
    rc, _child = _child.returncode, None
    return rc, out, err


class ExportError(RuntimeError):
    """A failure: `kind` says which film sentence tells it (disk, source, picture, sound), `details` is the raw cause
    (for the card's Details and the trace only, never the line the artist or the chat agent reads)."""

    def __init__(self, kind, details):
        RuntimeError.__init__(self, details)
        self.kind, self.details = kind, (details or '').strip()[-1200:]


def _kind_of(err, fallback):
    e = (err or '').lower()
    if 'no space left' in e or 'disk full' in e or 'enospc' in e:
        return 'disk'
    if 'no such file' in e or 'does not exist' in e or 'not found' in e and 'source' in e:
        return 'source'
    return fallback


def make_picture(source, grade, out, options, progress=None, cancel=None):
    """THE picture step, the one place an engine is chosen. Stable signature:
      source   {'clip', 'path', 'in_s', 'out_s', 'fps' (Fraction), 'width', 'height', 'squeeze', 'iso', 'whole'}
      grade    {'id': the grade's key in the grades file, 'look': name|None, 'look_strength': s|None}
               (the grade dict, its look and its steady white-balance track 'wb_track' are in options['grades'])
      out      the picture file to write (its sound, if any, is not used: the caller joins the camera's own)
      options  {'codec', 'quality', 'fast', 'canvas': (w, h), 'cache', 'grades', 'squeeze_file', 'work', 'speed_book'}
      progress progress(fraction 0..1, seconds_left or None, engine) or None;  cancel  cancel() -> True to stop now
               (raise ExportError('cancelled'))
    Returns the seconds it took; LAST['engine'] says which engine made it. Engines: fastexport ('metal' or its 'ffmpeg'
    chain, chosen per clip by fastexport.plan_clip) for HEVC whole shots and pieces; render.py's chain ('render') for
    ProRes masters, a cut's sample without a canvas, a phone's turned frame, or with KDL_EXPORT_ENGINE=ffmpeg."""
    LAST.clear()
    if ENGINE not in ('fast', 'ffmpeg'):
        raise ExportError('picture', 'unknown export engine %r' % ENGINE)
    if _fast_ok(source, options):
        return _picture_fast(source, grade, out, options, progress, cancel)
    if options.get('stab'):
        # [steadyrender] the steadying is rendered by the fast exporter only (10-bit, in the same pass as the grade):
        # better to stop than to make a shot the artist steadied without its steadying
        raise ExportError('picture', 'this shot is steadied, and steadying is made only by the fast exporter (HEVC deliverables)')
    LAST['engine'] = 'render'
    return _picture_ffmpeg(source, grade, out, options, (lambda f: progress(f, None, 'render')) if progress else None, cancel)


def _fast_ok(source, options):
    """fastexport makes HEVC only, at a given canvas, from a frame that is not turned by a tag."""
    return ENGINE == 'fast' and options.get('codec') == 'hevc' and options.get('canvas') and rotation(source['path']) not in (90, 270)


def _fx():
    sys.path.insert(0, HERE)
    import fastexport
    return fastexport


def denoise_of(job, clip):
    """[denoise] the artist's 'clean up the noise' choice for a shot: job['denoise'] is one word / amount for every shot
    or {clip: word}; default 'off' (never applied to the picture unless chosen)."""
    d = job.get('denoise')
    if isinstance(d, dict):
        d = d.get(clip, d.get('*', 'off'))
    return 'off' if d in (None, '', False) else d


def fast_plan(source, grade, options):
    """fastexport's plan for one shot (engine, frames, the estimate from its speed book), from the export's own inputs."""
    fx = _fx()
    import colorsci as cs
    grades = cs.load_grades(options['grades'])
    gid = grade.get('id') or source['clip']
    if gid not in grades:
        raise ExportError('picture', 'the look of one shot could not be found')
    o = {'canvas': tuple(options['canvas']), 'squeeze': float(source.get('squeeze') or 1.0), 'quality': options.get('quality') or fx.DEFAULT_QUALITY,
         'fast_encode': bool(options.get('fast', True)), 'iso': source.get('iso'), 'denoise': source.get('denoise') or 'off', 'record': False, 'verify': False,
         'work': options.get('fast_work') or None, 'speed_book': options.get('speed_book')}
    if not source.get('whole'):
        o.update(ss=float(source['in_s']), t=float(source['out_s']) - float(source['in_s']))
    if options.get('size'):
        # [deliver] the deliverable's frame size made in the same GPU pass as the grade (no full-size file in between)
        o['size'] = tuple(int(v) for v in options['size'])
    if options.get('cache_dir'):
        o['cache_dir'] = options['cache_dir']
    if options.get('stab'):
        o['stab'] = options['stab']           # [steadyrender] the artist's chosen crop: rendered steadied
    o.update(options.get('fx') or {})       # [deliver] trials and probes: fastexport options as they are
    return fx.plan_clip(source['path'], grades[gid], look=grade.get('look'), look_strength=grade.get('look_strength'), options=o)


def _picture_fast(source, grade, out, options, progress, cancel):
    fx = _fx()
    t0 = time.time()
    try:
        p = fast_plan(source, grade, options)
    except fx.ExportError as e:
        raise ExportError(_kind_of(str(e), 'picture'), str(e))
    LAST.update(engine=p.engine, plan=p, reasons=p.reasons)

    def prog(d):
        if progress and d.get('frames_total'):
            progress(min(1.0, d.get('frames_done', 0) / float(d['frames_total'])), d.get('seconds_left'), p.engine)
    try:
        res = fx.run(p, out, prog if progress else None, cancel)
    except fx.Cancelled:
        raise ExportError('cancelled', 'stopped')
    except fx.ExportError as e:
        if cancel and cancel():
            raise ExportError('cancelled', 'stopped')
        raise ExportError(_kind_of(str(e), 'picture'), str(e))
    except OSError as e:
        raise ExportError('disk' if 'No space' in str(e) else 'picture', str(e))
    LAST['result'] = res
    return time.time() - t0


def fast_learn(options):
    """The finished shot passed export.py's checks: fastexport's speed book learns from it (only from checked files)."""
    if LAST.get('result') and LAST.get('plan') is not None:
        try:
            _fx().SpeedBook(options.get('speed_book')).add(LAST['result'], LAST['plan'])
        except Exception as e:  # noqa: BLE001  (the book is a help for estimates, never a reason to fail an export)
            print('export: speed book not updated: %r' % e, file=sys.stderr)


def _picture_ffmpeg(source, grade, out, options, progress, cancel):
    t0 = time.time()
    work = tempfile.mkdtemp(prefix='pic_', dir=options['work'])
    try:
        edl = os.path.join(work, 'edl.json')
        seg = {'clip': source['clip'], 'in_s': source['in_s'], 'out_s': source['out_s']}
        if grade.get('id'):
            seg['grade'] = grade['id']
        json.dump({'title': source['clip'], 'segments': [seg]}, open(edl, 'w'))
        args = ['--cache', options['cache'], '--grades', options['grades'], '--no-qc', '--loudness', 'off', '--codec', options['codec']]
        if options.get('quality'):
            args += ['--quality', str(options['quality'])]
        if options.get('fast'):
            args += ['--fast']
        if options.get('canvas'):
            args += ['--canvas', '%dx%d' % tuple(options['canvas'])]
        if options.get('half'):
            args += ['--half']
        if options.get('squeeze_file'):
            args += ['--squeeze', options['squeeze_file']]
        # [noise] the artist's noise choice (default off): render.py's own default would clean up by ISO
        args += ['--denoise', str(source.get('denoise') or 'off')]
        if grade.get('look'):
            args += ['--look', grade['look']]
            if grade.get('look_strength') is not None:
                args += ['--look-strength', str(grade['look_strength'])]
        if progress:
            progress(0.0)
        rc, _, err = _run([PY, os.path.join(HERE, 'render.py'), edl, '--out', work, '--fps', _fps_arg(source['fps'])] + args, cancel)
        if cancel and cancel():
            raise ExportError('cancelled', 'stopped')
        pic = [os.path.join(work, f) for f in os.listdir(work) if f.startswith('cut') and f.endswith(('.mp4', '.mov')) and '.partial' not in f]
        if rc != 0 or not pic:
            raise ExportError(_kind_of(err, 'picture'), err or 'render.py ended with %s' % rc)
        shutil.move(pic[0], out)
        if progress:
            progress(1.0)
        return time.time() - t0
    finally:
        shutil.rmtree(work, ignore_errors=True)


def chosen_sound(job, item):
    """[sound] The sound the artist chose for this take (soundtake.py: the mix or the fully cleaned voice), when it is
    not the camera's: {use, file, words, aac_kbps}. A cut keeps its programme sound; an unknown library: the camera's."""
    if job.get('mode') != 'clips' or not job.get('cache'):
        return None
    try:
        import soundtake
        c = soundtake.chosen(job['cache'], item['clip'])
    except Exception:          # a broken sound state never stops an export: the camera's sound is used
        return None
    return c if c.get('file') else None


def slow_rate(job, item, src):
    """[slowmo] the film's rate when this take is to be slowed (asked in job['slow'] and filmed faster), else None"""
    want = job.get('slow')
    if not want or (isinstance(want, (list, tuple, set)) and item['clip'] not in want):
        return None
    import slowmo
    film = Fraction(str(job.get('fps') or '24000/1001'))
    return film if slowmo.factor(source_fps(src), film) else None


def slow_sound_of(job):
    """[slowmo] the sound of slowed takes: the job's choice, else the film's remembered one (natural at first)"""
    import slowmo
    if job.get('slow_sound') in slowmo.MODES:
        return job['slow_sound']
    return slowmo.sound_choice(os.path.dirname(os.path.abspath(job['cache']))) if job.get('cache') else 'natural'


def render_shot(job, item, out_path, preset, cancel=None, progress=None):
    """One whole graded shot: the picture (make_picture), the original sound re-wrapped (or AAC without gain). Returns seconds."""
    t0 = time.time()
    work = tempfile.mkdtemp(prefix='shot_', dir=job['_work'])
    try:
        c = _clips(job)[item['clip']]
        src = c['source_path']
        if not os.path.exists(src):
            raise ExportError('source', 'missing camera file: ' + src)
        sq = float((job.get('squeeze') or {}).get(item['clip'], 1.0))
        p = PRESETS[preset]
        canvas = None                             # a cut's sample: the cut's canvas (render.py's)
        out_size = None
        if job['mode'] == 'clips':
            canvas = clip_canvas(*shown_size(src, c.get('width') or 3840, c.get('height') or 2160), sq, widen=not p['half'] and not p.get('deliver'))
            if p['half']:
                canvas = (canvas[0] // 4 * 2, canvas[1] // 4 * 2)
            if p.get('deliver'):
                out_size = deliver_size(canvas, p['deliver'].get('height'))
                if out_size == tuple(canvas):
                    out_size = None
        sqf = None
        if job.get('squeeze'):
            sqf = os.path.join(job['_work'], 'squeeze.json')
            json.dump(job['squeeze'], open(sqf, 'w'))
        ext = '.mov' if p['codec'] == 'prores' else '.mp4'
        pic0 = os.path.join(work, 'picture' + ext)
        slow = slow_rate(job, item, src)                              # [slowmo]
        fx_opts = job.get('fx')
        if slow:
            fx_opts = dict(fx_opts or {}, out_fps=slow, audio='none')
        make_picture({'clip': item['clip'], 'path': src, 'in_s': item['in_s'], 'out_s': item['out_s'], 'fps': source_fps(src),
                      'width': c.get('width'), 'height': c.get('height'), 'squeeze': sq,
                      'iso': (c.get('camera_settings_at_start') or {}).get('iso'), 'whole': _whole(item, src), 'denoise': denoise_of(job, item['clip'])},
                     {'id': item.get('grade'), 'look': job.get('look'), 'look_strength': job.get('look_strength')}, pic0,
                     {'codec': p['codec'], 'quality': p['quality'], 'fast': p['fast'], 'canvas': canvas, 'half': p['half'] and canvas is None, 'cache': job['cache'],
                      'grades': job['grades'], 'squeeze_file': sqf, 'work': work, 'speed_book': speed_book(job),
                      'fast_work': fast_work(job), 'size': out_size, 'fx': fx_opts,
                      'stab': (steady_track(job, src) or {}).get('track')}, progress, cancel)
        if out_size and LAST.get('engine') not in ('metal', 'ffmpeg'):
            raise ExportError('picture', 'a smaller deliverable needs the fast exporter')
        LAST['size'] = out_size
        pic = [pic0]
        fps = source_fps(src)
        nfr = _frames(item['in_s'], item['out_s'], fps)
        dur = float(nfr / fps)
        part = out_path + '.partial' + PRESETS[preset]['ext']
        cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', pic[0], '-i', src, '-map', '0:v:0']
        pcm = _pcm_codec(src)
        acodec = _audio_codec(src)
        snd = chosen_sound(job, item)
        aac = PRESETS[preset].get('aac_kbps') or 192
        if slow or job.get('no_sound'):
            if slow and LAST.get('engine') not in ('metal', 'ffmpeg'):
                raise ExportError('picture', 'slow motion needs the fast exporter')
            cmd = _slow_or_silent_sound(job, item, src, snd, slow, nfr, cmd, preset, work)   # [slowmo]
        elif snd:
            # the artist's chosen sound (already on the camera's timeline, its exact length): untouched for keeping and
            # master (24-bit PCM, the same samples), AAC at the chosen level for sending
            cmd[cmd.index(src)] = snd['file']
            cmd += ['-map', '1:a:0', '-af', 'atrim=start=%.6f:end=%.6f,asetpts=PTS-STARTPTS' % (item['in_s'], item['in_s'] + dur)]
            cmd += (['-c:a', 'pcm_s24le'] if PRESETS[preset]['audio'] == 'pcm'
                    else ['-c:a', 'aac', '-b:a', '%dk' % int(PRESETS[preset].get('aac_kbps') or snd.get('aac_kbps') or 192)])
        elif acodec and not acodec.startswith('pcm') and PRESETS[preset]['audio'] == 'aac' and PRESETS[preset].get('deliver'):
            # [deliver] a camera that records compressed sound, at the deliverable's sound level
            cmd += ['-map', '1:a:0', '-af', 'atrim=start=%.6f:end=%.6f,asetpts=PTS-STARTPTS' % (item['in_s'], item['in_s'] + dur), '-c:a', 'aac', '-b:a', '%dk' % aac]
        elif acodec and not acodec.startswith('pcm') and PRESETS[preset]['audio'] == 'pcm' and _whole(item, src):
            # a camera that records compressed sound (a phone's AAC): its own stream, copied untouched
            cmd += ['-map', '1:a:0', '-c:a', 'copy']
        elif pcm:
            # sample exact: decode, cut at sample positions, write the same samples (no gain, no resample)
            cmd += ['-map', '1:a:0', '-af', 'atrim=start=%.6f:end=%.6f,asetpts=PTS-STARTPTS' % (item['in_s'], item['in_s'] + dur)]
            cmd += ['-c:a', pcm] if PRESETS[preset]['audio'] == 'pcm' else ['-c:a', 'aac', '-b:a', '%dk' % aac]
        cmd += ['-c:v', 'copy'] + (['-tag:v', 'hvc1'] if preset != 'master' else []) + ['-movflags', '+faststart', '-f',
                                                                                         'mov' if out_path.endswith('.mov') else 'mp4', part]
        rc, _, err = _run(cmd, cancel)
        if cancel and cancel():
            raise ExportError('cancelled', 'stopped')
        if rc != 0:
            raise ExportError(_kind_of(err, 'sound'), err)
        os.replace(part, out_path)
        return time.time() - t0
    finally:
        shutil.rmtree(work, ignore_errors=True)
        for f in (out_path + '.partial' + PRESETS[preset]['ext'],):
            if os.path.exists(f):
                os.remove(f)


def _slow_or_silent_sound(job, item, src, snd, slow, nfr, cmd, preset, work):
    """[slowmo] the mux command's sound for a slowed take (natural / deep / none) or for 'no sound': the slowed sound
    is made from the artist's chosen sound when there is one, else the camera's, exactly as long as the picture"""
    import slowmo
    mode = 'none' if job.get('no_sound') else slow_sound_of(job)
    if mode == 'none' or not (snd or _audio_codec(src)):
        return cmd[:cmd.index('-i', cmd.index('-i') + 1)] + ['-map', '0:v:0']
    base = snd['file'] if snd else src
    wav = os.path.join(work, 'slow-sound.wav')
    r = slowmo.slow_sound(base, wav, source_fps(src), slow, mode, ss=float(item['in_s']), frames=nfr)
    LAST['slow_sound'] = r
    cmd = list(cmd)
    cmd[cmd.index('-i', cmd.index('-i') + 1) + 1] = wav
    cmd += ['-map', '1:a:0']
    cmd += ['-c:a', 'pcm_s24le'] if PRESETS[preset]['audio'] == 'pcm' else ['-c:a', 'aac', '-b:a', '%dk' % int(PRESETS[preset].get('aac_kbps') or 192)]
    return cmd


def fast_work(job):
    """[deliver] fastexport's scratch (LUTs, configs) for this job: in its own cache folder, never under the export's
    place, whose name is the film's and the artist's words (a comma there broke the picture chain: ffmpeg reads a
    comma in a LUT path as the end of a filter)"""
    base = os.environ.get('KDL_EXPORT_WORK') or _userhome('~/Library/Caches/kdenlive/agentic/fastexport')
    key = hashlib.sha1(job['dest'].encode()).hexdigest()[:12]
    return os.path.join(base, 'jobs', re.sub(r'[^A-Za-z0-9_-]', '_', str(job.get('id') or 'job'))[:40] + '-' + key)


def speed_book(job):
    """fastexport's speed book: KDL_EXPORT_SPEED, else the job's own (tests), else fastexport's place on this Mac."""
    return os.environ.get('KDL_EXPORT_SPEED') or job.get('speed_book') or None


def sound_file_ok(sound):
    return isinstance(sound, dict) and bool(sound.get('file')) and os.path.exists(sound['file'])


def _pcm_md5(path, start, dur, codec):
    r = subprocess.run([FFMPEG, '-v', 'error', '-i', path, '-map', '0:a:0', '-af',
                        'atrim=start=%.6f:end=%.6f' % (start, start + dur), '-c:a', codec, '-f', 'md5', '-'], capture_output=True, text=True)
    return r.stdout.strip()


def verify(out, src, in_s, out_s, untouched=True, squeeze=1.0, half=False, sound=None, size=None, play_fps=None, no_sound=False):
    """Duration, frame count, the frame's shape and size (the source's, de-squeezed), Rec.709 tags, hvc1 (plays in
    QuickTime), the sound identical to the source. One line."""
    p = _probe(out)
    st = p.get('streams', [])
    v = next((s for s in st if s.get('codec_type') == 'video'), {})
    a = next((s for s in st if s.get('codec_type') == 'audio'), None)
    fps = source_fps(src)
    want = _frames(in_s, out_s, fps)
    sv = next((s for s in _probe(src).get('streams', []) if s.get('codec_type') == 'video'), {})
    if sv.get('nb_frames'):                  # a whole clip has the frames the camera wrote, not its rounded length
        want = min(want, int(sv['nb_frames']) - int(round(in_s * fps)))
    problems = []
    got = int(v.get('nb_frames') or 0)
    if got != want:
        problems.append('%d frames instead of %d' % (got, want))
    shape = None
    if sv.get('width') and sv.get('height') and v.get('width') and v.get('height'):
        sw, sh = shown_size(src, sv['width'], sv['height'])      # the frame as shown (a phone's upright clip)
        want_ar = sw * float(squeeze or 1.0) / sh
        got_ar = v['width'] / float(v['height'])
        ww, wh = clip_canvas(sw, sh, squeeze, widen=not half)
        if half:
            ww, wh = ww // 4 * 2, wh // 4 * 2
        if size:                                # [deliver] the deliverable's own frame size
            ww, wh = int(size[0]), int(size[1])
            want_ar = ww / float(wh)
        if rotation(out) in (90, 270):          # an output that relies on a turn tag: compare as shown
            v = dict(v, width=v['height'], height=v['width'])
        shape = '%dx%d' % (v['width'], v['height'])
        if abs(got_ar - want_ar) / want_ar > 0.01:
            problems.append('its frame is %s (%.2f:1) instead of the camera\'s %.2f:1' % (shape, got_ar, want_ar))
        elif (v['width'], v['height']) != (ww, wh):
            problems.append('its frame is %s instead of %dx%d' % (shape, ww, wh))
    if any(v.get(k) != 'bt709' for k in ('color_primaries', 'color_transfer', 'color_space')):
        problems.append('the colour is not marked for ordinary screens')
    if v.get('codec_name') == 'hevc' and v.get('codec_tag_string') != 'hvc1':
        problems.append('QuickTime will not play it (not tagged hvc1)')
    dur = float(p.get('format', {}).get('duration') or 0)
    rate = _rate_of(v)
    shown = Fraction(play_fps) if play_fps else fps                 # [slowmo] a slowed take plays at the film's rate
    if rate and abs(rate - float(shown)) / float(shown) > 0.002:
        problems.append('%s frames a second instead of %s' % (_rate_words(rate), _rate_words(shown)))
    if abs(dur - want / float(shown)) > 0.05:
        problems.append('it lasts %.2f s instead of %.2f s' % (dur, want / float(shown)))
    slow_words = None
    if play_fps or no_sound:
        _verify_slow_sound(out, a, no_sound, shown, problems)
        sound = chosen = None
        pcm = None
        import slowmo
        k = slowmo.factor(fps, shown) if play_fps else None
        slow_words = (('slowed %s times, ' % ('%g' % round(float(k), 2))) if k else '') + ('no sound' if a is None else 'the slowed sound in sync')
    else:
        chosen, sound = sound, None
        pcm = _pcm_codec(src)
    chosen_line = ''
    if sound_file_ok(chosen):
        d = want / float(fps)
        if a is None:
            problems.append('the sound is missing')
        elif untouched:
            if _pcm_md5(out, 0, d, 'pcm_s24le') != _pcm_md5(chosen['file'], in_s, d, 'pcm_s24le'):
                problems.append('the sound is not the one you chose, exactly')
            else:
                chosen_line = ', %s exactly as made' % chosen['words']
        else:
            import audiosync
            m = audiosync.measure(chosen['file'], out) if in_s == 0 else {'ok': True, 'offset_s': 0.0}
            if not m['ok'] or abs(m['offset_s']) > 0.002:
                problems.append('the sound you chose is not in sync in the finished file')
            else:
                chosen_line = ', %s in sync (checked)' % chosen['words']
        pcm = None                         # the camera's sound is not expected
    if pcm and a is None:
        problems.append('the sound is missing')
    elif pcm and untouched:
        d = want / float(fps)
        sc = _audio_codec(src)
        if sc and not sc.startswith('pcm') and a.get('codec_name') == sc:
            # the camera's compressed stream copied: the same decoded sound from start to end
            d = float(_probe(src).get('format', {}).get('duration') or d)
            sound = _pcm_md5(out, 0, d, 'pcm_f32le') == _pcm_md5(src, 0, d, 'pcm_f32le')
        else:
            sound = _pcm_md5(out, 0, d, pcm) == _pcm_md5(src, in_s, d, pcm)
        if not sound:
            problems.append('the sound is not identical to the camera\'s')
    line = ('Checked: all %d frames, %.1f s, its own frame%s, colour right for screens%s%s.' % (
        got, dur, (' (%s)' % shape) if shape else '', ', plays in QuickTime' if v.get('codec_tag_string') in ('hvc1', 'apch') else '',
        ', the camera\'s sound exactly as recorded' if sound is True else (', ' + slow_words) if slow_words else chosen_line)
            if not problems else 'Something is wrong: ' + '; '.join(problems) + '.')
    return {'ok': not problems, 'line': line, 'frames': got, 'duration_s': round(dur, 3), 'sound_identical': sound is True, 'problems': problems,
            'sound': slow_words or (chosen['words'] if sound_file_ok(chosen) else None),
            'fps': _fps_arg(fps), 'frame': shape}


def _verify_slow_sound(out, a, no_sound, fps, problems):
    """[slowmo] no sound asked: none there; a slowed sound: there and as long as the picture (within one frame)"""
    if no_sound:
        if a is not None:
            problems.append('it has a sound track, and none was asked for')
        return
    if a is None:
        return                     # a slowed take asked without sound (its own choice), or a camera without sound
    r = subprocess.run([FFPROBE, '-v', 'error', '-show_entries', 'stream=codec_type,duration', '-of', 'json', out], capture_output=True, text=True)
    d = {x.get('codec_type'): float(x.get('duration') or 0) for x in json.loads(r.stdout or '{}').get('streams', [])}
    ad, vd = d.get('audio', 0.0), d.get('video', 0.0)
    if ad and vd and abs(ad - vd) > 1.0 / float(fps):
        problems.append('the slowed sound is %.2f s, the picture %.2f s' % (ad, vd))


def _rate_of(v):
    """The written rate: the average (frames / time); a container's r_frame_rate can read 120 for 119.88."""
    for k in ('avg_frame_rate', 'r_frame_rate'):
        try:
            f = Fraction(v.get(k) or '0/0')
            if f > 0:
                return float(f)
        except (ValueError, ZeroDivisionError):
            pass
    return None


def _rate_words(f):
    x = float(f)
    return ('%d' % round(x)) if abs(x - round(x)) < 1e-6 else ('%.3f' % x).rstrip('0')


def verify_cut(out, frames, fps):
    """A made cut: frame count of its programme, length, Rec.709, hvc1 (its sound is the cut's mix, not compared)."""
    p = _probe(out)
    st = p.get('streams', [])
    v = next((s for s in st if s.get('codec_type') == 'video'), {})
    problems = []
    got = int(v.get('nb_frames') or 0)
    if got != frames:
        problems.append('%d frames instead of %d' % (got, frames))
    if any(v.get(k) != 'bt709' for k in ('color_primaries', 'color_transfer', 'color_space')):
        problems.append('the colour is not marked for ordinary screens')
    if v.get('codec_name') == 'hevc' and v.get('codec_tag_string') != 'hvc1':
        problems.append('QuickTime will not play it (not tagged hvc1)')
    rate = _rate_of(v)
    if rate and abs(rate - float(fps)) / float(fps) > 0.002:
        problems.append('%s frames a second instead of %s' % (_rate_words(rate), _rate_words(fps)))
    dur = float(p.get('format', {}).get('duration') or 0)
    if abs(dur - frames / float(fps)) > 0.05:
        problems.append('it lasts %.2f s instead of %.2f s' % (dur, frames / float(fps)))
    if not any(s.get('codec_type') == 'audio' for s in st):
        problems.append('the sound is missing')
    line = ('Checked: all %d frames, %.1f s, colour right for screens%s.' % (got, dur, ', plays in QuickTime' if v.get('codec_tag_string') in ('hvc1', 'apch') else '')
            if not problems else 'Something is wrong: ' + '; '.join(problems) + '.')
    return {'ok': not problems, 'line': line, 'frames': got, 'duration_s': round(dur, 3), 'problems': problems}


# ---------------------------------------------------------------------------------------------------------------------


def _prepare(job_path):
    job = json.load(open(job_path))
    job['_job_path'] = os.path.abspath(job_path)
    job.setdefault('preset', 'keeping')
    job.setdefault('mode', 'clips')
    if job['preset'] == 'deliver':
        PRESETS['deliver'] = deliver_preset(job.get('deliver') or {})
    job['dest'] = os.path.expanduser(job.get('dest') or default_dest(job.get('title'), job['preset']))
    job['_work'] = os.path.join(job['dest'], '.export')
    os.makedirs(job['_work'], exist_ok=True)
    if job['mode'] == 'clips':
        clips = _clips(job)
        for it in job['items']:
            it.setdefault('in_s', 0.0)
            if it.get('out_s') is None:          # the whole clip: as long as the camera file
                it['out_s'] = float(clips[it['clip']]['duration_s'])
    return job


def _cut_fps(job):
    return Fraction(str(job.get('fps') or '24000/1001'))


def _outputs(job):
    ext = PRESETS[job['preset']]['ext']
    if job['mode'] == 'cut':
        return [(None, os.path.join(job['dest'], _safe(job.get('title') or 'Cut') + ext))]
    seen, out = {}, []
    for it in job['items']:
        n = _safe(it.get('name') or it['clip'])
        n = os.path.splitext(n)[0]
        seen[n] = seen.get(n, 0) + 1
        out.append((it, os.path.join(job['dest'], n + ('' if seen[n] == 1 else ' %d' % seen[n]) + ext)))
    return out


def _seconds(job):
    if job['mode'] == 'cut':
        e = json.load(open(job['edl']))
        return sum(s['out_s'] - s['in_s'] for s in e['segments'])
    return sum(it['out_s'] - it['in_s'] for it in job['items'])


def _speeds_path(job):
    return job.get('speeds') or os.path.join(os.path.dirname(job['dest'].rstrip(os.sep)), '.export-speeds.json')


def _speed_key(job, clip, preset):
    """Shots that cost the same per second of film: engine, preset, the artist's noise clean-up ([denoise]: chosen, never
    by ISO alone), size of the frame (megapixels), steadied or not ([steadyrender])."""
    c = clip or {}
    dn = denoise_of(job, c.get('clip'))
    dn = 'dn-' + str(dn).replace(' ', '') if dn != 'off' else 'dn0'
    mp = int(round((c.get('width') or 3840) * (c.get('height') or 2160) / 1e6))
    if job['mode'] == 'cut':
        return '%s|%s|%s|cut' % (ENGINE, preset, dn)
    st = '|steadied' if c.get('source_path') and steady_track(job, c['source_path']) else ''
    return '%s|%s|%s|%dMP%s' % (ENGINE, preset, dn, mp, st)


def steady_track(job, src):
    """[steadyrender] The take's steadying when the artist chose a crop for it on the crop card (steady.use writes
    <film>/steady/choices.json and the transform track): {'track', 'cropUsed', 'maxCrop', 'zoom'}, else None. Whole shots
    and the shots of a cut made in one pass ([cutexport]); render.py's programme picture has no steadying (its plan says
    so, see cut_path)."""
    if not job.get('cache'):
        return None
    try:
        with open(os.path.join(job['cache'], 'steady', 'choices.json')) as f:
            t = (json.load(f).get('takes') or {}).get(os.path.abspath(src))
    except (OSError, ValueError, AttributeError):
        return None
    if not t or t.get('off') or not t.get('track') or not os.path.exists(t['track']):
        return None
    return {'track': t['track'], 'cropUsed': t.get('cropUsed'), 'maxCrop': t.get('maxCrop'), 'zoom': t.get('zoom', 'fixed')}


# ---------------------------------------------------------------------------------- a whole cut in one pass [cutexport]
# A cut ("mode": "cut") is made in one pass through the fast exporter (fastexport.run_cut: every shot from its camera file
# with its own grade, look, steadying and in / out points, at the delivery size, the chosen sound in the same job, no
# full-size file in between, the pre-render cache reused per shot) when nothing in it needs render.py's programme; else the
# WHOLE cut takes the existing path (render.py), and the plan says which path and why in film words.

CUT_SLOW = {
    'engine': 'the slower path was asked for',
    'master': 'a ProRes master is made by the slower path',
    'speed': 'a shot plays at another speed',
    'mix': 'there is a dissolve between shots',
    'titles': 'there are titles over the picture',
    'squeeze': 'an anamorphic shot is widened',
    'rate': 'a shot was filmed at another frame rate than the cut',
    'size': 'the shots have different frame sizes',
    'turned': 'a shot is turned upright by its file',
    'format': 'a shot comes from a camera file the quick path does not read exactly (not 10-bit 4:2:2)',
    'other': 'a shot needs a step the quick path does not have',
}


def _cut_segments(job):
    return json.load(open(job['edl']))['segments']


def cut_shots(job):
    """The cut's shots for fastexport.run_cut: camera file, grade, the cut's look, steadying, sound, in / out."""
    import colorsci as cs
    clips = _clips(job)
    grades = cs.load_grades(job['grades'])
    out = []
    for s in _cut_segments(job):
        c = clips[s['clip']]
        gid = s.get('grade') or s['clip']
        st = steady_track(job, c['source_path'])
        snd = None
        try:
            import soundtake
            snd = soundtake.chosen(job['cache'], s['clip']).get('file')
        except Exception:  # noqa: BLE001  (a broken sound state: the camera's sound)
            snd = None
        out.append({'clip': s['clip'], 'name': shot_words(s, c), 'source': c['source_path'], 'grade': grades[gid],
                    'look': job.get('look'), 'look_strength': job.get('look_strength'), 'stab': (st or {}).get('track'),
                    'crop': (st or {}).get('cropUsed'), 'zoom': (st or {}).get('zoom'), 'sound': snd, 'denoise': denoise_of(job, s['clip']),
                    'iso': (c.get('camera_settings_at_start') or {}).get('iso'),
                    'in_s': float(s['in_s']), 'out_s': float(s['out_s']), 'speed': float(s.get('speed', 1.0) or 1.0), 'mix': bool(s.get('mix'))})
    return out


def cut_options(job, shots):
    """fastexport.run_cut's options for this job: the cut's rate, the delivery size, quality and sound."""
    pr = PRESETS[job['preset']]
    fx = _fx()
    info = fx.probe(shots[0]['source'])
    canvas = (int(info['width']), int(info['height']))
    size = None
    if pr.get('deliver'):
        size = deliver_size(canvas, pr['deliver'].get('height'))
    elif pr.get('half'):
        size = (canvas[0] // 4 * 2, canvas[1] // 4 * 2)
    if size == canvas:
        size = None
    o = {'fps': _cut_fps(job), 'size': size, 'quality': pr['quality'], 'fast_encode': pr['fast'],
         'audio': 'aac' if pr['audio'] == 'aac' else 'pcm', 'audio_bitrate': int(pr.get('aac_kbps') or 192) * 1000,
         'work': fast_work(job), 'speed_book': speed_book(job)}
    if os.environ.get('KDL_PRERENDER'):
        o['cache_dir'] = os.environ['KDL_PRERENDER']
    o.update(job.get('cut_fx') or {})          # checks: fastexport options as they are (segment_frames ...)
    return o


def cut_path(job):
    """('one pass', []) when the fast exporter makes the whole cut, else ('slower', [reasons in film words]) for the WHOLE
    cut. Also the shots it looked at (None when it could not)."""
    why = []
    if ENGINE != 'fast':
        why.append(CUT_SLOW['engine'])
    pr = PRESETS[job['preset']]
    if pr['codec'] != 'hevc':
        why.append(CUT_SLOW['master'])
    if job.get('titles'):
        why.append(CUT_SLOW['titles'])
    try:
        shots = cut_shots(job)
    except Exception:  # noqa: BLE001
        return 'slower', why + [CUT_SLOW['other']], None
    fps = _cut_fps(job)
    if any(abs(sh['speed'] - 1.0) > 1e-6 for sh in shots):
        why.append(CUT_SLOW['speed'])
    if any(sh['mix'] for sh in shots):
        why.append(CUT_SLOW['mix'])
    if any(float((job.get('squeeze') or {}).get(sh['clip'], 1.0)) > 1.01 for sh in shots):
        why.append(CUT_SLOW['squeeze'])
    fx = _fx()
    sizes = set()
    for sh in shots:
        info = fx.probe(sh['source'])
        sizes.add((info['width'], info['height']))
        if abs(float(info['fps']) - float(fps)) > 1e-6:
            why.append(CUT_SLOW['rate'])
        if rotation(sh['source']) in (90, 270):
            why.append(CUT_SLOW['turned'])
    if len(sizes) > 1:
        why.append(CUT_SLOW['size'])
    if not why:
        o = cut_options(job, shots)
        for sh in shots:
            try:
                p = fx.cut_shot_plan(sh, dict(o, work=o['work']))
            except fx.ExportError:
                why.append(CUT_SLOW['other'])
                continue
            if p.engine != 'metal':
                why.append(CUT_SLOW['format'] if any(r.startswith('the source is ') for r in p.reasons) else CUT_SLOW['other'])
    seen = []
    for w in why:
        if w not in seen:
            seen.append(w)
    return ('one pass' if not seen else 'slower'), seen, shots


def cut_path_words(path, why, steadied=None):
    """The card's sentence on how the cut is made, and why its estimate is what it is."""
    if path == 'one pass':
        return 'Made in one pass from the camera files, each shot with its own look, straight at this size.'
    s = 'Made the slower way because %s, so it takes longer than a cut without %s.' % (
        ' and '.join(why) if len(why) <= 2 else ', '.join(why[:-1]) + ' and ' + why[-1], 'it' if len(why) == 1 else 'them')
    if steadied:
        names = ', '.join(x['name'] for x in steadied)
        s += ' The steadying you chose for %s is made only in one pass, so this way %s as filmed.' % (
            names, 'it stays' if len(steadied) == 1 else 'they stay')
    return s


def _render_cut_fast(job, out, cancel=None, progress=None):
    fx = _fx()
    shots = cut_shots(job)
    o = cut_options(job, shots)
    t0 = time.time()
    try:
        res = fx.run_cut(shots, out, o, (lambda d: progress(min(1.0, d.get('frames_done', 0) / float(max(d.get('frames_total') or 1, 1))),
                                                           d.get('seconds_left'), 'metal')) if progress else None, cancel)
    except fx.Cancelled:
        raise ExportError('cancelled', 'stopped')
    except fx.ExportError as e:
        if cancel and cancel():
            raise ExportError('cancelled', 'stopped')
        raise ExportError(_kind_of(str(e), 'picture'), str(e))
    LAST.update(engine='metal', result=dict(res, segments_reused=res['pieces_reused'], segments_total=res['pieces_total']), cut=res)
    return time.time() - t0


def load_speeds(job):
    try:
        return json.load(open(_speeds_path(job)))
    except (OSError, ValueError):
        return {}


def record_speed(job, key, per_s=None, start_s=None, bytes_per_s=None):
    """Measured speed per engine (README 15.5.3): kept between exports, the newest measurement weighs half."""
    sp = load_speeds(job)
    r = sp.get(key, {})
    for k, v in (('per_s', per_s), ('start_s', start_s), ('bytes_per_s', bytes_per_s)):
        if v is not None:
            r[k] = round(v if r.get(k) is None else 0.5 * r[k] + 0.5 * v, 4)
    r['n'] = r.get('n', 0) + 1
    r['when'] = int(time.time())
    sp[key] = r
    try:
        tmp = _speeds_path(job) + '.tmp'
        json.dump(sp, open(tmp, 'w'), indent=1)
        os.replace(tmp, _speeds_path(job))
    except OSError:
        pass


JOIN_S = 0.5     # joining the camera's sound to a picture and checking the file, per shot (measured: 0.2 to 0.6 s at 4K)


def _book_estimate(job, item, c):
    """fastexport's estimate for one shot when its speed book has measured that engine, look kind and format on this
    Mac (basis 'measured...'), else None (the shot is then sampled the old way)."""
    if ENGINE != 'fast' or not c:
        return None
    pr = PRESETS[job['preset']]
    src = c.get('source_path')
    if pr['codec'] != 'hevc' or not src or not os.path.exists(src):
        return None
    sq = float((job.get('squeeze') or {}).get(item['clip'], 1.0))
    canvas = clip_canvas(*shown_size(src, c.get('width') or 3840, c.get('height') or 2160), sq, widen=not pr['half'])
    if pr['half']:
        canvas = (canvas[0] // 4 * 2, canvas[1] // 4 * 2)
    source = {'clip': item['clip'], 'path': src, 'in_s': item['in_s'], 'out_s': item['out_s'], 'squeeze': sq,
              'iso': (c.get('camera_settings_at_start') or {}).get('iso'), 'whole': _whole(item, src), 'denoise': denoise_of(job, item['clip'])}
    options = {'codec': 'hevc', 'quality': pr['quality'], 'fast': pr['fast'], 'canvas': canvas, 'grades': job['grades'],
               'speed_book': speed_book(job), 'fast_work': fast_work(job), 'stab': (steady_track(job, src) or {}).get('track'),
               'size_probe': True}
    if not _fast_ok(source, options):
        return None
    try:
        e = fast_plan(source, {'id': item.get('grade'), 'look': job.get('look'), 'look_strength': job.get('look_strength')}, options).estimate
    except Exception:  # noqa: BLE001  (no estimate from the book: the shot is sampled)
        return None
    # only a measurement of the same engine, look kind (denoise and steady included) and source format: anything less
    # is not better than sampling the shot itself
    # [noise] and the size measured on THIS take at the chosen settings (fastexport's size probe: pieces of the take,
    # its noise clean-up included); a size from other footage (the ffmpeg chain has no probe) does not follow the
    # artist's noise choice: such a shot is sampled (its class keyed by the noise level, _speed_key)
    if not str(e.get('size_basis') or '').startswith('this take'):
        return None
    return e if e.get('basis') == 'measured' and e.get('seconds') is not None and e.get('bytes') else None


def plan(job_path, sample=True):
    job = _prepare(job_path)
    outs = _outputs(job)
    total = _seconds(job)
    clips = _clips(job)
    cut_how = None
    if job['mode'] == 'cut':
        cut_how = cut_path(job)
        if cut_how[0] == 'one pass':
            return _plan_cut_fast(job, outs, total, cut_how[2], sample)
    if job['mode'] == 'clips':
        shots = [dict(it) for it in job['items']]
    else:
        shots = [dict(s) for s in json.load(open(job['edl']))['segments']]
    # [export] fastexport's speed book first: what this Mac measured for that engine, look kind and source format; the
    # two-sample measurement below stays the fallback for shots the book knows nothing about (and for render.py's chain)
    book_secs = book_bytes = 0.0
    from_book = []
    if sample and job['mode'] == 'clips':
        for sh in shots:
            e = _book_estimate(job, sh, clips.get(sh['clip']))
            if e is not None:
                book_secs += e['seconds'] + JOIN_S
                book_bytes += e['bytes']
                from_book.append(sh)
    shots = [sh for sh in shots if sh not in from_book]
    classes = {}
    for sh in shots:
        classes.setdefault(_speed_key(job, clips.get(sh['clip']), job['preset']), []).append(sh)
    est_secs = est_bytes = None
    measured = 'none'
    if sample:
        # a class already measured on this Mac (by an earlier export or plan of this engine) is not sampled again;
        # otherwise two samples (0.5 s and 1.5 s of the class's first shot) separate a shot's start-up from the work
        # per second of film
        speeds = load_speeds(job)
        o = os.path.join(job['_work'], 'sample' + PRESETS[job['preset']]['ext'])
        est_secs = est_bytes = 0.0
        start = 0.0
        sampled = 0
        try:
            for key, members in classes.items():
                r = speeds.get(key) or {}
                if r.get('per_s') is None or r.get('bytes_per_s') is None:
                    first = members[0]
                    took = []
                    for length in (0.5, 1.5):
                        it = dict(first, out_s=min(first['out_s'], first['in_s'] + length))
                        took.append((it['out_s'] - it['in_s'], render_shot(job, it, o, job['preset'])))
                    (l1, t1), (l2, t2) = took
                    per = max((t2 - t1) / (l2 - l1), 0.05) if l2 > l1 else t2 / l2
                    record_speed(job, key, per, max(t1 - l1 * per, 0.0), os.path.getsize(o) / l2)
                    r = load_speeds(job)[key]
                    sampled += 1
                secs = sum(m['out_s'] - m['in_s'] for m in members)
                start = r.get('start_s') or 0.0
                est_secs += r['per_s'] * secs + (start * len(members) if job['mode'] == 'clips' else 0.0)
                est_bytes += r['bytes_per_s'] * secs
            if job['mode'] == 'cut':
                est_secs += start
        finally:
            if os.path.exists(o):
                os.remove(o)
        est_secs += book_secs
        est_bytes = int(est_bytes + book_bytes)
        measured = 'sampled' if sampled else 'remembered'
        if from_book:
            measured = 'speed book' if not classes else measured + ' + speed book'
    free = shutil.disk_usage(job['dest']).free
    fits = est_bytes is None or est_bytes * 1.1 < free
    res = {'preset': job['preset'], 'words': PRESETS[job['preset']]['words'], 'count': len(outs), 'seconds_of_film': round(total, 2),
           'bytes': est_bytes, 'seconds': None if est_secs is None else round(est_secs, 1), 'free_bytes': free, 'fits': fits,
           'dest': job['dest'], 'where': job.get('where') or _where(job['dest']), 'files': [os.path.basename(o) for _, o in outs],
           'classes': len(classes), 'engine': ENGINE, 'measured': measured, 'from_book': len(from_book),
           'mbps': None if not est_bytes or not total else round(est_bytes * 8 / total / 1e6, 1)}
    what = ('%d %s' % (len(outs), 'shot' if len(outs) == 1 else 'shots')) if job['mode'] == 'clips' else 'the cut'
    res['line'] = 'Will make %s, about %s, in about %s, into %s.' % (what, _size(est_bytes), _dur(est_secs), job.get('where') or _where(job['dest']))
    # [steadyrender] shots the artist chose a crop for are made steadied: said in film words, the time above includes it
    st = steadied_shots(job)
    if cut_how is not None:
        # [cutexport] the whole cut the slower way: said, with why its estimate is longer
        res.update(path='slower', why=cut_how[1])
        res['path_line'] = cut_path_words('slower', cut_how[1], st)
        res['line'] += ' ' + res['path_line']
        if st:
            res['unsteadied'] = st
    elif st:
        res['steadied'] = st
        res['line'] += ' ' + steadied_words(st)
    if not fits:
        res['warning'] = 'Not enough room on the disk: it needs about %s and %s is free.' % (_size(est_bytes), _size(free))
    return res


def _plan_cut_fast(job, outs, total, shots, sample=True):
    """[cutexport] the plan of a cut made in one pass: its time and size from each shot's own estimate (speed book, size
    probe at the delivery size), the path in film words."""
    fx = _fx()
    o = cut_options(job, shots)
    e = fx.estimate_cut(shots, o, size_pieces=2, trial=True) if sample else None     # [polish] time from a trial at this size
    free = shutil.disk_usage(job['dest']).free
    b = e['bytes'] if e else None
    secs = e['seconds'] if e else None
    res = {'preset': job['preset'], 'words': PRESETS[job['preset']]['words'], 'count': 1, 'seconds_of_film': round(total, 2),
           'bytes': b, 'bytes_low': e and e['bytes_low'], 'bytes_high': e and e['bytes_high'], 'seconds': secs,
           'seconds_low': e and e['seconds_low'], 'seconds_high': e and e['seconds_high'], 'free_bytes': free,
           'fits': b is None or b * 1.1 < free, 'dest': job['dest'], 'where': job.get('where') or _where(job['dest']),
           'files': [os.path.basename(x) for _, x in outs], 'classes': 0, 'engine': ENGINE, 'measured': 'per shot' if e else 'none',
           'basis': e and e['basis'], 'from_book': 0, 'path': 'one pass', 'why': [], 'shots': len(shots),
           'size_px': list(o['size']) if o.get('size') else None,
           'mbps': None if not b or not total else round(b * 8 / total / 1e6, 1)}
    res['path_line'] = cut_path_words('one pass', [])
    res['line'] = 'Will make the cut, about %s, in about %s, into %s. %s' % (_size(b), _dur(secs), res['where'], res['path_line'])
    st = steadied_shots(job)
    if st:
        res['steadied'] = st
        res['line'] += ' ' + steadied_words(st)
    if not res['fits']:
        res['warning'] = 'Not enough room on the disk: it needs about %s and %s is free.' % (_size(b), _size(free))
    return res


def steadied_shots(job):
    """[steadyrender] [{name, crop, zoom}] of the job's shots that will be made steadied."""
    clips = _clips(job)
    out = []
    its = job.get('items') or [] if job.get('mode') == 'clips' else [
        dict(s, name=shot_words(s, clips.get(s['clip']))) for s in json.load(open(job['edl']))['segments']]
    for it in its:
        c = clips.get(it['clip']) or {}
        st = steady_track(job, c['source_path']) if c.get('source_path') else None
        if st:
            out.append({'name': shot_words(it, c), 'crop': st.get('cropUsed'), 'zoom': st.get('zoom')})
    return out


def steadied_words(st):
    if len(st) == 1:
        s = st[0]
        return '%s is steadied (%s crop%s).' % (s['name'][:1].upper() + s['name'][1:], ('%.1f %%' % s['crop']) if s.get('crop') is not None else 'its',
                                               ', easing out where it is calm' if s.get('zoom') == 'eased' else '')
    return '%d shots are steadied with the crops you chose.' % len(st)


def _size(b):
    if b is None:
        return 'an unknown size'
    return '%.1f GB' % (b / 1e9) if b >= 1e9 else '%d MB' % max(1, round(b / 1e6))


def _dur(s):
    if s is None:
        return 'an unknown time'
    return '%d min' % round(s / 60) if s >= 90 else '%d s' % max(1, round(s))


def _where(d):
    m = _userhome('~/Movies')
    parts = ['Movies'] + os.path.relpath(d, m).split(os.sep) if d.startswith(m + os.sep) else d.rstrip(os.sep).split(os.sep)[-2:]
    return ' > '.join(parts)


FAIL_WORDS = {
    'disk': 'The disk is full, so %s could not be made. Free some room, then press Resume; the finished shots are kept.',
    'source': 'The camera file of %s is not where it was. Put the footage back, then press Resume.',
    'sound': 'The sound of %s could not be joined to the picture. Press Resume to try again; if it happens again, tell me here.',
    'picture': 'The picture of %s could not be made. Press Resume to try again; if it happens again, tell me here.',
}


PLAN_WORDS = {
    'disk': 'The disk is full, so the export could not be tried and nothing was started. Free some room, then choose again.',
    'source': 'A camera file of these shots is not where it was, so nothing was started. Put the footage back, then choose again.',
    'picture': 'A short trial of the picture failed, so nothing was started. Choose again; if it happens again, tell me here.',
    'sound': 'A short trial of the sound failed, so nothing was started. Choose again; if it happens again, tell me here.',
}


def plan_failure_words(e):
    """The one film sentence for a plan that failed (no file path, no ffmpeg text: those stay in the details)."""
    kind = getattr(e, 'kind', None) or _kind_of(str(e), 'picture')
    return PLAN_WORDS.get(kind, PLAN_WORDS['picture'])


def _control(job):
    """The artist's changes while it runs (export.change): {"job", "only": [clip], "first": [clip], "stop_after": true}."""
    try:
        c = json.load(open(os.path.join(job['_work'], 'control.json')))
        return c if c.get('job') == job.get('id') else {}
    except (OSError, ValueError):
        return {}


def _clear_stop_after(job, key='stop_after'):
    c = _control(job)
    if c.pop(key, None):
        p = os.path.join(job['_work'], 'control.json')
        json.dump(c, open(p + '.tmp', 'w'))
        os.replace(p + '.tmp', p)


def _order(outs, done, ctl):
    """The shots still to make, in the order asked: "first" ones first, only the "only" ones (finished ones stay)."""
    pending = [(i, it, o) for i, (it, o) in enumerate(outs) if os.path.basename(o) not in done]
    only, first = ctl.get('only'), ctl.get('first') or []
    left_out = []
    if only:
        left_out = [p for p in pending if p[1] is not None and p[1]['clip'] not in only]
        pending = [p for p in pending if p[1] is None or p[1]['clip'] in only]
    pending.sort(key=lambda p: (0 if p[1] is not None and p[1]['clip'] in first else 1, p[0]))
    return pending, left_out


def _watch_parent(stop, kill):
    """The app that started it is gone (quit, crash, a forced kill): stop cleanly, never run on unseen."""
    import threading
    parent = os.getppid()

    def loop():
        while not stop['now']:
            if os.getppid() != parent:
                stop['now'] = stop['orphan'] = True
                kill()
                return
            time.sleep(0.5)
    threading.Thread(target=loop, daemon=True).start()


def run(job_path):
    job = _prepare(job_path)
    sp = os.path.join(job['_work'], 'state.json')
    st = json.load(open(sp)) if os.path.exists(sp) else {}
    if st and st.get('job') != job.get('id'):
        st = {}                                   # another export's state in this place: start afresh
    st['job'] = job.get('id')
    st['dest'] = job['dest']
    st['pid'] = os.getpid()
    st['engine'] = ENGINE                         # 'fast' or 'ffmpeg'; per shot, done[name]['engine'] says which made it
    st.pop('details', None)
    done = st.get('done', {})
    outs = _outputs(job)
    stop = {'now': False, 'orphan': False}
    _clear_stop_after(job, 'closing')            # the app's "closing" note belongs to the run it stopped

    def on_term(*_):
        stop['now'] = True
        _kill_child()
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    signal.signal(signal.SIGHUP, on_term)
    if os.environ.get('KDL_EXPORT_WATCH_PARENT', '1') != '0':
        _watch_parent(stop, _kill_child)

    def save(state, **kw):
        st.update(kw, state=state, done=done, total=kw.get('total', st.get('total', len(outs))), updated=time.time())
        tmp = sp + '.tmp'
        json.dump(st, open(tmp, 'w'), indent=1)
        os.replace(tmp, sp)
        try:   # the app reads these lines; when it has gone (quit, killed) the state file is what counts, never a failure
            print(json.dumps({k: st.get(k) for k in ('state', 'n', 'total', 'seconds_left', 'line', 'fraction', 'engine_now', 'current')}), flush=True)
        except (BrokenPipeError, OSError):
            pass

    # [integration] the files this export makes, in order: the app's long task has a part for each (README 22.1)
    st['parts'] = [os.path.basename(o[1]) for o in outs]
    work_s = st.get('work_s', 0.0)
    film_s = st.get('film_s', 0.0)
    clips = _clips(job) if job['mode'] == 'clips' else {}
    speeds = load_speeds(job)
    seg_len = (lambda it: (it['out_s'] - it['in_s']) if it else _seconds(job))
    stopped_as_asked = False
    while True:
        ctl = _control(job)
        pending, left_out = _order(outs, done, ctl)
        if not pending or stop['now']:
            break
        if ctl.get('stop_after') and st.get('made_this_run'):
            stopped_as_asked = True
            _clear_stop_after(job)
            break
        _, it, out = pending[0]
        key = os.path.basename(out)
        total = len(done) + len(pending)
        n = len(done) + 1
        left_film = sum(seg_len(p[1]) for p in pending)
        if film_s:
            left = left_film * work_s / film_s
        else:                                     # nothing made yet in this export: the speed measured before
            r = speeds.get(_speed_key(job, clips.get(it['clip']) if it else None, job['preset'])) or {}
            left = left_film * r['per_s'] + (r.get('start_s') or 0) * len(pending) if r.get('per_s') else None
        save('running', n=n, total=total, current=key, work_s=work_s, film_s=film_s,
             seconds_left=None if left is None else round(left, 1), fraction=0.0,
             left_out=[os.path.basename(p[2]) for p in left_out],
             line='Shot %d of %d' % (n, total))
        cancel = (lambda: stop['now'])
        # the picture step's progress, a few times a second, into the state file and the app's card: this shot's own
        # seconds left (fastexport measures them as it goes) plus the shots after it at the speed known so far
        after = left - (seg_len(it) * (left / left_film if left_film else 0)) if left is not None else None
        last_save = [0.0]

        def on_progress(f, secs_left, engine, n=n, total=total, key=key, after=after):
            now = time.time()
            if now - last_save[0] < 0.4 and f < 1.0:
                return
            last_save[0] = now
            sl = None if secs_left is None or after is None else round(max(secs_left, 0) + max(after, 0), 1)
            save('running', n=n, total=total, current=key, fraction=round(f, 3), engine_now=engine,
                 seconds_left=sl if sl is not None else st.get('seconds_left'), line='Shot %d of %d' % (n, total))
        try:
            if job['mode'] == 'cut':
                LAST.clear()
                how = cut_path(job)
                st['path'] = how[0]
                secs = _render_cut_fast(job, out, cancel, on_progress) if how[0] == 'one pass' else _render_cut(job, out, cancel)
                fps = _cut_fps(job)
                frames = sum(_frames(s['in_s'], s['out_s'], fps) for s in json.load(open(job['edl']))['segments'])
                v = verify_cut(out, frames, fps)
                seg = _seconds(job)
            else:
                secs = render_shot(job, it, out, job['preset'], cancel, on_progress)
                sq = float((job.get('squeeze') or {}).get(it['clip'], 1.0))
                v = verify(out, clips[it['clip']]['source_path'], it['in_s'], it['out_s'], untouched=PRESETS[job['preset']]['audio'] == 'pcm',
                           squeeze=sq, half=PRESETS[job['preset']]['half'], sound=chosen_sound(job, it),
                           size=LAST.get('size'), play_fps=slow_rate(job, it, clips[it['clip']]['source_path']),
                           no_sound=bool(job.get('no_sound')))
                seg = it['out_s'] - it['in_s']
        except (RuntimeError, OSError) as e:
            if stop['now']:
                break
            kind = getattr(e, 'kind', None) or ('disk' if 'No space' in str(e) else 'picture')
            name = '“%s”' % os.path.splitext(key)[0]
            save('failed', line=FAIL_WORDS.get(kind, FAIL_WORDS['picture']) % name, reason=kind,
                 details=getattr(e, 'details', None) or str(e)[-1200:])
            return 1
        if stop['now']:
            break
        work_s, film_s = work_s + secs, film_s + seg
        made_by = LAST.get('engine') or ('render' if job['mode'] == 'cut' else ENGINE)
        done[key] = {'check': v['line'], 'ok': v['ok'], 'seconds': round(secs, 1), 'path': out, 'engine': made_by,
                     'sound': v.get('sound') or ('the camera\'s sound' if job['mode'] == 'clips' else 'the cut\'s sound')}
        res = LAST.get('result') or {}
        if res.get('segments_reused'):
            # [deliver] part of the picture was made in the background while the artist worked (pre-render)
            done[key]['prerendered'] = {'segments': res['segments_reused'], 'of': res.get('segments_total') or res['segments_reused']}
        if job.get('deliver'):
            done[key]['deliverable'] = job['deliver']
            st['deliverable'] = job['deliver']
        st['engines'] = sorted(set(st.get('engines') or []) | {made_by})
        if v['ok']:
            fast_learn({'speed_book': speed_book(job)})   # fastexport's book learns only from a checked file
        st.update(work_s=work_s, film_s=film_s, made_this_run=True)
        if job['mode'] == 'clips' and seg >= 1.0:
            kk = _speed_key(job, clips.get(it['clip']), job['preset'])
            r = speeds.get(kk) or {}
            start = r.get('start_s') or 0.0
            record_speed(job, kk, max((secs - start) / seg, 0.05), None, os.path.getsize(out) / seg)
    st.pop('made_this_run', None)
    if stop['now'] or stopped_as_asked:
        total = len(done) + len(_order(outs, done, _control(job))[0])
        why = ' when the app closed' if stop.get('orphan') or _control(job).get('closing') else ' as asked' if stopped_as_asked else ''
        save('stopped', total=total, seconds_left=None,
             line='Stopped%s after %d of %d. The finished ones are kept; Resume goes on.' % (why, len(done), total))
        return 0
    bad = [k for k, d in done.items() if not d['ok']]
    first_ok = next((d['check'] for d in done.values() if d['ok']), '')
    pending, left_out = _order(outs, done, _control(job))
    total = len(done)
    if job['mode'] == 'cut':
        line = ('Made and checked: ' + first_ok.replace('Checked: ', '')) if not bad else done[bad[0]]['check']
    else:
        line = ('All %d made and checked.' % total) if not bad else '%d of %d have a problem: %s' % (len(bad), total, done[bad[0]]['check'])
        pre = [d['prerendered'] for d in done.values() if d.get('prerendered')]
        if pre and not bad:
            line = line[:-1] + '; %d of them partly made in the background before you asked.' % len(pre)
        if left_out:
            line = line[:-1] + '; %d left out as asked.' % len(left_out)
    save('done', n=total, total=total, seconds_left=0, line=line, left_out=[os.path.basename(p[2]) for p in left_out])
    return 0 if not bad else 3


def _render_cut(job, out, cancel=None):
    t0 = time.time()
    work = tempfile.mkdtemp(prefix='cut_', dir=job['_work'])
    try:
        args = [a for a in _render_args(job, job['preset']) if a not in ('--no-qc',)]
        i = args.index('--loudness')
        del args[i:i + 2]                       # the cut keeps render.py's programme loudness
        rc, _, err = _run([PY, os.path.join(HERE, 'render.py'), job['edl'], '--out', work, '--no-qc', '--fps', _fps_arg(_cut_fps(job))] + args,
                          cancel)
        pic = [f for f in os.listdir(work) if f.startswith('cut') and f.endswith(('.mp4', '.mov')) and '.partial' not in f]
        if rc != 0 or not pic:
            raise ExportError(_kind_of(err, 'picture'), err or 'render.py ended with %s' % rc)
        shutil.move(os.path.join(work, pic[0]), out)
        return time.time() - t0
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    cmd = sys.argv[1]
    if cmd == 'plan':
        try:
            res = plan(sys.argv[2], sample='--no-sample' not in sys.argv)
        except Exception as e:  # noqa: BLE001  (told in a film sentence; the raw cause goes to the details and stderr)
            import traceback
            traceback.print_exc()
            details = getattr(e, 'details', None) or str(e)
            print(json.dumps({'failed': True, 'reason': getattr(e, 'kind', None) or _kind_of(details, 'picture'),
                              'line': plan_failure_words(e), 'details': details[-1200:]}))
            sys.exit(1)
        print(json.dumps(res))
    elif cmd == 'run':
        sys.exit(run(sys.argv[2]))
    elif cmd == 'verify':
        sq = next((float(x.split('=', 1)[1]) for x in sys.argv if x.startswith('--squeeze=')), 1.0)
        print(json.dumps(verify(sys.argv[2], sys.argv[3], float(sys.argv[4]), float(sys.argv[5]), '--untouched' in sys.argv, sq, '--half' in sys.argv)))
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main()
