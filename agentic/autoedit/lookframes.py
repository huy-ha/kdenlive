#!/usr/bin/env python3
"""Informative frames for comparing looks, and their full-quality originals.

pick(root, shoot=, scene=, clips=, n=5)
    From what footage arrival already cached (library.json and the one-per-second log frames, 960 px JPEG), choose a
    small set of frames (default 5, at most 9) that together tell the truth about a look: a close skin shot (skin by
    measured pixel colour only, never by who it is), a wide shot, the brightest and the darkest moment, the most
    colourful / mixed-light moment, and for a long take whose light changes its start, middle and end. Only sharp
    frames are eligible. No video decode: the JPEGs are read at 1/8 scale (JPEG draft), at most BUDGET of them, and
    the per-frame measures are kept in DIR/lookframes/measures.json so the second call reads no image at all.

full(root, picks, jobs=4)
    Decodes the EXACT frame of each pick from the camera original at full resolution (VideoToolbox first, software
    fallback), once, in parallel, into a content-addressed cache inside the film's data (DIR/lookframes/full/,
    16-bit PNG, still log-encoded, bounded to CACHE_BYTES; oldest first out). Every grading idea afterwards is only
    a LUT on this frame.

describe(root, req)
    For the compare view: each grading idea (option) measured on the picked frames against the technical base, and two
    short lines per option: how it FEELS (one sentence a filmmaker would say) and what is TECHNICALLY different
    (contrast, blacks, whites, saturation, balance, glow, grain); plus the recommended option and why. Uses the small
    cached frames (1/4 scale) and 17-point tables of the same grade the view shows: well under a second.

CLI:  lookframes.py pick DIR [--shoot ID] [--scene ID] [--clips a,b] [--n 5]
      lookframes.py full DIR PICKS.json            (PICKS.json = the output of pick; - reads it from stdin)
      lookframes.py describe DIR REQ.json          (REQ = {frames, options}; - reads it from stdin)
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

MAX_N = 9
BUDGET = 480                     # frames read per call at most (draft decode ~0.5 ms each)
CACHE_BYTES = 2 << 30            # full-quality cache bound
SHARP_KEEP = 0.6                 # a frame is "sharp" when >= 60 % of its clip's best sharpness
LONG_TAKE_S = 40.0
MEASURE_VERSION = 2


def _load(root):
    with open(os.path.join(root, 'library.json')) as f:
        return json.load(f)


def _members(lib, shoot=None, scene=None, clips=None):
    if clips:
        return list(clips)
    out = []
    shoots = (lib.get('groups') or {}).get('shoots', [])
    want = (shoot or '').strip().lower()
    if want.endswith(' shoot'):
        want = want[:-6].strip()
    exact = [s for s in shoots if want and (s.get('id', '').lower() == want or (s.get('title') or '').lower() == want)]
    # "the piano shoot": a shoot whose title contains the words asked for, when no id or title is exactly it
    near = exact or [s for s in shoots if want and want in (s.get('title') or '').lower()]
    for s in shoots:
        if scene:
            for sc in s.get('scenes') or []:
                if sc.get('id') == scene:
                    out += sc.get('clips', [])
        elif shoot is None or s in near:
            out += s.get('clips', [])
    if not out and shoot is None and scene is None:
        out = [c['id'] for c in lib.get('clips', [])]
    return out


def _skin_mask(rgb):
    """Skin-coloured pixels by measured colour only (a hue / saturation band, red >= green >= blue, that holds across skin tones).
    The band starts at low saturation because the log frames are flat."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    sat = (mx - mn) / np.maximum(mx, 1e-4)
    hue = (g - b) / np.maximum(mx - mn, 1e-4) * 60.0          # degrees when red is the largest channel
    return (r >= g) & (g >= b) & (hue > 8) & (hue < 45) & (sat > 0.08) & (sat < 0.6) & (mx > 0.2) & (mx < 0.97)


