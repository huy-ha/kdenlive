# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""New looks from the artist's words, kept in the film's own data (src/agent/README.md 16 "lookwords").

The editor agent describes a feeling ("warm and fuzzy and soft") as two to four look files (LOOKS.md format). This
module checks each one against the format (looks.validate) and against technical limits measured on the footage's
informative frames through each frame's own technical grade (the same pipeline the compare view shows), stores the
looks that pass under <film data>/looks/, refines a look from words ("warmer", "less contrast", "more glow",
"between honey and dusk") into a new version while keeping every earlier one, and records the artist's choice as
their own named look.

Store (never in the repository):
    <root>/looks/index.json             {"looks": {slug: {title, feel, technical, words, for, current, kept, versions: [...]}}}
    <root>/looks/<slug>/v<N>.json       one immutable file per version (a grade refers to it by {"file": path})

Technical limits (each a number in the result, `checks`):
    format       looks.validate (ranges, sorted points, no folding hue map or chroma curve)
    levels       a grey ramp through the look stays inside 0..1 (legal) and rises monotonically; white not above 1
    clipping     on the frames: pixels with a channel at the top (>= 0.995) or the bottom (<= 0.004) rise by at most
                 0.5 % of the picture over the technical base
    skin         masked skin pixels (colour only, never who; not clipped in the base): the vectorscope angle (pixels with some colour) moves at most SKIN_FRAME_TOL degrees away from the line from
                 the base and stays within SKIN_LINE_TOL of the skin-tone line (123 deg) or no further from it than the
                 base was; plus synthetic skin swatches (OkLCh h 45-60, C .04-.10) move at most SKIN_TOL degrees in the median and
                 SKIN_MAX at worst

usage (JSON on stdin or a file, JSON out):
    lookauthor.py author DIR REQ     REQ {words, for, frames?: [{clip, small}], looks: [{name, feel, technical, look}]}
    lookauthor.py refine DIR REQ     REQ {look: slug, words?, look_json?, between?: [slug, slug], back_to?: N, frames?}
    lookauthor.py keep DIR REQ       REQ {look: slug, version?: N, name?: "Honey"}
    lookauthor.py list DIR
    lookauthor.py study DIR REQ      REQ {for: {shoot|scene|clips}} -> frames through their base as one picture + measures
    lookauthor.py check DIR REQ      REQ {look_json, frames?}   (no store)
"""
import contextlib
import copy
import fcntl
import json
import os
import re
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import looks as lk  # noqa: E402

SKIN_LINE = 123.0
SKIN_TOL = 6.0          # swatches, median
SKIN_FRAME_TOL = 10.0   # masked skin on the frames: a warm look may warm skin a little (LOOKS.md: 3-10 deg)
SKIN_LINE_TOL = 12.0
SKIN_MAX = 10.0
CLIP_TOL = 0.005
MAX_LOOKS = 4


# ---------------------------------------------------------------------------------------------------------------- store

def _dir(root):
    return os.path.join(root, 'looks')


def _index(root):
    try:
        with open(os.path.join(_dir(root), 'index.json')) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {'looks': {}}


class NotReady(ValueError):
    """The footage's preview pictures are not ready: nothing was made (said in film words)."""


LOCK_WAIT_S = float(os.environ.get('KDL_LOOK_LOCK_WAIT', '30'))


