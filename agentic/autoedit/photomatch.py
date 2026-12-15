#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[photomatch] "Grade these takes like this photograph of mine" (README 34): the look made from the develop settings
of ONE of the artist's own edited photographs, fitted so that the takes filmed in the same light land where the
photograph is, and offered beside the photograph as a labelled comparison. Nothing is applied: the artist chooses.

What it does (the colourist's by-hand method of 14 December, as a function):
1. The photograph's develop settings are read from the photo editor's catalog: a PRIVATE COPY of the catalog and its
   two side files, opened read-only through photorecipe's SQLite authorizer (only the photos table's path, capture
   time, camera, lens, ISO, aperture, shutter and develop settings; never faces, people or keywords); the copy is
   removed afterwards. The original catalog is never opened. Same consent gate as "grade it like my photos".
2. The recipe look of those settings (photorecipe.make_look: contrast, highlights, shadows, whites, colour ...).
3. The exposure anchor, measured: a prior from the two exposures (the photo's own Exposure slider minus the extra
   light the video gathered: shutter x ISO / f-number squared), then a fit of recipe exposure and the white balance
   (the take's neutral) so that the take's moment closest in time to the photograph has the photograph's tone and
   colour (lightness percentiles and the colour of shadows / middle / highlights, both as an sRGB screen shows them).
4. The black: the base's flare removal is set to none and the recipe's black anchor to 0.0025 (a raw developer
   removes no flare; with the default anchor 1 % of the desk-lamp take sat at exactly 0, TOOL_PROBLEMS 32).
5. Rooms. MATCHED: the takes the artist names, or (default) the take nearest the photograph and the takes of its
   scene filmed without a break of more than 3 minutes around it. JUDGED: every other take of the shoot: it has no
   photograph, so its white balance keeps the same share of warmth the photograph asked of the matched takes (its
   own neutral moved by the same amount) and, in a night interior, it is set 0.2 stop darker (when judging, err
   darker). The reply says plainly which takes were matched and which were judged.
6. Variants: takes that carry an exposure track get the look without its area-wise Highlights step (Highlights
   point by point inside every exposure step, TOOL_PROBLEMS 38); a per-take trim of exposure and Highlights
   (TOOL_PROBLEMS 41: "her face by the lamp is blown out") makes its own variant.
7. A comparison per room: now | like the photograph | the photograph (or "judged: no photograph of this room"), all
   three as an sRGB screen shows them (the video's 2.4-gamma code converted, TOOL_PROBLEMS 37), with numbers.

API:
    match(root, req, outdir) -> {'looks', 'grades', 'matched', 'judged', 'fit', 'pictures', 'line', ...}
      req {photos: [{name: '_DSC0001' | image: path, takes?: [ids]}], clips?: [ids] (default: the shoot of the first
           photo's take), catalog?, allow?, remember?, trims?: {take: {exposure?: stops, highlights?: -100..100}},
           store?: true (put the looks in the film's look store, to be offered in the compare card)}
usage:
    photomatch.py match ROOT REQ.json OUTDIR
"""
import copy
import glob
import json
import math
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import photorecipe as PR  # noqa: E402
import recipe as rc  # noqa: E402

EXPORT_DIRS = [os.path.expanduser('~/Pictures/Kelvin Exports'), os.path.expanduser('~/Pictures')]
IMAGE_EXT = ('.jpg', '.jpeg', '.png', '.tif', '.tiff', '.heic')
BLACK_ANCHOR = 0.0025          # measured against three photographs (TOOL_PROBLEMS 32)
CALIB_EV = -0.1                # recipe exposure + base exposure - (photo Exposure - extra light): one measured pair, 14 Dec
NIGHT_DARKER = 0.2             # judged night interiors: err darker
CONTIGUOUS_S = 180.0           # a break longer than this between takes ends "the same light"
FIT_WIDTH = 320


class NotFound(ValueError):
    pass


# --------------------------------------------------------------------------------------------------- the photograph

def read_photo(catalog, name):
    """the catalog row of the photo whose file is called `name` (any extension), from a private read-only copy"""
    stem = os.path.splitext(os.path.basename(name))[0]
    with PR.private_copy(catalog) as con:
        rows = con.execute('SELECT path, capture_time, camera_model, lens, iso, aperture, shutter, has_edits, develop_json '
                           'FROM photos WHERE path LIKE ?', ('%' + stem + '%',)).fetchall()
    rows = [dict(zip(PR.ALLOWED, r)) for r in rows]
    rows = [r for r in rows if os.path.splitext(os.path.basename(r['path'] or ''))[0] == stem]
    if not rows:
        raise NotFound('I could not find a photo called %s among your edited photos' % stem)
    rows.sort(key=lambda r: -int(r.get('has_edits') or 0))
    return rows[0]


def find_image(name, dirs=None):
    """the photograph as the artist exported it (their edit, rendered): read only"""
    if os.path.isfile(name):
        return name
    stem = os.path.splitext(os.path.basename(name))[0]
    for d in dirs or EXPORT_DIRS:
        hits = [p for p in glob.glob(os.path.join(d, '**', stem + '.*'), recursive=True) if p.lower().endswith(IMAGE_EXT)]
        if hits:
            return sorted(hits, key=os.path.getmtime)[-1]
    raise NotFound('I could not find the finished picture of %s (the exported photo)' % stem)


def photo_linear(path, width=FIT_WIDTH):
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert('RGB')
        im.thumbnail((width, width))
        a = np.asarray(im, np.float64) / 255.0
    return rc.srgb_dec(a)


# ------------------------------------------------------------------------------------------------------ the takes

def _lib(root):
    with open(os.path.join(root, 'library.json')) as f:
        return json.load(f)


def _facts(c):
    f = c.get('facts') or {}
    if isinstance(f, str):
        import ast
        f = ast.literal_eval(f)
    return f


def _grade_params(c):
    g = c.get('grade') or {}
    if isinstance(g, str):
        import ast
        g = ast.literal_eval(g)
    p = dict(g.get('params') or {})
    for k in ('session', 'own_exposure', 'notes'):
        p.pop(k, None)
    return p


def _span(c):
    f = _facts(c)
    t0 = PR._iso(f.get('creation_time_utc'))
    return t0, t0 + float(f.get('duration_s') or 0)


def _tags(c):
    return set(((c.get('tags') or {}).get('auto')) or [])


def _settings(c):
    return ((_facts(c).get('camera') or {}).get('settings')) or {}


def nearest_take(lib, when, clips=None):
    """the take filmed closest to `when` (UTC seconds), trying the camera clock as it is first, then whole hours"""
    best = None
    for off in [0] + [h * s for h in range(1, 13) for s in (1, -1)]:
        for c in lib['clips']:
            if clips and c['id'] not in clips:
                continue
            try:
                a, b = _span(c)
            except (TypeError, ValueError):
                continue
            t = when + off * 3600
            d = 0.0 if a <= t <= b else min(abs(t - a), abs(t - b))
            if best is None or (d + abs(off) * 600, d) < (best[0] + abs(best[2]) * 600, best[0]):
                best = (d, c, off)
        if best and best[0] < 600 and best[2] == 0:
            break
    return best


def same_light(lib, anchor, clips):
    """the anchor's scene, filmed without a break of more than CONTIGUOUS_S around the anchor"""
    scene = anchor.get('scene')
    cs_ = sorted([c for c in lib['clips'] if c.get('scene') == scene and (not clips or c['id'] in clips)], key=lambda c: _span(c)[0])
    i = [c['id'] for c in cs_].index(anchor['id'])
    out = [anchor['id']]
    for step in (-1, 1):
        j = i
        while 0 <= j + step < len(cs_):
            a, b = (cs_[j], cs_[j + step]) if step > 0 else (cs_[j + step], cs_[j])
            if _span(b)[0] - _span(a)[1] > CONTIGUOUS_S:
                break
            j += step
            out.append(cs_[j]['id'])
    return out


def frame_code(root, c, t, width=FIT_WIDTH):
    """the cached camera (log) picture of take c nearest t seconds into it, as S-Log3 code"""
    from PIL import Image
    d = os.path.join(root, 'frames_log', c['id'])
    files = sorted(os.listdir(d))
    times = ((c.get('frames') or {}).get('times')) or list(range(len(files)))
    k = int(np.argmin([abs(float(x) - t) for x in times[:len(files)]]))
    with Image.open(os.path.join(d, files[k])) as im:
        im = im.convert('RGB')
        im.thumbnail((width, width))
        return np.asarray(im, np.float64) / 255.0, float(times[k])


# --------------------------------------------------------------------------------------------------------- the fit

def light_ratio_stops(photo, settings):
    """how many stops more light the video gathered than the photograph (shutter x ISO / f-number^2)"""
    try:
        tv = float(settings.get('shutter_s') or 0)
        tp = float(photo.get('shutter') or 0)
        iv, ip = float(settings.get('iso') or 0), float(photo.get('iso') or 0)
        nv, np_ = float(settings.get('f_number') or 0), float(photo.get('aperture') or 0)
        if min(tv, tp, iv, ip, nv, np_) <= 0:
            return None
        return math.log2((tv * iv / nv ** 2) / (tp * ip / np_ ** 2))
    except (TypeError, ValueError):
        return None


def _render_linear(code, grade, look):
    import colorsci as cs
    scene = cs.grade_stages(code, rc.technical_base(grade))['scene']
    return rc.develop(scene, look, local_highlights=False)


def _now_linear(code, base):
    import colorsci as cs
    return cs.bt1886_decode(cs.grade_transform(code, base))


def _stats(lin):
    import deliver as D
    import colorsci as cs
    return D.lab_stats(cs.linear709_to_oklab(np.clip(lin, 0, 1)))


def fit(code, base, look, photo_lin, prior_ev):
    """recipe exposure and the take's neutral that put the take's moment where the photograph is"""
    import deliver as D
    from scipy.optimize import minimize
    ref = _stats(photo_lin)
    n0 = list(base.get('neutral') or [0.0, 0.0])

    def setup(x):
        lk = copy.deepcopy(look)
        lk['recipe']['exposure'] = float(x[0])
        return dict(base, neutral=[float(x[1]), float(x[2])]), lk

    def cost(x):
        g, lk = setup(x)
        return D._dist(_stats(_render_linear(code, g, lk)), ref, w_regions=0.0) + 0.0005 * (x[0] - prior_ev) ** 2

    x0 = np.array([prior_ev, n0[0], n0[1]], float)
    before = cost(x0)
    r = minimize(cost, x0, method='Powell', options={'maxiter': 600, 'xtol': 2e-3, 'ftol': 1e-6})
    g, lk = setup(r.x)
    return {'exposure': round(float(r.x[0]), 3), 'neutral': [round(float(r.x[1]), 4), round(float(r.x[2]), 4)],
            'distance': {'prior': round(before, 4), 'fitted': round(float(r.fun), 4)}, 'grade': g, 'look': lk, 'ref': ref}


def _numbers(lin):
    s = _stats(lin)
    return {'darks': round(s['L'][1], 3), 'middle': round(s['L'][3], 3), 'brights': round(s['L'][5], 3),
            'warmth': round(float(np.mean(s['ab'][1::2])), 4), 'colour': round(s['C'][0], 4)}


# ------------------------------------------------------------------------------------------------- the variants

def held_variant(look):
    """the look for takes with an exposure track: Highlights point by point (no area-wise step)"""
    lk = copy.deepcopy(look)
    sp = lk.get('spatial') or {}
    sp.pop('local_highlights', None)
    if sp:
        lk['spatial'] = sp
    else:
        lk.pop('spatial', None)
    lk['name'] = look['name'] + '-held'
    lk['description'] = look.get('description', '') + ' For takes whose brightness is held: Highlights applied point by point.'
    return lk


def trim_variant(look, take, highlights, held):
    lk = copy.deepcopy(look)
    lk['recipe']['highlights'] = float(highlights)
    if not held and (lk.get('spatial') or {}).get('local_highlights'):
        lk['spatial']['local_highlights']['amount'] = round(float(highlights) / 100.0, 4)
    lk['name'] = '%s-%s' % (look['name'], take.lower())
    lk['description'] = look.get('description', '') + ' With Highlights %d for this take.' % round(highlights)
    return PR.finalize(lk) if not held else lk


# ---------------------------------------------------------------------------------------------------- the pictures

def _srgb8(lin):
    return (np.clip(rc.srgb_enc(np.clip(lin, 0, 1)), 0, 1) * 255 + 0.5).astype(np.uint8)


def three_up(code, base, grade, look, photo_path, out, labels):
    """now | like the photograph | the photograph (or a judged note), all as an sRGB screen shows them"""
    import colorsci as cs
    from PIL import Image, ImageDraw, ImageFont
    now = _now_linear(code, base)
    new = _render_linear(code, grade, look)
    tiles = [Image.fromarray(_srgb8(now)), Image.fromarray(_srgb8(new))]
    h = tiles[0].height
    if photo_path:
        from PIL import ImageOps
        with Image.open(photo_path) as im:
            im = ImageOps.exif_transpose(im).convert('RGB')
            tiles.append(im.resize((max(1, int(im.width * h / float(im.height))), h), Image.LANCZOS))
    else:
        t = Image.new('RGB', (tiles[0].width, h), (30, 30, 30))
        tiles.append(t)
    stem = os.path.splitext(out)[0]
    panels = {}
    for key, t in zip(('current', 'new', 'reference'), tiles):      # each panel alone too (the compare card shows them)
        if key == 'reference' and not photo_path:
            continue
        panels[key] = '%s-%s.png' % (stem, key)
        t.save(panels[key])
    W = sum(t.width for t in tiles) + 8 * (len(tiles) + 1)
    sheet = Image.new('RGB', (W, h + 44), (20, 20, 20))
    d = ImageDraw.Draw(sheet)
    try:
        f = ImageFont.truetype('/System/Library/Fonts/Helvetica.ttc', 15)
    except OSError:
        f = ImageFont.load_default()
    x = 8
    for t, lab in zip(tiles, labels):
        sheet.paste(t, (x, 36))
        d.text((x, 10), lab, font=f, fill=(235, 235, 235))
        x += t.width + 8
    sheet.save(out)
    return panels


# ---------------------------------------------------------------------------------------------------------- match

def _consent(req):
    import artistprefs
    pref = artistprefs.load().get('photo_edits') or {}
    if not pref.get('on'):
        if not req.get('allow'):
            raise PR.NeedsYes('To match the photograph I read the settings you gave it in your photo editor (read only, on this '
                              'Mac). Shall I?')
        if req.get('remember'):
            pref = artistprefs.set_pref('photo_edits', True, said='yes', catalog=req.get('catalog') or PR.DEFAULT_CATALOG)
    return req.get('catalog') or pref.get('catalog') or os.environ.get('KDL_PHOTO_CATALOG') or PR.DEFAULT_CATALOG


def match(root, req, outdir):
    t0 = time.time()
    catalog = _consent(req)
    lib = _lib(root)
    byid = {c['id']: c for c in lib['clips']}
    os.makedirs(outdir, exist_ok=True)
    photos = req.get('photos') or []
    if not photos:
        raise NotFound('which photograph should I match?')
    trims = req.get('trims') or {}
    rooms, fits, pics = [], [], {}
    look = None
    for k, ph in enumerate(photos):
        name = ph.get('name') or ph.get('image')
        row = read_photo(catalog, name)
        img = find_image(ph.get('image') or name, req.get('export_dirs'))
        sync = PR.synchronise([row])
        lk = PR.make_look(sync, req.get('look_name') or 'like-the-photograph', 'like this photograph')
        lk['video'] = dict(lk.get('video') or {}, black_anchor=BLACK_ANCHOR)
        dev = json.loads(row['develop_json'] or '{}')
        photo_ev = float(((dev.get('tone') or {}).get('exposure')) or 0.0)
        clips = req.get('clips')
        near = nearest_take(lib, float(row['capture_time']), clips)
        if near is None:
            raise NotFound('no take of the film was filmed near that photograph')
        dist_s, anchor, off_h = near
        a0, _ = _span(anchor)
        at = min(max(float(row['capture_time']) + off_h * 3600 - a0, 0.0), _span(anchor)[1] - a0)
        code, at_frame = frame_code(root, anchor, at)
        base = _grade_params(anchor)
        base.pop('black', None)
        base['flare'] = 0.0
        extra = light_ratio_stops(row, _settings(anchor))
        prior = (photo_ev - extra - float(base.get('exposure', 0.0)) + CALIB_EV) if extra is not None else PR.VIDEO_EXPOSURE
        plin = photo_linear(img)
        ft = fit(code, base, lk, plin, prior)
        takes = ph.get('takes') or same_light(lib, anchor, clips)
        room = {'photo': os.path.splitext(os.path.basename(row['path']))[0], 'anchor': anchor['id'], 'takes': takes,
                'photo_time_apart_s': round(dist_s, 1), 'clock_offset_h': off_h, 'at_s': round(at_frame, 2),
                'exposure': {'photo_slider': photo_ev, 'extra_light_stops': None if extra is None else round(extra, 3),
                             'prior': round(prior, 3), 'fitted': ft['exposure']},
                'neutral': {'base': base.get('neutral'), 'fitted': ft['neutral']},
                'distance': ft['distance'],
                'numbers': {'now': _numbers(_now_linear(code, _grade_params(anchor))),
                            'like': _numbers(_render_linear(code, ft['grade'], ft['look'])), 'photograph': _numbers(plin)}}
        rooms.append(room)
        fits.append((room, ft, anchor, code, img))
        if look is None:
            look = ft['look']
    # one look (the first photograph's settings and anchor); per take: its base with the room's neutral
    grades, judged, matched = {}, [], []
    shoot_clips = req.get('clips') or [c['id'] for c in lib['clips'] if c.get('shoot') == byid[fits[0][2]['id']].get('shoot')]
    delta = np.mean([np.array(ft['neutral']) - np.array(_grade_params(an).get('neutral') or [0, 0]) for _, ft, an, _, _ in fits], 0)
    ev_shift = {}
    for room, ft, an, _, _ in fits:
        for t in room['takes']:
            ev_shift[t] = float(ft['exposure']) - float(look['recipe']['exposure'])
    for cid in shoot_clips:
        c = byid.get(cid)
        if c is None:
            continue
        b = _grade_params(c)
        b.pop('black', None)
        b['flare'] = 0.0
        room = next((r for r in rooms if cid in r['takes']), None)
        if room is not None:
            b['neutral'] = list(room['neutral']['fitted']) if cid == room['anchor'] else \
                [round(float(x), 4) for x in np.array(b.get('neutral') or [0, 0]) + (np.array(room['neutral']['fitted']) - np.array(room['neutral']['base'] or [0, 0]))]
            b['exposure'] = round(float(b.get('exposure', 0.0)) + ev_shift.get(cid, 0.0), 3)
            matched.append(cid)
        else:
            b['neutral'] = [round(float(x), 4) for x in np.array(b.get('neutral') or [0, 0]) + delta]
            night = bool(_tags(c) & {'interior-or-night', 'low-light'})
            if night:
                b['exposure'] = round(float(b.get('exposure', 0.0)) - NIGHT_DARKER, 3)
            judged.append({'take': cid, 'night_interior': night, 'darker_by': NIGHT_DARKER if night else 0.0})
        tr = trims.get(cid) or {}
        if tr.get('exposure'):
            b['exposure'] = round(float(b.get('exposure', 0.0)) + float(tr['exposure']), 3)
        grades[cid] = b
    looks = {'main': look, 'held': held_variant(look)}
    per_take = {}
    for cid, b in grades.items():
        held = 'exposure_hold' in b
        tr = trims.get(cid) or {}
        if tr.get('highlights') is not None:
            v = trim_variant(looks['held'] if held else look, cid, tr['highlights'], held)
            looks[v['name']] = v
            per_take[cid] = v['name']
        else:
            per_take[cid] = 'held' if held else 'main'
    ld = os.path.join(outdir, 'looks')
    os.makedirs(ld, exist_ok=True)
    files = {}
    for k, lk in looks.items():
        p = os.path.join(ld, '%s.json' % (lk['name'] if k not in ('main', 'held') else lk['name']))
        with open(p, 'w') as f:
            json.dump(lk, f, indent=1)
        files[k] = p
    with open(os.path.join(outdir, 'grades.json'), 'w') as f:
        json.dump({'version': 2, 'grades': grades, 'look_of': {c: files[v] if v in files else files.get(v) for c, v in per_take.items()}}, f, indent=1)
    # the pictures: per matched room, and one judged take per other scene
    card = None
    for room, ft, an, code, img in fits:
        p = os.path.join(outdir, 'room-%s.png' % an['id'])
        panels = three_up(code, dict(_grade_params(an)), ft['grade'], ft['look'], img, p,
                          ['now', 'like the photograph', 'your photograph'])
        pics[an['id']] = p
        card = card or {'pictures': panels, 'numbers': {'current': room['numbers']['now'], 'new': room['numbers']['like'],
                                                        'reference': room['numbers']['photograph']}}
    seen_scenes = {byid[r['anchor']].get('scene') for r in rooms}
    for j in judged:
        c = byid[j['take']]
        if c.get('scene') in seen_scenes:
            continue
        seen_scenes.add(c.get('scene'))
        code, _ = frame_code(root, c, float(_facts(c).get('duration_s') or 0) / 2)
        p = os.path.join(outdir, 'judged-%s.png' % c['id'])
        three_up(code, _grade_params(c), grades[c['id']], looks['held'] if 'exposure_hold' in grades[c['id']] else look, None, p,
                 ['now', 'like the photograph (judged)', 'no photograph of this room'])
        pics[c['id']] = p
    if req.get('store'):
        for k, lk in looks.items():
            PR.store(root, lk, 'like this photograph', {'clips': shoot_clips}, 'Your own edit of one photograph, matched on the takes filmed in its light.',
                     rc.describe(lk))
    nm, nj = len(matched), len(judged)
    night = sum(1 for j in judged if j['night_interior'])
    line = ('Made from your own edit of that photograph: matched on %s filmed in the same light as it%s.' % (
        'the take' if nm == 1 else 'the %d takes' % nm,
        (' and judged on %d more: there is no photograph of their light, so I am judging, not matching; I kept the same share '
         'of warmth%s' % (nj, ' and set the night rooms a little darker' if night else '')) if nj else '')
        + ' Side by side: now, like the photograph, and your photograph.')
    res = {'card': card, 'rooms': rooms, 'matched': matched, 'judged': judged, 'grades': os.path.join(outdir, 'grades.json'), 'looks': files,
           'look_of': per_take, 'pictures': pics, 'line': line, 'took_s': round(time.time() - t0, 2),
           'not_carried': look['source'].get('not_carried'), 'catalog_read': 'a private copy, removed afterwards'}
    with open(os.path.join(outdir, 'photomatch.json'), 'w') as f:
        json.dump(res, f, indent=1)
    return res


def main(argv):
    if len(argv) < 5 or argv[1] != 'match':
        raise SystemExit('usage: photomatch.py match ROOT REQ.json OUTDIR')
    with open(argv[3]) as f:
        req = json.load(f)
    try:
        out = match(argv[2], req, argv[4])
    except PR.NeedsYes as e:
        out = {'needs_yes': True, 'text': str(e)}
    except (NotFound, PR.NoPhotos) as e:
        out = {'isError': True, 'text': str(e)}
    print(json.dumps(out, default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
