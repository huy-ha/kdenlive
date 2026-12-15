#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""fastexport: export one graded clip as fast as this Mac allows, and say how long and how big BEFORE it starts.

The export engine behind "export from the chat" (RENDER.md "Fast export"; the export feature, plan / run / verify,
calls this module). Two engines produce the same picture:
  metal   native/gradeexport: VideoToolbox decode -> the whole picture chain on the GPU (Metal) -> VideoToolbox HEVC
          Main10. 4 to 6x realtime for 4K on an M3 Max (the hardware encoder is the limit); within 1 ten-bit code of
          the ffmpeg chain (lab notebook: mean < 0.05, p99.9 1). Only for 10-bit 4:2:2 sources at canvas size whose
          chain uses nothing but the grade LUT(s), glow, grain, the look's white limiter and the headroom knee.
  ffmpeg  render.py's own chain (render.picture_chain + looks.filtergraph), 0.2 to 0.5x realtime with a look.
The camera sound is stream-copied (identical bytes), metadata copied, colour tags BT.709 video range.

API (all paths absolute; nothing is written outside `out`'s folder and `options['work']`):
  plan = plan_clip(source, grade, look=None, look_strength=None, wb=None, options=None)
      grade   colorsci grade dict (the clip's technical grade)
      look    None, a look name / file (looks.load_look) or a look dict; look_strength overrides its strength
      wb      None, or a white-balance track: {'nodes': [overrides, ...], 'times': [s, ...], 'pos': [x, ...]}
              each node is a dict merged over `grade` (e.g. {'neutral': [a, b]}), at most 8; pos(t) is the node
              position (0 .. n-1, linear between nodes) at source time t, interpolated linearly between `times`;
              or {'nodes': [...], 'weights': [[w0..wn-1] per output frame]}. The steady white balance feature
              (wbsteady.py, another team) is expected to hand over exactly this.
      options engine 'auto' (default) | 'metal' | 'ffmpeg'; quality (VideoToolbox 1..100, default 70 = render.HEVC_Q);
              fast_encode (default True: the filmmaker compared it and accepted it, 2026-12-05; False = "best");
              ss, t (seconds; default the whole clip); glow_scale ('auto': 4 for 4K looks, see glow_scale(); 1 = exact);
              parallel (encoder sessions, 2); split_min (s, 20: longer pieces are split over the sessions);
              headroom (True); denoise 'off' (default) | 'auto' | 'a little' | 'medium' | 'strong' | a number (amount,
              0.25 .. 2; 1 = medium): on the Metal engine a motion-compensated temporal + spatial denoise of the camera's
              log picture before the grade (native/Kernels.metal k_dn_*), its strength set by the clip's own measured
              noise (noise_profile(), cached per camera file); 'auto' = medium when the clip is noisy (noise_profile
              says so, or iso >= 25600), else off. The ffmpeg chain keeps hqdn3d by iso (render.denoise_filter);
              iso; work (scratch folder, default KDL_EXPORT_WORK or ~/Library/Caches/kdenlive/agentic/fastexport); record (True: add to the speed book);
              speed_book (path, default KDL_EXPORT_SPEED or ~/Library/Application Support/kdenlive/agentic/exportspeed.json)
              steady (a wbsteady track; default the grade's own wb_track): the steady white balance in front of the
              LUT, as render.py does (ffmpeg chain: the kernels have no such stage yet); verify (True: run() checks the
              file itself; export.py passes False and checks the finished file with its own one set of checks)
      -> Plan: .engine, .reasons (why not metal), .frames, .duration_s, .estimate (estimate(), see below), .graph
  result = run(plan, out, progress=None, cancel=None)
      progress(dict) is called about 4 times a second: stage ('picture' | 'finishing' | 'checking'), frames_done,
      frames_total, fps, seconds_left, engine. cancel is a threading.Event or a callable returning True: the run
      stops within ~0.3 s, removes its partial files and raises Cancelled. Only a finished, checked file gets `out`'s
      name (it is written as .<stem>.partial<ext> first; a file that fails its checks is removed and ExportError raised;
      the speed book only learns from passed exports). out must not be the source (ExportError).
      -> {'out', 'engine', 'frames', 'duration_s', 'seconds', 'realtime', 'bytes', 'mbps', 'checks': {'pass', 'fail',
          'frames', 'tags', 'audio_identical'}, 'estimate': plan.estimate, 'reasons'}
  export_clip(source, grade, out, look=None, look_strength=None, wb=None, options=None, progress=None, cancel=None)
      plan_clip + run.
  estimate(duration_s, look=None, fmt=None, engine=None, fast_encode=True, quality=70, wb_nodes=1, book=None)
      -> {'seconds', 'seconds_low', 'seconds_high', 'bytes', 'bytes_low', 'bytes_high', 'engine', 'basis', 'samples'}
      from the speed book: measured exports on this machine with the same engine, look kind and source format
      (scaled by pixel count when only another format was measured), else the lab numbers of 2026-12-05 (seeds).
  probe(source) -> {'width', 'height', 'codec', 'pix_fmt', 'color_range', 'fps', 'frames', 'duration_s', 'audio', ...}
  native_tool() -> path of gradeexport or None.
  prerender(plan, progress=None, cancel=None, workers=2, pause=None) -> {'segments', 'rendered', 'reused', 'complete', ...}
      fill the pre-render cache (whole clips, metal engine) at background priority; stops on battery, on cancel or
      when pause() returns True; run() of the same plan then renders only the missing segments and joins (seconds).
      options: cache (True), cache_dir (KDL_PRERENDER or ~/Library/Caches/kdenlive/agentic/prerender), cache_gb (20,
      least recently used segments evicted; never leaves less than 20 GB free), segment_frames (240)
  estimate_size(plan) -> {'bytes', 'bytes_low', 'bytes_high', 'video_bytes', 'audio_bytes', 'basis', 'seconds'}
      the file size in seconds: short pieces encoded at the asked setting, scaled by the camera file's own bits;
      remembered per film (size book), corrected by the film's real exports
  options size (w, h): a smaller deliverable straight from the camera file (GPU lanczos3, same pass); bitrate (bits/s
      instead of quality); audio 'copy' (default) | 'aac' with audio_bitrate (96000) | 'none' (no sound track)
  [slowmo] options out_fps (a rate 'num/den', a Fraction or [num, den]): the output PLAYS at this rate (slow motion when
      lower than the source's): every source frame is kept, in order, none blended or dropped, and the encoder is told
      the rate it really plays at (one encode; the pre-render cache is not used). sound_file: a prepared sound (already
      the output's length, e.g. slowmo.slow_sound) muxed instead of the camera's ('copy' keeps its PCM, 'aac' encodes it).
      An exporter binary built before out_fps existed encodes at the source rate and the file is re-timed by stream copy
      (the by-hand method; its rate control then assumed the source rate): plan.retime says which ('native' | 'copy').

Command line (for people and checks):
  fastexport.py export SRC OUT --grade G.json [--look L] [--strength S] [--wb WB.json] [--engine E] [--ss T --t D]
                [--quality Q] [--best-encode] [--work DIR] [--speed-book P] [--no-record]
                [--size WxH] [--bitrate BPS] [--aac BPS] [--no-cache] [--cache-dir D] [--prerender] [--size-only]
                [--denoise D] [--iso N] [--squeeze SQ] [--canvas WxH] [--steady T.json] [--stab S] [--no-headroom]
                [--no-hold] [--split-min S] [--cache-gb G] [--no-verify]
  fastexport.py estimate --duration S [--src SRC | --format "3840x2160 hevc yuv422p10le"] [--look L] [--engine E]
"""
import copy
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from fractions import Fraction

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import colorsci as cs  # noqa: E402
import render as R  # noqa: E402
import noiseprofile  # noqa: E402  [denoise]
from filterpath import fpath  # noqa: E402  (no artist-named folder inside a filter string)


def _userhome(p):
    """[testhome] ~ under a test instance's own home (CFFIXED_USER_HOME, agentic/run-dev.sh), else the user's: a test
    never writes the real stores (only Apple's frameworks honour CFFIXED_USER_HOME by themselves)"""
    h = os.environ.get('CFFIXED_USER_HOME')
    return os.path.join(h, p[2:]) if h and p.startswith('~/') else os.path.expanduser(p)

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_QUALITY = R.HEVC_Q
MAX_NODES = 8                       # the Metal kernel mixes at most 8 LUTs per frame
GAIN_PIN = 0.5 * 261.5 * math.log10(2.0) / 1023.0   # [exactgain] half a stop of S-Log3 code under the sensor clip
SESSIONS = threading.BoundedSemaphore(2)   # hardware encoder sessions at once (2 measured best, notebook E5b / E9)


class Cancelled(Exception):
    """The export was cancelled; its partial files are gone."""


class ExportError(RuntimeError):
    pass


# ------------------------------------------------------------------------------------------------------------ tools

def _ff(name):
    for d in (os.environ.get('KDL_FFMPEG_DIR'), os.path.expanduser('~/CraftRoot/bin')):
        if d and os.access(os.path.join(d, name), os.X_OK):
            return os.path.join(d, name)
    return shutil.which(name) or name


FFMPEG, FFPROBE = _ff('ffmpeg'), _ff('ffprobe')


def native_tool():
    """The gradeexport binary: KDL_GRADEEXPORT, else the app bundle's MacOS folder (agentic/dev/build.sh bundle puts it
    there: KDL_BUILD's bundle, or the bundle this autoedit folder sits in), else None (the ffmpeg chain is used)."""
    ck = (os.environ.get('KDL_GRADEEXPORT'), os.environ.get('KDL_BUILD'))
    if ck in _NATIVE:
        return _NATIVE[ck]
    _NATIVE[ck] = _find_native()
    return _NATIVE[ck]


_NATIVE = {}


def _find_native():
    cands = [os.environ.get('KDL_GRADEEXPORT')]
    if os.environ.get('KDL_BUILD'):
        cands.append(os.path.join(os.environ['KDL_BUILD'], 'bin', 'kdenlive.app', 'Contents', 'MacOS', 'gradeexport'))
    cands.append(os.path.join(HERE, '..', '..', 'MacOS', 'gradeexport'))       # <bundle>/Contents/Resources/autoedit
    for c in cands:
        if c and os.access(c, os.X_OK) and os.path.exists(os.path.join(os.path.dirname(os.path.realpath(c)), 'Kernels.metal')):
            return os.path.realpath(c)
    return None


_PROBED = {}


def probe(source):
    """the source's facts (remembered per file version: a size ladder plans the same file many times)"""
    try:
        st = os.stat(source)
        key = (source, st.st_size, st.st_mtime_ns)
    except OSError:
        key = None
    if key in _PROBED:
        return dict(_PROBED[key])
    info = _probe_now(source)
    if key is not None:
        _PROBED[key] = dict(info)
    return info


def _probe_now(source):
    r = subprocess.run([FFPROBE, '-v', 'error', '-show_entries',
                        'stream=index,codec_type,codec_name,pix_fmt,color_range,width,height,r_frame_rate,nb_frames,bit_rate,codec_tag_string',
                        '-show_entries', 'format=duration', '-of', 'json', source], capture_output=True, text=True)
    if r.returncode != 0:
        raise ExportError('cannot read %s: %s' % (source, r.stderr.strip()[-300:]))
    j = json.loads(r.stdout)
    v = next((s for s in j.get('streams', []) if s.get('codec_type') == 'video'), None)
    if v is None:
        raise ExportError('%s has no picture' % source)
    a = next((s for s in j.get('streams', []) if s.get('codec_type') == 'audio'), None)
    fps = Fraction(v.get('r_frame_rate') or '24000/1001')
    dur = float(j.get('format', {}).get('duration') or 0)
    nb = int(v['nb_frames']) if str(v.get('nb_frames', '')).isdigit() else int(round(dur * fps))
    return {'width': int(v['width']), 'height': int(v['height']), 'codec': v.get('codec_name'), 'pix_fmt': v.get('pix_fmt'),
            'color_range': v.get('color_range'), 'fps': fps, 'frames': nb, 'duration_s': dur,
            'video_bps': int(v.get('bit_rate') or 0), 'audio': None if a is None else {'codec': a.get('codec_name'), 'bps': int(a.get('bit_rate') or 0)}}


def format_key(fmt):
    """'3840x2160 hevc yuv422p10le' from probe() output (or a string already in that form)."""
    if isinstance(fmt, str):
        return fmt
    return '%dx%d %s %s' % (fmt['width'], fmt['height'], fmt.get('codec'), fmt.get('pix_fmt'))


def _pixels(fkey):
    m = re.match(r'(\d+)x(\d+)', fkey or '')
    return int(m.group(1)) * int(m.group(2)) if m else 3840 * 2160


# ------------------------------------------------------------------------------------------------------- the graph

F = r'([-0-9.]+)'


def _parse_kelvin(graph):
    """The local-highlights pre-filter of the photo-recipe look (if a look ever carries it): parameters, else None."""
    g = re.search(r'guided=radius=(\d+):eps=' + F + r':planes=7', graph)
    if not g:
        return None
    m = re.search(r'colorchannelmixer=rr=' + F + ':rg=' + F + ':rb=' + F, graph)
    c = re.search(r'\(3\.321928\*\(1023\*val/65535-420\)/261\.5([+-][0-9.]+)\)', graph)
    k = re.search(r'32767\.5\+65535\*' + F + r'\*exp', graph)
    if not (m and c and k and 'flags=area' in graph):
        return False
    return {'radius': int(g.group(1)), 'eps': float(g.group(2)), 'lum': [float(m.group(i)) for i in (1, 2, 3)],
            'const': float(c.group(1)), 'k': float(k.group(1))}


def parse_graph(graph):
    """ffmpeg picture graph (as render.picture_chain builds it) -> gradeexport parameters, or None when the graph uses
    anything the Metal kernels do not implement (then the ffmpeg chain runs)."""
    if any(k in graph for k in ('hqdn3d', 'crop=', 'deband', 'eq=', 'curves')):
        return None
    cfg = {'luts': re.findall(r'lut3d=file=([^:]+):interp=tetrahedral', graph)}
    kel = _parse_kelvin(graph)
    if kel is False:
        return None
    if kel:
        cfg['kelvin'] = kel
    m = re.search(r"lutrgb=r='min\(max\(val/maxval-" + F + r",0\)/" + F, graph)
    if m:
        g = re.search(r'gblur=sigma=' + F + r':steps=(\d+)(?::sigmaV=' + F + r')?,colorchannelmixer=rr=' + F + ':gg=' + F + ':bb=' + F, graph)
        o = re.search(r'blend=all_mode=screen:all_opacity=' + F, graph)
        if not (g and o):
            return None
        cfg['glow'] = {'threshold': float(m.group(1)), 'sigma': float(g.group(1)), 'steps': int(g.group(2)),
                       'tint': [float(g.group(i)) for i in (4, 5, 6)], 'amount': float(o.group(1))}
        if g.group(3):
            cfg['glow']['sigmaV'] = float(g.group(3))
    m = re.search(r'noise=c0s=(\d+):c0f=t(,gblur=sigma=' + F + '(?::sigmaV=' + F + ')?)?,', graph)
    if m:
        cfg['grain'] = {'strength': float(m.group(1)), 'sigma': float(m.group(3)) if m.group(3) else 0.0}
        if m.group(4):
            cfg['grain']['sigmaV'] = float(m.group(4))
    elif 'noise=' in graph:
        return None                     # render.py's own fine grain (allf=t on 10-bit video) is not in the kernels
    m = re.search(r"lutrgb=r='max\(val,(\d+)\)':g='max\(val,(\d+)\)':b='max\(val,(\d+)\)'", graph)
    if m:
        cfg['lim'] = [float(m.group(i)) for i in (1, 2, 3)]
    m = re.search(r"if\(lt\(val\\\\?," + F + r"\)\\\\?,val\\\\?," + F + r"\+" + F + r"\*tanh", graph)
    if m:
        cfg['knee'] = [float(m.group(1)), float(m.group(2)) + float(m.group(3))]
    names = set(re.findall(r'(?:^|[,;\]])([a-z0-9_]+)(?:@\w+)?=', graph))
    known = {'guided', 'scale', 'format', 'split', 'sendcmd', 'lut3d', 'mix', 'lutrgb', 'gblur', 'colorchannelmixer', 'blend',
             'lut', 'noise', 'setsar', 'setparams'}
    if names - known:
        return None
    return cfg


KIND_WORDS = {'plain', 'glow', 'glow(full)', 'grain', 'wb', 'denoise', 'steady', 'steadied'}


def _is_kind(s):
    return isinstance(s, str) and bool(s) and set(s.split('+')) <= KIND_WORDS


def look_kind(look=None, wb_nodes=1):
    """'plain' | 'glow' | 'grain' | 'glow+grain' (+ '+wb' with a varying white balance): what the speed and size depend
    on. A plan on the Metal path with the glow at full resolution says 'glow(full)' (about half the speed at 4K)."""
    kinds = []
    if look is not None and not isinstance(look, str):
        sp = (look.get('spatial') or {})
        s = float(look.get('strength', 1.0))
        if float((sp.get('glow') or {}).get('amount', 0)) * s > 0:
            kinds.append('glow')
        if float((sp.get('grain') or {}).get('amount', 0)) * s > 0:
            kinds.append('grain')
    elif isinstance(look, str):
        if _is_kind(look):
            return look
        try:
            return look_kind(R.load_look(look), wb_nodes)
        except Exception:
            kinds = []
    k = '+'.join(kinds) or 'plain'
    return k + ('+wb' if wb_nodes > 1 else '')


def _lut(work, gid, g, look, head, cache):
    """render.lut_for, but a LUT baked by an earlier export of the same grade is reused from disk (same file name =
    same grade: render names the file after a hash of the grade)."""
    key = json.dumps(g, sort_keys=True, default=str) + '65' + str(head)
    tag = gid
    if look is not None:
        tag += '__%s-%.2f' % (str(look.get('name', 'look')), float(look.get('strength', 1.0)))
    if abs(g.get('display_gamma', 2.4) - 2.4) > 1e-6:
        tag += '__g%.3f' % g['display_gamma']
    if not head:
        tag += '__nohr'
    tag += '__' + hashlib.sha1(key.encode()).hexdigest()[:8]
    path = os.path.join(work, 'luts', re.sub(r'[^A-Za-z0-9_.@-]', '_', tag) + '.cube')
    if os.path.exists(path) and R.cs.cube_complete(path):
        cache[path] = key
    out = R.lut_for(work, gid, g, look, 65, head, cache)
    if out != path:
        raise ExportError('LUT naming differs from render.lut_for')
    return out


# ------------------------------------------------------------------------------------------------- steadied [steadyrender]
# A take with a chosen crop (steady.py's transform track, '<film>/steady/<key>.kdsteady.json') is rendered steadied by the
# native exporter: the warp runs on the camera's 10-bit code before the grade, in the same GPU pass (Kernels.metal
# k_warp). options['stab'] = the track's path (or the loaded dict). 'steadied' is its own kind in the speed book.

STAB_FIELDS = ('cx', 'cy', 'angle', 'k', 'rs')


def load_stab(track):
    """The transform track as an (n, 5) array [cx, cy, angle, k, rs] (rs = 0 when the track has no rolling-shutter
    field) plus the file's header."""
    if isinstance(track, str):
        with open(track) as f:
            track = json.load(f)
    if not isinstance(track, dict) or track.get('format') != 'kdenlive-steady-track' or int(track.get('version', 0)) != 1:
        raise ExportError('the steadying track is not a kdenlive-steady-track version 1')
    fields = list(track.get('fields') or STAB_FIELDS[:4])
    fr = np.asarray(track.get('frames') or [], np.float64)
    if fr.ndim != 2 or fr.shape[1] != len(fields) or not set(STAB_FIELDS[:4]) <= set(fields):
        raise ExportError('the steadying track has no usable frames')
    out = np.zeros((len(fr), 5))
    for i, f in enumerate(STAB_FIELDS):
        if f in fields:
            out[:, i] = fr[:, fields.index(f)]
    return out, track


def stab_excess(fr, W, H):
    """Per frame, how far (source pixels) the kept frame's corners reach outside the source picture (<= 0: inside).
    The same mapping as k_warp: corner (u, v) -> (cx W, cy H) + R(angle) ((u - .5) k W, (v - .5) k H), then the
    rolling-shutter term rs (v_src - .5) W on x."""
    fr = np.asarray(fr, np.float64)
    worst = np.full(len(fr), -np.inf)
    for u in (0.0, 1.0):
        for v in (0.0, 1.0):
            dx, dy = (u - 0.5) * fr[:, 3] * W, (v - 0.5) * fr[:, 3] * H
            c, s = np.cos(fr[:, 2]), np.sin(fr[:, 2])
            sx = fr[:, 0] * W + c * dx - s * dy
            sy = fr[:, 1] * H + s * dx + c * dy
            sx = sx + fr[:, 4] * (sy / H - 0.5) * W
            e = np.max(np.stack([-sx, sx - W, -sy, sy - H]), axis=0)
            worst = np.maximum(worst, e)
    return worst


def stab_words(p):
    """What the cards say about a steadied shot (film words)."""
    st = getattr(p, 'stab', None)
    if not st:
        return ''
    w = 'steadied, %.1f %% crop' % st['cropUsed'] if st.get('cropUsed') is not None else 'steadied'
    if st.get('eased'):
        w += ', easing out where it is calm'
    return w


class Plan:
    """Everything decided before an export starts (see plan_clip)."""

    def __repr__(self):
        return 'Plan(%s, %s frames, %s)' % (self.engine, self.frames, os.path.basename(self.source))


def _weights(wb, nn, ss, fps, nfr):
    if wb.get('w') is not None:
        # node weights over source time (exposurehold.grade_track: an exposure hold and a light change together),
        # linear between `times`, one row per output frame as the sendcmd file has it
        t = np.asarray(wb['times'], float)
        w = np.asarray(wb['w'], float)
        if w.shape != (len(t), nn):
            raise ExportError('white-balance weights over time: need %d rows of %d' % (len(t), nn))
        out = []
        for n in range(nfr + 2):
            x = ss + n / float(fps)
            row = [float(np.interp(x, t, w[:, k])) for k in range(nn)]
            sm = sum(row) or 1.0
            out.append([float('%.5f' % (v / sm)) for v in row])
        return out
    if wb.get('weights') is not None:
        ws = [list(map(float, w)) for w in wb['weights']]
        if len(ws) < nfr or any(len(w) != nn for w in ws):
            raise ExportError('white-balance weights: need %d rows of %d' % (nfr, nn))
        return ws
    t, x = np.asarray(wb['times'], float), np.asarray(wb['pos'], float)
    out = []
    for n in range(nfr + 2):           # as export.py's sendcmd file: one command per frame, 5 decimals
        p = float(np.clip(np.interp(ss + n / float(fps), t, x), 0, nn - 1))
        i0 = int(min(max(math.floor(p), 0), nn - 2))
        w = p - i0
        ws = [0.0] * nn
        ws[i0] = float('%.5f' % (1.0 - w))
        ws[i0 + 1] = float('%.5f' % w)
        out.append(ws)
    return out


# ------------------------------------------------------------------------------------------------------------ denoise
DENOISE_WORDS = {'a little': 0.5, 'little': 0.5, 'medium': 1.0, 'strong': 1.5}
DENOISE_K = 1.7
NOISY_SIGMA = 5.5          # 'auto': luma noise (10-bit codes) at code ~352 above which a clip counts as noisy (NOTEBOOK N1)


def denoise_amount(mode):
    """'off' / None -> None; 'auto' -> 'auto'; words or a number -> amount (float)"""
    if mode in (None, False, 'off', 0, 0.0):
        return None
    if mode == 'auto' or mode is True:
        return 'auto'
    if isinstance(mode, str) and mode.strip().lower() in DENOISE_WORDS:
        return DENOISE_WORDS[mode.strip().lower()]
    try:
        v = float(mode)
    except (TypeError, ValueError):
        raise ExportError('denoise must be off, auto, a little, medium, strong or an amount (0.25 .. 2)')
    return min(max(v, 0.25), 2.0) if v > 0 else None


def ffmpeg_denoise(amount, iso=None):
    """[denoise] the ffmpeg chain's clean-up (8-bit, 4:2:0 or video-range sources, which the Metal pass does not take):
    'auto' follows the ISO (render.denoise_filter); a level the artist chose is always applied, whatever the ISO (the
    choice was ignored below ISO 3200 or without an ISO, so the picture, the size and the time did not change): 16-bit
    hqdn3d, light spatial / moderate temporal, scaled by the amount (a little 0.5, medium 1, strong 1.5)."""
    if amount is None:
        return ''
    if amount == 'auto':
        return R.denoise_filter(iso, 'auto')
    a = min(max(float(amount), 0.25), 2.0)
    return 'format=yuv444p16le,hqdn3d=%.2f:%.2f:%.2f:%.2f' % (1.5 * a, 1.5 * a, 6.0 * a, 6.0 * a)


def noise_cache_dir():
    return os.environ.get('KDL_NOISE_CACHE') or _userhome('~/Library/Caches/kdenlive/agentic/noise')


def noise_profile(source, info, cache=True):
    """The camera noise of this file per signal level, measured from the footage (noiseprofile.py: frame differences of
    blocks that do not change, 4 frame pairs), cached per camera file (path, size, mtime)."""
    st = os.stat(source)
    key = hashlib.sha1(('%s|%d|%d|%d' % (os.path.realpath(source), st.st_size, int(st.st_mtime), noiseprofile.VERSION)).encode()).hexdigest()[:16]
    path = os.path.join(noise_cache_dir(), key + '.json')
    if cache and os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
    prof = noiseprofile.profile(source, FFMPEG, info['width'], info['height'], info['frames'] / float(info['fps']))
    if cache:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + '.tmp', 'w') as f:
            json.dump(prof, f)
        os.replace(path + '.tmp', path)
    return prof


def denoise_config(prof, amount, iso=None):
    """gradeexport's 'denoise' block from a noise profile and an amount ('auto' or a number); None = no denoise."""
    if amount == 'auto':
        noisy = prof['luma'][5] >= NOISY_SIGMA or bool(iso and iso >= 25600)
        if not noisy:
            return None
        amount = 1.0
    a = float(amount)
    # the profile measures frame differences of the decoded file, which miss the part of the noise the camera's codec
    # carries from frame to frame; DENOISE_K scales it to the per-frame noise the tests see (calibrated on synthetic
    # footage with known truth: NOTEBOOK D6)
    k = DENOISE_K
    return {'sigma': [round(v * k, 3) for v in prof['luma']], 'csigma': [round(v * k, 3) for v in prof['chroma']],
            'temporal': round(0.3 + 0.7 * a, 3), 'spatial': round(a, 3), 'chroma': round(a, 3), 'radius': 2, 'amount': a}


def plan_clip(source, grade, look=None, look_strength=None, wb=None, options=None):
    o = dict(options or {})
    source = os.path.abspath(source)
    info = probe(source)
    fps = info['fps']
    p = Plan()
    p.source, p.info, p.options = source, info, o
    p.quality = int(o.get('quality') or DEFAULT_QUALITY)
    p.fast_encode = bool(o.get('fast_encode', True))
    ss = float(o.get('ss') or 0.0)
    t = o.get('t')
    p.partial = bool(ss > 0 or t)
    clip_end = info['frames'] / float(fps)
    end = min(ss + float(t), clip_end) if t else clip_end
    if not 0 <= ss < end:
        raise ExportError('the piece %.2f..%.2f s is outside the clip (%.2f s)' % (ss, end, clip_end))
    f0 = math.ceil(ss * fps - 1e-6)
    f1 = min(math.ceil(end * fps - 1e-6), info['frames'])
    p.ss, p.t, p.fps = ss, (end - ss if p.partial else None), fps
    p.frames = int(f1 - f0)
    p.duration_s = p.frames / float(fps)
    p.work = os.path.abspath(o['work']) if o.get('work') else ''     # empty: run() uses default_work()
    cw, ch = info['width'], info['height']
    sq0 = float(o.get('squeeze', 1.0) or 1.0)
    if sq0 > 1.01:
        # an anamorphic take without a canvas: the full de-squeezed picture (keep every line, widen; 3840x2160 at 1.6x
        # -> 6144x2160), never a crop to the camera's 16:9 (a narrower crop is a framing choice, given as a canvas)
        cw = int(round(cw * sq0)) // 2 * 2
    if 'canvas' in o and o['canvas']:
        cw, ch = o['canvas']
    # [anamorphic] a canvas that is the whole take de-squeezed (3840x2160 at 1.6x -> 3840x1350 or 6144x2160) is made at
    # the camera's own size on the GPU and scaled to the shown shape by the deliverable's resample (the same pass): the
    # grade, the steadying and the blurs (aspect-correct, below) work on the stored picture, nothing is cropped, and
    # the native path takes it (a steadied anamorphic take was refused: "the canvas differs from the source size")
    p.desqueezed = None
    W0, H0 = int(info['width']), int(info['height'])
    if (sq0 > 1.01 and (cw, ch) != (W0, H0) and W0 % 8 == 0 and H0 % 8 == 0 and o.get('engine', 'auto') != 'ffmpeg'
            and abs((float(cw) / ch) / (W0 * sq0 / H0) - 1.0) < 0.005
            and (info['pix_fmt'] == 'yuv422p10le' or o.get('stab'))):
        p.desqueezed = (int(cw), int(ch))
        if not o.get('size'):
            o = dict(o, size=(int(cw), int(ch)))
        o = dict(o, squeeze=1.0)            # the chain itself crops nothing: the picture is the whole stored frame
        p.options = o
        cw, ch = W0, H0
    head = bool(o.get('headroom', True))
    # grade + look exactly as render.py folds them (effective_grade), one LUT per white-balance node
    gid0 = re.sub(r'[^A-Za-z0-9_-]', '_', os.path.splitext(os.path.basename(source))[0])
    if isinstance(look, dict):          # a look dict (e.g. from the look store) travels inside the grade, as render does
        grade = dict(copy.deepcopy(grade), look=dict(look, **({'strength': float(look_strength)} if look_strength is not None else {})))
        look, look_strength = None, None
    p._grade_spec = (copy.deepcopy(grade), look, look_strength, head, gid0)
    _, g, lk = R.effective_grade({gid0: copy.deepcopy(grade)}, {'clip': gid0}, look, look_strength, 2.4)
    p.look = lk
    import exposurehold
    hold_wb = None
    if wb is None and o.get('hold', True) is not False and isinstance(grade, dict):
        # the take's exposure hold / light change (grade.py, exposurehold.py): the per-frame grade track, like a white
        # balance track; an explicit wb track wins
        wb = hold_wb = exposurehold.grade_track(grade)
    # [exactgain] an exposure hold alone (no light change, no white-balance track) on the native engine is an EXACT
    # per-frame gain, not a mix of up to 8 LUTs half a stop apart (item 18): every frame's camera light is scaled by
    # 2^e(t) above the camera black, and the grade is looked up in a table indexed by the log of that light (a shaper
    # 'u', the same precision at every exposure) instead of the camera code; the grade's clip desaturation, which
    # belongs to the camera code BEFORE the gain, is weighted per pixel between two such tables (desaturation off /
    # full). Within 0.4-0.7 ten-bit codes (mean) of the grade's exact math at every point of a 3.7-stop hold, where the
    # node mix was 0.4-1.2. The sensor clip is pinned: codes within half a stop of clip_code keep the reference light,
    # so a burnt-out lamp stays at one white through the hold (item 28). The ffmpeg chain keeps the node mix.
    hold = grade.get('exposure_hold') if isinstance(grade, dict) else None
    lc = grade.get('light_change') if isinstance(grade, dict) else None
    gain_mode = bool(hold_wb is not None and exposurehold.is_active(hold) and not (lc and lc.get('on', True) and lc.get('after'))
                     and o.get('exact_gain', True) is not False and o.get('engine', 'auto') != 'ffmpeg')
    p.gains = None
    p.gain_shaper = None
    node_wb = wb
    if gain_mode:
        hi = float(max(hold['range'])) if hold.get('range') else float(max(hold['e']))
        eps = GAIN_EPS
        p.gain_shaper = {'eps': eps, 'u0': round(math.log2(eps * 0.05), 6),
                         'u1': round(math.log2(float(cs.slog3_to_linear(1.0)) * 2.0 ** max(hi, 0.0) + eps), 6)}
        wb = None
        p.gains = [round(float(exposurehold.e_at(hold, ss + n / float(fps))), 5) for n in range(p.frames + 2)]
    nodes = (wb or {}).get('nodes') or []
    if len(nodes) > MAX_NODES:
        raise ExportError('at most %d white-balance nodes' % MAX_NODES)
    p.wb_nodes = max(1, len(nodes))
    p.weights = _weights(wb, len(nodes), ss, fps, p.frames) if len(nodes) > 1 else None
    p.node_grades = [dict(copy.deepcopy(grade), **n) for n in nodes] if len(nodes) > 1 else [dict(copy.deepcopy(grade), **(nodes[0] if nodes else {}))]
    look_mod = cs.load_look_module()
    p.snippet = look_mod.filtergraph(lk, cw, ch) if lk is not None else ''
    # [nightpipe] spatial effects are round on the screen: when the canvas is shown at another aspect (a squeezed take
    # de-squeezed by the deliverable's size, 3840x2160 -> 3840x1350), the blurs are anisotropic on the canvas
    szo = o.get('size')
    p.pixel_aspect = (float(szo[0]) / float(szo[1])) / (float(cw) / float(ch)) if szo else 1.0
    if abs(p.pixel_aspect - 1.0) > 0.01:
        p.snippet = aspect_blurs(p.snippet, p.pixel_aspect)
    # [denoise] the Metal engine denoises in its own pass (decided below, once the engine is known); the ffmpeg chain
    # gets hqdn3d by iso only when the clip ends up on that engine
    damount = denoise_amount(o.get('denoise', 'off'))
    dn = ''
    # [recipe] the area-wise Highlights step sees the camera code; in gain mode it sees the code AFTER the per-frame
    # gain (the kernels apply it first), so it follows the hold (item 38)
    pre = look_mod.prefilter(lk, g, cw, ch) if lk is not None and hasattr(look_mod, 'prefilter') else ''
    # [export] the steady white balance (wbsteady.py, the grade's wb_track) exactly as render.py applies it: colorlevels
    # on the log code in front of the LUT, driven by sendcmd from the piece's start (the Metal kernels do not have this
    # stage yet: such a clip runs the ffmpeg chain, chosen below like every other reason)
    steady = ''
    track = o.get('steady') or (grade.get('wb_track') if isinstance(grade, dict) else None)
    import wbsteady
    if track and wbsteady.is_active(track):
        cmdd = os.path.join(os.path.abspath(o['work']) if o.get('work') else default_work(), 'steady')
        os.makedirs(cmdd, exist_ok=True)
        script = wbsteady.sendcmd_script(track, ss, end + 0.25)
        cmd = os.path.join(cmdd, 'steady_%s.cmd' % hashlib.sha1(script.encode()).hexdigest()[:12])
        with open(cmd, 'w') as f:
            f.write(script)
        steady = 'sendcmd=f=%s,%s' % (fpath(cmd).replace('\\', '/').replace(':', '\\:'), wbsteady.levels_filter(track, ss))
    p.steady = bool(steady)
    p.chain = R.picture_chain(dn, R.crop_filter(info['width'], info['height'], float(o.get('squeeze', 1.0)), cw / ch), cw, ch, bool(dn),
                              'LUTPLACEHOLDER', p.snippet, 0, head, steady=steady, pre=pre)
    p.canvas = (cw, ch)
    # [steadyrender] the steadying track of this take (the artist's chosen crop)
    p.stab = None
    if o.get('stab'):
        fr, hdr = load_stab(o['stab'])
        srcd = hdr.get('source') or {}
        if srcd.get('size') and int(srcd['size']) != os.path.getsize(source):
            raise ExportError('the steadying was planned on another version of this camera file: plan the crop again')
        if abs(len(fr) - info['frames']) > 1:
            raise ExportError('the steadying track has %d frames, the take %d: plan the crop again' % (len(fr), info['frames']))
        ex = stab_excess(fr, info['width'], info['height'])
        if float(np.max(ex)) > 0.01:
            raise ExportError('the steadying would show outside the picture at %.2f s: plan the crop again' % (int(np.argmax(ex)) / fps))
        if len(fr) < info['frames']:
            fr = np.concatenate([fr, np.repeat(fr[-1:], info['frames'] - len(fr), axis=0)])
        p.stab = {'frames': [[round(float(x), 7) for x in r] for r in fr], 'first': 0,
                  'cropUsed': hdr.get('cropUsed'), 'maxCrop': hdr.get('maxCrop'), 'gaveWay': hdr.get('gaveWay') or [],
                  'eased': hdr.get('zoom') == 'eased', 'rollingShutter': bool(np.any(fr[:, 4] != 0)),
                  'track': o['stab'] if isinstance(o['stab'], str) else None}
    # [exportspeed2] a smaller deliverable made directly from the camera file in the same GPU pass (no second pass):
    # size (w, h) scaled on the GPU (lanczos3), bitrate (bits/s; None = the quality setting), audio 'copy' | 'aac'
    sz = o.get('size')
    p.out_size = tuple(int(v) for v in sz) if sz else (cw, ch)
    p.bitrate = int(o['bitrate']) if o.get('bitrate') else None
    p.audio_mode = o.get('audio', 'copy')
    p.audio_bitrate = int(o.get('audio_bitrate') or 96000)
    _plan_out_rate(p, o)                                            # [slowmo]
    p.kind = look_kind(lk, p.wb_nodes)
    # [export] what else costs time per frame on the ffmpeg chain: denoise (high ISO) and the steady white balance; the
    # speed book keeps them apart so an estimate for a denoised shot is not taken from clean ones
    p.denoise = None
    if steady:
        p.kind += '+steady'
    if p.stab:
        p.kind += '+steadied'
    # which engine: metal only where it is exact (notebook E2, E10); the reasons are kept for the record
    reasons = []
    tool = native_tool()
    want = o.get('engine', 'auto')
    if want == 'ffmpeg':
        reasons.append('the ffmpeg chain was asked for')
    if tool is None:
        reasons.append('the native exporter is not built')
    if info['pix_fmt'] != 'yuv422p10le':
        reasons.append('the source is %s, the native path is exact only for 10-bit 4:2:2' % info['pix_fmt'])
    if info['color_range'] not in ('pc', None, 'unknown'):
        reasons.append('the source is video range')
    if (cw, ch) != (info['width'], info['height']) or cw % 8 or ch % 8:
        reasons.append('the canvas differs from the source size')
    cfg = parse_graph(p.chain.replace('LUTPLACEHOLDER', '/x.cube'))
    if cfg is None:
        reasons.append('the chain uses a step the native path does not have')
    # [rotation] (item 29) the native exporter reads the stored picture and never turns it; ingest, the ffmpeg chain and
    # players obey the file's rotation flag. A flagged take goes the ffmpeg chain, so every half of the pipeline shows
    # the same picture; a flag known to be wrong (a camera whose orientation sensor erred: C0121, upright but flagged
    # 180) is declared with options['ignore_rotation'], and then nothing turns it (ffmpeg -noautorotate, native path)
    p.rotation = R.rotation(source)
    p.ignore_rotation = bool(o.get('ignore_rotation'))
    if p.rotation and not p.ignore_rotation:
        reasons.append('the file carries a %d-degree rotation flag (only the ffmpeg chain turns the picture)' % p.rotation)
    # [cutexport] a steadied shot from a source the native path does not take as it is (8-bit, 4:2:0, video range): the
    # exporter converts it on decode (VideoToolbox to 10-bit 4:2:2, the codes' range kept as stored, as the ffmpeg chain
    # reads them) so the artist's chosen crop is rendered, never ignored and never a reason to stop. Measured against the
    # ffmpeg chain on an 8-bit 4:2:0 video-range file (tooltests/cutexport.py "convert"): mean level within 0.5 of 1023,
    # mean difference about 3 codes (the 10-bit 4:2:2 path: under 1), the rest at hard colour edges (chroma upsampling).
    p.decode = None
    fmt_only = [r for r in reasons if r.startswith('the source is ')]
    if p.stab and reasons and len(fmt_only) == len(reasons) and o.get('engine', 'auto') != 'ffmpeg':
        p.decode = {'decode': 'convert', 'range': 'video' if info['color_range'] not in ('pc',) else 'full'}
        p.converted = list(reasons)
        reasons = []
    p.reasons = reasons
    p.engine = 'metal' if not reasons else 'ffmpeg'
    if gain_mode and p.engine != 'metal':
        # the ffmpeg chain has no per-frame gain: the node mix (exposurehold.to_nodes), and a recipe look's area-wise
        # Highlights step replaced by its per-pixel form inside every node (the area-wise step on the camera code
        # cannot follow the hold: item 38)
        gain_mode, p.gains, p.gain_shaper, wb = False, None, None, node_wb
        nodes = wb.get('nodes') or []
        p.wb_nodes = max(1, len(nodes))
        p.weights = _weights(wb, len(nodes), ss, fps, p.frames) if len(nodes) > 1 else None
        p.node_grades = [dict(copy.deepcopy(grade), **n) for n in nodes] if len(nodes) > 1 else [dict(copy.deepcopy(grade), **(nodes[0] if nodes else {}))]
        p.kind = look_kind(lk, p.wb_nodes) + ''.join(x for x in ('+steady' if steady else '',))
    if exposurehold.is_active(hold) and len(p.node_grades) > 1 and pre and isinstance(lk, dict):
        lk2 = per_pixel_highlights(lk)
        if lk2 is not None:
            gs = list(p._grade_spec)
            gs[0] = dict(gs[0], look=lk2)
            gs[1], gs[2] = None, None
            p._grade_spec = tuple(gs)
            p.node_grades = [dict(ng, look=lk2) for ng in p.node_grades]
            p.look = lk = lk2
            pre = ''
            p.chain = R.picture_chain(dn, R.crop_filter(info['width'], info['height'], float(o.get('squeeze', 1.0)), cw / ch), cw, ch, bool(dn),
                                      'LUTPLACEHOLDER', p.snippet, 0, head, steady=steady, pre=pre)
            p.highlights_per_pixel = True
    if p.decode:
        p.kind += '+converted'
    if p.stab and p.engine != 'metal':
        raise ExportError('this shot is steadied, and only the native exporter renders steadying: ' + '; '.join(reasons))
    if want == 'metal' and p.engine != 'metal':
        raise ExportError('the native exporter cannot run this clip: ' + '; '.join(reasons))
    p.tool = tool
    if p.out_fps is not None:                                       # [slowmo]
        p.retime = 'native' if (p.engine == 'metal' and tool_has(tool, 'out_fps')) else ('copy' if p.engine == 'metal' else 'ffmpeg')
    if damount is not None:
        if p.engine == 'metal':
            p.noise = o.get('noise_profile') or noise_profile(source, info, cache=o.get('noise_cache', True) is not False)
            p.denoise = denoise_config(p.noise, damount, o.get('iso'))
        else:
            dn = ffmpeg_denoise(damount, o.get('iso'))
            if dn:
                p.chain = R.picture_chain(dn, R.crop_filter(info['width'], info['height'], float(o.get('squeeze', 1.0)), cw / ch), cw, ch, True,
                                          'LUTPLACEHOLDER', p.snippet, 0, head, steady=steady, pre=pre)
        if p.denoise or dn:
            p.kind += '+denoise'
    if p.engine == 'metal' and cfg.get('glow') and glow_scale(p, cfg) == 1:
        p.kind = p.kind.replace('glow', 'glow(full)')
    p.estimate = estimate(p.duration_s, p.kind, info, p.engine, p.fast_encode, p.quality, p.wb_nodes, book=o.get('speed_book'))
    # [nightpipe] the size before a run comes from the take itself: the speed book's bit rates are from other footage
    # (the lab seeds from clean daylight; high-ISO night footage needs 2-3x the bits), so on the Metal engine a few short
    # pieces of THIS take are encoded at the asked setting (estimate_size; remembered per film, so once per take and
    # setting). Only when asked (size_probe True: export.plan's estimate): every other plan (an export, a pre-render, a
    # size or time trial) must not quietly encode pieces, nor leave a 3-piece figure that a later ladder takes as its own.
    if o.get('size_probe') is True and p.engine == 'metal' and p.tool and not p.stab:
        try:
            sz = estimate_size(p, pieces=SIZE_PROBE_PIECES, piece_frames=SIZE_PROBE_FRAMES)
            # an earlier export of exactly this piece is exact only to the encoder's own run-to-run spread (about 1 %)
            spread = 0.02 * sz['bytes'] if sz['bytes_high'] - sz['bytes_low'] < 0.02 * sz['bytes'] else 0
            p.estimate = dict(p.estimate, bytes=sz['bytes'], bytes_low=int(sz['bytes_low'] - spread), bytes_high=int(sz['bytes_high'] + spread),
                              size_basis='this take: ' + sz['basis'], size_seconds=sz['seconds'])
        except (ExportError, OSError, ValueError, subprocess.SubprocessError):
            pass
    return p


def per_pixel_highlights(look):
    """A recipe look with an area-wise Highlights step ('spatial.local_highlights') as the same look with Highlights
    applied per pixel inside the LUT (recipe.develop without the spatial stage), or None when the look has no such step."""
    lh = ((look or {}).get('spatial') or {}).get('local_highlights')
    if not lh:
        return None
    lk = copy.deepcopy(look)
    sp = dict(lk.get('spatial') or {})
    sp.pop('local_highlights', None)
    if sp:
        lk['spatial'] = sp
    else:
        lk.pop('spatial', None)
    lk['name'] = str(lk.get('name', 'look')) + ' (highlights per pixel)'
    return lk


GAIN_EPS = 2.0 ** -10     # [exactgain] shaper offset (scene linear): u = log2(light above black + eps)
GAIN_LUT = 97             # its tables' size (65: 0.65-1.1 codes mean from the exact math; 97: 0.37-0.72)


def shaper_codes(sh, black, size=GAIN_LUT):
    """The camera codes whose light (above black) sits on the shaper grid (red fastest, as bake_lut)."""
    grid = np.linspace(0.0, 1.0, size)
    b, g, r = np.meshgrid(grid, grid, grid, indexing='ij')
    u = np.stack([r.ravel(), g.ravel(), b.ravel()], 1)
    lin = 2.0 ** (sh['u0'] + u * (sh['u1'] - sh['u0'])) - sh['eps']
    return cs.linear_to_slog3(lin + np.asarray(black, float))


def _gain_transform(codes, g, k):
    """[perf] grade_transform of the shaper codes with the clip desaturation fixed at k, in chunks on threads (each thread
    sets its own override; pointwise, so identical to one call): 97^3 0.53 s -> ~0.13 s."""
    from concurrent.futures import ThreadPoolExecutor
    n = max(1, int(os.environ.get('KDL_BAKE_THREADS', cs.BAKE_THREADS)))

    def part(a):
        with cs.fixed_clip_desat(float(k)):
            return cs.grade_transform(a, g)
    if n == 1:
        return part(codes)
    with ThreadPoolExecutor(n) as ex:
        return np.concatenate(list(ex.map(part, np.array_split(codes, n))))


def _bake_gain(p, work, cache):
    """[exactgain] the two shaper tables (clip desaturation off / full) of the grade with its look."""
    grade, look, strength, head, gid0 = p._grade_spec
    _, g, lk = R.effective_grade({gid0: p.node_grades[0]}, {'clip': gid0}, look, strength, 2.4)
    pg = cs.prepare_grade(g)
    out = []
    for k in (0, 1):
        key = json.dumps([g, p.gain_shaper, k, GAIN_LUT, bool(head)], sort_keys=True, default=str)
        path = os.path.join(work, 'luts', re.sub(r'[^A-Za-z0-9_.@-]', '_', '%s__gain%d__%s' % (
            gid0, k, hashlib.sha1(key.encode()).hexdigest()[:10])) + '.cube')
        if not (os.path.exists(path) and cs.cube_complete(path)):
            table = R.headroom(_gain_transform(shaper_codes(p.gain_shaper, pg['black']), g, k), head)
            tmp = '%s.%d.part' % (path, os.getpid())
            cs.write_cube(tmp, table, GAIN_LUT, title='%s exact-gain table %d' % (gid0, k))
            os.replace(tmp, path)
        out.append(path)
    p.gain_shaper = dict(p.gain_shaper, black=[float(x) for x in pg['black']], clip_code=float(pg['clip_code']),
                         clip_soft=float(pg['clip_soft']), clip_desat=float(pg['clip_desat']))
    return out


LUT_BUDGET_GB = float(os.environ.get('KDL_LUT_BUDGET_GB') or 1.0)   # baked tables kept in <work>/luts (item 14: 462 files,
                                                                      # 3.2 GB after one grading job; they re-bake in about a second)


def evict_luts(d, keep=(), budget_gb=None):
    """Least recently used .cube files of a work folder's luts/ go until it is under budget (never the ones in keep)."""
    budget = (LUT_BUDGET_GB if budget_gb is None else budget_gb) * 1e9
    try:
        files = [(os.stat(os.path.join(d, n)), os.path.join(d, n)) for n in os.listdir(d) if n.endswith('.cube')]
    except OSError:
        return 0
    total = sum(st.st_size for st, _ in files)
    keep = set(os.path.abspath(k) for k in keep)
    gone = 0
    for st, f in sorted(files, key=lambda x: max(x[0].st_atime, x[0].st_mtime)):
        if total <= budget:
            break
        if os.path.abspath(f) in keep:
            continue
        try:
            os.remove(f)
            total -= st.st_size
            gone += 1
        except OSError:
            pass
    return gone


def _bake(p, work, cache):
    luts = _bake_tables(p, work, cache)
    evict_luts(os.path.join(work, 'luts'), keep=luts)
    for f in luts:
        try:
            os.utime(f)          # just used: the last to go
        except OSError:
            pass
    return luts


def _bake_tables(p, work, cache):
    grade, look, strength, head, gid0 = p._grade_spec
    os.makedirs(os.path.join(work, 'luts'), exist_ok=True)
    if getattr(p, 'gains', None):
        return _bake_gain(p, work, cache)
    luts = []
    for k, ng in enumerate(p.node_grades):
        gid = gid0 if len(p.node_grades) == 1 else '%s_wb%d' % (gid0, k)
        _, g, lk = R.effective_grade({gid: ng}, {'clip': gid}, look, strength, 2.4)
        luts.append(_lut(work, gid, g, lk, head, cache))
    return luts


def _ffmpeg_graph(p, luts, work):
    """The full ffmpeg graph render.py would run for this clip (sendcmd file for a varying white balance)."""
    if len(luts) == 1:
        lp = 'lut3d=file=%s:interp=tetrahedral' % fpath(luts[0])
    else:
        cmds = os.path.join(work, 'wb_%s.cmd' % hashlib.sha1(json.dumps(p.weights).encode()).hexdigest()[:10])
        with open(cmds, 'w') as f:
            for n, ws in enumerate(p.weights):
                f.write("%.6f mix@wb weights '%s';\n" % (max(n / float(p.fps) - 0.004, 0.0), ' '.join('%.5f' % v for v in ws)))
        nn = len(luts)
        lp = 'split=%d%s;' % (nn, ''.join('[w%d]' % k for k in range(nn)))
        for k in range(nn):
            lp += '[w%d]%slut3d=file=%s:interp=tetrahedral[x%d];' % (k, ('sendcmd=f=%s,' % fpath(cmds)) if k == 0 else '', fpath(luts[k]), k)
        lp += ''.join('[x%d]' % k for k in range(nn)) + "mix@wb=inputs=%d:weights='%s'" % (nn, ' '.join(['1'] + ['0'] * (nn - 1)))
    chain = p.chain.replace('lut3d=file=LUTPLACEHOLDER:interp=tetrahedral', lp)
    if getattr(p, 'out_size', None) and tuple(p.out_size) != tuple(p.canvas):
        # [deliver] a smaller deliverable on this chain too: scaled in the same pass (no full-size file in between)
        chain += ',scale=%d:%d:flags=lanczos' % tuple(p.out_size)
    if getattr(p, 'out_fps', None) is not None:
        chain += ',setpts=N*%d/%d/TB' % (p.out_fps.denominator, p.out_fps.numerator)   # [slowmo] frame n shown at n / out_fps
    return '[0:v]%s,setsar=1,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv[v]' % chain


def aspect_blurs(snippet, aspect):
    """Every gblur of a look graph made round on a screen whose pixels are `aspect` times as wide as tall: horizontal
    sigma / aspect, vertical sigma kept (ffmpeg gblur sigmaV; the Metal kernels read both)."""
    def one(m):
        sig = float(m.group(1))
        return 'gblur=sigma=%.3f%s:sigmaV=%.2f' % (sig / aspect, m.group(2) or '', sig)
    return re.sub(r'gblur=sigma=([0-9.]+)(:steps=\d+)?(?!:sigmaV)', one, snippet)


GLOW_MIN_SIGMA = 12.0    # the reduced-resolution glow stays within tolerance while its blur is at least this wide


def glow_scale(p, cfg):
    """The glow is blurred at 1/f resolution (notebook E4b: f=4 is within 1 code at 4K, sigma 36..56, and 2.3x faster
    than full resolution). 'auto' (default): the largest f in 4, 2, 1 that keeps sigma / f >= GLOW_MIN_SIGMA (measured on a
    hard-edged test pattern: sigma 9 at 1/2 gave p99.9 of 2 codes, 18 at 1/1 gave 1): a 4K honey glow (sigma 56) keeps 4,
    warm-pastel at 4K (36) gets 2, at 1080p (18) 1. An explicit 1, 2 or 4 is used as given."""
    want = p.options.get('glow_scale', 'auto')
    if want not in (None, 'auto'):
        return int(want)
    sigma = (cfg.get('glow') or {}).get('sigma', 0.0)
    w, h = p.canvas
    for f in (4, 2):
        if sigma / f >= GLOW_MIN_SIGMA and w % f == 0 and h % f == 0:
            return f
    return 1


def metal_config(p, luts):
    """The gradeexport config for this plan (without 'out' / 'seg'): also used by the checks to dump a frame."""
    cfg = parse_graph(p.chain.replace('LUTPLACEHOLDER', luts[0]))
    if len(luts) > 1:
        cfg['luts'] = list(luts)
    cfg.update({'src': p.source, 'ss': p.ss, 't': p.t, 'quality': p.quality / 100.0, 'weights': p.weights, 'fps': float(p.fps),
                'glow_scale': glow_scale(p, cfg)})
    if getattr(p, 'gains', None):
        # [exactgain] stops per output frame, the shaper and the clip pin (the grade's clip_code, half a stop below it)
        cc = float(p.gain_shaper.get('clip_code', p.node_grades[0].get('clip_code', cs.DEFAULT_GRADE['clip_code'])))
        cfg['gains'] = list(p.gains)
        cfg['gain_pin'] = [round(cc - GAIN_PIN, 5), round(cc, 5)]
        cfg['gain_shaper'] = dict(p.gain_shaper)
    if getattr(p, 'stab', None):
        cfg['stab'] = {'first': p.stab['first'], 'frames': p.stab['frames']}
    if getattr(p, 'decode', None):
        cfg.update(p.decode)              # [cutexport] converted on decode
    if getattr(p, 'retime', None) == 'native':
        cfg['out_fps'] = [p.out_fps.numerator, p.out_fps.denominator]     # [slowmo]
    if getattr(p, 'denoise', None):
        cfg['denoise'] = {k: v for k, v in p.denoise.items() if k != 'amount'}   # [denoise] part of every segment's key
    if p.fast_encode:
        cfg['vt_props'] = {'PrioritizeEncodingSpeedOverQuality': True}
    if p.out_size != p.canvas:
        cfg['primary'] = False
        cfg['out2'] = dict({'width': p.out_size[0], 'height': p.out_size[1]},
                           **({'bitrate': p.bitrate} if p.bitrate else {'quality': p.quality / 100.0}))
    elif p.bitrate:
        cfg['vt_props'] = dict(cfg.get('vt_props') or {}, AverageBitRate=p.bitrate)
    return cfg


def _set_out(cfg, path):
    """gradeexport writes the full-size picture to 'out', a smaller deliverable to out2.path"""
    cfg = dict(cfg, out=path)
    if cfg.get('out2'):
        cfg['out2'] = dict(cfg['out2'], path=path)
    return cfg


# ------------------------------------------------------------------------------------------------------------ run

def _is_cancelled(cancel):
    if cancel is None:
        return False
    if hasattr(cancel, 'is_set'):
        return cancel.is_set()
    return bool(cancel())


def _watch(procs, counter, total, t0, p, progress, cancel, stage='picture'):
    """Wait for the processes, reporting progress; kill them all on cancel or on the first failure."""
    last = 0.0
    while True:
        alive = [x for x in procs if x.poll() is None]
        failed = [x for x in procs if x.poll() not in (None, 0)]
        if _is_cancelled(cancel) or failed:
            for x in alive:
                x.terminate()
            for x in alive:
                try:
                    x.wait(3)
                except subprocess.TimeoutExpired:
                    x.kill()
            if failed and not _is_cancelled(cancel):
                return failed[0]
            raise Cancelled()
        now = time.time()
        if progress and (now - last >= 0.25 or not alive):
            done = min(sum(counter), total)
            el = max(now - t0, 1e-3)
            fps = done / el if done else 0.0
            left = (total - done) / fps + 0.5 if fps > 0 else p.estimate['seconds']
            progress({'stage': stage, 'frames_done': done, 'frames_total': total, 'fps': round(fps, 1),
                      'seconds_left': round(max(left, 0.0), 1), 'engine': p.engine})
            last = now
        if not alive:
            return None
        time.sleep(0.05)


def _picture_done(p, progress, t0):
    if progress:
        progress({'stage': 'picture', 'frames_done': p.frames, 'frames_total': p.frames,
                  'fps': round(p.frames / max(time.time() - t0, 1e-3), 1), 'seconds_left': 0.5, 'engine': p.engine})


def _reader(stream, counter, k, sink, key):
    for line in iter(stream.readline, ''):
        sink.append(line)
        if key == 'metal' and line.startswith('{"progress"'):
            counter[k] = json.loads(line)['progress']
        elif key == 'ffmpeg' and line.startswith('frame='):
            try:
                counter[k] = int(line.split('=', 1)[1])
            except ValueError:
                pass
    stream.close()


def _popen(cmd, counter, k, key):
    pr = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
    out, err = [], []
    threading.Thread(target=_reader, args=(pr.stdout, counter, k, out, key), daemon=True).start()
    threading.Thread(target=_reader, args=(pr.stderr, counter, k, err, ''), daemon=True).start()
    pr._lines, pr._err = out, err
    return pr


def _err_text(pr):
    time.sleep(0.1)
    return ''.join(pr._err)[-2500:]


def run(p, out, progress=None, cancel=None):
    out = os.path.abspath(out)
    if _same_file(out, p.source):
        raise ExportError('the export would replace the camera file: choose another name')
    outdir = os.path.dirname(out)
    os.makedirs(outdir, exist_ok=True)
    work = p.work or default_work()
    os.makedirs(os.path.join(work, 'luts'), exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(out))
    part = os.path.join(outdir, '.%s.partial%s' % (stem, ext or '.mov'))
    tag = '%s-%s' % (stem, hashlib.sha1(out.encode()).hexdigest()[:8])   # this output's temp files, stable across runs
    _clear_stale(work, tag, part)
    temps = [part]
    t0 = time.time()
    try:
        if _is_cancelled(cancel):
            raise Cancelled()
        luts = _bake(p, work, {})
        counter = [0]
        if p.engine == 'metal':
            _run_metal(p, luts, work, tag, part, temps, counter, t0, progress, cancel)
            if getattr(p, 'retime', None) == 'copy':
                _retime_copy(p, part, work, tag, temps)             # [slowmo] an exporter built before out_fps
        else:
            _run_ffmpeg(p, luts, work, part, counter, t0, progress, cancel)
        if progress:
            progress({'stage': 'checking', 'frames_done': p.frames, 'frames_total': p.frames, 'fps': 0.0, 'seconds_left': 0.5, 'engine': p.engine})
        # one set of checks: a caller that checks the finished file itself (export.py's verify) turns these off
        checks = verify(part, p) if p.options.get('verify', True) else {'pass': True, 'fail': [], 'skipped': True}
        if _is_cancelled(cancel):
            raise Cancelled()
        if not checks['pass']:
            raise ExportError('the export failed its checks: ' + '; '.join(checks['fail']))
        os.replace(part, out)
    except BaseException:
        for f in temps:
            if os.path.exists(f):
                os.remove(f)
        raise
    if not p.partial:
        st = os.stat(p.source)
        os.utime(out, (st.st_atime, st.st_mtime))          # the file sorts with the shoot
    el = time.time() - t0
    size = os.path.getsize(out)
    res = {'out': out, 'engine': p.engine, 'frames': p.frames, 'duration_s': round(p.duration_s, 3), 'seconds': round(el, 2),
           'realtime': round(p.duration_s / el, 3), 'bytes': size, 'mbps': round(size * 8 / max(getattr(p, 'out_duration_s', p.duration_s), 1e-3) / 1e6, 1),
           'checks': checks, 'estimate': p.estimate, 'reasons': p.reasons, 'kind': p.kind, 'quality': p.quality, 'fast_encode': p.fast_encode}
    if getattr(p, 'out_fps', None) is not None:                     # [slowmo]
        res.update(out_fps='%d/%d' % (p.out_fps.numerator, p.out_fps.denominator), out_duration_s=round(p.out_duration_s, 3), retime=p.retime)
    res['segments_reused'] = getattr(p, 'reused_segments', 0)
    res['segments_total'] = res['segments_reused'] + getattr(p, 'rendered_segments', 0)
    if p.engine == 'metal' and p.options.get('size_book', True):
        record_size(p, out)
    # an export made (partly) of pre-rendered segments says nothing about the speed of rendering
    if p.options.get('record', True) and not res['segments_reused']:
        SpeedBook(p.options.get('speed_book')).add(res, p)
    return res


def default_work():
    """Scratch for LUTs, configs and the picture-only temp files: a cache folder, never the artist's export folder."""
    return os.environ.get('KDL_EXPORT_WORK') or _userhome('~/Library/Caches/kdenlive/agentic/fastexport')


def _same_file(a, b):
    if os.path.realpath(a) == os.path.realpath(b):
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _clear_stale(work, tag, part):
    """Leftovers of an earlier run of the same output that was killed (app quit, crash)."""
    for f in [part] + [os.path.join(work, n) for n in os.listdir(work) if n.startswith(tag + '.')]:
        try:
            os.remove(f)
        except OSError:
            pass


def _run_ffmpeg(p, luts, work, part, counter, t0, progress, cancel):
    graph = _ffmpeg_graph(p, luts, work)
    cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-nostats', '-progress', 'pipe:1', '-y', '-filter_threads', '4']
    if p.partial:
        cmd += ['-ss', '%.4f' % p.ss, '-t', '%.4f' % p.t]
    cmd += (['-noautorotate'] if getattr(p, 'ignore_rotation', False) else []) + ['-i', p.source, '-filter_complex', graph, '-map', '[v]', '-map', '0:a:0?',
            '-c:v', 'hevc_videotoolbox', '-profile:v', 'main10', '-q:v', str(p.quality), '-tag:v', 'hvc1']
    if p.fast_encode:
        cmd += ['-prio_speed', '1']
    cmd += ['-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv',
            '-fps_mode', 'passthrough', '-c:a', 'copy', '-map_metadata', '0', '-movflags', '+faststart+write_colr', part]
    cmd = _ffmpeg_sound_and_rate(p, cmd)                            # [slowmo]
    pr = _popen(cmd, counter, 0, 'ffmpeg')
    bad = _watch([pr], counter, p.frames, t0, p, progress, cancel)
    if bad is not None:
        raise ExportError('the ffmpeg chain failed:\n' + _err_text(bad))
    _picture_done(p, progress, t0)


def _run_metal(p, luts, work, name, part, temps, counter, t0, progress, cancel):
    base = metal_config(p, luts)
    if _cache_ok(p):
        vids = _render_segments(p, base, cache_dir(p), counter, t0, progress, cancel, workers=int(p.options.get('parallel', 2)))
        if progress:
            progress({'stage': 'finishing', 'frames_done': p.frames, 'frames_total': p.frames, 'fps': 0.0, 'seconds_left': 2.0, 'engine': p.engine})
        _join(p, vids, work, name, part, temps, cancel)
        _evict(os.path.dirname(cache_dir(p)), float(p.options.get('cache_gb', CACHE_GB)))
        return
    nseg = max(1, int(p.options.get('parallel', 2))) if p.duration_s >= float(p.options.get('split_min', 20.0)) else 1
    nfr = p.frames
    f0 = math.ceil(p.ss * p.fps - 1e-6)
    fps = float(p.fps)
    # split long pieces on the 12-frame GOP grid, half a frame before a frame (same frames as unsplit, notebook E5c)
    borders = [float((f0 + 12 * round(k * nfr / nseg / 12) - 0.5) / fps) for k in range(nseg + 1)]
    borders[0] = p.ss
    borders[-1] = p.ss + p.duration_s + 0.5 / fps
    vids, procs = [], []
    counter[:] = [0] * nseg
    for k in range(nseg):
        cfg = _set_out(base, os.path.join(work, '%s.v%d.mov' % (name, k)))
        if nseg > 1:
            cfg['seg'] = [borders[k], borders[k + 1]]
        cfgp = os.path.join(work, '%s.%d.json' % (name, k))
        with open(cfgp, 'w') as f:
            json.dump(cfg, f)
        vids.append(cfg['out'])
        temps += [cfg['out'], cfgp]
    acquired = []

    def start(k):
        SESSIONS.acquire()
        acquired.append(k)
        cfgp = os.path.join(work, '%s.%d.json' % (name, k))
        return _popen([p.tool, cfgp], counter, k, 'metal')

    try:
        procs = [start(k) for k in range(nseg)]
        bad = _watch(procs, counter, nfr, t0, p, progress, cancel)
        if bad is None:
            counter[:] = [nfr] + [0] * (nseg - 1)
            _picture_done(p, progress, t0)
    finally:
        for _ in acquired:
            SESSIONS.release()
    if bad is not None:
        raise ExportError('the native exporter failed:\n' + _err_text(bad))
    if progress:
        progress({'stage': 'finishing', 'frames_done': nfr, 'frames_total': nfr, 'fps': 0.0, 'seconds_left': 1.0, 'engine': p.engine})
    _join(p, vids, work, name, part, temps, cancel)


def _join(p, vids, work, name, part, temps, cancel):
    """picture file(s) (stream copy, concat demuxer: every piece starts on a keyframe) + the camera sound + metadata"""
    nfr = p.frames
    if len(vids) > 1:
        lst = os.path.join(work, '%s.concat.txt' % name)
        with open(lst, 'w') as f:
            f.write(''.join("file '%s'\n" % v.replace("'", "'\\''") for v in vids))
        temps.append(lst)
        vin = ['-f', 'concat', '-safe', '0', '-i', lst]
    else:
        vin = ['-i', vids[0]]
    cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-y'] + vin
    if p.partial:
        cmd += ['-ss', '%.4f' % p.ss, '-t', '%.4f' % p.t]
    acodec = ['-c:a', 'aac', '-b:a', str(p.audio_bitrate)] if p.audio_mode == 'aac' else []
    asrc = p.source
    if acodec and _cache_ok(p) and p.info['audio']:
        asrc, acodec = _aac_conform(p), []          # the clip's AAC sound, made once (pre-render) and stream-copied
    # faststart only for small deliverables: for a multi-GB master it rewrites the whole file a second time
    fast = '+faststart' if p.options.get('faststart', p.out_size != p.canvas) else ''
    cmd += ['-i', asrc] if asrc != p.source else []
    cmd += ['-i', p.source, '-map', '0:v', '-map', '1:a:0?', '-c', 'copy'] + acodec + ['-tag:v', 'hvc1',
            '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv',
            '-map_metadata', str(len(cmd_inputs(cmd))), '-map_metadata:s:v', '%d:s:v:0' % (len(cmd_inputs(cmd)))] + \
        (['-map_metadata:s:a', '%d:s:a:0' % (len(cmd_inputs(cmd)))] if p.info['audio'] else []) + [
            '-movflags', fast + '+write_colr', part]
    cmd = _join_sound_and_rate(p, cmd, vids)                        # [slowmo]
    pr = _popen(cmd, [0], 0, '')
    bad = _watch([pr], [nfr], nfr, time.time(), p, None, cancel)
    for f in temps[1:]:
        if os.path.exists(f):
            os.remove(f)
    if bad is not None:
        raise ExportError('joining the sound failed:\n' + _err_text(bad))


def cmd_inputs(cmd):
    return [x for i, x in enumerate(cmd) if i and cmd[i - 1] == '-i']


def _aac_conform(p):
    """the whole clip's sound as AAC at p.audio_bitrate, made once per clip and kept with its pre-render segments"""
    cdir = cache_dir(p)
    os.makedirs(cdir, exist_ok=True)
    path = os.path.join(cdir, 'sound-aac-%d.m4a' % p.audio_bitrate)
    if not os.path.exists(path):
        tmp = path + '.tmp.m4a'
        r = subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', p.source, '-map', '0:a:0', '-c:a', 'aac',
                            '-b:a', str(p.audio_bitrate), tmp], capture_output=True, text=True)
        if r.returncode != 0:
            raise ExportError('making the AAC sound failed: ' + r.stderr[-500:])
        os.replace(tmp, path)
    os.utime(path)
    return path


# ------------------------------------------------------------------------------------------- [slowmo] output rate
# Slow motion (README 34): the frames of a fast take played at the film's rate. Every helper here is new and only acts
# when the plan has an out_fps, a sound_file or audio 'none'; a plan without them takes exactly the old path.

def parse_rate(v):
    """'24000/1001', '23.976', 23.976, Fraction or [num, den] -> Fraction (23.976 / 29.97 / 59.94 -> the NTSC rationals)"""
    if v is None or v == '':
        return None
    if isinstance(v, (list, tuple)):
        return Fraction(int(v[0]), int(v[1]))
    if isinstance(v, Fraction):
        return v
    if isinstance(v, str) and '/' in v:
        return Fraction(v)
    f = float(v)
    for r in (Fraction(24000, 1001), Fraction(30000, 1001), Fraction(60000, 1001), Fraction(120000, 1001)):
        if abs(f - float(r)) < 0.002:
            return r
    return Fraction(f).limit_denominator(1001)


def _plan_out_rate(p, o):
    p.out_fps = parse_rate(o.get('out_fps'))
    if p.out_fps is not None and p.out_fps == p.fps:
        p.out_fps = None                     # the same rate: nothing to do
    p.retime = None
    p.out_duration_s = p.frames / float(p.out_fps or p.fps)
    p.sound_file = os.path.abspath(o['sound_file']) if o.get('sound_file') else None
    if p.audio_mode not in ('copy', 'aac', 'none'):
        raise ExportError('unknown sound choice %r' % p.audio_mode)
    if p.out_fps is not None and p.audio_mode != 'none' and not p.sound_file:
        raise ExportError('a slowed picture needs a slowed sound (sound_file) or no sound (audio none): the camera sound would end early')
    if p.out_fps is not None and p.options.get('size_probe') is True:
        p.options = dict(p.options, size_probe=False)    # pieces at the source rate would not stand for this file


_TOOL_HAS = {}


def tool_has(tool, word):
    """the exporter binary can do this (gradeexport --caps; a build from before --caps can do none of the new things)"""
    if not tool:
        return False
    try:
        st = os.stat(tool)
    except OSError:
        return False
    k = (tool, st.st_size, int(st.st_mtime))
    if k not in _TOOL_HAS:
        try:
            r = subprocess.run([tool, '--caps'], capture_output=True, text=True, timeout=20)
            _TOOL_HAS[k] = json.loads(r.stdout.strip().splitlines()[-1]).get('caps', []) if r.returncode == 0 and r.stdout.strip() else []
        except (OSError, ValueError, subprocess.SubprocessError, IndexError):
            _TOOL_HAS[k] = []
    return word in _TOOL_HAS[k]


def _sound_args(p, idx):
    """map and codec of the output's sound: none, a prepared file (input idx) or the camera's (as before)"""
    if p.audio_mode == 'none':
        return ['-an']
    codec = ['-c:a', 'aac', '-b:a', str(p.audio_bitrate)] if p.audio_mode == 'aac' else ['-c:a', 'copy']
    return ['-map', '%d:a:0' % idx] + codec


def _ffmpeg_sound_and_rate(p, cmd):
    if getattr(p, 'out_fps', None) is None and p.audio_mode != 'none' and not getattr(p, 'sound_file', None):
        return cmd
    cmd = list(cmd)
    i = cmd.index('0:a:0?')
    del cmd[i - 1:i + 1]                      # the camera sound's map
    j = cmd.index('-c:a')
    del cmd[j:j + 2]
    extra_in = []
    if getattr(p, 'sound_file', None) and p.audio_mode != 'none':
        k = cmd.index('-i') + 2
        cmd[k:k] = ['-i', p.sound_file]
        extra_in = _sound_args(p, 1)
    else:
        extra_in = ['-an']
    o = cmd.index('-map_metadata')
    rate = ['-r', '%d/%d' % (p.out_fps.numerator, p.out_fps.denominator)] if getattr(p, 'out_fps', None) is not None else []
    return cmd[:o] + extra_in + rate + cmd[o:]


def _join_sound_and_rate(p, cmd, vids):
    """the join's command with a prepared sound or none in place of the camera's"""
    if p.audio_mode != 'none' and not getattr(p, 'sound_file', None):
        return cmd
    cmd = list(cmd)
    ins = cmd_inputs(cmd)
    last = len(ins) - 1                       # the camera file: metadata only from here on
    a = cmd.index('1:a:0?') if '1:a:0?' in cmd else None
    if a is not None:
        del cmd[a - 1:a + 1]
    if '-c:a' in cmd:
        j = cmd.index('-c:a')
        del cmd[j:j + 4 if cmd[j + 1] == 'aac' else j + 2]
    if '-map_metadata:s:a' in cmd:
        j = cmd.index('-map_metadata:s:a')
        del cmd[j:j + 2]
    # the camera's AAC conform input (when present) is not used
    if p.audio_mode == 'none':
        add_in, snd = [], ['-an']
    else:
        add_in, snd = ['-i', p.sound_file], _sound_args(p, last + 1)
    k = max(i for i, x in enumerate(cmd) if x == '-i') + 2
    cmd[k:k] = add_in
    o = cmd.index('-tag:v')
    return cmd[:o] + snd + cmd[o:]


def _retime_copy(p, part, work, tag, temps):
    """[slowmo] the old exporter's file (frames at the source rate) shown at out_fps: the same compressed frames,
    re-timed by stream copy (no re-encode)"""
    tmp = os.path.join(work, '%s.retime.mov' % tag)
    temps.append(tmp)
    scale = float(p.fps / p.out_fps)
    # the picture scaled in time; the sound (prepared, already the slowed length) taken from the same file unscaled
    cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-itsscale', '%.9f' % scale, '-i', part, '-i', part,
           '-map', '0:v:0', '-map', '1:a:0?', '-c', 'copy', '-video_track_timescale', str(p.out_fps.numerator), '-tag:v', 'hvc1',
           '-map_metadata', '0', '-movflags', '+write_colr', tmp]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise ExportError('re-timing the picture failed: ' + r.stderr[-500:])
    os.replace(tmp, part)


def _verify_slowmo(p, probe_json, a, fail):
    """the checks a slowed / silent / re-sounded output needs instead of 'the camera sound is identical'; True when it
    took over the sound check"""
    slow = getattr(p, 'out_fps', None) is not None
    if not slow and p.audio_mode != 'none' and not getattr(p, 'sound_file', None):
        return False
    r = subprocess.run([FFPROBE, '-v', 'error', '-show_entries', 'stream=codec_type,r_frame_rate,duration:format=duration', '-of', 'json', p._verify_path],
                       capture_output=True, text=True) if getattr(p, '_verify_path', None) else None
    st = json.loads(r.stdout or '{}').get('streams', []) if r else []
    v = next((s for s in st if s.get('codec_type') == 'video'), {})
    if slow and v and Fraction(v.get('r_frame_rate') or '0/1') != p.out_fps:
        fail.append('the picture plays at %s, expected %d/%d' % (v.get('r_frame_rate'), p.out_fps.numerator, p.out_fps.denominator))
    if p.audio_mode == 'none':
        if a is not None:
            fail.append('a sound track is present, none was asked for')
        return True
    if a is None:
        fail.append('the sound is missing')
        return True
    aa = next((s for s in st if s.get('codec_type') == 'audio'), {})
    vd, ad = float(v.get('duration') or 0), float(aa.get('duration') or 0)
    if vd and ad and abs(vd - ad) > 1.0 / float(p.out_fps or p.fps):
        fail.append('the sound is %.3f s, the picture %.3f s: more than a frame apart' % (ad, vd))
    return True


# ------------------------------------------------------------------------------------ pre-render (segment cache)
# [exportspeed2] The picture of a whole-clip export is made of independent segments of SEG_FRAMES frames on a fixed
# grid of the camera file (a multiple of the camera's 24-frame keyframe interval and of the 12-frame GOP: every segment
# starts on a keyframe, so joined segments are the same frames as one long encode). Each segment file is keyed by a
# hash of everything that changes its picture or its bits: the tool and kernel files, the camera file (path, size,
# mtime), the LUT files' contents, the look / encoder parameters, the white-balance weights of that segment's frames,
# the output size and bit rate. prerender() fills the cache in the background; an export then renders only the
# missing segments and joins (stream copy). A change of a white-balance / exposure node re-renders only the segments
# whose weights changed; a look change (new LUT) re-renders all.
SEG_FRAMES = 240
RUN_SEGMENTS = 12          # segments rendered by one encoder session in one go (~2 min of film at 4K)
CACHE_GB = 20.0


def default_cache():
    return os.environ.get('KDL_PRERENDER') or _userhome('~/Library/Caches/kdenlive/agentic/prerender')


def _cache_ok(p):
    return p.engine == 'metal' and not p.partial and p.options.get('cache', True) is not False and getattr(p, 'out_fps', None) is None


def cache_dir(p):
    st = os.stat(p.source)
    clip = hashlib.sha1(('%s|%d|%d' % (os.path.realpath(p.source), st.st_size, int(st.st_mtime))).encode()).hexdigest()[:12]
    return os.path.join(os.path.abspath(p.options.get('cache_dir') or default_cache()), '%s-%s' % (
        re.sub(r'[^A-Za-z0-9_-]', '_', os.path.splitext(os.path.basename(p.source))[0]), clip))


_FILE_SHA = {}


def _file_sha(path):
    st = os.stat(path)
    k = (path, st.st_size, st.st_mtime)
    if k not in _FILE_SHA:
        h = hashlib.sha1()
        with open(path, 'rb') as f:
            for b in iter(lambda: f.read(1 << 20), b''):
                h.update(b)
        _FILE_SHA[k] = h.hexdigest()
    return _FILE_SHA[k]


def segments(p):
    """[(first frame, end frame)] of the whole clip on the fixed grid"""
    n, k = p.frames, int(p.options.get('segment_frames') or SEG_FRAMES)
    if k % 24:
        raise ExportError('segment_frames must be a multiple of 24 (the keyframe / GOP grid)')
    return [(a, min(a + k, n)) for a in range(0, n, k)]


def _seg_key(p, base, a, b):
    tool_dir = os.path.dirname(p.tool)
    fixed = {k: v for k, v in base.items() if k not in ('src', 'out', 'seg', 'weights', 'luts', 'ss', 't', 'stab', 'gains')}
    rec = {'tool': _file_sha(p.tool), 'kernels': _file_sha(os.path.join(tool_dir, 'Kernels.metal')),
           'luts': [_file_sha(x) for x in base['luts']], 'cfg': fixed, 'range': [a, b],
           'weights': base['weights'][a:b] if base.get('weights') else None, 'v': 1}
    if base.get('gains'):
        rec['gains'] = base['gains'][a:b]
    if base.get('stab'):     # [steadyrender] only this segment's frames of the track: a changed passage re-renders alone
        st = base['stab']
        rec['stab'] = st['frames'][a - st['first']:b - st['first']]
    return hashlib.sha1(json.dumps(rec, sort_keys=True, default=str).encode()).hexdigest()[:20]


def _on_battery():
    if os.environ.get('KDL_PRERENDER_IGNORE_BATTERY'):
        return False            # checks on a laptop away from mains: the background work is tested, not the power rule
    try:
        return 'Battery Power' in subprocess.run(['/usr/bin/pmset', '-g', 'batt'], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False


def _render_segments(p, base, cdir, counter, t0, progress, cancel, workers=2, background=False, pause=None, segs=None, total=None):
    """Render the missing segments (several encoder sessions pull from one queue); returns all segment paths in order.
    background: low priority (taskpolicy -b: background QoS, the GPU / media engines yield to the app), stops between
    segments on battery or when pause() says the artist is working."""
    os.makedirs(cdir, exist_ok=True)
    fps = float(p.fps)
    segs = segs if segs is not None else segments(p)     # [cutexport] any consecutive frame ranges of the clip
    paths, todo = [], []
    for i, (a, b) in enumerate(segs):
        path = os.path.join(cdir, '%06d-%06d-%s.mov' % (a, b, _seg_key(p, base, a, b)))
        paths.append(path)
        if os.path.exists(path):
            os.utime(path)                      # recently used (eviction is least recently used first)
        else:
            todo.append((i, a, b, path))
    done_frames = sum(b - a for a, b in segs) - sum(b - a for _, a, b, _ in todo)
    p.reused_segments, p.rendered_segments = len(segs) - len(todo), len(todo)
    # contiguous runs of missing segments, at most RUN_SEGMENTS each: one gradeexport process renders a run, writing
    # one file per segment (no per-segment process start-up: notebook X5)
    # foreground: as few runs as there are workers (an export with nothing cached = the uncached export's two halves);
    # background: short runs, so that a stop loses little
    per = RUN_SEGMENTS if background else max(1, math.ceil(len(todo) / max(1, workers)))
    runs = []
    for item in todo:
        if runs and runs[-1][-1][0] == item[0] - 1 and len(runs[-1]) < per:
            runs[-1].append(item)
        else:
            runs.append([item])
    counter[:] = [done_frames] + [0] * len(runs)
    q = list(runs)
    lock = threading.Lock()
    errors, procs = [], []

    def worker():
        while True:
            with lock:
                if not q or errors or _is_cancelled(cancel):
                    return
                if background and (_on_battery() or (pause and pause())):
                    return
                run_ = q.pop(0)
            a, b = run_[0][1], run_[-1][2]
            tmps = [x[3] + '.%d.tmp.mov' % os.getpid() for x in run_]
            cfg = _set_out(base, tmps[0])
            key = 'out2' if cfg.get('out2') else 'out'
            # one encoder pipeline for the run, one file per segment (switched between frames, gradeexport "parts")
            cfg['parts'] = [{'frames': x[2] - x[1], key: t} for x, t in zip(run_, tmps)]
            cfg['seg'] = [max((a - 0.5) / fps, 0.0), (b - 0.5) / fps if b < p.frames else (b + 0.5) / fps]
            cfgp = tmps[0] + '.json'
            with open(cfgp, 'w') as f:
                json.dump(cfg, f)
            cmd = ([] if not background else ['/usr/sbin/taskpolicy', '-b']) + [p.tool, cfgp]
            k = 1 + runs.index(run_)
            pr = _popen(cmd, counter, k, 'metal')
            with lock:
                procs.append(pr)
            pr.wait()
            time.sleep(0.05)
            os.remove(cfgp)
            summ = next((json.loads(x) for x in reversed(pr._lines) if x.startswith('{"frames"')), {})
            ok = pr.returncode == 0 and summ.get('frames') == b - a and all(os.path.exists(t) for t in tmps)
            # every segment file must hold exactly its frames (cheap: packet count from the index)
            ok = ok and all(_frames_of(t) == x[2] - x[1] for x, t in zip(run_, tmps))
            if ok:
                for x, t in zip(run_, tmps):
                    os.replace(t, x[3])
            for t in tmps:
                if os.path.exists(t):
                    os.remove(t)
            if ok:
                counter[k] = b - a
            else:
                if not _is_cancelled(cancel):
                    with lock:
                        errors.append(_err_text(pr) or 'segments %d..%d: wrong frame count' % (a, b))
                return

    ths = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, min(workers, len(runs))))]
    for t in ths:
        t.start()
    last = 0.0
    while any(t.is_alive() for t in ths):
        if _is_cancelled(cancel):
            for pr in list(procs):
                if pr.poll() is None:
                    pr.terminate()
        now = time.time()
        if progress and now - last >= 0.25:
            tot = total or p.frames
            done = min(sum(counter), tot)
            el = max(now - t0, 1e-3)
            rate = (done - done_frames) / el
            left = (tot - done) / rate + 1.0 if rate > 0 else p.estimate['seconds']
            progress({'stage': 'picture', 'frames_done': done, 'frames_total': tot, 'fps': round(rate, 1),
                      'seconds_left': round(max(left, 0.0), 1), 'engine': p.engine, 'segments_reused': len(segs) - len(todo)})
            last = now
        time.sleep(0.05)
    if _is_cancelled(cancel):
        raise Cancelled()
    if errors:
        raise ExportError('the native exporter failed:\n' + errors[0])
    if not all(os.path.exists(x) for x in paths):
        raise Cancelled()                       # background run stopped (battery / artist working)
    return paths


