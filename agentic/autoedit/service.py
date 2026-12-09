# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Grade service: a persistent child process of the editor that wraps the colour pipeline for real-time previews.

Transport (why): the editor starts exactly one of these per session and is its only client, so a pipe pair is the
simplest thing that works: no socket path to choose, clean up or secure, and the service exits by itself when the
editor dies (stdin reaches end of file). The client may pipeline requests.

Protocol, version 1. Every message is one line of UTF-8 JSON terminated by "\\n".
  request  (stdin):  {"id": <int>, "method": "<name>", "params": {...}}
  response (stdout): {"id": <int>, "ok": true, "result": {...}, "bytes": <n>}   then exactly <n> raw bytes if n > 0
                     {"id": <int>, "ok": false, "error": "<text>"}
  At start the service writes one unsolicited line {"event": "ready", "id": 0, "ok": true, "result": {"ready": true,
  ...capabilities}}; it is the only message with an "event" key. A line that is not a JSON object is answered with
  {"id": null, "ok": false, "error": ...}; clients ignore replies whose id is null.
  Replies may come out of request order: bakes run on their own worker so that slow methods never delay a LUT. Match
  replies by id. Logging goes to stderr only.

Methods
  hello()                                    -> version, which optional modules were found, bake formats
  bake(grade, size=33, format="rgba16f", exact=False)
                                             -> {"size", "width", "height", "format", "exact", "ms"} + the LUT as a block:
        width = size*size, height = size, texel (x = r + b*size, y = g) holds the display code values for camera code
        (r, g, b) / (size - 1), as RGBA (alpha 1), little-endian half floats ("rgba16f") or floats ("rgba32f").
        exact=False (the preview default) takes a look in the grade from a cached table (max 4 10-bit codes from the
        exact bake, see LookTables); exact=True is bit-identical to colorsci.bake_lut. write_cube is always exact.
  frame(clip, index=None, time=None)         -> {"path"} of a cached log frame (one frame per second, 1-based files);
                                                clip is a bare name (no path separators)
  measure(path, rect=[x, y, w, h], grade=None)
        rect is normalised (0..1) on the log frame. Returns the patch's log code values, the "neutral" a grade needs
        so that this patch renders neutral (white-balance pick), and, if a grade is given, the patch and whole-frame
        display levels (percentiles, clipping) and a skin-tone readout (hue angle versus the skin line).
  options(base=None, clips=None)             -> {"options": [{"id", "name", "grade"}, ...]}: the neutral technical grade
        first, then looks (from the looks module if it exists, else a few restrained parametric variations)
  write_cube(grade, path, size=33)           -> {"path"}: a .cube file for the editor's LUT effect, written atomically
        (temporary file + rename). path must be absolute and inside an allowed root (see set_roots); default deny.
  set_roots(roots=[abs paths])               -> the directories write_cube may write to and measure may read from (the
        frame cache is always readable). Also KDL_GRADE_ROOTS (os.pathsep-separated) at start.
  shutdown()                                 -> exits after answering; queued bakes are answered "cancelled", the
        bake in progress and queued non-bake requests are completed first

