#!/usr/bin/env python3
"""Scrub benchmark (README "Scrubbing"; SESSION-2026-12-07-ASKS N): the budget, measured, with thresholds that fail.

  1. a long synthetic take: 10.5 minutes of 3840 x 2160 10-bit 4:2:2 HEVC, long GOP (48), moving detail (as the
     camera records); or --take PATH (read only: the proxy goes into the scratch cache only)
  2. the scrub proxy (scrubproxy.py make): build time, x realtime, size, MB per minute, frame count equal to the
     original's, frame-exact at the joins of the parts it is made in (each proxy frame closest to the same original frame)
  3. the decoder alone (scrubbench, built from src/agent/scrub/scrubdecoder.cpp): random-access latency p50 / p95 / max,
     decode fps forwards and backwards, a scripted 4 s drag across the whole take at 60 Hz (frames shown per second, worst
     gap)
  4. --app: the same drag in the running editor, through the real ScrubSource + GradedFrame (texture upload, LUT shader)
     in a steady-crop card (steady.plan on the take): frames shown per second, worst time the picture lags the pointer,
     time to the exact original frame after the pointer stops; then once more with the picture shown steadied (the
     crop chosen as the artist, the transform track through the display shader). Instance "scrub" (hidden), stopped at
     the end.

Thresholds (budget N1: a new frame within about one display refresh for cached positions, under 50 ms for any position,
the last good frame held): random p95 <= 16.7 ms; drag >= 50 frames shown per second; worst gap <= 50 ms; exact frame
at rest <= 1000 ms; proxy at least 4x realtime. The machine's load is recorded with every number.

usage: scrubspeed.py --out DIR [--take PATH] [--app] [--keep-proxy]
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
sys.path.insert(0, os.path.join(TREE, 'agentic', 'autoedit'))
import numpy as np  # noqa: E402
import scrubproxy  # noqa: E402

CRAFT = os.environ.get('KDL_CRAFT_ROOT', os.path.expanduser('~/CraftRoot'))
TH = {'randomP95Ms': 16.7, 'dragFps': 50.0, 'worstGapMs': 50.0, 'restExactMs': 1000.0, 'proxySpeed': 4.0}
ROWS = []


def load():
    return os.getloadavg()[0]


def check(name, ok, detail=''):
    ROWS.append({'check': name, 'ok': bool(ok), 'detail': detail})
    print('%-4s %-46s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)


def synth(path, minutes=10.5):
    vf = 'testsrc2=s=1920x1080:r=24000/1001:d=%d,scale=3840:2160:flags=bicubic,format=p210le' % int(minutes * 60)
    r = subprocess.run([scrubproxy.FFMPEG, '-nostdin', '-y', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', vf,
                        '-c:v', 'hevc_videotoolbox', '-profile:v', 'main42210', '-b:v', '25M', '-g', '48', '-tag:v', 'hvc1', path],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit('could not make the synthetic take: ' + r.stderr[-300:])


def bench_binary(out):
    exe = os.path.join(out, 'scrubbench')
    srcs = [os.path.join(TREE, 'src', 'agent', 'scrub', 'scrubdecoder.cpp'), os.path.join(TREE, 'agentic', 'dev', 'scrubbench', 'scrubbench.cpp')]
    if os.path.exists(exe) and all(os.path.getmtime(exe) > os.path.getmtime(s) for s in srcs):
        return exe
    sdk = subprocess.run(['/usr/bin/xcrun', '--sdk', 'macosx', '--show-sdk-path'], capture_output=True, text=True).stdout.strip()
    lib = os.path.join(CRAFT, 'lib')
    cmd = ['/usr/bin/xcrun', 'clang++', '-std=c++17', '-O2', '-isysroot', sdk, '-F' + lib,
           '-I' + os.path.join(lib, 'QtCore.framework', 'Headers'), '-I' + os.path.join(lib, 'QtGui.framework', 'Headers'),
           '-I' + os.path.join(CRAFT, 'include'), '-I' + os.path.join(TREE, 'src', 'agent', 'scrub'),
           '-framework', 'QtCore', '-framework', 'QtGui', '-Wl,-rpath,' + lib, '-L' + lib,
           '-lavcodec', '-lavformat', '-lavutil', '-lswscale'] + srcs + ['-o', exe]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit('scrubbench did not build: ' + r.stderr[-600:])
    return exe


def grab(path, start_s, n, w=320, h=180):
    """N frames from START_S (accurate seek: decoded from the keyframe before, frames before START dropped)."""
    b = subprocess.run([scrubproxy.FFMPEG, '-nostdin', '-v', 'error', '-ss', '%.6f' % start_s, '-i', path, '-frames:v', str(n),
                        '-vf', 'scale=%d:%d' % (w, h), '-f', 'rawvideo', '-pix_fmt', 'gray', '-'], capture_output=True).stdout
    return np.frombuffer(b, np.uint8).reshape(-1, h, w).astype(np.float32)


def joins_exact(src, proxy, frames, fps, parts):
    """At each join of the proxy's parts: proxy frame k is closest to original frame k (not k-1 or k+1)."""
    bad = []
    for i in range(1, parts):
        k = round(i * frames / parts)
        a = grab(src, (k - 2) / fps, 5)
        b = grab(proxy, (k - 2) / fps, 5)
        if len(a) < 5 or len(b) < 5:
            bad.append((k, 'short read'))
            continue
        for j in (1, 2, 3):
            errs = [float(np.mean((b[j] - a[m]) ** 2)) for m in (j - 1, j, j + 1)]
            if int(np.argmin(errs)) != 1:
                bad.append((k - 2 + j, [round(e, 1) for e in errs]))
    return bad