@contextlib.contextmanager
def _locked(root):
    """One writer at a time for the film's looks (author, refine, keep from the agent, the card and the socket at once):
    an exclusive lock on looks/.lock from reading the index to saving it."""
    os.makedirs(_dir(root), exist_ok=True)
    fd = os.open(os.path.join(_dir(root), '.lock'), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        # bounded: a writer that hangs never blocks the others for ever (the lock goes with its process anyway)
        end = time.time() + LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() >= end:
                    raise ValueError('the film\'s looks are busy being saved; nothing was changed, ask again in a moment')
                time.sleep(0.02)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = '%s.%d.tmp' % (path, os.getpid())
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def _write_new(path, obj):
    """A version file is written once and never changes: refuse to replace one (FileExistsError)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = '%s.%d.tmp' % (path, os.getpid())
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1)
    try:
        os.link(tmp, path)          # atomic, fails when the file exists
    finally:
        os.unlink(tmp)


def _versions_on_disk(root, slug):
    d = os.path.join(_dir(root), slug)
    vs = [int(m.group(1)) for n in (os.listdir(d) if os.path.isdir(d) else []) for m in [re.match(r'v(\d+)\.json$', n)] if m]
    return max(vs or [0])


def _save_index(root, idx):
    _write_json(os.path.join(_dir(root), 'index.json'), idx)


def slug_of(name, taken=()):
    s = re.sub(r'[^a-z0-9]+', '-', (name or 'look').lower()).strip('-')[:32] or 'look'
    base, n = s, 2
    while s in taken:
        s = '%s-%d' % (base, n)
        n += 1
    return s


def _title(slug):
    t = slug.replace('-', ' ')
    return t[:1].upper() + t[1:]


def version_file(root, slug, v):
    return os.path.join(_dir(root), slug, 'v%d.json' % v)


# ----------------------------------------------------------------------------------------------------------- measuring

def _angle(code):
    r, g, b = code[..., 0], code[..., 1], code[..., 2]
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return np.degrees(np.arctan2((r - y) / 1.5748, (b - y) / 1.8556)) % 360.0


def _wrap(d):
    return (np.asarray(d) + 180.0) % 360.0 - 180.0


def _circ_median(a):
    if len(a) == 0:
        return None
    ref = float(np.degrees(np.arctan2(np.sin(np.radians(a)).mean(), np.cos(np.radians(a)).mean())) % 360)
    return float((ref + np.median(_wrap(a - ref))) % 360)


def _swatches():
    """Skin swatches in OkLCh (h 45..60, C .04..10, L .45..80) as linear Rec.709."""
    L, C, h = np.meshgrid(np.linspace(0.45, 0.8, 5), np.linspace(0.04, 0.10, 4), np.linspace(45, 60, 4), indexing='ij')
    lab = np.stack([L.ravel(), C.ravel() * np.cos(np.radians(h.ravel())), C.ravel() * np.sin(np.radians(h.ravel()))], 1)
    return lk.oklab_to_linear709(lab)


def _to_code(lin):
    return np.clip(np.asarray(lin), 0, None) ** (1 / 2.4)


def look_checks(look):
    """Frame-independent limits: levels of a grey ramp and skin swatches."""
    if look.get('type') == 'recipe':
        return _recipe_checks(look)
    out = {}
    v = np.linspace(0, 1, 513)
    ramp = np.stack([v ** 2.4] * 3, 1)
    o = _to_code(lk.apply_look(ramp, look))
    y = o @ np.array([0.2126, 0.7152, 0.0722])
    out['black'] = round(float(o.min()), 4)
    out['white'] = round(float(o.max()), 4)
    out['monotone'] = bool(np.all(np.diff(y) > -1e-6))
    sw = _swatches()
    a0 = _angle(_to_code(sw))
    a1 = _angle(_to_code(lk.apply_look(sw, look)))
    d = np.abs(_wrap(a1 - a0))
    out['skin_swatch_shift'] = round(float(np.median(d)), 2)
    out['skin_swatch_max'] = round(float(np.max(d)), 2)
    return out


def _recipe_checks(look):
    """[recipe] The artist's photo recipe develops scene light: its levels on a grey camera ramp (S-Log3 code through a
    neutral technical base). The skin limit does not apply: the recipe is the artist's own grade of their photos."""
    import colorsci as cs
    v = np.linspace(0.05, 0.9, 400)
    o = cs.grade_transform(np.stack([v] * 3, 1), {'version': 2, 'look': look})
    y = o @ np.array([0.2126, 0.7152, 0.0722])
    return {'black': round(float(o.min()), 4), 'white': round(float(o.max()), 4), 'monotone': bool(np.all(np.diff(y) > -1e-6))}


def frame_checks(root, look_ref, frames):
    """Clipping and masked skin on the informative frames, through each frame's technical base, against the base."""
    import lookframes as lf
    import service as sv
    if not frames:
        return {}
    lib = lf._load(root)
    rows0, rows1, sk0, sk1 = [], [], [], []
    for f in frames:
        p = f.get('small') or ''
        p = p[7:] if p.startswith('file://') else p
        if not os.path.exists(p):
            continue
        code = lf._small(p)
        base = f.get('base') or lf._library_base(lib, f['clip'])
        mask = lf._skin_mask(code)
        # the base row: what the shot shows now (its own grade, often version 1) AND the same version-2 pipeline a look
        # uses, at strength 0; per measure the larger counts. A look turns a grade into version 2: compared with the
        # version-1 base alone, the pipeline change counted as the look's (0.6 % "crushed" by a look at strength 0 on
        # the probe footage: every hold-back of looks.match_photo failed, agent probe p-deliver-03)
        ref0 = dict(base, version=2, look=dict(look_ref, strength=0.0))
        d0 = np.clip(lf.cs_apply(code, sv.bake_table(ref0, 17, exact=False), 17), 0, 1)
        z0 = ((d0.max(-1) >= 0.995).mean(), (d0.min(-1) <= 0.004).mean())
        for g, rows, sk in ((base, rows0, sk0), (dict(base, version=2, look=look_ref), rows1, sk1)):
            d = np.clip(lf.cs_apply(code, sv.bake_table(g, 17, exact=False), 17), 0, 1)
            r = ((d.max(-1) >= 0.995).mean(), (d.min(-1) <= 0.004).mean())
            rows.append((max(r[0], z0[0]), max(r[1], z0[1])) if g is base else r)
            if g is base:
                # skin that clips in the base has no measurable hue: only pixels inside the range in the base count
                y = d @ np.array([0.2126, 0.7152, 0.0722])
                chroma = np.hypot((d[..., 2] - y) / 1.8556, (d[..., 0] - y) / 1.5748)
                m2 = mask & (d.max(-1) < 0.98) & (d.min(-1) > 0.02) & (chroma > 0.02)
            if m2.sum() > 50:
                sk.append(_angle(d[m2]))
    if not rows0:
        return {}
    c0, c1 = np.mean(rows0, 0), np.mean(rows1, 0)
    out = {'frames': len(rows0), 'clip_base': round(float(c0[0]), 4), 'clip': round(float(c1[0]), 4),
           'crush_base': round(float(c0[1]), 4), 'crush': round(float(c1[1]), 4)}
    if sk0:
        a0, a1 = _circ_median(np.concatenate(sk0)), _circ_median(np.concatenate(sk1))
        out['skin_base'] = round(a0, 1)
        out['skin'] = round(a1, 1)
        out['skin_shift'] = round(float(abs(_wrap(a1 - a0))), 1)
        out['skin_line_base'] = round(float(abs(_wrap(a0 - SKIN_LINE))), 1)
        out['skin_line'] = round(float(abs(_wrap(a1 - SKIN_LINE))), 1)
    return out


