#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
""""Grade it like my photos": a reader of the artist's own photo edits (their raw editor, Kelvin), and the recipe look
made from them (recipe.py), kept in the film's look store (lookauthor.py's store) and offered, never applied.

Runs ONLY when the artist asks (the chat's looks.from_photos) and only while the preference "photo_edits" is on
(artistprefs.py), or once with the artist's own yes (allow; a yes for this time only does not turn it on, "always for
my films" does: remember). It never writes the catalog, never launches the
editor, and reads a private COPY of the catalog (removed afterwards) with an SQLite authorizer that allows exactly these
columns of the table `photos` and nothing else (no faces, people, clusters, keywords, file names of other tables):

    path, capture_time, camera_model, lens, iso, aperture, shutter, has_edits, develop_json

Matching a video shoot: the shoot's time window (library.json groups.shoots start_utc / end_utc, or the clips' own start
times) against the photos' capture_time, trying whole-hour clock offsets (a camera's clock often runs in local time)
and taking the one that matches most edited photos; among folders, the one with the most matched photos, ties broken by
the place in the folder tree (shared path with the video files, a shared date in the folder names). When no edited photo
was taken during the shoot, the folder closest in time (within three days) is used and the distance said. When the
artist points at the photos ("the lake photos"), the folder whose name holds their words is used, whatever the time.

The recipe: every develop control that has the SAME value on all matched edited photos (the artist's synchronised
settings) is taken as is. Exposure and white balance are per photo by nature: left out, and reported. A control that
varies between photos (not synchronised) is taken as the median and reported as such. Parts with no meaning on video
(noise reduction, sharpening, lens, crop, transform, vignette, masks, texture / clarity / dehaze) are reported as not
carried over. No grain is added (the artist's standing preference), even if the photos had grain.

usage (JSON on stdin, JSON out):
    photorecipe.py read ROOT REQ     REQ {shoot?, clips?, photos? (the artist's words naming the photos' folder), words?,
                                          name?, catalog?, allow?: true, remember?: true}
    photorecipe.py scan REQ          REQ {catalog, start, end}  (no store; for checks)
"""
import contextlib
import json
import math
import os
import re
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import artistprefs  # noqa: E402
import recipe as rc  # noqa: E402


def _userhome(p):
    """[testhome] ~ under a test instance's own home (CFFIXED_USER_HOME, agentic/run-dev.sh), else the user's: a test
    never writes the real stores (only Apple's frameworks honour CFFIXED_USER_HOME by themselves)"""
    h = os.environ.get('CFFIXED_USER_HOME')
    return os.path.join(h, p[2:]) if h and p.startswith('~/') else os.path.expanduser(p)

DEFAULT_CATALOG = _userhome('~/Library/Application Support/Kelvin/catalog.db')
PROFILE_DIRS = [_userhome('~/Library/Application Support/Kelvin/profiles'), os.path.expanduser('~/code/kelvin/resources/profiles')]
ALLOWED = ('path', 'capture_time', 'camera_model', 'lens', 'iso', 'aperture', 'shutter', 'has_edits', 'develop_json')
MARGIN_S = 3600.0
VIDEO_EXPOSURE = -0.5      # the recipe's Exposure for video: the technical base sits about half a stop over a metered raw
PER_PHOTO = ('exposure', 'wb_temperature', 'wb_tint')
NOT_ON_VIDEO = ('texture', 'clarity', 'dehaze', 'sharpening', 'noise reduction', 'lens corrections', 'crop and transform',
                'vignette', 'masks', 'film grain')

ACCESS_LOG = []            # (action, table, column) of every read the authorizer saw (for the privacy check)


class NeedsYes(Exception):
    """Reading the photo edits is off: the artist's yes is needed (said in film words)."""


class NoPhotos(ValueError):
    pass


def profile_dirs():
    env = os.environ.get('KDL_KELVIN_PROFILES')
    return [p for p in (env.split(os.pathsep) if env else PROFILE_DIRS) if p]