def _measure(path):
    from PIL import Image
    with Image.open(path) as im:
        im.draft('RGB', (im.width // 8, im.height // 8))
        a = np.asarray(im.convert('RGB'), dtype=np.float32) / 255.0
    y = a @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    gx, gy = np.diff(y, axis=1)[:-1], np.diff(y, axis=0)[:, :-1]
    sharp = float(np.mean(gx * gx + gy * gy)) * 1e3
    mx, mn = a.max(-1), a.min(-1)
    sat = (mx - mn)
    skin = _skin_mask(a)
    # mixed light: spread of the chroma direction of the brighter half (warm and cool sources at once)
    br = y > np.percentile(y, 50)
    cr, cb = (a[..., 0] - y)[br], (a[..., 2] - y)[br]
    mixed = float(np.std(cr - cb)) if br.any() else 0.0
    # a close shot: one large connected-ish skin area near the centre; a wide shot: detail spread everywhere
    h, w = y.shape
    centre = skin[h // 5: 4 * h // 5, w // 5: 4 * w // 5]
    edges = np.hypot(np.pad(gx, ((0, 1), (0, 1))), np.pad(gy, ((0, 1), (0, 1))))
    cells = edges[: h // 4 * 4, : w // 4 * 4].reshape(4, h // 4, 4, w // 4).mean((1, 3))
    return {'luma': round(float(y.mean()), 4), 'p95': round(float(np.percentile(y, 95)), 4),
            'p5': round(float(np.percentile(y, 5)), 4), 'sat': round(float(sat.mean()), 4),
            'sat_p95': round(float(np.percentile(sat, 95)), 4), 'mixed': round(mixed, 4),
            'skin': round(float(skin.mean()), 4), 'skin_centre': round(float(centre.mean()), 4),
            'detail_spread': round(float((cells > np.median(edges) * 0.8).mean()), 3), 'sharp': round(sharp, 4)}


def _cache_path(root):
    return os.path.join(root, 'lookframes', 'measures.json')


def measures(root, lib, ids, budget=BUDGET):
    """{clip: [(time_s, frame_path, measures)]}, read through a sidecar cache."""
    cp = _cache_path(root)
    try:
        with open(cp) as f:
            cache = json.load(f)
        if cache.get('v') != MEASURE_VERSION:
            cache = {'v': MEASURE_VERSION, 'frames': {}}
    except (OSError, ValueError):
        cache = {'v': MEASURE_VERSION, 'frames': {}}
    clips = {c['id']: c for c in lib.get('clips', [])}
    todo, out = [], {}
    total = sum(((clips.get(i) or {}).get('frames') or {}).get('count', 0) for i in ids) or 1
    stride = max(1, int(np.ceil(total / float(budget))))
    for cid in ids:
        c = clips.get(cid)
        fr = (c or {}).get('frames') or {}
        if not fr.get('count'):
            continue
        d = os.path.join(root, fr['dir'])
        names = sorted(n for n in os.listdir(d) if n.endswith('.jpg')) if os.path.isdir(d) else []
        times = fr.get('times') or [i * fr.get('step_s', 1) for i in range(len(names))]
        idx = list(range(0, len(names), stride))
        if len(names) > 1 and idx[-1] != len(names) - 1:
            idx.append(len(names) - 1)
        rows = out.setdefault(cid, [])
        for i in idx:
            p = os.path.join(d, names[i])
            key = os.path.join(fr['dir'], names[i])
            m = cache['frames'].get(key)
            rows.append([times[i] if i < len(times) else i, p, m, key])
            if m is None:
                todo.append(rows[-1])
    if todo:
        with ThreadPoolExecutor(8) as ex:
            for row, m in zip(todo, ex.map(lambda r: _measure(r[1]), todo)):
                row[2] = m
                cache['frames'][row[3]] = m
        os.makedirs(os.path.dirname(cp), exist_ok=True)
        tmp = '%s.%d.tmp' % (cp, os.getpid())   # several looks.author processes may measure at once
        with open(tmp, 'w') as f:
            json.dump(cache, f)
        os.replace(tmp, cp)
    return {k: [(t, p, m) for t, p, m, _ in v] for k, v in out.items()}


def pick(root, shoot=None, scene=None, clips=None, n=5):
    t0 = time.time()
    n = max(1, min(MAX_N, int(n)))
    lib = _load(root)
    ids = _members(lib, shoot, scene, clips)
    meas = measures(root, lib, ids)
    cands = []
    for cid, rows in meas.items():
        best = max((m['sharp'] for _, _, m in rows), default=0) or 1e-9
        for t, p, m in rows:
            if m['sharp'] >= SHARP_KEEP * best:
                cands.append({'clip': cid, 'time_s': t, 'small': p, 'm': m})
    if not cands:
        return {'frames': [], 'clips': ids, 'seconds': round(time.time() - t0, 3), 'note': 'no cached frames yet'}
    chosen, used = [], set()

    def take(role, key, why, reverse=True, ok=lambda c: True):
        pool = [c for c in cands if ok(c) and (c['clip'], c['time_s']) not in used]
        # prefer a clip not yet shown: the set should span the footage
        shown = {c['clip'] for c in chosen}
        fresh = [c for c in pool if c['clip'] not in shown] or pool
        if not fresh:
            return
        c = (max if reverse else min)(fresh, key=key)
        used.add((c['clip'], c['time_s']))
        chosen.append(dict(c, role=role, why=why))

    take('skin', lambda c: c['m']['skin_centre'] * 2 + c['m']['skin'], 'skin tones up close',
         ok=lambda c: c['m']['skin_centre'] > 0.04)
    take('wide', lambda c: c['m']['detail_spread'] - c['m']['skin_centre'], 'a wide view of the place')
    take('bright', lambda c: c['m']['p95'] + c['m']['luma'], 'the brightest moment: how the highlights roll off')
    take('dark', lambda c: c['m']['luma'] + c['m']['p5'], 'the darkest moment: what happens to the shadows', reverse=False)
    take('colour', lambda c: c['m']['sat_p95'] + 2 * c['m']['mixed'], 'the most colourful, mixed light')
    # long takes whose light changes: start, middle and end
    clips_by_id = {c['id']: c for c in lib.get('clips', [])}
    for cid, rows in meas.items():
        if len(chosen) >= n + 3:
            break
        dur = ((clips_by_id.get(cid) or {}).get('facts') or {}).get('duration_s', 0)
        lum = [m['luma'] for _, _, m in rows]
        if dur >= LONG_TAKE_S and lum and (max(lum) - min(lum)) > 0.08:
            for role, pos in (('start', 0.05), ('middle', 0.5), ('end', 0.95)):
                target = pos * dur
                take(role, lambda c, target=target: -abs(c['time_s'] - target), 'the light changes: the take\'s ' + role,
                     ok=lambda c, cid=cid: c['clip'] == cid)
    out = chosen[:n]
    # fill up to n with the most different remaining frames (by luma / saturation)
    while len(out) < n:
        pool = [c for c in cands if (c['clip'], c['time_s']) not in used]
        if not pool:
            break
        def dist(c):
            return min(abs(c['m']['luma'] - o['m']['luma']) + abs(c['m']['sat'] - o['m']['sat']) for o in out) if out else 0
        c = max(pool, key=dist)
        used.add((c['clip'], c['time_s']))
        out.append(dict(c, role='other', why='a different moment'))
    for c in out:
        c['source'] = (clips_by_id.get(c['clip']) or {}).get('source', {}).get('path')
        c['measures'] = c.pop('m')
    return {'frames': out, 'clips': ids, 'candidates': len(cands), 'seconds': round(time.time() - t0, 3)}


# ---------------------------------------------------------------- full quality

def _ff(name):
    for d in (os.environ.get('KDL_FFMPEG_DIR'), os.path.expanduser('~/CraftRoot/bin')):
        if d and os.path.exists(os.path.join(d, name)):
            return os.path.join(d, name)
    return shutil.which(name) or name


def full_key(source, time_s):
    st = os.stat(source)
    h = hashlib.sha1(('%s|%d|%d|%.3f' % (os.path.abspath(source), st.st_size, int(st.st_mtime), time_s)).encode())
    return h.hexdigest()[:20]


def _evict(d, bound):
    files = [os.path.join(d, f) for f in os.listdir(d) if f.endswith('.png')]
    files.sort(key=lambda p: os.stat(p).st_atime)
    total = sum(os.path.getsize(p) for p in files)
    while files and total > bound:
        p = files.pop(0)
        total -= os.path.getsize(p)
        os.remove(p)


def _decode(source, time_s, out):
    tmp = '%s.%d.%d.part.png' % (out, os.getpid(), threading.get_ident())
    for hw in (True, False):
        cmd = [_ff('ffmpeg'), '-hide_banner', '-loglevel', 'error', '-y'] + (['-hwaccel', 'videotoolbox'] if hw else []) + \
              ['-ss', '%.3f' % time_s, '-noautorotate', '-i', source, '-frames:v', '1', '-an',
               '-vf', 'scale=out_range=full', '-pix_fmt', 'rgb48be', '-compression_level', '1', tmp]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0 and os.path.exists(tmp):
            os.replace(tmp, out)
            return 'videotoolbox' if hw else 'software'
    raise RuntimeError('decode failed: ' + r.stderr.strip()[-200:])


def _png_size(path):
    try:
        with open(path, 'rb') as f:
            head = f.read(24)
        return {'width': int.from_bytes(head[16:20], 'big'), 'height': int.from_bytes(head[20:24], 'big')}
    except OSError:
        return {}


def full(root, picks, jobs=4, bound=CACHE_BYTES):
    t0 = time.time()
    d = os.path.join(root, 'lookframes', 'full')
    os.makedirs(d, exist_ok=True)

    def one(f):
        s = time.time()
        src = f.get('source')
        if not src or not os.path.exists(src):
            return dict(f, full=None, error='the camera original is not reachable')
        out = os.path.join(d, full_key(src, f['time_s']) + '.png')
        if os.path.exists(out):
            os.utime(out)
            return dict(f, full=out, cached=True, seconds=0.0, **_png_size(out))
        try:
            how = _decode(src, f['time_s'], out)
        except RuntimeError as e:
            return dict(f, full=None, error=str(e))
        return dict(f, full=out, cached=False, decoder=how, seconds=round(time.time() - s, 3), **_png_size(out))
    with ThreadPoolExecutor(max(1, jobs)) as ex:
        res = list(ex.map(one, picks))
    _evict(d, bound)
    return {'frames': res, 'seconds': round(time.time() - t0, 3)}


# ---------------------------------------------------------------- the two lines per option

_BASE_DROP = ('session', 'own_exposure', 'notes', 'gamma', 'gamut')


def _library_base(lib, clip):
    c = next((x for x in lib.get('clips', []) if x.get('id') == clip), {})
    g = dict(((c.get('grade') or {}).get('params')) or {})
    for k in _BASE_DROP:
        g.pop(k, None)
    return g


def _small(path):
    from PIL import Image
    with Image.open(path) as im:
        im.draft('RGB', (im.width // 4, im.height // 4))
        return np.asarray(im.convert('RGB'), dtype=np.float32) / 255.0


def _stats(d, skin):
    y = d @ np.array([0.2126, 0.7152, 0.0722])
    mx, mn = d.max(-1), d.min(-1)
    mid = (y > 0.15) & (y < 0.85)
    out = {'p2': float(np.percentile(y, 2)), 'p5': float(np.percentile(y, 5)), 'p95': float(np.percentile(y, 95)),
           'p98': float(np.percentile(y, 98)), 'sat': float((mx - mn).mean()),
           'warm': float((d[..., 0] - d[..., 2])[mid].mean()) if mid.any() else 0.0,
           'clip': float((mx >= 0.995).mean()), 'crush': float((mn <= 0.004).mean())}
    if skin is not None and skin.any():
        r, g, b = d[..., 0][skin], d[..., 1][skin], d[..., 2][skin]
        hue = (g - b) / np.maximum(np.maximum(r, g) - np.minimum(b, g), 1e-4) * 60.0
        out['skin_hue'] = float(np.median(hue))
    return out


def _mean_stats(rows):
    keys = set().union(*[r.keys() for r in rows]) if rows else set()
    return {k: float(np.mean([r[k] for r in rows if k in r])) for k in keys}


def _pct(v):
    return '%d %%' % round(v * 100)


def _signed(v):
    return ('+' if v >= 0 else '−') + '%d %%' % abs(round(v * 100))


def _lines(st, base, spatial, kind):
    """(feel, technical) for one option against the technical base."""
    if kind == 'technical':
        return ('Honest and clean: the place as it was, ready to be shaped.',
                'The technical base: exposure and white balance matched, nothing added (%s to %s).' % (_pct(base['p2']), _pct(base['p98'])))
    c0, c = base['p95'] - base['p5'], st['p95'] - st['p5']
    dc = (c - c0) / max(c0, 1e-3)
    ds = (st['sat'] - base['sat']) / max(base['sat'], 1e-3)
    dw = st['warm'] - base['warm']
    db, dwh = st['p2'] - base['p2'], st['p98'] - base['p98']
    glow = ((spatial or {}).get('glow') or {}).get('amount', 0)
    grain = ((spatial or {}).get('grain') or {}).get('amount', 0)
    tech = []
    if abs(dc) >= 0.03:
        tech.append('contrast %s' % _signed(dc))
    if db <= -0.01:
        tech.append('blacks %d→%s' % (round(base['p2'] * 100), _pct(st['p2'])))
    elif db >= 0.01:
        tech.append('blacks %d→%s' % (round(base['p2'] * 100), _pct(st['p2'])))
    if dwh <= -0.015:
        tech.append('whites %d→%s' % (round(base['p98'] * 100), _pct(st['p98'])))
    elif dwh >= 0.015:
        tech.append('whites %d→%s' % (round(base['p98'] * 100), _pct(st['p98'])))
    if abs(ds) >= 0.04:
        tech.append('saturation %s' % _signed(ds))
    if dw >= 0.008:
        tech.append('warmer')
    elif dw <= -0.008:
        tech.append('cooler')
    if glow > 0:
        tech.append('glow')
    if grain > 0:
        tech.append('grain')
    technical = (', '.join(tech) if tech else 'almost the same as the base') + '.'
    technical = technical[0].upper() + technical[1:]
    words = []
    if dw >= 0.008:
        words.append('warm')
    elif dw <= -0.008:
        words.append('cool')
    if dc >= 0.06:
        words.append('punchy')
    elif dc <= -0.06 or dwh <= -0.03:
        words.append('soft')
    if ds <= -0.1:
        words.append('quiet')
    elif ds >= 0.1:
        words.append('rich')
    if not words:
        words = ['gentle']
    head = words[0].capitalize() + (' and ' + words[1] if len(words) > 1 else '')
    return head, technical


# what sets one option apart from the others, in a filmmaker's words: (measure, larger is more, phrase)
_TRAITS = [   # (measure: larger is more, holds against the base, phrase)
    (lambda st, sp: ((sp.get('glow') or {}).get('amount', 0)), lambda st, b, sp: ((sp.get('glow') or {}).get('amount', 0)) > 0,
     'highlights melt into a creamy haze, like a memory'),
    (lambda st, sp: st['warm'], lambda st, b, sp: st['warm'] > b['warm'] + 0.008, 'it glows like late sun'),
    (lambda st, sp: -st['sat'], lambda st, b, sp: st['sat'] < b['sat'] * 0.9, 'colour steps back so the people lead'),
    (lambda st, sp: st['p95'] - st['p5'], lambda st, b, sp: st['p95'] - st['p5'] > (b['p95'] - b['p5']) * 1.03,
     'the shadows hold weight and the light has bite'),
    (lambda st, sp: -st['p2'], lambda st, b, sp: st['p2'] < b['p2'] - 0.005, 'deep blacks give it weight'),
    (lambda st, sp: -st['p98'], lambda st, b, sp: st['p98'] < b['p98'] - 0.01, 'the highlights rest under a gentle cream ceiling'),
    (lambda st, sp: st['sat'], lambda st, b, sp: st['sat'] > b['sat'] * 1.1, 'colour leads and it feels alive'),
    (lambda st, sp: -(st['p95'] - st['p5']), lambda st, b, sp: st['p95'] - st['p5'] < (b['p95'] - b['p5']) * 0.97,
     'everything floats, soft and forgiving'),
    (lambda st, sp: -st['warm'], lambda st, b, sp: st['warm'] < b['warm'] - 0.008, 'cool and calm, a little distant'),
]


def _tails(res, base):
    """One distinct phrase per look: each takes the trait in which it stands out most among the looks shown."""
    ids = [k for k, r in res.items() if r['kind'] != 'technical' and r['stats']]
    out, used = {}, set()
    pairs = []
    for ti, (fn, holds, _) in enumerate(_TRAITS):
        vals = {k: fn(res[k]['stats'], res[k]['spatial']) for k in ids if holds(res[k]['stats'], base, res[k]['spatial'])}
        if len(vals) < 1:
            continue
        lo, hi = min(vals.values()), max(vals.values())
        for k, v in vals.items():
            margin = (v - lo) / (hi - lo) if hi > lo else 0.0
            # rank first in this trait, by how far it stands out
            pairs.append((-(margin if v == hi else margin - 1.0), ti, k))
    for _, ti, k in sorted(pairs):
        if k in out or ti in used:
            continue
        out[k] = _TRAITS[ti][2]
        used.add(ti)
    return out


def describe(root, req):
    """req: {frames: [{clip, small}], options: [{id, kind, look, grades: {clip: grade}}]}"""
    t0 = time.time()
    import service as sv
    lib = _load(root)
    frames = [f for f in req.get('frames', []) if f.get('small')]
    pics = {}
    for f in frames:
        p = f['small'][7:] if f['small'].startswith('file://') else f['small']
        if os.path.exists(p):
            pics[(f['clip'], p)] = _small(p)
    looks = {}
    try:
        import looks as lk
    except ImportError:
        lk = None
    res = {}
    base_stats = None
    for o in req.get('options', []):
        look = o.get('look') or {}
        rows = []
        for (clip, p), code in pics.items():
            g = (o.get('grades') or {}).get(clip)
            if not g:
                g = _library_base(lib, clip)
                if look:
                    g = dict(g, version=2, look=look)
            table = sv.bake_table(g, 17, exact=False)
            disp = np.clip(cs_apply(code, table, 17), 0, 1)
            rows.append(_stats(disp, _skin_mask(code)))
        st = _mean_stats(rows)
        spatial = None
        ref = look.get('file') or look.get('name')   # [lookwords] a film's own look is referred to by its file
        if ref and lk is not None:
            if ref not in looks:
                try:
                    looks[ref] = lk.load_look(ref)
                except Exception:  # noqa: BLE001
                    looks[ref] = {}
            spatial = dict(looks[ref].get('spatial') or {})
            s = float(look.get('strength', 1.0))
            for k in ('glow', 'grain'):
                if k in spatial:
                    spatial[k] = dict(spatial[k], amount=spatial[k].get('amount', 0) * s)
            ceiling = ((looks[ref].get('tone') or {}).get('ceiling'))
            if ceiling and spatial:
                spatial['ceiling'] = ceiling
        if o.get('kind') == 'technical' and base_stats is None:
            base_stats = st
        res[o['id']] = {'stats': st, 'spatial': spatial or {}, 'kind': o.get('kind')}
    if base_stats is None and res:
        base_stats = next(iter(res.values()))['stats']
    best, best_score = None, None
    tails = _tails(res, base_stats)
    for oid, r in res.items():
        feel, tech = _lines(r['stats'], base_stats, r['spatial'], r['kind'])
        if r['kind'] != 'technical':
            feel = feel + '; ' + tails.get(oid, 'a light touch that stays close to how it looked') + '.'
        r['feel'], r['technical'] = feel, tech
        if r['kind'] == 'technical' or not r['stats']:
            continue
        st = r['stats']
        # what the craft can say without taste: nothing new clips or crushes, skin stays in its natural hue band;
        # among those, the look that changes the picture most clearly
        score = 6 * max(0, st['clip'] - base_stats.get('clip', 0)) + 6 * max(0, st['crush'] - base_stats.get('crush', 0))
        if 'skin_hue' in st:
            score += abs(st['skin_hue'] - 25.0) / 60.0
        score -= 0.2 * abs((st['p95'] - st['p5']) - (base_stats['p95'] - base_stats['p5']))
        if best_score is None or score < best_score:
            best, best_score = oid, score
    for r in res.values():
        r.pop('kind', None)
        r['stats'] = {k: round(v, 4) for k, v in r['stats'].items()}
    why = ''
    if best:
        st = res[best]['stats']
        why = 'Skin stays natural and nothing new clips' if st.get('clip', 0) <= base_stats.get('clip', 0) + 0.002 else 'Skin stays most natural'
    return {'options': res, 'recommended': best, 'recommendedWhy': why, 'seconds': round(time.time() - t0, 3)}


def cs_apply(code, table, size):
    import colorsci as cs
    return cs.apply_lut(code, table, size)


def main(argv):
    import argparse
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('pick')
    p.add_argument('dir'); p.add_argument('--shoot'); p.add_argument('--scene'); p.add_argument('--clips')
    p.add_argument('--n', type=int, default=5)
    q = sub.add_parser('full')
    q.add_argument('dir'); q.add_argument('picks'); q.add_argument('--jobs', type=int, default=4)
    d = sub.add_parser('describe')
    d.add_argument('dir'); d.add_argument('req')
    a = ap.parse_args(argv)
    if a.cmd == 'pick':
        r = pick(a.dir, a.shoot, a.scene, a.clips.split(',') if a.clips else None, a.n)
    elif a.cmd == 'describe':
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        req = json.load(sys.stdin) if a.req == '-' else json.load(open(a.req))
        r = describe(a.dir, req)
    else:
        if a.picks == '-':
            picks = json.load(sys.stdin)
        else:
            with open(a.picks) as f:
                picks = json.load(f)
        r = full(a.dir, picks.get('frames', []), a.jobs)
    json.dump(r, sys.stdout, indent=1)
    print()


if __name__ == '__main__':
    main(sys.argv[1:])
