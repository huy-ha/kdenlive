# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Colour science for the automatic grade: camera log decoding, gamut transforms, chromatic adaptation,
gamut compression, tone scale, display encoding and 3D LUT baking.

Signal path implemented by :func:`grade_transform` (all per pixel, scene-referred until the tone scale):

    camera code values (S-Log3, full range R'G'B')
      -> scene-linear camera RGB (S-Gamut3 or S-Gamut3.Cine), 0.18 = 18 % grey
      -> black point / veiling-flare subtraction (per channel, optional)
      -> working space: linear Rec.2020, D65
      -> white balance (von Kries scaling in CAT16 cone space) and exposure (scalar gain)
      -> look trims: contrast about mid grey and saturation (both scene-linear)
      -> gamut compression towards the achromatic axis (parametric, ACES RGC style)
      -> tone scale per channel (ACES 2.0 "Daniele" curve for a 100 nit display)
      -> linear Rec.709 display light -> gamut compression into Rec.709 -> BT.1886 encoding (gamma 2.4)

Only numpy is required.
"""
import numpy as np

# ---------------------------------------------------------------------------------------------------------------------
# camera transfer functions


def slog3_to_linear(x):
    """Sony S-Log3 code value (0..1, i.e. 10-bit code value / 1023) -> scene reflectance (0.18 = 18 % grey).
    From Sony's "Technical Summary for S-Gamut3.Cine/S-Log3 and S-Gamut3/S-Log3"."""
    x = np.asarray(x, dtype=np.float64)
    hi = (10.0 ** ((x * 1023.0 - 420.0) / 261.5)) * (0.18 + 0.01) - 0.01
    lo = (x * 1023.0 - 95.0) * 0.01125000 / (171.2102946929 - 95.0)
    return np.where(x >= 171.2102946929 / 1023.0, hi, lo)


def linear_to_slog3(y):
    y = np.asarray(y, dtype=np.float64)
    hi = (420.0 + np.log10(np.maximum(y + 0.01, 1e-12) / (0.18 + 0.01)) * 261.5) / 1023.0
    lo = (y * (171.2102946929 - 95.0) / 0.01125000 + 95.0) / 1023.0
    return np.where(y >= 0.01125000, hi, lo)


SLOG3_STOP = 261.5 * np.log10(2.0) / 1023.0  # code-value distance of one stop on the logarithmic segment (0.0770)

# ---------------------------------------------------------------------------------------------------------------------
# colour spaces

D65 = (0.3127, 0.3290)
PRIMARIES = {
    'S-Gamut3': ((0.730, 0.280), (0.140, 0.855), (0.100, -0.050)),
    'S-Gamut3.Cine': ((0.766, 0.275), (0.225, 0.800), (0.089, -0.087)),
    'Rec.2020': ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046)),
    'Rec.709': ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060)),
}


def rgb_to_xyz_matrix(primaries, white=D65):
    (xr, yr), (xg, yg), (xb, yb) = primaries
    xw, yw = white
    m = np.array([[xr / yr, xg / yg, xb / yb], [1.0, 1.0, 1.0], [(1 - xr - yr) / yr, (1 - xg - yg) / yg, (1 - xb - yb) / yb]])
    w = np.array([xw / yw, 1.0, (1 - xw - yw) / yw])
    return m * np.linalg.solve(m, w)


def conversion_matrix(src, dst):
    """3x3 matrix taking linear RGB in colour space `src` to linear RGB in `dst` (both D65, no adaptation needed)."""
    return np.linalg.inv(rgb_to_xyz_matrix(PRIMARIES[dst])) @ rgb_to_xyz_matrix(PRIMARIES[src])


WORKING = 'Rec.2020'
M_WORK_TO_XYZ = rgb_to_xyz_matrix(PRIMARIES[WORKING])
M_XYZ_TO_WORK = np.linalg.inv(M_WORK_TO_XYZ)
M_WORK_TO_709 = conversion_matrix(WORKING, 'Rec.709')
LUMA_WORK = M_WORK_TO_XYZ[1]  # luminance weights of the working space
LUMA_709 = rgb_to_xyz_matrix(PRIMARIES['Rec.709'])[1]

M_CAT16 = np.array([[0.401288, 0.650173, -0.051461], [-0.250268, 1.204414, 0.045854], [-0.002079, 0.048952, 0.953127]])


