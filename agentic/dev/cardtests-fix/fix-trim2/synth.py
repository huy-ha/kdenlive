# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Synthetic library for the gap4 tests (no real footage needed; added because the integration library the first
scripts cloned no longer exists). Eight 16:9 clips of 20 s, each a distinct ffmpeg pattern with its own tone, ingested
through the real pipeline (library.ingest as the artist's drop). Returns the library folder."""
import os, subprocess
from common.library import FFMPEG, wait_ingest

PATTERNS = [
    ('B001_testsrc2', 'testsrc2=size=1920x1080:rate=24000/1001', 330),
    ('B002_bars', 'smptehdbars=size=1920x1080:rate=24000/1001', 440),
    ('B003_mandel', 'mandelbrot=size=1920x1080:rate=24000/1001', 550),
    ('B004_rgb', 'rgbtestsrc=size=1920x1080:rate=24000/1001', 660),
    ('B005_red', 'color=c=0xb03020:size=1920x1080:rate=24000/1001,drawgrid=w=120:h=120:t=4:c=white', 220),
    ('B006_blue', 'color=c=0x2040b0:size=1920x1080:rate=24000/1001,drawgrid=w=160:h=160:t=6:c=yellow', 770),
    ('B007_green', 'color=c=0x30a040:size=1920x1080:rate=24000/1001,drawbox=x=600:y=300:w=700:h=480:c=white:t=fill', 880),
    ('B008_cells', 'cellauto=size=1920x1080:rate=24000/1001:rule=110', 990),
]


def make(out_dir, seconds=20):
    os.makedirs(out_dir, exist_ok=True)
    for name, v, f in PATTERNS:
        p = os.path.join(out_dir, name + '.mov')
        if os.path.exists(p) and os.path.getsize(p) > 0:
            continue
        cmd = [FFMPEG, '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', v, '-f', 'lavfi',
               '-i', 'sine=frequency=%d:sample_rate=48000' % f, '-t', str(seconds), '-c:v', 'libx264', '-pix_fmt',
               'yuv420p', '-preset', 'veryfast', '-g', '12', '-c:a', 'aac', '-b:a', '128k', p]
        subprocess.run(cmd, check=True)
    return out_dir


def ingest(inst, timeout=900):
    d = make(os.path.join(os.path.dirname(inst.library_root), 'g4-media'))
    before = set(os.listdir(inst.library_root))
    inst.call('library.ingest', {'paths': [d]}, ctx={'actor': 'user', 'origin': 'cardtests'}, timeout=60)
    return wait_ingest(inst, before, timeout)
