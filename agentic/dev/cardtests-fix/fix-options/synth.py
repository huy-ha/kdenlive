# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Synthetic library for the grade-options checks (no real footage): eight clips of 8 s, each a distinct ffmpeg
pattern with its own tone, the fourth 1.6x anamorphic (stored squeezed, tagged as the kit's synthetic one is), so a
string-out holds more shots than the card shows at once and one anamorphic shot among them. Ingested through the real
pipeline (library.ingest, as the artist's drop). Returns the library folder."""
import os
import subprocess

from common.library import FFMPEG, wait_ingest

R = 'rate=24000/1001'
PATTERNS = [
    ('O001_testsrc2', 'testsrc2=size=1920x1080:' + R, 330, False),
    ('O002_bars', 'smptehdbars=size=1920x1080:' + R, 440, False),
    ('O003_mandel', 'mandelbrot=size=1920x1080:' + R, 550, False),
    ('O004_anamorphic16x', 'testsrc=size=1920x1080:%s,scale=iw/1.6:ih,pad=iw*1.6:ih:(ow-iw)/2:0:gray' % R, 600, True),
    ('O005_red', 'color=c=0xb03020:size=1920x1080:%s,drawgrid=w=120:h=120:t=4:c=white' % R, 220, False),
    ('O006_blue', 'color=c=0x2040b0:size=1920x1080:%s,drawgrid=w=160:h=160:t=6:c=yellow' % R, 770, False),
    ('O007_green', 'color=c=0x30a040:size=1920x1080:%s,drawbox=x=600:y=300:w=700:h=480:c=white:t=fill' % R, 880, False),
    ('O008_rgb', 'rgbtestsrc=size=1920x1080:' + R, 990, False),
]


def make(out_dir, seconds=8):
    os.makedirs(out_dir, exist_ok=True)
    for name, v, f, ana in PATTERNS:
        p = os.path.join(out_dir, name + '.mov')
        if os.path.exists(p) and os.path.getsize(p) > 0:
            continue
        cmd = [FFMPEG, '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', v, '-f', 'lavfi',
               '-i', 'sine=frequency=%d:sample_rate=48000' % f, '-t', str(seconds), '-c:v', 'libx264', '-pix_fmt',
               'yuv420p', '-preset', 'veryfast', '-g', '12']
        if ana:
            cmd += ['-vf', 'setsar=8/5', '-aspect', '256:90', '-metadata', 'comment=anamorphic 1.6x squeeze']
        cmd += ['-c:a', 'aac', '-b:a', '128k', p]
        subprocess.run(cmd, check=True)
    return out_dir


def ingest(inst, timeout=900):
    d = make(os.path.join(os.path.dirname(inst.library_root), 'options-media'))
    before = set(os.listdir(inst.library_root))
    inst.call('library.ingest', {'paths': [d]}, ctx={'actor': 'user', 'origin': 'cardtests'}, timeout=60)
    return wait_ingest(inst, before, timeout)
