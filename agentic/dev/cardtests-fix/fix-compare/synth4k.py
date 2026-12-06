# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Synthetic camera footage for the look compare checks: five 6 s clips of 3840 x 2160 10-bit HEVC (as the filmmaker's
camera records), distinct test patterns with their own tone, one with a skin-coloured block near the centre and one
long-ish take that brightens. No real footage. Ingested through the real pipeline (library.ingest). Returns the
library folder."""
import os
import subprocess

from common.library import FFMPEG, wait_ingest

R = 'rate=24000/1001'
PATTERNS = [
    ('K001_skin', 'smptehdbars=size=3840x2160:%s,drawbox=x=1400:y=700:w=1000:h=800:color=0xD09070:t=fill' % R, 330),
    ('K002_testsrc2', 'testsrc2=size=3840x2160:' + R, 440),
    ('K003_rising', 'testsrc2=size=3840x2160:%s,eq=brightness=-0.45+0.15*t' % R, 550),
    ('K004_green', 'color=c=0x30a040:size=3840x2160:%s,drawbox=x=1200:y=600:w=1400:h=960:c=white:t=fill' % R, 660),
    ('K005_mandel', 'mandelbrot=size=3840x2160:' + R, 770),
]


def make(out_dir, seconds=6):
    os.makedirs(out_dir, exist_ok=True)
    for name, v, f in PATTERNS:
        p = os.path.join(out_dir, name + '.mov')
        if os.path.exists(p) and os.path.getsize(p) > 0:
            continue
        base = [FFMPEG, '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', v, '-f', 'lavfi',
                '-i', 'sine=frequency=%d:sample_rate=48000' % f, '-t', str(seconds), '-vf', 'format=p010le']
        tail = ['-tag:v', 'hvc1', '-c:a', 'aac', '-b:a', '128k', p]
        if subprocess.run(base + ['-c:v', 'hevc_videotoolbox', '-b:v', '30M'] + tail).returncode != 0:
            subprocess.run(base + ['-c:v', 'libx265', '-preset', 'ultrafast'] + tail, check=True)
    return out_dir


def ingest(inst, timeout=900):
    d = make(os.path.join(os.path.dirname(inst.library_root), 'compare-media-4k'))
    before = set(os.listdir(inst.library_root))
    inst.call('library.ingest', {'paths': [d]}, ctx={'actor': 'user', 'origin': 'cardtests'}, timeout=60)
    return wait_ingest(inst, before, timeout)
