# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""colorist: the command-line harness through which an AI colourist grades a cut (see COLORIST.md).

A session is a directory: session.json (paths, state), grades.json (the grades being edited; a copy, the starting file is
never touched), start.json (the starting grades), edl.json (a copy of the cut; segment grade ids may change), history.jsonl
(every change: time, command, target, grades before / after, note), versions/, views/ (pictures), cache/ (LUTs, frames,
signatures).

The Python API (class Session) takes and returns plain dicts and numpy arrays; the CLI at the bottom only parses and prints.
Pictures are display code values (Rec.709 / BT.1886 2.4), float H x W x 3 in 0..1, in final-frame geometry (anamorphic
clips de-squeezed and cropped as render.py does it), 960 px wide by default.
"""
import argparse
import copy
import hashlib
import json
import math
import os
import subprocess
import sys
import time

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import colorsci as cs   # noqa: E402
import scopes            # noqa: E402
import shotmatch as sm   # noqa: E402

SCRATCH = os.environ.get('AUTOEDIT_SCRATCH', os.path.expanduser('~/.cache/kdenlive-autoedit'))   # where the analysis cache and demo data live by default
DEFAULT_CACHE = os.path.join(SCRATCH, 'cache')
DEFAULT_SQUEEZE = os.path.join(SCRATCH, 'demo', 'squeeze.json')
DEFAULT_VISION = os.path.join(SCRATCH, 'proto', 'content-vision-native', 'raw', '709_new.jsonl')
PY = sys.executable
VIEW_W = 960            # analysis / view picture width
LUT_N = 33              # preview LUT size (render.py uses 65)
SKIN_LINE = scopes.SKIN_TONE_LINE_DEG
LUMA = np.array([0.2126, 0.7152, 0.0722])

# parameters an agent sets (aliases -> engine keys); vector parameters take comma-separated components
ALIASES = {'exp': 'exposure', 'sat': 'saturation', 'con': 'contrast', 'wb': 'neutral', 'hl': 'highlights', 'sh': 'shadows',
           'lift': 'black'}
SCALARS = ('exposure', 'temp', 'tint', 'shadows', 'highlights', 'contrast', 'pivot', 'saturation', 'flare', 'white_level',
           'hl_knee', 'shoulder_desat', 'peak_knee', 'clip_desat', 'clip_code', 'clip_soft', 'scene_white', 'display_gamma')
VECTORS = {'neutral': 2, 'black': 3, 'balance.shadows': 2, 'balance.midtones': 2, 'balance.highlights': 2}
SUMMARY_KEYS = ('exposure', 'neutral', 'temp', 'tint', 'contrast', 'saturation', 'shadows', 'highlights')


class ColoristError(Exception):
    pass


# ---------------------------------------------------------------------------------------------------------------------
# small helpers


def _jload(p, default=None):
    if not os.path.exists(p):
        return default
    with open(p) as f:
        return json.load(f)


def _jsave(p, obj):
    tmp = p + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1, default=float)
    os.replace(tmp, p)


def _hash(obj):
    return hashlib.sha1(json.dumps(obj, sort_keys=True, default=float).encode()).hexdigest()[:16]


def _grade_key(grade):
    """Cache key of a grade's rendering. A grade names its look ({'name' or 'file', 'strength'}), so the key must also
    cover what that name currently means: without it, a look edited on disk kept coming out of the LUT cache in its old
    form for every shot rendered before the edit, and an options sheet silently mixed old and new."""
    g = {k: v for k, v in grade.items() if k not in cs.META_KEYS}
    lk = g.get('look')
    if isinstance(lk, dict) and ('name' in lk or 'file' in lk):
        try:
            import looks
            g['look@content'] = _hash(looks.resolve_look(lk)[0])
        except Exception:   # an unknown look fails later, where the grade is validated, with a proper message
            pass
    return _hash(g)


def _r(x, n=4):
    if isinstance(x, dict):
        return {k: _r(v, n) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_r(v, n) for v in x]
    if isinstance(x, (float, np.floating)):
        return None if not math.isfinite(float(x)) else round(float(x), n)
    if isinstance(x, np.integer):
        return int(x)
    return x


def default_of(grade, key):
    """Value the engine uses for a parameter the grade does not carry (v1 dicts have their own technical defaults)."""
    if grade.get('version', 1) == 1 and key in cs.V1_DEFAULTS:
        return copy.deepcopy(cs.V1_DEFAULTS[key])
    return copy.deepcopy(cs.DEFAULT_GRADE.get(key))


def get_param(grade, key):
    if key.startswith('balance.'):
        bal = grade.get('balance') or cs.DEFAULT_GRADE['balance']
        return list(bal.get(key.split('.', 1)[1], [0.0, 0.0]))
    v = grade.get(key, default_of(grade, key))
    if key == 'black' and not isinstance(v, list):
        v = [v] * 3
    return copy.deepcopy(v)


def set_param(grade, key, value):
    if key.startswith('balance.'):
        bal = copy.deepcopy(grade.get('balance') or cs.DEFAULT_GRADE['balance'])
        bal[key.split('.', 1)[1]] = value
        grade['balance'] = bal
    else:
        grade[key] = value


def parse_assignments(tokens):
    """'exposure=+0.2' / 'exposure+=0.2' (relative), 'saturation=x1.1' / 'saturation*=1.1' (factor), 'contrast=1.1'
    (absolute; a leading sign means relative, so write 'temp:=-3' for an absolute negative value). Vector parameters:
    'neutral=+0.01,-0.02', 'black=0.02' (all three), 'balance.shadows=+1,0'. Returns [(key, op, [values] or str)]."""
    out = []
    for tok in tokens:
        op = None
        for sym, o in ((':=', 'abs'), ('+=', 'add'), ('-=', 'sub'), ('*=', 'mul'), ('=', None)):
            if sym in tok:
                k, v = tok.split(sym, 1)
                op = o
                break
        else:
            raise ColoristError('cannot parse %r: expected key=value (e.g. exposure=+0.2, saturation=x1.1, temp:=-3)' % tok)
        k = ALIASES.get(k.strip(), k.strip())
        if k not in SCALARS and k not in VECTORS:
            raise ColoristError('unknown parameter %r (known: %s)' % (k, ', '.join(SCALARS + tuple(VECTORS))))
        v = v.strip()
        if k == 'scene_white' and v in ('auto', 'none', 'null'):
            out.append((k, 'abs', None if v != 'auto' else 'auto'))
            continue
        if op is None:
            if v.startswith(('x', '*')):
                op, v = 'mul', v[1:]
            elif v.startswith(('+', '-')):
                op = 'add'
            else:
                op = 'abs'
        try:
            vals = [float(c) for c in v.split(',')]
        except ValueError:
            raise ColoristError('bad value in %r' % tok)
        if op == 'sub':
            op, vals = 'add', [-c for c in vals]
        out.append((k, op, vals))
    return out


def apply_assignments(grade, assigns):
    g = copy.deepcopy(grade)
    for k, op, vals in assigns:
        cur = get_param(g, k)
        if vals is None or isinstance(vals, str):
            set_param(g, k, vals)
            continue
        if k in VECTORS:
            n = VECTORS[k]
            if len(vals) == 1:
                vals = vals * n
            if len(vals) != n:
                raise ColoristError('%s takes %d values' % (k, n))
            cur = list(cur) if isinstance(cur, list) else [cur] * n
            new = [c + v if op == 'add' else c * v if op == 'mul' else v for c, v in zip(cur, vals)]
            set_param(g, k, [round(float(x), 6) for x in new])
        else:
            if len(vals) != 1:
                raise ColoristError('%s takes one value' % k)
            if cur is None or isinstance(cur, str):
                cur = 1.0 if k == 'scene_white' else 0.0
            v = vals[0]
            set_param(g, k, round(float(cur + v if op == 'add' else cur * v if op == 'mul' else v), 6))
    try:
        cs.validate_grade(g)
    except cs.GradeError as e:
        raise ColoristError('invalid grade after the change: %s' % e)
    return g


def grade_summary(g):
    parts = []
    for k in SUMMARY_KEYS:
        v = get_param(g, k)
        if v is None:
            continue
        if isinstance(v, list):
            if any(abs(x) > 1e-6 for x in v):
                parts.append('%s %s' % (k[:4], ','.join('%+.3f' % x for x in v)))
        elif k in ('contrast', 'saturation'):
            if abs(v - 1) > 1e-6:
                parts.append('%s x%.2f' % (k[:3], v))
        elif abs(v) > 1e-6:
            parts.append('%s %+.2f' % (k[:4], v))
    bal = g.get('balance') or {}
    for z, v in bal.items():
        if any(abs(x) > 1e-6 for x in v):
            parts.append('bal.%s %+.1f,%+.1f' % (z[:3], v[0], v[1]))
    if g.get('secondaries'):
        parts.append('sec[%s]' % ','.join(s.get('name') or '?' for s in g['secondaries']))
    if g.get('look'):
        parts.append('look %s@%g' % (g['look'].get('name', '?'), g['look'].get('strength', 1.0)))
    return ' '.join(parts) or 'neutral'


def grade_diff(a, b):
    """{param: [before, after]} of the engine parameters that differ (absent = default)."""
    keys = sorted((set(a) | set(b)) - cs.META_KEYS)
    out = {}
    for k in keys:
        va = a.get(k, default_of(a, k)) if a else None
        vb = b.get(k, default_of(b, k)) if b else None
        if json.dumps(va, sort_keys=True, default=float) != json.dumps(vb, sort_keys=True, default=float):
            out[k] = [va, vb]
    return out


# ---------------------------------------------------------------------------------------------------------------------
# picture helpers


def to_u8(img):
    return (np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8)


def font(size=13):
    return scopes.font(size)


def label(im, text, size=14, pos=(4, 2)):
    """Text with a dark box, top-left."""
    if isinstance(im, np.ndarray):
        im = Image.fromarray(im)
    d = ImageDraw.Draw(im)
    f = font(size)
    bb = d.textbbox(pos, text, font=f)
    d.rectangle((bb[0] - 3, bb[1] - 2, bb[2] + 3, bb[3] + 2), fill=(0, 0, 0))
    d.text(pos, text, fill=(240, 240, 240), font=f)
    return im


def resize_w(im, w):
    if isinstance(im, np.ndarray):
        im = Image.fromarray(im)
    if im.width == w:
        return im
    return im.resize((w, max(1, int(round(im.height * w / im.width)))), Image.BILINEAR)


def grid(tiles, cols, pad=4, bg=(16, 16, 16)):
    tiles = [t if isinstance(t, Image.Image) else Image.fromarray(t) for t in tiles]
    cw = max(t.width for t in tiles)
    rows = [tiles[i:i + cols] for i in range(0, len(tiles), cols)]
    rh = [max(t.height for t in r) for r in rows]
    out = Image.new('RGB', (cols * cw + (cols + 1) * pad, sum(rh) + (len(rows) + 1) * pad), bg)
    y = pad
    for r, h in zip(rows, rh):
        x = pad
        for t in r:
            out.paste(t, (x, y))
            x += cw + pad
        y += h + pad
    return out


def false_colour(img):
    """Luma zones: <2 % purple, 2-10 blue, 10-20 teal, 41-48 green (mid grey), 60-70 pink (light skin), 90-98 yellow,
    >98 red; other zones grey luma."""
    y = img @ LUMA
    out = np.repeat(y[..., None], 3, -1) * 0.8
    zones = [(0.0, 0.02, (0.5, 0.0, 0.6)), (0.02, 0.10, (0.1, 0.2, 0.9)), (0.10, 0.20, (0.0, 0.55, 0.6)),
             (0.41, 0.48, (0.2, 0.75, 0.2)), (0.60, 0.70, (0.95, 0.6, 0.7)), (0.90, 0.98, (0.95, 0.9, 0.1)), (0.98, 9.0, (1.0, 0.0, 0.0))]
    for lo, hi, c in zones:
        m = (y >= lo) & (y < hi)
        out[m] = c
    return out


def clip_overlay(img):
    """Picture at half brightness; red where any channel >= 98 %, blue where Y' < 2 %, magenta where a channel is
    pinned at 0 with chroma (gamut edge)."""
    out = img * 0.5
    y = img @ LUMA
    hi = img.max(-1) >= 0.98
    lo = y < 0.02
    gam = (img.min(-1) <= 0.002) & (img.max(-1) - img.min(-1) > 0.1) & ~lo
    out[hi] = (1, 0, 0)
    out[lo] = (0.1, 0.3, 1.0)
    out[gam] = (1, 0, 1)
    return out


def matte_overlay(img, matte):
    grey = np.repeat((img @ LUMA)[..., None], 3, -1) * 0.25
    return grey * (1 - matte[..., None]) + img * matte[..., None]


# ---------------------------------------------------------------------------------------------------------------------
# the session


class Session:
    """A grading session directory. All methods return plain dicts (and numpy arrays for pictures)."""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.meta = _jload(os.path.join(self.path, 'session.json'))
        if self.meta is None:
            raise ColoristError('%s is not a session (no session.json); create one with: colorist.py open' % self.path)
        self.edl = _jload(os.path.join(self.path, 'edl.json'))
        self.grades_doc = _jload(os.path.join(self.path, 'grades.json'))
        self.start_doc = _jload(os.path.join(self.path, 'start.json'))
        self.footage = sm.Footage(self.meta['cache'], self.meta.get('squeeze'), self.meta.get('vision'))
        self.canvas = sm.canvas_for([s['clip'] for s in self.edl['segments']], self.footage)
        self._frames = {}
        self._luts = {}
        self._scenes = None
        os.makedirs(os.path.join(self.path, 'views'), exist_ok=True)
        os.makedirs(os.path.join(self.path, 'cache', 'luts'), exist_ok=True)
        os.makedirs(os.path.join(self.path, 'cache', 'frames'), exist_ok=True)
        self._sigs = _jload(os.path.join(self.path, 'cache', 'keynums.json'), {})

    # ---- creation

    @staticmethod
    def create(path, edl, grades, cache=DEFAULT_CACHE, squeeze=DEFAULT_SQUEEZE, vision=DEFAULT_VISION, look=None, force=False):
        path = os.path.abspath(path)
        if os.path.exists(os.path.join(path, 'session.json')) and not force:
            raise ColoristError('%s already holds a session (use --force to replace it)' % path)
        os.makedirs(path, exist_ok=True)
        doc = _jload(grades)
        if doc is None:
            raise ColoristError('no grades file %s' % grades)
        if 'grades' not in doc:
            doc = {'version': 2, 'grades': doc}
        cs.load_grades(grades)   # validates
        e = _jload(edl)
        if e is None or 'segments' not in e:
            raise ColoristError('%s is not an edit decision list (no segments)' % edl)
        missing = sorted({s.get('grade', s['clip']) for s in e['segments']} - set(doc['grades']))
        if missing:
            raise ColoristError('the grades file has no grade for %s' % ', '.join(missing))
        _jsave(os.path.join(path, 'start.json'), doc)
        _jsave(os.path.join(path, 'grades.json'), doc)
        _jsave(os.path.join(path, 'edl.json'), e)
        meta = {'created': time.strftime('%Y-%m-%d %H:%M:%S'), 'edl_source': os.path.abspath(edl),
                'grades_source': os.path.abspath(grades), 'cache': cache, 'squeeze': squeeze if squeeze and os.path.exists(squeeze) else None,
                'vision': vision if vision and os.path.exists(vision) else None, 'look': look, 'start_look': look, 'applied': [], 'undone': [], 'seq': 0}
        _jsave(os.path.join(path, 'session.json'), meta)
        for f in ('history.jsonl',):
            open(os.path.join(path, f), 'a').close()
        return Session(path)

    # ---- persistence

    @property
    def grades(self):
        return self.grades_doc['grades']

    def _save(self):
        _jsave(os.path.join(self.path, 'grades.json'), self.grades_doc)
        _jsave(os.path.join(self.path, 'edl.json'), self.edl)
        _jsave(os.path.join(self.path, 'session.json'), self.meta)
        _jsave(os.path.join(self.path, 'cache', 'keynums.json'), self._sigs)

    def view_path(self, stem, ext='jpg'):
        n = len(os.listdir(os.path.join(self.path, 'views')))
        return os.path.join(self.path, 'views', '%03d-%s.%s' % (n + 1, stem.replace(' ', '_').replace('/', '_'), ext))

    def save_picture(self, im, stem):
        p = self.view_path(stem)
        (im if isinstance(im, Image.Image) else Image.fromarray(to_u8(im) if im.dtype != np.uint8 else im)).save(p, quality=88)
        return p

    # ---- shots

    @property
    def segments(self):
        return self.edl['segments']

    def gid(self, i):
        s = self.segments[i]
        return s.get('grade', s['clip'])

    def scenes(self):
        if self._scenes is None:
            self._scenes = sm.group_scenes(self.segments, self.footage)
        return self._scenes

    def targets(self, spec):
        """Segment indices (0-based) for a target spec: 'all', '3', '#3', '2-5', 'C0077' (every segment of the clip),
        a grade id ('C0087@2'), 'scene2' / 'scene:2'; comma-separated lists combine."""
        if spec is None:
            raise ColoristError('no target given')
        out = []
        n = len(self.segments)
        for tok in str(spec).replace(' ', '').split(','):
            if not tok:
                continue
            t = tok.lstrip('#')
            if t == 'all':
                out += list(range(n))
            elif t.lower().startswith('scene'):
                lab = 'scene %s' % t[5:].lstrip(':')
                sel = [i for i, s in enumerate(self.scenes()) if s == lab]
                if not sel:
                    raise ColoristError('no %s (scenes: %s)' % (lab, ', '.join(dict.fromkeys(self.scenes()))))
                out += sel
            elif '-' in t and t.replace('-', '').isdigit():
                a, b = t.split('-')
                out += list(range(int(a) - 1, int(b)))
            elif t.isdigit():
                out.append(int(t) - 1)
            else:
                sel = [i for i in range(n) if self.segments[i]['clip'] == t or self.gid(i) == t]
                if not sel:
                    raise ColoristError('no shot %r (segments 1-%d, clips %s)' % (t, n, ','.join(dict.fromkeys(s['clip'] for s in self.segments))))
                out += sel
        bad = [i + 1 for i in out if not 0 <= i < n]
        if bad:
            raise ColoristError('segment(s) %s out of range 1-%d' % (bad, n))
        return list(dict.fromkeys(out))

    def gids_of(self, idx):
        return list(dict.fromkeys(self.gid(i) for i in idx))

    def time_of(self, i, at='mid'):
        s = self.segments[i]
        if at in (None, 'mid'):
            return 0.5 * (s['in_s'] + s['out_s'])
        if at == 'first':
            return s['in_s']
        if at == 'last':
            return max(s['in_s'], s['out_s'] - 1.0 / sm.FPS)
        try:
            v = float(at)
        except ValueError:
            raise ColoristError('--at takes mid, first, last or seconds into the segment, not %r' % at)
        return s['in_s'] + v

    # ---- grades

    def effective(self, grade, seq_look='current'):
        """The grade as rendered: the session look is added to grades that carry no look of their own.
        seq_look: 'current' (the session's sequence look) or an explicit look dict / None."""
        lk = self.meta.get('look') if seq_look == 'current' else seq_look
        g = copy.deepcopy(grade)
        if g.pop('_look_off', False):      # explicit per-shot opt-out of the sequence look
            g['look'] = None
        elif lk and not g.get('look'):
            g['look'] = dict(lk)
        return g

    def start_look(self):
        """The sequence look the session was opened with (older sessions: inferred from the first look change)."""
        if 'start_look' in self.meta:
            return self.meta['start_look']
        for e in self.history():
            if 'session_look' in e:
                return e['session_look'][0]
        return self.meta.get('look')

    @staticmethod
    def technical(grade):
        """The grade without any look: what technical matching compares."""
        g = copy.deepcopy(grade)
        g.pop('_look_off', None)
        g['look'] = None
        return g

    def check_integrity(self):
        """Every segment's grade id must resolve; raise a clear error otherwise."""
        bad = ['#%d -> %s' % (i + 1, self.gid(i)) for i in range(len(self.segments)) if self.gid(i) not in self.grades]
        if bad:
            raise ColoristError('segment grade id(s) missing from the grades: %s (run undo, or version restore a version '
                                'saved after the split)' % ', '.join(bad))

    def grade_of(self, i, version=None):
        gid = self.gid(i)
        if version in (None, 'current'):
            doc = self.grades_doc
        elif version == 'start':
            doc = self.start_doc
        else:
            doc = self.version_doc(version)
        if gid not in doc['grades']:
            gid = self.segments[i]['clip']
        return self.effective(doc['grades'][gid])

    def lut(self, grade):
        key = _grade_key(grade)
        if key in self._luts:
            return self._luts[key]
        p = os.path.join(self.path, 'cache', 'luts', key + '.npy')
        if os.path.exists(p):
            t = np.load(p)
        else:
            t = cs.bake_lut({k: v for k, v in grade.items() if k not in cs.META_KEYS}, LUT_N).astype(np.float32)
            np.save(p, t)
        self._luts[key] = t
        return t

    # ---- pictures

    def code_frame(self, clip, t, exact=False):
        """Camera code values in final geometry (VIEW_W wide) and the face boxes mapped into it. Cached in memory; exact
        decodes of the camera original are cached on disk (16-bit PNG)."""
        key = (clip, round(t, 3) if exact else self.footage.cached_index(clip, t), exact)
        if key in self._frames:
            return self._frames[key]
        if exact:
            p = os.path.join(self.path, 'cache', 'frames', '%s_%.3f.npy' % (clip, t))
            if os.path.exists(p):
                img = np.load(p).astype(np.float64)
                idx = self.footage.cached_index(clip, t)
                boxes = self.footage.faces.get((clip, '%05d.jpg' % idx), []) if abs((idx - 1) - t) <= 0.5 else []
            else:
                img, boxes = self.footage.log_frame(clip, t, True)
                np.save(p, img.astype(np.float16))
        else:
            img, boxes = self.footage.log_frame(clip, t, False)
        code, mboxes = sm.to_display_geometry(img, self.footage.sq(clip), self.canvas, boxes, out_w=VIEW_W)
        self._frames[key] = (code.astype(np.float32), mboxes)
        return self._frames[key]

    def picture(self, i, at='mid', version=None, grade=None, exact=False):
        """(display picture, face boxes, info) of segment i."""
        clip = self.segments[i]['clip']
        t = self.time_of(i, at)
        code, boxes = self.code_frame(clip, t, exact)
        g = grade if grade is not None else self.grade_of(i, version)
        img = cs.apply_lut(code, self.lut(g), LUT_N).astype(np.float32)
        tt = t if exact else float(self.footage.cached_index(clip, t) - 1)
        return np.clip(img, 0, 1), boxes, {'clip': clip, 't': round(tt, 3), 'n': i + 1}

    # ---- numbers

    def keynums(self, img, boxes):
        """The compact numbers printed after every change: Y' p1 / p50 / p99 (%), clip / crush shares, the mid-tone
        neutral (Cb, Cr of the low-saturation mid-tones), mean chroma, skin (vectorscope angle, deviation from the
        skin line, Y'), when faces are known."""
        y = img @ LUMA
        ys = y[::2, ::2].ravel()
        p1, p50, p99 = np.percentile(ys, [1, 50, 99]) * 100
        out = {'p1': p1, 'p50': p50, 'p99': p99, 'clip_pct': float((img[::2, ::2].max(-1) >= 0.98).mean() * 100),
               'crush_pct': float((ys < 0.02).mean() * 100)}
        tb = scopes.measure_tonal_balance(img[::2, ::2])
        mid = tb.get('mids', {})
        out['mid_cb'], out['mid_cr'] = mid.get('cb'), mid.get('cr')
        _, cb, cr = scopes.ycbcr(img[::2, ::2])
        out['chroma'] = float(np.hypot(cb, cr).mean())
        out.update(self.skin_of(img, boxes))
        return _r(out, 4)

    def skin_of(self, img, boxes):
        """Skin inside the face boxes: skin-qualifier pixels within the boxes (narrowed to their central 70 %)."""
        if not boxes:
            return {'skin_deg': None, 'skin_dev': None, 'skin_y': None, 'faces': 0}
        inner = [[x + 0.15 * w, y + 0.15 * h, 0.7 * w, 0.7 * h] for x, y, w, h in boxes]
        win = scopes.mask_from_boxes(img.shape, inner)
        # wide, grade-independent skin gate (OkLCh hue 0-90, some chroma, mid lightness): drops hair, eyes, glasses and
        # background inside the box without following the qualifier preset (which a skin secondary moves pixels out of)
        L, C, h = cs.oklab_to_lch(cs.linear709_to_oklab(cs.bt1886_decode(img.astype(np.float64))))
        m = win * ((h < 90) | (h > 350)) * (C > 0.012) * (C < 0.2) * (L > 0.25) * (L < 0.95)
        if m.sum() < 20:
            return {'skin_deg': None, 'skin_dev': None, 'skin_y': None, 'faces': len(boxes)}
        yy, cb, cr = scopes.ycbcr(img)
        w = m / m.sum()
        mcb, mcr = float((cb * w).sum()), float((cr * w).sum())
        ang = float(scopes.vector_angle(mcb, mcr))
        return {'skin_deg': ang, 'skin_dev': ((ang - SKIN_LINE + 180) % 360) - 180, 'skin_y': float((yy * w).sum() * 100),
                'skin_sat': float(math.hypot(mcb, mcr)), 'faces': len(boxes)}

    def shot_keynums(self, i, version=None, grade=None, at='mid'):
        g = grade if grade is not None else self.grade_of(i, version)
        clip = self.segments[i]['clip']
        key = '%s|%d|%s' % (_grade_key(g), self.footage.cached_index(clip, self.time_of(i, at)), clip)
        if key not in self._sigs:
            img, boxes, _ = self.picture(i, at, grade=g)
            self._sigs[key] = self.keynums(img, boxes)
        return self._sigs[key]

    def measure(self, i, version=None, at='mid', rect=None, exact=False, full=False):
        """Numbers for a shot or a rectangle (x, y, w, h: fractions if all <= 1, else pixels of the VIEW_W picture)."""
        img, boxes, info = self.picture(i, at, version, exact=exact)
        out = {'shot': info}
        if rect is not None:
            frac = max(rect) <= 1.0
            H, W = img.shape[:2]
            x, y, w, h = [v * (W if k % 2 == 0 else H) for k, v in enumerate(rect)] if frac else rect
            patch = img[int(y):int(y + max(h, 1)), int(x):int(x + max(w, 1))]
            if patch.size == 0:
                raise ColoristError('the rectangle %s lies outside the %dx%d picture' % (rect, W, H))
            yy, cb, cr = scopes.ycbcr(patch)
            mrgb = patch.reshape(-1, 3).mean(0)
            lab = [float(v) for v in cs.rec709_code_to_lab(mrgb[None])[0]]
            L, C, hh = cs.oklab_to_lch(cs.linear709_to_oklab(cs.bt1886_decode(mrgb[None])))
            out['patch'] = _r({'rect_px': [int(x), int(y), int(w), int(h)], 'rgb_pct': [float(v) * 100 for v in mrgb], 'y_pct': float(yy.mean() * 100),
                               'y_sd_pct': float(yy.std() * 100), 'cb': float(cb.mean()), 'cr': float(cr.mean()),
                               'vector_deg': float(scopes.vector_angle(cb.mean(), cr.mean())), 'chroma': float(math.hypot(cb.mean(), cr.mean())),
                               'lab': lab, 'oklch': [float(L[0]), float(C[0]), float(hh[0])], 'code10': [int(round(64 + 876 * v)) for v in mrgb]}, 4)
            # neutral probe: display-linear log2 R/G, B/G of the patch. Adding it to grade['neutral'] moves the patch
            # towards grey; the tone scale compresses ratios, so this is a first step: re-measure and repeat.
            lin = np.maximum(cs.bt1886_decode(mrgb[None])[0], 1e-6)
            yv = float(yy.mean())
            out['patch']['zone'] = 'shadows' if yv < 0.25 else ('highlights' if yv > 0.7 else 'mids')
            out['patch']['rgb_sd_pct'] = [round(float(v) * 100, 2) for v in patch.reshape(-1, 3).std(0)]
            out['patch']['neutral_delta'] = [round(math.log2(lin[0] / lin[1]), 4), round(math.log2(lin[2] / lin[1]), 4)]
            # measured on C0087 (S4): +0.05/-0.08 in grade['neutral'] moved the display ratios by about 2.0-2.5x as
            # much (tone-scale slope, Rec.709 vs Rec.2020 primaries), so the suggested step is 0.45 x the residual
            out['patch']['neutral_step'] = [round(0.45 * v, 4) for v in out['patch']['neutral_delta']]
            return out
        out['key'] = self.keynums(img, boxes)
        m = scopes.measure_all(img)
        L = m['levels']
        out['levels'] = {'y_pct': {k: L['luma_pct'][k] for k in ('0.1', '1', '5', '50', '95', '99', '99.9')}, 'crush_lt2': L['below_2pct_share'],
                         'clip_gt98': L['above_98pct_share'], 'any_channel_clipped': m['false_colour']['any_channel_clipped_share'],
                         'noise_10bit': {k: v['sigma_10bit'] for k, v in L['noise'].items()}, 'banding': L['banding']['risk']}
        out['zones'] = {b: {k: m['tonal_balance'][b].get(k) for k in ('cb', 'cr', 'a', 'b', 'cast')} for b in ('shadows', 'mids', 'highlights')}
        V = m['vectorscope']
        out['vector'] = {'centre_deg': V['centre_of_mass']['angle_deg'], 'centre_mag': V['centre_of_mass']['magnitude'],
                         'chroma_mean': V['mean_chroma'], 'chroma_p99': V['radius_pct']['p99'], 'skin_line_share': V['skin_line_energy_pm10deg']}
        out['memory'] = {}
        lab = cs.linear709_to_oklab(cs.bt1886_decode(img[::2, ::2].astype(np.float64)))
        Lc, Cc, hc = cs.oklab_to_lch(lab)
        for q in ('sky', 'foliage'):
            mt = cs.qualifier_matte(img[::2, ::2], q)
            share = float(mt.mean())
            if share < 0.01:
                out['memory'][q] = {'share': round(share, 4)}
                continue
            w = mt / mt.sum()
            hh = math.degrees(math.atan2((np.sin(np.radians(hc)) * w).sum(), (np.cos(np.radians(hc)) * w).sum())) % 360
            out['memory'][q] = _r({'share': share, 'oklch_hue': hh, 'chroma': float((Cc * w).sum()), 'L': float((Lc * w).sum())}, 4)
        if full:
            out['scopes'] = m
        return _r(out, 4)

    # ---- changes and history

    def _record(self, cmd, changes, note, target='', edl_changes=None, session_look=None):
        """changes: {gid: (before or None, after or None)}. Applies the 'after' state, logs, clears redo.
        session_look: optional (before, after) of the sequence look, applied and undoable with the rest."""
        changes = {g: (b, a) for g, (b, a) in changes.items() if json.dumps(b, sort_keys=True, default=float) != json.dumps(a, sort_keys=True, default=float)}
        if session_look is not None and session_look[0] == session_look[1]:
            session_look = None
        if not changes and not edl_changes and session_look is None:
            return None
        if session_look is not None:
            self.meta['look'] = copy.deepcopy(session_look[1])
        for gid, (b, a) in changes.items():
            if a is None:
                self.grades.pop(gid, None)
            else:
                self.grades[gid] = a
        for idx, (b, a) in (edl_changes or {}).items():
            self._set_seg_grade(int(idx), a)
        self.meta['seq'] += 1
        e = {'seq': self.meta['seq'], 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'cmd': cmd, 'target': target, 'note': note,
             'grades': {g: [b, a] for g, (b, a) in changes.items()}, 'edl': {str(k): v for k, v in (edl_changes or {}).items()}}
        if session_look is not None:
            e['session_look'] = [session_look[0], session_look[1]]
        self.meta['applied'].append(e['seq'])
        self.meta['undone'] = []
        self._append_history(e)
        self._save()
        return e

    def _set_seg_grade(self, i, gid):
        s = self.segments[i]
        if gid is None or gid == s['clip']:
            s.pop('grade', None)
        else:
            s['grade'] = gid

    def _append_history(self, e):
        with open(os.path.join(self.path, 'history.jsonl'), 'a') as f:
            f.write(json.dumps(e, default=float) + '\n')

    def history(self):
        out = []
        with open(os.path.join(self.path, 'history.jsonl')) as f:
            for line in f:
                if line.strip():
                    out.append(json.loads(line))
        return out

    def _entry(self, seq):
        for e in self.history():
            if e.get('seq') == seq and 'grades' in e:
                return e
        raise ColoristError('history entry %d not found' % seq)

    def undo(self, steps=1):
        done = []
        for _ in range(steps):
            if not self.meta['applied']:
                break
            seq = self.meta['applied'].pop()
            e = self._entry(seq)
            for gid, (b, a) in e['grades'].items():
                if b is None:
                    self.grades.pop(gid, None)
                else:
                    self.grades[gid] = b
            for idx, (b, a) in e.get('edl', {}).items():
                self._set_seg_grade(int(idx), b)
            if 'session_look' in e:
                self.meta['look'] = e['session_look'][0]
            self.meta['undone'].append(seq)
            done.append(e)
            self._append_history({'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'cmd': 'undo', 'of': seq})
        self._save()
        return done

    def redo(self, steps=1):
        done = []
        for _ in range(steps):
            if not self.meta['undone']:
                break
            seq = self.meta['undone'].pop()
            e = self._entry(seq)
            for gid, (b, a) in e['grades'].items():
                if a is None:
                    self.grades.pop(gid, None)
                else:
                    self.grades[gid] = a
            for idx, (b, a) in e.get('edl', {}).items():
                self._set_seg_grade(int(idx), a)
            if 'session_look' in e:
                self.meta['look'] = e['session_look'][1]
            self.meta['applied'].append(seq)
            done.append(e)
            self._append_history({'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'cmd': 'redo', 'of': seq})
        self._save()
        return done

    def _before_after(self, gids, fn):
        """fn(gid, grade) -> new grade; returns {gid: (before, after)}."""
        ch = {}
        for gid in gids:
            b = copy.deepcopy(self.grades[gid])
            ch[gid] = (b, fn(gid, copy.deepcopy(b)))
        return ch

    def _effect(self, idx, changes):
        """Before / after key numbers of the first segment of every changed grade id."""
        rows = []
        seen = set()
        for i in idx:
            gid = self.gid(i)
            if gid in seen or gid not in changes:
                continue
            seen.add(gid)
            b, a = changes[gid]
            rows.append({'n': i + 1, 'gid': gid, 'before': self.shot_keynums(i, grade=self.effective(b)),
                         'after': self.shot_keynums(i, grade=self.effective(a))})
        return rows

    # ---- operations

    def split(self, i, note):
        """Give segment i its own grade id '<clip>@<n>' (a copy of its current grade)."""
        gid_old = self.gid(i)
        gid = '%s@%d' % (self.segments[i]['clip'], i + 1)
        if gid_old == gid:
            return gid
        e = self._record('split', {gid: (self.grades.get(gid), copy.deepcopy(self.grades[gid_old]))}, note, str(i + 1),
                         edl_changes={i: (self.segments[i].get('grade'), gid)})
        return gid if e else gid_old

    def set(self, spec, assigns, note, split=False):
        if not note:
            raise ColoristError('--note is mandatory: say why')
        idx = self.targets(spec)
        if split:
            for i in idx:
                self.split(i, 'split for: ' + note)
        assigns = parse_assignments(assigns) if assigns and isinstance(assigns[0], str) else assigns
        ch = self._before_after(self.gids_of(idx), lambda gid, g: apply_assignments(g, assigns))
        eff = self._effect(idx, ch)
        self._record('set ' + ' '.join('%s%s%s' % (k, {'add': '+=', 'mul': '*=', 'abs': '='}[op], v) for k, op, v in assigns), ch, note, spec)
        warn = []
        for k, op, v in assigns:
            if op == 'abs' and k in ('exposure', 'temp', 'tint'):
                for g, (b, a) in ch.items():
                    d = abs(get_param(a, k) - get_param(b, k))
                    if d > (1.0 if k == 'exposure' else 10.0):
                        warn.append('%s: %s was set ABSOLUTELY (%s -> %s, a change of %.2f); for a relative change write %s=+V or %s+=V'
                                    % (g, k, _fmt(get_param(b, k)), _fmt(get_param(a, k)), d, k, k))
        return {'changed': {g: grade_diff(b, a) for g, (b, a) in ch.items()}, 'effect': eff, 'warnings': warn}

    def secondary(self, spec, action, name, params=None, qualifier=None, note=None):
        """action add | edit | remove. params: hue_shift, chroma_gain, lightness_gain, lightness_offset, strength (and
        qualifier field overrides as 'q.hue=40')."""
        if action != 'show' and not note:
            raise ColoristError('--note is mandatory: say why')
        idx = self.targets(spec)
        params = dict(params or {})
        qover = {k[2:]: v for k, v in params.items() if k.startswith('q.')}
        params = {k: v for k, v in params.items() if not k.startswith('q.')}
        bad = set(params) - set(cs.SECONDARY_DEFAULT) - {'name', 'qualifier'}
        if bad:
            raise ColoristError('unknown secondary parameter(s) %s (known: %s, q.<qualifier field>)' % (sorted(bad), ', '.join(k for k in cs.SECONDARY_DEFAULT if k not in ('name', 'qualifier'))))

        def fn(gid, g):
            secs = copy.deepcopy(g.get('secondaries') or [])
            pos = [k for k, s in enumerate(secs) if s.get('name') == name]
            if action == 'add':
                if pos:
                    raise ColoristError('%s already has a secondary %r: use edit' % (gid, name))
                q = qualifier or name
                if q not in cs.QUALIFIERS:
                    raise ColoristError('unknown qualifier %r (presets: %s)' % (q, ', '.join(cs.QUALIFIERS)))
                qd = dict(cs.QUALIFIERS[q], **qover) if qover else q
                secs.append(dict({'name': name, 'qualifier': qd}, **params))
            elif action == 'edit':
                if not pos:
                    raise ColoristError('%s has no secondary %r' % (gid, name))
                s = secs[pos[0]]
                for k, v in params.items():
                    s[k] = v
                if qover:
                    qd = dict(cs.QUALIFIERS[s['qualifier']] if isinstance(s['qualifier'], str) else s['qualifier'], **qover)
                    s['qualifier'] = qd
            elif action == 'remove':
                if not pos:
                    raise ColoristError('%s has no secondary %r' % (gid, name))
                secs.pop(pos[0])
            g['secondaries'] = secs
            try:
                cs.validate_grade(g)
            except cs.GradeError as e:
                raise ColoristError('invalid secondary: %s' % e)
            return g
        ch = self._before_after(self.gids_of(idx), fn)
        eff = self._effect(idx, ch)
        self._record('secondary %s %s' % (action, name), ch, note, spec)
        return {'changed': {g: grade_diff(b, a) for g, (b, a) in ch.items()}, 'effect': eff}

    def secondary_matte(self, i, name, at='mid', faces=False, exact=False):
        """Matte of the named secondary (or a qualifier preset name) as the engine sees it: on the picture graded
        without this and later secondaries."""
        g = self.grade_of(i)
        secs = g.get('secondaries') or []
        pos = [k for k, s in enumerate(secs) if s.get('name') == name]
        if pos:
            q = secs[pos[0]]['qualifier']
            g = dict(g, secondaries=secs[:pos[0]])
        elif name in cs.QUALIFIERS:
            q = name
        else:
            raise ColoristError('no secondary or qualifier %r' % name)
        img, boxes, info = self.picture(i, at, grade=g, exact=exact)
        win = boxes if faces and boxes else None
        m = cs.qualifier_matte(img, q, window=win)
        return img, m, info

    def copy_grade(self, src, dst_spec, params=None, relative=False, note=None, base='start'):
        """copy: dst params := src params (all engine params when params is None). relative (ripple): dst params +=
        (src now - src in `base`), factors for contrast / saturation."""
        if not note:
            raise ColoristError('--note is mandatory: say why')
        si = self.targets(src)
        if len(set(self.gids_of(si))) != 1:
            raise ColoristError('the source must be one grade, %r selects %s' % (src, self.gids_of(si)))
        sg = self.grades[self.gid(si[0])]
        sb = (self.start_doc if base == 'start' else self.version_doc(base))['grades'].get(self.gid(si[0]), sg)
        keys = params or [k for k in sorted(set(sg) | set(cs.DEFAULT_GRADE)) if k not in cs.META_KEYS and k not in ('gamut', 'gamma', 'version')]
        if relative and not params:
            keys = [k for k in grade_diff(sb, sg)]
        dsts = [g for g in self.gids_of(self.targets(dst_spec)) if g != self.gid(si[0])]

        def fn(gid, g):
            for k in keys:
                if relative:
                    a, b = get_param(sg, k), get_param(sb, k)
                    if isinstance(a, list):
                        cur = get_param(g, k)
                        g[k] = [round(c + x - y, 6) for c, x, y in zip(cur, a, b)]
                    elif isinstance(a, (int, float)) and isinstance(b, (int, float)):
                        cur = get_param(g, k)
                        if k in ('contrast', 'saturation'):
                            g[k] = round(cur * a / b, 6) if b else a
                        else:
                            g[k] = round(cur + a - b, 6)
                    else:
                        g[k] = copy.deepcopy(sg.get(k))
                else:
                    if k in sg:
                        set_param(g, k, copy.deepcopy(get_param(sg, k)))
                    else:
                        g.pop(k, None)
            try:
                cs.validate_grade(g)
            except cs.GradeError as e:
                raise ColoristError('invalid grade for %s: %s' % (gid, e))
            return g
        ch = self._before_after(dsts, fn)
        idx = self.targets(dst_spec)
        eff = self._effect(idx, ch)
        self._record(('ripple' if relative else 'copy') + ' from %s %s' % (src, ','.join(keys)), ch, note, dst_spec)
        return {'keys': keys, 'changed': {g: grade_diff(b, a) for g, (b, a) in ch.items()}, 'effect': eff}

    def match(self, a_spec, b_spec, apply=False, refine=0, note=None, samples=3, force=False):
        """Bring shot B to shot A with shotmatch (signatures over `samples` cached frames of each segment)."""
        ia, ib = self.targets(a_spec), self.targets(b_spec)
        if len(ia) != 1 or len(ib) != 1:
            raise ColoristError('match takes one shot A and one shot B')
        ia, ib = ia[0], ib[0]
        canvas = self.canvas
        sa, sb = self.segments[ia], self.segments[ib]
        # technical match: both shots are measured and solved WITHOUT looks (sequence or per-shot); B's look state
        # (own look, opt-out marker) is carried over unchanged into the result
        gb = self.grades[self.gid(ib)]
        ga_t, gb_t = self.technical(self.grade_of(ia)), self.technical(gb)
        A = sm.measure_shot(self.footage, sa['clip'], sm.segment_times(sa['in_s'], sa['out_s'], samples), ga_t, canvas)[0]
        B, codesB, _, boxesB = sm.measure_shot(self.footage, sb['clip'], sm.segment_times(sb['in_s'], sb['out_s'], samples), gb_t, canvas)
        cmp = sm.compare(A, B, gb_t)
        if refine:
            newg, hist = sm.refine(A, codesB, gb_t, boxesB, steps=refine)
        else:
            newg, hist = sm.apply_moves(gb_t, cmp['moves']), []
        newg = {k: v for k, v in newg.items() if k not in ('look', '_look_off')}
        for k in ('look', '_look_off'):
            if k in gb:
                newg[k] = copy.deepcopy(gb[k])
        moves = [{'text': m['text'], 'advisory': bool(m.get('advisory')), 'deferred': bool(m.get('deferred')),
                  'verdict': m.get('verdict'), 'choice': m.get('choice')} for m in cmp['moves']]
        after = sm.signature_of(codesB, self.technical(newg), boxesB)
        cmp2 = sm.compare(A, after)
        res = {'a': ia + 1, 'b': ib + 1, 'verdict_before': cmp['verdict'], 'score_before': cmp['score'],
               'verdict_after': cmp2['verdict'], 'score_after': cmp2['score'], 'moves': moves,
               'grade_change': grade_diff(gb, newg), 'warnings': cmp['warnings'], 'refine_steps': len(hist),
               'remaining': [k + ' ' + v['verdict'] for k, v in cmp2['attributes'].items() if v['verdict'] != 'matches' and not v['advisory']]}
        # picture: A | B now | B matched
        pa = self.picture(ia)[0]
        pb = self.picture(ib)[0]
        pm = self.picture(ib, grade=self.effective(newg))[0]
        tiles = [label(resize_w(to_u8(pa), 480), '#%d A %s' % (ia + 1, sa['clip'])), label(resize_w(to_u8(pb), 480), '#%d B now' % (ib + 1)),
                 label(resize_w(to_u8(pm), 480), '#%d B matched (%s)' % (ib + 1, 'APPLIED' if apply else 'not applied'))]
        res['picture'] = self.save_picture(grid(tiles, 3), 'match-%d-%d' % (ia + 1, ib + 1))
        if apply and cmp2['score'] > cmp['score'] and not force:
            res['refused'] = 'the suggestion scores worse than the current grade (%.2f > %.2f): not applied (use --force)' % (cmp2['score'], cmp['score'])
            apply = False
        if apply:
            if not note:
                raise ColoristError('--note is mandatory with --apply')
            ch = {self.gid(ib): (copy.deepcopy(gb), newg)}
            res['effect'] = self._effect([ib], ch)
            self._record('match %d->%d%s' % (ia + 1, ib + 1, ' refine %d' % refine if refine else ''), ch, note, str(ib + 1))
            res['applied'] = True
        return _r(res, 4)

    def look_attach(self, spec, name, strength, note):
        if not note:
            raise ColoristError('--note is mandatory: say why')
        import looks
        if name not in (None, '@inherit'):
            looks.load_look(name)   # validates the name
        if spec in (None, 'sequence'):
            before = self.meta.get('look')
            self.meta['look'] = None if name is None else {'name': name, 'strength': strength}
            self.meta['seq'] += 1
            e = {'seq': self.meta['seq'], 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'cmd': 'look sequence', 'target': 'sequence',
                 'note': note, 'grades': {}, 'session_look': [before, self.meta['look']]}
            self.meta['applied'].append(e['seq'])
            self.meta['undone'] = []
            self._append_history(e)
            self._save()
            return {'sequence_look': self.meta['look']}
        idx = self.targets(spec)

        def fn(gid, g):
            g.pop('_look_off', None)
            if name == '@inherit':          # back to following the sequence look
                g.pop('look', None)
            elif name is None:              # explicit opt-out, also of the sequence look
                g['look'] = None
                g['_look_off'] = True
            else:
                g['look'] = {'name': name, 'strength': strength}
            return g
        ch = self._before_after(self.gids_of(idx), fn)
        self._record('look %s' % {None: 'detach', '@inherit': 'inherit'}.get(name, name), ch, note, spec)
        return {'shots': [i + 1 for i in idx], 'changed': {g: grade_diff(self.effective(b), self.effective(a)) for g, (b, a) in ch.items()},
                'effective_look': {g: self.effective(a).get('look') for g, (b, a) in ch.items()}}

    # ---- versions

    def version_doc(self, name):
        p = os.path.join(self.path, 'versions', name + '.json')
        if name == 'start':
            return self.start_doc
        if not os.path.exists(p):
            raise ColoristError('no version %r (have: %s)' % (name, ', '.join(['start'] + self.versions())))
        return _jload(p)

    def versions(self):
        d = os.path.join(self.path, 'versions')
        return sorted(f[:-5] for f in os.listdir(d) if f.endswith('.json')) if os.path.isdir(d) else []

    def version_save(self, name, note=''):
        os.makedirs(os.path.join(self.path, 'versions'), exist_ok=True)
        doc = copy.deepcopy(self.grades_doc)
        doc['colorist'] = {'saved': time.strftime('%Y-%m-%d %H:%M:%S'), 'note': note, 'edl_grades': [s.get('grade') for s in self.segments],
                           'look': self.meta.get('look')}
        _jsave(os.path.join(self.path, 'versions', name + '.json'), doc)
        return os.path.join(self.path, 'versions', name + '.json')

    def version_diff(self, a, b='current'):
        da = self.version_doc(a)['grades']
        db = self.grades if b == 'current' else self.version_doc(b)['grades']
        out = {}
        for gid in sorted(set(da) | set(db)):
            d = grade_diff(da.get(gid, {}), db.get(gid, {}))
            if d:
                out[gid] = d
        return out

    def version_restore(self, name, note=None):
        doc = self.version_doc(name)
        ch = {}
        for gid in set(doc['grades']) | set(self.grades):
            ch[gid] = (copy.deepcopy(self.grades.get(gid)), copy.deepcopy(doc['grades'].get(gid)))
        # segment grade ids (splits) are part of the version; restore them with the grades, undoably
        saved = (doc.get('colorist') or {}).get('edl_grades')
        edl = {}
        if saved is not None and len(saved) == len(self.segments):
            for i, gsav in enumerate(saved):
                cur = self.segments[i].get('grade')
                if cur != gsav:
                    edl[i] = (cur, gsav)
        else:   # 'start' or a foreign file: keep segments only where their grade id exists in the restored grades
            for i, s in enumerate(self.segments):
                if s.get('grade') and s['grade'] not in doc['grades']:
                    edl[i] = (s['grade'], None)
        # the sequence look is part of the version (saved since round 2); versions without the key ('start' = the
        # session's opening state, foreign files) restore to the look the session was opened with: none
        col = doc.get('colorist') or {}
        if 'look' in col:
            lk = (self.meta.get('look'), col.get('look'))
        elif name == 'start':
            lk = (self.meta.get('look'), self.start_look())
        else:
            lk = None
        e = self._record('version restore %s' % name, ch, note or 'restore version %s' % name, 'all', edl_changes=edl, session_look=lk)
        self.check_integrity()
        return {'restored': name, 'grades_changed': 0 if e is None else len(e['grades']), 'segments_changed': sorted(i + 1 for i in edl),
                'sequence_look': self.meta.get('look'), 'look_changed': bool(e and 'session_look' in e)}

    # ---- pictures for the agent

    def view(self, specs, at='mid', version=None, scopes_kind=None, ab=None, vs=None, mode='split', overlay=None,
             size=None, exact=False, cols=None):
        """One picture file for one or several shots. scopes_kind: None | sheet | wave | vector | parade | hist | hue |
        false (scopes.scope_sheet panels). ab: another version name to compare with; vs: another shot; mode split |
        side. overlay: false | clip | matte:<qualifier or secondary name>[:faces]."""
        idx = self.targets(specs)
        tiles = []
        nums = []
        for i in idx:
            img, boxes, info = self.picture(i, at, version, exact=exact)
            ttl = '#%d %s %.1fs %s' % (i + 1, info['clip'], info['t'], version or 'current')
            other = None
            if ab is not None:
                other = self.picture(i, at, ab, exact=exact)[0]
                ttl2 = ab
            elif vs is not None:
                j = self.targets(vs)[0]
                other = self.picture(j, at, version, exact=exact)[0]
                ttl2 = '#%d %s' % (j + 1, self.segments[j]['clip'])
            pic = self._overlay(img, i, at, version, overlay)
            if other is not None:
                po = self._overlay(other, i, at, ab or version, overlay)
                if mode == 'side':
                    h = min(pic.shape[0], po.shape[0])
                    pic = np.concatenate([pic[:h], np.full((h, 4, 3), 0.05, np.float32), po[:h]], 1)
                else:
                    h, w = min(pic.shape[0], po.shape[0]), min(pic.shape[1], po.shape[1])
                    pic = pic[:h, :w].copy()
                    pic[:, w // 2:] = po[:h, w // 2:w]
                    pic[:, w // 2 - 1:w // 2 + 1] = 1.0
                ttl += '  |  ' + ttl2
            if scopes_kind:
                only = {'sheet': None, 'wave': ['picture', 'waveform'], 'vector': ['picture', 'vectorscope'],
                        'parade': ['picture', 'parade'], 'hist': ['picture', 'histograms'], 'hue': ['picture', 'hue'],
                        'false': ['picture', 'falsecolour']}
                if scopes_kind not in only:
                    raise ColoristError('--scopes takes %s' % ', '.join(only))
                sheet, m = scopes.scope_sheet(img if other is None or overlay else pic, title=ttl, only=only[scopes_kind])
                if other is not None or overlay:   # show the comparison / overlay picture, scopes of this shot
                    sheet = Image.fromarray(sheet)
                    p = resize_w(to_u8(pic), 940)
                    sheet.paste(p.crop((0, 0, 940, min(p.height, 560))), (0, 30))
                tile = resize_w(sheet, size or 1000)
            else:
                tile = label(resize_w(to_u8(pic), size or (VIEW_W if len(idx) == 1 else 480)), ttl, 13)
            tiles.append(tile)
            nums.append(dict(n=i + 1, **self.shot_keynums(i, version, at=at)))
        im = tiles[0] if len(tiles) == 1 else grid(tiles, cols or (2 if scopes_kind else 3))
        p = self.save_picture(im, 'view-' + str(specs).replace(',', '_'))
        self._save()
        return {'picture': p, 'size': list(im.size), 'keynums': nums}

    def _overlay(self, img, i, at, version, overlay):
        if not overlay:
            return img
        if overlay == 'false':
            return false_colour(img).astype(np.float32)
        if overlay == 'clip':
            return clip_overlay(img).astype(np.float32)
        if overlay.startswith('matte:'):
            parts = overlay.split(':')
            _, m, _ = self.secondary_matte(i, parts[1], at, faces='faces' in parts[2:])
            return matte_overlay(img, m).astype(np.float32)
        raise ColoristError('--overlay takes false, clip or matte:<name>[:faces]')

    def options_sheet(self, shots, rows, tile_w=380):
        """Look / version options: rows = 'look:<name>@<strength>', 'version:<name>', 'current', 'start'; columns = shots."""
        import looks
        idx = self.targets(shots)
        tiles = []
        if not rows:
            rows = ['current'] + ['look:%s@%g' % (n, s) for n in looks.list_looks() if n != 'neutral' for s in (0.5, 1.0)]
        for r in rows:
            for k, i in enumerate(idx):
                base = self.grades[self.gid(i)]
                if r == 'current':
                    g = self.effective(base)
                elif r == 'start':
                    g = self.grade_of(i, 'start')
                elif r.startswith('version:'):
                    g = self.grade_of(i, r.split(':', 1)[1])
                elif r.startswith('look:'):
                    nm, _, st = r[5:].partition('@')
                    looks.load_look(nm)
                    g = dict(base, look={'name': nm, 'strength': float(st or 1.0)})
                else:
                    raise ColoristError('row %r: use current, start, version:<name> or look:<name>@<strength>' % r)
                img = self.picture(i, grade=g)[0]
                t = resize_w(to_u8(img), tile_w)
                tiles.append(label(t, ('%s  ' % r if k == 0 else '') + '#%d' % (i + 1), 12))
        im = grid(tiles, len(idx))
        p = self.save_picture(im, 'options')
        return {'picture': p, 'rows': rows, 'columns': [i + 1 for i in idx], 'size': list(im.size)}

    def contact(self, spec='all', kind='sheet', version=None, tile_w=None):
        """sheet: the middle frame of every shot; cuts: last frame of each shot next to the first frame of the next;
        skin: the largest face of every shot (skin hue and Y' printed)."""
        idx = self.targets(spec)
        tiles = []
        if kind == 'sheet':
            for i in idx:
                img, _, info = self.picture(i, version=version)
                k = self.shot_keynums(i, version)
                tiles.append(label(resize_w(to_u8(img), tile_w or 380), '#%d %s %s Y50 %.0f' % (i + 1, info['clip'], self.scenes()[i].replace('scene ', 'sc'), k['p50']), 12))
            im = grid(tiles, 4)
        elif kind == 'cuts':
            for i in idx[:-1]:
                j = i + 1
                a = self.picture(i, 'last', version)[0]
                b = self.picture(j, 'first', version)[0]
                h = min(a.shape[0], b.shape[0])
                pair = np.concatenate([a[:h], np.ones((h, 3, 3), np.float32), b[:h]], 1)
                tiles.append(label(resize_w(to_u8(pair), tile_w or 520), 'cut %d|%d' % (i + 1, j + 1), 12))
            if not tiles:
                raise ColoristError('a cut strip needs at least two shots')
            im = grid(tiles, 3)
        elif kind == 'skin':
            for i in idx:
                img, boxes, info = self.picture(i, version=version)
                if not boxes:
                    continue
                x, y, w, h = max(boxes, key=lambda b: b[2] * b[3])
                H, W = img.shape[:2]
                cx, cy, s = (x + w / 2) * W, (y + h / 2) * H, max(w * W, h * H) * 0.8
                crop = Image.fromarray(to_u8(img)).crop((int(cx - s), int(cy - s * 1.2), int(cx + s), int(cy + s * 1.2))).resize((150, 180), Image.BILINEAR)
                k = self.shot_keynums(i, version)
                txt = '#%d %s' % (i + 1, '-' if k['skin_deg'] is None else '%.0f° %+.0f Y%.0f' % (k['skin_deg'], k['skin_dev'], k['skin_y']))
                tiles.append(label(crop, txt, 11))
            if not tiles:
                raise ColoristError('no faces in these shots')
            im = grid(tiles, min(8, len(tiles)))
        else:
            raise ColoristError('compare takes sheet, cuts or skin')
        p = self.save_picture(im, 'compare-' + kind)
        self._save()
        return {'picture': p, 'size': list(im.size), 'shots': [i + 1 for i in idx]}

    # ---- QC

    def check(self, version=None, deep=False):
        """QC table, worst first: jumps at cuts (within a scene), skin outliers, levels, clipping, gamut, banding and
        noise risk. Each row: {severity 0..3, shot / cut, kind, text}."""
        rows = []
        n = len(self.segments)
        k = [self.shot_keynums(i, version) for i in range(n)]
        sc = self.scenes()
        recs = [self.footage.clips[s['clip']] for s in self.segments]
        for i in range(n - 1):
            if sc[i] != sc[i + 1]:
                continue
            a, b = k[i], k[i + 1]
            # anchored on skin when both shots have faces; else whole-frame Y' p50, which compares content as much as
            # grading: those rows are labelled and capped at severity 1 so that anchored findings rank first
            if a.get('skin_y') and b.get('skin_y') and a.get('faces', 0) and b.get('faces', 0):
                dy = math.log2(max(b['skin_y'], 0.5) / max(a['skin_y'], 0.5)) * 2.0
                if abs(dy) > 0.35:
                    rows.append((min(3, abs(dy) / 0.35), 'cut %d|%d' % (i + 1, i + 2), 'exposure jump', 'skin Y\' %.0f -> %.0f %% (~%+.1f st, skin-anchored, approx)' % (a['skin_y'], b['skin_y'], dy)))
            else:
                dy = math.log2(max(b['p50'], 0.5) / max(a['p50'], 0.5)) * 2.0   # Y' ratio x 2 ~ stops in the mids (rough)
                if abs(dy) > 0.5:
                    rows.append((min(1.0, abs(dy) / 1.5), 'cut %d|%d' % (i + 1, i + 2), 'exposure jump?', '(content-sensitive, whole frame) mid Y\' %.0f -> %.0f %% (~%+.1f st); confirm with match or view' % (a['p50'], b['p50'], dy)))
            if a['mid_cb'] is not None and b['mid_cb'] is not None:
                d = math.hypot(b['mid_cb'] - a['mid_cb'], b['mid_cr'] - a['mid_cr'])
                if d > 0.012:
                    ang = scopes.vector_angle(b['mid_cb'] - a['mid_cb'], b['mid_cr'] - a['mid_cr'])
                    rows.append((min(1.0, d / 0.024), 'cut %d|%d' % (i + 1, i + 2), 'balance jump?', '(content-sensitive) mid neutral moves %.3f towards %s' % (d, scopes._cast_name(b['mid_cb'] - a['mid_cb'], b['mid_cr'] - a['mid_cr']) if hasattr(scopes, '_cast_name') else '%.0f°' % ang)))
            if a['chroma'] > 0 and abs(math.log(b['chroma'] / a['chroma'])) > math.log(1.25):
                rows.append((min(1.0, abs(math.log(b['chroma'] / a['chroma'])) / math.log(2.0)), 'cut %d|%d' % (i + 1, i + 2), 'saturation jump?', '(content-sensitive, whole frame) mean chroma %.3f -> %.3f' % (a['chroma'], b['chroma'])))
            if a['skin_deg'] is not None and b['skin_deg'] is not None and abs(((b['skin_deg'] - a['skin_deg'] + 180) % 360) - 180) > 10:
                rows.append((min(1.5, abs(((b['skin_deg'] - a['skin_deg'] + 180) % 360) - 180) / 10), 'cut %d|%d' % (i + 1, i + 2), 'skin jump', '(approx face-box measure) skin %.0f° -> %.0f°; verify with skin.py' % (a['skin_deg'], b['skin_deg'])))
        # skin: against the sequence median and the skin line
        sk = [x['skin_deg'] for x in k if x['skin_deg'] is not None]
        if sk:
            med = float(np.median(sk))
            for i, x in enumerate(k):
                if x['skin_deg'] is None:
                    continue
                d = ((x['skin_deg'] - med + 180) % 360) - 180
                # the harness skin number is an approximate face-box measure (no skin.py masks): it is used only
                # relative to the sequence, with a wide threshold, and never to flag 'off the skin line'
                if abs(d) > 10:
                    rows.append((min(1.5, abs(d) / 10), '#%d' % (i + 1), 'skin outlier?', '(approx) skin %.0f° vs sequence %.0f° (%+.0f); verify with skin.py measure before correcting' % (x['skin_deg'], med, d)))
        for i, x in enumerate(k):
            s = '#%d' % (i + 1)
            if x['clip_pct'] > 0.5:
                rows.append((min(3, x['clip_pct'] / 1.0), s, 'clipping', '%.1f %% of pixels with a channel >= 98 %%' % x['clip_pct']))
            if x['crush_pct'] > 3:
                rows.append((min(3, x['crush_pct'] / 5), s, 'crushed blacks', '%.1f %% below 2 %% Y\'' % x['crush_pct']))
            if x['p1'] > 8:
                rows.append((min(3, x['p1'] / 8), s, 'lifted blacks', 'p1 %.1f %%' % x['p1']))
            if x['p99'] < 60:
                rows.append((1.0, s, 'dull highlights', 'p99 %.0f %%' % x['p99']))
            iso = (recs[i].get('camera_settings_at_start') or {}).get('iso')
            exp = get_param(self.grade_of(i, version), 'exposure')
            if iso and iso >= 6400 and exp > 0.3:
                rows.append((1.5 if iso >= 12800 else 1.0, s, 'noise risk', 'ISO %d pushed %+.1f st' % (iso, exp)))
        # banding / gamut / noise from the full instruments (slower)
        for i in range(n):
            img = self.picture(i, version=version)[0]
            L = scopes.measure_levels(img[::2, ::2])
            if L['banding']['risk'] != 'low':
                rows.append((1.5 if L['banding']['risk'] == 'high' else 0.8, '#%d' % (i + 1), 'banding risk', '%s (indicative)' % L['banding']['risk']))
            sh = L['noise']['shadows']['sigma_10bit']
            if sh is not None and sh > 6:
                rows.append((min(3, sh / 6), '#%d' % (i + 1), 'shadow noise', 'sigma %.1f 10-bit codes' % sh))
            gam = float(((img.min(-1) <= 0.002) & (img.max(-1) - img.min(-1) > 0.1) & (img @ LUMA > 0.02)).mean() * 100)
            if gam > 0.5:
                rows.append((min(3, gam / 1.0), '#%d' % (i + 1), 'gamut edge', '%.1f %% pixels with a channel pinned at 0' % gam))
        if deep:
            res = sm.analyse_sequence({'segments': self.segments}, {g: self.effective(v) for g, v in self.grades.items()}, self.footage, samples=3)
            for c in res['cuts']:
                if c['same_scene'] and c['verdict'] != 'matches':
                    rows.append((min(3, c['score']), 'cut %d|%d' % (c['cut'], c['cut'] + 1), 'shotmatch ' + c['verdict'],
                                 '; '.join(m['text'] for m in c['moves'] if not m['advisory'])[:160]))
        rows.sort(key=lambda r: -r[0])
        self._save()
        return [{'severity': round(r[0], 2), 'where': r[1], 'kind': r[2], 'text': r[3]} for r in rows]

    # ---- bake and report

    def bake(self, out=None, lut_size=65, preview=None, half=True):
        """Write the renderer's grades file (session look merged in) and one .cube per grade id; optionally render a
        preview of the cut (or the segments given in preview, '1,3-4') through render.py."""
        self.check_integrity()
        out = out or os.path.join(self.path, 'bake')
        os.makedirs(os.path.join(out, 'luts'), exist_ok=True)
        doc = copy.deepcopy(self.grades_doc)
        doc['version'] = 2
        doc['grades'] = {g: self.effective(v) for g, v in self.grades.items()}
        gp = os.path.join(out, 'grades.json')
        _jsave(gp, doc)
        ep = os.path.join(out, 'edl.json')
        _jsave(ep, self.edl)
        luts = []
        for gid in self.gids_of(range(len(self.segments))):
            g = {k: v for k, v in doc['grades'][gid].items() if k not in cs.META_KEYS}
            p = os.path.join(out, 'luts', gid.replace('@', '_at_') + '.cube')
            cs.write_cube(p, cs.bake_lut(g, lut_size), lut_size, title=gid, comments=[cs.describe_grade(g)] if hasattr(cs, 'describe_grade') else ())
            luts.append(p)
        res = {'grades': gp, 'edl': ep, 'luts': luts}
        if preview is not None:
            rd = os.path.join(out, 'preview')
            cmd = [PY, os.path.join(HERE, 'render.py'), ep, '--cache', self.meta['cache'], '--grades', gp, '--out', rd, '--no-qc']
            if self.meta.get('squeeze'):
                cmd += ['--squeeze', self.meta['squeeze']]
            if half:
                cmd.append('--half')
            if preview not in ('', 'all'):
                cmd += ['--only', preview]
            t0 = time.time()
            r = subprocess.run(cmd, capture_output=True, text=True)
            res['render'] = {'cmd': ' '.join(cmd), 'returncode': r.returncode, 'seconds': round(time.time() - t0, 1),
                             'tail': (r.stdout + r.stderr).strip().splitlines()[-4:], 'out': rd,
                             'files': sorted(os.path.join(rd, f) for f in os.listdir(rd) if f.endswith(('.mp4', '.mov', '.json', '.jpg', '.png'))) if os.path.isdir(rd) else []}
        return res

    def report(self, out=None, pictures=True):
        self.check_integrity()
        out = out or os.path.join(self.path, 'report')
        os.makedirs(out, exist_ok=True)
        hist = self.history()
        applied = set(self.meta['applied'])
        notes = {}
        for e in hist:
            if e.get('seq') in applied:
                for gid in e.get('grades', {}):
                    notes.setdefault(gid, []).append('%s: %s (%s)' % (e['cmd'], e.get('note', ''), e['time']))
        flags = self.check()
        shots = []
        look0, look1 = self.start_look(), self.meta.get('look')
        for i, s in enumerate(self.segments):
            gid = self.gid(i)
            start = self.effective(self.start_doc['grades'].get(gid) or self.start_doc['grades'].get(s['clip'], {}), look0)
            # compare the grades as rendered, so that a sequence-look change counts as a change of every shot it reaches
            d = grade_diff(start, self.effective(self.grades[gid]))
            row = {'n': i + 1, 'clip': s['clip'], 'grade_id': gid, 'scene': self.scenes()[i], 'changed': d, 'why': notes.get(gid, []),
                   'summary': grade_summary(self.effective(self.grades[gid])), 'before': self.shot_keynums(i, grade=start),
                   'after': self.shot_keynums(i), 'flags': [f for f in flags if f['where'] == '#%d' % (i + 1) or f['where'].startswith('cut') and str(i + 1) in f['where'].split()[1].split('|')]}
            if pictures and (d or look1):
                a = self.picture(i, grade=start)[0]
                b = self.picture(i)[0]
                h = min(a.shape[0], b.shape[0])
                im = label(resize_w(to_u8(np.concatenate([a[:h], np.ones((h, 4, 3), np.float32), b[:h]], 1)), 960), '#%d %s start | now' % (i + 1, s['clip']), 13)
                p = os.path.join(out, 'shot%02d.jpg' % (i + 1))
                im.save(p, quality=85)
                row['picture'] = p
            shots.append(row)
        res = {'session': self.path, 'edl': self.meta['edl_source'], 'start_grades': self.meta['grades_source'], 'look': look1, 'start_look': look0,
               'shots': _r(shots, 4), 'flags': flags, 'changes': len(applied)}
        _jsave(os.path.join(out, 'report.json'), res)
        md = ['# Colour report: %s' % (self.edl.get('title') or os.path.basename(self.path)), '',
              'Session `%s`; starting grades `%s`; %d change(s) applied.' % (self.path, self.meta['grades_source'], len(applied)), '',
              'Sequence look: start %s -> now %s%s.' % (_lookname(look0), _lookname(look1), '' if look0 == look1 else ' (CHANGED: counted on every shot it reaches)'), '']
        for r in shots:
            md.append('## #%d %s (%s, grade %s)' % (r['n'], r['clip'], r['scene'], r['grade_id']))
            if r['changed']:
                md.append('Changed: ' + '; '.join('%s %s -> %s' % (k, _fmt(v[0]), _fmt(v[1])) for k, v in r['changed'].items()))
            else:
                md.append('Unchanged from the starting grade.')
            for w in r['why']:
                md.append('- ' + w)
            b, a = r['before'], r['after']
            md.append('')
            md.append('Y\' p1/p50/p99 %.1f/%.1f/%.1f -> %.1f/%.1f/%.1f %%; chroma %.3f -> %.3f%s' % (
                b['p1'], b['p50'], b['p99'], a['p1'], a['p50'], a['p99'], b['chroma'], a['chroma'],
                '' if a['skin_deg'] is None else '; skin %.0f° -> %.0f°' % (b['skin_deg'], a['skin_deg'])))
            if r.get('picture'):
                md.append('')
                md.append('![#%d](%s)' % (r['n'], os.path.basename(r['picture'])))
            if r['flags']:
                md.append('')
                md.append('Remaining flags: ' + '; '.join('%s %s (%s)' % (f['where'], f['kind'], f['text']) for f in r['flags']))
            md.append('')
        with open(os.path.join(out, 'REPORT.md'), 'w') as f:
            f.write('\n'.join(md) + '\n')
        return {'markdown': os.path.join(out, 'REPORT.md'), 'json': os.path.join(out, 'report.json'), 'shots_changed': sum(1 for r in shots if r['changed']),
                'flags': len(flags), 'start_look': look0, 'look': look1}

    # ---- status

    def status(self):
        self.check_integrity()
        rows = []
        sc = self.scenes()
        for i, s in enumerate(self.segments):
            gid = self.gid(i)
            g = self.grades[gid]
            start = self.start_doc['grades'].get(gid)
            touched = start is None or bool(grade_diff(start, g))
            flags = []
            try:
                flags = list(cs.prepare_grade({k: v for k, v in g.items() if k not in cs.META_KEYS}).warnings)
            except Exception as e:   # noqa: BLE001
                flags = ['engine: %s' % e]
            rows.append({'n': i + 1, 'clip': s['clip'], 'in': s['in_s'], 'out': s['out_s'], 'scene': sc[i], 'grade': gid,
                         'touched': touched, 'flags': flags + [n for n in (g.get('notes') or []) if 'flag' in n.lower() or 'warn' in n.lower()],
                         'summary': grade_summary(self.effective(g))})
        return {'title': self.edl.get('title', ''), 'look': self.meta.get('look'), 'shots': rows,
                'history': {'applied': len(self.meta['applied']), 'undone': len(self.meta['undone'])}, 'versions': self.versions()}


def _lookname(lk):
    return '%s@%g' % (lk['name'], lk.get('strength', 1.0)) if lk else 'none'


def _fmt(v):
    if isinstance(v, float):
        return '%.4g' % v
    if isinstance(v, list):
        return '[' + ','.join(_fmt(x) for x in v) + ']'
    if isinstance(v, dict):
        return json.dumps(_r(v, 3), separators=(',', ':'))
    return str(v)


# ---------------------------------------------------------------------------------------------------------------------
# command line (formatting only)


def _kn(k):
    s = 'Y\' %4.1f/%4.1f/%4.1f clip %.1f%% crush %.1f%% mid %s chroma %.3f' % (
        k['p1'], k['p50'], k['p99'], k['clip_pct'], k['crush_pct'],
        '-' if k['mid_cb'] is None else 'Cb%+.3f Cr%+.3f' % (k['mid_cb'], k['mid_cr']), k['chroma'])
    if k.get('skin_deg') is not None:
        s += ' skin~ %.0f°(%+.0f) Y%.0f' % (k['skin_deg'], k['skin_dev'], k['skin_y'])
    return s


def _print_effect(res):
    for g, d in res.get('changed', {}).items():
        print('%s: %s' % (g, '; '.join('%s %s->%s' % (k, _fmt(v[0]), _fmt(v[1])) for k, v in d.items()) or 'no change'))
    for r in res.get('effect', []):
        print('#%d before %s' % (r['n'], _kn(r['before'])))
        print('#%d after  %s' % (r['n'], _kn(r['after'])))


def _rect(s):
    if s is None:
        return None
    v = [float(x) for x in s.split(',')]
    if len(v) != 4:
        raise ColoristError('--rect takes x,y,w,h')
    return v


def _kv(tokens):
    out = {}
    for t in tokens:
        if '=' not in t:
            raise ColoristError('expected key=value, got %r' % t)
        k, v = t.split('=', 1)
        try:
            out[k] = float(v)
        except ValueError:
            out[k] = v
    return out


def build_parser():
    ap = argparse.ArgumentParser(prog='colorist.py', description='AI colourist harness (see COLORIST.md)')
    ap.add_argument('-s', '--session', default=os.environ.get('COLORIST_SESSION'), help='session directory (or $COLORIST_SESSION)')
    sp = ap.add_subparsers(dest='cmd', required=True)
    p = sp.add_parser('open', help='create a session')
    p.add_argument('dir')
    p.add_argument('--edl', required=True)
    p.add_argument('--grades', required=True)
    p.add_argument('--cache', default=DEFAULT_CACHE)
    p.add_argument('--squeeze', default=DEFAULT_SQUEEZE)
    p.add_argument('--vision', default=DEFAULT_VISION)
    p.add_argument('--force', action='store_true')
    sp.add_parser('status', help='per shot: clip, segment, scene, flags, touched, grade summary')
    p = sp.add_parser('view', help='picture(s) of shots, optional scopes / A-B / overlays')
    p.add_argument('shots')
    p.add_argument('--at', default='mid', help='mid | first | last | seconds into the segment')
    p.add_argument('--version', default=None, help='current (default), start or a saved version')
    p.add_argument('--scopes', nargs='?', const='sheet', default=None, metavar='KIND',
                   help='sheet (default when given bare) | wave | vector | parade | hist | hue | false')
    p.add_argument('--ab', default=None, help='compare with this version (split screen: left = shown version, right = this)')
    p.add_argument('--vs', default=None, help='compare with another shot')
    p.add_argument('--mode', default='split', choices=('split', 'side'))
    p.add_argument('--overlay', default=None, help='false | clip | matte:<skin|sky|foliage|secondary name>[:faces]')
    p.add_argument('--size', type=int, default=None)
    p.add_argument('--cols', type=int, default=None)
    p.add_argument('--exact', action='store_true', help='decode the camera original at this time (slower, cached)')
    p = sp.add_parser('measure', help='numbers only')
    p.add_argument('shots')
    p.add_argument('--at', default='mid')
    p.add_argument('--version', default=None)
    p.add_argument('--rect', default=None, help='x,y,w,h (fractions if all <= 1, else pixels of the 960-px picture)')
    p.add_argument('--exact', action='store_true')
    p.add_argument('--json', action='store_true')
    p = sp.add_parser('set', help='change grade parameters')
    p.add_argument('shots')
    p.add_argument('assign', nargs='+')
    p.add_argument('--note', required=True)
    p.add_argument('--split', action='store_true', help='give each targeted segment its own grade id first (<clip>@<n>)')
    p = sp.add_parser('secondary', help='add / edit / remove / show a qualified correction')
    p.add_argument('action', choices=('add', 'edit', 'remove', 'show'))
    p.add_argument('shots')
    p.add_argument('name')
    p.add_argument('params', nargs='*', help='hue_shift=.. chroma_gain=.. lightness_gain=.. lightness_offset=.. strength=.. q.<field>=..')
    p.add_argument('--qualifier', default=None, help='preset for add (default: the name): skin | sky | foliage')
    p.add_argument('--note', default=None)
    p.add_argument('--faces', action='store_true', help='show: multiply the matte by the face boxes')
    p.add_argument('--exact', action='store_true', help='show: on the camera original (cleaner matte than the 8-bit cache)')
    for nm in ('copy', 'ripple'):
        p = sp.add_parser(nm, help='%s a grade (or --params) from one shot to others' % ('copy' if nm == 'copy' else 'ripple the change of'))
        p.add_argument('src')
        p.add_argument('dst')
        p.add_argument('--params', default=None, help='comma-separated engine parameters (default: all / all changed)')
        p.add_argument('--note', required=True)
        if nm == 'ripple':
            p.add_argument('--base', default='start', help='version the source change is measured against (default start)')
    p = sp.add_parser('match', help='bring shot B to shot A')
    p.add_argument('a')
    p.add_argument('b')
    p.add_argument('--apply', action='store_true')
    p.add_argument('--refine', type=int, default=0)
    p.add_argument('--force', action='store_true', help='apply even when the suggestion scores worse')
    p.add_argument('--note', default=None)
    p = sp.add_parser('look', help='attach / detach looks, options sheet')
    p.add_argument('action', choices=('attach', 'detach', 'inherit', 'options', 'list'))
    p.add_argument('name', nargs='?', help='attach: the look name. detach / inherit: the shots (same as --to)')
    p.add_argument('--to', default=None, help='shots, or "sequence" for the session look (attach / detach default: sequence)')
    p.add_argument('--strength', type=float, default=1.0)
    p.add_argument('--shots', default=None, help='options: columns (default: up to 6 shots spread over the cut)')
    p.add_argument('--rows', default=None, help='options: comma list of current, start, version:<v>, look:<name>@<s>')
    p.add_argument('--note', default=None)
    p = sp.add_parser('compare', help='contact sheet, cut strip, skin strip')
    p.add_argument('kind', choices=('sheet', 'cuts', 'skin'))
    p.add_argument('shots', nargs='?', default='all')
    p.add_argument('--version', default=None)
    p = sp.add_parser('check', help='QC table, worst first')
    p.add_argument('--version', default=None)
    p.add_argument('--deep', action='store_true', help='add shotmatch cut analysis (slower)')
    p.add_argument('--all', action='store_true', help='print every row (default: the worst 15)')
    p = sp.add_parser('version', help='save / list / diff / restore')
    p.add_argument('action', choices=('save', 'list', 'diff', 'restore'))
    p.add_argument('name', nargs='?')
    p.add_argument('other', nargs='?', default='current')
    p.add_argument('--note', default='')
    for nm in ('undo', 'redo'):
        p = sp.add_parser(nm)
        p.add_argument('n', nargs='?', type=int, default=1)
    p = sp.add_parser('history', help='the applied changes')
    p = sp.add_parser('bake', help='LUTs + grades for the renderer; optional preview render')
    p.add_argument('--out', default=None)
    p.add_argument('--lut-size', type=int, default=65)
    p.add_argument('--preview', default=None, nargs='?', const='all', help='render a half-resolution preview (all or "1,3-4")')
    p.add_argument('--full', action='store_true', help='preview at full resolution')
    p = sp.add_parser('report', help='Markdown + JSON report')
    p.add_argument('--out', default=None)
    p.add_argument('--no-pictures', action='store_true')
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        return run(a)
    except (ColoristError, cs.GradeError) as e:
        print('error: %s' % e, file=sys.stderr)
        return 2


def run(a):
    t0 = time.perf_counter()
    if a.cmd == 'open':
        s = Session.create(a.dir, a.edl, a.grades, a.cache, a.squeeze, a.vision, force=a.force)
        print('session %s: %d shots, %d grades, canvas %.3f' % (s.path, len(s.segments), len(s.grades), s.canvas))
        print('next: export COLORIST_SESSION=%s; colorist.py status' % s.path)
        return 0
    if not a.session:
        raise ColoristError('no session: pass -s DIR or set COLORIST_SESSION')
    s = Session(a.session)
    if a.cmd == 'status':
        st = s.status()
        print('%s | look %s | %d changes (%d undone) | versions: %s' % (st['title'], st['look'] or '-', st['history']['applied'], st['history']['undone'], ','.join(st['versions']) or '-'))
        for r in st['shots']:
            print('#%-2d %s %5.1f-%5.1f %-8s %-10s %s %s%s' % (r['n'], r['clip'], r['in'], r['out'], r['scene'], r['grade'], '*' if r['touched'] else ' ',
                                                         r['summary'], ('  !' + ' | '.join(r['flags'])[:100]) if r['flags'] else ''))
    elif a.cmd == 'view':
        r = s.view(a.shots, a.at, a.version, a.scopes, a.ab, a.vs, a.mode, a.overlay, a.size, a.exact, a.cols)
        print(r['picture'], '%dx%d' % tuple(r['size']))
        for k in r['keynums']:
            print('#%d %s' % (k['n'], _kn(k)))
    elif a.cmd == 'measure':
        for i in s.targets(a.shots):
            m = s.measure(i, a.version, a.at, _rect(a.rect), a.exact)
            if a.json:
                print(json.dumps(m, separators=(',', ':')))
                continue
            sh = m['shot']
            if 'patch' in m:
                p = m['patch']
                print('#%d %s %.1fs patch %s: RGB %.1f/%.1f/%.1f %% Y\' %.1f±%.1f %% Cb%+.4f Cr%+.4f %.0f° c%.3f Lab %.1f,%+.1f,%+.1f OkLCh %.3f,%.3f,%.0f° 10bit %s' % (
                    sh['n'], sh['clip'], sh['t'], p['rect_px'], *p['rgb_pct'], p['y_pct'], p['y_sd_pct'], p['cb'], p['cr'], p['vector_deg'], p['chroma'],
                    *p['lab'], *p['oklch'], p['code10']))
                print('  zone %s  RGB sd %s %%  neutral_delta (display log2 R/G,B/G) %+.4f,%+.4f  step toward grey: set %s neutral+=%+.4f,%+.4f --note ..., re-measure, repeat' % (
                    p['zone'], '/'.join('%.1f' % v for v in p['rgb_sd_pct']), *p['neutral_delta'], sh['n'], *p['neutral_step']))
                continue
            L, Z, V, M = m['levels'], m['zones'], m['vector'], m['memory']
            print('#%d %s %.1fs  %s' % (sh['n'], sh['clip'], sh['t'], _kn(m['key'])))
            print('  levels Y%% %s  clip>98 %.2f%% anyCh %.2f%% crush<2 %.2f%%  noise sh/mid %s/%s  banding %s' % (
                ' '.join('%s:%.1f' % (k, v) for k, v in L['y_pct'].items()), L['clip_gt98'] * 100, L['any_channel_clipped'] * 100, L['crush_lt2'] * 100,
                _fmt(L['noise_10bit']['shadows']), _fmt(L['noise_10bit']['mids']), L['banding']))
            print('  zones ' + '  '.join('%s %s' % (b[:3], '-' if z['cb'] is None else 'Cb%+.3f Cr%+.3f a%+.1f b%+.1f %s' % (z['cb'], z['cr'], z['a'], z['b'], (z['cast'] or '').split(' (')[0])) for b, z in Z.items()))
            print('  vector centre %.0f° |%.3f| chroma mean %.3f p99 %.3f skin-line share %.0f%%' % (V['centre_deg'], V['centre_mag'], V['chroma_mean'], V['chroma_p99'], V['skin_line_share'] * 100))
            print('  memory ' + '  '.join('%s %s' % (q, 'share %.0f%%' % (v['share'] * 100) + ('' if 'oklch_hue' not in v else ' hue %.0f° C %.3f L %.2f' % (v['oklch_hue'], v['chroma'], v['L']))) for q, v in M.items()))
    elif a.cmd == 'set':
        r = s.set(a.shots, a.assign, a.note, a.split)
        _print_effect(r)
        for w in r.get('warnings', []):
            print('warning: ' + w)
    elif a.cmd == 'secondary':
        if a.action == 'show':
            i = s.targets(a.shots)[0]
            img, m, info = s.secondary_matte(i, a.name, faces=a.faces, exact=a.exact)
            pic = np.concatenate([img, np.ones((img.shape[0], 4, 3), np.float32), matte_overlay(img, m).astype(np.float32)], 1)
            p = s.save_picture(label(resize_w(to_u8(pic), 1200), '#%d %s matte %s%s: mean %.1f%%' % (i + 1, info['clip'], a.name, ' x faces' if a.faces else '', m.mean() * 100), 13), 'matte-%s' % a.name)
            print(p)
            print('matte share %.1f %%  (>0.5: %.1f %%)' % (m.mean() * 100, (m > 0.5).mean() * 100))
        else:
            r = s.secondary(a.shots, a.action, a.name, _kv(a.params), a.qualifier, a.note)
            _print_effect(r)
    elif a.cmd in ('copy', 'ripple'):
        r = s.copy_grade(a.src, a.dst, a.params.split(',') if a.params else None, a.cmd == 'ripple', a.note, getattr(a, 'base', 'start'))
        print('params: %s' % ','.join(r['keys']))
        _print_effect(r)
    elif a.cmd == 'match':
        r = s.match(a.a, a.b, a.apply, a.refine, a.note, force=a.force)
        print(r['picture'])
        print('#%d -> #%d: %s (score %.2f) -> %s (score %.2f)%s' % (r['a'], r['b'], r['verdict_before'], r['score_before'], r['verdict_after'], r['score_after'], '  APPLIED' if r.get('applied') else '  (not applied: --apply --note ...)'))
        if r.get('refused'):
            print('  REFUSED: ' + r['refused'])
        print('  first-order moves:')
        for m in r['moves']:
            print('  %s%s %s' % ('(advisory) ' if m['advisory'] else '', '(deferred) ' if m['deferred'] else '', m['text']))
        print('  grade: ' + ('; '.join('%s %s->%s' % (k, _fmt(v[0]), _fmt(v[1])) for k, v in r['grade_change'].items()) or 'no change'))
        if r['remaining']:
            print('  remaining: ' + ', '.join(r['remaining']))
        for w in r['warnings']:
            print('  warning: ' + w)
        _print_effect(r)
    elif a.cmd == 'look':
        import looks
        if a.action == 'list':
            print(' '.join(looks.list_looks()))
        elif a.action in ('attach', 'detach', 'inherit'):
            if a.action == 'attach':
                if not a.name:
                    raise ColoristError('look attach NAME [--to SHOTS]')
                to, name = a.to or 'sequence', a.name
            else:   # detach / inherit: a positional argument is the target, never a look name
                if a.name and a.to and a.name != a.to:
                    raise ColoristError('look %s takes the shots once: positional or --to, not both' % a.action)
                to = a.name or a.to or ('sequence' if a.action == 'detach' else None)
                if to is None or (a.action == 'inherit' and to == 'sequence'):
                    raise ColoristError('look inherit SHOTS: which shots should follow the sequence look again?')
                name = None if a.action == 'detach' else '@inherit'
            r = s.look_attach(to, name, a.strength, a.note)
            if 'sequence_look' in r:
                print('sequence look: %s' % (r['sequence_look'] and '%s@%g' % (r['sequence_look']['name'], r['sequence_look']['strength']) or 'none (detached)'))
            else:
                for g, lk in r['effective_look'].items():
                    print('%s: look now %s' % (g, '%s@%g' % (lk['name'], lk.get('strength', 1.0)) if lk else 'none' + (' (opted out of the sequence look)' if s.meta.get('look') else '')))
        else:
            shots = a.shots
            if not shots:
                n = len(s.segments)
                shots = ','.join(str(int(round(k * (n - 1) / 5)) + 1) for k in range(min(6, n)))
            r = s.options_sheet(shots, a.rows.split(',') if a.rows else None)
            print(r['picture'], '%dx%d' % tuple(r['size']), 'rows: ' + ' | '.join(r['rows']))
    elif a.cmd == 'compare':
        r = s.contact(a.shots, a.kind, a.version)
        print(r['picture'], '%dx%d' % tuple(r['size']))
    elif a.cmd == 'check':
        rows = s.check(a.version, a.deep)
        print('%d issue(s)' % len(rows))
        for r in rows if a.all else rows[:15]:
            print('%4.1f %-10s %-16s %s' % (r['severity'], r['where'], r['kind'], r['text']))
    elif a.cmd == 'version':
        if a.action == 'save':
            if not a.name:
                raise ColoristError('version save NAME')
            print(s.version_save(a.name, a.note))
        elif a.action == 'list':
            print(' '.join(['start'] + s.versions()))
        elif a.action == 'diff':
            d = s.version_diff(a.name or 'start', a.other)
            for gid, dd in d.items():
                print('%s: %s' % (gid, '; '.join('%s %s->%s' % (k, _fmt(v[0]), _fmt(v[1])) for k, v in dd.items())))
            if not d:
                print('no difference')
        else:
            print(json.dumps(s.version_restore(a.name, a.note or None)))
    elif a.cmd in ('undo', 'redo'):
        done = (s.undo if a.cmd == 'undo' else s.redo)(a.n)
        for e in done:
            print('%s #%d %s [%s] %s' % (a.cmd, e['seq'], e['cmd'], e.get('target', ''), e.get('note', '')))
        if not done:
            print('nothing to %s' % a.cmd)
    elif a.cmd == 'history':
        applied = set(s.meta['applied'])
        for e in s.history():
            if 'seq' in e:
                print('%s #%d %s %s [%s] %s: %s' % ('+' if e['seq'] in applied else '-', e['seq'], e['time'], e['cmd'], e.get('target', ''),
                                                  ','.join(e.get('grades', {})), e.get('note', '')))
    elif a.cmd == 'bake':
        r = s.bake(a.out, a.lut_size, a.preview, not a.full)
        print('grades %s\nedl %s\n%d LUTs in %s' % (r['grades'], r['edl'], len(r['luts']), os.path.dirname(r['luts'][0]) if r['luts'] else '-'))
        if 'render' in r:
            print('render rc %d in %.0f s: %s' % (r['render']['returncode'], r['render']['seconds'], ' | '.join(r['render']['tail'])))
            for f in r['render']['files']:
                print(f)
    elif a.cmd == 'report':
        r = s.report(a.out, not a.no_pictures)
        print('%s\n%s\n%d shot(s) changed, %d flag(s)' % (r['markdown'], r['json'], r['shots_changed'], r['flags']))
    print('(%.2f s)' % (time.perf_counter() - t0), file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
