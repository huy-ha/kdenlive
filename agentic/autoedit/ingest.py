#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Ingest: what runs the moment footage is dropped into the chat.

  ingest.py PATHS... --library DIR [--jobs N] [--ffmpeg PATH] [--ffprobe PATH] [--squeeze 1.6] [--no-vision] [--no-grade]

Exit status: 0 done, 1 failed (a 'failed' event says why), 3 the library is busy (another ingest holds DIR/.lock),
4 cancelled (SIGTERM / SIGINT: children are killed, finished work is kept, status 'cancelled').

PATHS are files or folders (searched recursively for video files). Progress is written to stdout as JSON lines, one
event per finished unit of work; DIR/library.json is the single description of the library for the interface and
DIR/setup.json the set-up plan. Every stage is incremental: a file whose size and modification time are unchanged is
not analysed again. See INGEST.md for the events, the library format and the measured speed.

Stages (ordered so that something useful appears within seconds):
  a probe      container / stream facts, Sony XML + rtmd camera metadata         (per clip, fast)
  b thumbnail  one display-transformed frame per clip (keyframe seek)              (per clip, fast)
  c groups     shoots and scenes from capture times                                (once all clips are probed)
  d anamorphic per clip, with confidence and reason                                (from stage a)
  b decode     ONE decode per clip (keyframes only when GOPs are short): log frames, skim strip, motion samples
  e audio      EBU R128 loudness, true peak, speech / ambience estimate, suggested gain
  f quality    short clips, exposure, softness, shaky start / end
  h grade      per-clip measurement (in the pool) and the per-shoot solve, one LUT per clip
  g tags       factual tags (+ has-animals from on-device Apple Vision when the helper exists; never a faces tag: rule 2)
  i plan       documents per frame format, bins, string-out sequences, LUTs, gains -> setup.json
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ingest import SCHEMA_VERSION, analyze, colour, group, media, plan, probe, proc, vision  # noqa: E402

VIDEO_EXT = ('.mp4', '.mov', '.mxf', '.m4v', '.mts', '.avi', '.mkv')
STAGES = ['probe', 'thumbnail', 'groups', 'decode', 'audio', 'quality', 'vision', 'grade', 'tags', 'plan']



def _twice(fn, pause=0.5):
    """A shot that cannot be read is tried once more by itself (a card still settling, a file still being copied)."""
    try:
        return fn()
    except proc.Cancelled:
        raise
    except Exception:            # noqa: BLE001
        time.sleep(pause)
        return fn()

class Fatal(Exception):
    """The run cannot start or continue: reported as a 'failed' event, exit status 1."""


class Busy(Exception):
    """Another ingest holds the library: exit status 3."""


_out_lock = threading.Lock()
_seq = [0]
_t0 = time.monotonic()


def emit(event, **kw):
    with _out_lock:
        _seq[0] += 1
        d = {'event': event, 't': round(time.monotonic() - _t0, 3), 'seq': _seq[0]}
        d.update(kw)
        try:
            sys.stdout.write(json.dumps(d, separators=(',', ':'), default=str) + '\n')
            sys.stdout.flush()
        except (BrokenPipeError, ValueError):
            pass                                    # the reader went away: keep working, the library is still saved


def find_tool(name, given):
    """An explicitly given path (option, then KDL_<NAME>) must work: the application wants its own ffmpeg, never a
    silent substitute. The fall-backs are only used when nothing was given."""
    env = 'KDL_' + name.upper()
    for label, p in (('--' + name, given), (env, os.environ.get(env))):
        if p:
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
            raise Fatal('%s %s: not an executable file' % (label, p))
    for p in ('/opt/homebrew/bin/' + name, '/usr/local/bin/' + name, shutil.which(name)):
        if p and os.access(p, os.X_OK):
            return p
    raise Fatal('cannot find %s: pass --%s or set %s' % (name, name, env))


def safe_id(stem):
    """Clip ids name cache files and appear in ffmpeg output patterns: plain characters only."""
    s = re.sub(r'[^A-Za-z0-9_.-]+', '_', stem).strip('._') or 'clip'
    return s[:80]


def collect(paths):
    """-> (video files, warnings). Missing paths and paths without any video file are warnings, not silence."""
    out, warn = [], []
    for p0 in paths:
        p = os.path.abspath(os.path.expanduser(p0))
        n0 = len(out)
        if os.path.isdir(p):
            for d, dirs, files in os.walk(p):
                dirs[:] = sorted(x for x in dirs if not x.startswith('.'))
                out += [os.path.join(d, f) for f in sorted(files) if f.lower().endswith(VIDEO_EXT) and not f.startswith('.')]
            if len(out) == n0:
                warn.append({'path': p, 'reason': 'no video files in this folder'})
        elif os.path.isfile(p):
            if p.lower().endswith(VIDEO_EXT):
                out.append(p)
            else:
                warn.append({'path': p, 'reason': 'not a supported video file (%s)' % ' '.join(VIDEO_EXT)})
        else:
            warn.append({'path': p, 'reason': 'does not exist'})
    seen, res = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            res.append(p)
    return res, warn


