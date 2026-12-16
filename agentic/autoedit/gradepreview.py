#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""gradepreview: graded stills fast, with the EXACT picture of the fast exporter (same plan, same LUTs, same Metal kernels).

For a caller that changes a grade value and wants to see it at once (the chat, a contact-sheet kit):

  still(source, time_s, grade, look=None, look_strength=None, options=None, size=None, out='rgb')
      -> {'image': uint16 array (H, W, 3) Rec.709 code values 0..65535 (out='rgb': the picture just before the YUV
          conversion), or the 10-bit 4:2:0 planes (out='yuv': {'y', 'cbcr'}, what goes to the encoder),
          'seconds', 'stages': {...}, 'decoded_cached', 'luts_cached'}
      size (w, h): area-averaged for display (a sheet cell), computed AFTER the full-size grade, so the cell shows the
      graded picture itself, never a picture graded small (glow, highlights and steadying keep their full-size meaning).
  sheet(cells, size=(480, 270), jobs=6, options=None, on_cell=None, first=None) -> list of results (same order);
      on_cell(i, result) as each cell is ready (the sheet fills in take by take), first = the cells on screen go first
      cells: [{'source', 'time_s', 'grade', 'look' (optional), 'look_strength' (optional)}]; a cell whose inputs did
      not change since the last call is returned from memory (nothing runs): after "one step darker on three takes"
      only those three are rendered.
  clear() forget the in-memory sheet cells.

Speed (journal _notes/perf-preview/JOURNAL.md): the decoded camera frame is kept (content key: file, size, mtime,
frame number) so a change re-runs only the LUT bake (cached by grade) and the GPU pass; LUTs are stored as raw float32
(no .cube text, which cost 0.3 s to write); only the nodes of an exposure / white-balance track that weigh on that frame
are baked.

Caches (options 'cache_dir', default KDL_PREVIEW_CACHE or ~/Library/Caches/kdenlive/agentic/gradepreview):
  frames/  decoded frames, 4 bytes per pixel (33 MB per 4K frame), bounded to options 'cache_gb' (default 2 GB),
           least recently used out first
  luts/    baked tables, 3.3 MB each at 65^3, bounded to 300 MB the same way
  work/    the plan's own side files
