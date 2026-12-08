#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Tool test: a whole cut made in one pass through the fast exporter (src/agent/README.md "A whole cut in one pass";
agentic/autoedit/export.py cut_path / _render_cut_fast, fastexport.py run_cut / estimate_cut), and the steadied
8-bit source converted on decode.

Synthetic only (made in OUT, deleted with it): three 10 s 1920x1080 10-bit 4:2:2 full-range HEVC takes of an analytic
textured scene; every frame carries its own frame number in two rows of large blocks (bits and their inverse) that
move with the camera; the PCM sound beeps for 20 ms at the start of frames 12, 36, 60, ... One take has a scripted
shaky camera and is steadied (steady.survey + steady.use at 4 %). A library (clips.json, grades.json, an EDL) as the
app writes it; the cut: take A 30..150 (no look), take B 50..140 (warm-pastel), take C 20..170 (steadied, +0.4 stop,
soft-coral), delivered at 720p, AAC 96k, pre-render grid of 48 frames (so a shot has head, whole and tail pieces).

  plan       export.py plan: one pass, film words, size and time estimates (later compared with the actual export)
  prerender  take A's grid segments made in the background first (fastexport.prerender): the cut reuses them
  frames     the file has exactly the cut's frames, 1280x720, Rec.709 tags, hvc1, sound present
  cuts       every frame's number read from its blocks: each output frame is the right source frame of the right
             take (cut points frame-exact)
  looks      each shot's patches (mean RGB of 6 regions, 10-bit codes) against the same frames exported alone through
             the exporter at the same size (its own route: a partial plan, no cache); the shots differ from each other
  sync       every beep in the file against the frame whose number it belongs to: within one frame
  steadied   take C's residual shake in the cut against the camera's (phase correlation, % of the width)
  cache      the same cut again: every piece reused; take B's look changed: only B's pieces made again
  fallback   a dissolve, a speed change, titles, an 8-bit 4:2:0 shot: the whole cut the slower way, said in film words
             (and the steadying that path cannot make is said)
  convert    an 8-bit 4:2:0 video-range take with a chosen crop: exported steadied (converted on decode); an identity
             track against the ffmpeg chain unsteadied: mean level and mean difference in 10-bit codes

usage: cutexport.py --out DIR [--keep]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
AUTO = os.path.normpath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTO)
sys.path.insert(0, HERE)
import numpy as np  # noqa: E402

os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(HERE)))), '_build', os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(HERE))))))
for _n in ('ffmpeg', 'ffprobe'):
    _c = os.path.expanduser('~/CraftRoot/bin/' + _n)
    if not os.environ.get(_n.upper()) and os.access(_c, os.X_OK):
        os.environ[_n.upper()] = _c
FF = os.environ.get('FFMPEG', 'ffmpeg')
FPS = 24
W, H = 1920, 1080
BITS = 10
FAILS = []
NUM = {}


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)
    return ok


# ------------------------------------------------------------------------------------------------ synthetic takes

def block_boxes():
    """the code blocks: two rows of BITS blocks (bits, inverse), 112 px squares, in world pixels around the centre"""
    out = []
    for row in (0, 1):
        for i in range(BITS):
            x0 = W / 2 - BITS * 150 / 2 + i * 150 + 19
            y0 = H / 2 - 150 + row * 170
            out.append((row, i, x0, y0, 112))
    return out