def _frames_of(path):
    r = subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=nb_frames',   # from the index
                        '-of', 'csv=p=0', path], capture_output=True, text=True)
    try:
        return int(r.stdout.strip())
    except ValueError:
        return -1


def _evict(root, budget_gb):
    """Least recently used segment files go first until the cache is under budget_gb; also never let it eat the
    last 20 GB of the disk."""
    if not os.path.isdir(root):
        return
    files = []
    for d, _, ns in os.walk(root):
        for n in ns:
            f = os.path.join(d, n)
            if n.endswith('.tmp.mov'):
                continue
            st = os.stat(f)
            files.append((st.st_mtime, st.st_size, f))
    total = sum(x[1] for x in files)
    free = shutil.disk_usage(root).free
    limit = min(budget_gb * 1e9, total + max(free - 20e9, 0))
    for mt, size, f in sorted(files):
        if total <= limit:
            break
        os.remove(f)
        total -= size


def prerender(p, progress=None, cancel=None, workers=2, pause=None):
    """Fill the segment cache for plan p (whole clip, metal engine) at low priority. Returns
    {'segments', 'rendered', 'reused', 'seconds', 'complete'}. Safe to stop at any time (cancel / battery / pause):
    finished segments stay, a half-made one is removed."""
    if not _cache_ok(p):
        raise ExportError('only whole-clip exports on the native exporter can be pre-rendered')
    work = p.work or default_work()
    os.makedirs(os.path.join(work, 'luts'), exist_ok=True)
    luts = _bake(p, work, {})
    base = metal_config(p, luts)
    cdir = cache_dir(p)
    t0 = time.time()
    before = [s for s in segments(p)]
    have0 = sum(1 for a, b in before if os.path.exists(os.path.join(cdir, '%06d-%06d-%s.mov' % (a, b, _seg_key(p, base, a, b)))))
    complete = True
    try:
        if p.audio_mode == 'aac' and p.info['audio']:
            _aac_conform(p)
        _render_segments(p, base, cdir, [0], t0, progress, cancel, workers=workers, background=True, pause=pause)
    except Cancelled:
        complete = False
    _evict(os.path.dirname(cdir), float(p.options.get('cache_gb', CACHE_GB)))
    have1 = sum(1 for a, b in before if os.path.exists(os.path.join(cdir, '%06d-%06d-%s.mov' % (a, b, _seg_key(p, base, a, b)))))
    return {'segments': len(before), 'reused': have0, 'rendered': have1 - have0, 'seconds': round(time.time() - t0, 2),
            'complete': complete and have1 == len(before), 'cache': cdir}