class Ingest:
    def __init__(self, a):
        self.a = a
        self.root = os.path.abspath(a.library)
        self.ffmpeg = find_tool('ffmpeg', a.ffmpeg)
        self.ffprobe = find_tool('ffprobe', a.ffprobe)
        try:
            os.makedirs(self.root, exist_ok=True)
        except OSError as e:
            raise Fatal('cannot create the library folder: %s' % e)
        # one ingest per library: a second one would delete the frames the first is writing
        self.lockf = open(os.path.join(self.root, '.lock'), 'a+')
        try:
            fcntl.flock(self.lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Busy('another ingest is running on this library')
        self.lockf.seek(0)
        self.lockf.truncate()
        self.lockf.write('%d\n' % os.getpid())
        self.lockf.flush()
        self.t0 = _t0
        self.lock = threading.RLock()
        self.cancel_reason = None
        self.measure_slots = threading.Semaphore(max(1, min(2, a.jobs // 2)))
        self.timing = {s: {'busy_s': 0.0, 'first_t': None, 'last_t': None, 'units': 0} for s in STAGES}
        self.last_save = 0.0
        self.lib = self.load()

    # ------------------------------------------------------------------------------------------------ plumbing
    def now(self):
        return round(time.monotonic() - self.t0, 3)

    def emit(self, event, **kw):
        emit(event, **kw)

    def account(self, stage, busy):
        with self.lock:
            t = self.timing[stage]
            t['busy_s'] += busy
            t['units'] += 1
            n = self.now()
            t['first_t'] = n if t['first_t'] is None else t['first_t']
            t['last_t'] = n

    def rel(self, p):
        return os.path.relpath(p, self.root) if p else None

    def load(self):
        p = os.path.join(self.root, 'library.json')
        if os.path.exists(p):
            try:
                lib = json.load(open(p))
                if lib.get('version') == SCHEMA_VERSION:
                    return lib
            except ValueError:
                pass
        return {'schema': 'kdenlive-agentic/ingest-library', 'version': SCHEMA_VERSION,
                'library': {'name': os.path.basename(self.root.rstrip('/')) or 'Library', 'root': self.root,
                            'created': dt.datetime.now().astimezone().isoformat(timespec='seconds'), 'sources': []},
                'clips': [], 'groups': {'shoots': []}, 'collections': [], 'plan': None}

    def save(self, force=False):
        with self.lock:
            if not force and time.monotonic() - self.last_save < 1.5:
                return
            self.last_save = time.monotonic()
            self.lib['library']['updated'] = dt.datetime.now().astimezone().isoformat(timespec='seconds')
            p = os.path.join(self.root, 'library.json')
            for _ in range(5):                  # workers may add keys meanwhile: serialise again
                try:
                    data = json.dumps(self.lib, indent=1, default=str)
                    break
                except RuntimeError:
                    time.sleep(0.01)
            else:
                return
            with open(p + '.part', 'w') as f:
                f.write(data)
            os.replace(p + '.part', p)

    def guard(self, fn, c=None, stage='internal'):
        """Run a whole per-clip job: nothing a job raises may end the run (it becomes an 'error' event)."""
        def job():
            try:
                proc.check()
                return fn()
            except proc.Cancelled:
                return None
            except Exception as e:      # noqa: BLE001
                if c is not None:
                    with self.lock:
                        c.setdefault('errors', {})[stage] = '%s: %s' % (type(e).__name__, str(e)[:400])
                self.emit('error', clip=c['id'] if c else None, stage=stage, message='%s: %s' % (type(e).__name__, str(e)[:400]))
                traceback.print_exc(file=sys.stderr)
                return None
        return job

    def unit(self, stage, c, fn):
        t = time.monotonic()
        try:
            return fn()
        except proc.Cancelled:
            raise
        except Exception as e:      # noqa: BLE001 - one bad file must not stop the library
            with self.lock:
                c.setdefault('errors', {})[stage] = str(e)[:400]
            self.emit('error', clip=c['id'], stage=stage, message=str(e)[:400])
            if self.a.debug:
                traceback.print_exc(file=sys.stderr)
            return None
        finally:
            self.account(stage, time.monotonic() - t)

    # ------------------------------------------------------------------------------------------------ clips
    def register(self, paths):
        old = {c['source']['path']: c for c in self.lib['clips']}
        ids = {c['id'] for c in self.lib['clips']}
        clips, new = [], 0
        for p in paths:
            try:
                st = os.stat(p)
            except OSError as e:
                self.emit('warning', path=p, reason=str(e))
                continue
            c = old.get(p)
            if c and (c['source']['size'] != st.st_size or c['source']['mtime_ns'] != st.st_mtime_ns):
                c = {'id': c['id'], 'name': c['name'], 'source': {}, 'done': []}    # changed file: redo everything
            if not c:
                stem = safe_id(os.path.splitext(os.path.basename(p))[0])
                cid, k = stem, 2
                while cid in ids:
                    cid, k = '%s~%d' % (stem, k), k + 1
                ids.add(cid)
                c = {'id': cid, 'name': os.path.basename(p), 'source': {}, 'done': []}
            if 'probe' not in c.get('done', []):
                new += 1
            c['source'] = {'path': p, 'size': st.st_size, 'mtime_ns': st.st_mtime_ns}
            c.pop('missing', None)
            clips.append(c)
        keep = {c['source']['path'] for c in clips}
        others = [c for c in self.lib['clips'] if c['source']['path'] not in keep]
        for c in others:                    # clips of earlier runs: kept, but marked when their file is gone
            if os.path.exists(c['source']['path']):
                c.pop('missing', None)
            elif not c.get('missing'):
                c['missing'] = True
                self.emit('warning', clip=c['id'], path=c['source']['path'], reason='source file no longer exists: left out of groups and plan')
        self.lib['clips'] = sorted(others + clips, key=lambda c: c['id'])
        srcs = set(self.lib['library'].get('sources', []))
        self.lib['library']['sources'] = sorted(srcs | set(os.path.abspath(x) for x in self.a.paths))
        return clips, new

    def done(self, c, stage):
        with self.lock:
            if stage not in c['done']:
                c['done'].append(stage)

    def is_done(self, c, stage, *files):
        return stage in c.get('done', []) and all(f and os.path.exists(os.path.join(self.root, f)) for f in files)

    # stage a + b(thumbnail) + d
    def job_probe_thumb(self, c):  # noqa: C901
        if not self.is_done(c, 'probe'):
            f = self.unit('probe', c, lambda: _twice(lambda: probe.facts(self.ffprobe, self.ffmpeg, c['source']['path'])))
            if f is None:
                with self.lock:
                    c['damaged'] = True      # tried twice: a damaged shot (set aside; never counted as footage)
            if f is None:
                return
            with self.lock:
                c['facts'] = f
                c.setdefault('analysis', {})['anamorphic'] = analyze.anamorphic(f, self.a.squeeze, not self.a.manual_lens_spherical)
                c.pop('errors', None)
                c.pop('damaged', None)
            self.done(c, 'probe')
        f = c['facts']
        am = c['analysis']['anamorphic']
        cam = f.get('camera', {})
        self.emit('probe', clip=c['id'], name=c['name'], duration_s=f['duration_s'], width=f['video']['width'], height=f['video']['height'],
                  fps=f['video']['fps'], camera=cam.get('model'), log=f['log']['gamma'], iso=cam.get('settings', {}).get('iso'),
                  capture_local=f.get('capture_local'), anamorphic={k: am[k] for k in ('is_anamorphic', 'confidence', 'squeeze', 'reason')})
        sq = am['squeeze'] if am.get('is_anamorphic') and am.get('needs_desqueeze') else 1.0
        c['display'] = {'aspect': round(media.display_size(f['video']['width'], f['video']['height'], f['video']['sar'], sq, 480)[2], 4),
                        'squeeze_applied': sq}
        # the thumbnail follows its own probe at once (own pool): first pictures within a second or two of the drop,
        # without delaying the remaining probes (and so the grouping)
        self.thumb_futs.append(self.tex.submit(self.guard(lambda: self.job_thumb(c), c, 'thumbnail')))

    def job_thumb(self, c):
        if 'facts' not in c:
            return
        f = c['facts']
        sq = c['display']['squeeze_applied']
        tw, th, aspect = media.display_size(f['video']['width'], f['video']['height'], f['video']['sar'], sq, 480)
        c['display'] = {'aspect': round(aspect, 4), 'squeeze_applied': sq}
        thumb = os.path.join('thumbs', c['id'] + '.jpg')
        if not self.is_done(c, 'thumbnail', thumb):
            lut = self.display_lut(f)
            r = self.unit('thumbnail', c, lambda: media.thumbnail(self.ffmpeg, c['source']['path'], self.root, thumb,
                                                                   f['duration_s'], tw, th, lut))
            if r is None:
                return
            c['thumbnail'] = {'path': thumb, 'w': r['w'], 'h': r['h'], 'at_s': r['t'], 'look': 'display transform' if lut else 'as recorded'}
            self.done(c, 'thumbnail')
        self.emit('thumbnail', clip=c['id'], **c['thumbnail'])
        self.save()

    def display_lut(self, f):
        lg = f.get('log', {})
        return colour.display_lut(os.path.join(self.root, 'luts', 'display_%s_%s.cube' % (lg.get('gamma'), lg.get('gamut'))),
                                  lg.get('gamma'), lg.get('gamut'))

    # stage b (decode) + f (image, motion) + h (measure)
    def job_decode(self, c):
        if 'facts' not in c:
            return
        f = c['facts']
        strip = os.path.join('strips', c['id'] + '.jpg')
        if not self.is_done(c, 'decode', strip):
            sq = c['display']['squeeze_applied']
            sw, sh, _ = media.display_size(f['video']['width'], f['video']['height'], f['video']['sar'], sq, media.STRIP_W)
            lut = self.display_lut(f)
            r = self.unit('decode', c, lambda: media.decode_pass(self.ffmpeg, self.ffprobe, c['source']['path'], f['duration_s'], self.root,
                                                                  os.path.join('frames_log', c['id']), strip,
                                                                  f['video']['width'], f['video']['height'], sw, sh, lut, hw=not self.a.no_hw))
            if r is None:
                return
            fr, st, motion = r
            try:
                st['path'] = strip
                st['look'] = 'display transform' if lut else 'as recorded'

                def quality():
                    mo = analyze.motion_analysis(motion['main'], motion['fps'], motion.get('head'), motion.get('tail'))
                    im = analyze.image_measures(os.path.join(self.root, fr['dir']), f['log'])
                    return mo, im
                q = self.unit('quality', c, quality)
            finally:
                media.release_motion(motion)
            with self.lock:
                c['frames'], c['strip'] = fr, st
                if q:
                    c['analysis']['motion'], c['analysis']['image'] = q
            self.done(c, 'decode')
            if q:
                self.done(c, 'quality')
        self.emit('strip', clip=c['id'], **{k: c['strip'][k] for k in ('path', 'count', 'cols', 'rows', 'frame_w', 'frame_h', 'times')})
        self.emit('frames', clip=c['id'], dir=c['frames']['dir'], count=c['frames']['count'], step_s=c['frames']['step_s'])
        im, mo = c['analysis'].get('image', {}), c['analysis'].get('motion', {})
        self.emit('measure', clip=c['id'], exposure_p50_stops=im.get('stops_p50'), sharpness=im.get('sharpness'),
                  shaky_start_s=mo.get('shaky_start_s'), shaky_end_s=mo.get('shaky_end_s'))
        if not self.a.no_grade and c['facts']['log'].get('gamma') == 'S-Log3':
            p = os.path.join(self.root, 'grade', 'stats', c['id'] + '.json')
            if not (self.is_done(c, 'grade-measure') and os.path.exists(p)):
                def measure():
                    with self.measure_slots:        # grade.measure_clip peaks at ~620 MB per clip (float64): bound it
                        st = colour.measure(c, self.root)
                    if st:
                        os.makedirs(os.path.dirname(p), exist_ok=True)
                        with open(p + '.part', 'w') as fh:
                            json.dump(st, fh)
                        os.replace(p + '.part', p)
                    return st
                if self.unit('grade', c, measure):
                    self.done(c, 'grade-measure')

    # stage e + rtmd series
    def job_audio(self, c):
        if 'facts' not in c:
            return
        if not self.is_done(c, 'audio'):
            if c['facts'].get('audio'):
                loud = self.unit('audio', c, lambda: media.loudness(self.ffmpeg, c['source']['path'], c['facts']['duration_s']))
                if loud is None:
                    return
            else:
                loud = None
            c['analysis']['audio'] = analyze.audio_policy(loud, self.a.target_lufs)
            self.done(c, 'audio')
        a = c['analysis']['audio']
        self.emit('audio', clip=c['id'], **{k: a.get(k) for k in ('integrated_lufs', 'true_peak_dbtp', 'range_lu', 'class', 'suggested_gain_db')})
        cam = c['facts'].get('camera', {})
        if cam.get('rtmd_stream') is not None and not self.is_done(c, 'rtmd'):
            def rt():
                n, series = probe.rtmd_series(self.ffmpeg, c['source']['path'], cam['rtmd_stream'], c['facts']['duration_s'])
                p = os.path.join(self.root, 'rtmd', c['id'] + '.json')
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p + '.part', 'w') as fh:
                    json.dump({'clip': c['id'], 'packets': n, 'series': series,
                               'note': 'each entry is [frame_index, value]; a value holds until the next entry'}, fh)
                os.replace(p + '.part', p)
                return {'path': self.rel(p), 'packets': n,
                        'changed': sorted(k for k, s in series.items() if len([v for _, v in s if v is not None]) > 1 and k != 'focus_raw')}
            r = self.unit('probe', c, rt)
            if r:
                c['analysis']['rtmd'] = r
                self.done(c, 'rtmd')
        # [exposuretrack] where the camera's exposure moved, every frame is measured once (96x54): the hold is built
        # from the record AND the picture (a hold from the record alone puts a jump at every 1/3-stop rounding flip)
        rr = (c['analysis'].get('rtmd') or {})
        if rr.get('path') and not self.a.no_grade and not self.is_done(c, 'perframe'):
            def pf():
                return colour.perframe(c, self.root, self.ffmpeg, hw=not self.a.no_hw)
            r2 = self.unit('grade', c, pf)       # timed with the grade stage (it feeds the exposure hold)
            if r2 is not None:
                c['analysis']['perframe'] = r2
                self.done(c, 'perframe')

    # ------------------------------------------------------------------------------------------------ library-level
    def live(self):
        return [c for c in self.lib['clips'] if 'facts' in c and not c.get('missing')]

    def regroup(self):
        clips = self.live()
        shoots, assign = group.group(clips)
        byid = {c['id']: c for c in clips}
        self.lib['clocks'] = group.clock_verdicts(clips, self.lib.get('clocks'))
        self.doubt = group.doubtful_clocks(clips, self.lib['clocks'])
        before = {cid: s.get('title') for s in (self.lib.get('groups') or {}).get('shoots', []) for cid in s['clips']}
        # a title the artist or the assistant gave a shoot (library.title_shoot writes it into the summary and keeps the
        # first name as dateTitle) survives more footage arriving: matched by clip membership, like the notice below.
        # Without this the second arrival rebuilt the summary from the date-and-light names and the cards said
        # "Your footage" again (footage review 2)
        old_members = {s['id']: s['clips'] for s in (self.lib.get('groups') or {}).get('shoots', [])}
        given = {}
        for ss in (self.lib.get('summary') or {}).get('shoots', []):
            if ss.get('dateTitle') and ss.get('title'):
                for cid in old_members.get(ss['id'], []):
                    given[cid] = (ss['title'], ss['dateTitle'])
                    before[cid] = ss['title']
        for c in self.lib['clips']:
            if c['id'] not in assign:
                c.pop('shoot', None)
                c.pop('scene', None)
        for s in shoots:
            s['title'], s['facts'] = group.describe([byid[i] for i in s['clips']], self.doubt)
            named = [given[c] for c in s['clips'] if c in given]
            if named:
                s['title'], s['dateTitle'] = max(set(named), key=named.count)
            for sc in s['scenes']:
                _, fx = group.describe([byid[i] for i in sc['clips']], self.doubt)
                sc['title'] = ' · '.join(x for x in [fx['local_start'], ', '.join(fx['parts'])] if x) or sc['id'].split('/')[-1]
        for cid, (sid, scid) in assign.items():
            byid[cid]['shoot'], byid[cid]['scene'] = sid, scid
        self.lib['groups'] = {'shoots': shoots, 'method': shoots[0]['method'] if shoots else None}
        changed = []        # matched by clip membership (shoot ids are renumbered when earlier shoots arrive)
        for s in shoots:
            olds = [before[c] for c in s['clips'] if before.get(c)]
            old = max(set(olds), key=olds.count) if olds else None
            if old and old != s['title']:
                changed.append({'id': s['id'], 'old': old, 'new': s['title']})
        if changed:     # a title the user may have seen changed: say so explicitly
            self.emit('titles-changed', shoots=changed)
        return shoots

    def finish_tags(self):
        clips = self.live()
        sharp = {}
        for c in clips:
            s = (c.get('analysis', {}).get('image') or {}).get('sharpness')
            if s:
                sharp.setdefault(c.get('shoot'), []).append(s)
        for c in clips:
            med = sorted(sharp.get(c.get('shoot'), [0]))[len(sharp.get(c.get('shoot'), [0])) // 2] or None
            c['flags'] = analyze.quality_flags(c, med)
            c['usable_s'] = analyze.usable_range(c)
            c['trims'] = analyze.trims(c)
            c['tags'] = {'auto': analyze.tags(c, group.device_key(c) in self.doubt), 'model': (c.get('tags') or {}).get('model', [])}
        cols = {}
        for c in clips:
            for t in c['tags']['auto']:
                if t == 'has-faces':      # rule 2: never a collection of people (a library made before this change)
                    continue
                cols.setdefault(t, []).append(c['id'])
        order = ['needs-attention', 'anamorphic', 'has-animals', 'exterior', 'interior-or-night', 'low-light']
        titles = {'needs-attention': 'Needs attention', 'anamorphic': 'Anamorphic', 'has-faces': 'Has faces', 'has-animals': 'Has animals',
                  'exterior': 'Exterior', 'interior-or-night': 'Interior or night', 'low-light': 'Low light', 'spherical': 'Spherical lens'}
        def title(t):
            if t in titles:
                return titles[t]
            k, _, v = t.partition(':')
            return ('%s: %s' % (k.capitalize(), v)) if v else t.replace('-', ' ').capitalize()
        keys = [t for t in order if t in cols] + sorted(t for t in cols if t not in order)
        self.lib['collections'] = [{'id': 'tag:' + t, 'title': title(t), 'kind': 'tag', 'tag': t, 'source': 'ingest',
                                    'clips': cols[t]} for t in keys]
        self.emit('tags', collections=[{'id': x['id'], 'title': x['title'], 'count': len(x['clips'])} for x in self.lib['collections']])

    def run_vision(self, clips):
        if self.a.no_vision or not vision.helper():
            self.lib['tools']['vision'] = None if self.a.no_vision else 'helper not built'
            return
        todo = [c for c in clips if c.get('frames') and not self.is_done(c, 'vision')]
        self.lib['tools']['vision'] = vision.helper()
        if not todo:
            return
        t = time.monotonic()
        try:
            res = vision.scan(todo, self.root, os.path.join(self.root, 'vision', 'scan.jsonl.part'), jobs=self.a.jobs)
            os.makedirs(os.path.join(self.root, 'vision'), exist_ok=True)
        except Exception as e:      # noqa: BLE001
            self.emit('error', stage='vision', message=str(e)[:300])
            return
        finally:
            self.account('vision', time.monotonic() - t)
        for c in todo:
            if res and c['id'] in res:
                c['analysis']['vision'] = res[c['id']]
                self.done(c, 'vision')
        self.emit('vision', clips=len(todo),
                  animals=sum(1 for c in todo if (c['analysis'].get('vision') or {}).get('animals_frac', 0) >= 0.15))

    def run_grade(self, shoots):
        if self.a.no_grade:
            return
        t = time.monotonic()
        stats = {}
        for c in self.lib['clips']:
            p = os.path.join(self.root, 'grade', 'stats', c['id'] + '.json')
            if os.path.exists(p) and 'grade-measure' in c.get('done', []):
                stats[c['id']] = json.load(open(p))
                # [exposuretrack] the hold as it is NOW (the per-frame measurement may have finished after this take's
                # statistics were taken: the picture-based track, or none, never the record alone)
                colour.refresh_hold(stats[c['id']], c, self.root)
        colour.write_cache_index(self.live(), self.root)
        # skip the library-level solve when nothing it depends on changed (stats files, shoot membership, solver)
        key = hashlib.sha1(json.dumps([sorted((k, os.path.getmtime(os.path.join(self.root, 'grade', 'stats', k + '.json')))
                                              for k in stats), [s['clips'] for s in shoots],
                                       sorted((k, bool(v.get('exposure_hold'))) for k, v in stats.items()),
                                       self.lib['tools']['colour'].get('solver')], sort_keys=True, default=str).encode()).hexdigest()
        have = [c for c in self.lib['clips'] if c['id'] in stats]
        if (self.lib.get('grade_key') == key and all(c.get('grade') for c in have)
                and all(os.path.exists(os.path.join(self.root, c['grade']['lut'])) for c in have)):
            self.account('grade', time.monotonic() - t)
            for c in have:
                p = c['grade']['params']
                self.emit('grade', clip=c['id'], lut=c['grade']['lut'], exposure=p.get('exposure'), neutral=p.get('neutral'),
                          notes=p.get('notes', []), cached=True)
            return
        try:
            grades, report = colour.solve_and_bake(stats, [s['clips'] for s in shoots], os.path.join(self.root, 'grade'))
        except Exception as e:      # noqa: BLE001
            self.emit('error', stage='grade', message=str(e)[:300])
            grades, report = {}, [str(e)]
        self.account('grade', time.monotonic() - t)
        for c in self.lib['clips']:
            g = grades.get(c['id'])
            if g:
                p = g['params']
                c['grade'] = {'kind': 'technical-base', 'solver': self.lib['tools']['colour'].get('solver'), 'lut': self.rel(g['lut']),
                              'params': p}
                if g.get('offers'):
                    c['grade']['offers'] = g['offers']     # night intent: "lift it" is the artist's choice, never applied
                self.emit('grade', clip=c['id'], lut=c['grade']['lut'], exposure=p.get('exposure'), neutral=p.get('neutral'),
                          notes=p.get('notes', []))
        # the steady white balance (wbsteady.py): inside the same technical base, after its solve
        if grades:
            t = time.monotonic()
            tracks, wrep = colour.steady(self.lib, self.root)
            for c in self.lib['clips']:
                if c['id'] in tracks and c.get('grade'):
                    c['grade']['params']['wb_track'] = tracks[c['id']]
                    self.emit('steady', clip=c['id'], keyframes=len(tracks[c['id']]['t']), match=tracks[c['id']]['match'])
            report = list(report) + ['steady white balance:'] + ['  ' + x for x in wrep]
            self.account('grade', time.monotonic() - t)
        self.lib['grade_report'] = report
        self.lib['grade_key'] = key if grades else None

    def summary(self, shoots):
        clips = self.live()
        cams = sorted(set(c['facts'].get('camera', {}).get('model') or 'unknown' for c in clips))
        logs = sorted(set(c['facts']['log']['gamma'] for c in clips))
        anam = [{'clip': c['id'], 'confidence': c['analysis']['anamorphic']['confidence']} for c in clips
                if c['analysis']['anamorphic'].get('is_anamorphic')]
        att = [{'clip': c['id'], 'flags': [f['flag'] for f in c['flags']]} for c in clips if c.get('flags')]
        s = {'clips': len(clips), 'duration_s': round(sum(c['facts']['duration_s'] for c in clips), 1),
             'shoots': [dict({'id': x['id'], 'title': x['title'], 'clips': len(x['clips']), 'scenes': len(x['scenes'])},
                             **({'dateTitle': x['dateTitle']} if x.get('dateTitle') else {})) for x in shoots],
             'cameras': cams, 'log_formats': logs, 'anamorphic': anam, 'needs_attention': att,
             'errors': [{'clip': c['id'], 'errors': c['errors']} for c in self.lib['clips'] if c.get('errors')],
             # failed: no facts at all (not even probed): nothing else is known about these clips
             'failed': [{'clip': c['id'], 'name': c['name'], 'reason': '; '.join((c.get('errors') or {}).values()) or 'not analysed'}
                        for c in self.lib['clips'] if 'facts' not in c and not c.get('missing') and not c.get('left_out')],
             'missing': [c['id'] for c in self.lib['clips'] if c.get('missing')]}
        self.lib['summary'] = s
        return s

    # ------------------------------------------------------------------------------------------------ main
    def set_status(self, state, **kw):
        prev = self.lib.get('status') or {}
        hist = prev.get('history', [])
        st = {'state': state, 'history': hist}
        st.update(kw)
        self.lib['status'] = st

    def on_signal(self, signum, frame):
        if self.cancel_reason is None:
            self.cancel_reason = signal.Signals(signum).name
            proc.cancel()

    def cancelled(self):
        return proc.cancelled.is_set()

    def run(self):
        self.tex = None
        prev = self.lib.get('status') or {}
        hist = prev.get('history', [])
        if prev.get('state') and prev.get('state') != 'running':
            hist = (hist + [{k: v for k, v in prev.items() if k != 'history'}])[-20:]
        self.lib['status'] = {'history': hist}
        paths, warn = collect(self.a.paths)
        for w in warn:
            self.emit('warning', **w)
        clips, new = self.register(paths)
        self.lib['tools'] = {'ffmpeg': self.ffmpeg, 'ffprobe': self.ffprobe, 'colour': colour.solver_info(), 'vision': None}
        self.lib['library']['settings'] = {'squeeze': self.a.squeeze, 'manual_lens_is_anamorphic': not self.a.manual_lens_spherical,
                                           'target_lufs': self.a.target_lufs, 'jobs': self.a.jobs}
        self.set_status('running', started=dt.datetime.now().astimezone().isoformat(timespec='seconds'), pid=os.getpid())
        self.save(force=True)
        self.emit('start', library=self.root, files=len(paths), new=new, cached=len(paths) - new, jobs=self.a.jobs, warnings=len(warn))
        if not paths and not self.live():
            raise Fatal('no video files found in: ' + ', '.join(self.a.paths))
        self.thumb_futs = []
        shoots = []
        ex = cf.ThreadPoolExecutor(max_workers=self.a.jobs)
        self.tex = cf.ThreadPoolExecutor(max_workers=max(2, self.a.jobs // 2))
        try:
            # a + d, each probe followed at once by its thumbnail (b) in the thumbnail pool
            # a shot the artist chose to leave out is not looked at again
            futs = [ex.submit(self.guard(lambda c=c: self.job_probe_thumb(c), c, 'probe')) for c in clips if not c.get('left_out')]
            cf.wait(futs)
            if not self.cancelled():
                self.emit('stage', stage='probe', state='done', clips=len(clips))
                # c: groups are known as soon as every clip is probed
                t = time.monotonic()
                shoots = self.regroup()
                self.account('groups', time.monotonic() - t)
                self.emit_groups(shoots)
                self.save(force=True)
                # heavy work in shooting order so that whole shoots complete early
                order = [c for s in shoots for c in clips if c.get('shoot') == s['id']]
                futs = []
                for c in order:
                    futs.append(ex.submit(self.guard(lambda c=c: self.job_decode(c), c, 'decode')))
                    futs.append(ex.submit(self.guard(lambda c=c: self.job_audio(c), c, 'audio')))
                for fu in cf.as_completed(futs):
                    fu.result()                 # guard() never raises
                    self.save()
                cf.wait(self.thumb_futs)
                if not self.cancelled():
                    self.emit('stage', stage='decode', state='done')
        finally:
            ex.shutdown(wait=True, cancel_futures=True)
            self.tex.shutdown(wait=True, cancel_futures=True)
        if self.cancelled():
            return self.finish_cancelled()
        self.run_vision(clips)
        if self.cancelled():
            return self.finish_cancelled()
        self.run_grade(shoots)
        if self.cancelled():
            return self.finish_cancelled()
        t = time.monotonic()
        shoots = self.regroup()
        self.finish_tags()
        self.emit_groups(shoots, final=True)
        self.account('tags', time.monotonic() - t)
        self.emit('summary', **self.summary(shoots))
        t = time.monotonic()
        self.lib['plan'] = plan.build(self.lib, analyze)
        for d in self.lib['plan']['documents']:
            for k, v in d['clips'].items():
                if v.get('lut') and not os.path.isabs(v['lut']):
                    v['lut'] = os.path.join(self.root, v['lut'])
        sp = os.path.join(self.root, 'setup.json')
        with open(sp + '.part', 'w') as fh:
            json.dump(self.lib['plan'], fh, indent=1)
        os.replace(sp + '.part', sp)
        self.account('plan', time.monotonic() - t)
        self.emit('plan', path=sp, documents=[{'id': d['id'], 'file': d['file'], 'profile': d['profile']['name'],
                                               'sequences': [s['name'] for s in d['sequences']]} for d in self.lib['plan']['documents']])
        st = self.lib['status']
        self.set_status('done', started=st.get('started'), finished=dt.datetime.now().astimezone().isoformat(timespec='seconds'),
                        seconds=self.now(), files=len(clips), new=new, jobs=self.a.jobs, timing=self.timing,
                        load=[round(x, 1) for x in os.getloadavg()])
        self.save(force=True)
        self.emit('done', seconds=self.now(), library=os.path.join(self.root, 'library.json'), timing=self.timing,
                  load=os.getloadavg())
        return 0

    def emit_groups(self, shoots, final=False):
        kw = {'final': True} if final else {}
        self.emit('groups', shoots=[{'id': s['id'], 'title': s['title'], 'clips': s['clips'],
                                     'scenes': [{'id': x['id'], 'title': x['title'], 'clips': x['clips'], 'split': x['split_reason']}
                                                for x in s['scenes']]} for s in shoots], **kw)

    def finish_cancelled(self):
        st = self.lib['status']
        self.set_status('cancelled', started=st.get('started'), seconds=self.now(), reason=self.cancel_reason or 'cancelled',
                        finished=dt.datetime.now().astimezone().isoformat(timespec='seconds'), timing=self.timing)
        self.save(force=True)
        self.emit('cancelled', seconds=self.now(), reason=self.cancel_reason, library=os.path.join(self.root, 'library.json'),
                  done={s: self.timing[s]['units'] for s in STAGES if self.timing[s]['units']})
        return 4

    def fail(self, message):
        """Called after an unexpected exception: record it so that the library does not stay 'running' forever."""
        try:
            st = self.lib.get('status') or {}
            self.set_status('failed', started=st.get('started'), seconds=self.now(), message=message[:600],
                            finished=dt.datetime.now().astimezone().isoformat(timespec='seconds'))
            self.save(force=True)
        except Exception:           # noqa: BLE001
            traceback.print_exc(file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('paths', nargs='+')
    ap.add_argument('--library', required=True, help='library folder (library.json, setup.json, caches)')
    ap.add_argument('--jobs', type=int, default=max(2, min(8, (os.cpu_count() or 4) // 2)))
    ap.add_argument('--ffmpeg')
    ap.add_argument('--ffprobe')
    ap.add_argument('--squeeze', type=float, default=1.6, help='anamorphic squeeze factor of the user\'s lens (default 1.6)')
    ap.add_argument('--manual-lens-spherical', action='store_true', help='a lens without electronic contacts is NOT anamorphic')
    ap.add_argument('--target-lufs', type=float, default=-16.0)
    ap.add_argument('--no-vision', action='store_true')
    ap.add_argument('--no-grade', action='store_true')
    ap.add_argument('--no-hw', action='store_true', help='software decoding only')
    ap.add_argument('--debug', action='store_true')
    a = ap.parse_args()
    a.jobs = max(1, a.jobs)
    ing = None
    try:
        ing = Ingest(a)
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, ing.on_signal)
        return ing.run()
    except Busy as e:
        emit('failed', fatal=True, reason='busy', message=str(e))
        return 3
    except Fatal as e:
        emit('failed', fatal=True, reason='fatal', message=str(e))
        if ing:
            ing.fail(str(e))
        return 1
    except BaseException as e:      # noqa: BLE001 - the interface must always get a terminal event
        if ing and proc.cancelled.is_set():
            return ing.finish_cancelled()
        traceback.print_exc(file=sys.stderr)
        msg = '%s: %s' % (type(e).__name__, e)
        emit('failed', fatal=True, reason='internal', message=msg[:600])
        if ing:
            ing.fail(msg)
        return 1
    finally:
        proc.cancel() if (ing and ing.cancel_reason) else None
        proc.cleanup()


if __name__ == '__main__':
    sys.exit(main())