Not taken (ExportError): a plan the native engine cannot render exactly (the ffmpeg chain); denoised plans are rendered
without the decoded-frame cache (the denoise needs the neighbouring frames).
"""
import copy
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import fastexport as FX
import render as R


def _userhome(p):
    """[testhome] ~ under a test instance's own home (CFFIXED_USER_HOME, agentic/run-dev.sh), else the user's: a test
    never writes the real stores (only Apple's frameworks honour CFFIXED_USER_HOME by themselves)"""
    h = os.environ.get('CFFIXED_USER_HOME')
    return os.path.join(h, p[2:]) if h and p.startswith('~/') else os.path.expanduser(p)

LUT_CACHE_BYTES = 600 << 20      # 65^3 tables 3.3 MB, the exact-gain pair 2 x 11 MB (97^3)
_mem = {}
_mem_lock = threading.Lock()


def cache_root(options=None):
    o = options or {}
    d = o.get('cache_dir') or os.environ.get('KDL_PREVIEW_CACHE') or _userhome('~/Library/Caches/kdenlive/agentic/gradepreview')
    for sub in ('frames', 'luts', 'work', 'tmp'):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
    return d


def _evict(d, bound, keep=()):
    files = [os.path.join(d, f) for f in os.listdir(d) if not f.endswith('.part')]
    files.sort(key=lambda p: os.stat(p).st_atime)
    total = sum(os.path.getsize(p) for p in files)
    for p in files:
        if total <= bound:
            break
        if p in keep:
            continue
        total -= os.path.getsize(p)
        os.remove(p)


def _frame_key(source, frame):
    st = os.stat(source)
    return hashlib.sha1(('%s|%d|%d|%d' % (os.path.abspath(source), st.st_size, int(st.st_mtime), frame)).encode()).hexdigest()[:24]


def _bake_gain_raw(p, root):
    """[exactgain] the plan's two shaper tables exactly as fastexport._bake_gain makes them (rounded to the .cube's 6
    decimals), stored raw, baked in chunks on threads (each thread sets its own clip-desaturation override). The tables
    depend on the grade, the look and the shaper (the hold's RANGE), not on the per-frame gains: editing the hold
    inside its range re-bakes nothing. Sets p.gain_shaper's grade fields as _bake_gain does."""
    grade, look, strength, head, gid0 = p._grade_spec
    _, g, lk = R.effective_grade({gid0: p.node_grades[0]}, {'clip': gid0}, look, strength, 2.4)
    pg = R.cs.prepare_grade(g)
    paths, hit = [], True
    codes = None
    for k in (0, 1):
        # the hold itself is not in the tables (it is the per-frame gain): keyed without it, so editing the hold inside its
        # range re-bakes nothing (perfbench checks this, and that the picture equals the export path's)
        gk = {kk: v for kk, v in g.items() if kk not in ('exposure_hold',)}
        key = hashlib.sha1(json.dumps([gk, p.gain_shaper, k, FX.GAIN_LUT, bool(head)], sort_keys=True, default=str).encode()).hexdigest()[:24]
        path = os.path.join(root, 'luts', 'gain_' + key + '.f32')
        if os.path.exists(path):
            os.utime(path)
        else:
            hit = False
            if codes is None:
                codes = FX.shaper_codes(p.gain_shaper, pg['black'])
            table = R.headroom(FX._gain_transform(codes, g, k), head)
            arr = np.round(np.asarray(table, dtype=np.float64), 6).astype('<f4')
            tmp = '%s.%d.%d.part' % (path, os.getpid(), threading.get_ident())
            arr.tofile(tmp)
            os.replace(tmp, path)
        paths.append(path)
    p.gain_shaper = dict(p.gain_shaper, black=[float(x) for x in pg['black']], clip_code=float(pg['clip_code']),
                         clip_soft=float(pg['clip_soft']), clip_desat=float(pg['clip_desat']))
    _evict(os.path.join(root, 'luts'), LUT_CACHE_BYTES, keep=set(paths))
    return paths, None, hit


def _bake_raw(p, root):
    """The plan's LUT(s) exactly as fastexport._bake + render.lut_for make them (rounded to the .cube's 6 decimals),
    stored raw. Only the nodes whose weight on the (single) frame is not zero. Returns (paths, weights or None)."""
    if getattr(p, 'gains', None):
        return _bake_gain_raw(p, root)
    grade, look, strength, head, gid0 = p._grade_spec
    idx = list(range(len(p.node_grades)))
    w = None
    if p.weights:
        w0 = p.weights[0]
        idx = [k for k in idx if w0[k] != 0.0] or [0]
        w = [[w0[k] for k in idx]]
    paths, hit = [], True
    for k in idx:
        ng = p.node_grades[k]
        gid = gid0 if len(p.node_grades) == 1 else '%s_wb%d' % (gid0, k)
        _, g, lk = R.effective_grade({gid: ng}, {'clip': gid}, look, strength, 2.4)
        key = hashlib.sha1((json.dumps(g, sort_keys=True, default=str) + '65' + str(head)).encode()).hexdigest()[:24]
        path = os.path.join(root, 'luts', key + '.f32')
        if os.path.exists(path):
            os.utime(path)
        else:
            hit = False
            table = R.headroom(R.cs.bake_lut(g, 65), head)
            arr = np.round(np.asarray(table, dtype=np.float64), 6).astype('<f4')
            tmp = '%s.%d.%d.part' % (path, os.getpid(), threading.get_ident())
            arr.tofile(tmp)
            os.replace(tmp, path)
        paths.append(path)
    _evict(os.path.join(root, 'luts'), LUT_CACHE_BYTES, keep=set(paths))
    return paths, w, hit


def still(source, time_s, grade, look=None, look_strength=None, options=None, size=None, out='rgb'):
    t0 = time.perf_counter()
    o = dict(options or {})
    root = cache_root(o)
    info = FX.probe(source)
    fps = float(info['fps'])
    frame = int(round(float(time_s) * fps))
    ss = frame / fps
    po = {k: v for k, v in o.items() if k not in ('cache_dir', 'cache_gb')}
    po.update({'ss': ss, 't': 1.0 / fps, 'cache': False, 'record': False, 'size_book': False, 'verify': False,
               'work': os.path.join(root, 'work')})
    po.setdefault('denoise', 'off')
    p = FX.plan_clip(source, copy.deepcopy(grade), look=look, look_strength=look_strength, options=po)
    if p.engine != 'metal':
        raise FX.ExportError('no exact fast still for this plan: ' + '; '.join(p.reasons))
    t1 = time.perf_counter()
    luts, w, luts_hit = _bake_raw(p, root)
    t2 = time.perf_counter()
    cfg = FX.metal_config(p, luts)
    cfg.pop('out2', None)
    cfg['primary'] = True
    cfg['luts'] = luts
    cfg['weights'] = w
    cfg['null_encode'] = True
    # [perf] journal K8: the reader starts AT the frame (ss = n / fps is an exact tick of the track's timescale): any lead
    # reaches into the previous frame's interval and, before a keyframe, makes the decoder run the whole previous GOP
    cfg['read_lead'] = float(os.environ.get('KDL_PREVIEW_LEAD', 0.0))
    cfg['dump_frame'] = 0
    tmpd = tempfile.mkdtemp(dir=os.path.join(root, 'tmp'))
    cfg['dump_dir'] = tmpd
    cfg['out'] = os.path.join(tmpd, 'none.mov')
    want = ['X'] if out == 'rgb' and not size else (['out'] if out != 'rgb' else [])
    if out == 'rgb' and size:
        cfg['dump_x_size'] = [int(size[0]), int(size[1])]     # [perf] journal K7: the cell, not the 66 MB picture
    fkey = _frame_key(source, frame)
    fpath = os.path.join(root, 'frames', fkey + '.raw')
    cached = os.path.exists(fpath) and not cfg.get('denoise')
    if cached:
        cfg['input_raw'] = fpath
        os.utime(fpath)
    else:
        want = want + ([] if cfg.get('denoise') else ['in'])
    cfg['dump_only'] = want
    cp = os.path.join(tmpd, 'cfg.json')
    with open(cp, 'w') as f:
        json.dump(cfg, f)
    r = subprocess.run([p.tool, cp], capture_output=True, text=True)
    t3 = time.perf_counter()
    try:
        if r.returncode != 0:
            raise FX.ExportError('the native still failed: ' + r.stderr.strip()[-400:])
        W, H = p.canvas
        if 'in' in want and os.path.exists(os.path.join(tmpd, 'in_0.raw')):
            os.replace(os.path.join(tmpd, 'in_0.raw'), fpath)
            _evict(os.path.join(root, 'frames'), float(o.get('cache_gb', 2.0)) * (1 << 30), keep={fpath})
        if out == 'rgb' and size:
            img = np.fromfile(os.path.join(tmpd, 'Xs_0.raw'), dtype='<u2').reshape(int(size[1]), int(size[0]), 3)
        elif out == 'rgb':
            img = np.fromfile(os.path.join(tmpd, 'X_0.raw'), dtype='<u2').reshape(H, W, 4)[..., :3]
        else:
            a = np.fromfile(os.path.join(tmpd, 'out_0.raw'), dtype='<u2')
            img = {'y': (a[:W * H] >> 6).reshape(H, W), 'cbcr': (a[W * H:] >> 6).reshape(H // 2, W // 2, 2)}
    finally:
        for f in os.listdir(tmpd):
            os.remove(os.path.join(tmpd, f))
        os.rmdir(tmpd)
    t4 = time.perf_counter()
    return {'image': img, 'seconds': round(t4 - t0, 4), 'decoded_cached': cached, 'luts_cached': luts_hit, 'luts': len(luts),
            'stages': {'plan': round(t1 - t0, 4), 'bake': round(t2 - t1, 4), 'gpu_process': round(t3 - t2, 4), 'read': round(t4 - t3, 4)}}


def area(img, size):
    """Area average to (w, h) (integer factor blocks, then nearest for the remainder); uint16 in, uint16 out."""
    H, W = img.shape[:2]
    w, h = size
    fy, fx = max(1, H // h), max(1, W // w)
    a = img[:h * fy, :w * fx].reshape(h, fy, w, fx, -1).mean(axis=(1, 3))
    return np.rint(a).astype(np.uint16)


def _cell_key(c, size, options):
    return hashlib.sha1(json.dumps([os.path.abspath(c['source']), round(float(c['time_s']), 4), c.get('grade'), c.get('look'),
                                    c.get('look_strength'), size, options], sort_keys=True, default=str).encode()).hexdigest()


def sheet(cells, size=(480, 270), jobs=6, options=None, on_cell=None, first=None):
    """Graded cells for a contact sheet; unchanged cells come from memory. jobs: stills rendered at once (6 measured
    best on an M3 Max; the GPU pass is ~10 ms, the rest is process start, LUT bake and file reading).
    [latency] on_cell(i, result) is called as each cell is ready (from a worker thread; cells from memory first), so a
    caller can show the sheet filling in take by take instead of all at once. first: indices of the cells on screen,
    rendered before the others (visible first). The returned list keeps the cells' order; the pictures are the same."""
    keys = [_cell_key(c, size, options) for c in cells]
    order = []
    for i in list(first or []) + list(range(len(cells))):
        if 0 <= i < len(cells) and i not in order:
            order.append(i)
    results = [None] * len(cells)
    todo = []
    for i in order:
        with _mem_lock:
            hit = _mem.get(keys[i])
        if hit is not None:
            results[i] = dict(hit, seconds=0.0, reused=True)
            if on_cell:
                on_cell(i, results[i])
        else:
            todo.append(i)

    def one(i):
        c = cells[i]
        res = still(c['source'], c['time_s'], c['grade'], c.get('look'), c.get('look_strength'), options=options, size=size)
        res['reused'] = False
        with _mem_lock:
            _mem[keys[i]] = res
            while len(_mem) > 512:
                _mem.pop(next(iter(_mem)))
        results[i] = res
        if on_cell:
            on_cell(i, res)
        return res
    if todo:
        with ThreadPoolExecutor(max(1, jobs)) as ex:
            list(ex.map(one, todo))       # the pool starts them in this order: visible cells first
    return results


def clear():
    with _mem_lock:
        _mem.clear()
