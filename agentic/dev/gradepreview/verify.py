# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Compare the GPU preview (16-bit readout written by `gradepreview --verify DIR`) with the Python reference.

    python verify.py DIR

Reports, in 10-bit code values (1 code = 1/1023), the error of the shader against
  * the same LUT interpolated on the CPU in float64 (trilinear / tetrahedral): isolates texture precision + shader maths
  * the exact grade transform per pixel (no LUT): adds the LUT's own interpolation error
and, for comparison, what an 8-bit or a 16-bit-unorm LUT texture would have cost (simulated on the CPU)."""
import json
import os
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'autoedit'))
import colorsci as cs  # noqa: E402


def readout(d, kind):
    chans = []
    for c in range(3):
        im = np.asarray(Image.open(os.path.join(d, 'readout_%s_%d.png' % (kind, c))).convert('RGB'), dtype=np.float64)
        chans.append((im[..., 0] * 256 + im[..., 1]) / 65535.0)
    return np.stack(chans, -1)


def stats(name, a, b, mask=None):
    e = np.abs(a - b) * 1023.0
    if mask is not None:
        e = e[mask]
    print('  %-58s max %6.3f  p99.9 %6.3f  mean %6.4f  (10-bit codes)' % (name, e.max(), np.percentile(e, 99.9), e.mean()))
    return float(e.max())


def main(d):
    meta = json.load(open(os.path.join(d, 'meta.json')))
    grade, size = meta['grade'], int(meta['size'])
    src = np.asarray(Image.open(os.path.join(d, 'source.png')).convert('RGB'), dtype=np.float64) / 255.0
    table = np.asarray(cs.bake_lut(grade, size), dtype=np.float64)
    tri, tet = readout(d, 'tri'), readout(d, 'tetra')
    h = min(src.shape[0], tri.shape[0])
    w = min(src.shape[1], tri.shape[1])
    if tri.shape[:2] != src.shape[:2]:
        print('note: readout %s vs source %s (device pixel ratio %s): comparing the common area' % (tri.shape[:2], src.shape[:2], meta.get('dpr')))
    src, tri, tet = src[:h, :w], tri[:h, :w], tet[:h, :w]
    exact = cs.grade_transform(src.reshape(-1, 3), grade).reshape(src.shape)
    ref_tri = cs.apply_lut(src, table, size)
    ref_tet = cs.apply_lut_tetrahedral(src.reshape(-1, 3), table, size).reshape(src.shape) if hasattr(cs, 'apply_lut_tetrahedral') else None
    print('grade %s, LUT %d^3, %dx%d pixels' % (json.dumps(grade), size, w, h))
    print('shader vs CPU interpolation of the same float64 LUT (texture precision + shader maths):')
    stats('trilinear shader vs colorsci.apply_lut', tri, ref_tri)
    if ref_tet is not None:
        stats('tetrahedral shader vs colorsci.apply_lut_tetrahedral', tet, ref_tet)
    print('shader vs exact per-pixel grade (adds the LUT interpolation error):')
    stats('trilinear shader vs grade_transform', tri, exact)
    stats('tetrahedral shader vs grade_transform', tet, exact)
    print('texture formats, simulated on the CPU (trilinear, same pixels):')
    for name, q in (('8-bit unorm LUT', lambda t: np.round(t * 255) / 255),
                    ('16-bit half float LUT (what the preview uses)', lambda t: t.astype(np.float16).astype(np.float64)),
                    ('16-bit unorm LUT', lambda t: np.round(t * 65535) / 65535)):
        stats(name + ' vs float64 LUT', cs.apply_lut(src, q(table), size), ref_tri)


if __name__ == '__main__':
    main(sys.argv[1])