# ------------------------------------------------------------------------------------------------- the catalog, read only

def _authorizer(action, a1, a2, dbname, source):
    # sqlite3 action codes: 20 = SQLITE_READ (table, column), 21 = SQLITE_SELECT, 31 = SQLITE_FUNCTION
    if action == sqlite3.SQLITE_READ:
        ACCESS_LOG.append(('read', a1, a2))
        if a1 == 'photos' and a2 in ALLOWED:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    if action in (sqlite3.SQLITE_SELECT, getattr(sqlite3, 'SQLITE_FUNCTION', 31)):
        return sqlite3.SQLITE_OK
    ACCESS_LOG.append(('other', action, a1))
    return sqlite3.SQLITE_DENY


@contextlib.contextmanager
def private_copy(catalog):
    """A copy of the catalog (and its write-ahead log) in a private folder, removed afterwards."""
    if not os.path.isfile(catalog):
        raise NoPhotos('the photo catalog was not found')
    d = tempfile.mkdtemp(prefix='kdl-photoedits-')
    os.chmod(d, 0o700)
    try:
        dst = os.path.join(d, 'catalog.db')
        shutil.copyfile(catalog, dst)
        for ext in ('-wal', '-shm'):
            if os.path.exists(catalog + ext):
                shutil.copyfile(catalog + ext, dst + ext)
        con = sqlite3.connect(dst)
        try:
            con.set_authorizer(_authorizer)
            yield con
        finally:
            con.close()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def read_edited(catalog, t0, t1):
    """Edited photos with capture_time in [t0, t1] (catalog seconds): dicts of the ALLOWED columns."""
    with private_copy(catalog) as con:
        rows = con.execute('SELECT path, capture_time, camera_model, lens, iso, aperture, shutter, has_edits, develop_json '
                           'FROM photos WHERE has_edits = 1 AND capture_time BETWEEN ? AND ?', (int(t0), int(t1))).fetchall()
    return [dict(zip(ALLOWED, r)) for r in rows]


# ----------------------------------------------------------------------------------------------------- the video shoot

def _iso(s):
    import datetime as dt
    d = dt.datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.timestamp()


def shoot_window(root, shoot=None, clips=None):
    """(start, end, video folders, title) of a shoot (title or id) or of some clips, from the film's library."""
    with open(os.path.join(root, 'library.json')) as f:
        lib = json.load(f)
    byid = {c['id']: c for c in lib.get('clips', [])}
    shoots = (lib.get('groups') or {}).get('shoots', [])
    titles = {s['id']: s.get('title') for s in (lib.get('summary') or {}).get('shoots', [])}
    if clips:
        members, title = [byid[c] for c in clips if c in byid], 'these shots'
        if not members:
            raise NoPhotos('none of those shots is in the film')
        sys.path.insert(0, HERE)
        from ingest import group
        starts = [group.start_time(c)[0] for c in members]
        t0, t1 = min(starts), max(s + c['facts']['duration_s'] for s, c in zip(starts, members))
    else:
        want = (shoot or '').strip().lower()
        if want.endswith(' shoot'):
            want = want[:-6].strip()
        pick = None
        for s in shoots:
            if not want or want in (s['id'].lower(), str(titles.get(s['id']) or s.get('title') or '').lower()):
                pick = s
                break
        if pick is None:
            if len(shoots) == 1:
                pick = shoots[0]
            else:
                raise NoPhotos('which shoot? (%s)' % ', '.join(str(titles.get(s['id']) or s.get('title') or s['id']) for s in shoots))
        members = [byid[c] for c in pick['clips'] if c in byid]
        t0, t1 = _iso(pick['start_utc']), _iso(pick['end_utc'])
        title = titles.get(pick['id']) or pick.get('title') or pick['id']
    folders = sorted({os.path.dirname(c['source']['path']) for c in members})
    return t0, t1, folders, title