Grades are colorsci grade dicts (v1 or v2, see colorsci.py); they are passed through unchanged.
"""
import json
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import colorsci as cs  # noqa: E402


def _optional(name):
    try:
        return __import__(name)
    except Exception as e:  # missing or broken: the service works without it
        print('service: optional module %s not available (%s)' % (name, e.__class__.__name__), file=sys.stderr)
        return None


OPTIONAL = {n: _optional(n) for n in ('scopes', 'skin', 'looks', 'colorist', 'shotmatch')}

PROTOCOL_VERSION = 1

# ---------------------------------------------------------------------------------------------------------------------
# baking
#
# The engine (colorsci v2) is staged: layer A (camera decode, flare, clip desaturation) depends only on the camera
# settings and the white-balance neutral, layers B-F on everything else. A slider drag (exposure, temp, tint, contrast,
# saturation, balance, look strength ...) therefore re-runs B-F on a cached layer-A grid, split over a few threads
# (numpy releases the GIL in its kernels). The library's own stage functions are used, so the preview LUT is exactly
# the render LUT (float64), whatever the engine grows next.

BAKE_THREADS = int(os.environ.get('KDL_GRADE_THREADS', '4'))
import threading  # noqa: E402
from concurrent.futures import ThreadPoolExecutor  # noqa: E402

# created once at import (both workers use it); the grid cache is shared by both workers, so it has a lock
_pool_obj = ThreadPoolExecutor(BAKE_THREADS)
_grid_cache = {}
_grid_lock = threading.Lock()


def _pool():
    return _pool_obj


def _staged():
    return all(hasattr(cs, n) for n in ('prepare_grade', 'camera_to_working', 'apply_scene_grade', 'display_render', 'display_finish'))


def _grid_code(size):
    grid = np.linspace(0.0, 1.0, size)
    b, g, r = np.meshgrid(grid, grid, grid, indexing='ij')
    return np.stack([r.ravel(), g.ravel(), b.ravel()], 1)


def _layer_a(size, g):
    key = (size, g['gamut'], tuple(map(float, g['black'])), float(g['flare']), float(g['clip_code']), float(g['clip_soft']),
           float(g['clip_desat']), tuple(map(float, g['neutral'])))
    with _grid_lock:
        w = _grid_cache.get(key)
    if w is None:
        code = _grid_code(size)
        parts = np.array_split(code, BAKE_THREADS)
        w = np.concatenate(list(_pool().map(
            lambda c: cs.camera_to_working(c, g['gamut'], g['black'], g['flare'], g, prepared=True), parts)))
        with _grid_lock:
            if len(_grid_cache) > 16:
                _grid_cache.clear()
            _grid_cache[key] = w
    return w


def _fast_finish_ok():
    return all(hasattr(cs, n) for n in ('apply_secondaries', 'gamut_compress', 'soft_peak', 'bt1886_encode',
                                        'REC709_THRESHOLD', 'REC709_LIMIT')) and OPTIONAL.get('looks') is not None and \
        all(hasattr(OPTIONAL['looks'], n) for n in ('apply_look', 'resolve_look', 'linear709_to_oklab', 'oklab_to_linear709'))


def _layers_bf(w, g, exact=True):
    disp = cs.display_render(cs.apply_scene_grade(w, g, prepared=True), g, prepared=True)
    if exact or g.get('look') is None or not _fast_finish_ok():
        return cs.display_finish(disp, g, prepared=True)
    # colorsci.display_finish with the look (layer E) taken from a cached table, see LookTable
    rgb = disp
    if g['secondaries']:
        rgb = cs.apply_secondaries(rgb, g['secondaries'])
    rgb = LOOK_TABLES.apply(rgb, g['look'])
    rgb = cs.gamut_compress(rgb, cs.REC709_THRESHOLD, cs.REC709_LIMIT)
    rgb = cs.soft_peak(rgb, g['peak_knee'])
    return cs.bt1886_encode(rgb, g['display_gamma'])


class LookTables:
    """Fast path for the look (layer E) while previewing: looks.apply_look costs about 3 us per point (about 100 ms
    for a 33-point grid on a loaded machine), more than the rest of the engine together. A look acts on each colour
    independently, in OkLab, and its strength s only blends: lab = before + s * (look(before) - before). So the delta
    look(lab) - lab at full strength is tabulated once per look on a 65-point OkLab grid (about 0.3 s, cached, warmed
    in the background at start) and interpolated trilinearly; colours outside the grid fall back to the exact call.
    Error against the exact bake, final display code values, filmic-soft: max 4 10-bit codes, p99 1.0, mean 0.17,
    which is below the interpolation error of a 33-point LUT itself (tetrahedral: max 5.8). Bakes for write_cube and
    bake(exact=true) use the exact library call."""
    N = 65
    LO = np.array([-0.05, -0.45, -0.45])
    HI = np.array([1.10, 0.45, 0.45])

    def __init__(self):
        import threading
        self._lock = threading.Lock()
        self._tables = {}

    def _key(self, look):
        full, _ = OPTIONAL['looks'].resolve_look(look)
        return json.dumps(full, sort_keys=True, default=str), full

    def table(self, look):
        key, full = self._key(look)
        with self._lock:   # one build per look even if two threads ask at once
            t = self._tables.get(key)
            if t is None:
                lk = OPTIONAL['looks']
                grid = np.linspace(0.0, 1.0, self.N)
                b, g, r = np.meshgrid(grid, grid, grid, indexing='ij')
                lab = np.stack([r.ravel(), g.ravel(), b.ravel()], 1) * (self.HI - self.LO) + self.LO
                t = lk.linear709_to_oklab(lk.apply_look(lk.oklab_to_linear709(lab), full, 1.0)) - lab
                if len(self._tables) > 32:
                    self._tables.clear()
                self._tables[key] = t
        return t

    def apply(self, rgb, look):
        lk = OPTIONAL['looks']
        _, s = lk.resolve_look(look)
        if s == 0.0:
            return np.asarray(rgb, dtype=np.float64).copy()
        t = self.table(look)
        n = self.N
        before = lk.linear709_to_oklab(rgb)
        u = (before - self.LO) / (self.HI - self.LO)
        inr = np.all((u >= 0.0) & (u <= 1.0), 1)
        p = u[inr] * (n - 1)
        i0 = np.minimum(p.astype(np.intp), n - 2)
        f = p - i0
        base = i0[:, 0] + n * (i0[:, 1] + n * i0[:, 2])
        fr, fg, fb = f[:, 0:1], f[:, 1:2], f[:, 2:3]

        def along_r(o):
            c = t[base + o]
            return c + fr * (t[base + o + 1] - c)
        c00, c01, c10, c11 = along_r(0), along_r(n), along_r(n * n), along_r(n * n + n)
        c0, c1 = c00 + fg * (c01 - c00), c10 + fg * (c11 - c10)
        delta = c0 + fb * (c1 - c0)   # trilinear
        out = np.empty_like(before)
        out[inr] = before[inr] + s * delta
        if not inr.all():
            out[~inr] = lk.linear709_to_oklab(lk.apply_look(rgb[~inr], look))
        return lk.oklab_to_linear709(out)

    def warm(self):
        lk = OPTIONAL.get('looks')
        if lk is None or not hasattr(lk, 'list_looks') or not _fast_finish_ok():
            return
        for name in lk.list_looks():
            try:
                self.table({'name': name, 'strength': 1.0})
            except Exception as e:
                print('service: look table %s: %r' % (name, e), file=sys.stderr)


LOOK_TABLES = LookTables()


def bake_table(grade, size=33, exact=True):
    """(size**3, 3) float64 table in colorsci order (red fastest), identical to colorsci.bake_lut(grade, size).
    exact=False takes the look from a cached table (see LookTables); without a look both are identical."""
    if not _staged() or (grade or {}).get('gamma') == 'Rec.709' or (hasattr(cs, 'recipe_look') and cs.recipe_look((grade or {}).get('look')) is not None):
        # a display-referred trim, or [recipe] a photo-recipe look (it develops scene light): colorsci's own path
        return np.asarray(cs.bake_lut(dict(grade or {}), size), dtype=np.float64).reshape(-1, 3)
    g = cs.prepare_grade(dict(grade or {}))
    w = _layer_a(size, g)
    if len(w) < 20000 or BAKE_THREADS < 2:
        return _layers_bf(w, g, exact)
    return np.concatenate(list(_pool().map(lambda part: _layers_bf(part, g, exact), np.array_split(w, BAKE_THREADS))))


def table_to_texture(table, size, fmt='rgba16f'):
    """(size**3, 3) table -> bytes of a (size) x (size*size) RGBA image, row = green, column = red + blue*size."""
    t = table.reshape(size, size, size, 3).transpose(1, 0, 2, 3)  # [b, g, r] -> [g, b, r]
    img = np.ones((size, size * size, 4), dtype=np.float16 if fmt == 'rgba16f' else np.float32)
    img[..., :3] = t.reshape(size, size * size, 3)
    return img.tobytes()


# ---------------------------------------------------------------------------------------------------------------------
# frames and measurements

CACHE_DIR = os.environ.get('KDL_GRADE_CACHE', '')


def frame_path(clip, index=None, time_s=None, cache=None):
    clip = str(clip)
    if not clip or clip in ('.', '..') or '/' in clip or '\\' in clip or '\0' in clip:
        raise ValueError('invalid clip name %r' % clip)
    d = os.path.join(cache or CACHE_DIR, 'frames_log', clip)
    files = sorted(f for f in os.listdir(d) if f.endswith('.jpg'))
    if not files:
        raise FileNotFoundError('no frames for %s' % clip)
    if index is not None:
        i = int(index)
    else:
        # the cached frame that shows the moment nearest time_s (logframes.py), not int(time_s) + 1 (one step early)
        import logframes
        i = logframes.pick(_cache_record(clip, cache), len(files), float(time_s or 0.0))[0] + 1
    i = min(max(i, 1), len(files))
    return os.path.join(d, files[i - 1])


def _cache_record(clip, cache=None):
    """The analysis cache's record of CLIP (clips.json), {} when there is none."""
    try:
        with open(os.path.join(cache or CACHE_DIR, 'clips.json')) as f:
            return next((r for r in json.load(f) if r.get('clip') == clip), {})
    except (OSError, ValueError):
        return {}