def app_drag(take, out):
    kit = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
    os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
    sys.path.insert(0, kit)
    import common.instance as kit_instance
    from common.instance import Instance
    from common.cards import Chat
    kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
    inst = Instance('scrub')
    env = {'KDL_SCRUB_CACHE': os.path.join(out, 'proxy'), 'KDL_STEADY_CACHE': os.path.join(out, 'steady'), 'KDL_SCRUB_AT_ARRIVAL': '0'}
    inst.start(env=env)
    try:
        chat = Chat(inst, 'scrubspeed')
        t0 = time.time()
        r = chat.as_user('steady.plan', {'take': take, 'maxCrop': 3}, timeout=600)
        cid = r['cardId']
        plan_s = time.time() - t0
        chat.ensure_visible(cid)
        t1 = time.time()
        while time.time() - t1 < 30 and chat.card_eval(cid, 'card.scPlayer.engine.status') != 'ready':
            time.sleep(0.2)
        res = {'planSeconds': round(plan_s, 1)}

        def drags(prefix, reps):
            for rep in range(reps):
                chat.card_eval(cid, 'card.scPlayer.benchDrag(0, card.scPlayer.duration - 0.1, 4000)')
                t2 = time.time()
                br = None
                while time.time() - t2 < 20:
                    br = chat.card_eval(cid, 'card.scPlayer.benchResult')
                    if br:
                        break
                    time.sleep(0.2)
                res['%sdrag%d' % (prefix, rep + 1)] = br
                chat.card_eval(cid, 'card.scPlayer.benchDrag(card.scPlayer.duration - 0.1, 0, 4000)')
                t2 = time.time()
                while time.time() - t2 < 20:
                    bb = chat.card_eval(cid, 'card.scPlayer.benchResult')
                    if bb:
                        res['%sback%d' % (prefix, rep + 1)] = bb
                        break
                    time.sleep(0.2)
        drags('', 2)
        # [steadyrender] the same drags with the picture shown steadied through the display shader (the crop chosen
        # as the artist: steady.use writes the transform track; the player shows it as the shot card does)
        u = chat.as_user('steady.use', {'take': take, 'maxCrop': 3, 'words': 'Use this crop (3 %)'}, timeout=600)
        if u.get('track'):
            chat.card_eval(cid, 'card.scPlayer.steadyFile = %s' % json.dumps(u['track']))
            t1 = time.time()
            while time.time() - t1 < 10 and not chat.card_eval(cid, 'card.scPlayer.showsSteadied'):
                time.sleep(0.2)
            res['steadiedShown'] = bool(chat.card_eval(cid, 'card.scPlayer.showsSteadied'))
            drags('steadied-', 1)
        else:
            res['steadiedShown'] = False
        return res
    finally:
        inst.stop()


STILL_LIMIT = 1.0   # mean absolute error, 8-bit levels: the scrub engine's frame against the still (the colour card's limit)