def _dates(path):
    return set(re.findall(r'(20\d\d)[-_.]?([01]\d)[-_.]?([0-3]\d)', path))


def _place_score(photo_folder, video_folders):
    best = 0
    for v in video_folders:
        common = os.path.commonpath([photo_folder, v]) if os.path.isabs(photo_folder) == os.path.isabs(v) else ''
        s = len([p for p in common.split(os.sep) if p])
        if _dates(photo_folder) & _dates(v):
            s += 10
        best = max(best, s)
    return best


NEAREST_S = 72 * 3600.0     # no photo during the shoot: the nearest edited folder within this, said so


def match_folder(photos, words):
    """The artist pointed at the photos ("the lake photos"): edited photos whose folder name holds their words
    (case ignored); the folder with the most of them. (photos, folder)."""
    w = [x for x in str(words or '').lower().replace('photos', ' ').replace('folder', ' ').split() if len(x) > 1]
    by = {}
    for p in photos:
        f = os.path.dirname(p['path'])
        name = os.path.basename(f).lower()
        if w and all(x in name for x in w):
            by.setdefault(f, []).append(p)
    if not by:
        return [], None
    f = max(by, key=lambda k: len(by[k]))
    return by[f], f


def nearest(photos, t0, t1, limit=NEAREST_S):
    """No edited photo during the shoot: the folder whose edited photos are closest in time (within `limit`).
    (photos, folder, hours apart) or ([], None, None)."""
    by = {}
    for p in photos:
        if p['capture_time'] is None:
            continue
        d = max(t0 - p['capture_time'], p['capture_time'] - t1, 0.0)
        if d <= limit:
            by.setdefault(os.path.dirname(p['path']), []).append((d, p))
    if not by:
        return [], None, None
    f = min(by, key=lambda k: (min(d for d, _ in by[k]), -len(by[k])))
    return [p for _, p in by[f]], f, round(min(d for d, _ in by[f]) / 3600.0, 1)


def match(photos, t0, t1, video_folders, margin=MARGIN_S):
    """The edited photos of the shoot: (photos, offset hours, folder, other folders). photos carry capture_time in the
    catalog's seconds; the best whole-hour offset (catalog clock minus UTC) is chosen."""
    best = None
    for off in sorted(range(-14, 15), key=abs):
        lo, hi = t0 - margin + off * 3600, t1 + margin + off * 3600
        inside = [p for p in photos if p['capture_time'] is not None and lo <= p['capture_time'] <= hi]
        exact = sum(1 for p in inside if t0 + off * 3600 <= p['capture_time'] <= t1 + off * 3600)
        if best is None or (len(inside), exact) > (len(best[1]), best[2]):
            best = (off, inside, exact)
    off, inside, _ = best
    if not inside:
        return [], 0, None, []
    by = {}
    for p in inside:
        by.setdefault(os.path.dirname(p['path']), []).append(p)
    ranked = sorted(by, key=lambda f: (len(by[f]), _place_score(f, video_folders)), reverse=True)
    return by[ranked[0]], off, ranked[0], [(f, len(by[f])) for f in ranked[1:]]


# -------------------------------------------------------------------------------------------------------- the recipe

