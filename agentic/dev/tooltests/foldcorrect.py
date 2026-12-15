#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Correctness items found by a colourist on two shoots (December 2026), each folded into the pipeline, each checked here.

  python3 agentic/dev/tooltests/foldcorrect.py --out DIR [--only a,b] [--footage DIR] [--tool PATH/gradeexport]

Synthetic or generated material only, except the 'real' checks: they take --footage (a folder of camera files) and are
skipped (not failed) when it is absent. Writes OUT/foldcorrect.json; exit code = number of failed checks.

  gain        rtmd gain is a signed number (655.36 - x read unsigned is -x dB); old libraries are read signed too
  clip        a take under the camera's base ISO clips lower on the S-Log3 code; the solver expects it there
"""
import argparse
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AUTOEDIT = os.path.abspath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTOEDIT)

import numpy as np  # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append({'check': name, 'ok': bool(ok), 'detail': detail})
    print('%s  %s  %s' % ('PASS' if ok else 'FAIL', name, detail), flush=True)


# ------------------------------------------------------------------------------------------------------------- gain
def t_gain(a):
    from ingest import probe
    import exposurehold as EH
    # the camera's two bytes for -12 dB (-1200 = 0xFB50) and -1 dB, +14 dB
    for raw, want in ((b'\xfb\x50', -12.0), (b'\xff\x9c', -1.0), (b'\x05\x78', 14.0)):
        got = probe.decode_rtmd({0x810a: raw}).get('gain_db')
        check('gain: field %s reads %+.2f dB' % (raw.hex(), want), got == want, 'got %r' % got)
    check('gain: an old library value 643.36 is -12 dB', probe.signed_gain(643.36) == -12.0, repr(probe.signed_gain(643.36)))
    # a take whose gain steps 0 -> -1 -> -2 dB (as C0097): the hold stays within a few stops (was -108.7 .. +0.7)
    fps, ppf, nfr = 24000 / 1001.0, 29, 480
    s = {'gain_db': [[0, 0.0], [160 * ppf, 654.36], [320 * ppf, 653.36]], 'shutter_s': [[0, 1 / 48.0]]}
    h = EH.hold_track(s, nfr * ppf, nfr / fps, fps)
    check('gain: hold of a -1 / -2 dB take stays small', h is not None and max(abs(x) for x in h['range']) < 0.5,
          'range %s' % (h and h['range']))


# ------------------------------------------------------------------------------------------------------------- clip
def t_clip(a):
    import grade
    import colorsci as cs
    check('clip: ISO 160 (-12 dB) is 2 stops under base', abs(grade.stops_below_base(-12.0) - 1.993) < 0.01, '%.3f' % grade.stops_below_base(-12.0))
    check('clip: an unsigned old value counts the same', abs(grade.stops_below_base(643.36) - grade.stops_below_base(-12.0)) < 1e-9)
    e = grade.expected_clip_code(0.8824, -12.0)
    check('clip: expected clip code at ISO 160 near the measured 0.727 (8-bit cache)', abs(e - 0.727) < 0.01, '%.4f' % e)
    check('clip: at or above base nothing changes', grade.expected_clip_code(0.8824, 14.0) == 0.8824)
    check('clip: scene_white below 0.5 is a valid grade (a low clip pushed through a dark exposure)',
          not cs.validate_grade({'version': 2, 'scene_white': 0.3})[0].get('_errors'))


TESTS = {'gain': t_gain, 'clip': t_clip}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--only', default='')
    ap.add_argument('--footage', default=os.environ.get('KDL_FOOTAGE', ''))
    ap.add_argument('--tool', default='')
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    only = [x for x in a.only.split(',') if x]
    for name, fn in TESTS.items():
        if only and name not in only:
            continue
        try:
            fn(a)
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            check('%s: raised' % name, False, repr(e)[:300])
    json.dump(RESULTS, open(os.path.join(a.out, 'foldcorrect.json'), 'w'), indent=1)
    bad = sum(1 for r in RESULTS if not r['ok'])
    print('%d checks, %d failed' % (len(RESULTS), bad))
    return bad


if __name__ == '__main__':
    sys.exit(main())