def exact_vs_still(out, exe):
    """The frame the scrub engine shows for a moment equals the still of that moment (lookframes._decode, which the
    colour card and the monitor use): the exact frame after rest within STILL_LIMIT, and the proxy frame shows the
    same moment and colour (proxy frame n is original frame n). A Rec.709-tagged long-GOP take with B-frames and a start
    offset (as camera files have), colourful; moments on and between frame times."""
    import lookframes as lf
    from PIL import Image
    take = os.path.join(out, 'still-709-bframes.mp4')
    if not os.path.exists(take):
        vf = 'testsrc2=s=1280x720:r=24000/1001:d=12,hue=s=1.6,format=yuv420p10le'
        r = subprocess.run([scrubproxy.FFMPEG, '-nostdin', '-y', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', vf,
                            '-c:v', 'libx265', '-x265-params', 'bframes=3:keyint=48:log-level=error', '-color_primaries', 'bt709',
                            '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv', '-output_ts_offset', '0.5', '-tag:v', 'hvc1', take],
                           capture_output=True, text=True)
        if r.returncode != 0:
            check('exact frame = still: the test take was made', False, r.stderr[-300:])
            return
    cache = os.path.join(out, 'stillproxy')
    j = scrubproxy.info(take, cache) or scrubproxy.make(take, cache)
    proxy = os.path.join(cache, j['file'])
    fps = j['map']['fps'] if isinstance(j['map'].get('fps'), (int, float)) else 24000 / 1001
    worst = {'exact': 0.0, 'proxy': 0.0}
    for t in (1.0, 3.3, 7.77, 10.01):
        n = int(np.ceil(t * fps - 1e-3))
        d = os.path.join(out, 'still-%d' % n)
        os.makedirs(d, exist_ok=True)
        st = os.path.join(d, 'still.png')
        lf._decode(take, t, st)                     # the still of the moment, as the colour card asks for it
        r = subprocess.run([exe, proxy, '--dump', str(n), d, '--orig', take], capture_output=True, text=True)
        if r.returncode != 0:
            check('exact frame = still: the engine decoded frame %d' % n, False, r.stderr[-200:])
            return
        ref = Image.open(st)
        ref = (np.asarray(ref, np.float32) / 257.0) if np.asarray(ref).dtype != np.uint8 else np.asarray(ref, np.float32)
        ref = np.clip(ref + 0.5, 0, 255).astype(np.uint8)[..., :3].astype(np.float32)
        for k in ('exact', 'proxy'):
            im = np.asarray(Image.open(os.path.join(d, k + '.png')).convert('RGB'), np.float32)
            rk = ref if im.shape == ref.shape else np.asarray(Image.fromarray(ref.astype(np.uint8)).resize(im.shape[1::-1], Image.BOX), np.float32)
            worst[k] = max(worst[k], float(np.abs(im - rk).mean()))
            NUM_STILL.setdefault(k, []).append([round(float(np.abs(im[..., c] - rk[..., c]).mean()), 2) for c in range(3)])
    check('exact frame after rest = the still (same moment, colour matrix and range), mean error <= %.1f' % STILL_LIMIT,
          worst['exact'] <= STILL_LIMIT, 'worst %.2f; per moment R/G/B %s' % (worst['exact'], NUM_STILL.get('exact')))
    check('proxy frame while moving = the same moment and colour as the still (mean error <= 3, the proxy is 10-bit ProRes 960 px)',
          worst['proxy'] <= 3.0, 'worst %.2f; per moment R/G/B %s' % (worst['proxy'], NUM_STILL.get('proxy')))
    print('     exact vs still: worst mean error %.2f (exact), %.2f (proxy)' % (worst['exact'], worst['proxy']))