def make_take(path, poses, seed_shift=0.0, eight_bit=False):
    import steadyrender as sr
    n = len(poses)
    if eight_bit:
        venc = ['-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-color_range', 'tv', '-crf', '12', '-g', '24']
        ipf = 'yuv422p10le'
    else:
        venc = ['-c:v', 'hevc_videotoolbox', '-profile:v', 'main42210', '-pix_fmt', 'p210le', '-q:v', '80', '-g', '24',
                '-color_range', 'pc']
        ipf = 'yuv422p10le'
    cmd = [FF, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', ipf, '-s', '%dx%d' % (W, H),
           '-r', str(FPS), '-i', '-', '-f', 'lavfi', '-i',
           "aevalsrc='0.5*sin(2*PI*1000*t)*lt(mod(t-0.5\\,1)\\,0.02)*gte(t\\,0.5)':s=48000:d=%g" % (n / FPS)] + venc + [
        '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709'] + (['-tag:v', 'hvc1'] if not eight_bit else []) + [
        '-c:a', 'pcm_s16le', '-shortest', path]
    pr = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    boxes = block_boxes()
    for i in range(n):
        tx, ty, th = poses[i]
        Y, Cb, Cr = sr.render_frame(tx, ty, th, W, H)
        Y = np.clip(Y * 0.8 + 0.1 + seed_shift, 0, 1)
        for row, b, x0, y0, s in boxes:
            bit = (i >> b) & 1
            on = bit if row == 0 else 1 - bit
            xa, ya = int(round(x0 - tx)), int(round(y0 - ty))
            Y[ya:ya + s, xa:xa + s] = 0.88 if on else 0.08
            Cb[ya:ya + s, xa:xa + s] = 0.5
            Cr[ya:ya + s, xa:xa + s] = 0.5
        q = lambda a: np.clip(np.rint(a * 1023), 0, 1023).astype('<u2')
        pr.stdin.write(q(Y).tobytes() + q(0.5 * (Cb[:, 0::2] + Cb[:, 1::2])).tobytes() + q(0.5 * (Cr[:, 0::2] + Cr[:, 1::2])).tobytes())
    pr.stdin.close()
    if pr.wait() != 0:
        raise SystemExit('could not encode the synthetic take')
    return path


def shaky(n):
    t = np.arange(n) / FPS
    tx = 7 * np.sin(2 * np.pi * 3.7 * t) + 4 * np.sin(2 * np.pi * 6.1 * t + 1) + 3 * t
    ty = 5 * np.sin(2 * np.pi * 2.9 * t + 0.4)
    return np.stack([tx, ty, 0.0008 * np.sin(2 * np.pi * 2.3 * t)], 1)


def still(n):
    return np.zeros((n, 3))


# ------------------------------------------------------------------------------------------------ reading the file

def gray(path, w=480, h=270):
    r = subprocess.run([FF, '-hide_banner', '-loglevel', 'error', '-i', path, '-map', '0:v:0', '-vf', 'scale=%d:%d:flags=area' % (w, h),
                        '-pix_fmt', 'gray', '-f', 'rawvideo', '-'], capture_output=True)
    return np.frombuffer(r.stdout, np.uint8).reshape(-1, h, w).astype(np.float32)


def read_codes(frames, shifts=None):
    """the frame number in each frame's blocks (bits row brighter than the inverse row); sampled in the blocks' middle"""
    h, w = frames.shape[1:]
    sx, sy = w / float(W), h / float(H)
    boxes = block_boxes()
    out = []
    for k, f in enumerate(frames):
        v = {}
        for row, b, x0, y0, s in boxes:
            cx, cy = (x0 + s / 2) * sx, (y0 + s / 2) * sy
            r = max(2, int(s * sx * 0.2))
            v[(row, b)] = float(f[int(cy) - r:int(cy) + r, int(cx) - r:int(cx) + r].mean())
        out.append(sum((1 << b) for b in range(BITS) if v[(0, b)] > v[(1, b)]))
    return out


def shake(frames):
    """residual shake (% of the width, as steadyrender.shake_pct) measured on the rows above the code blocks: the
    blocks repeat every 150 px, and phase correlation of two nearly equal frames can lock onto that period"""
    import steady
    import steadyrender as sr
    band = (0, int(frames.shape[1] * 0.3))
    dx, dy = sr.motion(frames, rows=band)
    w, h = frames.shape[2], band[1]
    P = np.zeros((len(frames), 3))
    P[1:, 0] = np.cumsum(dx) / w
    P[1:, 1] = np.cumsum(dy) / h
    return steady.jitter_pct(P, FPS, w / float(frames.shape[1]))