def white_balance_matrix(neutral_rgb):
    """Matrix (working space -> working space) that maps `neutral_rgb` (the working-space RGB of something that should be
    achromatic) onto the grey axis by von Kries scaling in CAT16 cone space, preserving its luminance."""
    neutral_rgb = np.asarray(neutral_rgb, dtype=np.float64)
    lms_src = M_CAT16 @ (M_WORK_TO_XYZ @ neutral_rgb)
    lms_dst = M_CAT16 @ (M_WORK_TO_XYZ @ np.ones(3))
    m = M_XYZ_TO_WORK @ np.linalg.inv(M_CAT16) @ np.diag(lms_dst / lms_src) @ M_CAT16 @ M_WORK_TO_XYZ
    out = m @ neutral_rgb
    return m * (float(LUMA_WORK @ neutral_rgb) / float(LUMA_WORK @ out))


def neutral_from_logchroma(rg, bg):
    """Working-space RGB of a neutral described by log2(R/G) and log2(B/G)."""
    return np.array([2.0 ** rg, 1.0, 2.0 ** bg])


# ---------------------------------------------------------------------------------------------------------------------
# gamut compression (parametric distance compression towards the achromatic axis, as in the ACES Reference Gamut Compression)


def _compress_distance(d, threshold, limit, power):
    if limit <= threshold:
        return d
    scale = (limit - threshold) / (((1.0 - threshold) / (limit - threshold)) ** -power - 1.0) ** (1.0 / power)
    nd = np.maximum(d - threshold, 0.0) / scale
    compressed = threshold + scale * nd / (1.0 + nd ** power) ** (1.0 / power)
    return np.where(d < threshold, d, compressed)


def gamut_compress(rgb, threshold=(0.815, 0.803, 0.880), limit=(1.147, 1.264, 1.312), power=1.2):
    """Compress colours whose components fall below zero (outside the RGB gamut) back inside, leaving colours with a
    distance below `threshold` untouched. `limit` is the distance that is mapped exactly onto the gamut boundary."""
    rgb = np.asarray(rgb, dtype=np.float64)
    ach = np.max(rgb, axis=-1, keepdims=True)
    safe = np.where(ach == 0.0, 1.0, np.abs(ach))
    dist = np.where(ach == 0.0, 0.0, (ach - rgb) / safe)
    out = np.empty_like(rgb)
    for c in range(3):
        out[..., c] = _compress_distance(dist[..., c], threshold[c], limit[c], power)
    return ach - out * safe


# distances of the Rec.2020 primaries when expressed in Rec.709: what "just outside" means for the display gamut
REC709_LIMIT = (1.52, 1.08, 1.09)
REC709_THRESHOLD = (0.80, 0.80, 0.80)

# ---------------------------------------------------------------------------------------------------------------------
# tone scale (ACES 2.0 output transform tone curve by Daniele Siragusano), display encoding


def tonescale_params(peak=100.0, g=1.15, c=0.18, c_d=10.013, w_g=0.14, t_1=0.04, r_hit_min=128.0, r_hit_max=896.0, n_r=100.0):
    n = peak
    r_hit = r_hit_min + (r_hit_max - r_hit_min) * (np.log(n / n_r) / np.log(10000.0 / 100.0))
    m_0 = n / n_r
    m_1 = 0.5 * (m_0 + np.sqrt(m_0 * (m_0 + 4.0 * t_1)))
    u = ((r_hit / m_1) / ((r_hit / m_1) + 1.0)) ** g
    m = m_1 / u
    w_i = np.log(n / 100.0) / np.log(2.0)
    c_t = c_d / n_r * (1.0 + w_i * w_g)
    g_ip = 0.5 * (c_t + np.sqrt(c_t * (c_t + 4.0 * t_1)))
    g_ipp2 = -(m_1 * (g_ip / m) ** (1.0 / g)) / ((g_ip / m) ** (1.0 / g) - 1.0)
    w_2 = c / g_ipp2
    s_2 = w_2 * m_1
    u_2 = ((r_hit / m_1) / ((r_hit / m_1) + w_2)) ** g
    m_2 = m_1 / u_2
    limit = float(m_2 * m_2 / (m_2 + t_1))   # value the curve approaches for very bright input (slightly above 1)
    return {'m_2': float(m_2), 's_2': float(s_2), 'g': float(g), 't_1': float(t_1), 'n': float(n), 'n_r': float(n_r), 'limit': limit}


TONESCALE_SDR = tonescale_params()