NUM_STILL = {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--still-only', action='store_true', help='only the check of the engine\'s frame against the still')
    ap.add_argument('--out', required=True)
    ap.add_argument('--take')
    ap.add_argument('--app', action='store_true')
    ap.add_argument('--keep-proxy', action='store_true')
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    if a.still_only:
        exact_vs_still(a.out, bench_binary(a.out))
        fails = [r for r in ROWS if not r['ok']]
        print('\n%d checks, %d failed' % (len(ROWS), len(fails)))
        return 1 if fails else 0
    take = a.take
    if not take:
        take = os.path.join(a.out, 'long-4k-10bit-422.mp4')
        if not os.path.exists(take):
            t = time.time()
            synth(take)
            print('synthetic take made in %.0f s' % (time.time() - t))
    pr = scrubproxy.probe(take)
    cache = os.path.join(a.out, 'proxy')
    report = {'take': 'synthetic' if not a.take else 'given', 'original': pr, 'loadBefore': load()}
    for old in glob.glob(os.path.join(cache, '*')):
        if not a.keep_proxy:
            os.remove(old)
    l0 = load()
    j = scrubproxy.info(take, cache) if a.keep_proxy else None
    if not j:
        j = scrubproxy.make(take, cache)
    report['proxy'] = {k: j[k] for k in ('format', 'bits', 'width', 'height', 'bytes', 'bytesPerMinute', 'buildSeconds', 'speed', 'segments')}
    report['proxy']['load'] = [l0, load()]
    check('proxy frame count = original', j['map']['proxyFrames'] == j['map']['sourceFrames'],
          '%d / %d' % (j['map']['proxyFrames'], j['map']['sourceFrames']))
    check('proxy build speed', j['speed'] >= TH['proxySpeed'],
          '%.0f s for %.1f min (%.1fx realtime, %d parts); %.0f MB, %.0f MB/min; load %.1f -> %.1f' % (
              j['buildSeconds'], pr['duration'] / 60, j['speed'], j.get('segments', 1), j['bytes'] / 1e6, j['bytesPerMinute'] / 1e6, l0, load()))
    proxy = os.path.join(cache, j['file'])
    bad = joins_exact(take, proxy, pr['frames'], pr['fps'], j.get('segments', 1))
    check('proxy frame-exact at the joins', not bad, 'mismatch %s' % bad if bad else '%d joins, 3 frames each' % (j.get('segments', 1) - 1))

    exe = bench_binary(a.out)
    exact_vs_still(a.out, exe)
    for sw in (True, False):
        l0 = load()
        r = subprocess.run([exe, proxy] + (['--sw'] if sw else []), capture_output=True, text=True)
        b = json.loads(r.stdout.strip().splitlines()[-1])
        b['load'] = l0
        report['decoder' + ('Software' if sw else 'VideoToolbox')] = b
        name = 'software' if sw else 'VideoToolbox'
        check('decoder (%s): random access p95' % name, b['randomMs']['p95'] <= TH['randomP95Ms'],
              'p50 %.2f / p95 %.2f / max %.2f ms; %d fps forwards, %d backwards; load %.1f' % (
                  b['randomMs']['p50'], b['randomMs']['p95'], b['randomMs']['max'], b['fpsForward'], b['fpsBackward'], l0))
        check('decoder (%s): 4 s drag across the take' % name, b['drag']['shownPerSecond'] >= TH['dragFps'] and b['drag']['worstGapMs'] <= TH['worstGapMs'],
              '%.1f frames shown / s, worst gap %.1f ms' % (b['drag']['shownPerSecond'], b['drag']['worstGapMs']))

    if a.app:
        l0 = load()
        res = app_drag(take, a.out)
        res['load'] = [l0, load()]
        report['app'] = res
        check('in the editor: the steadied picture is shown (display shader)', res.get('steadiedShown'))
        for k in sorted(x for x in res if x.startswith(('drag', 'back', 'steadied-'))):
            br = res[k] or {}
            # a hidden test instance's timers may be throttled by the system (the scripted pointer then moves ~30 times a
            # second instead of 60): the measure is every pointer move answered by its frame, and the lag
            rate = br.get('ticks', 0) / 4.0
            check('in the editor: %s' % k, br and br.get('shown', 0) >= 0.9 * br.get('ticks', 1) and (rate < 55 or br.get('shownPerSecond', 0) >= TH['dragFps'])
                  and br.get('worstStaleMs', 1e9) <= TH['worstGapMs'] and 0 <= br.get('restExactMs', -1) <= TH['restExactMs'],
                  '%.1f frames shown / s for %.0f pointer moves / s, worst lag %.1f ms, exact frame %s ms after rest' % (
                      br.get('shownPerSecond', 0), rate, br.get('worstStaleMs', -1), br.get('restExactMs')))
    report['loadAfter'] = load()
    report['checks'] = ROWS
    with open(os.path.join(a.out, 'scrubspeed.json'), 'w') as f:
        json.dump(report, f, indent=1)
    if not a.keep_proxy:
        shutil.rmtree(cache, ignore_errors=True)
    fails = [r for r in ROWS if not r['ok']]
    print('\n%d checks, %d failed' % (len(ROWS), len(fails)))
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