def rgb10(path, idx, w=1280, h=720):
    r = subprocess.run([FF, '-hide_banner', '-loglevel', 'error', '-i', path, '-vf', 'select=eq(n\\,%d),format=rgb48le' % idx,
                        '-frames:v', '1', '-f', 'rawvideo', '-'], capture_output=True)
    return np.frombuffer(r.stdout, '<u2').reshape(h, w, 3).astype(np.float64) / 64.0


PATCHES = [(0.12, 0.12), (0.78, 0.12), (0.12, 0.8), (0.78, 0.8), (0.45, 0.1), (0.45, 0.85)]


def patches(img):
    h, w = img.shape[:2]
    return np.array([img[int(y * h):int(y * h) + 40, int(x * w):int(x * w) + 40].reshape(-1, 3).mean(0) for x, y in PATCHES])


def beeps(path):
    r = subprocess.run([FF, '-hide_banner', '-loglevel', 'error', '-i', path, '-map', '0:a:0', '-ac', '1', '-ar', '48000', '-f', 'f32le', '-'],
                       capture_output=True)
    a = np.abs(np.frombuffer(r.stdout, '<f4'))
    env = np.convolve(a, np.ones(48) / 48, 'same')
    on = env > 0.1
    starts = np.flatnonzero(on[1:] & ~on[:-1]) + 1
    return starts / 48000.0


def probe(path):
    r = subprocess.run([os.environ.get('FFPROBE', 'ffprobe'), '-v', 'error', '-show_entries',
                        'stream=codec_type,codec_name,codec_tag_string,nb_frames,width,height,color_primaries,color_transfer,color_space,avg_frame_rate',
                        '-show_entries', 'format=duration', '-of', 'json', path], capture_output=True, text=True)
    return json.loads(r.stdout or '{}')


# ------------------------------------------------------------------------------------------------ the library and job

def write_library(lib, takes, grades):
    json.dump([{'clip': k, 'name': v['name'], 'source_path': v['path'], 'duration_s': v['frames'] / float(FPS),
                'width': W, 'height': H, 'camera_settings_at_start': {'iso': 800}} for k, v in takes.items()], open(os.path.join(lib, 'clips.json'), 'w'))
    json.dump({'version': 2, 'grades': grades}, open(os.path.join(lib, 'grades.json'), 'w'))


def write_job(lib, name, segs, extra=None):
    edl = os.path.join(lib, 'edl-%s.json' % name)
    json.dump({'title': 'Cut test', 'segments': segs}, open(edl, 'w'))
    job = {'title': 'Cut test', 'id': name, 'dest': os.path.join(lib, 'movies', name), 'preset': 'deliver', 'mode': 'cut',
           'cache': lib, 'grades': os.path.join(lib, 'grades.json'), 'edl': edl, 'fps': '24/1',
           'deliver': {'frame': '720p', 'height': 720, 'quality': 70, 'aac': 96, 'label': '720p'},
           'cut_fx': {'segment_frames': 48}}
    job.update(extra or {})
    jp = os.path.join(lib, 'job-%s.json' % name)
    json.dump(job, open(jp, 'w'))
    return jp, job