# ------------------------------------------------------------------------------------------ quick size estimate
# [exportspeed2] "how big will it be" in seconds, per film, look, size, quality / bit rate and sound choice:
# encode PIECES short pieces spread over the clip with the real exporter at the asked setting, and scale each to the
# slice of the clip it stands for by the CAMERA file's own bits in that slice (the source bit rate is a free, exact
# complexity scan: read from the MP4 sample-size table, no decoding). Results go to a per-film size book next to the
# pre-render cache: the same question again is instant, and real exports record their actual size against the
# estimate so later estimates of that film are corrected.
SIZE_PIECES, SIZE_PIECE_FRAMES = 8, 72
SIZE_PROBE_PIECES, SIZE_PROBE_FRAMES = 3, 24     # the quick probe behind every plan's size (about 1 s for 4K)


def _size_key(p, base):
    fixed = {k: v for k, v in base.items() if k not in ('src', 'out', 'seg', 'weights', 'luts', 'ss', 't', 'gains')}
    fixed['gains'] = hashlib.sha1(json.dumps(base.get('gains')).encode()).hexdigest() if base.get('gains') else None
    st = os.stat(p.source)
    rec = {'src': [os.path.realpath(p.source), st.st_size, int(st.st_mtime)], 'luts': [_file_sha(x) for x in base['luts']],
           'cfg': fixed, 'weights': hashlib.sha1(json.dumps(base.get('weights')).encode()).hexdigest(), 'ss': p.ss, 't': p.t}
    return hashlib.sha1(json.dumps(rec, sort_keys=True, default=str).encode()).hexdigest()[:20]