def _frame_time(path):
    """The source time of a cached frame file frames_log/<clip>/NNNNN.jpg as the steady white balance's track was
    measured: the exact time the library gives it, else (a cache made before the times were exact) (N - 1) x step, the
    reading wbsteady.py measured that track with."""
    try:
        n = int(os.path.splitext(os.path.basename(path))[0])
    except ValueError:
        return 0.0
    rec = _cache_record(os.path.basename(os.path.dirname(path)), os.path.dirname(os.path.dirname(os.path.dirname(path))))
    t = rec.get('frame_times') if rec.get('frame_times_basis') == 'frame' else None
    if t and len(t) >= n:
        return float(t[n - 1])
    return (n - 1) * float(rec.get('frame_step_s') or 1.0)


def _load_code(path):
    from PIL import Image
    with Image.open(path) as im:
        return np.asarray(im.convert('RGB'), dtype=np.float32) / 255.0


def _steady(code, grade, path, time_s=None):
    """The grade's steady white balance (wbsteady.py: a per-clip track of two gains, applied to the log code before
    the grade, exactly as the application's colorlevels effect and render.py do) at the frame's source time."""
    tr = (grade or {}).get('wb_track')
    hold = (grade or {}).get('exposure_hold')
    if not tr and not hold:
        return code
    import wbsteady
    if time_s is None:
        time_s = _frame_time(path)
    if tr:
        code = wbsteady.apply_code(code, tr, float(time_s))
    if hold:
        # the exposure hold (exposurehold.py), as the application's "hold" colorlevels effect: one code offset on R, G, B
        import exposurehold
        e = exposurehold.e_at(hold, float(time_s))
        if e:
            code = np.clip(np.asarray(code, np.float64) + wbsteady.STOP_CODE * e, 0.0, 1.0)
    return code


def _patch(code, rect):
    h, w = code.shape[:2]
    x, y, rw, rh = (rect or [0.0, 0.0, 1.0, 1.0])
    x0, y0 = int(np.clip(x, 0, 1) * w), int(np.clip(y, 0, 1) * h)
    x1, y1 = max(x0 + 1, int(np.clip(x + rw, 0, 1) * w)), max(y0 + 1, int(np.clip(y + rh, 0, 1) * h))
    return code[y0:y1, x0:x1].reshape(-1, 3)


def _levels(disp):
    y = disp @ cs.LUMA_709
    p = np.percentile(y, [1, 5, 50, 95, 99])
    return {'p1': float(p[0]), 'p5': float(p[1]), 'p50': float(p[2]), 'p95': float(p[3]), 'p99': float(p[4]),
            'clip_low': float(np.mean(disp.min(1) <= 1.0 / 1023)), 'clip_high': float(np.mean(disp.max(1) >= 1022.0 / 1023))}


def _skin_readout(disp):
    """Hue of the patch on a Rec.709 vectorscope (angle of (Cb, Cr), degrees), compared with the conventional skin-tone
    line at about 123 degrees (between red and yellow)."""
    r, g, b = disp.mean(0)
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    cb, cr = (b - y) / 1.8556, (r - y) / 1.5748
    hue = float(np.degrees(np.arctan2(cr, cb)) % 360.0)
    return {'hue_deg': hue, 'skin_line_deg': 123.0, 'offset_deg': hue - 123.0, 'chroma': float(np.hypot(cb, cr))}


def _out_chroma(patch, g):
    """log2(R/G), log2(B/G) of the patch's mean output in linear display light."""
    out = np.asarray(cs.grade_transform(patch, g), dtype=np.float64).mean(0)
    lin = np.maximum(out, 1e-4) ** 2.4
    return np.array([np.log2(lin[0] / lin[1]), np.log2(lin[2] / lin[1])])