def export_py(*args):
    r = subprocess.run([sys.executable, os.path.join(AUTO, 'export.py')] + list(args), capture_output=True, text=True, env=os.environ)
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    lib = os.path.join(out, 'library')
    os.makedirs(lib, exist_ok=True)
    # a fresh state every run (the synthetic takes are kept with --keep: making them takes a minute)
    for d in ('movies', 'steady', 'steadycache'):
        shutil.rmtree(os.path.join(lib, d), ignore_errors=True)
    for d in ('work', 'prerender'):
        shutil.rmtree(os.path.join(out, d), ignore_errors=True)
    for f in ('speedbook.json',):
        if os.path.exists(os.path.join(out, f)):
            os.remove(os.path.join(out, f))
    os.environ.update({'KDL_EXPORT_WORK': os.path.join(out, 'work'), 'KDL_PRERENDER': os.path.join(out, 'prerender'),
                       'KDL_EXPORT_SPEED': os.path.join(out, 'speedbook.json'), 'KDL_ARTIST_PREFS': os.path.join(out, 'prefs.json'),
                       'KDL_SCRUB_CACHE': os.path.join(out, 'scrub'), 'KDL_EXPORT_WATCH_PARENT': '0'})
    import fastexport as fx
    import export as EX
    import steady
    check('the native exporter is there', fx.native_tool() is not None, fx.native_tool())
    n = 10 * FPS
    takes = {}
    t0 = time.time()
    for key, poses, shift in (('A', still(n), 0.0), ('B', still(n), -0.04), ('C', shaky(n), 0.03)):
        p = os.path.join(lib, 'take%s.mov' % key)
        if not os.path.exists(p):
            make_take(p, poses, shift)
        takes[key] = {'path': p, 'frames': n, 'name': 'Take %s' % key, 'poses': poses}
    print('made the takes in %.1f s' % (time.time() - t0), flush=True)
    sv = steady.survey(takes['C']['path'], os.path.join(lib, 'steadycache'), force=True)
    used = steady.use(lib, takes['C']['path'], 4.0, words='steady it within 4 %', cache=os.path.join(lib, 'steadycache'))
    check('take C steadied at 4 % (steady.use)', bool(used.get('track')) and used['cropUsed'] <= 4.0 + 1e-6,
          'crop used %.2f %%, shake %.3f -> %.3f %%' % (used.get('cropUsed', -1), used.get('shakeBefore', -1), used.get('shakeAfter', -1)))
    grades = {'A@1': {'exposure': 0.0, 'saturation': 1.0},
              'B@2': {'exposure': 0.0, 'saturation': 1.0, 'look': {'name': 'warm-pastel', 'strength': 1.0}},
              'C@3': {'exposure': 0.4, 'saturation': 1.0, 'look': {'name': 'soft-coral', 'strength': 1.0}}}
    write_library(lib, takes, grades)
    segs = [{'clip': 'A', 'in_s': 30 / 24.0, 'out_s': 150 / 24.0, 'grade': 'A@1'},
            {'clip': 'B', 'in_s': 50 / 24.0, 'out_s': 140 / 24.0, 'grade': 'B@2'},
            {'clip': 'C', 'in_s': 20 / 24.0, 'out_s': 170 / 24.0, 'grade': 'C@3'}]
    spans = [(30, 150), (50, 140), (20, 170)]
    total = sum(b - a for a, b in spans)
    jp, job = write_job(lib, 'cut1', segs)

    # ---------------------------------------------------------------- plan
    t1 = time.time()
    r = export_py('plan', jp)
    pl = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    plan_s = time.time() - t1
    check('plan: the cut goes in one pass, said in film words', pl.get('path') == 'one pass' and 'one pass' in pl.get('line', '')
          and 'Take C is steadied' in pl.get('line', ''), '%s (%.1f s to plan)' % (pl.get('line'), plan_s) if pl else r.stderr[-800:])
    check('plan: size and time estimated', bool(pl.get('bytes')) and bool(pl.get('seconds')),
          'about %s bytes (%s..%s), %s s (%s..%s), basis %s' % (pl.get('bytes'), pl.get('bytes_low'), pl.get('bytes_high'), pl.get('seconds'),
                                                                  pl.get('seconds_low'), pl.get('seconds_high'), pl.get('basis')))

    # ---------------------------------------------------------------- prerender of take A's grid segments
    shots = EX.cut_shots(EX._prepare(jp))
    o = EX.cut_options(EX._prepare(jp), shots)
    pA = fx.cut_shot_plan(shots[0], o)
    pr = fx.prerender(pA)
    check('prerender: take A filled in the background', pr['complete'], pr)

    # ---------------------------------------------------------------- run
    t1 = time.time()
    r = export_py('run', jp)
    run_s = time.time() - t1
    st = json.load(open(os.path.join(job['dest'], '.export', 'state.json')))
    files = [f for f in os.listdir(job['dest']) if f.endswith(('.mp4', '.mov'))]
    outp = os.path.join(job['dest'], files[0]) if files else ''
    d0 = next(iter(st.get('done', {}).values()), {})
    check('run: made and checked', r.returncode == 0 and st.get('state') == 'done' and st.get('path') == 'one pass' and bool(outp),
          '%s; %s; %.1f s' % (st.get('line'), d0.get('engine'), run_s) if st else r.stderr[-600:])
    if not outp:
        return finish(out, a.keep)
    pre = d0.get('prerendered') or {}
    check('prerender reused by the cut (take A\'s whole segments)', pre.get('segments', 0) >= 2,
          '%s of %s pieces reused' % (pre.get('segments'), pre.get('of')))
    NUM['estimate'] = {'bytes': pl.get('bytes'), 'actual_bytes': os.path.getsize(outp), 'seconds': pl.get('seconds'), 'actual_seconds': round(run_s, 1)}
    print('estimate against the export: size %.1f MB est. vs %.1f MB made (%+.0f %%); time %.1f s est. vs %.1f s (first run, part prerendered)' % (
        pl['bytes'] / 1e6, os.path.getsize(outp) / 1e6, 100 * (pl['bytes'] / os.path.getsize(outp) - 1), pl['seconds'], run_s), flush=True)

    # ---------------------------------------------------------------- frames, tags
    pj = probe(outp)
    v = next((s for s in pj.get('streams', []) if s.get('codec_type') == 'video'), {})
    au = next((s for s in pj.get('streams', []) if s.get('codec_type') == 'audio'), {})
    check('frames: exactly the cut\'s frames at 720p, tags, hvc1, sound', int(v.get('nb_frames') or 0) == total and (v.get('width'), v.get('height')) == (1280, 720)
          and v.get('color_primaries') == 'bt709' and v.get('codec_tag_string') == 'hvc1' and au.get('codec_name') == 'aac',
          '%s frames (want %d), %sx%s, %s, %s, sound %s' % (v.get('nb_frames'), total, v.get('width'), v.get('height'), v.get('color_primaries'),
                                                         v.get('codec_tag_string'), au.get('codec_name')))
    # no full-size picture anywhere: the work and cache folders hold only 720p pieces
    big = []
    for root in (os.path.join(out, 'work'), os.path.join(out, 'prerender'), job['dest']):
        for dp, _, ns in os.walk(root):
            for nm in ns:
                if nm.endswith('.mov') or nm.endswith('.mp4'):
                    q = probe(os.path.join(dp, nm))
                    vv = next((s for s in q.get('streams', []) if s.get('codec_type') == 'video'), {})
                    if vv.get('width') == W:
                        big.append(nm)
    check('no full-size picture file made on the way', not big, big[:4])

    # ---------------------------------------------------------------- cut points
    g = gray(outp)
    codes = read_codes(g)
    want = [f for a_, b_ in spans for f in range(a_, b_)]
    bad = [(j, codes[j], want[j]) for j in range(min(len(codes), len(want))) if codes[j] != want[j]]
    check('cuts: every frame is the right source frame (cut points frame-exact)', len(codes) == len(want) and not bad,
          '%d frames read, %d wrong %s; around the cuts: %s' % (len(codes), len(bad), bad[:5],
                                                              [codes[j] for j in (119, 120, 209, 210)] if len(codes) > 210 else ''))

    # ---------------------------------------------------------------- looks
    starts = np.cumsum([0] + [b - a for a, b in spans])
    means = []
    worst = 0.0
    for k, ((a_, b_), sh) in enumerate(zip(spans, shots)):
        mid = (b_ - a_) // 2
        ref = os.path.join(out, 'ref%d.mov' % k)
        oo = {'quality': 70, 'record': False, 'verify': False, 'cache': False, 'work': os.path.join(out, 'work'), 'size': (1280, 720),
              'ss': a_ / 24.0, 't': (b_ - a_) / 24.0}
        if sh.get('stab'):
            oo['stab'] = sh['stab']
        p = fx.plan_clip(sh['source'], sh['grade'], look=sh.get('look'), look_strength=sh.get('look_strength'), options=oo)
        fx.run(p, ref)
        pc = patches(rgb10(outp, int(starts[k] + mid)))
        pr_ = patches(rgb10(ref, mid))
        d = float(np.max(np.abs(pc - pr_)))
        worst = max(worst, d)
        means.append(pc.mean(0))
        print('  shot %d patches (R, G, B mean, 10-bit): cut %s, alone %s, worst patch difference %.2f' % (
            k + 1, np.round(pc.mean(0), 1), np.round(pr_.mean(0), 1), d), flush=True)
    sep = min(float(np.max(np.abs(means[i] - means[j]))) for i in range(3) for j in range(i + 1, 3))
    # two separate lossy encodes of the same frames (other keyframes, other neighbours): about 2 codes apart on 40 px patches
    check('looks: each shot\'s patches = the shot exported alone with its look', worst <= 3.0, 'worst patch difference %.2f codes' % worst)
    check('looks: the three shots differ (each has its own)', sep > 15, 'smallest difference between shots %.1f codes' % sep)

    # ---------------------------------------------------------------- sync
    bt = beeps(outp)
    errs = []
    for t in bt:
        j = int(round(t * FPS))
        # the beep belongs to the source frame 12 + 24 k: find where that frame sits in the cut
        cands = [jj for jj in range(max(0, j - 3), min(len(codes), j + 4)) if codes[jj] % 24 == 12]
        if cands:
            errs.append(abs(t - cands[0] / float(FPS)))
    check('sync: every beep within one frame of its picture', len(errs) >= 10 and max(errs) < 1.0 / FPS,
          '%d beeps, worst %.1f ms, mean %.1f ms' % (len(errs), 1e3 * max(errs or [1]), 1e3 * float(np.mean(errs or [1]))))

    # ---------------------------------------------------------------- steadied
    import steadyrender as sr
    gc = g[starts[2]:starts[3]]
    src_g = gray(takes['C']['path'])[spans[2][0]:spans[2][1]]
    s_cut, s_src = shake(gc), shake(src_g)
    check('steadied: take C is steadied in the cut', s_cut < 0.5 * s_src, 'residual shake %.3f %% in the cut, %.3f %% as filmed' % (s_cut, s_src))

    # ---------------------------------------------------------------- cache reuse
    t1 = time.time()
    shutil.rmtree(job['dest'], ignore_errors=True)
    r2 = export_py('run', jp)
    t_same = time.time() - t1
    st2 = json.load(open(os.path.join(job['dest'], '.export', 'state.json')))
    d2 = next(iter(st2.get('done', {}).values()), {})
    p2 = d2.get('prerendered') or {}
    check('cache: the same cut again reuses every piece', r2.returncode == 0 and p2.get('segments') == p2.get('of') and p2.get('of'),
          '%s of %s pieces reused, %.1f s' % (p2.get('segments'), p2.get('of'), t_same))
    grades['B@2']['look'] = {'name': 'filmic-soft', 'strength': 1.0}
    write_library(lib, takes, grades)
    shutil.rmtree(job['dest'], ignore_errors=True)
    t1 = time.time()
    r3 = export_py('run', jp)
    t_one = time.time() - t1
    st3 = json.load(open(os.path.join(job['dest'], '.export', 'state.json')))
    d3 = next(iter(st3.get('done', {}).values()), {})
    p3 = d3.get('prerendered') or {}
    pieces_b = len(fx.cut_ranges(pA, 50, 140))
    check('cache: B\'s look changed: only B\'s pieces made again', r3.returncode == 0 and p3.get('of', 0) - p3.get('segments', 0) == pieces_b,
          '%s of %s pieces reused (B has %d), %.1f s (all made: %.1f s; all reused: %.1f s)' % (
              p3.get('segments'), p3.get('of'), pieces_b, t_one, run_s, t_same))

    # ---------------------------------------------------------------- the size card's ladder for the cut
    import deliver
    t1 = time.time()
    lad = deliver.sizes(jp, frames=[720], qualities=[82, 64, 52], emit=lambda d: None)
    rows = lad.get('rows') or []
    check('sizes: the ladder for the whole cut, its path said', lad.get('path') == 'one pass' and len(rows) >= 2
          and all(r.get('seconds') for r in rows) and 'one pass' in lad.get('line', ''),
          '%.1f s; %s; %s' % (time.time() - t1, [(r['words'], r['size'], r.get('time')) for r in rows], lad.get('line')))
    r720 = next((r for r in rows if r['height'] == 720 and r['quality'] == 64), None)
    if r720:
        # the row against the cut actually made at that setting (B now has its second look)
        jq, jobq = write_job(lib, 'cutq', segs, {'deliver': {'frame': '720p', 'height': 720, 'quality': 64, 'aac': 96, 'label': '720p'}})
        export_py('run', jq)
        fq = [f for f in os.listdir(jobq['dest']) if f.endswith('.mp4')]
        vb = os.path.getsize(os.path.join(jobq['dest'], fq[0])) - 96000 * total / 24.0 / 8 if fq else 0
        err = 100.0 * (r720['video_bytes'] / max(vb, 1) - 1)
        NUM['ladder_720p_q64'] = {'estimate': r720['video_bytes'], 'made_video_about': int(vb), 'error_pct': round(err, 1)}
        check('sizes: the 720p row against the cut made at that setting', abs(err) <= max(r720['error_pct'], 15),
              'estimated %.1f MB of picture, made about %.1f MB (%+.0f %%; the row says within %d %%)' % (
                  r720['video_bytes'] / 1e6, vb / 1e6, err, r720['error_pct']))

    # ---------------------------------------------------------------- fallback
    def plan_words(segs2, extra=None, name='fb'):
        jp2, _ = write_job(lib, name, segs2, extra)
        rr = export_py('plan', jp2, '--no-sample')
        try:
            return json.loads(rr.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {'line': rr.stderr[-500:]}
    s_mix = [dict(segs[0], mix=True)] + segs[1:]
    q = plan_words(s_mix, name='fb-mix')
    check('fallback: a dissolve sends the whole cut the slower way, said with why', q.get('path') == 'slower' and 'dissolve' in q.get('line', '')
          and 'steadying you chose for Take C' in q.get('line', ''), q.get('line'))
    jpm = os.path.join(lib, 'job-fb-mix.json')
    lm = deliver.sizes(jpm, frames=[720], qualities=[70], emit=lambda d: None)
    check('fallback: the size card says the slower way and why its times differ', lm.get('path') == 'slower'
          and 'slower way' in lm.get('line', '') and 'dissolve' in lm.get('line', ''), '%s; rows %s' % (
              lm.get('line'), [(r['words'], r['size'], r.get('time')) for r in lm.get('rows') or []]))
    q = plan_words([dict(segs[0], speed=0.5)] + segs[1:], name='fb-speed')
    check('fallback: a speed change', q.get('path') == 'slower' and 'another speed' in q.get('line', ''), q.get('line'))
    q = plan_words(segs, {'titles': 2}, name='fb-titles')
    check('fallback: titles', q.get('path') == 'slower' and 'titles' in q.get('line', ''), q.get('line'))
    p8 = os.path.join(lib, 'take8.mp4')
    if not os.path.exists(p8):
        make_take(p8, shaky(n), 0.0, eight_bit=True)
    takes['E'] = {'path': p8, 'frames': n, 'name': 'Take E'}
    write_library(lib, takes, dict(grades, **{'E@4': {'exposure': 0.0, 'saturation': 1.0}}))
    q = plan_words(segs + [{'clip': 'E', 'in_s': 1.0, 'out_s': 3.0, 'grade': 'E@4'}], name='fb-8bit')
    check('fallback: an 8-bit 4:2:0 shot (not steadied)', q.get('path') == 'slower' and '10-bit' in q.get('line', ''), q.get('line'))

    # ---------------------------------------------------------------- convert on decode (8-bit 4:2:0, steadied)
    steady.survey(p8, os.path.join(lib, 'steadycache'), force=True)
    u8 = steady.use(lib, p8, 4.0, words='steady it', cache=os.path.join(lib, 'steadycache'))
    jp8 = os.path.join(lib, 'job-8bit.json')
    job8 = {'title': 'Cut test', 'id': 'e8', 'dest': os.path.join(lib, 'movies', 'e8'), 'preset': 'deliver', 'mode': 'clips',
            'cache': lib, 'grades': os.path.join(lib, 'grades.json'), 'deliver': {'height': 720, 'quality': 70, 'aac': 96, 'label': '720p'},
            'items': [{'clip': 'E', 'name': 'Take E', 'in_s': 0.0, 'out_s': None, 'grade': 'E@4'}]}
    json.dump(job8, open(jp8, 'w'))
    q = json.loads(export_py('plan', jp8, '--no-sample').stdout.strip().splitlines()[-1])
    r8 = export_py('run', jp8)
    st8 = json.load(open(os.path.join(job8['dest'], '.export', 'state.json')))
    d8 = next(iter(st8.get('done', {}).values()), {})
    f8 = d8.get('path')
    s8 = shake(gray(f8)) if f8 and os.path.exists(f8) else -1
    s8src = shake(gray(p8))
    check('convert: an 8-bit 4:2:0 take with a chosen crop is exported steadied', r8.returncode == 0 and d8.get('ok') and d8.get('engine') == 'metal'
          and 0 <= s8 < 0.5 * s8src and 'steadied' in q.get('line', ''),
          'plan "%s"; %s; residual shake %.3f %% vs %.3f %% as filmed' % (q.get('line'), d8.get('check'), s8, s8src))
    # the converted picture against the ffmpeg chain: an identity track (nothing moves)
    ident = json.load(open(u8['track']))
    ident['frames'] = [[0.5, 0.5, 0.0, 1.0] + ([0.0] if len(f) > 4 else []) for f in ident['frames']]
    idp = os.path.join(out, 'identity.kdsteady.json')
    json.dump(ident, open(idp, 'w'))
    g8 = {'exposure': 0.2, 'saturation': 1.0}
    base = {'quality': 80, 'record': False, 'verify': False, 'cache': False, 'work': os.path.join(out, 'work'), 'ss': 2.0, 't': 2.0}
    pm = fx.plan_clip(p8, g8, options=dict(base, stab=idp))
    pf = fx.plan_clip(p8, g8, options=dict(base, engine='ffmpeg'))
    fx.run(pm, os.path.join(out, 'conv-metal.mov'))
    fx.run(pf, os.path.join(out, 'conv-ffmpeg.mov'))
    ds, lv = [], []
    for i in (5, 24, 40):
        x, y = rgb10(os.path.join(out, 'conv-metal.mov'), i, W, H), rgb10(os.path.join(out, 'conv-ffmpeg.mov'), i, W, H)
        ds.append(np.abs(x - y))
        lv.append((x.mean(), y.mean()))
    dd = np.concatenate([d_.ravel() for d_ in ds])
    NUM['convert'] = {'mean_diff': round(float(dd.mean()), 3), 'p99': round(float(np.percentile(dd, 99)), 2),
                      'level_metal': round(float(np.mean([l_[0] for l_ in lv])), 2), 'level_ffmpeg': round(float(np.mean([l_[1] for l_ in lv])), 2)}
    check('convert: the converted picture matches the ffmpeg chain (identity track)', pm.engine == 'metal' and pm.decode
          and abs(NUM['convert']['level_metal'] - NUM['convert']['level_ffmpeg']) < 2.5 and NUM['convert']['mean_diff'] < 4.0,
          'engine %s %s; mean level %.2f vs %.2f; mean difference %.2f, p99 %.1f codes (10-bit)' % (
              pm.engine, pm.decode, NUM['convert']['level_metal'], NUM['convert']['level_ffmpeg'], NUM['convert']['mean_diff'], NUM['convert']['p99']))
    return finish(out, a.keep)


def finish(out, keep):
    print('numbers: ' + json.dumps(NUM))
    print('\n%d failed%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    if not keep:
        for d in ('library', 'work', 'prerender', 'scrub'):
            shutil.rmtree(os.path.join(out, d), ignore_errors=True)
        for f in os.listdir(out):
            if f.endswith('.mov'):
                os.remove(os.path.join(out, f))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
