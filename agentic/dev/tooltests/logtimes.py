#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Tool test: the cached log frames' "times" are the moments their pictures show (agentic/autoedit/ingest/media.py
log_frame_times; read by the colour card through tools_gradecards.cpp logFrameTime, lookframes.py, wbsteady.py).

A synthetic 23.976 fps take whose every frame differs (moving test pattern) and a 25 fps one, through the ingest's own
decode pass (media.decode_pass, software decode): each cached frame is matched against every frame of the camera file
(smallest difference) and must be the frame its time names (round(time x fps)); the old reading (i x step) is shown for
comparison. Then the keyframe-only decode (a long-GOP take): each cached frame is the keyframe its time names.

usage: logtimes.py --out DIR
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AUTO = os.path.normpath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTO)
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

FF = os.path.expanduser('~/CraftRoot/bin/ffmpeg')
FP = os.path.expanduser('~/CraftRoot/bin/ffprobe')
FAILS = []


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)


def frames_of(path, w=160, h=90):
    r = subprocess.run([FF, '-v', 'error', '-i', path, '-vf', 'scale=%d:%d:flags=area' % (w, h), '-pix_fmt', 'gray', '-f', 'rawvideo', '-'],
                       capture_output=True)
    return np.frombuffer(r.stdout, np.uint8).reshape(-1, h, w).astype(np.float32)


def one(out, name, rate, seconds, gop, hw=False):
    from ingest import media
    src = os.path.join(out, name + '.mp4')
    subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=640x360:r=%s:d=%g' % (rate, seconds), '-c:v', 'libx264',
                    '-pix_fmt', 'yuv420p', '-g', str(gop), '-keyint_min', str(gop), '-sc_threshold', '0', src], check=True)
    root = os.path.join(out, name + '-lib')
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root)
    lf, strip, motion = media.decode_pass(FF, FP, src, float(seconds), root, 'frames_log/c', 'strips/c.jpg', 640, 360, 640, 360, hw=hw)
    media.release_motion(motion)
    a, b = rate.split('/') if '/' in rate else (rate, '1')
    fps = float(a) / float(b)
    allf = frames_of(src)
    files = sorted(glob.glob(os.path.join(root, 'frames_log', 'c', '*.jpg')))
    got, want, old = [], [], []
    for i, f in enumerate(files):
        im = np.asarray(Image.open(f).convert('L').resize((160, 90), Image.BILINEAR), np.float32)
        got.append(int(np.argmin(((allf - im) ** 2).mean(axis=(1, 2)))))
        want.append(int(round(lf['times'][i] * fps)))
        old.append(int(round(i * lf['step_s'] * fps)))
    return lf, got, want, old


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    for name, rate, secs, gop in (('t2398', '24000/1001', 8, 12), ('t25', '25', 8, 12)):
        lf, got, want, old = one(out, name, rate, secs, gop)
        check('%s: every cached frame is the frame its time names' % name, got == want and lf.get('times_basis') == 'frame',
              'matched %s; times say %s; the old reading said %s' % (got, want, old))
    # a long take with a short keyframe interval decodes keyframes only (media.KEY_MIN_DURATION): its times are keyframes
    from ingest import media
    secs = max(int(media.KEY_MIN_DURATION) + 2, 8)
    lf, got, want, old = one(out, 'tkey', '24000/1001', secs, 12)
    check('keyframes: every cached frame is the keyframe its time names', got == want,
          'decoder %s; matched %s...; times say %s...; old %s...' % (lf.get('decoder', '?'), got[:8], want[:8], old[:8]))
    for f in glob.glob(os.path.join(out, '*')):
        shutil.rmtree(f, ignore_errors=True) if os.path.isdir(f) else os.remove(f)
    print('\n%d failed' % len(FAILS))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