def _flat(dev):
    """The develop controls the recipe can carry, flattened: name -> value (lists for HSL, [hue, sat] for grading)."""
    t = dev.get('tone') or {}
    pr = dev.get('presence') or {}
    hsl = dev.get('hsl') or {}
    cg = dev.get('color_grading') or {}
    wb = dev.get('wb') or {}
    out = {'exposure': t.get('exposure', 0.0), 'contrast': t.get('contrast', 0.0), 'highlights': t.get('highlights', 0.0),
           'shadows': t.get('shadows', 0.0), 'whites': t.get('whites', 0.0), 'blacks': t.get('blacks', 0.0),
           'vibrance': pr.get('vibrance', 0.0), 'saturation': pr.get('saturation', 0.0),
           'hsl_hue': list(hsl.get('hue') or [0.0] * 8), 'hsl_sat': list(hsl.get('saturation') or [0.0] * 8),
           'hsl_lum': list(hsl.get('luminance') or [0.0] * 8), 'blending': cg.get('blending', 50.0), 'balance': cg.get('balance', 0.0),
           'wb_temperature': wb.get('temperature'), 'wb_tint': wb.get('tint'), 'profile': dev.get('profile') or 'Standard'}
    for zone in ('shadows', 'midtones', 'highlights', 'global'):
        z = cg.get(zone) or {}
        out['grade_' + zone] = [float(z.get('hue', 0.0)), float(z.get('saturation', 0.0))]
        if z.get('luminance'):
            out['grade_%s_luminance' % zone] = z['luminance']
    ignored = []
    for k in ('texture', 'clarity', 'dehaze'):
        if pr.get(k):
            ignored.append(k)
    if any((dev.get('sharpening') or {}).get(k) for k in ('amount',)):
        ignored.append('sharpening')
    if any(v for k, v in (dev.get('noise_reduction') or {}).items() if k in ('luminance', 'color')):
        ignored.append('noise reduction')
    if (dev.get('effects') or {}).get('vignette_amount'):
        ignored.append('vignette')
    if (dev.get('effects') or {}).get('grain_amount'):
        ignored.append('film grain')
    if dev.get('masks'):
        ignored.append('masks')
    tc = dev.get('tone_curve') or {}
    if tc and (any(tc.get('parametric') or []) or len(tc.get('rgb') or []) > 2):
        ignored.append('tone curve')
    return out, ignored


def _same(vals):
    a = vals[0]
    for b in vals[1:]:
        if isinstance(a, list):
            if len(a) != len(b) or any(abs(float(x) - float(y)) > 1e-3 for x, y in zip(a, b)):
                return False
        elif isinstance(a, (int, float)) and isinstance(b, (int, float)):
            if abs(a - b) > 1e-3:
                return False
        elif a != b:
            return False
    return True


def _median(vals):
    if isinstance(vals[0], list):
        return [round(statistics.median(float(v[i]) for v in vals), 3) for i in range(len(vals[0]))]
    return round(statistics.median(float(v) for v in vals if v is not None), 3) if any(v is not None for v in vals) else None


def synchronise(photos):
    """{'controls': {...}, 'synchronised': [names], 'varied': {name: [min, max]}, 'per_photo': {...}, 'not_carried': [...],
    'profile', 'camera', 'wb_kelvin'} from the matched photos' develop settings."""
    flats, ignored = [], set()
    for p in photos:
        try:
            dev = json.loads(p['develop_json'] or '{}')
        except ValueError:
            continue
        f, ig = _flat(dev)
        flats.append(f)
        ignored.update(ig)
    if not flats:
        raise NoPhotos('the photos of that shoot have no edits I can read')
    controls, synced, varied = {}, [], {}
    for k in flats[0]:
        vals = [f.get(k) for f in flats]
        if k in PER_PHOTO or k == 'profile' or k.endswith('_luminance'):
            continue
        if _same(vals):
            controls[k] = vals[0]
            synced.append(k)
        else:
            controls[k] = _median(vals)
            nums = [v if not isinstance(v, list) else sum(abs(float(x)) for x in v) for v in vals]
            varied[k] = [round(min(nums), 2), round(max(nums), 2)]
    per = {}
    for k in PER_PHOTO:
        vals = [f.get(k) for f in flats if f.get(k) is not None]
        if vals:
            per[k] = [round(min(vals), 2), round(max(vals), 2)]
    temps = [f['wb_temperature'] for f in flats if f.get('wb_temperature')]
    profiles = sorted({f['profile'] for f in flats})
    cams = sorted({p.get('camera_model') or '' for p in photos})
    return {'controls': controls, 'synchronised': synced, 'varied': varied, 'per_photo': per,
            'not_carried': sorted(ignored), 'profile': profiles[0] if profiles else 'Standard', 'profiles': profiles,
            'camera': cams[0] if cams else '', 'wb_kelvin': round(statistics.median(temps), 1) if temps else 5500.0,
            'photos': len(flats)}


