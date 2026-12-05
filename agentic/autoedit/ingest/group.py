# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Stage c: shoots and scenes.

Method (chosen from the prototype evaluation of time, camera-settings, colour/audio and visual-embedding groupings:
capture time alone recovered the five shoots of the test library exactly, robustly over a wide plateau of thresholds,
and it needs only stage a, so the grouping is known seconds after the drop):
  shoot  = clips of one camera whose idle gap (start of a clip - end of the previous one) is below 2 h
  scene  = inside a shoot, a new scene at an idle gap above 5 min, or where the lens changes (anamorphic / spherical),
           or where the white-balance setting jumps by more than 1500 K (a move between interior and exterior light)
Clips without any capture clock fall back to the file modification time minus the duration; clips of different
cameras are grouped separately (one camera's clock says nothing about another's).
"""
import datetime as dt
import os

from . import analyze

T_SHOOT = 2 * 3600.0
T_SCENE = 5 * 60.0
WB_JUMP_K = 1500


def start_time(c):
    f = c['facts']
    for key in ('creation_time_utc', 'capture_local'):
        s = f.get(key)
        if s:
            try:
                d = dt.datetime.fromisoformat(s.replace('Z', '+00:00'))
                if d.tzinfo is None:
                    d = d.replace(tzinfo=dt.timezone.utc)
                return d.timestamp(), key
            except ValueError:
                continue
    return c['source']['mtime_ns'] / 1e9 - f['duration_s'], 'file-mtime'


def device_key(c):
    cam = c['facts'].get('camera', {})
    serial = cam.get('serial')
    if serial in (None, '', '0', '4294967295'):
        serial = ''
    return '%s|%s' % (cam.get('model') or 'unknown', serial)


def group(clips):
    """clips: list of clip records (with facts). Returns (shoots, clip -> (shoot_id, scene_id))."""
    by_dev = {}
    for c in clips:
        by_dev.setdefault(device_key(c), []).append(c)
    raw = []
    for dev, cs in by_dev.items():
        ts = sorted(((start_time(c)[0], c) for c in cs), key=lambda x: (x[0], x[1]['id']))
        cur, prev_end = None, None
        for t, c in ts:
            if cur is None or t - prev_end > T_SHOOT:
                cur = {'device': dev, 'clips': [], 'starts': []}
                raw.append(cur)
            cur['clips'].append(c)
            cur['starts'].append(t)
            prev_end = max(prev_end or t, t + c['facts']['duration_s'])
    raw.sort(key=lambda s: s['starts'][0])
    shoots, assign = [], {}
    for si, s in enumerate(raw):
        sid = 'shoot-%02d' % (si + 1)
        scenes, cur, prev = [], None, None
        for c, t in zip(s['clips'], s['starts']):
            lens = (c.get('analysis', {}).get('anamorphic') or {}).get('is_anamorphic')
            k = c['facts'].get('camera', {}).get('settings', {}).get('wb_kelvin')
            new = cur is None
            reason = 'first clip'
            if not new:
                gap = t - prev['end']
                if gap > T_SCENE:
                    new, reason = True, 'idle %.0f min' % (gap / 60)
                elif lens != prev['lens']:
                    new, reason = True, 'lens change'
                elif k and prev['k'] and abs(k - prev['k']) > WB_JUMP_K:
                    new, reason = True, 'white balance %d K -> %d K' % (prev['k'], k)
            if new:
                cur = {'id': '%s/scene-%02d' % (sid, len(scenes) + 1), 'clips': [], 'split_reason': reason}
                scenes.append(cur)
            cur['clips'].append(c['id'])
            assign[c['id']] = (sid, cur['id'])
            prev = {'end': t + c['facts']['duration_s'], 'lens': lens, 'k': k}
        shoots.append({'id': sid, 'device': s['device'], 'clips': [c['id'] for c in s['clips']],
                       'start_utc': dt.datetime.fromtimestamp(s['starts'][0], dt.timezone.utc).isoformat(),
                       'end_utc': dt.datetime.fromtimestamp(max(t + c['facts']['duration_s'] for c, t in zip(s['clips'], s['starts'])),
                                                            dt.timezone.utc).isoformat(),
                       'clock': start_time(s['clips'][0])[1], 'scenes': scenes,
                       'method': 'capture-time gap > %d h; scenes: gap > %d min, lens change, WB jump' % (T_SHOOT / 3600, T_SCENE / 60)})
    return shoots, assign


def _mode(xs):
    xs = [x for x in xs if x is not None]
    return max(set(xs), key=xs.count) if xs else None


def clock_verdicts(clips, previous=None):
    """Per camera body: 'doubtful' | 'trusted' | 'unknown', kept across runs (previous = library['clocks']).
    'doubtful' is sticky: some clip says night by the clock while its exposure says bright light.
    'trusted' needs positive evidence: a bright exterior clip (EV100 >= 11) whose clock says 08:00-17:59.
    Anything else is 'unknown'; time of day is shown only for 'trusted' bodies, so a title never claims a time of day
    that a later drop would have to take back."""
    out = {k: dict(v) for k, v in (previous or {}).items() if isinstance(v, dict)}
    for c in clips:
        dev = device_key(c)
        v = out.setdefault(dev, {'state': 'unknown', 'evidence': None})
        lf = analyze.light_facts(c)
        if lf['clock_doubt']:
            if v['state'] != 'doubtful':
                v.update(state='doubtful', evidence='%s: clock says night, exposure says bright light' % c['id'])
        elif v['state'] == 'unknown' and lf['hour'] is not None and 8 <= lf['hour'] < 18 and (lf['ev100'] or 0) >= 11.0:
            v.update(state='trusted', evidence='%s: bright exterior at a daytime clock hour' % c['id'])
    return out


def doubtful_clocks(clips, verdicts=None):
    """Camera bodies whose time of day is not shown (titles and tags): every body that is not 'trusted'."""
    verdicts = verdicts if verdicts is not None else clock_verdicts(clips)
    return {device_key(c) for c in clips if (verdicts.get(device_key(c)) or {}).get('state') != 'trusted'}


def describe(members, doubt_devices=()):
    """A neutral, factual title from capture time and light: e.g. 'Sat 16 May, evening - interior, warm light'."""
    lfs = [analyze.light_facts(c, device_key(c) in doubt_devices) for c in members]
    lt = next((analyze.local_time(c['facts']) for c in members if analyze.local_time(c['facts'])), None)
    # the camera clock may be in the wrong time zone: if any clip's exposure says bright light while the clock says night,
    # the time of day of the whole group is not reported (the date still is)
    doubt = any(x['clock_doubt'] for x in lfs) or any(device_key(c) in doubt_devices for c in members)
    tod = None if doubt else _mode([analyze.time_of_day(x['hour']) for x in lfs])
    ext = _mode([x['exterior'] for x in lfs])
    light = _mode([x['light'] for x in lfs])
    low = sum(1 for x in lfs if x.get('low_light')) > len(lfs) / 2
    day = lt.strftime('%a %d %b').replace(' 0', ' ') if lt else 'Undated'
    head = day + (', ' + tod if tod else '')
    parts = []
    if ext is True:
        parts.append('outside')
    elif low:
        parts.append('low light')      # 'night' would repeat the time of day (or claim one the clock cannot back)
    elif ext is False:
        parts.append('inside')
    if light:
        parts.append({'warm': 'warm light', 'cool': 'cool light', 'daylight': 'daylight'}[light])
    anam = sum(1 for c in members if (c.get('analysis', {}).get('anamorphic') or {}).get('is_anamorphic'))
    if anam == len(members):
        parts.append('widescreen lens')     # the artist's words (VOCABULARY.md): never the lens's technical name
    facts = {'local_date': lt.date().isoformat() if lt else None, 'time_of_day': tod, 'exterior': ext, 'light': light,
             'low_light': low, 'clock_doubt': doubt, 'local_start': lt.strftime('%H:%M') if lt else None, 'parts': parts}
    if not lt:
        # no date to go by: a placeholder in plain words, never a computer word such as 'Undated' (VOCABULARY.md)
        what = ', '.join(parts)
        return ((what[0].upper() + what[1:]) if what else 'Your footage') + (', ' + tod if tod else ''), facts
    return head + (' – ' + ', '.join(parts) if parts else ''), facts