def verdict(c):
    """List of failed limits, in plain words (empty = passes)."""
    bad = []
    if c.get('black', 0) < -0.002 or c.get('white', 1) > 1.0005:
        bad.append('levels leave the legal range (black %s, white %s)' % (c.get('black'), c.get('white')))
    if not c.get('monotone', True):
        bad.append('the tone curve folds (a brighter grey comes out darker)')
    if c.get('skin_swatch_shift', 0) > SKIN_TOL:
        bad.append('skin colours move %.1f deg (limit %g)' % (c['skin_swatch_shift'], SKIN_TOL))
    if c.get('skin_swatch_max', 0) > SKIN_MAX:
        bad.append('some skin colours move %.1f deg (limit %g)' % (c['skin_swatch_max'], SKIN_MAX))
    if 'clip' in c and c['clip'] - c['clip_base'] > CLIP_TOL:
        bad.append('highlights clip: %.1f %% of the picture (base %.1f %%)' % (100 * c['clip'], 100 * c['clip_base']))
    if 'crush' in c and c['crush'] - c['crush_base'] > CLIP_TOL:
        bad.append('shadows crush: %.1f %% of the picture (base %.1f %%)' % (100 * c['crush'], 100 * c['crush_base']))
    if 'skin_shift' in c:
        if c['skin_shift'] > SKIN_FRAME_TOL and c['skin_line'] > c['skin_line_base'] + 2:   # towards the line is fine
            bad.append('skin moves %.1f deg on the frames (limit %g)' % (c['skin_shift'], SKIN_FRAME_TOL))
        if c['skin_line'] > max(SKIN_LINE_TOL, c['skin_line_base'] + 2):
            bad.append('skin leaves the skin line (%.1f deg away)' % c['skin_line'])
    return bad


