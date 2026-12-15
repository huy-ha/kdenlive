#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
""""Grade these takes like this photograph of mine" (agentic/autoedit/photomatch.py).

  python3 agentic/dev/tooltests/photomatch.py --out DIR

SYNTHETIC data only: a Kelvin-style catalog with one edited photo (and face / people tables that must never be read),
a film library of three takes (two filmed back to back in one light, one later in a night room), their cached camera
pictures, and the "photograph": the first take's picture developed with KNOWN settings (recipe exposure and white
balance) and saved as the artist's exported JPEG. Checked:
  fit        the recipe exposure and the white balance are found again (within 0.08 stop / 0.04)
  rooms      the take filmed back to back is matched, the later night take is judged: its warmth moved by the same
             amount and 0.2 stop darker; the reply says "judging, not matching"
  variants   a take with an exposure track gets the look without the area-wise Highlights; a trim (exposure,
             Highlights) for one take makes its own variant with those values
  black      flare removal off, black anchor 0.0025
  pictures   one comparison for the matched light, one for the judged room, three panels each
  privacy    only photos.(path, capture_time, camera_model, lens, iso, aperture, shutter, has_edits, develop_json) read;
             the catalog and its side files byte-identical afterwards; the private copy gone
  consent    with the preference off and no yes: it asks, and reads nothing
  words      no take ids, file names or computer words in the reply
Writes DIR/photomatch.json. Exit code 0 when every check passed.
"""
import argparse
import datetime as dt
import glob
import hashlib
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
AUTOEDIT = os.path.abspath(os.path.join(HERE, '..', '..', 'autoedit'))
sys.path.insert(0, AUTOEDIT)
FAILS, RESULTS = [], {}
T0 = 1797136000            # a capture time (UTC seconds)
TRUE_EV, TRUE_N = 0.35, [0.22, -0.05]


def check(name, ok, detail=''):
    print('%s %s %s' % ('PASS' if ok else 'FAIL', name, detail), flush=True)
    RESULTS.setdefault('checks', []).append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:3000]})
    if not ok:
        FAILS.append(name)


def sha(p):
    return hashlib.sha1(open(p, 'rb').read()).hexdigest() if os.path.exists(p) else None


def develop_json():
    return json.dumps({'version': 2, 'profile': 'Standard', 'wb': {'mode': 'Custom', 'temperature': 2800.0, 'tint': 10.0},
                       'tone': {'exposure': 0.8, 'contrast': 20.0, 'highlights': -60.0, 'shadows': 10.0, 'whites': 10.0, 'blacks': 0.0},
                       'presence': {'vibrance': 0.0, 'saturation': -15.0},
                       'hsl': {'hue': [0, -3, -8, -16, 0, 0, 0, 0], 'saturation': [0] * 8, 'luminance': [0] * 8},
                       'color_grading': {'shadows': {'hue': 20.0, 'saturation': 20.0}, 'highlights': {'hue': 190.0, 'saturation': 12.0},
                                         'midtones': {}, 'global': {}, 'blending': 50.0, 'balance': 0.0},
                       'sharpening': {'amount': 30.0}, 'noise_reduction': {'luminance': 20.0}})


def make_catalog(path):
    con = sqlite3.connect(path)
    con.executescript('''
      CREATE TABLE photos (id INTEGER PRIMARY KEY, path TEXT, capture_time INTEGER, camera_model TEXT, lens TEXT, iso INTEGER,
        aperture REAL, shutter REAL, has_edits INTEGER, develop_json TEXT, gps_lat REAL, gps_lon REAL);
      CREATE TABLE faces (id INTEGER PRIMARY KEY, photo_id INTEGER, embedding BLOB);
      CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT);
      PRAGMA journal_mode=WAL;''')
    con.execute("INSERT INTO people VALUES (1, 'dummy')")
    con.execute("INSERT INTO faces VALUES (1, 1, x'00')")
    con.execute('INSERT INTO photos (path, capture_time, camera_model, lens, iso, aperture, shutter, has_edits, develop_json, gps_lat, gps_lon) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?)', ('/Photos/evening/DSC09001.ARW', T0 + 20, 'ILME-FX3A', 'FE 35mm', 800, 1.4, 0.008, 1,
                                                   develop_json(), 1.0, 2.0))
    con.execute('INSERT INTO photos (path, capture_time, camera_model, lens, iso, aperture, shutter, has_edits, develop_json) '
                'VALUES (?,?,?,?,?,?,?,?,?)', ('/Photos/evening/DSC09002.ARW', T0 + 40, 'ILME-FX3A', 'FE 35mm', 800, 1.4, 0.008, 0, None))
    con.commit()
    con.close()


def iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000000Z')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    os.environ['KDL_ARTIST_PREFS'] = os.path.join(out, 'prefs.json')
    os.environ.pop('KDL_ARTIST_MEMORY', None)
    os.environ['TMPDIR'] = os.path.join(out, 'tmp')
    os.makedirs(os.environ['TMPDIR'], exist_ok=True)
    tempfile.tempdir = os.environ['TMPDIR']
    spec = importlib.util.spec_from_file_location('recipe_check', os.path.join(HERE, 'recipe.py'))
    RCK = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(RCK)
    import photomatch as PM
    import photorecipe as PR
    import recipe as rc
    from PIL import Image

    cat = os.path.join(out, 'catalog.db')
    for f in glob.glob(cat + '*'):
        os.remove(f)
    make_catalog(cat)
    before = {e: sha(cat + e) for e in ('', '-wal', '-shm')}
    root = os.path.join(out, 'film')
    code = RCK.synth_log_picture(320, 180)
    base0 = {'version': 2, 'gamma': 'S-Log3', 'gamut': 'S-Gamut3.Cine', 'exposure': -0.4, 'neutral': [0.1, -0.15], 'saturation': 1.0,
             'black': [0.004] * 3, 'clip_code': 0.8824}
    clips = []
    specs = [('T1', T0, 'scene-1', {}, []), ('T2', T0 + 70, 'scene-1', {'exposure_hold': {'times': [0, 5], 'e': [0, 0.5]}}, []),
             ('T3', T0 + 1800, 'scene-2', {'neutral': [0.18, -0.27], 'exposure': -0.8}, ['interior-or-night', 'low-light'])]
    for cid, t, scene, extra, tags in specs:
        d = os.path.join(root, 'frames_log', cid)
        os.makedirs(d, exist_ok=True)
        for k in range(6):
            Image.fromarray((np.clip(code, 0, 1) * 255 + 0.5).astype(np.uint8)).save(os.path.join(d, '%05d.jpg' % (k + 1)), quality=97)
        clips.append({'id': cid, 'name': cid + '.MP4', 'scene': scene, 'shoot': 'shoot-1',
                      'facts': {'creation_time_utc': iso(t), 'duration_s': 60.0,
                                'camera': {'settings': {'f_number': 1.4, 'shutter': '1/48', 'shutter_s': 1 / 48.0, 'iso': 800}}},
                      'frames': {'times': [float(k) for k in range(6)]}, 'grade': {'params': dict(base0, **extra)}, 'tags': {'auto': tags}})
    json.dump({'clips': clips, 'groups': {'shoots': []}}, open(os.path.join(root, 'library.json'), 'w'))
    # the photograph: T1's picture at 20 s (frame 0 here) developed with the TRUE settings, as an sRGB JPEG
    sync = PR.synchronise([{'develop_json': develop_json(), 'camera_model': 'ILME-FX3A'}])
    look = PR.make_look(sync, 'truth')
    look['video'] = dict(look['video'], black_anchor=PM.BLACK_ANCHOR)
    look['recipe']['exposure'] = TRUE_EV
    jcode = np.asarray(Image.open(os.path.join(root, 'frames_log', 'T1', '00001.jpg')), float) / 255
    g_true = dict({k: v for k, v in base0.items() if k != 'black'}, flare=0.0, neutral=TRUE_N)
    lin = PM._render_linear(jcode, g_true, look)
    exp_dir = os.path.join(out, 'exports')
    os.makedirs(exp_dir, exist_ok=True)
    Image.fromarray((np.clip(rc.srgb_enc(lin), 0, 1) * 255 + 0.5).astype(np.uint8)).save(os.path.join(exp_dir, 'DSC09001.jpg'), quality=97)

    req = {'photos': [{'name': 'DSC09001'}], 'catalog': cat, 'export_dirs': [exp_dir]}
    PR.ACCESS_LOG.clear()
    try:
        PM.match(root, req, os.path.join(out, 'no'))
        asked = False
    except PR.NeedsYes as e:
        asked = 'Shall I' in str(e)
    check('consent: with the preference off and no yes it asks and reads nothing', asked and not PR.ACCESS_LOG, PR.ACCESS_LOG[:3])

    req.update(allow=True, trims={'T2': {'exposure': -0.3, 'highlights': -90}})
    res = PM.match(root, req, os.path.join(out, 'match'))
    room = res['rooms'][0]
    RESULTS['room'] = room
    check('fit: the recipe exposure found again (within 0.08 stop)', abs(room['exposure']['fitted'] - TRUE_EV) < 0.08, room['exposure'])
    check('fit: the white balance found again (within 0.04)', max(abs(x - y) for x, y in zip(room['neutral']['fitted'], TRUE_N)) < 0.04, room['neutral'])
    check('fit: closer to the photograph than the prior', room['distance']['fitted'] < room['distance']['prior'], room['distance'])
    grades = json.load(open(res['grades']))['grades']
    check('rooms: the back-to-back take is matched, the later night take judged', res['matched'] == ['T1', 'T2'] and [j['take'] for j in res['judged']] == ['T3'],
          (res['matched'], res['judged']))
    d_n = np.array(room['neutral']['fitted']) - np.array(base0['neutral'])
    want3 = np.array([0.18, -0.27]) + d_n
    check('judged: the same share of warmth (its neutral moved by the same amount) and 0.2 stop darker',
          np.allclose(grades['T3']['neutral'], want3, atol=1e-3) and abs(grades['T3']['exposure'] - (-0.8 - 0.2)) < 1e-6, grades['T3'])
    check('judged: said in words ("judging, not matching")', 'judging, not matching' in res['line'], res['line'])
    check('black: flare removal off, black anchor 0.0025', all(g.get('flare') == 0.0 and 'black' not in g for g in grades.values())
          and json.load(open(res['looks']['main']))['video']['black_anchor'] == 0.0025)
    held = json.load(open(res['looks']['held']))
    check('variants: the held take\'s look has no area-wise Highlights', 'local_highlights' not in (held.get('spatial') or {})
          and 'local_highlights' in (json.load(open(res['looks']['main'])).get('spatial') or {}))
    tv = [k for k in res['looks'] if k not in ('main', 'held')]
    tl = json.load(open(res['looks'][tv[0]])) if tv else {}
    check('variants: a trim makes its own look (Highlights -90) and moves that take\'s exposure',
          tv and tl['recipe']['highlights'] == -90.0 and res['look_of']['T2'] == tv[0]
          and abs(grades['T2']['exposure'] - (-0.4 + (room['exposure']['fitted'] - json.load(open(res['looks']['main']))['recipe']['exposure']) - 0.3)) < 1e-3,
          (tv, res['look_of'], grades['T2']))
    pics = res['pictures']
    sizes = {k: Image.open(v).size for k, v in pics.items()}
    check('pictures: one for the matched light, one for the judged room', set(pics) == {'T1', 'T3'}, sizes)
    acc = sorted({'%s.%s' % (x[1], x[2]) for x in PR.ACCESS_LOG if x[0] == 'read'})
    allowed = {'photos.' + c for c in PR.ALLOWED}
    check('privacy: only the allowed columns of photos were read', acc and set(acc) <= allowed and not [x for x in PR.ACCESS_LOG if x[0] == 'other'], acc)
    check('privacy: the catalog and its side files are unchanged', before == {e: sha(cat + e) for e in ('', '-wal', '-shm')})
    check('privacy: the private copy is gone', not glob.glob(os.path.join(os.environ['TMPDIR'], 'kdl-photoedits-*')))
    for w in ('T1', 'T3', 'DSC', '.jpg', 'file', 'folder', 'catalog', 'LUT', 'neutral'):
        check('words: no "%s"' % w, w not in res['line'], res['line'])
    RESULTS['failed'] = FAILS
    json.dump(RESULTS, open(os.path.join(out, 'photomatch.json'), 'w'), indent=1, default=str)
    print('photomatch: %d checks, %d failed' % (len(RESULTS['checks']), len(FAILS)))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
