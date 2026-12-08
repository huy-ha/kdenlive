#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Check: a film or shoot title with ffmpeg filter-special characters (, ; [ ] ' :) breaks no render path
(agentic/autoedit/filterpath.py; README "deliver", "In the chat window").

Synthetic only (made on the fly, deleted after): the deliver check's small library, placed under a folder named like a
title "Picnic, day 1; [lake] 'swim': two" (library, grades, exports and the export's work all below it, as for an
artist's film). Then the same shot is exported by each engine, each with a grade whose white balance moves (so a LUT
and a sendcmd script go into the filter strings):
  fast      export.py, the default engine (Metal where it is exact)
  chain     export.py with the fast exporter's ffmpeg chain (the native tool hidden)
  render    export.py with KDL_EXPORT_ENGINE=ffmpeg (render.py, the older path)
Each must finish and its file must play; no filter string written by them names the title's folder.

usage: filtertitles.py --out DIR [--keep]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, '..', '..', '..'))
AUTO = os.path.join(TREE, 'agentic', 'autoedit')
sys.path.insert(0, AUTO)
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location('deliver_check', os.path.join(HERE, 'deliver.py'))
D = importlib.util.module_from_spec(_spec)   # the deliver check's synthetic library and export job (not autoedit's deliver.py)
_spec.loader.exec_module(D)

TITLE = "Picnic, day 1; [lake] 'swim': two"
FAILS = []


def check(ok, what, detail=''):
    print(('ok   ' if ok else 'FAIL ') + what + ('' if ok or not detail else '  (%s)' % str(detail)[-500:]), flush=True)
    if not ok:
        FAILS.append(what)


def plays(path, ff):
    r = subprocess.run([ff, '-v', 'error', '-i', path, '-f', 'null', '-'], capture_output=True, text=True)
    return r.returncode == 0 and os.path.getsize(path) > 0, r.stderr[-300:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    shutil.rmtree(out, ignore_errors=True)
    root = os.path.join(out, TITLE)
    os.makedirs(root)
    os.environ['KDL_EXPORT_SPEED'] = os.path.join(root, 'speed.json')
    os.environ['KDL_EXPORT_WORK'] = os.path.join(root, 'work')
    os.environ['KDL_PRERENDER'] = os.path.join(root, 'pre')
    os.environ['KDL_FILTER_CACHE'] = os.path.join(out, 'filterfiles')
    ff = D.ffmpeg()
    D.make_library(root, ff)
    # a white balance that moves along the shot: a sendcmd script and several LUTs in the graph
    grades = json.load(open(os.path.join(root, 'grades.json')))
    grades['grades']['S1'] = {'exposure': 0.3, 'temp': 4.0,
                              'wb_track': {'t': [0.0, 1.5, 3.0], 'r': [0.0, 0.08, -0.05], 'b': [0.0, -0.06, 0.04]}}
    json.dump(grades, open(os.path.join(root, 'grades.json'), 'w'))
    item = [{'clip': 'S1', 'name': 'Shot one', 'in_s': 0.0, 'out_s': 3.0, 'grade': 'S1'}]
    gx = os.environ.get('KDL_GRADEEXPORT')
    for name, env in (('fast', {}), ('chain', {'KDL_GRADEEXPORT': os.path.join(out, 'no-native-tool')}),
                      ('render', {'KDL_EXPORT_ENGINE': 'ffmpeg'})):
        saved = {k: os.environ.get(k) for k in ('KDL_GRADEEXPORT', 'KDL_EXPORT_ENGINE', 'KDL_BUILD')}
        os.environ.update(env)
        if name == 'chain':
            os.environ.pop('KDL_BUILD', None)
        try:
            jp, dest = D.export_job(root, name, 'sending', items=item)
            rc, st, wall, err = D.run_export(jp, dest)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        done = (st.get('done') or {})
        made = [d.get('path') for d in done.values() if d.get('ok')]
        engines = sorted({d.get('engine') for d in done.values()})
        check(rc == 0 and len(made) == 1, '%s: the export under the title %r finishes (%s, %.1f s)' % (name, TITLE, engines, wall),
              err or json.dumps(st)[-400:])
        if made:
            ok, e = plays(made[0], ff)
            check(ok, '%s: the file plays' % name, e)
    if gx is not None:
        os.environ['KDL_GRADEEXPORT'] = gx
    # every filter-file copy has a plain name in the neutral folder
    fc = os.path.join(out, 'filterfiles')
    names = os.listdir(fc) if os.path.isdir(fc) else []
    check(all(n.startswith('f_') for n in names), 'the files named in filter strings are plain copies in a neutral folder (%d)' % len(names), names[:5])
    print('\n' + ('all checks passed' if not FAILS else '%d failed: %s' % (len(FAILS), '; '.join(FAILS))))
    if not a.keep:
        shutil.rmtree(out, ignore_errors=True)
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
