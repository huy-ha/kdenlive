#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Tool test: the words of the size card and the export plan (src/agent/README.md "deliver", "cutexport", section 32
"polish"): a shot is named in film words, a rough size reads as a range, and no row says "measuring" after the
measurement ended.

Synthetic only (made in OUT): two 10-bit 4:2:2 HEVC takes (one with a scripted shaky camera, steadied at 4 %) and one
1.6x squeezed H.264 test pattern, in a library WITHOUT shot names and without camera settings (as footage that arrived
without metadata, before the assistant captioned it).

  names      the plan and the size card name the steadied shot "shot 2" (its number), never its file stem; with a
             caption the caption is used; the one-pass and the slower way alike; shots asked for by an older app (the
             item named by its stem) too
  slower     the squeezed take sends the cut the slower way: its trial is measured (every row has a time, the line
             never says "not measured"), no spread above 30 % is said as a percentage (rough rows are ranges)
  clips      the same for shots (deliver.sizes on the takes)

usage: sizewords.py --out DIR [--keep]
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AUTO = os.path.normpath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, HERE)
sys.path.insert(0, AUTO)          # the exporter's deliver.py, not this folder's deliver check
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(HERE)))), '_build',
                                                os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(HERE))))))
for _n in ('ffmpeg', 'ffprobe'):
    _c = os.path.expanduser('~/CraftRoot/bin/' + _n)
    if not os.environ.get(_n.upper()) and os.access(_c, os.X_OK):
        os.environ[_n.upper()] = _c
FF = os.environ.get('FFMPEG', 'ffmpeg')
FAILS = []
NUM = {}
PCT = re.compile(r'within about (\d+) %')


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)
    return ok


