# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Stage h: the technical base grade, through a narrow boundary to the colour team's code.

The colour modules (grade.py, colorsci.py, and colorist.py / a version-2 grade format being added) are owned by another
team and change under us. This adapter only:
  - writes DIR/clips.json in the analysis-cache layout grade.py reads (clip, frames_log_dir, n_cached_frames,
    camera_settings_at_start, ...), so the solver can also be run by hand on an ingest library;
  - detects what is there (solver_info) and calls grade.measure_clip per clip (in the worker pool) and grade.solve once;
  - bakes one .cube per clip with colorsci.bake_lut;
  - makes the neutral display transform used for thumbnails and strips.
Anything missing degrades to 'no grade' with a reason; it never raises into the pipeline.
"""
import importlib
import json
import os
import re
import sys
import threading

from . import proc

AUTOEDIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _import(name):
    if AUTOEDIT not in sys.path:
        sys.path.insert(0, AUTOEDIT)
    try:
        return importlib.import_module(name)
    except Exception as e:          # noqa: BLE001 - a half-written module of another team must not stop ingest
        return e


def solver_info():
    info = {'autoedit_dir': AUTOEDIT}
    for name in ('grade', 'colorsci', 'colorist', 'looks', 'scopes', 'skin', 'shotmatch'):
        info[name] = os.path.exists(os.path.join(AUTOEDIT, name + '.py'))
    g = _import('grade') if info['grade'] else None
    usable = g is not None and not isinstance(g, Exception) and all(hasattr(g, f) for f in ('measure_clip', 'solve'))
    info['solver'] = 'grade.py measure_clip/solve' if usable else None
    if isinstance(g, Exception):
        info['error'] = repr(g)[:200]
    cs = _import('colorsci') if info['colorsci'] else None
    info['bake'] = bool(cs is not None and not isinstance(cs, Exception) and hasattr(cs, 'bake_lut') and hasattr(cs, 'write_cube'))
    if info['colorist']:
        info['note'] = 'colorist.py present: grade.py is still used for the automatic base grade (stable API)'
    if usable and hasattr(g, 'TARGET_VERSION'):
        info['grade_format_version'] = g.TARGET_VERSION
    return info


def display_lut(path, gamma, gamut):
    """Neutral display transform (camera log -> Rec.709) for thumbnails and strips; None if not a known log."""
    if gamma != 'S-Log3':
        return None
    if os.path.exists(path):
        return path
    cs = _import('colorsci')
    if isinstance(cs, Exception) or not hasattr(cs, 'bake_lut'):
        return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = '%s.%d.%d.part' % (path, os.getpid(), threading.get_ident())     # several workers may make it at once
    cs.write_cube(tmp, cs.bake_lut({'gamma': 'S-Log3', 'gamut': gamut or 'S-Gamut3'}, 33), 33, title='%s %s display transform' % (gamma, gamut))
    os.replace(tmp, path)
    return path


def cache_record(c, root):
    s = dict(c['facts'].get('camera', {}).get('settings', {}))
    lg = c['facts'].get('log', {})
    s['gamma'] = ('%s/%s' % (lg.get('gamut'), lg.get('gamma'))) if lg.get('gamma') == 'S-Log3' else lg.get('gamma')
    s['awb_mode'] = {'auto': 'Automatic', 'preset': 'Preset', 'hold': 'Hold', 'one-push': 'One Push'}.get(s.get('wb_mode'), s.get('wb_mode'))
    fr = c.get('frames') or {}
    return {'clip': c['id'], 'file': os.path.basename(c['source']['path']), 'source_path': c['source']['path'],
            'frames_log_dir': os.path.join(root, fr.get('dir', '')), 'n_cached_frames': fr.get('count', 0),
            # the moment each cached frame shows (logframes.py picks by it); absent in caches made before
            'frame_times': fr.get('times'), 'frame_times_basis': fr.get('times_basis'), 'frame_step_s': fr.get('step_s'),
            'duration_s': c['facts']['duration_s'], 'fps': c['facts']['video']['fps'], 'width': c['facts']['video']['width'],
            'height': c['facts']['video']['height'], 'creation_time_utc_container': c['facts'].get('creation_time_utc'),
            'camera_local_time': c['facts'].get('capture_local'), 'camera_model': c['facts'].get('camera', {}).get('model'),
            'camera_settings_at_start': s,
            'camera_settings_changed_during_clip': (c.get('analysis', {}).get('rtmd') or {}).get('changed', []),
            'lens_reports_aperture': s.get('f_number') is not None}


def write_cache_index(clips, root):
    recs = [cache_record(c, root) for c in clips if (c.get('frames') or {}).get('count')]
    tmp = os.path.join(root, 'clips.json.part')
    json.dump(sorted(recs, key=lambda r: r['clip']), open(tmp, 'w'), indent=1)
    os.replace(tmp, os.path.join(root, 'clips.json'))


def measure(c, root):
    """Per-clip statistics (worker thread). Returns dict or None."""
    if c['facts'].get('log', {}).get('gamma') != 'S-Log3':
        return None
    g = _import('grade')
    if isinstance(g, Exception) or not hasattr(g, 'measure_clip'):
        return None
    rec = cache_record(c, root)
    # grade.py reads the frames through an ffmpeg image pattern: a '%' (or other odd character) in the library path
    # would break it, so it gets a plain-named link to the folder
    d = rec['frames_log_dir']
    if not proc.SAFE.fullmatch(d):
        link = os.path.join(proc.tmpdir(), 'frames_' + re.sub(r'[^A-Za-z0-9_.-]', '_', c['id']))
        if not os.path.islink(link):
            os.symlink(d, link)
        rec['frames_log_dir'] = link
    return g.measure_clip(rec, {})


def solve_and_bake(stats, sessions, out_dir, size=33):
    """stats: {clip: measure result}; sessions: [[clip ids of a shoot]]. Returns {clip: grade record}."""
    g = _import('grade')
    cs = _import('colorsci')
    if isinstance(g, Exception) or not stats:
        return {}, ['solver unavailable' if isinstance(g, Exception) else 'nothing to solve']
    sessions = [[c for c in s if c in stats] for s in sessions]
    sessions = [s for s in sessions if s]
    grades, report = g.solve(stats, sessions)
    os.makedirs(os.path.join(out_dir, 'luts'), exist_ok=True)
    json.dump({'grades': grades, 'sessions': sessions, 'report': report}, open(os.path.join(out_dir, 'grades.json'), 'w'), indent=1)
    out = {}
    for cid, gr in grades.items():
        lut = None
        if not isinstance(cs, Exception) and hasattr(cs, 'bake_lut'):
            lut = os.path.join(out_dir, 'luts', cid + '.cube')
            cs.write_cube(lut + '.part', cs.bake_lut(gr, size), size, title='%s base grade' % cid)
            os.replace(lut + '.part', lut)
        out[cid] = {'params': gr, 'lut': lut}
    return out, report


def steady(lib, root):
    """Stage h, after the solve: the steady white balance per clip (wbsteady.py), grouped like the solver's lighting
    groups. Returns ({clip: wb_track}, report lines); never raises into the pipeline."""
    g = _import('grade')
    ws = _import('wbsteady')
    if isinstance(ws, Exception):
        return {}, ['steady white balance unavailable: %s' % ws]
    if isinstance(g, Exception):
        return {}, ['steady white balance: no solver']
    try:
        ids = [c['id'] for c in lib.get('clips', []) if c.get('grade')]
        groups = ws.groups_from_solver(g, ids)
        return ws.solve_library(lib, root, groups)
    except Exception as e:  # noqa: BLE001
        return {}, ['steady white balance failed: %s' % str(e)[:300]]
