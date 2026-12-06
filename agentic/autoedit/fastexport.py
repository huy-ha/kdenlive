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
              headroom (True); denoise 'auto' | 'off' (default 'off'; 'auto' needs iso and forces ffmpeg);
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

Command line (for people and checks):
  fastexport.py export SRC OUT --grade G.json [--look L] [--strength S] [--wb WB.json] [--engine E] [--ss T --t D]
                [--quality Q] [--best-encode] [--work DIR] [--speed-book P] [--no-record]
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

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_QUALITY = R.HEVC_Q
MAX_NODES = 8                       # the Metal kernel mixes at most 8 LUTs per frame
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
    cands = [os.environ.get('KDL_GRADEEXPORT')]
    if os.environ.get('KDL_BUILD'):
        cands.append(os.path.join(os.environ['KDL_BUILD'], 'bin', 'kdenlive.app', 'Contents', 'MacOS', 'gradeexport'))
    cands.append(os.path.join(HERE, '..', '..', 'MacOS', 'gradeexport'))       # <bundle>/Contents/Resources/autoedit
    for c in cands:
        if c and os.access(c, os.X_OK) and os.path.exists(os.path.join(os.path.dirname(os.path.realpath(c)), 'Kernels.metal')):
            return os.path.realpath(c)
    return None


def probe(source):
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
        g = re.search(r'gblur=sigma=' + F + r':steps=(\d+),colorchannelmixer=rr=' + F + ':gg=' + F + ':bb=' + F, graph)
        o = re.search(r'blend=all_mode=screen:all_opacity=' + F, graph)
        if not (g and o):
            return None
        cfg['glow'] = {'threshold': float(m.group(1)), 'sigma': float(g.group(1)), 'steps': int(g.group(2)),
                       'tint': [float(g.group(i)) for i in (3, 4, 5)], 'amount': float(o.group(1))}
    m = re.search(r'noise=c0s=(\d+):c0f=t(,gblur=sigma=' + F + ')?,', graph)
    if m:
        cfg['grain'] = {'strength': float(m.group(1)), 'sigma': float(m.group(3)) if m.group(3) else 0.0}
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


KIND_WORDS = {'plain', 'glow', 'glow(full)', 'grain', 'wb', 'denoise', 'steady'}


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
    if os.path.exists(path):
        cache[path] = key
    out = R.lut_for(work, gid, g, look, 65, head, cache)
    if out != path:
        raise ExportError('LUT naming differs from render.lut_for')
    return out


class Plan:
    """Everything decided before an export starts (see plan_clip)."""

    def __repr__(self):
        return 'Plan(%s, %s frames, %s)' % (self.engine, self.frames, os.path.basename(self.source))


def _weights(wb, nn, ss, fps, nfr):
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
    if 'canvas' in o and o['canvas']:
        cw, ch = o['canvas']
    head = bool(o.get('headroom', True))
    # grade + look exactly as render.py folds them (effective_grade), one LUT per white-balance node
    gid0 = re.sub(r'[^A-Za-z0-9_-]', '_', os.path.splitext(os.path.basename(source))[0])
    if isinstance(look, dict):          # a look dict (e.g. from the look store) travels inside the grade, as render does
        grade = dict(copy.deepcopy(grade), look=dict(look, **({'strength': float(look_strength)} if look_strength is not None else {})))
        look, look_strength = None, None
    p._grade_spec = (copy.deepcopy(grade), look, look_strength, head, gid0)
    _, g, lk = R.effective_grade({gid0: copy.deepcopy(grade)}, {'clip': gid0}, look, look_strength, 2.4)
    p.look = lk
    nodes = (wb or {}).get('nodes') or []
    if len(nodes) > MAX_NODES:
        raise ExportError('at most %d white-balance nodes' % MAX_NODES)
    p.wb_nodes = max(1, len(nodes))
    p.weights = _weights(wb, len(nodes), ss, fps, p.frames) if len(nodes) > 1 else None
    p.node_grades = [dict(copy.deepcopy(grade), **n) for n in nodes] if len(nodes) > 1 else [dict(copy.deepcopy(grade), **(nodes[0] if nodes else {}))]
    look_mod = cs.load_look_module()
    p.snippet = look_mod.filtergraph(lk, cw, ch) if lk is not None else ''
    dn = R.denoise_filter(o.get('iso'), o.get('denoise', 'off'))
    pre = look_mod.prefilter(lk, g, cw, ch) if lk is not None and hasattr(look_mod, 'prefilter') else ''   # [recipe]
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
        steady = 'sendcmd=f=%s,%s' % (cmd.replace('\\', '/').replace(':', '\\:'), wbsteady.levels_filter(track, ss))
    p.steady = bool(steady)
    p.chain = R.picture_chain(dn, R.crop_filter(info['width'], info['height'], float(o.get('squeeze', 1.0)), cw / ch), cw, ch, bool(dn),
                              'LUTPLACEHOLDER', p.snippet, 0, head, steady=steady, pre=pre)
    p.canvas = (cw, ch)
    p.kind = look_kind(lk, p.wb_nodes)
    # [export] what else costs time per frame on the ffmpeg chain: denoise (high ISO) and the steady white balance; the
    # speed book keeps them apart so an estimate for a denoised shot is not taken from clean ones
    if dn:
        p.kind += '+denoise'
    if steady:
        p.kind += '+steady'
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
    p.reasons = reasons
    p.engine = 'metal' if not reasons else 'ffmpeg'
    if want == 'metal' and p.engine != 'metal':
        raise ExportError('the native exporter cannot run this clip: ' + '; '.join(reasons))
    p.tool = tool
    if p.engine == 'metal' and cfg.get('glow') and glow_scale(p, cfg) == 1:
        p.kind = p.kind.replace('glow', 'glow(full)')
    p.estimate = estimate(p.duration_s, p.kind, info, p.engine, p.fast_encode, p.quality, p.wb_nodes, book=o.get('speed_book'))
    return p