def tonescale(x, p=TONESCALE_SDR):
    """Scene-linear (0.18 = mid grey) -> display-linear. Mid grey lands on 10 % of peak; the curve is normalised so that
    it approaches exactly 1.0 (no hard clip at the top)."""
    x = np.maximum(np.asarray(x, dtype=np.float64), 0.0)
    f = p['m_2'] * (x / (x + p['s_2'])) ** p['g']
    h = np.maximum(0.0, f * f / (f + p['t_1']))
    return h * p['n_r'] / p['n'] / p['limit']


def bt1886_encode(display_linear, gamma=2.4):
    return np.clip(display_linear, 0.0, 1.0) ** (1.0 / gamma)


def bt1886_decode(code, gamma=2.4):
    return np.clip(code, 0.0, 1.0) ** gamma


# ---------------------------------------------------------------------------------------------------------------------
# the grade


DEFAULT_GRADE = {
    'gamma': 'S-Log3',
    'gamut': 'S-Gamut3',
    'black': [0.0, 0.0, 0.0],        # scene-linear camera RGB subtracted before anything else (veiling flare / black point)
    'exposure': 0.0,                 # stops
    'neutral': [0.0, 0.0],           # log2(R/G), log2(B/G) of what should be neutral, in the working space
    'contrast': 1.0,                 # power about mid grey in scene-linear light (1 = none)
    'shadows': 0.0,                  # stops of lift applied progressively below mid grey (full effect 3.5 stops under)
    'saturation': 1.0,               # scene-linear saturation about luminance (1 = none)
    'hl_gain': 0.0,                  # display-light gain reached at 'hl_end': maps the sensor's clip level to display white
    'hl_end': 1.0,                   # display-linear level of the sensor clip point after exposure (see highlight_stretch)
}


def camera_to_working(code, gamut='S-Gamut3', black=(0.0, 0.0, 0.0)):
    """Camera code values (..., 3) in 0..1 -> scene-linear working-space RGB."""
    lin = slog3_to_linear(code) - np.asarray(black, dtype=np.float64)
    return lin @ conversion_matrix(gamut, WORKING).T


def apply_scene_grade(work, grade):
    """White balance, exposure, contrast and saturation on scene-linear working-space RGB."""
    g = dict(DEFAULT_GRADE, **grade)
    m = white_balance_matrix(neutral_from_logchroma(*g['neutral'])) * (2.0 ** g['exposure'])
    out = work @ m.T
    if g['shadows'] != 0.0:
        st = np.log2(np.maximum(out @ LUMA_WORK, 1e-6) / 0.18)
        w = np.clip((-0.5 - st) / 3.0, 0.0, 1.0)
        w = w * w * (3.0 - 2.0 * w)
        out = out * (2.0 ** (g['shadows'] * w))[..., None]
    if g['contrast'] != 1.0:
        lum = np.maximum(out @ LUMA_WORK, 1e-6)[..., None]
        out = out * ((lum / 0.18) ** (g['contrast'] - 1.0))
    if g['saturation'] != 1.0:
        lum = (out @ LUMA_WORK)[..., None]
        out = lum + (out - lum) * g['saturation']
    return out


HL_START = 0.35   # display-linear level (about 65 % signal) above which the highlight stretch starts


def highlight_stretch(display_linear, gain, end):
    """Footage exposed to the right is pulled down by the exposure offset, which leaves the sensor's clip level (sun, sky,
    speculars) well below display white: a flat grey ceiling. This raises the top of the range so that `end` (the display
    level of the clip point) reaches `end * (1 + gain)`, leaving everything below HL_START untouched. Monotonic."""
    if gain <= 0.0 or end <= HL_START:
        return display_linear
    t = np.clip((display_linear - HL_START) / (end - HL_START), 0.0, 1.0)
    return display_linear * (1.0 + gain * t * t * (3.0 - 2.0 * t))


def display_render(work, hl_gain=0.0, hl_end=1.0):
    """Scene-linear working-space RGB -> Rec.709 code values (BT.1886, 0..1)."""
    rgb = gamut_compress(work)
    rgb = highlight_stretch(tonescale(rgb), hl_gain, hl_end)
    rgb = rgb @ M_WORK_TO_709.T
    rgb = gamut_compress(rgb, REC709_THRESHOLD, REC709_LIMIT)
    return bt1886_encode(rgb)