def check(root, look, frames=None):
    """(clean look, checks, failures). Raises nothing: a malformed look is a failure."""
    look = copy.deepcopy(look)
    for k in ('feel', 'technical', 'title'):
        look.pop(k, None)
    try:
        lk.validate(look)
    except Exception as e:  # noqa: BLE001
        return look, {}, ['format: %s' % e]
    c = look_checks(look)
    if frames:
        # the engine takes a look by reference: a scratch file under the film's looks folder
        import tempfile
        os.makedirs(_dir(root), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.check-', suffix='.json', dir=_dir(root))
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(dict(look, name=look.get('name', 'check')), f)
            c.update(frame_checks(root, {'file': tmp, 'strength': 1.0}, frames))
        except Exception as e:  # noqa: BLE001
            # the technical reason stays in the log; what can reach a card or the chat is a film sentence
            sys.stderr.write('lookauthor: frame checks failed: %s\n' % e)
            c['frames_error'] = 'the look could not be tried on the footage (it may hold nothing to change)'
        finally:
            os.unlink(tmp)
        if 'frames' not in c:
            # never keep a look whose checks on the footage did not run
            return look, c, ['the look could not be tried on the footage, so it was not kept']
    c['lint'] = [] if look.get('type') == 'recipe' else [str(w) for w in (lk.lint(look) or [])]
    return look, c, verdict(c)


FRAME_WAIT_S = float(os.environ.get('KDL_LOOK_FRAME_WAIT', '20'))


def default_frames(root, req, wait=None):
    """The informative frames for the looks' checks. Footage that has just arrived may not have its preview pictures
    yet: wait up to FRAME_WAIT_S for them, then refuse (NotReady) rather than check a look without the footage."""
    if req.get('frames'):
        return req['frames']
    f = req.get('for') or {}
    import lookframes as lf
    end = time.time() + (FRAME_WAIT_S if wait is None else wait)
    said = False
    while True:
        try:
            r = lf.pick(root, shoot=f.get('shoot'), scene=f.get('scene'), clips=f.get('clips'), n=5)
        except OSError:
            r = {'frames': [], 'clips': []}
        fr = [x for x in r.get('frames', []) if os.path.exists(x.get('small') or '')]
        if not r.get('clips'):
            raise NotReady('there is no footage here yet to make looks for')
        # every shot of that footage must have its pictures: a look is checked on all of it, never on a part that was ready
        missing = _clips_not_ready(root, r)
        if fr and not missing:
            return fr
        if time.time() >= end:
            if fr:
                return fr        # the waiting is bounded: the checks run on the pictures that exist (said in the result)
            raise NotReady('the footage is still being prepared (its pictures are not ready yet); nothing was made, ask again in a moment')
        if not said:
            # read by the editor (tools_lookwords.cpp), which says it in the chat while this waits
            sys.stderr.write('%s\n' % WAIT_MARK)
            sys.stderr.flush()
            said = True
        time.sleep(0.5)


WAIT_MARK = 'LOOKS-WAITING-FOR-PICTURES'


def _clips_not_ready(root, r):
    """Clips of the picked footage whose preview pictures are not cached yet (footage that has just arrived)."""
    import lookframes as lf
    try:
        clips = {c.get('id'): c for c in lf._load(root).get('clips', [])}
    except (OSError, ValueError):
        return list(r.get('clips') or [])
    out = []
    for cid in r.get('clips') or []:
        c = clips.get(cid) or {}
        facts = c.get('facts')
        if facts and not facts.get('video'):
            continue         # sound only: never has pictures
        fr = c.get('frames') or {}
        d = os.path.join(root, fr.get('dir') or '\0')
        if not fr.get('count') or not os.path.isdir(d) or not any(n.endswith('.jpg') for n in os.listdir(d)):
            out.append(cid)
    return out


# -------------------------------------------------------------------------------------------------------------- study

FORMAT = (
    'A look is JSON (LOOKS.md), on top of each shot\'s technical grade, in OkLab/OkLCh of display light; "code" = display '
    'grey level 0..1. Keys (all optional, each op with its own "strength" 0..1.5): '
    'tone {contrast 0.5..2 (keep 0.9-1.15), pivot 0.2..0.7, mid_lift -0.15..0.15, black 0..0.12 (0.012 hint, 0.05 matte), '
    'ceiling 0.7..1 (where white lands), softness 0..1}; '
    'tint {points: [{at code 0..1, hue deg, chroma 0..0.05}] sorted by at; 0.005 just visible, 0.01 obvious, 0.02 heavy; '
    'warm/amber 70-80, yellow 105, olive 120-140, teal 200, blue 250, magenta 330, red 30}; '
    'hue_curves {hue_hue [[hue, shift -45..45]], hue_sat [[hue, gain 0..2]], hue_lum [[hue, dL -0.1..0.1]]} '
    '(periodic; put neutral points around a range you change); '
    'convergence [{name, center, width 5..120, target within the zone, strength 0..1}]; '
    'saturation {vs_lum [[code, gain]], vs_sat [[chroma 0..0.4, gain]]} sorted, must not fold chroma; '
    'skin {hue 52, width 28, chroma_min .025, chroma_max .16, limit .015, limit_l .08, target_hue, ease 0..1} '
    '(protects skin from ops 2-5; with a red/orange boost use hue 38 width 64, ease <= 0.1); '
    'spatial {glow {amount 0..1, threshold 0.3..1, radius px at 1080, tint [r,g,b]}, grain {amount 0..0.2, size 0.5..4}}. '
    'Top level: name, description, strength. Never correct balance or exposure with a look.')


def study(root, req):
    """The informative frames through their technical base as one picture, and what they measure."""
    import hashlib
    import lookframes as lf
    import service as sv
    from PIL import Image
    frames = default_frames(root, req)
    lib = lf._load(root)
    tiles, rows = [], []
    for f in frames:
        p = f.get('small') or ''
        if not os.path.exists(p):
            continue
        code = lf._small(p)
        base = lf._library_base(lib, f['clip'])
        d = np.clip(lf.cs_apply(code, sv.bake_table(base, 17, exact=False), 17), 0, 1)
        st = lf._stats(d, None)
        mask = lf._skin_mask(code)
        row = {'role': f.get('role'), 'why': f.get('why'), 'shot': next((c.get('caption') for c in lib.get('clips', []) if c.get('id') == f['clip']), '') or '',
               'blacks': round(st['p2'], 3), 'whites': round(st['p98'], 3), 'saturation': round(st['sat'], 3), 'warm': round(st['warm'], 3),
               'clipped': round(st['clip'], 4)}
        if mask.sum() > 50:
            row['skin_angle'] = round(_circ_median(_angle(d[mask])), 1)
            row['skin_share'] = round(float(mask.mean()), 3)
        rows.append(row)
        tiles.append(Image.fromarray((d * 255 + 0.5).astype(np.uint8)).resize((480, 270)))
    sheet = None
    if tiles:
        cols = 3 if len(tiles) > 4 else 2 if len(tiles) > 1 else 1
        h = (len(tiles) + cols - 1) // cols
        im = Image.new('RGB', (cols * 480, h * 270), (20, 20, 20))
        for i, t in enumerate(tiles):
            im.paste(t, ((i % cols) * 480, (i // cols) * 270))
        key = hashlib.sha1(json.dumps([f.get('small') for f in frames]).encode()).hexdigest()[:12]
        sheet = os.path.join(_dir(root), 'study', key + '.jpg')
        os.makedirs(os.path.dirname(sheet), exist_ok=True)
        im.save(sheet, quality=85)
    example = {}
    try:
        with open(os.path.join(HERE, 'looks', 'warm-pastel.json')) as f:
            example = json.load(f)
    except (OSError, ValueError):
        pass
    return {'frames': rows, 'sheet': sheet, 'format': FORMAT, 'example': example,
            'limits': 'Each look must keep levels legal (black >= 0, white <= 1, monotone), add at most %g %% clipped or crushed '
                      'pixels, and keep skin colours within %g deg (median; %g at worst), skin on the frames within %g deg of where the '
                      'base puts it and on the skin line (123 deg on the vectorscope, %g deg tolerance).' % (CLIP_TOL * 100, SKIN_TOL, SKIN_MAX, SKIN_FRAME_TOL, SKIN_LINE_TOL)}


# ------------------------------------------------------------------------------------------------------------- author

def _entry_out(root, slug, e, v=None):
    v = v or e['current']
    ver = next(x for x in e['versions'] if x['v'] == v)
    return {'slug': slug, 'title': e['title'], 'version': v, 'file': version_file(root, slug, v), 'feel': ver.get('feel') or e.get('feel', ''),
            'technical': ver.get('technical') or e.get('technical', ''), 'words': ver.get('words', ''), 'checks': ver.get('checks', {})}


def _grain_by_preference(look, words):
    """[integration] the artist's "no added grain" (artistprefs.py) governs new looks too: grain the artist's words ask for
    is kept (and marked asked); otherwise, with the preference on, a new look is made and kept without added grain."""
    sp = look.get('spatial') if isinstance(look, dict) else None
    if not sp or 'grain' not in sp:
        return look
    look = copy.deepcopy(look)
    w = str(words).lower()
    if re.search(r'\bgrain\w*', w) and not re.search(r'\b(no|without|less|remove|not?)\b[\w\s]{0,20}\bgrain', w):
        look['spatial']['grain']['asked'] = True
        return look
    return lk.honour_preferences(look)


def author(root, req):
    looks_in = list(req.get('looks') or [])[:MAX_LOOKS]
    if not looks_in:
        raise ValueError('give two to four looks')
    frames = default_frames(root, req)
    made, rejected, passed = [], [], []
    group = 'g%d.%d' % (int(time.time() * 1000), os.getpid())
    for item in looks_in:
        name = (item.get('name') or (item.get('look') or {}).get('name') or 'look').strip()
        clean, c, bad = check(root, _grain_by_preference(item.get('look') or {}, req.get('words') or ''), frames)
        if bad:
            rejected.append({'name': name, 'why': bad, 'checks': c})
            continue
        passed.append((name, item, clean, c))
    with _locked(root):
        idx = _index(root)
        _author_store(root, req, idx, passed, made, group)
        _save_index(root, idx)
    return {'looks': [_entry_out(root, s, idx['looks'][s]) for s in made], 'rejected': rejected, 'frames': len(frames),
            'limits': {'skin_deg': SKIN_TOL, 'skin_line_deg': SKIN_LINE_TOL, 'clip': CLIP_TOL}}


def _author_store(root, req, idx, passed, made, group):
    for name, item, clean, c in passed:
        d = _dir(root)
        taken = set(idx['looks']) | {n for n in os.listdir(d) if os.path.isdir(os.path.join(d, n))}
        slug = slug_of(name, taken)
        clean['name'] = slug
        clean.setdefault('description', item.get('feel', ''))
        clean['version'] = 1
        _write_new(version_file(root, slug, 1), clean)
        idx['looks'][slug] = {'title': _title(slug) if not item.get('title') else item['title'], 'feel': item.get('feel', ''),
                              'technical': item.get('technical', ''), 'words': req.get('words', ''), 'for': req.get('for') or {},
                              'group': group, 'current': 1, 'kept': False, 'made': time.time(),
                              'versions': [{'v': 1, 'words': req.get('words', ''), 'checks': c, 'at': time.time(),
                                            'feel': item.get('feel', ''), 'technical': item.get('technical', '')}]}
        made.append(slug)


# ------------------------------------------------------------------------------------------------------------- refine

def _amount(words):
    w = words.lower()
    if re.search(r'\b(a (little )?bit|slightly|a touch|a little|subtly)\b', w):
        return 0.5
    if re.search(r'\b(much|a lot|way|far|really)\b', w):
        return 2.0
    return 1.0


def _scale_points(pts, f, lo, hi, x_key=None):
    return [[p[0], float(np.clip(1 + (p[1] - 1) * f, lo, hi))] for p in pts]


def apply_words(look, words):
    """The look edited by plain words. Returns (look, what changed in words) or raises ValueError if no word is known."""
    lo = copy.deepcopy(look)
    w = words.lower()
    k = _amount(w)
    said = []
    tone = lo.setdefault('tone', {'strength': 1.0})

    def tone_add(key, d, lo_, hi_, default):
        tone[key] = round(float(np.clip(tone.get(key, default) + d * k, lo_, hi_)), 4)

    if re.search(r'\bwarm(er)?\b', w) and not re.search(r'less warm', w):
        t = lo.setdefault('tint', {'strength': 1.0, 'points': [{'at': 0.0, 'hue': 75, 'chroma': 0.0}, {'at': 1.0, 'hue': 80, 'chroma': 0.0}]})
        for p in t['points']:
            p['chroma'] = round(float(np.clip(p['chroma'] + 0.004 * k * p['at'], 0, 0.05)), 4)
            if p['chroma'] > 0.003 and not (50 <= p['hue'] <= 100):
                p['hue'] = 78
        said.append('warmer')
    if re.search(r'\b(cool(er)?|less warm|colder)\b', w):
        t = lo.get('tint')
        if t:
            for p in t['points']:
                p['chroma'] = round(float(max(0.0, p['chroma'] - 0.005 * k)), 4)
        else:
            lo['tint'] = {'strength': 1.0, 'points': [{'at': 0.0, 'hue': 240, 'chroma': 0.003 * k}, {'at': 1.0, 'hue': 240, 'chroma': 0.004 * k}]}
        said.append('cooler')
    if re.search(r'\b(more contrast|punchier|harder|crisper)\b', w):
        tone_add('contrast', 0.06, 0.5, 2.0, 1.0)
        said.append('more contrast')
    if re.search(r'\b(less contrast|flatter|lower contrast)\b', w):
        tone_add('contrast', -0.06, 0.5, 2.0, 1.0)
        said.append('less contrast')
    if re.search(r'\b(softer|more soft|gentler|dreamier|fuzzier)\b', w):
        tone_add('contrast', -0.04, 0.5, 2.0, 1.0)
        tone_add('black', 0.008, 0, 0.12, 0.0)
        said.append('softer')
    if re.search(r'\b(moodier|darker|more moody|deeper)\b', w):
        tone_add('mid_lift', -0.025, -0.15, 0.15, 0.0)
        tone_add('contrast', 0.03, 0.5, 2.0, 1.0)
        said.append('moodier')
    if re.search(r'\b(brighter|lighter|airier)\b', w):
        tone_add('mid_lift', 0.025, -0.15, 0.15, 0.0)
        said.append('brighter')
    if re.search(r'\b(more glow|glowier|dreamier|more haze|hazier)\b', w):
        g = lo.setdefault('spatial', {}).setdefault('glow', {'amount': 0.0, 'threshold': 0.6, 'radius': 24, 'tint': [1.0, 0.92, 0.8]})
        g['amount'] = round(float(np.clip(g.get('amount', 0) + 0.1 * k, 0, 1)), 3)
        said.append('more glow')
    if re.search(r'\b(less glow|no glow|less haze)\b', w):
        g = (lo.get('spatial') or {}).get('glow')
        if g:
            g['amount'] = 0.0 if 'no glow' in w else round(float(max(0, g.get('amount', 0) - 0.1 * k)), 3)
        said.append('less glow')
    if re.search(r'\b(more grain|grainier)\b', w):
        g = lo.setdefault('spatial', {}).setdefault('grain', {'amount': 0.0, 'size': 1.2})
        g['amount'] = round(float(np.clip(g.get('amount', 0) + 0.012 * k, 0, 0.2)), 3)
        g['asked'] = True       # the artist asked for grain on this look: the "no added grain" preference leaves it
        said.append('more grain')
    if re.search(r'\b(less grain|no grain|cleaner)\b', w):
        g = (lo.get('spatial') or {}).get('grain')
        if g:
            g['amount'] = 0.0 if 'no grain' in w else round(float(max(0, g.get('amount', 0) - 0.012 * k)), 3)
        said.append('less grain')
    for more, f in ((r'\b(more colou?r|richer|more saturat\w*)\b', 1.1), (r'\b(less colou?r|quieter|muted|less saturat\w*|desaturat\w*)\b', 0.88)):
        if re.search(more, w):
            s = lo.setdefault('saturation', {'strength': 1.0})
            g = f ** k
            s['vs_lum'] = [[p[0], round(float(np.clip(p[1] * g, 0.05, 2)), 3)] for p in (s.get('vs_lum') or [[0.0, 1.0], [1.0, 1.0]])]
            said.append('richer colour' if f > 1 else 'quieter colour')
    if not said:
        raise ValueError('no change I know in %r (warmer, cooler, more / less contrast, softer, moodier, brighter, more / less glow, '
                         'more / less grain, richer / quieter colour)' % words)
    if 'spatial' in lo:
        lo['spatial'] = {k2: v for k2, v in lo['spatial'].items() if v.get('amount', 0) > 0}
        if not lo['spatial']:
            lo.pop('spatial')
    return lo, ', '.join(said)


def _tint_ab(t, at):
    pts = (t or {}).get('points') or [{'at': 0, 'hue': 0, 'chroma': 0}]
    s = (t or {}).get('strength', 1.0)
    xs = [p['at'] for p in pts]
    a = [p['chroma'] * np.cos(np.radians(p['hue'])) * s for p in pts]
    b = [p['chroma'] * np.sin(np.radians(p['hue'])) * s for p in pts]
    return np.interp(at, xs, a), np.interp(at, xs, b)


def _periodic(pts, x, neutral):
    if not pts:
        return np.full_like(x, neutral, dtype=float)
    p = sorted(pts)
    xs = [q[0] - 360 for q in p] + [q[0] for q in p] + [q[0] + 360 for q in p]
    ys = [q[1] for q in p] * 3
    return np.interp(x, xs, ys)


def blend(a, b, t=0.5):
    """A look between a and b (t = 0 is a, 1 is b): scalars averaged, curves resampled and averaged."""
    out = {'strength': 1.0}
    ta, tb = a.get('tone'), b.get('tone')
    if ta or tb:
        dflt = {'strength': 1.0, 'contrast': 1.0, 'pivot': 0.45, 'mid_lift': 0.0, 'black': 0.0, 'ceiling': 1.0, 'softness': 0.5}
        ta, tb = dict(dflt, **(ta or {})), dict(dflt, **(tb or {}))
        out['tone'] = {k: round((1 - t) * ta[k] + t * tb[k], 4) for k in dflt}
    if a.get('tint') or b.get('tint'):
        ats = [0.0, 0.15, 0.35, 0.55, 0.75, 0.9, 1.0]
        pts = []
        for at in ats:
            a1, b1 = _tint_ab(a.get('tint'), at)
            a2, b2 = _tint_ab(b.get('tint'), at)
            aa, bb = (1 - t) * a1 + t * a2, (1 - t) * b1 + t * b2
            pts.append({'at': at, 'hue': round(float(np.degrees(np.arctan2(bb, aa)) % 360), 2), 'chroma': round(float(min(0.05, np.hypot(aa, bb))), 5)})
        out['tint'] = {'strength': 1.0, 'points': pts}
    ha, hb = a.get('hue_curves') or {}, b.get('hue_curves') or {}
    if ha or hb:
        hues = np.arange(0, 360, 30.0)
        hc = {'strength': 1.0}
        for key, neutral in (('hue_hue', 0.0), ('hue_sat', 1.0), ('hue_lum', 0.0)):
            if key in ha or key in hb:
                va = neutral + (_periodic(ha.get(key), hues, neutral) - neutral) * ha.get('strength', 1.0)
                vb = neutral + (_periodic(hb.get(key), hues, neutral) - neutral) * hb.get('strength', 1.0)
                hc[key] = [[float(h), round(float((1 - t) * x + t * y), 4)] for h, x, y in zip(hues, va, vb)]
        out['hue_curves'] = hc
    zones = [dict(z, strength=round(z.get('strength', 0.5) * (1 - t), 3)) for z in a.get('convergence') or []] + \
            [dict(z, strength=round(z.get('strength', 0.5) * t, 3)) for z in b.get('convergence') or []]
    if zones:
        out['convergence'] = zones
    sa, sb = a.get('saturation') or {}, b.get('saturation') or {}
    if sa or sb:
        s = {'strength': 1.0}
        for key, xs in (('vs_lum', np.linspace(0, 1, 6)), ('vs_sat', np.array([0.0, 0.08, 0.2, 0.35]))):
            if key in sa or key in sb:
                def ev(sd):
                    p = sd.get(key) or [[0, 1.0], [1, 1.0]]
                    return 1 + (np.interp(xs, [q[0] for q in p], [q[1] for q in p]) - 1) * sd.get('strength', 1.0)
                s[key] = [[round(float(x), 3), round(float((1 - t) * u + t * v), 4)] for x, u, v in zip(xs, ev(sa), ev(sb))]
        out['saturation'] = s
    ka, kb = a.get('skin'), b.get('skin')
    if ka or kb:
        out['skin'] = copy.deepcopy(ka or kb)
        if ka and kb:
            out['skin']['limit'] = min(ka.get('limit', 0.015), kb.get('limit', 0.015))
            out['skin']['width'] = max(ka.get('width', 28), kb.get('width', 28))
            out['skin']['hue'] = ka['hue'] if ka.get('width', 28) >= kb.get('width', 28) else kb['hue']
    sp = {}
    for key in ('glow', 'grain'):
        ga, gb = (a.get('spatial') or {}).get(key), (b.get('spatial') or {}).get(key)
        if ga or gb:
            base = copy.deepcopy(ga or gb)
            base['amount'] = round((1 - t) * (ga or {}).get('amount', 0) + t * (gb or {}).get('amount', 0), 4)
            sp[key] = base
    if sp:
        out['spatial'] = sp
    return out


def refine(root, req):
    idx = _index(root)
    slug = req.get('look')
    if slug not in idx['looks']:
        raise ValueError('no look %r in this film (%s)' % (slug, ', '.join(idx['looks']) or 'none yet'))
    e = idx['looks'][slug]
    if req.get('back_to'):
        v = int(req['back_to'])
        with _locked(root):
            idx = _index(root)
            e = idx['looks'][slug]
            if not any(x['v'] == v for x in e['versions']):
                raise ValueError('%s has no version %d' % (slug, v))
            e['current'] = v
            _save_index(root, idx)
        return {'look': _entry_out(root, slug, e), 'back_to': v, 'versions': len(e['versions'])}
    parent = e['current']
    with open(version_file(root, slug, parent)) as f:
        cur = json.load(f)
    words = req.get('words', '')
    if req.get('look_json'):
        new, said = req['look_json'], req.get('said') or words or 'edited'
    elif req.get('between'):
        others = [s for s in req['between'] if s != slug] or req['between']
        o = others[0]
        if o not in idx['looks']:
            raise ValueError('no look %r in this film' % o)
        with open(version_file(root, o, idx['looks'][o]['current'])) as f:
            other = json.load(f)
        new = blend(cur, other, float(req.get('t', 0.5)))
        said = 'between %s and %s' % (e['title'], idx['looks'][o]['title'])
    else:
        new, said = apply_words(cur, words)
    clean, c, bad = check(root, new, default_frames(root, dict(req, **{'for': e.get('for')})))
    if bad:
        return {'look': _entry_out(root, slug, e), 'rejected': bad, 'checks': c}
    clean['name'] = slug
    clean['description'] = (e.get('feel') or '') + (' Refined: %s.' % said)
    with _locked(root):
        # another refinement may have stored a version meanwhile: number from the index as it is now and the files on disk
        idx = _index(root)
        e = idx['looks'][slug]
        v = max([x['v'] for x in e['versions']] + [_versions_on_disk(root, slug)]) + 1
        clean['version'] = v
        _write_new(version_file(root, slug, v), clean)
        e['versions'].append({'v': v, 'parent': parent, 'words': words or said, 'said': said, 'checks': c, 'at': time.time(),
                              'feel': req.get('feel') or '', 'technical': req.get('technical') or ''})
        e['current'] = v
        _save_index(root, idx)
    return {'look': _entry_out(root, slug, e), 'previous': _entry_out(root, slug, e, parent), 'said': said, 'versions': len(e['versions'])}


def keep(root, req):
    """Keep a look as the artist's own (version made current). by_use: chosen in the card, so an undo of that step
    can release it again (release: true puts back what was there before the use)."""
    with _locked(root):
        idx = _index(root)
        slug = req.get('look')
        if slug not in idx['looks']:
            raise ValueError('no look %r in this film' % slug)
        e = idx['looks'][slug]
        if req.get('release'):
            prev = e.pop('before_use', None)
            if prev is not None:
                e['kept'], e['current'] = prev['kept'], prev['current']
                if not e['kept']:
                    e.pop('kept_at', None)
            _save_index(root, idx)
            return {'look': _entry_out(root, slug, e), 'kept': e.get('kept', False), 'released': prev is not None}
        if req.get('version'):
            v = int(req['version'])
            if not any(x['v'] == v for x in e['versions']):
                raise ValueError('%s has no version %d' % (slug, v))
            if req.get('by_use') and 'before_use' not in e:
                # [lookfix] idempotent: a second use while one is still waiting keeps the state from before the first
                e['before_use'] = {'kept': e.get('kept', False), 'current': e['current']}
            e['current'] = v
        e['kept'] = True
        if req.get('name'):
            e['title'] = str(req['name'])[:40]
        e['kept_at'] = time.time()
        _save_index(root, idx)
    return {'look': _entry_out(root, slug, e), 'kept': True}


def listing(root):
    idx = _index(root)
    out = []
    for slug, e in idx['looks'].items():
        o = _entry_out(root, slug, e)
        o.update({'kept': e.get('kept', False), 'versions': [{'v': x['v'], 'words': x.get('said') or x.get('words', '')} for x in e['versions']],
                  'for': e.get('for') or {}, 'group': e.get('group')})
        out.append(o)
    out.sort(key=lambda o: (not o['kept'], o['slug']))
    return {'looks': out}


def main(argv):
    cmd, root = argv[0], argv[1]
    req = {}
    if len(argv) > 2:
        req = json.load(sys.stdin if argv[2] == '-' else open(argv[2]))
    if cmd == 'author':
        r = author(root, req)
    elif cmd == 'refine':
        r = refine(root, req)
    elif cmd == 'keep':
        r = keep(root, req)
    elif cmd == 'study':
        r = study(root, req)
    elif cmd == 'list':
        r = listing(root)
    elif cmd == 'check':
        try:
            frames = default_frames(root, req, wait=0)
        except NotReady:
            frames = []      # the format and swatch checks alone (nothing is stored)
        clean, c, bad = check(root, req.get('look_json') or {}, frames)
        r = {'checks': c, 'failures': bad}
    else:
        raise SystemExit('unknown command %r' % cmd)
    json.dump(r, sys.stdout)


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(2)