class SizeBook:
    """per film: {key: {'video_bytes', 'low', 'high', 'when', 'actual'?}} and the film's correction factor"""

    def __init__(self, p):
        self.path = os.path.join(cache_dir(p), 'sizebook.json')

    def load(self):
        try:
            with open(self.path) as f:
                d = json.load(f)
            return d if isinstance(d, dict) and isinstance(d.get('entries'), dict) else {'entries': {}}
        except (OSError, ValueError):
            return {'entries': {}}

    def save(self, d):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + '.tmp%d' % os.getpid()
        with open(tmp, 'w') as f:
            json.dump(d, f, indent=0)
        os.replace(tmp, self.path)

    def correction(self, d):
        r = [e['actual'] / e['est_raw'] for e in d['entries'].values() if e.get('actual') and e.get('est_raw')]
        return float(np.median(r)) if r else 1.0, len(r)


def _audio_bytes(p):
    if not p.info['audio'] or p.audio_mode == 'none':               # [slowmo]
        return 0
    if p.audio_mode == 'aac':
        return int(p.audio_bitrate * p.duration_s / 8)
    return int((p.info['audio'].get('bps') or 0) * p.duration_s / 8)


def estimate_size(p, pieces=None, piece_frames=None, workers=2, cancel=None):
    """Projected file size of plan p in seconds (Metal engine). Returns {'bytes', 'bytes_low', 'bytes_high',
    'video_bytes', 'audio_bytes', 'basis', 'seconds' (cost of this estimate), 'pieces'}."""
    t0 = time.time()
    work = p.work or default_work()
    os.makedirs(os.path.join(work, 'luts'), exist_ok=True)
    luts = _bake(p, work, {})
    base = metal_config(p, luts)
    if p.partial:
        base = dict(base)
    key = _size_key(p, base)
    book = SizeBook(p)
    d = book.load()
    aud = _audio_bytes(p)
    e = d['entries'].get(key)
    k = int(pieces or SIZE_PIECES)
    if e and not e.get('actual') and int(e.get('pieces') or SIZE_PIECES) < min(k, max(1, p.frames // int(piece_frames or SIZE_PIECE_FRAMES))):
        e = None        # a quicker probe's figure (fewer pieces) does not stand for a fuller measurement: measured again
    if e and e.get('actual'):
        v = e['actual']
        return {'bytes': v + aud, 'bytes_low': v + aud, 'bytes_high': v + aud, 'video_bytes': v, 'audio_bytes': aud,
                'basis': 'measured export', 'seconds': round(time.time() - t0, 2), 'pieces': 0}
    corr, ncorr = book.correction(d)
    if e and e.get('est_raw'):
        v = e['est_raw'] * corr
        lo, hi = e['low'] * corr, e['high'] * corr
        return {'bytes': int(v + aud), 'bytes_low': int(lo + aud), 'bytes_high': int(hi + aud), 'video_bytes': int(v),
                'audio_bytes': aud, 'basis': 'size book', 'seconds': round(time.time() - t0, 2), 'pieces': 0}
    fps = float(p.fps)
    f0 = math.ceil(p.ss * fps - 1e-6)
    n = p.frames
    src = np.ones(n)
    pf = int(piece_frames or SIZE_PIECE_FRAMES)
    k = max(1, min(k, n // pf))
    # piece i: centre of slice i, on the 24-frame keyframe grid of the camera file
    jobs = []
    for i in range(k):
        s0, s1 = i * n // k, (i + 1) * n // k
        a = f0 + max(s0, min(s1 - pf, ((s0 + s1) // 2 - pf // 2 + f0) // 24 * 24 - f0))
        a = max(a, f0)
        jobs.append((i, s0, s1, a, min(a + pf, f0 + n)))
    out_b = {}
    lock = threading.Lock()
    q = list(jobs)
    cdir = os.path.join(work, 'sizeprobe')
    os.makedirs(cdir, exist_ok=True)

    def worker():
        while True:
            with lock:
                if not q or _is_cancelled(cancel):
                    return
                i, s0, s1, a, b = q.pop(0)
            tmp = os.path.join(cdir, '%s.%d.mov' % (key, i))
            cfg = _set_out(base, tmp)
            ss0 = f0 / fps
            cfg['seg'] = [max((a - 0.5) / fps, ss0), (b - 0.5) / fps]
            cfgp = tmp + '.json'
            with open(cfgp, 'w') as f:
                json.dump(cfg, f)
            r = subprocess.run([p.tool, cfgp], capture_output=True, text=True)
            os.remove(cfgp)
            if r.returncode == 0:
                r2 = subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'packet=size', '-of', 'csv=p=0', tmp],
                                    capture_output=True, text=True)
                pk = [int(x) for x in r2.stdout.split()]
                with lock:
                    out_b[i] = (sum(pk), len(pk))
            if os.path.exists(tmp):
                os.remove(tmp)

    ths = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, workers))]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    if _is_cancelled(cancel):
        raise Cancelled()
    if len(out_b) < k:
        raise ExportError('the size probe failed')
    # each piece: output bytes per frame, applied to the frames of the slice it stands for
    ratios, slices = [], []
    for i, s0, s1, a, b in jobs:
        ob, nf = out_b[i]
        sb = float(src[a - f0:a - f0 + nf].sum())
        ratios.append(ob / max(sb, 1.0))
        slices.append(float(src[s0:s1].sum()))
    ratios, slices = np.array(ratios), np.array(slices)
    raw = float((ratios * slices).sum())
    # spread: the ratio varies between pieces; the total's uncertainty is that of a mean over k pieces (+ 3 % model)
    rel = float(np.std(ratios) / np.mean(ratios) / math.sqrt(k)) if k > 1 else 0.25
    rel = min(max(2 * rel, 0.0) + 0.03, 0.5)
    d['entries'][key] = {'est_raw': raw, 'low': raw * (1 - rel), 'high': raw * (1 + rel), 'when': time.strftime('%Y-%m-%dT%H:%M:%S'),
                         'size': list(p.out_size), 'quality': p.quality, 'bitrate': p.bitrate, 'kind': p.kind, 'pieces': k}
    book.save(d)
    v, lo, hi = raw * corr, raw * (1 - rel) * corr, raw * (1 + rel) * corr
    return {'bytes': int(v + aud), 'bytes_low': int(lo + aud), 'bytes_high': int(hi + aud), 'video_bytes': int(v), 'audio_bytes': aud,
            'basis': 'pieces' + (' (corrected by %d export%s of this film)' % (ncorr, '' if ncorr == 1 else 's') if ncorr else ''),
            'seconds': round(time.time() - t0, 2), 'pieces': k}


def mov_sample_sizes(path):
    """the video sample sizes of a one-track .mov / .mp4 (its stsz box), without starting ffprobe (a size ladder reads
    dozens of short files); None when the box is not found"""
    import struct
    with open(path, 'rb') as f:
        data = f.read()
    i = data.rfind(b'stsz')
    if i < 4:
        return None
    fixed, count = struct.unpack('>II', data[i + 8:i + 16])
    if fixed:
        return [fixed] * count
    return list(struct.unpack('>%dI' % count, data[i + 16:i + 16 + 4 * count]))


LADDER_SAME = ('quality', 'out2', 'primary', 'vt_props')     # what may differ between the plans of one ladder pass


def estimate_ladder(plans, pieces=None, piece_frames=None, workers=2, cancel=None, lead=0):
    """[sizecard] estimate_size for several plans of the same shot piece that differ only in picture quality and
    output size (a size card's ladder): each sample piece is decoded and graded ONCE and handed to one encoder per plan
    in the same pass (gradeexport "ladder"). Figures already in the film's size book are taken from it; the rest are
    measured together and written to the book exactly as estimate_size would. Returns one estimate per plan, in order
    (the same dict as estimate_size)."""
    t0 = time.time()
    out = [None] * len(plans)
    p0 = plans[0]
    work = p0.work or default_work()
    os.makedirs(os.path.join(work, 'luts'), exist_ok=True)
    luts = _bake(p0, work, {})
    bases = [metal_config(p, luts) for p in plans]
    strip = lambda c: {k: v for k, v in c.items() if k not in LADDER_SAME}  # noqa: E731
    book = SizeBook(p0)
    d = book.load()
    corr, ncorr = book.correction(d)
    k = int(pieces or SIZE_PIECES)
    pf = int(piece_frames or SIZE_PIECE_FRAMES)
    todo = []
    for j, p in enumerate(plans):
        if p.engine != 'metal' or p.partial != p0.partial or (p.ss, p.t, p.source) != (p0.ss, p0.t, p0.source) or strip(bases[j]) != strip(bases[0]):
            out[j] = estimate_size(p, pieces=pieces, piece_frames=piece_frames, workers=workers, cancel=cancel)
            continue
        key = _size_key(p, bases[j])
        aud = _audio_bytes(p)
        e = d['entries'].get(key)
        if e and not e.get('actual') and int(e.get('pieces') or SIZE_PIECES) < min(k, max(1, p.frames // pf)):
            e = None
        if e and e.get('actual'):
            v = e['actual']
            out[j] = {'bytes': v + aud, 'bytes_low': v + aud, 'bytes_high': v + aud, 'video_bytes': v, 'audio_bytes': aud,
                      'basis': 'measured export', 'seconds': 0.0, 'pieces': 0}
        elif e and e.get('est_raw'):
            v, lo, hi = e['est_raw'] * corr, e['low'] * corr, e['high'] * corr
            out[j] = {'bytes': int(v + aud), 'bytes_low': int(lo + aud), 'bytes_high': int(hi + aud), 'video_bytes': int(v),
                      'audio_bytes': aud, 'basis': 'size book', 'seconds': 0.0, 'pieces': 0}
        else:
            todo.append((j, key, aud))
    if not todo:
        return out
    fps = float(p0.fps)
    f0 = math.ceil(p0.ss * fps - 1e-6)
    n = p0.frames
    k = max(1, min(k, n // pf))
    jobs = []
    for i in range(k):
        s0, s1 = i * n // k, (i + 1) * n // k
        a = f0 + max(s0, min(s1 - pf, ((s0 + s1) // 2 - pf // 2 + f0) // 24 * 24 - f0))
        a = max(a, f0)
        jobs.append((i, s0, s1, a, min(a + pf, f0 + n)))
    cdir = os.path.join(work, 'sizeprobe')
    os.makedirs(cdir, exist_ok=True)
    tag = hashlib.sha1(('|'.join(x[1] for x in todo)).encode()).hexdigest()[:12]
    got = {}
    lock = threading.Lock()
    q = list(jobs)

    def worker():
        while True:
            with lock:
                if not q or _is_cancelled(cancel):
                    return
                i, s0, s1, a, b = q.pop(0)
            cfg = {kk: v for kk, v in bases[0].items() if kk not in ('out2',)}
            cfg.update(primary=False, out=os.path.join(cdir, '%s.%d.unused.mov' % (tag, i)),
                       seg=[max((a - 0.5) / fps, f0 / fps), (b - 0.5) / fps])
            paths = [os.path.join(cdir, '%s.%d.%d.mov' % (tag, i, j)) for j, _, _ in todo]
            cfg['ladder'] = [{'path': pth, 'width': int(plans[j].out_size[0]), 'height': int(plans[j].out_size[1]),
                              'quality': plans[j].quality / 100.0} for pth, (j, _, _) in zip(paths, todo)]
            cfgp = os.path.join(cdir, '%s.%d.json' % (tag, i))
            with open(cfgp, 'w') as f:
                json.dump(cfg, f)
            try:
                r = subprocess.run([p0.tool, cfgp], capture_output=True, text=True)
                if r.returncode == 0:
                    for jj, pth in enumerate(paths):
                        pk = mov_sample_sizes(pth)
                        if pk is None:
                            r2 = subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'packet=size', '-of', 'csv=p=0', pth],
                                                capture_output=True, text=True)
                            pk = [int(x) for x in r2.stdout.split()]
                        pk = pk[lead:] if len(pk) > lead else pk     # the encoder's first group, settling, left out
                        with lock:
                            got[(i, jj)] = (sum(pk), len(pk))
            finally:
                for pth in paths + [cfgp]:
                    if os.path.exists(pth):
                        os.remove(pth)

    ths = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, workers))]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    if _is_cancelled(cancel):
        raise Cancelled()
    if len(got) < k * len(todo):
        raise ExportError('the size probe failed')
    spent = round(time.time() - t0, 2)
    for jj, (j, key, aud) in enumerate(todo):
        p = plans[j]
        ratios, slices = [], []
        for i, s0, s1, a, b in jobs:
            ob, nf = got[(i, jj)]
            ratios.append(ob / max(float(nf), 1.0))
            slices.append(float(s1 - s0))
        ratios, slices = np.array(ratios), np.array(slices)
        raw = float((ratios * slices).sum())
        # spread: the pieces' variation as a standard error (measured against whole exports of 15 real shots: within
        # 1 to 9 % for one shot from 4 pieces, 3.5 to 9 % for the film, the encoder's figures vary a little between
        # runs), 1.5 x that + 5 %; one piece alone: 15 %
        rel = 1.5 * float(np.std(ratios) / np.mean(ratios) / math.sqrt(k)) if k > 1 else 0.10
        rel = min(max(rel, 0.0) + 0.05, 0.5)
        d['entries'][key] = {'est_raw': raw, 'low': raw * (1 - rel), 'high': raw * (1 + rel), 'when': time.strftime('%Y-%m-%dT%H:%M:%S'),
                             'size': list(p.out_size), 'quality': p.quality, 'bitrate': p.bitrate, 'kind': p.kind, 'pieces': k}
        v, lo, hi = raw * corr, raw * (1 - rel) * corr, raw * (1 + rel) * corr
        out[j] = {'bytes': int(v + aud), 'bytes_low': int(lo + aud), 'bytes_high': int(hi + aud), 'video_bytes': int(v), 'audio_bytes': aud,
                  'basis': 'pieces' + (' (corrected by %d export%s of this film)' % (ncorr, '' if ncorr == 1 else 's') if ncorr else ''),
                  'seconds': spent / len(todo), 'pieces': k}
    book.save(d)
    return out


def record_size(p, out_path):
    """after an export: its video bytes against the estimate (the size book learns)"""
    try:
        base = metal_config(p, _bake(p, p.work or default_work(), {}))
        key = _size_key(p, base)
        r = subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=bit_rate,duration',
                            '-of', 'json', out_path], capture_output=True, text=True)
        st = json.loads(r.stdout)['streams'][0]
        vb = int(int(st['bit_rate']) * float(st['duration']) / 8)
        book = SizeBook(p)
        d = book.load()
        d['entries'].setdefault(key, {})['actual'] = vb
        book.save(d)
    except (OSError, ValueError, KeyError, IndexError, ExportError):
        pass


# --------------------------------------------------------------------------------------------------------- verify

def _audio_md5(path):
    r = subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-i', path, '-map', '0:a:0', '-c:a', 'pcm_s32le', '-f', 'md5', '-'],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def verify(path, p):
    """The old exporter's checks: frame count, HEVC Main10 4:2:0 10-bit BT.709 video-range tags, and the camera sound
    identical to the source (whole clips; for a piece: present and the same codec)."""
    p._verify_path = path                                          # [slowmo] for _verify_slowmo
    r = subprocess.run([FFPROBE, '-v', 'error', '-count_packets', '-show_entries',
                        'stream=codec_type,codec_name,profile,pix_fmt,color_range,color_primaries,color_transfer,color_space,codec_tag_string,nb_read_packets,width,height',
                        '-of', 'json', path], capture_output=True, text=True)
    fail = []
    st = json.loads(r.stdout or '{}').get('streams', [])
    v = next((s for s in st if s.get('codec_type') == 'video'), {})
    a = next((s for s in st if s.get('codec_type') == 'audio'), None)
    frames = int(v.get('nb_read_packets') or 0)
    if frames != p.frames:
        fail.append('frames %d, expected %d' % (frames, p.frames))
    want = {'codec_name': 'hevc', 'profile': 'Main 10', 'pix_fmt': 'yuv420p10le', 'color_range': 'tv', 'color_primaries': 'bt709',
            'color_transfer': 'bt709', 'color_space': 'bt709', 'codec_tag_string': 'hvc1', 'width': p.out_size[0], 'height': p.out_size[1]}
    tags = {k: v.get(k) for k in want}
    bad = [k for k in want if tags[k] != want[k]]
    if bad:
        fail.append('tags ' + ', '.join('%s=%s' % (k, tags[k]) for k in bad))
    audio = None
    if _verify_slowmo(p, r.stdout, a, fail):                        # [slowmo] no sound / a prepared sound / the output rate
        pass
    elif p.info['audio']:
        if a is None:
            fail.append('the sound is missing')
        elif p.audio_mode == 'aac':
            if a.get('codec_name') != 'aac':
                fail.append('the sound is %s, expected aac' % a.get('codec_name'))
        elif not p.partial:
            audio = _audio_md5(path) == _audio_md5(p.source)
            if not audio:
                fail.append('the sound differs from the camera file')
        elif a.get('codec_name') != p.info['audio']['codec']:
            fail.append('the sound was re-encoded')
    return {'pass': not fail, 'fail': fail, 'frames': frames, 'tags': tags, 'audio_identical': audio}


# ------------------------------------------------------------------------------------------------ speed knowledge

def machine_id():
    def sc(k):
        try:
            return subprocess.run(['/usr/sbin/sysctl', '-n', k], capture_output=True, text=True).stdout.strip()
        except OSError:
            return ''
    return '%s (%s)' % (sc('machdep.cpu.brand_string') or 'unknown', sc('hw.model') or '?')


# Lab measurements of 2026-12-05 (_notes/exportspeed/NOTEBOOK.md), FX3 4K 10-bit 4:2:2 HEVC, M3 Max, wall time from
# start to the finished file. rate = video seconds per wall second after `overhead` seconds of start-up;
# low / high = the range seen (the machine was shared, load 5 to 115).
SEED_MACHINE = 'Apple M3 Max (Mac15,10)'
SEED_FORMAT = '3840x2160 hevc yuv422p10le'
SEEDS = [
    # engine, fast_encode, kinds ('*' any), rate, low, high, overhead s, source
    ('metal', True, 'fullglow', 3.4, 2.6, 4.0, 1.0, '2026-12-06: glow at full resolution, 4K, 2.2 to 2.8x with start-up'),
    ('metal', False, 'fullglow', 3.0, 2.4, 3.6, 1.0, 'as above, best encoder'),
    ('metal', True, '*', 6.0, 5.4, 6.4, 1.0, 'E9 30 s piece 5.66 to 6.41x; E13 with / without glow 5.5 to 5.8x'),
    ('metal', False, '*', 3.6, 3.2, 4.5, 1.0, 'E9 default encoder 3.41 to 3.57x; E12 6 s in 2.0 s, 10 s in 3.1 s'),
    ('ffmpeg', None, 'plain', 0.9, 0.6, 1.2, 1.5, 'E1 stage profile: decode + scale + LUT 5.3 s for 6 s'),
    ('ffmpeg', None, 'look', 0.45, 0.2, 0.55, 1.5, 'E0 / E12 glow + grain 0.2 to 0.52x'),
    ('ffmpeg', None, 'wb', 0.2, 0.09, 0.25, 1.5, 'E0 / E12 four white-balance nodes 0.09 to 0.22x'),
]
# output bit rate (Mb/s, video, 4K) by quality and grain. Grain is the big one (noise does not compress). Measured:
# notebook q82 46.7 (6 s) / 29.6 (30 s), q66 18.0; 2026-12-06 on a 6 s FX3 clip: no grain q70 15.5 / 17.1, q82 55.8;
# grain (warm-pastel) q70 80, q82 227.
SEED_MBPS = [  # (q0, q1), grain, mid, low, high
    ((80, 100), False, 50.0, 28.0, 70.0), ((75, 79), False, 30.0, 18.0, 50.0), ((65, 74), False, 17.0, 10.0, 30.0),
    ((1, 64), False, 10.0, 5.0, 20.0),
    ((80, 100), True, 200.0, 110.0, 260.0), ((75, 79), True, 130.0, 70.0, 200.0), ((65, 74), True, 80.0, 40.0, 120.0),
    ((1, 64), True, 40.0, 20.0, 70.0)]


# exports shorter than this are mostly start-up: they tell nothing about the rate or the bit rate (a 1-frame sample
# once widened every later range fifty-fold), so estimate() leaves them out; they are still recorded
MIN_SAMPLE_S = 2.0
# [denoise] size of a medium-denoised export against the same without (4K synthetic ISO 51200 night take, q default:
# 24.5 / 31.7 MB and 25.8 / 31.3 MB; 1080p: 2.6 / 5.1 MB): 0.8 taken, the range widened by 10 %
DENOISE_SIZE = 0.8


def default_book_path():
    return os.environ.get('KDL_EXPORT_SPEED') or _userhome('~/Library/Application Support/kdenlive/agentic/exportspeed.json')


class SpeedBook:
    """Measured export speed per machine, engine, look kind and source format: a small JSON file, one sample per
    export (the last 200 kept), written atomically after every export."""
    KEEP = 200

    def __init__(self, path=None):
        self.path = path or default_book_path()

    def load(self):
        try:
            with open(self.path) as f:
                d = json.load(f)
            if not isinstance(d, dict) or d.get('version') != 1 or not isinstance(d.get('samples'), list):
                return []
            need = ('machine', 'engine', 'kind', 'format', 'fast_encode', 'quality', 'duration_s', 'wall_s', 'bytes')
            return [s for s in d['samples'] if isinstance(s, dict) and all(k in s for k in need)
                    and isinstance(s['duration_s'], (int, float)) and isinstance(s['wall_s'], (int, float))]
        except (OSError, ValueError, AttributeError, TypeError, KeyError):
            return []

    def add(self, res, p):
        s = {'machine': machine_id(), 'engine': res['engine'], 'kind': p.kind, 'format': format_key(p.info),
             'fast_encode': p.fast_encode, 'quality': p.quality, 'duration_s': res['duration_s'], 'wall_s': res['seconds'],
             'bytes': res['bytes'], 'audio_bps': (p.info['audio'] or {}).get('bps', 0), 'load': round(os.getloadavg()[0], 1),
             'when': time.strftime('%Y-%m-%dT%H:%M:%S')}
        samples = (self.load() + [s])[-self.KEEP:]
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + '.tmp%d' % os.getpid()
        with open(tmp, 'w') as f:
            json.dump({'version': 1, 'samples': samples}, f, indent=0)
        os.replace(tmp, self.path)
        return s


def _seed(engine, fast, kind):
    for e, fe, kinds, rate, lo, hi, ovh, src in SEEDS:
        if e != engine or (fe is not None and fe != fast):
            continue
        if kinds == 'fullglow':
            if 'glow(full)' in kind:
                return rate, lo, hi, ovh, src
            continue
        if kinds == '*' or (kinds == 'wb' and kind.endswith('+wb')) or (kinds == 'plain' and kind == 'plain') or \
                (kinds == 'look' and kind not in ('plain',) and not kind.endswith('+wb')):
            return rate, lo, hi, ovh, src
    return SEEDS[3][3:]


def _overhead(engine):
    """Fixed seconds per export besides the frames: start-up, LUT bake (or reuse), joining the sound, the checks."""
    return 1.0 if engine == 'metal' else 1.5


STEADIED_SLOWER = 1.15       # [steadyrender] measured 1.05 .. 1.30 (full size .. 4K to 1080p direct)


def estimate(duration_s, look=None, fmt=None, engine=None, fast_encode=True, quality=DEFAULT_QUALITY, wb_nodes=1, book=None):
    """How long and how big, before the export starts. Returns seconds / bytes with an honest low..high range and the
    basis ('measured' on this machine for this kind of export, 'measured, other format' scaled by pixel count, or 'lab'
    = the notebook's numbers)."""
    kind = look if _is_kind(look) else look_kind(look, wb_nodes)
    fkey = format_key(fmt) if fmt else SEED_FORMAT
    fmt_d = fmt if isinstance(fmt, dict) else None
    if engine is None:
        engine = 'metal' if (native_tool() and 'yuv422p10le' in fkey) else 'ffmpeg'
    px = _pixels(fkey)
    mach = machine_id()
    samples = [s for s in SpeedBook(book).load() if s['machine'] == mach and s['engine'] == engine
               and bool(s['fast_encode']) == bool(fast_encode) and s['duration_s'] >= MIN_SAMPLE_S and s['wall_s'] > 0]
    exact = [s for s in samples if s['format'] == fkey and s['kind'] == kind]
    ovh = _overhead(engine)
    basis, use = None, []
    if exact:
        basis, use = 'measured', exact[-8:]
    elif engine == 'metal':
        # the Metal path is encoder bound: the look barely matters (E13), the pixel count does
        full = 'glow(full)' in kind      # the full-resolution glow is GPU bound: only like with like
        samples = [s for s in samples if ('glow(full)' in s['kind']) == full]
        same = [s for s in samples if s['format'] == fkey] or samples
        if same:
            basis, use = ('measured, other look' if same[0]['format'] == fkey else 'measured, other format'), same[-8:]
    else:
        same = [s for s in samples if s['kind'] == kind]
        if same:
            basis, use = 'measured, other format', same[-8:]
    if use:
        # wall = overhead + duration / rate; the overhead of short exports is at most half their time
        rates, ovhs = [], []
        for s in use:
            o = min(ovh, 0.5 * s['wall_s'])
            ovhs.append(o)
            rates.append(s['duration_s'] / (s['wall_s'] - o) * _pixels(s['format']) / px)
        rates.sort()
        ovh = float(np.median(ovhs))
        mid = float(np.median(rates))
        widen = 1.1 if len(rates) >= 3 else 1.25
        lo, hi = rates[0] / widen, rates[-1] * widen
        src = '%d export%s on this Mac' % (len(use), '' if len(use) == 1 else 's')
        o_lo, o_hi = 0.5 * ovh, 1.5 * ovh      # the first export of a grade also bakes its LUT (~0.6 s), later ones reuse it
    else:
        mid, lo, hi, ovh, src = _seed(engine, fast_encode, kind)
        # smaller pictures are faster, but not in proportion (per-frame fixed costs): at most twice the 4K rate
        scale = min(3840 * 2160 / px, 2.0)
        mid, lo, hi = mid * scale, lo * scale, hi * scale
        o_lo, o_hi = 0.6 * ovh, 2.0 * ovh
        basis = 'lab'
        if mach != SEED_MACHINE:
            lo, hi = lo * 0.5, hi * 1.5           # another machine: the range says we do not really know
    if 'steadied' in kind and basis != 'measured':
        # [steadyrender] the warp costs GPU time that measurements of un-steadied exports do not hold (tooltests/
        # steadyrender.py on the M3 Max: 4K full size 125 -> 117 fps, 4K -> 1080p direct 173 -> 133, 1080p 214 -> 203)
        mid, lo, hi = mid / STEADIED_SLOWER, lo / (STEADIED_SLOWER * 1.1), hi / 1.02
        basis += ', steadied'
    secs = ovh + duration_s / mid
    s_lo, s_hi = o_lo + duration_s / hi, o_hi + duration_s / lo
    # size: measured bit rate at a similar quality (scaled by pixels), else the lab's by quality
    grain = 'grain' in kind
    sz = [s for s in SpeedBook(book).load() if abs(int(s['quality']) - int(quality)) <= 4 and s['duration_s'] >= MIN_SAMPLE_S
          and ('grain' in s['kind']) == grain]
    sz = [s for s in sz if s['format'] == fkey] or sz
    # [denoise] seed: a denoised export is measured apart; until one is, the same exports without it at DENOISE_SIZE
    # (time: the Metal path stays encoder bound, 4K 5 s synthetic ISO 51200: 1.89 s either way)
    dn = '+denoise' in kind
    dk = 1.0
    if [x for x in sz if ('+denoise' in x['kind']) == dn]:
        sz = [x for x in sz if ('+denoise' in x['kind']) == dn]
    elif dn:
        dk = DENOISE_SIZE
    audio_bps = ((fmt_d or {}).get('audio') or {}).get('bps', 1536000 if fmt_d is None else 0)
    if sz:
        mb = sorted(max(s['bytes'] * 8 / s['duration_s'] - s.get('audio_bps', 0), 1e5) / 1e6 * px / _pixels(s['format']) for s in sz[-8:])
        m_mid, m_lo, m_hi = float(np.median(mb)), mb[0] / 1.3, mb[-1] * 1.3
    else:
        m_mid, m_lo, m_hi = next(((m, lo_, hi_) for (q0, q1), gr, m, lo_, hi_ in SEED_MBPS if q0 <= quality <= q1 and gr == grain),
                                 (25.0, 5.0, 260.0))
        k = px / (3840 * 2160)
        m_mid, m_lo, m_hi = m_mid * k, m_lo * k, m_hi * k
    m_mid, m_lo, m_hi = m_mid * dk, m_lo * dk * 0.9, m_hi * dk * 1.1
    b = lambda mbps: int((mbps * 1e6 + audio_bps) * duration_s / 8)  # noqa: E731
    return {'seconds': round(secs, 1), 'seconds_low': round(s_lo, 1), 'seconds_high': round(s_hi, 1),
            'bytes': b(m_mid), 'bytes_low': b(m_lo), 'bytes_high': b(m_hi), 'engine': engine, 'kind': kind, 'format': fkey,
            'basis': basis, 'source': src, 'samples': len(use)}


# ------------------------------------------------------------------------------------ a whole cut in one pass [cutexport]
# A cut of several shots (each its own grade and look, steadying, in / out points) made as ONE deliverable straight from
# the camera files: every shot's frames are rendered at the delivery size by the native exporter into pieces that each
# start on a keyframe (the pre-render cache's own segment files where a shot covers whole segments of its clip, the
# shot's own head and tail pieces otherwise, all kept in the same cache by what makes their picture), then the pieces are
# joined by stream copy and the sound of every shot (its chosen sound, else the camera's) is cut at sample positions,
# joined and encoded in the same ffmpeg job. No full-size picture file is ever written. A shot changed later (its look,
# its crop) re-renders only its own pieces.

def cut_ranges(p, f0, f1):
    """The pieces of frames [f0, f1) of plan p's clip: the head up to the first segment border, the whole segments of the
    pre-render grid inside, the tail. Each piece is rendered from its own keyframe."""
    k = int(p.options.get('segment_frames') or SEG_FRAMES)
    out = []
    a = f0
    while a < f1:
        b = min(f1, (a // k + 1) * k)
        out.append((a, b))
        a = b
    return out


def cut_shot_plan(shot, opts):
    """plan_clip for one shot of a cut: the WHOLE clip (the frame numbering, track and cache keys of the pre-render), the
    shot's frames chosen later. shot: {'source', 'grade', 'look', 'look_strength', 'stab', 'in_s', 'out_s'}."""
    o = {'quality': opts.get('quality') or DEFAULT_QUALITY, 'fast_encode': opts.get('fast_encode', True), 'record': False,
         'verify': False, 'work': opts.get('work'), 'speed_book': opts.get('speed_book'), 'headroom': True}
    if opts.get('size'):
        o['size'] = tuple(opts['size'])
    if opts.get('cache_dir'):
        o['cache_dir'] = opts['cache_dir']
    if shot.get('stab'):
        o['stab'] = shot['stab']
    if opts.get('segment_frames'):
        o['segment_frames'] = opts['segment_frames']
    if shot.get('denoise') not in (None, 'off'):
        o['denoise'] = shot['denoise']           # [denoise] the artist's choice for this shot
        o['iso'] = shot.get('iso')
    return plan_clip(shot['source'], shot['grade'], look=shot.get('look'), look_strength=shot.get('look_strength'), options=o)


def _shot_frames(shot, fps):
    f0 = int(round(float(shot['in_s']) * fps))
    return f0, f0 + int(round((float(shot['out_s']) - float(shot['in_s'])) * fps))


def run_cut(shots, out, opts, progress=None, cancel=None):
    """Make the cut. opts: {'fps': Fraction (the cut's rate; every shot must have it), 'size': (w, h) or None, 'quality',
    'fast_encode', 'audio': 'pcm' | 'aac', 'audio_bitrate' (bits/s), 'work', 'cache_dir', 'speed_book'}. Each shot may
    carry 'sound': a file on the camera's timeline (the take's chosen sound) instead of the camera's. Returns
    {'out', 'frames', 'seconds', 'bytes', 'shots': [{'frames', 'pieces', 'reused', 'rendered', 'engine', 'kind',
    'steadied', 'converted'}], 'pieces_reused', 'pieces_total'}."""
    out = os.path.abspath(out)
    fps = Fraction(opts['fps'])
    t0 = time.time()
    work = opts.get('work') or default_work()
    os.makedirs(os.path.join(work, 'luts'), exist_ok=True)
    plans, ranges = [], []
    for sh in shots:
        p = cut_shot_plan(sh, opts)
        if p.engine != 'metal':
            raise ExportError('a shot of the cut cannot go through the native exporter: ' + '; '.join(p.reasons))
        if abs(float(p.fps) - float(fps)) > 1e-6:
            raise ExportError('a shot of the cut is at %s frames a second, the cut at %s' % (p.fps, fps))
        f0, f1 = _shot_frames(sh, fps)
        if f0 < 0 or f1 > p.frames or f1 <= f0:
            raise ExportError('a shot of the cut reaches outside its clip (%d..%d of %d frames)' % (f0, f1, p.frames))
        plans.append(p)
        ranges.append(cut_ranges(p, f0, f1))
    total = sum(b - a for r in ranges for a, b in r)
    if _same_file(out, '/') or any(_same_file(out, sh['source']) for sh in shots):
        raise ExportError('the export would replace a camera file: choose another name')
    outdir = os.path.dirname(out)
    os.makedirs(outdir, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(out))
    part = os.path.join(outdir, '.%s.partial%s' % (stem, ext or '.mov'))
    lst = os.path.join(work, '%s-%s.cut.txt' % (stem, hashlib.sha1(out.encode()).hexdigest()[:8]))
    done_before = [0]
    report = []
    vids = []
    try:
        for p, rr, sh in zip(plans, ranges, shots):
            luts = _bake(p, work, {})
            base = metal_config(p, luts)
            n_sh = sum(b - a for a, b in rr)
            off = done_before[0]

            def prog(d, off=off):
                if progress:
                    progress(dict(d, frames_done=off + d.get('frames_done', 0), frames_total=total))
            paths = _render_segments(p, base, cache_dir(p), [0], time.time(), prog if progress else None, cancel,
                                     workers=int(opts.get('parallel', 2)), segs=rr, total=n_sh)
            vids += paths
            report.append({'frames': n_sh, 'pieces': len(rr), 'reused': p.reused_segments, 'rendered': p.rendered_segments,
                           'engine': p.engine, 'kind': p.kind, 'steadied': bool(p.stab), 'converted': bool(getattr(p, 'decode', None)),
                           'source': p.source})
            done_before[0] += n_sh
        if _is_cancelled(cancel):
            raise Cancelled()
        if progress:
            progress({'stage': 'finishing', 'frames_done': total, 'frames_total': total, 'fps': 0.0, 'seconds_left': 2.0, 'engine': 'metal'})
        with open(lst, 'w') as f:
            f.write(''.join("file '%s'\n" % v.replace("'", "'\\''") for v in vids))
        # the sound: each shot's own (its chosen sound, else the camera's), cut at its first frame for exactly its frames,
        # one stream at 48 kHz stereo, encoded once
        cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', lst]
        filt, labels = [], []
        for i, (sh, p) in enumerate(zip(shots, plans)):
            f0, f1 = _shot_frames(sh, fps)
            a_s, d_s = float(Fraction(f0) / fps), float(Fraction(f1 - f0) / fps)
            cmd += ['-i', sh.get('sound') or p.source]
            if sh.get('sound') or p.info.get('audio'):
                filt.append('[%d:a:0]atrim=start=%.6f:duration=%.6f,asetpts=PTS-STARTPTS,aresample=48000,'
                            'aformat=sample_fmts=fltp:channel_layouts=stereo,apad=whole_dur=%.6f[a%d]' % (i + 1, a_s, d_s, d_s, i))
            else:
                filt.append('anullsrc=r=48000:cl=stereo,atrim=duration=%.6f,aformat=sample_fmts=fltp[a%d]' % (d_s, i))
            labels.append('[a%d]' % i)
        filt.append('%sconcat=n=%d:v=0:a=1[a]' % (''.join(labels), len(labels)))
        acodec = (['-c:a', 'aac', '-b:a', str(int(opts.get('audio_bitrate') or 96000))] if opts.get('audio', 'aac') == 'aac'
                  else ['-c:a', 'pcm_s24le'])
        cmd += ['-filter_complex', ';'.join(filt), '-map', '0:v', '-map', '[a]', '-c:v', 'copy'] + acodec + [
            '-tag:v', 'hvc1', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv',
            '-movflags', '+faststart+write_colr', '-f', 'mov' if out.endswith('.mov') else 'mp4', part]
        pr = _popen(cmd, [0], 0, '')
        bad = _watch([pr], [total], total, time.time(), plans[0], None, cancel)
        if bad is not None:
            raise ExportError('joining the cut failed:\n' + _err_text(bad))
        os.replace(part, out)
    except BaseException:
        for f in (part,):
            if os.path.exists(f):
                os.remove(f)
        raise
    finally:
        if os.path.exists(lst):
            os.remove(lst)
    for p in plans:
        _evict(os.path.dirname(cache_dir(p)), float(opts.get('cache_gb', CACHE_GB)))
    pr_ = sum(r['pieces'] for r in report)
    ru = sum(r['reused'] for r in report)
    return {'out': out, 'frames': total, 'seconds': round(time.time() - t0, 2), 'bytes': os.path.getsize(out), 'shots': report,
            'pieces_reused': ru, 'pieces_total': pr_, 'engine': 'metal'}


def estimate_cut(shots, opts, size_pieces=2, trial=False):
    """Time and size of the cut before it starts: each shot's own estimate (speed book, size probe of its frames at the
    delivery size), summed, plus the join. {'seconds', 'seconds_low', 'seconds_high', 'bytes', 'bytes_low', 'bytes_high',
    'basis': sorted bases}."""
    fps = Fraction(opts['fps'])
    secs = lo = hi = 0.0
    b = bl = bh = 0
    basis = set()
    for sh in shots:
        o = {'quality': opts.get('quality') or DEFAULT_QUALITY, 'fast_encode': opts.get('fast_encode', True), 'record': False,
             'verify': False, 'work': opts.get('work'), 'speed_book': opts.get('speed_book'),
             'ss': float(sh['in_s']), 't': float(sh['out_s']) - float(sh['in_s'])}
        if opts.get('size'):
            o['size'] = tuple(opts['size'])
        if sh.get('stab'):
            o['stab'] = sh['stab']
        p = plan_clip(sh['source'], sh['grade'], look=sh.get('look'), look_strength=sh.get('look_strength'), options=o)
        e = p.estimate
        secs += e['seconds']
        lo += e.get('seconds_low', e['seconds'])
        hi += e.get('seconds_high', e['seconds'])
        basis.add('time ' + str(e.get('basis')))
        if p.engine == 'metal' and p.frames >= 24:
            z = estimate_size(p, pieces=size_pieces, piece_frames=min(SIZE_PIECE_FRAMES, p.frames // 24 * 24))
            b += z['video_bytes']
            bl += z['bytes_low'] - z['audio_bytes']
            bh += z['bytes_high'] - z['audio_bytes']
            basis.add('size ' + z['basis'])
        else:
            b += e['bytes']
            bl += e.get('bytes_low', e['bytes'])
            bh += e.get('bytes_high', e['bytes'])
            basis.add('size speed book')
    dur = sum(float(sh['out_s']) - float(sh['in_s']) for sh in shots)
    ab = int((opts.get('audio_bitrate') or 96000) * dur / 8) if opts.get('audio', 'aac') == 'aac' else int(48000 * 2 * 3 * dur)
    join = 1.0 + 0.02 * dur
    if trial:
        # [polish] the time from a short real trial at the delivery size (the speed book's time ignored the size)
        tt = cut_trial_time(shots, opts)
        basis = {b for b in basis if not b.startswith('time ')} | {'time ' + tt['basis']}   # 'time trial at this size'
        secs, lo, hi, join = tt['seconds'], tt['seconds_low'], tt['seconds_high'], 0.0
    return {'seconds': round(secs + join, 1), 'seconds_low': round(lo + join, 1), 'seconds_high': round(hi + join, 1),
            'bytes': int(b + ab), 'bytes_low': int(bl + ab), 'bytes_high': int(bh + ab), 'audio_bytes': ab, 'basis': sorted(basis),
            'frames': sum(_shot_frames(sh, fps)[1] - _shot_frames(sh, fps)[0] for sh in shots)}


CUT_TRIAL_S = (0.5, 0.5, 2.0)   # [polish] seconds of each sampled shot in the cut's trials: a warm-up (the GPU's
                                # pipelines, the LUTs: an export pays it once, not per second), then a short and a longer one
CUT_TRIAL_SHOTS = 3        # shots sampled (the longest), each a piece from its middle
CUT_JOIN_S = 0.8           # of a cut's fixed cost, what is not per shot (the join, the sound): the rest is per shot
CUT_JOB_S = 0.8            # the export job around the cut (Python starting, reading the film, checking the file)


def _cut_trial_key(shots, opts):
    parts = []
    for sh in shots:
        try:
            st = os.stat(sh['source'])
            parts.append([os.path.realpath(sh['source']), st.st_size, int(st.st_mtime), bool(sh.get('stab')),
                          json.dumps(sh.get('grade'), sort_keys=True, default=str), str(sh.get('look'))])
        except OSError:
            parts.append([sh.get('source')])
    return hashlib.sha1(json.dumps([sorted(parts), list(opts.get('size') or []), int(opts.get('quality') or DEFAULT_QUALITY),
                                    bool(opts.get('fast_encode', True)), opts.get('audio', 'aac')], default=str).encode()).hexdigest()[:16]


def _cut_book_path(opts):
    return os.path.join(os.path.abspath(opts.get('cache_dir') or default_cache()), 'cut-timebook.json')


def cut_trial_time(shots, opts, cond_widen=1.0):
    """[polish] The cut's time from short real trials at the delivery size: pieces from the middle of the (at most
    CUT_TRIAL_SHOTS) longest shots, CUT_TRIAL_S long, each set made as one small cut exactly as the export makes it
    (native exporter, delivery size and quality, the sound joined) in a throw-away cache so nothing is reused. The two
    trials separate the work per second of film from the fixed cost (per shot and the join): recorded in this Mac's cut
    time book (per shots, size, quality) and scaled to the whole cut, plus the export job around it. A second estimate of
    the same cut at that setting reads the book (warm). Returns {'seconds', 'seconds_low', 'seconds_high', 'basis',
    'warm', 'per_s'}."""
    import shutil
    import tempfile
    fps = Fraction(opts['fps'])
    dur = sum(float(sh['out_s']) - float(sh['in_s']) for sh in shots)
    key = _cut_trial_key(shots, opts)
    bookp = _cut_book_path(opts)
    try:
        book = json.load(open(bookp))
    except (OSError, ValueError):
        book = {}
    e = book.get(key)
    warm = bool(e)
    if not e:
        pick = sorted(shots, key=lambda sh: -(float(sh['out_s']) - float(sh['in_s'])))[:CUT_TRIAL_SHOTS]
        walls, films = [], []
        tmp = tempfile.mkdtemp(prefix='cuttrial_', dir=opts.get('work') or default_work())
        try:
            for k, length in enumerate(CUT_TRIAL_S):
                mini = []
                for sh in pick:
                    f0, f1 = _shot_frames(sh, fps)
                    n = min(f1 - f0, max(1, int(round(length * float(fps)))))
                    a = f0 + (f1 - f0 - n) // 2
                    mini.append(dict(sh, in_s=float(Fraction(a) / fps), out_s=float(Fraction(a + n) / fps)))
                # each trial in its own throw-away cache: nothing reused, as a first export of the cut
                o = dict(opts, cache_dir=os.path.join(tmp, 'cache%d' % k), work=os.path.join(tmp, 'work'), record=False)
                t0 = time.time()
                run_cut(mini, os.path.join(tmp, 'trial%d.mp4' % k), o)
                walls.append(time.time() - t0)
                films.append(sum(float(sh['out_s']) - float(sh['in_s']) for sh in mini))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        # the work per second of film from the difference of the short and the long; what is left of the short one is the
        # fixed cost
        per = max((walls[2] - walls[1]) / max(films[2] - films[1], 1e-3), 0.002)
        fixed = max(walls[1] - per * films[1], 0.0) + max(walls[0] - walls[1], 0.0) / 2   # half the warm-up: often paid
        walls, films = walls[1:], films[1:]
        e = {'per_s': per, 'shot_s': max(fixed - CUT_JOIN_S, 0.0) / len(pick), 'join_s': min(fixed, CUT_JOIN_S),
             'trial_s': [round(f, 2) for f in films], 'wall_s': [round(w, 2) for w in walls], 'when': time.time(),
             'size': list(opts.get('size') or [])}
        book[key] = e
        os.makedirs(os.path.dirname(bookp), exist_ok=True)
        json.dump(book, open(bookp + '.tmp', 'w'))
        os.replace(bookp + '.tmp', bookp)
    secs = CUT_JOB_S + e['join_s'] + e['shot_s'] * len(shots) + e['per_s'] * dur
    return {'seconds': round(secs, 1), 'seconds_low': round(secs * 0.85, 1), 'seconds_high': round(secs * 1.2 * cond_widen, 1),
            'basis': 'trial at this size' + (' (remembered)' if warm else ''), 'warm': warm, 'per_s': e['per_s']}


def export_clip(source, grade, out, look=None, look_strength=None, wb=None, options=None, progress=None, cancel=None):
    return run(plan_clip(source, grade, look, look_strength, wb, options), out, progress, cancel)


# ----------------------------------------------------------------------------------------------------------- CLI

def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    e = sub.add_parser('export')
    e.add_argument('src')
    e.add_argument('out')
    e.add_argument('--grade', required=True, help='a JSON file holding one colorsci grade')
    e.add_argument('--look')
    e.add_argument('--strength', type=float)
    e.add_argument('--wb', help='a JSON file holding the white-balance track')
    e.add_argument('--engine', choices=('auto', 'metal', 'ffmpeg'), default='auto')
    e.add_argument('--ss', type=float)
    e.add_argument('--t', type=float)
    e.add_argument('--quality', type=int)
    e.add_argument('--best-encode', action='store_true')
    e.add_argument('--glow-scale', default='auto')
    e.add_argument('--work')
    e.add_argument('--speed-book')
    e.add_argument('--no-record', action='store_true')
    e.add_argument('--size', help='WxH: a smaller deliverable straight from the camera file (e.g. 1920x1080)')
    e.add_argument('--bitrate', type=int, help='video bits per second (instead of the quality setting)')
    e.add_argument('--aac', type=int, metavar='BPS', help='sound as AAC at this bit rate (default: camera sound copied)')
    e.add_argument('--no-cache', action='store_true', help='do not use / fill the pre-render cache')
    e.add_argument('--cache-dir')
    e.add_argument('--parallel', type=int, default=2, help='encoder sessions (segment workers)')
    e.add_argument('--segment-frames', type=int)
    e.add_argument('--prerender', action='store_true', help='only fill the pre-render cache (low priority), no file')
    e.add_argument('--size-only', action='store_true', help='only estimate the file size (seconds), no file')
    e.add_argument('--quality-step', type=int, dest='quality_alias', help=argparse.SUPPRESS)
    # parity with the Python API's options
    e.add_argument('--denoise', help="off | auto | 'a little' | medium | strong | an amount 0.25..2")
    e.add_argument('--iso', type=int, help='the take\'s ISO (for denoise auto; ingest derives it from the gain above 65535)')
    e.add_argument('--squeeze', type=float, help='anamorphic squeeze of the take (e.g. 1.6): the full picture de-squeezed')
    e.add_argument('--canvas', help='WxH: the frame the picture is placed in (a framing choice, e.g. 3840x1608)')
    e.add_argument('--steady', help='a JSON file holding a steady white balance track (wbsteady), instead of the grade\'s own')
    e.add_argument('--stab', help='a steadying track file (the chosen crop)')
    e.add_argument('--no-headroom', action='store_true', help='no highlight headroom knee')
    e.add_argument('--no-hold', action='store_true', help="ignore the grade's exposure hold / light change track")
    e.add_argument('--split-min', type=float, help='seconds: longer pieces are split over the encoder sessions')
    e.add_argument('--cache-gb', type=float, help='pre-render cache size limit')
    e.add_argument('--no-verify', action='store_true', help='skip run()\'s own file checks')
    e.add_argument('--out-fps', help='[slowmo] the rate the output plays at, e.g. 24000/1001 (slow motion)')
    e.add_argument('--no-sound', action='store_true', help='[slowmo] no sound track')
    e.add_argument('--sound-file', help='[slowmo] a prepared sound of the output\'s length, muxed instead of the camera\'s')
    s = sub.add_parser('estimate')
    s.add_argument('--duration', type=float, required=True)
    s.add_argument('--src')
    s.add_argument('--format')
    s.add_argument('--look')
    s.add_argument('--engine', choices=('metal', 'ffmpeg'))
    s.add_argument('--quality', type=int, default=DEFAULT_QUALITY)
    s.add_argument('--best-encode', action='store_true')
    s.add_argument('--speed-book')
    a = ap.parse_args(argv)
    if a.cmd == 'estimate':
        fmt = probe(a.src) if a.src else a.format
        print(json.dumps(estimate(a.duration, a.look or 'plain', fmt, a.engine, not a.best_encode, a.quality, book=a.speed_book)))
        return 0
    with open(a.grade) as f:
        grade = json.load(f)
    wb = None
    if a.wb:
        with open(a.wb) as f:
            wb = json.load(f)
    opts = {'engine': a.engine, 'ss': a.ss, 't': a.t, 'quality': a.quality, 'fast_encode': not a.best_encode, 'glow_scale': a.glow_scale if a.glow_scale == 'auto' else int(a.glow_scale),
            'work': a.work, 'speed_book': a.speed_book, 'record': not a.no_record, 'cache': not a.no_cache, 'cache_dir': a.cache_dir,
            'parallel': a.parallel, 'segment_frames': a.segment_frames}
    if a.size:
        opts['size'] = tuple(int(v) for v in a.size.lower().split('x'))
    if a.bitrate:
        opts['bitrate'] = a.bitrate
    if a.aac:
        opts['audio'], opts['audio_bitrate'] = 'aac', a.aac
    if a.denoise:
        opts['denoise'] = a.denoise
    for k in ('iso', 'squeeze', 'stab', 'split_min', 'cache_gb'):
        if getattr(a, k) is not None:
            opts[k] = getattr(a, k)
    if a.canvas:
        opts['canvas'] = tuple(int(v) for v in a.canvas.lower().split('x'))
    if a.steady:
        with open(a.steady) as f:
            opts['steady'] = json.load(f)
    if a.no_headroom:
        opts['headroom'] = False
    if a.no_hold:
        opts['hold'] = False
    if a.no_verify:
        opts['verify'] = False
    if a.out_fps:
        opts['out_fps'] = a.out_fps
    if a.no_sound:
        opts['audio'] = 'none'
    if a.sound_file:
        opts['sound_file'] = a.sound_file
    p = plan_clip(a.src, grade, a.look, a.strength, wb, opts)
    if a.size_only:
        print(json.dumps(estimate_size(p)), flush=True)
        return 0
    if a.prerender:
        print(json.dumps(prerender(p)), flush=True)
        return 0
    print(json.dumps({'plan': {'engine': p.engine, 'reasons': p.reasons, 'frames': p.frames, 'estimate': p.estimate}}), flush=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    def prog(d):
        print(json.dumps({'progress': d}), flush=True)
    try:
        res = run(p, a.out, prog, stop)
    except Cancelled:
        print(json.dumps({'cancelled': True}), flush=True)
        return 130
    print(json.dumps(res), flush=True)
    return 0 if res['checks']['pass'] else 3


if __name__ == '__main__':
    sys.exit(main())
