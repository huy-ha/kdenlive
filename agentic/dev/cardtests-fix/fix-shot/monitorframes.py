#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The app's cached-frame pictures pick the frame nearest the time asked (src/agent/README.md section 32 "polish",
item 6: tools_gradecards.cpp logFrame / logFrameTime, the monitor's fast cells in tools_monitor.cpp), on a hidden
instance with synthetic media only.

    KDL_BUILD=<build dir> python monitorframes.py [--keep]

  monitor  monitor.frame (quality fast) of a take at several times: the picture is the cached frame whose time (the
           library's exact times) is nearest the time asked, never the old one-step-early file int(t / step)
"""
import argparse
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
KIT = os.environ.get('CARDTESTS_KIT', os.path.join(os.path.dirname(TREE), 'mac-perf', 'agentic', 'dev', 'cardtests'))
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(TREE), '_build', os.path.basename(TREE)))
sys.path.insert(0, KIT)
sys.path.insert(0, os.path.dirname(HERE))
import common.instance as kit_instance  # noqa: E402
from common.instance import Instance, scratch_dir  # noqa: E402
from common.cards import Chat  # noqa: E402
from common import library  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

kit_instance.RUN_DEV = os.path.join(TREE, 'agentic', 'run-dev.sh')
FAILS = []
NUM = {}


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)
    return ok


def gray(path, w=160, h=90):
    a = np.asarray(Image.open(path).convert('L').resize((w, h), Image.BILINEAR), np.float32)
    a = a - a.mean()
    return a / max(float(np.sqrt((a * a).mean())), 1e-6)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    work = scratch_dir('fix-mframes')
    shutil.rmtree(os.path.join(work, 'out'), ignore_errors=True)
    os.makedirs(os.path.join(work, 'out'))
    inst = Instance('fix-mframes')
    try:
        inst.stop()
    except Exception:  # noqa: BLE001
        pass
    for d in (inst.library_root, inst.chat_store):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
    inst.start(env={'KDL_SCRUB_CACHE': os.path.join(work, 'scrub')})
    chat = Chat(inst, 'monitorframes')
    try:
        run(chat, work)
    finally:
        if not a.keep:
            inst.stop()
    print('numbers: ' + json.dumps(NUM))
    print('\n%d failed%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    return 1 if FAILS else 0


def run(chat, work):
    chat.clear()
    lib = library.synthetic(chat.inst)
    libj = json.load(open(os.path.join(lib, 'library.json')))
    seq = chat.tool('sequence.get', {'effects': False})
    vids = sorted([c for c in seq.get('clips', []) if str(c.get('track', '')).startswith('V')], key=lambda c: c['position'])
    clip = next(c for c in vids if 'testsrc2' in str(c.get('file', '')))
    stem = os.path.splitext(clip['file'])[0]
    rec = next(c for c in libj['clips'] if c.get('id') == stem)
    fr = rec['frames']
    fdir = os.path.join(lib, fr['dir'])
    files = sorted(f for f in os.listdir(fdir) if f.endswith('.jpg'))
    times = fr['times'][:len(files)]
    step = float(fr.get('step_s') or 1.0)
    check('the library has exact times for its cached frames', fr.get('times_basis') == 'frame' and len(times) == len(files), fr.get('times_basis'))
    ref = [gray(os.path.join(fdir, f)) for f in files]
    fps = 24000 / 1001.0
    bin_id = clip.get('binId') or clip.get('bin')
    got, want, old = [], [], []
    for t in (0.1, 1.1, 2.6, 4.2):
        pos = int(round(t * fps))
        out = os.path.join(work, 'out', 'f%d.png' % pos)
        chat.tool('monitor.frame', {'binId': bin_id, 'position': pos, 'quality': 'fast', 'width': 320, 'path': out})
        g = gray(out)
        got.append(int(np.argmax([float((g * r).mean()) for r in ref])))
        ts = pos / fps
        want.append(min(range(len(times)), key=lambda i: (abs(times[i] - ts), i)))
        old.append(min(int(ts / step), len(files) - 1))
    NUM['monitor'] = {'picked': got, 'nearest': want, 'old': old, 'times': times}
    check('monitor: the fast picture is the cached frame nearest each time (not the old one-step-early file)', got == want and got != old,
          'files %s; nearest %s; the old reading %s; times %s' % (got, want, old, times))


if __name__ == '__main__':
    sys.exit(main())