def _bake(p, work, cache):
    grade, look, strength, head, gid0 = p._grade_spec
    os.makedirs(os.path.join(work, 'luts'), exist_ok=True)
    luts = []
    for k, ng in enumerate(p.node_grades):
        gid = gid0 if len(p.node_grades) == 1 else '%s_wb%d' % (gid0, k)
        _, g, lk = R.effective_grade({gid: ng}, {'clip': gid}, look, strength, 2.4)
        luts.append(_lut(work, gid, g, lk, head, cache))
    return luts


def _ffmpeg_graph(p, luts, work):
    """The full ffmpeg graph render.py would run for this clip (sendcmd file for a varying white balance)."""
    if len(luts) == 1:
        lp = 'lut3d=file=%s:interp=tetrahedral' % luts[0]
    else:
        cmds = os.path.join(work, 'wb_%s.cmd' % hashlib.sha1(json.dumps(p.weights).encode()).hexdigest()[:10])
        with open(cmds, 'w') as f:
            for n, ws in enumerate(p.weights):
                f.write("%.6f mix@wb weights '%s';\n" % (max(n / float(p.fps) - 0.004, 0.0), ' '.join('%.5f' % v for v in ws)))
        nn = len(luts)
        lp = 'split=%d%s;' % (nn, ''.join('[w%d]' % k for k in range(nn)))
        for k in range(nn):
            lp += '[w%d]%slut3d=file=%s:interp=tetrahedral[x%d];' % (k, ('sendcmd=f=%s,' % cmds) if k == 0 else '', luts[k], k)
        lp += ''.join('[x%d]' % k for k in range(nn)) + "mix@wb=inputs=%d:weights='%s'" % (nn, ' '.join(['1'] + ['0'] * (nn - 1)))
    chain = p.chain.replace('lut3d=file=LUTPLACEHOLDER:interp=tetrahedral', lp)
    return '[0:v]%s,setsar=1,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv[v]' % chain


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
    if p.fast_encode:
        cfg['vt_props'] = {'PrioritizeEncodingSpeedOverQuality': True}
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
           'realtime': round(p.duration_s / el, 3), 'bytes': size, 'mbps': round(size * 8 / max(p.duration_s, 1e-3) / 1e6, 1),
           'checks': checks, 'estimate': p.estimate, 'reasons': p.reasons, 'kind': p.kind, 'quality': p.quality, 'fast_encode': p.fast_encode}
    if p.options.get('record', True):
        SpeedBook(p.options.get('speed_book')).add(res, p)
    return res


def default_work():
    """Scratch for LUTs, configs and the picture-only temp files: a cache folder, never the artist's export folder."""
    return os.environ.get('KDL_EXPORT_WORK') or os.path.expanduser('~/Library/Caches/kdenlive/agentic/fastexport')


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
    cmd += ['-i', p.source, '-filter_complex', graph, '-map', '[v]', '-map', '0:a:0?',
            '-c:v', 'hevc_videotoolbox', '-profile:v', 'main10', '-q:v', str(p.quality), '-tag:v', 'hvc1']
    if p.fast_encode:
        cmd += ['-prio_speed', '1']
    cmd += ['-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv',
            '-fps_mode', 'passthrough', '-c:a', 'copy', '-map_metadata', '0', '-movflags', '+faststart+write_colr', part]
    pr = _popen(cmd, counter, 0, 'ffmpeg')
    bad = _watch([pr], counter, p.frames, t0, p, progress, cancel)
    if bad is not None:
        raise ExportError('the ffmpeg chain failed:\n' + _err_text(bad))
    _picture_done(p, progress, t0)