def grade_transform(code, grade):
    g = dict(DEFAULT_GRADE, **grade)
    if g['gamma'] != 'S-Log3':
        raise NotImplementedError('only S-Log3 input is implemented so far (got %s)' % g['gamma'])
    return display_render(apply_scene_grade(camera_to_working(code, g['gamut'], g['black']), g), g['hl_gain'], g['hl_end'])


def bake_lut(grade, size=33):
    """N x N x N table of display code values for a camera-code-value grid (red index varies fastest)."""
    grid = np.linspace(0.0, 1.0, size)
    b, g, r = np.meshgrid(grid, grid, grid, indexing='ij')
    return grade_transform(np.stack([r.ravel(), g.ravel(), b.ravel()], 1), grade)


def write_cube(path, table, size, title='grade'):
    with open(path, 'w') as f:
        f.write('TITLE "%s"\nLUT_3D_SIZE %d\nDOMAIN_MIN 0 0 0\nDOMAIN_MAX 1 1 1\n' % (title.replace('"', "'"), size))
        np.savetxt(f, table, fmt='%.6f')


def apply_lut(code, table, size):
    """Trilinear lookup of `code` (..., 3) in a baked table; used for tests (rendering uses ffmpeg's tetrahedral lut3d)."""
    t = table.reshape(size, size, size, 3)  # indexed [b, g, r]
    p = np.clip(np.asarray(code, dtype=np.float64), 0.0, 1.0) * (size - 1)
    i0 = np.minimum(np.floor(p).astype(int), size - 2)
    f = p - i0
    r0, g0, b0 = i0[..., 0], i0[..., 1], i0[..., 2]
    fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]
    c = lambda db, dg, dr: t[b0 + db, g0 + dg, r0 + dr]
    c00 = c(0, 0, 0) * (1 - fr) + c(0, 0, 1) * fr
    c01 = c(0, 1, 0) * (1 - fr) + c(0, 1, 1) * fr
    c10 = c(1, 0, 0) * (1 - fr) + c(1, 0, 1) * fr
    c11 = c(1, 1, 0) * (1 - fr) + c(1, 1, 1) * fr
    return (c00 * (1 - fg) + c01 * fg) * (1 - fb) + (c10 * (1 - fg) + c11 * fg) * fb