def _make_of(model):
    m = (model or '').upper()
    if m.startswith(('ILCE', 'DSC', 'NEX', 'ZV', 'ILME', 'SLT')):
        return 'sony'
    for make in ('canon', 'nikon', 'fujifilm', 'panasonic', 'olympus', 'leica'):
        if make in m.lower():
            return make
    return ''


def resolve_profile(camera, name='Standard'):
    """(profile dict for the recipe, words about which profile). Kelvin's own rule: the camera's own profile when it
    ships one, else the maker's generic profile, else no profile (identity curve)."""
    cands = []
    for d in profile_dirs():
        if os.path.isdir(d):
            cands += [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith('.json')]
    own, generic = None, None
    make = _make_of(camera)
    for p in cands:
        try:
            with open(p) as f:
                j = json.load(f)
        except (OSError, ValueError):
            continue
        if camera and str(j.get('camera', '')).lower() == camera.lower():
            own = own or j
        if make and j.get('kind') == 'generic' and make in os.path.basename(p).lower():
            generic = generic or j
    j = own or generic
    if not j:
        return None, 'no camera profile found: the straight tone curve is used'
    prof = {'name': j.get('name', ''), 'tone_curve': (j.get('tone_curve') or {}).get('y') or [0.0, 1.0],
            'exposure_offset': float(j.get('exposure_offset') or 0.0), 'chroma_gain': float(j.get('chroma_gain') or 1.0),
            'highlight_fade': j.get('highlight_fade') or [0.0, 0.0]}
    if j.get('hsm'):
        prof['hsm'] = {k: j['hsm'][k] for k in ('hue_div', 'sat_div', 'val_div', 'tables')}
        prof['illuminants'] = [{'cct': float(i['cct'])} for i in j.get('illuminants') or []]
    why = ('the camera\'s own profile (%s)' % prof['name']) if own else ('%s (the editor has no profile of its own for this camera)' % prof['name'])
    return prof, why


def make_look(sync, name='photo-recipe', words=''):
    c = sync['controls']
    rec = {'exposure': VIDEO_EXPOSURE, 'wb_kelvin': float(min(max(sync['wb_kelvin'], 2000), 50000))}
    for k in ('contrast', 'shadows', 'whites', 'blacks', 'saturation', 'vibrance', 'blending', 'balance', 'highlights'):
        if c.get(k) is not None:
            rec[k] = float(c[k])
    for k in ('hsl_hue', 'hsl_sat', 'hsl_lum'):
        if c.get(k) is not None:
            rec[k] = [float(x) for x in c[k]]
    for z in ('shadows', 'midtones', 'highlights', 'global'):
        v = c.get('grade_' + z)
        if v is not None:
            rec['grade_' + z] = [float(v[0]) % 360.0, float(v[1])]
    prof, why = resolve_profile(sync['camera'], sync['profile'])
    look = {'name': name, 'type': 'recipe', 'version': 1, 'strength': 1.0,
            'description': 'Your photo edits of this shoot on the video: %s.' % rc.describe({'recipe': rec}),
            'recipe': rec, 'video': {'black_anchor': rc.BLACK_ANCHOR, 'raw_grey': rc.RAW_GREY},
            'source': {'photos': sync['photos'], 'synchronised': sync['synchronised'], 'varied': sync['varied'],
                       'per_photo_left_out': sync['per_photo'], 'not_carried': sync['not_carried'],
                       'profile': why, 'said': words[:300]}}
    if prof:
        look['profile'] = prof
    hl = rec.get('highlights', 0.0)
    if hl:
        rec['highlights'] = hl
        look['spatial'] = {'local_highlights': {'amount': round(hl / 100.0, 4), 'radius': rc.HL_RADIUS, 'eps': rc.HL_EPS}}
    return finalize(look)