def _neutral_through(patch, grade, n0, iters=8):
    """The grade's 'neutral' (temp / tint trims at 0, as a pick sets them) that makes `patch` render neutral after the
    whole grade, look included. Returns (neutral, remaining cast: hypot of the log2 ratios)."""
    if len(patch) > 4096:
        patch = patch[np.linspace(0, len(patch) - 1, 4096).astype(int)]
    g = dict(grade)
    g['temp'], g['tint'] = 0.0, 0.0
    n = np.clip(np.asarray(n0, dtype=np.float64), -3.0, 3.0)
    h = 0.01
    for _ in range(iters):
        g['neutral'] = [float(n[0]), float(n[1])]
        e = _out_chroma(patch, g)
        if np.max(np.abs(e)) < 0.003:
            break
        J = np.zeros((2, 2))
        for j in range(2):
            d = n.copy()
            d[j] += h
            g['neutral'] = [float(d[0]), float(d[1])]
            J[:, j] = (_out_chroma(patch, g) - e) / h
        try:
            step = np.linalg.solve(J, e)
        except np.linalg.LinAlgError:
            break
        n = np.clip(n - np.clip(step, -0.5, 0.5), -3.0, 3.0)
    g['neutral'] = [float(n[0]), float(n[1])]
    return [float(n[0]), float(n[1])], float(np.hypot(*_out_chroma(patch, g)))


def _lut_codes(patch, g, size=33):
    """The patch's mean display code (0..255) as the viewer shows it: through the grade's baked table, tetrahedral."""
    table = cs.bake_lut(g, size)
    f = getattr(cs, 'apply_lut_tetrahedral', None) or cs.apply_lut
    return np.asarray(f(patch, table, size), dtype=np.float64).mean(0) * 255.0


def _lut_spread(patch, g):
    c = _lut_codes(_thin(patch), g)
    return float(c.max() - c.min())


def _thin(patch, n=2048):
    return patch[np.linspace(0, len(patch) - 1, n).astype(int)] if len(patch) > n else patch


def _neutral_through_lut(patch, grade, n0, iters=3):
    """Refine a neutral on the baked table's output (display code R-G, B-G of the patch mean). Returns (neutral, spread)."""
    patch = _thin(patch)
    g = dict(grade)
    g['temp'], g['tint'] = 0.0, 0.0
    n = np.asarray(n0, dtype=np.float64)
    h = 0.02

    def err(v):
        g['neutral'] = [float(v[0]), float(v[1])]
        c = _lut_codes(patch, g)
        return np.array([c[0] - c[1], c[2] - c[1]]), c

    e, c = err(n)
    best = (n.copy(), float(c.max() - c.min()))
    for _ in range(iters):
        if best[1] < 0.3:
            break
        J = np.zeros((2, 2))
        for j in range(2):
            d = n.copy()
            d[j] += h
            J[:, j] = (err(d)[0] - e) / h
        try:
            step = np.linalg.solve(J, e)
        except np.linalg.LinAlgError:
            break
        n = np.clip(n - np.clip(step, -0.5, 0.5), -3.0, 3.0)
        e, c = err(n)
        if float(c.max() - c.min()) < best[1]:
            best = (n.copy(), float(c.max() - c.min()))
    return [float(best[0][0]), float(best[0][1])], best[1]


def measure(path, rect=None, grade=None, skin_hue=None, time_s=None):
    """White-balance pick and readouts for a rectangle of a log frame.
    neutral: the grade's 'neutral' that makes this patch render neutral (the technical white balance; the creative
    trims 'temp' / 'tint' still apply on top, so set them to 0 for a strictly neutral patch)."""
    code = _steady(_load_code(path).astype(np.float64), grade, path, time_s)
    patch = _patch(code, rect)
    med = np.median(patch, 0)
    g = cs.prepare_grade(dict(grade or {})) if hasattr(cs, 'prepare_grade') else dict(cs.DEFAULT_GRADE, **(grade or {}))
    if hasattr(cs, 'prepare_grade'):
        work = cs.camera_to_working(med[None, :], g['gamut'], g['black'], g['flare'])[0]
    else:
        work = cs.camera_to_working(med[None, :], g['gamut'], g['black'])[0]
    work = np.maximum(work, 1e-6)
    res = {'patch_code': [float(v) for v in med],
           'neutral': [float(np.log2(work[0] / work[1])), float(np.log2(work[2] / work[1]))],
           'patch_stops': float(np.log2(max(float(cs.LUMA_WORK @ work), 1e-6) / 0.18)),
           'clipped': bool(med.max() >= 0.86)}
    if grade is not None:
        # The artist picks what should be neutral IN THE PICTURE THEY SEE: the look (and the balance trims) act after the
        # white balance, so the technical neutral above can leave the area tinted, or more tinted than before (color-10).
        # Solve the white balance through the whole grade instead (Newton on the patch's output chroma, numeric Jacobian).
        res['neutral_technical'] = res['neutral']
        try:
            n, cast = _neutral_through(patch, grade, res['neutral'])
            # the viewer shows the grade through its baked 33-point table, not the model: finish on that table so the
            # picked area is neutral in the picture the artist sees (color-10, about 3/255 apart near highlights)
            n, spread = _neutral_through_lut(patch, grade, n)
            res['neutral'] = n
            res['cast_after'] = cast
            res['spread_after'] = spread
            res['spread_before'] = _lut_spread(patch, grade)
            if res['spread_after'] >= res['spread_before'] - 0.25:
                # the pick would not make the area more neutral than it is now: nothing to apply
                res['no_better'] = True
        except Exception as e:      # the technical neutral stays
            res['neutral_through_error'] = '%s: %s' % (e.__class__.__name__, e)
        disp_patch = cs.grade_transform(patch, grade)
        res['frame_levels'] = _levels(cs.grade_transform(code[::4, ::4].reshape(-1, 3), grade))
        res['patch_levels'] = _levels(disp_patch)
        res['skin'] = _skin_readout(disp_patch)
        sk = OPTIONAL.get('skin')
        if sk is not None and skin_hue is not None and hasattr(sk, 'suggest_neutral'):
            try:
                n, hue = sk.suggest_neutral(patch, grade, float(skin_hue))
                res['skin_neutral'] = {'neutral': [float(v) for v in n], 'hue_deg': float(hue)}
            except Exception as e:
                res['skin_neutral_error'] = '%s: %s' % (e.__class__.__name__, e)
    return res