def rec709_code_to_lab(code):
    """Rec.709 / BT.1886 code values -> CIELAB (D65 white), for perceptual error figures."""
    xyz = bt1886_decode(code) @ rgb_to_xyz_matrix(PRIMARIES['Rec.709']).T
    white = rgb_to_xyz_matrix(PRIMARIES['Rec.709']) @ np.ones(3)
    t = xyz / white
    f = np.where(t > (6 / 29) ** 3, np.cbrt(t), t / (3 * (6 / 29) ** 2) + 4 / 29)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def self_test():
    """Numerical checks against published reference values. Returns a list of (name, ok, detail)."""
    out = []
    # Sony: 18 % grey is code value 420/1023, 90 % white 598/1023, black (0 %) 95/1023
    for cv, ref in ((420, 0.18), (598, 0.90), (95, 0.0)):
        v = float(slog3_to_linear(cv / 1023.0))
        out.append(('slog3 CV%d -> %.2f' % (cv, ref), abs(v - ref) < 2e-3, '%.5f' % v))
    x = np.linspace(0.0, 1.0, 1001)
    rt = np.max(np.abs(linear_to_slog3(slog3_to_linear(x)) - x))
    out.append(('slog3 round trip', rt < 1e-9, '%.2e' % rt))
    # S-Gamut3 -> Rec.709 matrix as published by Sony (rounded to 4 decimals)
    m = conversion_matrix('S-Gamut3', 'Rec.709')
    ref = np.array([[1.8779, -0.7942, -0.0837], [-0.1768, 1.3510, -0.1742], [-0.0262, -0.1484, 1.1746]])
    out.append(('S-Gamut3 -> Rec.709 matrix', float(np.max(np.abs(m - ref))) < 6e-4, '%.1e' % float(np.max(np.abs(m - ref)))))
    out.append(('matrix rows sum to 1 (white preserved)', float(np.max(np.abs(m.sum(1) - 1))) < 1e-9, ''))
    # tone scale: mid grey -> 10 nits of 100, monotonic, peak reached near 128x
    out.append(('tonescale(0.18) = 0.100', abs(float(tonescale(0.18)) - 0.10013 / TONESCALE_SDR['limit']) < 5e-4, '%.5f' % float(tonescale(0.18))))
    t = tonescale(np.geomspace(1e-4, 200, 2000))
    out.append(('tonescale monotonic and never above 1', bool(np.all(np.diff(t) >= 0)) and float(tonescale(1e9)) <= 1.0 + 1e-9, '%.4f' % float(t.max())))
    hs = highlight_stretch(np.linspace(0, 0.7, 500), 0.33, 0.7)
    out.append(('highlight stretch monotonic, identity below its start, reaches the target', bool(np.all(np.diff(hs) > 0)) and abs(float(hs[100]) - 0.7 * 100 / 499) < 1e-12 and abs(float(hs[-1]) - 0.7 * 1.33) < 1e-9, '%.4f' % float(hs[-1])))
    # neutral axis stays neutral through the whole chain, for several exposures
    grey = np.linspace(0.05, 0.95, 19)[:, None].repeat(3, 1)
    for e in (-2.0, 0.0, 1.0):
        o = grade_transform(grey, {'exposure': e})
        out.append(('neutral axis stays neutral (exposure %+.0f)' % e, float(np.max(np.abs(o - o[:, :1]))) < 1e-6, '%.1e' % float(np.max(np.abs(o - o[:, :1])))))
    # white balance maps the stated neutral onto grey without changing its luminance
    n = neutral_from_logchroma(0.2, -0.15)
    o = white_balance_matrix(n) @ n
    out.append(('white balance neutralises', float(np.max(np.abs(o / o[1] - 1))) < 1e-9 and abs(float(LUMA_WORK @ o) - float(LUMA_WORK @ n)) < 1e-9, ''))
    # gamut compression: identity inside the threshold, result inside the gamut for colours at the limit
    inside = np.array([[0.5, 0.4, 0.3], [0.2, 0.2, 0.2]])
    out.append(('gamut compression leaves in-gamut colours alone', float(np.max(np.abs(gamut_compress(inside) - inside))) < 1e-12, ''))
    edge = np.array([[1.0, 1.0 - 1.147, 1.0], [1.0, 1.0, 1.0 - 1.312]])
    out.append(('gamut compression maps the limit onto the boundary', float(np.min(gamut_compress(edge))) > -1e-9, '%.2e' % float(np.min(gamut_compress(edge)))))
    # baked LUT reproduces the transform, measured perceptually (code-value differences in the deepest shadows look large
    # because of the display gamma but are invisible). Realistic colours: channels within about +-1.5 stops of each other;
    # the figure for colours far outside any real gamut is reported for information.
    rng = np.random.default_rng(1)
    base = rng.uniform(0.12, 0.85, (6000, 1))
    code = np.clip(base + rng.uniform(-0.12, 0.12, (6000, 3)), 0.0, 1.0)
    wild = rng.uniform(0.09, 0.9, (6000, 3))
    grade = {'exposure': -1.3, 'neutral': [0.05, -0.04]}
    # 33^3 is used for previews, 65^3 for final renders; the largest errors sit in the toe just above black
    for size, tol in ((33, 2.0), (65, 1.2)):
        table = bake_lut(grade, size)
        de = np.linalg.norm(rec709_code_to_lab(apply_lut(code, table, size)) - rec709_code_to_lab(grade_transform(code, grade)), axis=-1)
        wde = np.linalg.norm(rec709_code_to_lab(apply_lut(wild, table, size)) - rec709_code_to_lab(grade_transform(wild, grade)), axis=-1)
        out.append(('LUT %d^3 max delta-E (CIELAB) < %.1f on realistic colours' % (size, tol), float(de.max()) < tol,
                    'max %.3f mean %.4f (extreme colours: max %.3f mean %.4f)' % (float(de.max()), float(de.mean()), float(wde.max()), float(wde.mean()))))
    return out


if __name__ == '__main__':
    results = self_test()
    for name, ok, detail in results:
        print('%s  %s  %s' % ('PASS' if ok else 'FAIL', name, detail))
    print('S-Gamut3 -> Rec.2020:\n', np.round(conversion_matrix('S-Gamut3', 'Rec.2020'), 4))
    print('Rec.2020 -> Rec.709:\n', np.round(M_WORK_TO_709, 4))
    print('tonescale params:', {k: round(v, 5) for k, v in TONESCALE_SDR.items()})
    raise SystemExit(0 if all(ok for _, ok, _ in results) else 1)