def _run_metal(p, luts, work, name, part, temps, counter, t0, progress, cancel):
    base = metal_config(p, luts)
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
        cfg = dict(base, out=os.path.join(work, '%s.v%d.mov' % (name, k)))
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
    if nseg > 1:
        lst = os.path.join(work, '%s.concat.txt' % name)
        with open(lst, 'w') as f:
            f.write(''.join("file '%s'\n" % v for v in vids))
        temps.append(lst)
        vin = ['-f', 'concat', '-safe', '0', '-i', lst]
    else:
        vin = ['-i', vids[0]]
    cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-y'] + vin
    if p.partial:
        cmd += ['-ss', '%.4f' % p.ss, '-t', '%.4f' % p.t]
    cmd += ['-i', p.source, '-map', '0:v', '-map', '1:a:0?', '-c', 'copy', '-tag:v', 'hvc1',
            '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv',
            '-map_metadata', '1', '-map_metadata:s:v', '1:s:v:0'] + \
        (['-map_metadata:s:a', '1:s:a:0'] if p.info['audio'] else []) + [
            '-movflags', '+faststart+write_colr', part]
    pr = _popen(cmd, [0], 0, '')
    bad = _watch([pr], [nfr], nfr, t0, p, None, cancel)
    for f in temps[1:]:
        if os.path.exists(f):
            os.remove(f)
    if bad is not None:
        raise ExportError('joining the sound failed:\n' + _err_text(bad))


# --------------------------------------------------------------------------------------------------------- verify

def _audio_md5(path):
    r = subprocess.run([FFMPEG, '-hide_banner', '-loglevel', 'error', '-i', path, '-map', '0:a:0', '-c:a', 'pcm_s32le', '-f', 'md5', '-'],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def verify(path, p):
    """The old exporter's checks: frame count, HEVC Main10 4:2:0 10-bit BT.709 video-range tags, and the camera sound
    identical to the source (whole clips; for a piece: present and the same codec)."""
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
            'color_transfer': 'bt709', 'color_space': 'bt709', 'codec_tag_string': 'hvc1', 'width': p.canvas[0], 'height': p.canvas[1]}
    tags = {k: v.get(k) for k in want}
    bad = [k for k in want if tags[k] != want[k]]
    if bad:
        fail.append('tags ' + ', '.join('%s=%s' % (k, tags[k]) for k in bad))
    audio = None
    if p.info['audio']:
        if a is None:
            fail.append('the sound is missing')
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


def default_book_path():
    return os.environ.get('KDL_EXPORT_SPEED') or os.path.expanduser('~/Library/Application Support/kdenlive/agentic/exportspeed.json')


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
    secs = ovh + duration_s / mid
    s_lo, s_hi = o_lo + duration_s / hi, o_hi + duration_s / lo
    # size: measured bit rate at a similar quality (scaled by pixels), else the lab's by quality
    grain = 'grain' in kind
    sz = [s for s in SpeedBook(book).load() if abs(int(s['quality']) - int(quality)) <= 4 and s['duration_s'] >= MIN_SAMPLE_S
          and ('grain' in s['kind']) == grain]
    sz = [s for s in sz if s['format'] == fkey] or sz
    audio_bps = ((fmt_d or {}).get('audio') or {}).get('bps', 1536000 if fmt_d is None else 0)
    if sz:
        mb = sorted(max(s['bytes'] * 8 / s['duration_s'] - s.get('audio_bps', 0), 1e5) / 1e6 * px / _pixels(s['format']) for s in sz[-8:])
        m_mid, m_lo, m_hi = float(np.median(mb)), mb[0] / 1.3, mb[-1] * 1.3
    else:
        m_mid, m_lo, m_hi = next(((m, lo_, hi_) for (q0, q1), gr, m, lo_, hi_ in SEED_MBPS if q0 <= quality <= q1 and gr == grain),
                                 (25.0, 5.0, 260.0))
        k = px / (3840 * 2160)
        m_mid, m_lo, m_hi = m_mid * k, m_lo * k, m_hi * k
    b = lambda mbps: int((mbps * 1e6 + audio_bps) * duration_s / 8)  # noqa: E731
    return {'seconds': round(secs, 1), 'seconds_low': round(s_lo, 1), 'seconds_high': round(s_hi, 1),
            'bytes': b(m_mid), 'bytes_low': b(m_lo), 'bytes_high': b(m_hi), 'engine': engine, 'kind': kind, 'format': fkey,
            'basis': basis, 'source': src, 'samples': len(use)}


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
            'work': a.work, 'speed_book': a.speed_book, 'record': not a.no_record}
    p = plan_clip(a.src, grade, a.look, a.strength, wb, opts)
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
