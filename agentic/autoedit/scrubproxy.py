#!/usr/bin/env python3
"""Scrub proxies: a small all-intra copy of a take that any viewer in the chat can scrub at once.

make(src, cache, fmt=DEFAULT)
    One proxy per take, content-addressed by (path, size, mtime) in CACHE (the app's own scratch:
    <CacheLocation>/agentic/scrub). Decoded by VideoToolbox from the camera original, scaled on the way out of the
    decoder, encoded by the hardware encoder (or the software ProRes / MJPEG encoder where that is faster). Every proxy
    frame is exactly one original frame, same count, same order: frame n of the proxy IS frame n of the original
    (written as `map` in the side-car JSON with the original's fps, frame count and start timecode, so a time in the
    original maps to proxy frame round((t - start) * fps) and back). Writes into a temporary name and renames, so a
    half-made proxy is never used. Returns the side-car dict.

ensure(src, cache)   make() unless a valid proxy exists (remade when missing); touches it for the eviction order.
evict(cache, bound)  removes the least recently used proxies until the cache is under BOUND bytes.
info(src, cache)     the side-car of an existing proxy, or None.

FORMATS (measured, see README "scrub"): the default is the one measured best on the 17-minute 4K 10-bit HEVC take and
the synthetic benchmark (agentic/dev/tooltests/scrubspeed.py --candidates); the others stay for re-measuring.

CLI:  scrubproxy.py make SRC [--cache DIR] [--format F] [--width W]
      scrubproxy.py ensure SRC [--cache DIR]
      scrubproxy.py info SRC [--cache DIR]
      scrubproxy.py evict [--cache DIR] [--bound GB]
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time


def _userhome(p):
    """[testhome] ~ under a test instance's own home (CFFIXED_USER_HOME, agentic/run-dev.sh), else the user's: a test
    never writes the real stores (only Apple's frameworks honour CFFIXED_USER_HOME by themselves)"""
    h = os.environ.get('CFFIXED_USER_HOME')
    return os.path.join(h, p[2:]) if h and p.startswith('~/') else os.path.expanduser(p)

HERE = os.path.dirname(os.path.abspath(__file__))
CRAFT = os.environ.get('KDL_CRAFT_ROOT', os.path.expanduser('~/CraftRoot'))
FFMPEG = os.environ.get('KDL_FFMPEG') or (os.path.join(CRAFT, 'bin', 'ffmpeg') if os.path.exists(os.path.join(CRAFT, 'bin', 'ffmpeg')) else 'ffmpeg')
FFPROBE = os.environ.get('KDL_FFPROBE') or (os.path.join(CRAFT, 'bin', 'ffprobe') if os.path.exists(os.path.join(CRAFT, 'bin', 'ffprobe')) else 'ffprobe')
VERSION = 1
WIDTH = 960
BOUND = 40 << 30            # default cache bound (bytes); LRU out
SEGMENTS = 4                # parts made at once (see make)


# the disk is the filmmaker's: scrub copies never take it below RESERVE free (20 GB;
# KDL_SCRUB_RESERVE_GB overrides). With 40 GB free the copies may use about 20 GB in all, the oldest go first.
RESERVE_GB = float(os.environ.get('KDL_SCRUB_RESERVE_GB', '20'))
BYTES_PER_MINUTE = 95 << 20   # ProRes Proxy at 960 wide, measured on 4K 10-bit camera originals (about 90 MB a minute)


class NoRoom(RuntimeError):
    pass


def cache_bytes(cache):
    t = 0
    if os.path.isdir(cache):
        for n in os.listdir(cache):
            if not n.endswith('.json'):
                try:
                    t += os.path.getsize(os.path.join(cache, n))
                except OSError:
                    pass
    return t


def room(cache, bound=None):
    """Bytes the scrub copies may use in all (existing ones included) under the free-space rule and the bound."""
    du = shutil.disk_usage(cache if os.path.isdir(cache) else os.path.dirname(cache.rstrip('/')) or '/')
    reserve = int(RESERVE_GB * (1 << 30))
    free = int(os.environ.get('KDL_SCRUB_FREE_BYTES') or du.free)   # checks: a fixed free space (scrubroom.py)
    return max(0, min(bound or BOUND, cache_bytes(cache) + free - reserve))


def default_cache():
    return os.path.join(_userhome('~/Library/Caches/kdenlive'), 'agentic', 'scrub')


# name -> (container extension, encoder arguments, bits kept)
FORMATS = {
    # ProRes 422 Proxy: all-intra, 10-bit 4:2:2, VideoToolbox encode and decode
    'prores-proxy': ('mov', ['-c:v', 'prores_videotoolbox', '-profile:v', 'proxy', '-pix_fmt', 'p210le'], 10),
    # HEVC 10-bit all-intra (GOP 1), VideoToolbox
    'hevc10-intra': ('mov', ['-c:v', 'hevc_videotoolbox', '-profile:v', 'main10', '-pix_fmt', 'p010le', '-g', '1',
                             '-b:v', '20M', '-tag:v', 'hvc1'], 10),
    # H.264 8-bit all-intra, VideoToolbox
    'h264-intra': ('mov', ['-c:v', 'h264_videotoolbox', '-pix_fmt', 'nv12', '-g', '1', '-b:v', '20M'], 8),
    # Motion JPEG 8-bit 4:2:0 (software, libjpeg-turbo decode)
    'mjpeg': ('mov', ['-c:v', 'mjpeg', '-pix_fmt', 'yuvj420p', '-q:v', '5'], 8),
}
DEFAULT = os.environ.get('KDL_SCRUB_FORMAT', 'prores-proxy')


def probe(src):
    r = subprocess.run([FFPROBE, '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                        'stream=width,height,r_frame_rate,avg_frame_rate,nb_frames,pix_fmt,codec_name:stream_tags=timecode:format=duration:format_tags=timecode',
                        '-of', 'json', src], capture_output=True, text=True, timeout=60)
    j = json.loads(r.stdout or '{}')
    st = (j.get('streams') or [{}])[0]
    fr = st.get('avg_frame_rate') or st.get('r_frame_rate') or '25/1'
    a, b = fr.split('/')
    fps = float(a) / float(b or 1)
    tc = (st.get('tags') or {}).get('timecode') or ((j.get('format') or {}).get('tags') or {}).get('timecode')
    dur = float((j.get('format') or {}).get('duration') or 0)
    n = int(st.get('nb_frames') or round(dur * fps))
    return {'width': st.get('width'), 'height': st.get('height'), 'fps': fps, 'fpsRational': fr, 'frames': n,
            'duration': dur, 'pixFmt': st.get('pix_fmt'), 'codec': st.get('codec_name'), 'timecode': tc}


def key_of(src):
    s = os.stat(src)
    h = hashlib.sha1(('%s|%d|%d|%d' % (os.path.abspath(src), s.st_size, int(s.st_mtime), VERSION)).encode()).hexdigest()[:20]
    return h


def paths(src, cache, fmt=None):
    k = key_of(src)
    return os.path.join(cache, k + '.json'), k


def info(src, cache=None):
    cache = cache or default_cache()
    side, _ = paths(src, cache)
    try:
        with open(side) as f:
            j = json.load(f)
    except (OSError, ValueError):
        return None
    if not os.path.exists(os.path.join(cache, j.get('file', ''))):
        return None
    return j


def make(src, cache=None, fmt=None, width=WIDTH, progress=None):
    cache = cache or default_cache()
    fmt = fmt or DEFAULT
    ext, enc, bits = FORMATS[fmt]
    os.makedirs(cache, exist_ok=True)
    side, k = paths(src, cache)
    pr = probe(src)
    out = '%s.%s.%s' % (k, fmt, ext)
    tmp = os.path.join(cache, '.part-' + out)
    w = int(width)
    h = int(round(pr['height'] * w / pr['width'] / 2)) * 2 if pr.get('width') else -2
    t0 = time.time()
    # Hardware decode, scaled on the GPU (scale_vt: no 4K frame reaches the CPU), the VideoToolbox frames handed straight
    # to the hardware ProRes encoder. One 4K 10-bit 4:2:2 HEVC decode session runs at about 130-140 fps on the M3 Max;
    # the decoder has more throughput than one session uses, so the take is cut in SEGMENTS parts made at once (measured:
    # 1 -> 5.6x, 2 -> 10x, 4 -> 12x realtime) and joined without re-encoding (all-intra: any frame is a cut point).
    # Each part starts at an exact frame (accurate input seek) and has an exact frame count: proxy frame n = frame n.
    n = int(pr['frames'] or 0)
    parts = max(1, min(int(os.environ.get('KDL_SCRUB_SEGMENTS', SEGMENTS)), n // 240 or 1))
    edges = [round(i * n / parts) for i in range(parts + 1)]
    procs, files = [], []
    hw_ok = fmt == 'prores-proxy'
    for i in range(parts):
        a0, b0 = edges[i], edges[i + 1]
        part = tmp + '.%d.mov' % i
        files.append(part)
        seek = ['-ss', '%.6f' % (a0 / pr['fps'])] if a0 else []
        if hw_ok:
            vf = ['-vf', 'scale_vt=w=%d:h=%d' % (w, h)]
            dec = ['-hwaccel', 'videotoolbox', '-hwaccel_output_format', 'videotoolbox_vld']
            e = ['-c:v', 'prores_videotoolbox', '-profile:v', 'proxy']
        else:
            vf = ['-vf', 'scale=%d:%d:flags=bilinear' % (w, h)]
            dec = ['-hwaccel', 'videotoolbox']
            e = enc
        cmd = [FFMPEG, '-nostdin', '-y', '-hide_banner', '-loglevel', 'error'] + dec + seek + ['-i', src, '-map', '0:v:0',
               '-an', '-sn', '-dn'] + vf + ['-frames:v', str(b0 - a0), '-fps_mode', 'passthrough', '-map_metadata', '-1'] + e + ['-f', 'mov', part]
        procs.append(subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True))
    errs = [p.communicate()[1] for p in procs]
    bad = [e for p, e in zip(procs, errs) if p.returncode != 0]
    r_ok = not bad
    if r_ok:
        if parts == 1:
            os.replace(files[0], tmp)
        else:
            lst = tmp + '.txt'
            with open(lst, 'w') as f:
                for p in files:
                    f.write("file '%s'\n" % p.replace("'", "'\\''"))
            r = subprocess.run([FFMPEG, '-nostdin', '-y', '-hide_banner', '-loglevel', 'error', '-f', 'concat', '-safe', '0',
                                '-i', lst, '-c', 'copy', '-f', 'mov', tmp], capture_output=True, text=True)
            r_ok = r.returncode == 0
            bad = [r.stderr]
            os.remove(lst)
    for p in files:
        try:
            os.remove(p)
        except OSError:
            pass
    if not r_ok:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise RuntimeError('proxy failed: ' + (bad[0] or '').strip()[-400:])
    took = time.time() - t0
    final = os.path.join(cache, out)
    os.replace(tmp, final)
    got = probe(final)
    size = os.path.getsize(final)
    j = {'version': VERSION, 'source': os.path.abspath(src), 'sourceSize': os.path.getsize(src),
         'sourceMtime': int(os.path.getmtime(src)), 'file': out, 'format': fmt, 'bits': bits, 'width': w, 'height': h,
         'bytes': size, 'bytesPerMinute': int(size / max(pr['duration'] / 60.0, 1e-6)) if pr['duration'] else None,
         'buildSeconds': round(took, 2), 'speed': round(pr['duration'] / took, 1) if took > 0 else None, 'segments': parts,
         'map': {'fps': pr['fps'], 'fpsRational': pr['fpsRational'], 'sourceFrames': pr['frames'],
                 'proxyFrames': got['frames'], 'startTimecode': pr['timecode'], 'rule': 'proxy frame n = original frame n'},
         'original': {k2: pr[k2] for k2 in ('width', 'height', 'codec', 'pixFmt', 'duration')},
         'made': time.strftime('%Y-%m-%dT%H:%M:%S')}
    if got['frames'] != pr['frames']:
        j['map']['warning'] = 'frame count differs (%d vs %d)' % (got['frames'], pr['frames'])
    with open(side + '.tmp', 'w') as f:
        json.dump(j, f, indent=1)
    os.replace(side + '.tmp', side)
    return j


def ensure(src, cache=None, fmt=None, bound=BOUND):
    cache = cache or default_cache()
    j = info(src, cache)
    if j and (fmt is None or j['format'] == fmt):
        now = time.time()
        os.utime(os.path.join(cache, j['file']), (now, now))
        j['cached'] = True
        return j
    os.makedirs(cache, exist_ok=True)
    pr = probe(src)
    need = int((pr.get('duration') or 0) / 60.0 * BYTES_PER_MINUTE)
    allowed = room(cache, bound)
    if need > allowed:
        raise NoRoom('no room on this Mac for a quick-scrub copy of this take: %d MB needed, %d MB allowed' % (need >> 20, allowed >> 20))
    evict(cache, allowed - need)
    j = make(src, cache, fmt)
    evict(cache, room(cache, bound), keep=j['file'])
    return j


def evict(cache=None, bound=BOUND, keep=None):
    cache = cache or default_cache()
    if not os.path.isdir(cache):
        return {'removed': [], 'bytes': 0}
    items = []
    for n in os.listdir(cache):
        p = os.path.join(cache, n)
        if n.endswith('.json') or n.startswith('.part-'):
            continue
        st = os.stat(p)
        items.append((st.st_atime if st.st_atime > st.st_mtime else st.st_mtime, st.st_size, n))
    total = sum(s for _, s, _ in items)
    removed = []
    for _, s, n in sorted(items):
        if total <= bound:
            break
        if n == keep:
            continue
        os.remove(os.path.join(cache, n))
        k = n.split('.')[0]
        try:
            os.remove(os.path.join(cache, k + '.json'))
        except OSError:
            pass
        total -= s
        removed.append(n)
    return {'removed': removed, 'bytes': total}


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    for c in ('make', 'ensure', 'info'):
        p = sub.add_parser(c)
        p.add_argument('src')
        p.add_argument('--cache')
        p.add_argument('--format', choices=sorted(FORMATS))
        p.add_argument('--width', type=int, default=WIDTH)
    p = sub.add_parser('evict')
    p.add_argument('--cache')
    p.add_argument('--bound', type=float, default=BOUND / (1 << 30))
    a = ap.parse_args(argv)
    if a.cmd == 'make':
        r = make(a.src, a.cache, a.format, a.width)
    elif a.cmd == 'ensure':
        try:
            r = ensure(a.src, a.cache, a.format)
        except NoRoom as e:
            json.dump({'error': 'noroom', 'detail': str(e)}, sys.stdout)
            print()
            return 3
    elif a.cmd == 'info':
        r = info(a.src, a.cache)
    else:
        r = evict(a.cache, int(a.bound * (1 << 30)))
    json.dump(r, sys.stdout, indent=1)
    print()
    return 0


if __name__ == '__main__':
    sys.exit(main())
