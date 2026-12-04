#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The baked LUT of a grade must follow the CONTENT of the look the grade names (src/agent/tools_grade.cpp).

  KDL_BUILD=... KDL_INSTANCE=tt agentic/run-dev.sh start
  python3 agentic/dev/tooltests/lutcache.py --socket /tmp/kdl-agentic-tt.sock --out /some/scratch/dir

A grade refers to its look by name or file. The table file used to be named by a hash of the grade dict alone, and an
existing file was reused: after a look had been refined, grade.set kept attaching the table baked from the old look.
The name now covers the look's content and the colour engine. Checked here on one synthetic clip: the same grade and
look reuse one file; after the look file changes grade.get reports lutOutdated while the clip keeps the table it was
graded with; grade.set then bakes a new file and leaves the old one alone; the table size is part of the name.
Exit code 0 when every check passed.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenario import Editor, FAILS, check, ffmpeg  # noqa: E402

LOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'autoedit', 'looks')


def digest(path):
    with open(path, 'rb') as f:
        return hashlib.sha1(f.read()).hexdigest()[:12]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--socket', required=True)
    ap.add_argument('--out', required=True, help='scratch directory (synthetic clip, the look file under test)')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    clip = os.path.join(out, 'pattern.mp4')
    if not os.path.exists(clip):
        subprocess.run([ffmpeg(), '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=24000/1001', '-f', 'lavfi', '-i',
                        'sine=frequency=440:sample_rate=48000', '-t', '3', '-pix_fmt', 'yuv420p', '-c:v', 'libx264', '-c:a', 'aac', clip], check=True)
    look = os.path.join(out, 'probe-look.json')
    shutil.copy(os.path.join(LOOKS, 'filmic-soft.json'), look)

    ed = Editor(a.socket)
    ed.ok('project.create', {'width': 1920, 'height': 1080, 'fps': '24000/1001', 'discard': True})
    ed.ok('library.import', {'paths': [clip], 'timeoutMs': 120000})
    listing = ed.ok('library.list', {'limit': 50})
    items = listing.get('clips') or listing.get('items') or []
    bin_id = [str(i['bin']) for i in items if i.get('type') != 'Timeline'][0]
    seq = ed.ok('sequence.create', {'name': 'lut cache test', 'videoTracks': 1, 'audioTracks': 1})
    sid = seq.get('uuid') or seq.get('sequence')
    ed.ok('sequence.append', {'sequence': sid, 'items': [{'binId': bin_id, 'in': 0, 'out': 47}]})
    got = ed.ok('sequence.get', {'sequence': sid})
    cid = [c for c in got['clips'] if not c.get('audio') and str(c.get('track', '')).upper().startswith('V')][0]['id']
    target = {'sequence': sid, 'clipId': cid}

    def state():
        return ed.ok('grade.get', target)['grades'][0]

    grade = {'exposure': -1.0, 'look': {'file': look, 'strength': 1.0}}
    p1 = ed.ok('grade.set', dict(target, grade=grade))['graded'][0]['lut']
    check(os.path.exists(p1), 'first bake wrote %s' % os.path.basename(p1))
    st = state()
    check(not st.get('lutOutdated') and not st.get('lutMissing'), 'a fresh table is neither missing nor outdated')
    h1 = digest(p1)
    check(ed.ok('grade.set', dict(target, grade=grade))['graded'][0]['lut'] == p1, 'same grade, same look content: the same file is reused')

    d = json.load(open(look))
    d['tone']['contrast'] = round(d['tone'].get('contrast', 1.0) + 0.08, 3)
    time.sleep(1.1)   # modification times have one-second resolution on some file systems
    with open(look, 'w') as f:
        json.dump(d, f)
    st = state()
    check(st.get('lutOutdated') is True, 'after the look file changed, grade.get reports lutOutdated')
    check(st.get('lut') == p1 and digest(p1) == h1, 'the clip keeps the table it was graded with, untouched')

    p2 = ed.ok('grade.set', dict(target, grade=grade))['graded'][0]['lut']
    check(p2 != p1, 'grade.set with the same grade now bakes a new file (%s)' % os.path.basename(p2))
    check(os.path.exists(p1) and digest(p1) == h1, 'the earlier file still exists unchanged (other clips or documents may point at it)')
    check(os.path.exists(p2) and digest(p2) != h1, 'the new table differs from the old one')
    st = state()
    check(not st.get('lutOutdated') and st.get('lut') == p2, 'the clip points at the new file and is up to date')

    p3 = ed.ok('grade.set', dict(target, grade={'exposure': -1.0, 'look': {'name': 'filmic-soft', 'strength': 1.0}}))['graded'][0]['lut']
    check(os.path.basename(p3) not in (os.path.basename(p1), os.path.basename(p2)), 'the same look referred to by name gets its own file')
    p4 = ed.ok('grade.set', dict(target, grade={'exposure': -1.0}))['graded'][0]['lut']
    p5 = ed.ok('grade.set', dict(target, grade={'exposure': -1.0}, size=65))['graded'][0]['lut']
    check(p4 != p5 and p5.endswith('-65.cube'), 'the table size is part of the name')
    check(not state().get('lutOutdated'), 'a 65-point table is recognised as up to date')

    print('\n%d failure%s' % (len(FAILS), '' if len(FAILS) == 1 else 's'))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