def finalize(look):
    """Derived numbers the compare view needs (the local Highlights' offset), kept in step with the controls."""
    lh = (look.get('spatial') or {}).get('local_highlights')
    if lh is not None:
        r = rc.controls(look)
        lh['amount'] = round(float(r.get('highlights', 0.0)) / 100.0, 4)
        p = rc.hl_params(dict(look, strength=1.0), {'exposure': 0.0})
        if p:
            lh['ev_offset'] = round(p['ev_offset'], 6)
        else:
            look['spatial'].pop('local_highlights')
            if not look['spatial']:
                look.pop('spatial')
    return look


FILM_WORDS = {'hsl_hue': 'colour hues', 'hsl_sat': 'colour richness', 'hsl_lum': 'colour brightness', 'grade_shadows': 'shadow tint',
              'grade_highlights': 'highlight tint', 'whites': 'whites', 'blacks': 'blacks'}


def summary_words(sync, folder_count, offset_h, others):
    s = 'Read the edits of %d photo%s of this shoot' % (sync['photos'], '' if sync['photos'] == 1 else 's')
    keep = [k for k in sync['synchronised'] if k in ('contrast', 'highlights', 'shadows', 'whites', 'blacks', 'saturation', 'vibrance',
                                                      'hsl_hue', 'hsl_sat', 'hsl_lum', 'grade_shadows', 'grade_highlights')]
    lines = [s + '.']
    if keep:
        lines.append('Same on every photo (taken): %s.' % ', '.join(FILM_WORDS.get(k, k.replace('_', ' ')) for k in keep))
    if sync['varied']:
        lines.append('Different from photo to photo (the middle value is used): %s.' % ', '.join(FILM_WORDS.get(k, k.replace('_', ' ')) for k in sync['varied']))
    if sync['per_photo']:
        lines.append('Set per photo, left out (the video keeps its own): %s.' % ', '.join(k.replace('wb_', 'white balance ') for k in sync['per_photo']))
    if sync['not_carried']:
        lines.append('Not carried to video: %s.' % ', '.join(sync['not_carried']))
    if others:
        lines.append('Photos in %d other folder%s at the same time were not used.' % (len(others), '' if len(others) == 1 else 's'))
    return ' '.join(lines)


# --------------------------------------------------------------------------------------------------------- the store

def _content(look):
    d = {k: v for k, v in look.items() if k not in ('name', 'version', 'description', 'words', 'made', 'at')}
    if isinstance(d.get('source'), dict):
        d['source'] = {k: v for k, v in d['source'].items() if k != 'said'}
    return json.dumps(d, sort_keys=True)


def store(root, look, words, where, feel, technical):
    import lookauthor as la
    with la._locked(root):
        idx = la._index(root)
        d = la._dir(root)
        os.makedirs(d, exist_ok=True)
        taken = set(idx['looks']) | {n for n in os.listdir(d) if os.path.isdir(os.path.join(d, n))}
        want = _content(look)
        for s, e in idx['looks'].items():   # asking again with the same photos and settings makes no copy
            if e.get('kind') != 'recipe' or e.get('variant_of'):
                continue
            try:
                with open(la.version_file(root, s, e['current'])) as f:
                    if _content(json.load(f)) == want:
                        return s, la._entry_out(root, s, e)
            except (OSError, ValueError):
                continue
        slug = la.slug_of(look['name'], taken)
        look = dict(look, name=slug, version=1)
        la._write_new(la.version_file(root, slug, 1), look)
        now = time.time()
        idx['looks'][slug] = {'title': la._title(slug), 'feel': feel, 'technical': technical, 'words': words, 'for': where or {},
                              'group': 'photos.%d' % int(now * 1000), 'current': 1, 'kept': False, 'made': now, 'kind': 'recipe',
                              'versions': [{'v': 1, 'words': words, 'checks': {}, 'at': now, 'feel': feel, 'technical': technical}]}
        la._save_index(root, idx)
        return slug, la._entry_out(root, slug, idx['looks'][slug])