# ---------------------------------------------------------------------------------------------------------------------
# faces for the skin readout
#
# Where the faces are does not depend on the grade, so it is found once per frame file, on a background thread (Apple
# Vision through the helper vision/build/vision_scan, which skin.py builds from its Swift source when needed; about 0.1 s
# per frame, seconds for the first build), and kept in memory. The scopes request never waits for it: until it is known
# the readout says so ('pending'), and the card asks again. Only boxes and landmarks are kept: nothing identifies anyone.

_faces = {}                      # (path, mtime) -> list of faces ([] = none) | None while detecting | 'failed'
_faces_lock = threading.Lock()
_vision_failed = [None]          # the reason the helper is unusable, once known


def _vision_binary():
    sk = OPTIONAL.get('skin')
    if sk is not None and hasattr(sk, 'ensure_vision_binary'):
        return sk.ensure_vision_binary()
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'vision', 'build', 'vision_scan')
    if not os.path.exists(path):
        raise RuntimeError('the Vision helper is not built and skin.py is not available to build it')
    return path


def _detect(path, key, grade):
    import subprocess
    import tempfile
    faces = []
    try:
        binp = _vision_binary()
        with tempfile.TemporaryDirectory(prefix='kdl-faces-') as tmp:
            # detection works best on a rendered picture (contrast helps the detector); boxes are in the frame's
            # stored geometry, the same as the measurement
            code = _load_code(path).astype(np.float64)
            h, w = code.shape[:2]
            disp = np.clip(cs.grade_transform(code.reshape(-1, 3), grade or {}).reshape(h, w, 3), 0.0, 1.0)
            from PIL import Image
            img = os.path.join(tmp, '00001.jpg')
            Image.fromarray((disp * 255.0 + 0.5).astype(np.uint8)).save(img, quality=92)
            lst = os.path.join(tmp, 'list.txt')
            with open(lst, 'w') as f:
                f.write(img + '\n')
            raw = os.path.join(tmp, 'raw.jsonl')
            subprocess.run([binp, '--list', lst, '--out', raw, '--requests', 'face,lmpoints', '--jobs', '1'],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=120)
            sk = OPTIONAL.get('skin')
            with open(raw) as f:
                for line in f:
                    rec = json.loads(line)
                    faces.extend(sk.faces_of(rec) if sk is not None and hasattr(sk, 'faces_of') else rec.get('faces', []))
    except Exception as e:  # no helper, no Swift compiler, a crash: the readout falls back to the pixel heuristic
        _vision_failed[0] = '%s: %s' % (e.__class__.__name__, str(e)[:200])
        print('service: face detection unavailable (%s)' % _vision_failed[0], file=sys.stderr)
        faces = 'failed'
    with _faces_lock:
        _faces[key] = faces


def faces_for(path, grade):
    """The faces of a frame file: a list, None while they are being found, or 'failed'."""
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return 'failed'
    with _faces_lock:
        if key in _faces:
            return _faces[key]
        if _vision_failed[0] is not None:
            return 'failed'
        _faces[key] = None
    threading.Thread(target=_detect, args=(path, key, grade), daemon=True, name='kdl-grade-faces').start()
    return None


def _face_skin(path, faces, grade):
    """Skin of the detected faces under the grade (skin.py's mask and statistics), pooled over the faces by size."""
    sk = OPTIONAL.get('skin')
    if sk is None or not hasattr(sk, 'measure_face'):
        return None
    code = _load_code(path).astype(np.float64)
    rows = []
    for f in faces:
        try:
            r = sk.measure_face(f, code, grade, all_faces=faces, jitters=((0.0, 0.0),))
        except Exception as e:  # one odd face must not lose the others
            print('service: skin measure failed (%s: %s)' % (e.__class__.__name__, e), file=sys.stderr)
            continue
        if r.get('skin') and r['info'].get('confidence') != 'none':
            rows.append((r['skin'], f['box'][2] * f['box'][3]))
    if not rows:
        return None
    wsum = sum(w for _, w in rows) or 1.0
    cb = sum(s['cb'] * w for s, w in rows) / wsum
    cr = sum(s['cr'] * w for s, w in rows) / wsum
    y = sum(s['luma_pct'] * w for s, w in rows) / wsum / 100.0
    r_, b_ = y + 1.5748 * cr, y + 1.8556 * cb
    g_ = (y - 0.2126 * r_ - 0.0722 * b_) / 0.7152
    rgb = [min(1.0, max(0.0, v)) for v in (r_, g_, b_)]
    return {'faces': len(rows), 'hue': float(np.degrees(np.arctan2(cr, cb)) % 360.0), 'level': int(round(y * 100)),
            'swatch': '#%02x%02x%02x' % tuple(int(round(v * 255)) for v in rgb),
            'note': 'skin of %d face%s (Apple Vision on this Mac, skin.py mask)' % (len(rows), '' if len(rows) == 1 else 's')}


