#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Tool test: the rolling-shutter read-out at three frame sizes (src/agent/README.md section 32 "polish", item 5;
agentic/autoedit/steady.py readout / plan).

Synthetic only (made in OUT): steadyrender.py's rolling-shutter take (scripted read-out 0.6 frame, fast sideways
tremor) rendered at 960x540, 1024x576, 1280x720 and 1920x1080, and its global-shutter twin at 960x540. For each size: the
survey's read-out; the take steadied (5 % crop) through the native exporter with and without the shear correction;
the lean left (top-vs-bottom shift change per frame, RMS % of the width; not at 960x540, which the native exporter
does not steady: its height is not a multiple of 8).

  readout    measured within 0.3 frame of 0.6 at every size (an under-read is said, with its number)
  lean       the correction never leaves more lean than steadying without it, at every size (an under-read read-out
             corrects less, never the wrong way), and clearly less at full size
  global     no correction on the global-shutter take

usage: rollingsizes.py --out DIR [--keep]
"""
import argparse
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AUTO = os.path.normpath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, HERE)
sys.path.insert(0, AUTO)
os.environ.setdefault('KDL_BUILD', os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(HERE)))), '_build',
                                                os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(HERE))))))
import numpy as np  # noqa: E402

FAILS = []
NUM = {}


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (('  -- ' + str(detail)) if detail not in ('', None) else ''), flush=True)
    if not ok:
        FAILS.append(name)
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--keep', action='store_true')
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    os.environ['KDL_SCRUB_CACHE'] = os.path.join(out, 'scrub')
    os.environ['KDL_EXPORT_SPEED'] = os.path.join(out, 'speedbook.json')
    import steadyrender as SR
    SR.WORK = os.path.join(out, 'work')
    import fastexport as fx
    import steady
    cache = os.path.join(out, 'steadycache')
    grade = {'exposure': 0.0, 'saturation': 1.0}
    nr = 6 * SR.FPS
    prs = SR.pose_rs(nr)

    def lean(path):
        g = SR.gray_frames(path)
        top = SR.motion(g, (10, 120))[0]
        bot = SR.motion(g, (150, 260))[0]
        return float(np.sqrt(np.mean((bot - top) ** 2)) / g.shape[2] * 100)

    for (w, h) in ((960, 540), (1024, 576), (1280, 720), (1920, 1080)):
        take = os.path.join(out, 'rolling-%d.mov' % w)
        if not os.path.exists(take):
            SR.make_take(take, prs, readout=0.6, w=w, h=h, pose_fn=SR.pose_rs)
        sv = steady.survey(take, cache, force=True)
        rs = sv['rollingShutter']
        check('readout: %dx%d within 0.3 frame of the scripted 0.6' % (w, h), rs.get('used') and abs(rs['readout'] - 0.6) <= 0.3, rs)
        NUM['%dx%d' % (w, h)] = {'readout': rs.get('readout'), 'r': rs.get('r'), 'used': rs.get('used')}
        if h % 8:
            continue        # the native exporter renders steadying only at sizes in steps of 8: the lean is measured at 1024x576
        tr = os.path.join(out, 'rolling-%d.kdsteady.json' % w)
        steady.plan(take, 5.0, cache, tr)
        j = json.load(open(tr))
        trn = os.path.join(out, 'rolling-%d.nors.kdsteady.json' % w)
        if 'rs' in j['fields']:
            i = j['fields'].index('rs')
            j['fields'].pop(i)
            j['frames'] = [f[:i] + f[i + 1:] for f in j['frames']]
        json.dump(j, open(trn, 'w'))
        er, en = os.path.join(out, 'rs-%d.mov' % w), os.path.join(out, 'nors-%d.mov' % w)
        SR.export(fx, take, er, grade, tr, canvas=(w, h))
        SR.export(fx, take, en, grade, trn, canvas=(w, h))
        ln = {'source': round(lean(take), 4), 'no correction': round(lean(en), 4), 'corrected': round(lean(er), 4)}
        NUM['%dx%d' % (w, h)]['lean'] = ln
        check('lean: %dx%d the correction never leaves more lean than steadying without it' % (w, h),
              ln['corrected'] <= ln['no correction'] * 1.02, ln)
        if w == 1920:
            check('lean: at full size clearly less with the correction', ln['corrected'] < 0.6 * ln['no correction'], ln)
    g = os.path.join(out, 'global-960.mov')
    if not os.path.exists(g):
        SR.make_take(g, prs, readout=0.0, w=960, h=540)
    gs = steady.survey(g, cache, force=True)['rollingShutter']
    NUM['global'] = gs
    check('global: no correction on the global-shutter take', not gs.get('used'), gs)
    print('numbers: ' + json.dumps(NUM))
    print('\n%d failed%s' % (len(FAILS), (': ' + ', '.join(FAILS)) if FAILS else ''))
    if not a.keep:
        shutil.rmtree(out, ignore_errors=True)
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