def no_stem(text, stems):
    return not any(s.lower() in text.lower() for s in stems)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    lib = os.path.join(out, 'library')
    os.makedirs(lib, exist_ok=True)
    for d in ('movies', 'steadycache', 'work', 'prerender'):
        shutil.rmtree(os.path.join(out if d in ('work', 'prerender') else lib, d), ignore_errors=True)
    os.environ.update({'KDL_EXPORT_WORK': os.path.join(out, 'work'), 'KDL_PRERENDER': os.path.join(out, 'prerender'),
                       'KDL_ARTIST_PREFS': os.path.join(out, 'prefs.json'), 'KDL_SCRUB_CACHE': os.path.join(out, 'scrub'),
                       'KDL_EXPORT_WATCH_PARENT': '0'})
    import cutexport as CE
    import export as EX
    import importlib.util
    spec = importlib.util.spec_from_file_location('deliver_tool', os.path.join(AUTO, 'deliver.py'))   # not this folder's check
    deliver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(deliver)
    import steady
    n = 6 * CE.FPS
    takes = {'calm_take_0101': (os.path.join(lib, 'calm_take_0101.mov'), CE.still(n)),
             'shaky_take_0102': (os.path.join(lib, 'shaky_take_0102.mov'), CE.shaky(n))}
    for k, (p, poses) in takes.items():
        if not os.path.exists(p):
            CE.make_take(p, poses, 0.0)
    sq = os.path.join(lib, 'wide_take_0103.mov')
    if not os.path.exists(sq):
        subprocess.run([FF, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc=size=1920x1080:rate=24,scale=iw/1.6:ih,pad=iw*1.6:ih:(ow-iw)/2:0:gray',
                        '-f', 'lavfi', '-i', 'sine=frequency=330:sample_rate=48000', '-t', '6', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
                        '-preset', 'veryfast', '-vf', 'setsar=8/5', '-c:a', 'aac', '-b:a', '128k', sq], check=True)
    stems = ['calm_take_0101', 'shaky_take_0102', 'wide_take_0103']
    paths = [takes[stems[0]][0], takes[stems[1]][0], sq]
    steady.survey(paths[1], os.path.join(lib, 'steadycache'), force=True)
    used = steady.use(lib, paths[1], 4.0, words='steady it within 4 %', cache=os.path.join(lib, 'steadycache'))
    check('the shaky take is steadied (steady.use)', bool(used.get('track')), used.get('cropUsed'))

    def library(captions=None):
        json.dump([dict({'clip': s, 'source_path': p, 'duration_s': 6.0, 'width': 1920, 'height': 1080, 'shot': i + 1},
                        **({'caption': captions[i]} if captions else {})) for i, (s, p) in enumerate(zip(stems, paths))],
                  open(os.path.join(lib, 'clips.json'), 'w'))
        json.dump({'version': 2, 'grades': {'%s@%d' % (s, i): {'exposure': 0.0, 'saturation': 1.0} for i, s in enumerate(stems)}},
                  open(os.path.join(lib, 'grades.json'), 'w'))

    def cut_job(name, which):
        segs = [{'clip': stems[i], 'in_s': 0.5, 'out_s': 3.0, 'grade': '%s@%d' % (stems[i], i)} for i in which]
        edl = os.path.join(lib, 'edl-%s.json' % name)
        json.dump({'title': 'Words test', 'segments': segs}, open(edl, 'w'))
        job = {'title': 'Words test', 'dest': os.path.join(lib, 'movies', name), 'preset': 'deliver', 'mode': 'cut', 'cache': lib,
               'grades': os.path.join(lib, 'grades.json'), 'edl': edl, 'fps': '24/1', 'squeeze': {stems[2]: 1.6},
               'deliver': {'height': 720, 'quality': 70, 'aac': 96, 'label': '720p'}}
        jp = os.path.join(lib, 'job-%s.json' % name)
        json.dump(job, open(jp, 'w'))
        return jp

    def clips_job(name, which, named_by_stem=True):
        job = {'title': 'Words test', 'dest': os.path.join(lib, 'movies', name), 'preset': 'deliver', 'mode': 'clips', 'cache': lib,
               'grades': os.path.join(lib, 'grades.json'), 'squeeze': {stems[2]: 1.6},
               'deliver': {'height': 720, 'quality': 70, 'aac': 96, 'label': '720p'},
               'items': [dict({'clip': stems[i], 'in_s': 0.0, 'out_s': 3.0, 'grade': '%s@%d' % (stems[i], i)},
                              **({'name': stems[i]} if named_by_stem else {})) for i in which]}
        jp = os.path.join(lib, 'job-%s.json' % name)
        json.dump(job, open(jp, 'w'))
        return jp

    def words(d):
        return ' '.join(str(d.get(k) or '') for k in ('line', 'path_line', 'shot', 'measured_on')) + ' ' + ' '.join(
            str(x.get('name')) for x in (d.get('steadied') or []) + (d.get('unsteadied') or [])) + ' ' + ' '.join(str(x) for x in d.get('measured') or [])

    library()
    # ---------------------------------------------------------------- names: one pass, slower, shots
    pl = EX.plan(cut_job('one', [0, 1]), sample=False)
    check('names: the one-pass plan names the steadied shot by its number, never its file', 'Shot 2 is steadied' in pl['line']
          and no_stem(words(pl), stems), pl['line'])
    pl = EX.plan(cut_job('slow', [0, 1, 2]), sample=False)
    check('names: the slower way names the steadied shot by its number', 'for shot 2' in pl['line'] and no_stem(words(pl), stems), pl['line'])
    lad = deliver.sizes(clips_job('shots', [1]), frames=[720], qualities=[70], emit=lambda d: None, with_time=False)
    check('names: the size card for a shot named by its file (an older app) says "shot 2"', 'Shot 2 is steadied' in lad['line']
          and no_stem(words(lad), stems), words(lad)[:400])
    library(['the calm garden', 'running to the gate', 'wide test card'])
    lad = deliver.sizes(clips_job('shots-c', [1]), frames=[720], qualities=[70], emit=lambda d: None, with_time=False)
    check('names: with captions, the caption', 'Running to the gate is steadied' in lad['line'] and no_stem(words(lad), stems), lad['line'])
    library()

    # ---------------------------------------------------------------- slower: a measured time, no absurd percentage
    lad = deliver.sizes(cut_job('slow', [0, 1, 2]), frames=[720], emit=lambda d: None)
    rows = lad['rows']
    NUM['slower_rows'] = [(r['words'], r['size'], r['error_pct'], r.get('time')) for r in rows]
    check('slower: the cut goes the slower way (the squeezed take)', lad.get('path') == 'slower', lad.get('line'))
    check('slower: every row has a measured time; the line never says "not measured"', rows and all(r.get('seconds') for r in rows)
          and 'not measured' not in lad['line'] and 'could not be measured' not in lad['line'], (lad['line'], NUM['slower_rows']))
    pcts = [int(x) for x in PCT.findall(lad['line'])]
    check('slower: no spread above 30 % said as a percentage; rough rows are plain ranges',
          all(p <= 30 for p in pcts) and all(('–' in r['size']) == (r['error_pct'] > 30) for r in rows), (lad['line'], NUM['slower_rows']))

    # ---------------------------------------------------------------- clips: the same for shots
    lad = deliver.sizes(clips_job('three', [0, 1, 2], named_by_stem=False), frames=[720], emit=lambda d: None)
    rows = lad['rows']
    NUM['clips_rows'] = [(r['words'], r['size'], r['error_pct'], r.get('time')) for r in rows]
    pcts = [int(x) for x in PCT.findall(lad['line'])]
    check('clips: every row has a time or says it has none; no spread above 30 % as a percentage; no file names',
          rows and all(r.get('seconds') or r.get('time') == 'no time' for r in rows) and all(p <= 30 for p in pcts)
          and all(('–' in r['size']) == (r['error_pct'] > 30) for r in rows) and no_stem(words(lad), stems), (lad['line'], NUM['clips_rows']))

    print('numbers: ' + json.dumps(NUM))
    print('\n%d failed%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    if not a.keep:
        shutil.rmtree(out, ignore_errors=True)
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