TRACE_RGB = (186, 226, 196)


def _density_rgba(hist, rgb=TRACE_RGB):
    """Counts -> a transparent RGBA trace: alpha grows with the square root of the density (faint areas stay visible)."""
    m = float(hist.max()) if hist.size else 0.0
    a = np.sqrt(hist / m) if m > 0 else np.zeros_like(hist, dtype=np.float64)
    a = np.where(hist > 0, 0.18 + 0.82 * a, 0.0)
    out = np.zeros(hist.shape + (4,), np.uint8)
    out[..., 0], out[..., 1], out[..., 2] = rgb
    out[..., 3] = np.clip(a * 255, 0, 255).astype(np.uint8)
    return out


def trace_waveform(disp, w, h):
    """Luma waveform as a bare trace, w x h: column x = image column, row 0 = 100 %, row h-1 = 0 % (BT.709 Y')."""
    y = np.clip(disp @ np.array([0.2126, 0.7152, 0.0722]), 0.0, 1.0)
    ih, iw = y.shape
    xs = np.minimum((np.arange(iw) * w) // iw, w - 1)
    ys = np.round((1.0 - y) * (h - 1)).astype(np.int64)
    hist = np.zeros((h, w), np.float64)
    np.add.at(hist, (ys.ravel(), np.broadcast_to(xs, y.shape).ravel()), 1.0)
    return _density_rgba(hist)


def trace_vectorscope(disp, size, zoom=2.0):
    """BT.709 Cb/Cr as a bare trace, size x size: centre = no chroma, the image edge = chroma 0.5 / (2 * zoom), the
    mapping of controls/Vectorscope.qml (angles counter-clockwise from +Cb)."""
    y = disp @ np.array([0.2126, 0.7152, 0.0722])
    cb, cr = (disp[..., 2] - y) / 1.8556, (disp[..., 0] - y) / 1.5748
    half = size / 2.0
    xs = np.round(half + cb * 2 * zoom * half).astype(np.int64).ravel()
    ys = np.round(half - cr * 2 * zoom * half).astype(np.int64).ravel()
    ok = (xs >= 0) & (xs < size) & (ys >= 0) & (ys < size)
    hist = np.zeros((size, size), np.float64)
    np.add.at(hist, (ys[ok], xs[ok]), 1.0)
    return _density_rgba(hist)


def scopes(path, grade, width=256, out_dir=None, time_s=None):
    """Waveform and vectorscope of a log frame under a grade (scopes.py instruments), written as small PNGs, plus a skin
    readout of the warm, moderately saturated pixels (hue on the vectorscope, level, swatch)."""
    from PIL import Image
    code = _steady(_load_code(path).astype(np.float64), grade, path, time_s)[::2, ::2]   # 480 x 270: a dense trace at 256 px
    h, w = code.shape[:2]
    disp = np.clip(cs.grade_transform(code.reshape(-1, 3), grade).reshape(h, w, 3), 0.0, 1.0)
    out_dir = out_dir or os.path.join(CACHE_DIR or '/tmp', 'scopes')
    os.makedirs(out_dir, exist_ok=True)
    stamp = '%d-%d' % (os.getpid(), int(time.time() * 1000) % 100000000)
    wf = os.path.join(out_dir, 'wf-%s.png' % stamp)
    vs = os.path.join(out_dir, 'vs-%s.png' % stamp)
    # trace only: the panels draw their own scale, labels and skin line (controls/Waveform.qml, Vectorscope.qml)
    Image.fromarray(trace_waveform(disp, width, max(64, width // 2))).save(wf)
    Image.fromarray(trace_vectorscope(disp, width)).save(vs)
    # keep the folder small: the oldest go (by time; names start with the process id, so sorting by name would remove
    # the files just written whenever an older process had a larger id)
    def _mtime(f):
        try:
            return os.path.getmtime(os.path.join(out_dir, f))
        except OSError:
            return 0.0
    for old in sorted((f for f in os.listdir(out_dir) if f.endswith('.png')), key=_mtime)[:-40]:
        if old in (os.path.basename(wf), os.path.basename(vs)):
            continue
        try:
            os.unlink(os.path.join(out_dir, old))
        except OSError:
            pass
    # skin: the detected faces when there are any (skin.py), otherwise pixels near the skin line, mid-level and
    # moderately saturated
    faces = faces_for(path, grade)
    if isinstance(faces, list) and faces:
        fs = _face_skin(path, faces, grade)
        if fs is not None:
            return {'waveform': wf, 'vectorscope': vs, 'skin': fs}
    if faces is None:
        return {'waveform': wf, 'vectorscope': vs, 'skin': {'faces': 0, 'pending': True, 'note': 'looking for faces'}}
    if isinstance(faces, list) and not faces:
        return {'waveform': wf, 'vectorscope': vs, 'skin': {'faces': 0, 'note': 'no faces in this frame'}}
    y = disp @ np.array([0.2126, 0.7152, 0.0722])
    cb, cr = (disp[..., 2] - y) / 1.8556, (disp[..., 0] - y) / 1.5748
    hue = np.degrees(np.arctan2(cr, cb)) % 360.0
    chroma = np.hypot(cb, cr)
    m = (np.abs(hue - 123.0) < 25) & (chroma > 0.02) & (chroma < 0.25) & (y > 0.2) & (y < 0.85)
    skin = None
    if m.mean() > 0.01:
        rgb = disp[m].mean(0)
        skin = {'faces': 0, 'hue': float(np.degrees(np.arctan2(float(cr[m].mean()), float(cb[m].mean()))) % 360.0),
                'level': int(round(float(y[m].mean()) * 100)),
                'swatch': '#%02x%02x%02x' % tuple(int(round(v * 255)) for v in rgb), 'share': round(float(m.mean()), 3),
                'note': 'warm mid-tone pixels near the skin line (no face detection)'}
    return {'waveform': wf, 'vectorscope': vs, 'skin': skin}


# ---------------------------------------------------------------------------------------------------------------------
# options

# restrained parametric variations (v2 units: temp / tint steps of 0.002 u'v', about 3.9 mired)
PARAMETRIC_LOOKS = [
    ('warm', 'Warm', {'temp': 6.0, 'saturation': 1.05}),
    ('cool', 'Cool', {'temp': -5.0}),
    ('rich', 'Rich contrast', {'contrast': 1.15, 'saturation': 1.12}),
    ('soft', 'Soft', {'contrast': 0.9, 'shadows': 0.35, 'saturation': 0.95}),
    ('muted', 'Muted', {'saturation': 0.78, 'contrast': 1.05}),
]


def combine(base, delta):
    """Apply a relative change: gains multiply, offsets add, anything else replaces."""
    g = dict(base)
    for k, v in delta.items():
        if k in ('contrast', 'saturation'):
            g[k] = float(g.get(k, 1.0)) * v
        elif k in ('exposure', 'shadows', 'highlights', 'temp', 'tint'):
            g[k] = float(g.get(k, 0.0)) + v
        else:
            g[k] = v
    return g


def options(base=None, clips=None, parametric=True):
    """The neutral technical grade first, then the looks of the looks module (each at full strength on the base), then
    parametric variations."""
    base = dict(base or {})
    out = [{'id': 'neutral', 'name': 'Neutral (technical)', 'grade': base}]
    sources = []
    lk = OPTIONAL.get('looks')
    if lk is not None and hasattr(lk, 'list_looks'):
        try:
            for name in lk.list_looks():
                if name != 'neutral':
                    out.append({'id': 'look:' + name, 'name': name.replace('-', ' ').capitalize(),
                                'grade': dict(base, look={'name': name, 'strength': 1.0})})
            sources.append('looks')
        except Exception as e:
            print('service: looks.list_looks failed: %r' % e, file=sys.stderr)
    if parametric:
        out += [{'id': i, 'name': n, 'grade': combine(base, d)} for i, n, d in PARAMETRIC_LOOKS]
        sources.append('parametric')
    return {'options': out, 'source': '+'.join(sources)}


# ---------------------------------------------------------------------------------------------------------------------
# main loop


# Files the service may read (measure) or write (write_cube): only under these roots (and, for reading, the frame
# cache). Configured by KDL_GRADE_ROOTS (os.pathsep-separated) or the set_roots method. Nothing configured = no
# write_cube at all (default deny), measure only inside the cache.
ROOTS = [r for r in os.environ.get('KDL_GRADE_ROOTS', '').split(os.pathsep) if r]


def _inside(path, roots):
    real = os.path.realpath(path)
    for r in roots:
        r = os.path.realpath(r)
        if real == r or real.startswith(r.rstrip(os.sep) + os.sep):
            return True
    return False


def _check_path(path, write):
    if not isinstance(path, str) or not path or not os.path.isabs(path):
        raise ValueError('path must be an absolute path')
    roots = list(ROOTS) + ([] if write or not CACHE_DIR else [CACHE_DIR])
    # for a file that does not exist yet, its directory decides (realpath resolves symlinked parents)
    if not _inside(path if os.path.exists(path) or not write else os.path.join(os.path.dirname(path), '_'), roots):
        raise PermissionError('path outside the allowed roots%s' % ('' if ROOTS else ' (none configured: set_roots or KDL_GRADE_ROOTS)'))
    return path


def write_cube_atomic(path, table, size, title, comments):
    """Writes next to the target and renames, so that a kill (shutdown grace, crash) never leaves a truncated .cube."""
    import glob
    for stale in glob.glob(glob.escape(path) + '.*.tmp'):   # left by a killed earlier service
        try:
            os.unlink(stale)
        except OSError:
            pass
    tmp = '%s.%d.tmp' % (path, os.getpid())
    try:
        try:
            cs.write_cube(tmp, table, size, title, comments)
        except TypeError:   # older colorsci without comments
            cs.write_cube(tmp, table, size, title)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def handle(method, p):
    global CACHE_DIR, ROOTS
    if method == 'hello':
        return {'version': PROTOCOL_VERSION, 'modules': {k: v is not None for k, v in OPTIONAL.items()},
                'formats': ['rgba16f', 'rgba32f'], 'cache': CACHE_DIR, 'roots': ROOTS}, b''
    if method == 'bake':
        size = int(p.get('size', 33))
        if not 2 <= size <= 65:
            raise ValueError('size out of range')
        fmt = p.get('format', 'rgba16f')
        if fmt not in ('rgba16f', 'rgba32f'):
            raise ValueError('format must be rgba16f or rgba32f, got %r' % (fmt,))
        t0 = time.perf_counter()
        data = table_to_texture(bake_table(p.get('grade') or {}, size, bool(p.get('exact', False))), size, fmt)
        return {'size': size, 'width': size * size, 'height': size, 'format': fmt,
                'exact': bool(p.get('exact', False)), 'ms': round((time.perf_counter() - t0) * 1000.0, 3)}, data
    if method == 'frame':
        return {'path': frame_path(p['clip'], p.get('index'), p.get('time'), p.get('cache'))}, b''
    if method == 'measure':
        return measure(_check_path(p['path'], False), p.get('rect'), p.get('grade'), p.get('skin_hue'), p.get('time')), b''
    if method == 'scopes':
        return scopes(_check_path(p['frame'], False), p.get('grade') or {}, int(p.get('width', 256)), p.get('out'), p.get('time')), b''
    if method == 'options':
        return options(p.get('base'), p.get('clips'), p.get('parametric', True)), b''
    if method == 'write_cube':
        size = int(p.get('size', 33))
        grade = p.get('grade') or {}
        if not 2 <= size <= 65:
            raise ValueError('size out of range')
        path = _check_path(p['path'], True)
        comments = cs.describe_grade(grade) if hasattr(cs, 'describe_grade') else ()
        write_cube_atomic(path, bake_table(grade, size), size, p.get('title', 'grade'), comments)
        return {'path': p['path']}, b''
    if method == 'set_roots':
        roots = p.get('roots') or []
        if not isinstance(roots, list) or not all(isinstance(r, str) and os.path.isabs(r) for r in roots):
            raise ValueError('roots must be a list of absolute paths')
        ROOTS = list(roots)
        return {'roots': ROOTS}, b''
    if method == 'set_cache':
        CACHE_DIR = p['cache']
        return {'cache': CACHE_DIR}, b''
    raise ValueError('unknown method %s' % method)


def serve(inp=sys.stdin.buffer, out=sys.stdout.buffer):
    """Reader (this thread) -> two queues -> two workers. Bakes have their own worker so that a slow request (measure,
    options, a 65-point write_cube) never delays a LUT the user is waiting for; replies therefore may come out of
    request order (the client matches them by id). Each reply (header + block) is written atomically."""
    import queue
    out_lock = threading.Lock()

    def send(obj, data=b''):
        obj['bytes'] = len(data)
        with out_lock:
            out.write(json.dumps(obj, separators=(',', ':')).encode() + b'\n')
            if data:
                out.write(data)
            out.flush()

    def run(q):
        while True:
            req = q.get()
            if req is None:
                return
            rid = req.get('id')
            try:
                res, data = handle(req.get('method'), req.get('params') or {})
                send({'id': rid, 'ok': True, 'result': res}, data)
            except Exception as e:
                send({'id': rid, 'ok': False, 'error': '%s: %s' % (e.__class__.__name__, e)})

    bake_table({}, 33)  # warm the common case (layer-A grid, thread pool, imports)
    queues = {'bake': queue.Queue(), 'other': queue.Queue()}
    workers = [threading.Thread(target=run, args=(q,), daemon=True, name='kdl-grade-' + k) for k, q in queues.items()]
    for w in workers:
        w.start()
    threading.Thread(target=LOOK_TABLES.warm, daemon=True, name='kdl-grade-looks').start()
    # the banner is the only message with "event"; error replies to unparsable lines carry "id": null
    send({'event': 'ready', 'id': 0, 'ok': True, 'result': dict(handle('hello', {})[0], ready=True)})
    shutdown_id = None
    for line in inp:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError('request must be a JSON object')
        except Exception as e:
            send({'id': None, 'ok': False, 'error': '%s: %s' % (e.__class__.__name__, e)})
            continue
        if req.get('method') == 'shutdown':
            shutdown_id = req.get('id')
            break
        queues['bake' if req.get('method') == 'bake' else 'other'].put(req)
    # end of input or shutdown: queued bakes are stale (only their requester cared) and are answered 'cancelled' at
    # once; other queued requests (write_cube, measure) are finished; the request in progress always completes
    while True:
        try:
            req = queues['bake'].get_nowait()
        except queue.Empty:
            break
        if req is not None:
            send({'id': req.get('id'), 'ok': False, 'error': 'cancelled: shutting down'})
    for q in queues.values():
        q.put(None)
    for w in workers:
        w.join(timeout=10.0)
    if shutdown_id is not None:
        send({'id': shutdown_id, 'ok': True, 'result': {}})


def bench():
    """Bake time per size while one parameter changes every call (the slider-drag case), and the equality with the
    library's own baker. 'look fast' is the preview path (bake default), 'look exact' the write_cube path."""
    base = {'version': 2, 'exposure': 0.3, 'neutral': [0.05, -0.1], 'temp': 4.0, 'contrast': 1.1, 'saturation': 1.1,
            'shadows': 0.2}
    look = dict(base, look={'name': 'filmic-soft', 'strength': 1.0})
    runs = [('plain', base, True)]
    if OPTIONAL.get('looks') is not None:
        t0 = time.perf_counter()
        LOOK_TABLES.table(look['look'])
        print('look table build (once per look, done in the background at start): %.0f ms' % ((time.perf_counter() - t0) * 1e3))
        runs += [('look fast', look, False), ('look exact', look, True)]
    for label, g, exact in runs:
        for n in (17, 33, 49):
            ref = np.asarray(cs.bake_lut(g, n), dtype=np.float64)
            diff = np.abs(bake_table(g, n, exact) - ref)
            times = []
            for i in range(40):
                t0 = time.perf_counter()
                table_to_texture(bake_table(dict(g, exposure=0.3 + 0.01 * i), n, exact), n)
                times.append((time.perf_counter() - t0) * 1000.0)
            t = np.array(times)
            print('%-10s size %2d: bake+pack min %6.2f  median %6.2f  p90 %6.2f ms  (threads %d)  |service - colorsci.bake_lut| max %.2f mean %.3f 10-bit codes'
                  % (label, n, t.min(), np.median(t), np.percentile(t, 90), BAKE_THREADS, diff.max() * 1023, diff.mean() * 1023))
    print('load average: %.1f %.1f %.1f on %d cores' % (os.getloadavg() + (os.cpu_count(),)))


if __name__ == '__main__':
    if '--bench' in sys.argv:
        bench()
    else:
        serve()
