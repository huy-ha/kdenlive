#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The fast exporter (agentic/autoedit/fastexport.py + native/gradeexport): same picture as the ffmpeg chain, much
faster, honest about time and size before it starts, and it can be stopped.

  python3 agentic/dev/tooltests/exportspeed.py --out /some/scratch/dir [--tool PATH/gradeexport]

No running application and no camera footage: synthetic 10-bit 4:2:2 HEVC (VideoToolbox, full range, like the FX3)
and 8-bit 4:2:0 H.264 clips are made with ffmpeg. Without --tool the native exporter is built from the sources into
OUT/bin with native/build.sh (the same command agentic/dev/build.sh bundle runs). Checked:
  build      native/build.sh produces the tool; a second run says "up to date"
  exact      the Metal picture BEFORE encoding against the ffmpeg chain's uncompressed output, same frame, grain off:
             a strong glow, a three-node white-balance track, a wide (honey-like) glow at the automatic reduced
             resolution and at full resolution: mean |diff| < 0.5 ten-bit code and p99.9 < 2 for Y, Cb, Cr (the
             notebook's tolerance); for a reduced-resolution glow away from the picture border (the border band is
             reported: ffmpeg's recursive blur handles the border differently at each resolution)
  engines    a whole-clip export through each engine: checks pass (frames, tags, sound identical to the source)
  split      a piece split over two encoder sessions: same frames as the unsplit export, each at codec-noise level
             (the hardware encoder is not bit-deterministic, so bit identity is not a test)
  piece      ss / t pieces through both engines have the planned frame count; scratch goes to the cache folder,
             the export folder holds only the exports
  robust     no sound (both engines); out == source refused, camera file untouched; a failed check leaves no file
             and no speed sample; a 1-frame export does not widen the estimate; malformed speed books; a killed
             run's leftovers cleared
  fallback   an 8-bit 4:2:0 source goes through the ffmpeg chain (with the reason), and so does everything when the
             tool is missing
  progress   the callback reports rising frame counts up to the total, fps and seconds left
  cancel     both engines stop within 1.5 s of a cancel, raise Cancelled and leave no file behind
  estimate   with no measurement the lab numbers are used; after one export the same kind is estimated from it
             ('measured') and the next export's wall time lies inside the stated range (size too)
  prerender  (segment cache, segment_frames=48) prerender fills the cache / has nothing to do the second time; an
             export from it passes the checks with the same frames as an uncached export; joins: one pts step, a
             keyframe at every join, a clean full decode; a white-balance change re-renders only the segments it
             touches; a 960x540 + AAC deliverable straight from the camera file; the quick size estimate (within 30 %,
             instant the second time, exact after an export); eviction
Writes OUT/exportspeed.json (every number). Exit code 0 when every check passed.
"""
import argparse
import json
import re
import os
import shutil
import subprocess
import sys
import threading
import time

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
AUTOEDIT = os.path.join(ROOT, 'agentic', 'autoedit')
sys.path.insert(0, AUTOEDIT)

RESULTS = {}
FAILS = []


def check(name, ok, detail=''):
    print('%s %s %s' % ('PASS' if ok else 'FAIL', name, detail), flush=True)
    RESULTS.setdefault('checks', []).append({'name': name, 'ok': bool(ok), 'detail': detail})
    if not ok:
        FAILS.append(name)


def make_sources(out, ffmpeg):
    s422 = os.path.join(out, 'syn422.mov')
    if not os.path.exists(s422):
        # 10-bit 4:2:2 HEVC, full range, BT.709 tags, 23.976 fps, keyframe every 24 frames, PCM sound: an FX3-like clip
        # (softened like a lens picture: no 1-pixel edges)
        subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                        'testsrc2=s=1920x1080:r=24000/1001:d=6,format=yuv422p10le,gblur=sigma=1.2,noise=alls=3:allf=t', '-f', 'lavfi', '-i',
                        'sine=f=440:r=48000:d=6', '-c:v', 'hevc_videotoolbox', '-profile:v', 'main42210', '-pix_fmt', 'p210le', '-q:v', '55',
                        '-g', '24', '-color_range', 'pc', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709',
                        '-tag:v', 'hvc1', '-c:a', 'pcm_s16le', '-shortest', s422], check=True)
    s420 = os.path.join(out, 'syn420.mp4')
    if not os.path.exists(s420):
        subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=1920x1080:r=24000/1001:d=3',
                        '-f', 'lavfi', '-i', 'sine=f=330:r=48000:d=3', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', s420],
                        check=True)
    return s422, s420


def read_dump(path, w, h):
    """gradeexport's dump of its output buffer: 'x420' = Y plane (16-bit, 10 bits MSB-aligned) then CbCr interleaved."""
    a = np.fromfile(path, dtype='<u2')
    y = (a[:w * h] >> 6).reshape(h, w).astype(np.int32)
    c = (a[w * h:w * h + w * h // 2] >> 6).reshape(h // 2, w // 2, 2).astype(np.int32)
    return y, c[..., 0], c[..., 1]


def ffmpeg_frame(fx, graph, p, n, w, h):
    """Frame n of the ffmpeg chain's own uncompressed output (yuv420p10le, before any encoder)."""
    cmd = [fx.FFMPEG, '-hide_banner', '-loglevel', 'error', '-i', p.source, '-filter_complex', graph, '-map', '[v]',
           '-frames:v', str(n + 1), '-f', 'rawvideo', '-pix_fmt', 'yuv420p10le', '-']
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode()[-1500:])
    fs = w * h * 3 // 2 * 2
    a = np.frombuffer(r.stdout[n * fs:(n + 1) * fs], dtype='<u2').astype(np.int32)
    return a[:w * h].reshape(h, w), a[w * h:w * h * 5 // 4].reshape(h // 2, w // 2), a[w * h * 5 // 4:].reshape(h // 2, w // 2)


def _stats(a, b):
    d = np.abs(a - b)
    return {'mean': round(float(d.mean()), 4), 'p999': float(np.percentile(d, 99.9)), 'max': int(d.max()),
            'identical_pct': round(float((d == 0).mean() * 100), 2)}


def compare_prencode(fx, p, work, n, label):
    """Frame n, Metal (dumped before the encoder) against ffmpeg's uncompressed output. Whole frame strict; with a
    reduced-resolution glow, strict away from the picture border (2 glow sigmas), the border band only reported:
    ffmpeg's recursive blur treats the border differently at each resolution (about 0.8 % of the glow's peak at 1/4)."""
    luts = fx._bake(p, work, {})
    graph = fx._ffmpeg_graph(p, luts, work)
    w, h = p.canvas
    dump = os.path.join(work, 'dump_' + label)
    os.makedirs(dump, exist_ok=True)
    cfg = dict(fx.metal_config(p, luts), out=os.path.join(dump, 'enc.mov'), dump_frame=n, dump_dir=dump, t=1.0 + n / float(p.fps))
    cfgp = os.path.join(dump, 'cfg.json')
    with open(cfgp, 'w') as f:
        json.dump(cfg, f)
    r = subprocess.run([p.tool, cfgp], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-1500:])
    gm = read_dump(os.path.join(dump, 'out_%d.raw' % n), w, h)
    gf = ffmpeg_frame(fx, graph, p, n, w, h)
    shutil.rmtree(dump, ignore_errors=True)
    gsc = cfg.get('glow_scale', 1) if cfg.get('glow') else 1
    if gsc == 1:
        stats = {nm: _stats(x, y) for nm, x, y in zip(('Y', 'Cb', 'Cr'), gm, gf)}
    else:
        bd = int(np.ceil(2 * cfg['glow']['sigma']))
        stats = {}
        for nm, x, y, f in zip(('Y', 'Cb', 'Cr'), gm, gf, (1, 2, 2)):
            e = bd // f
            stats[nm] = _stats(x[e:-e, e:-e], y[e:-e, e:-e])
            stats[nm]['whole_frame'] = _stats(x, y)
    ok = all(s['mean'] < 0.5 and s['p999'] < 2 for s in stats.values())
    RESULTS.setdefault('exact', {})[label] = dict(stats, glow_scale=gsc)
    check('exact ' + label, ok, 'glow at 1/%d%s: %s' % (gsc, ', away from the border' if gsc > 1 else '', json.dumps(stats)))


def frames_y(fx, path):
    r = subprocess.run([fx.FFMPEG, '-hide_banner', '-loglevel', 'error', '-i', path, '-map', '0:v', '-vf', 'scale=480:270:flags=area',
                        '-f', 'rawvideo', '-pix_fmt', 'gray10le', '-'], capture_output=True)
    a = np.frombuffer(r.stdout, dtype='<u2').astype(np.int32)
    return list(a.reshape(-1, 270, 480))


def framemd5(fx, path):
    r = subprocess.run([fx.FFMPEG, '-hide_banner', '-loglevel', 'error', '-i', path, '-map', '0:v', '-f', 'framemd5', '-'], capture_output=True, text=True)
    return [l.split(',')[-1].strip() for l in r.stdout.splitlines() if l and not l.startswith('#')]


def cancel_test(fx, p, out, label):
    ev = threading.Event()
    seen = []

    def prog(d):
        seen.append(d)
        if d['frames_done'] > 0 and not ev.is_set():
            ev.set()
            seen.append({'cancel_at': time.time()})
    err = []

    def go():
        try:
            fx.run(p, out, prog, ev)
            err.append('finished')
        except fx.Cancelled:
            err.append(('cancelled', time.time()))
        except Exception as e:  # noqa: BLE001
            err.append(repr(e))
    th = threading.Thread(target=go)
    th.start()
    th.join(60)
    t_cancel = next((s['cancel_at'] for s in seen if 'cancel_at' in s), None)
    ok = bool(err) and isinstance(err[0], tuple) and t_cancel is not None
    lag = (err[0][1] - t_cancel) if ok else None
    left = [f for f in os.listdir(os.path.dirname(out)) if f.startswith(os.path.splitext(os.path.basename(out))[0]) or
            f.startswith('.' + os.path.splitext(os.path.basename(out))[0])]
    check('cancel ' + label, ok and lag < 1.5 and not left, 'result %s, stopped %.2f s after the cancel, files left %s' % (
        err[0] if err else None, lag if lag is not None else -1, left))


def robustness(fx, out, s422, grade, look, base, book):
    """The verifier's cases (2026-12-06): no sound, out == source, a failed check, a tiny export in the speed book,
    a malformed speed book, leftovers of a killed run."""
    rdir = os.path.join(out, 'robust')
    os.makedirs(rdir, exist_ok=True)
    mute = os.path.join(rdir, 'mute.mov')
    subprocess.run([fx.FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', s422, '-t', '2', '-map', '0:v', '-c', 'copy', mute], check=True)
    for eng in ('metal', 'ffmpeg'):
        try:
            pm = fx.plan_clip(mute, grade, look, None, None, dict(base, engine=eng, record=False))
            r = fx.run(pm, os.path.join(rdir, 'mute_%s.mov' % eng))
            check('no sound ' + eng, r['checks']['pass'] and r['engine'] == eng, str(r['checks']['fail']))
        except Exception as e:
            check('no sound ' + eng, False, repr(e)[:400])

    # out == source (also through another spelling of the path): refused, the camera file untouched
    src = os.path.join(rdir, 'cam.mov')
    subprocess.run([fx.FFMPEG, '-hide_banner', '-loglevel', 'error', '-y', '-i', s422, '-t', '2', '-c', 'copy', src], check=True)
    size0, md0 = os.path.getsize(src), subprocess.run(['md5', '-q', src], capture_output=True, text=True).stdout
    for target in (src, os.path.join(rdir, '.', 'cam.mov')):
        try:
            fx.export_clip(src, grade, target, look=look, options=dict(base, record=False))
            ok = False
        except fx.ExportError:
            ok = True
        check('out is the source refused', ok and os.path.getsize(src) == size0
              and subprocess.run(['md5', '-q', src], capture_output=True, text=True).stdout == md0, target)

    # a failed check: no final file, no partial, no speed sample
    n0 = len(fx.SpeedBook(book).load())
    real = fx.verify
    fx.verify = lambda path, p: dict(real(path, p), **{'pass': False, 'fail': ['forced']})
    try:
        fx.export_clip(src, grade, os.path.join(rdir, 'bad.mov'), look=look, options=dict(base))
        raised = False
    except fx.ExportError:
        raised = True
    finally:
        fx.verify = real
    left = [f for f in os.listdir(rdir) if f.startswith(('bad.', '.bad.'))]
    check('failed check keeps no file', raised and not left and len(fx.SpeedBook(book).load()) == n0, '%s %s' % (raised, left))

    # a 1-frame export in the speed book must not widen the estimate
    p1 = fx.plan_clip(s422, grade, look, None, None, dict(base, t=1.0 / 24))
    e0 = fx.estimate(3.0, p1.kind, fx.probe(s422), engine=p1.engine, book=book)
    fx.run(p1, os.path.join(rdir, 'one.mov'))
    e1 = fx.estimate(3.0, p1.kind, fx.probe(s422), engine=p1.engine, book=book)
    check('tiny export does not widen the estimate', e1['seconds_high'] <= e0['seconds_high'] * 1.05 + 0.1,
          'before %.1f..%.1f, after %.1f..%.1f' % (e0['seconds_low'], e0['seconds_high'], e1['seconds_low'], e1['seconds_high']))

    # malformed speed books: estimate still answers (lab basis)
    bad = os.path.join(rdir, 'badbook.json')
    oks = []
    for content in ('[]', '{"version": 1, "samples": {}}', '{"version": 1, "samples": [1, {"engine": "metal"}]}', 'nonsense'):
        with open(bad, 'w') as f:
            f.write(content)
        try:
            oks.append(fx.estimate(3.0, look, fx.probe(s422), book=bad)['basis'] == 'lab')
        except Exception:
            oks.append(False)
    check('malformed speed book', all(oks), str(oks))

    # leftovers of a killed run (same output) are cleared, nothing hidden stays in the export folder
    kdir = os.path.join(rdir, 'k')
    os.makedirs(kdir, exist_ok=True)
    kout = os.path.join(kdir, 'k.mov')
    open(os.path.join(kdir, '.k.partial.mov'), 'w').write('x')
    tag = 'k-' + fx.hashlib.sha1(kout.encode()).hexdigest()[:8]
    os.makedirs(base['work'], exist_ok=True)
    stale = os.path.join(base['work'], tag + '.v0.mov')
    open(stale, 'w').write('x')
    fx.run(fx.plan_clip(src, grade, look, None, None, dict(base, record=False)), kout)
    check('killed-run leftovers cleared', sorted(os.listdir(kdir)) == ['k.mov'] and not os.path.exists(stale), str(sorted(os.listdir(kdir))))
    shutil.rmtree(rdir, ignore_errors=True)


def prerender_checks(fx, out, s422, grade, look, wb, base):
    """[exportspeed2] the segment cache (pre-render) and the direct smaller deliverable"""
    cdir = os.path.join(out, 'prerender')
    shutil.rmtree(cdir, ignore_errors=True)
    opts = dict(base, cache=True, cache_dir=cdir, segment_frames=48, record=False)
    p = fx.plan_clip(s422, grade, look, None, wb, opts)
    nseg = len(fx.segments(p))
    pr = fx.prerender(p)
    check('prerender fills the cache', pr['complete'] and pr['rendered'] == nseg == 3 and pr['reused'] == 0, json.dumps(pr))
    pr2 = fx.prerender(fx.plan_clip(s422, grade, look, None, wb, opts))
    check('prerender again: nothing to do', pr2['rendered'] == 0 and pr2['reused'] == nseg, json.dumps(pr2))
    r1 = fx.run(fx.plan_clip(s422, grade, look, None, wb, opts), os.path.join(out, 'pre_warm.mov'))
    ru = fx.run(fx.plan_clip(s422, grade, look, None, wb, dict(base, record=False)), os.path.join(out, 'pre_ref.mov'))
    fw, fr = frames_y(fx, r1['out']), frames_y(fx, ru['out'])
    per = [float(np.abs(x - y).mean()) for x, y in zip(fw, fr)]
    check('export from the cache', r1['checks']['pass'] and r1['checks']['audio_identical'] is True and r1['segments_reused'] == nseg
          and len(fw) == len(fr) == p.frames and max(per) < 1.5,
          'reused %d, %d / %d frames, worst frame mean difference %.2f codes (codec noise)' % (r1['segments_reused'], len(fw), len(fr), max(per)))
    # joins: timestamps continuous, a keyframe at every join, the whole file decodes
    r = subprocess.run([fx.FFPROBE, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'packet=pts,flags', '-of', 'json', r1['out']],
                       capture_output=True, text=True)
    pk = json.loads(r.stdout)['packets']
    pts = sorted(int(x['pts']) for x in pk)
    steps = set(b - a for a, b in zip(pts, pts[1:]))
    keys = {i for i, x in enumerate(pk) if 'K' in x['flags']}
    dec = subprocess.run([fx.FFMPEG, '-v', 'error', '-xerror', '-i', r1['out'], '-f', 'null', '-'], capture_output=True, text=True)
    check('cache joins', len(steps) == 1 and {48, 96} <= keys and dec.returncode == 0 and not dec.stderr.strip(),
          'pts steps %s, keyframes at joins %s' % (sorted(steps), {48, 96} <= keys))
    # a white-balance change after 3 s re-renders only the segments it touches
    wb2 = json.loads(json.dumps(wb))
    wb2['times'], wb2['pos'] = [0.0, 2.0, 4.2, 5.0], [0.0, 1.3, 1.9, 2.0]
    p2 = fx.plan_clip(s422, grade, look, None, wb2, opts)
    w0, w1 = fx._weights(wb, 3, 0.0, p.fps, p.frames), fx._weights(wb2, 3, 0.0, p.fps, p.frames)
    first = next(i for i, (x, y) in enumerate(zip(w0, w1)) if x != y)
    r2 = fx.run(p2, os.path.join(out, 'pre_tweak.mov'))
    check('small change re-renders only its segments', r2['checks']['pass'] and r2['segments_reused'] == first // 48 >= 1,
          'first changed frame %d, reused %d of %d' % (first, r2['segments_reused'], nseg))
    # a smaller deliverable straight from the camera file, AAC sound
    ph = fx.plan_clip(s422, grade, look, None, wb, dict(opts, size=(960, 540), bitrate=1500000, audio='aac', audio_bitrate=96000))
    rh = fx.run(ph, os.path.join(out, 'pre_small.mov'))
    ok = rh['checks']['pass'] and rh['checks']['tags']['width'] == 960 and rh['checks']['tags']['height'] == 540
    # its picture against the full-size export scaled down by ffmpeg (lanczos): only codec noise apart
    ps = subprocess.run([fx.FFMPEG, '-hide_banner', '-i', rh['out'], '-i', r1['out'], '-filter_complex',
                         '[1:v]scale=960:540:flags=lanczos,format=yuv420p10le[r];[0:v]format=yuv420p10le[a];[a][r]psnr', '-f', 'null', '-'],
                        capture_output=True, text=True).stderr
    m = re.search(r'PSNR y:([0-9.]+)', ps)
    check('small deliverable', ok and m and float(m.group(1)) > 38, '%s, PSNR Y vs scaled full size %s dB' % (rh['checks']['fail'], m.group(1) if m else '?'))
    # quick size estimate: pieces of the clip at the asked setting, within its stated spread of a real export (6 s
    # synthetic clip: 4 pieces of 24 frames); asked again: instant from the size book; after an export: its real size
    pe = fx.plan_clip(s422, grade, look, None, None, dict(opts, size_book=True))
    e1 = fx.estimate_size(pe, pieces=4, piece_frames=24)
    e2 = fx.estimate_size(fx.plan_clip(s422, grade, look, None, None, opts), pieces=4, piece_frames=24)
    re_ = fx.run(fx.plan_clip(s422, grade, look, None, None, opts), os.path.join(out, 'pre_size.mov'))
    e3 = fx.estimate_size(fx.plan_clip(s422, grade, look, None, None, opts))
    err = e1['bytes'] / re_['bytes'] - 1
    check('size estimate', abs(err) < 0.3 and e1['audio_bytes'] > 0 and e2['basis'] == 'size book' and e2['seconds'] < 0.5
          and e3['basis'] == 'measured export' and abs(e3['bytes'] / re_['bytes'] - 1) < 0.02,
          'estimate %.2f MB (%.2f..%.2f) in %.1f s, real %.2f MB (%+.1f %%); again: %s in %.2f s; after the export: %s' % (
              e1['bytes'] / 1e6, e1['bytes_low'] / 1e6, e1['bytes_high'] / 1e6, e1['seconds'], re_['bytes'] / 1e6, 100 * err,
              e2['basis'], e2['seconds'], e3['basis']))
    # eviction: a budget of 0 GB empties the cache
    fx._evict(cdir, 0.0)
    left = sum(len(f) for _, _, f in os.walk(cdir))
    check('cache eviction', left == 0, '%d files left' % left)
    shutil.rmtree(cdir, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out', required=True)
    ap.add_argument('--tool', help='an existing gradeexport (default: build one into OUT/bin)')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    book = os.path.join(out, 'speedbook.json')
    if os.path.exists(book):
        os.remove(book)

    # --- build
    if a.tool:
        tool = os.path.abspath(a.tool)
    else:
        b = os.path.join(out, 'bin')
        r1 = subprocess.run([os.path.join(AUTOEDIT, 'native', 'build.sh'), b], capture_output=True, text=True)
        r2 = subprocess.run([os.path.join(AUTOEDIT, 'native', 'build.sh'), b], capture_output=True, text=True)
        tool = os.path.join(b, 'gradeexport')
        check('build', r1.returncode == 0 and os.access(tool, os.X_OK) and 'up to date' in r2.stdout, (r1.stdout + r2.stdout).strip())
    os.environ['KDL_GRADEEXPORT'] = tool
    import fastexport as fx
    s422, s420 = make_sources(out, fx.FFMPEG)
    grade = {'exposure': 0.4, 'saturation': 1.05}
    look = json.load(open(os.path.join(AUTOEDIT, 'looks', 'warm-pastel.json')))
    look_nograin = json.loads(json.dumps(look))
    look_nograin['spatial']['grain']['amount'] = 0.0
    look_nograin['spatial']['glow'].update(threshold=0.45, amount=0.3)       # a lot of glow on the test pattern
    honey = json.loads(json.dumps(look_nograin))
    honey['spatial']['glow'].update(threshold=0.55, radius=28, amount=0.28)  # the honey look's glow (a wide one)
    work = os.path.join(out, 'work')
    # the checks above the pre-render ones measure rendering: no segment cache (it is checked on its own below)
    base = {'speed_book': book, 'work': work, 'cache': False}
    wb = {'nodes': [{'neutral': [-0.02, 0.01]}, {'neutral': [0.0, 0.0]}, {'neutral': [0.03, -0.015]}],
          'times': [0.0, 2.0, 5.0], 'pos': [0.0, 1.3, 2.0]}

    # --- exactness, pre-encode
    p = fx.plan_clip(s422, grade, look_nograin, None, None, base)
    check('plan metal', p.engine == 'metal' and not p.reasons, '%s %s' % (p.engine, p.reasons))
    compare_prencode(fx, p, work, 30, 'strong glow')
    pw = fx.plan_clip(s422, grade, look_nograin, None, wb, base)
    compare_prencode(fx, pw, work, 40, 'whitebalance-3-nodes')
    ph = fx.plan_clip(s422, grade, honey, None, None, base)
    compare_prencode(fx, ph, work, 50, 'wide glow, automatic scale')
    ph1 = fx.plan_clip(s422, grade, honey, None, None, dict(base, glow_scale=1))
    compare_prencode(fx, ph1, work, 50, 'wide glow, exact')

    # --- estimate before any measurement: lab numbers
    e0 = p.estimate
    check('estimate lab', e0['basis'] == 'lab' and e0['seconds_low'] < e0['seconds'] < e0['seconds_high'] and e0['bytes_low'] < e0['bytes'] < e0['bytes_high'],
          json.dumps(e0))
    e4k = fx.estimate(60.0, 'glow', '3840x2160 hevc yuv422p10le', 'metal', True, 70, book=book)
    check('estimate lab 4K minute', 8 <= e4k['seconds'] <= 14 and e4k['seconds_low'] < e4k['seconds_high'], json.dumps(e4k))
    RESULTS['estimate_lab_4k_60s'] = e4k

    # --- whole-clip exports through both engines, progress
    prog = []
    rm = fx.run(p, os.path.join(out, 'metal.mov'), prog.append)
    RESULTS['metal'] = rm
    check('engine metal', rm['engine'] == 'metal' and rm['checks']['pass'] and rm['checks']['audio_identical'] is True, json.dumps(rm['checks']))
    pics = [d for d in prog if d['stage'] == 'picture']
    rising = all(b['frames_done'] >= a_['frames_done'] for a_, b in zip(pics, pics[1:]))
    check('progress metal', len(pics) >= 2 and rising and pics[-1]['frames_done'] == p.frames and any(d['fps'] > 0 for d in pics)
          and all('seconds_left' in d for d in prog) and prog[-1]['stage'] == 'checking',
          '%d reports, last %s' % (len(prog), json.dumps(pics[-1]) if pics else None))
    pf = fx.plan_clip(s422, grade, look_nograin, None, None, dict(base, engine='ffmpeg'))
    prog2 = []
    rf = fx.run(pf, os.path.join(out, 'ffmpeg.mov'), prog2.append)
    RESULTS['ffmpeg'] = rf
    check('engine ffmpeg', rf['engine'] == 'ffmpeg' and rf['checks']['pass'] and rf['checks']['audio_identical'] is True, json.dumps(rf['checks']))
    pics2 = [d for d in prog2 if d['stage'] == 'picture']
    check('progress ffmpeg', len(pics2) >= 2 and pics2[-1]['frames_done'] >= p.frames - 1 and any(d['fps'] > 0 for d in pics2),
          '%d reports' % len(pics2))
    check('speed', rm['seconds'] < rf['seconds'], 'metal %.2f s (%.2fx realtime), ffmpeg %.2f s (%.2fx)' % (
        rm['seconds'], rm['realtime'], rf['seconds'], rf['realtime']))

    # --- split over two sessions == unsplit (grain off: deterministic)
    pu = fx.plan_clip(s422, grade, look_nograin, None, wb, dict(base, record=False))
    ru = fx.run(pu, os.path.join(out, 'unsplit.mov'))
    ps = fx.plan_clip(s422, grade, look_nograin, None, wb, dict(base, split_min=1.0, parallel=2, record=False))
    rs = fx.run(ps, os.path.join(out, 'split.mov'))
    # the hardware encoder is not bit-deterministic (two identical runs differ on some frames), so compare decoded
    # pictures: every frame at codec-noise level (a shifted or missing frame at the border is tens of codes off)
    fu, fs_ = frames_y(fx, ru['out']), frames_y(fx, rs['out'])
    per = [float(np.abs(x - y).mean()) for x, y in zip(fu, fs_)]
    check('split', rs['checks']['pass'] and len(fu) == len(fs_) == p.frames and max(per) < 1.5,
          '%d / %d frames, worst frame mean difference %.2f codes' % (len(fu), len(fs_), max(per) if per else -1))

    # --- a piece (ss / t) through both engines; with no work folder the scratch goes to the cache folder
    # (KDL_EXPORT_WORK here), never into the export folder or the cwd
    pdir = os.path.join(out, 'piece')
    os.makedirs(pdir, exist_ok=True)
    cwd0 = os.getcwd()
    os.makedirs(os.path.join(out, 'cwd'), exist_ok=True)
    os.chdir(os.path.join(out, 'cwd'))           # an empty cwd of our own (a shared one like /tmp changes under us)
    cwd_before = set(os.listdir(os.getcwd()))
    os.environ['KDL_EXPORT_WORK'] = os.path.join(out, 'cachework')
    for eng in ('metal', 'ffmpeg'):
        pp = fx.plan_clip(s422, grade, look, None, None, {'engine': eng, 'ss': 1.3, 't': 2.5, 'record': False})
        rp = fx.run(pp, os.path.join(pdir, 'piece_%s.mov' % eng))
        check('piece ' + eng, pp.frames == 60 and rp['checks']['pass'] and rp['frames'] == 60, '%d frames %s' % (rp['frames'], rp['checks']['fail']))
    check('work folder outside the export folder', os.path.isdir(os.path.join(out, 'cachework', 'luts'))
          and sorted(os.listdir(pdir)) == ['piece_ffmpeg.mov', 'piece_metal.mov'] and set(os.listdir(os.getcwd())) == cwd_before,
          str(sorted(os.listdir(pdir))))
    os.chdir(cwd0)
    shutil.rmtree(os.path.join(out, 'cachework'), ignore_errors=True)
    shutil.rmtree(os.path.join(out, 'cwd'), ignore_errors=True)
    os.environ.pop('KDL_EXPORT_WORK', None)
    shutil.rmtree(pdir, ignore_errors=True)

    # --- fallback: 8-bit 4:2:0 source; tool missing
    p8 = fx.plan_clip(s420, grade, look, None, None, base)
    r8 = fx.run(p8, os.path.join(out, 'eightbit.mov'))
    check('fallback 8-bit 4:2:0', p8.engine == 'ffmpeg' and any('yuv420p' in r for r in p8.reasons) and r8['checks']['pass'],
          '%s %s %s' % (p8.engine, p8.reasons, r8['checks']['fail']))
    saved = {k: os.environ.pop(k, None) for k in ('KDL_GRADEEXPORT', 'KDL_BUILD')}
    os.environ['KDL_GRADEEXPORT'] = os.path.join(out, 'no-such-tool')
    pn = fx.plan_clip(s422, grade, look, None, None, dict(base, record=False))
    check('fallback no tool', pn.engine == 'ffmpeg' and any('not built' in r for r in pn.reasons), '%s %s' % (pn.engine, pn.reasons))
    try:
        fx.plan_clip(s422, grade, look, None, None, dict(base, engine='metal'))
        check('metal refused without tool', False)
    except fx.ExportError as e:
        check('metal refused without tool', True, str(e))
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    os.environ['KDL_GRADEEXPORT'] = tool

    # --- cancel, both engines
    cancel_test(fx, fx.plan_clip(s422, grade, look, None, None, dict(base, record=False)), os.path.join(out, 'cancel_metal.mov'), 'metal')
    cancel_test(fx, fx.plan_clip(s422, grade, look, None, None, dict(base, engine='ffmpeg', record=False)), os.path.join(out, 'cancel_ffmpeg.mov'), 'ffmpeg')

    # --- estimate from measurement, then a real export against it
    pm = fx.plan_clip(s422, grade, look_nograin, None, None, base)
    em = pm.estimate
    rr = fx.run(pm, os.path.join(out, 'again.mov'))
    inside = em['seconds_low'] <= rr['seconds'] <= em['seconds_high']
    inside_b = em['bytes_low'] <= rr['bytes'] <= em['bytes_high']
    RESULTS['estimate_vs_measured'] = {'estimate': em, 'measured_s': rr['seconds'], 'measured_bytes': rr['bytes']}
    check('estimate measured', em['basis'] == 'measured' and em['samples'] >= 1 and inside and inside_b,
          'said %.1f s (%.1f..%.1f), took %.2f s; said %.1f MB (%.1f..%.1f), wrote %.1f MB' % (
              em['seconds'], em['seconds_low'], em['seconds_high'], rr['seconds'], em['bytes'] / 1e6, em['bytes_low'] / 1e6,
              em['bytes_high'] / 1e6, rr['bytes'] / 1e6))
    n_book = len(fx.SpeedBook(book).load())
    check('speed book updated', n_book >= 4, '%d samples in %s' % (n_book, book))

    robustness(fx, out, s422, grade, look, base, book)
    prerender_checks(fx, out, s422, grade, look_nograin, wb, base)

    for f in os.listdir(out):
        if f.endswith('.mov') and f not in ('syn422.mov',):
            os.remove(os.path.join(out, f))
    shutil.rmtree(work, ignore_errors=True)
    RESULTS['fails'] = FAILS
    with open(os.path.join(out, 'exportspeed.json'), 'w') as f:
        json.dump(RESULTS, f, indent=1, default=str)
    print('%d checks, %d failed%s' % (len(RESULTS['checks']), len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