def read(root, req):
    words = str(req.get('words') or '')
    pref = artistprefs.load().get('photo_edits') or {}
    if not pref.get('on'):
        if not req.get('allow'):
            raise NeedsYes('Reading your photo edits is off. Shall I read the edits you made to the photos of this shoot (read '
                           'only, on this Mac) and make a look from them?')
        if req.get('remember'):   # "always for my films"; a plain yes is for this time only
            pref = artistprefs.set_pref('photo_edits', True, said=words or 'yes', catalog=req.get('catalog') or pref.get('catalog') or DEFAULT_CATALOG)
    catalog = req.get('catalog') or pref.get('catalog') or os.environ.get('KDL_PHOTO_CATALOG') or DEFAULT_CATALOG
    t0, t1, folders, title = shoot_window(root, req.get('shoot'), req.get('clips'))
    how, apart = 'time', None
    if req.get('photos'):
        photos = read_edited(catalog, 0, 2 ** 62)
        used, folder = match_folder(photos, req['photos'])
        off, others, how = 0, [], 'named'
        if not used:
            raise NoPhotos('I found no edited photos in a folder called "%s"' % req['photos'])
    else:
        photos = read_edited(catalog, t0 - NEAREST_S - 15 * 3600, t1 + NEAREST_S + 15 * 3600)
        used, off, folder, others = match(photos, t0, t1, folders)
        if not used:
            used, folder, apart = nearest(photos, t0, t1)
            off, others, how = 0, [], 'nearest'
        if not used:
            raise NoPhotos('I found no edited photos taken during the %s shoot or within three days of it; which photos should I '
                           'use (the folder\'s name)?' % title)
    sync = synchronise(used)
    name = str(req.get('name') or 'like-my-photos')
    look = make_look(sync, name, words)
    feel = 'Your own photo edits of this shoot, on the video.'
    technical = rc.describe(look)
    where = {k: req[k] for k in ('shoot', 'clips', 'scene', 'sequence') if req.get(k)}
    slug, entry = store(root, look, words or 'like my photos', where, feel, technical)
    return {'look': entry, 'slug': slug, 'photos': sync['photos'], 'synchronised': sync['synchronised'], 'varied': sync['varied'],
            'per_photo_left_out': sync['per_photo'], 'not_carried': sync['not_carried'], 'profile': look['source']['profile'],
            'clock_offset_hours': off, 'other_folders': len(others), 'shoot': title, 'matched_by': how, 'hours_apart': apart,
            'text': (('The photos closest in time were taken about %g hours away from the shoot. ' % apart) if how == 'nearest' else '')
            + summary_words(sync, 1, off, others)}


def main(argv):
    cmd = argv[1]
    if cmd == 'read':
        root, src = argv[2], argv[3]
        req = json.load(sys.stdin if src == '-' else open(src))
        try:
            out = read(root, req)
        except NeedsYes as e:
            out = {'needs_yes': True, 'text': str(e)}
        except NoPhotos as e:
            out = {'isError': True, 'text': str(e)}
    elif cmd == 'scan':
        req = json.load(sys.stdin if argv[2] == '-' else open(argv[2]))
        photos = read_edited(req['catalog'], req['start'] - 20 * 3600, req['end'] + 20 * 3600)
        used, off, folder, others = match(photos, req['start'], req['end'], req.get('folders') or [])
        out = synchronise(used) if used else {'photos': 0}
        out.update(offset_hours=off, folder=folder, access=sorted({'%s.%s' % (a[1], a[2]) for a in ACCESS_LOG if a[0] == 'read'}))
    else:
        raise SystemExit('usage: photorecipe.py read ROOT REQ | scan REQ')
    json.dump(out, sys.stdout)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
