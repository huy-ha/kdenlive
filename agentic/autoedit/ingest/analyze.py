# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Stages d, e (policy), f and g: anamorphic detection, audio policy, technical quality flags, factual tags.

Everything here is pure computation on facts already gathered (no child processes), so it is cheap and re-runnable.
"""
import datetime as dt
import os

import numpy as np

NEAR_CLIP_CODE = 0.865          # S-Log3 code value at which these sensors are at or near saturation
SHORT_CLIP_S = 2.0              # shorter = probably an accidental press of the record button
SHAKY_JITTER = 1.2              # % of frame width, frame-to-frame (1/4 s) direction-changing motion counted as shake
SHAKY_MIN_S = 0.5
LONG_SHAKE_S = 2.5            # a shaky start / end longer than this is surfaced as a flag (shorter: silent trim)


# ---------------------------------------------------------------------------------------------------------------- d
def anamorphic(facts, squeeze_setting=1.6, manual_lens_is_anamorphic=True):
    """{is_anamorphic, confidence 0..1, squeeze, reason, evidence}.

    The squeeze factor cannot be read from these files: it comes from the user's setting. Evidence, strongest first:
    the container already declares non-square pixels; the camera's per-frame metadata has no iris value (a lens without
    electronic contacts: in this kit only the anamorphic lens is fully manual); nothing (other cameras): unknown."""
    v = facts['video']
    cam = facts.get('camera', {})
    s = cam.get('settings', {})
    ev = []
    if v.get('sar') and abs(v['sar'] - 1.0) > 0.01:
        return {'is_anamorphic': True, 'confidence': 0.97, 'squeeze': round(v['sar'], 3), 'needs_desqueeze': False,
                'reason': 'the file declares non-square pixels (%.2f): players de-squeeze it already' % v['sar'], 'evidence': ['sar']}
    aspect = v['width'] / float(v['height'])
    if aspect > 2.2:
        return {'is_anamorphic': False, 'confidence': 0.7, 'squeeze': 1.0, 'needs_desqueeze': False,
                'reason': 'already a wide frame (%.2f:1): de-squeezed in camera or cropped' % aspect, 'evidence': ['aspect']}
    if cam.get('source') == 'sony-rtmd':
        if s.get('f_number') is None:
            ev.append('no-iris-metadata')
            conf = 0.85 if manual_lens_is_anamorphic else 0.35
            return {'is_anamorphic': bool(manual_lens_is_anamorphic), 'confidence': conf, 'squeeze': squeeze_setting, 'needs_desqueeze': True,
                    'reason': 'the lens reports no aperture: a fully manual lens' +
                              (' (the anamorphic lens of this kit is the only manual one)' if manual_lens_is_anamorphic else ''),
                    'evidence': ev}
        return {'is_anamorphic': False, 'confidence': 0.9, 'squeeze': 1.0, 'needs_desqueeze': False,
                'reason': 'electronic lens reporting f/%g' % s['f_number'], 'evidence': ['iris-metadata']}
    return {'is_anamorphic': None, 'confidence': 0.0, 'squeeze': 1.0, 'needs_desqueeze': False,
            'reason': 'no lens metadata for this camera: cannot tell (look at oval highlights, or set it by hand)', 'evidence': []}


# ---------------------------------------------------------------------------------------------------------------- e
def audio_policy(loud, target_lufs=-16.0, ceiling_dbtp=-1.0):
    """Suggested gain and a rough speech / ambience estimate from the momentary loudness series."""
    if not loud or loud.get('integrated_lufs') is None:
        return {'class': 'none', 'suggested_gain_db': 0.0, 'note': 'no audio measured'}
    i = loud['integrated_lufs']
    tp = loud.get('true_peak_dbtp')
    m = np.array([x for x in loud.get('momentary', []) if x > -119.0])
    out = {'integrated_lufs': i, 'range_lu': loud.get('range_lu'), 'true_peak_dbtp': tp, 'target_lufs': target_lufs}
    if i <= -50.0 or len(m) == 0:
        out.update({'class': 'near-silent', 'suggested_gain_db': 0.0, 'note': 'too quiet to normalise'})
        return out
    floor = float(np.percentile(m, 10))
    active = float(np.mean(m > floor + 10.0))
    # speech rises and falls by 10+ LU many times a second-ish; steady ambience does not
    mod = float(np.mean(np.abs(np.diff(m)) > 3.0)) if len(m) > 2 else 0.0
    if active > 0.15 and mod > 0.08:
        cls = 'speech or activity'
    elif active > 0.15:
        cls = 'loud events'
    else:
        cls = 'ambience'
    gain = target_lufs - i
    if tp is not None:
        gain = min(gain, ceiling_dbtp - tp)
    gain = float(np.clip(gain, -20.0, 20.0))
    out.update({'class': cls, 'class_is_estimate': True, 'activity_ratio': round(active, 3), 'modulation': round(mod, 3),
                'noise_floor_lufs': round(floor, 1), 'suggested_gain_db': round(gain, 1),
                'gain_limited_by_peak': bool(tp is not None and target_lufs - i > ceiling_dbtp - tp)})
    return out


# ---------------------------------------------------------------------------------------------------------------- f
def _phase_shift(a, b, win):
    fa = np.fft.rfft2(a * win)
    fb = np.fft.rfft2(b * win)
    r = fa * np.conj(fb)
    r /= np.abs(r) + 1e-9
    c = np.fft.irfft2(r, s=a.shape)
    y, x = np.unravel_index(np.argmax(c), c.shape)
    h, w = a.shape
    if y > h // 2:
        y -= h
    if x > w // 2:
        x -= w
    return float(x), float(y), float(c.max())


def _shake(motion, fps):
    """-> (per-sample 'shaky' booleans, per-sample velocity change in % of the width)."""
    n = len(motion)
    h, w = motion.shape[1:]
    win = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)
    cur = np.asarray(motion[0], np.float32) / 255.0
    d = []
    for i in range(n - 1):
        nxt = np.asarray(motion[i + 1], np.float32) / 255.0
        d.append(_phase_shift(nxt, cur, win)[:2])
        cur = nxt
    d = np.array(d) * (100.0 / w)
    acc = np.linalg.norm(np.diff(d, axis=0), axis=1)          # change of velocity: jerk-like, high for shake
    acc = np.concatenate([[acc[0]], acc])
    k = max(1, int(fps * 0.5))
    sm = np.convolve(acc, np.ones(k) / k, mode='same')
    return sm > SHAKY_JITTER, acc


def _run(seq, fps):
    c = 0
    for b in seq:
        if not b:
            break
        c += 1
    return c / fps


def motion_analysis(motion, fps=4.0, head=None, tail=None, ends_fps=4.0):
    """Global translation between consecutive samples (phase correlation on 128 px grey) -> shaky spans at the start and
    the end of a clip. 'Shake' is motion that keeps changing direction; a smooth pan is not shake. motion: (n, h, w) uint8
    (memory maps are fine: frames are converted one at a time). The thresholds are calibrated at 4 samples per second;
    when the whole clip is sampled more sparsely (keyframes, ~2/s), head / tail hold 4/s samples of its first and last
    seconds and the start / end spans come from them."""
    n = len(motion)
    if n < 3:
        return {'samples': n, 'fps': fps, 'shaky_start_s': 0.0, 'shaky_end_s': 0.0, 'jitter_pct': None}
    bad, acc = _shake(motion, fps)
    dur = n / fps
    if head is not None and tail is not None and len(head) >= 3 and len(tail) >= 3:
        start = _run(_shake(head, ends_fps)[0], ends_fps)
        end = _run(_shake(tail, ends_fps)[0][::-1], ends_fps)
        src = 'ends pass %g/s' % ends_fps
    else:
        start, end = _run(bad, fps), _run(bad[::-1], fps)
        src = 'whole clip %g/s' % round(fps, 2)
    start = start if start >= SHAKY_MIN_S else 0.0
    end = end if end >= SHAKY_MIN_S else 0.0
    if start + end > 0.9 * dur:                              # shaky throughout: not a start / end problem
        start = end = 0.0
    return {'samples': n, 'fps': round(fps, 3), 'ends_from': src,
            'jitter_pct': round(float(np.median(acc)), 3), 'jitter_p90_pct': round(float(np.percentile(acc, 90)), 3),
            'shaky_fraction': round(float(bad.mean()), 3), 'shaky_start_s': round(start, 2), 'shaky_end_s': round(end, 2)}


def image_measures(frames_dir, log_fmt, max_frames=12):
    """Exposure (scene stops from the log frames) and a sharpness score; cheap: a dozen frames at 480 px."""
    from PIL import Image
    names = sorted(os.listdir(frames_dir))
    if not names:
        return {}
    pick = [names[int(i)] for i in np.linspace(0, len(names) - 1, min(max_frames, len(names)))]
    lum, sharp, clip = [], [], []
    is_slog3 = log_fmt.get('gamma') == 'S-Log3'
    for nm in pick:
        with Image.open(os.path.join(frames_dir, nm)) as im:
            im.draft('RGB', (480, 270))
            a = np.asarray(im.convert('RGB').resize((480, 270)), dtype=np.float32) / 255.0
        y = a @ np.array([0.2126, 0.7152, 0.0722], np.float32)
        clip.append(float((a.max(-1) >= NEAR_CLIP_CODE).mean()))
        lum.append(y)
        c = y[54:216, 96:384]
        gx = np.diff(c, axis=1)[:-1]
        gy = np.diff(c, axis=0)[:, :-1]
        hf = float(np.mean(gx * gx + gy * gy))
        c4 = c[::4, ::4]
        lf = float(np.mean(np.diff(c4, axis=1)[:-1] ** 2 + np.diff(c4, axis=0)[:, :-1] ** 2)) + 1e-6
        sharp.append(hf / lf)
    y = np.stack(lum)
    out = {'clip_frac': round(float(np.mean(clip)), 4), 'sharpness': round(float(np.max(sharp)), 4),
           'sharpness_median': round(float(np.median(sharp)), 4)}
    if is_slog3:
        lin = np.where(y >= 171.2102946929 / 1023.0, (10.0 ** ((y * 1023.0 - 420.0) / 261.5)) * 0.19 - 0.01,
                       (y * 1023.0 - 95.0) * 0.01125 / (171.2102946929 - 95.0))
        st = np.log2(np.maximum(lin, 1e-5) / 0.18)
        out.update({'stops_p5': round(float(np.percentile(st, 5)), 2), 'stops_p50': round(float(np.percentile(st, 50)), 2),
                    'stops_p95': round(float(np.percentile(st, 95)), 2), 'exposure_scale': 'scene stops re 18% grey'})
    else:
        out.update({'code_p50': round(float(np.percentile(y, 50)), 3), 'code_p95': round(float(np.percentile(y, 95)), 3),
                    'exposure_scale': 'code values'})
    return out


def quality_flags(c, shoot_sharp_median=None):
    flags = []
    dur = c['facts']['duration_s']
    if dur < SHORT_CLIP_S:
        flags.append({'flag': 'very-short', 'severity': 'high', 'detail': '%.1f s: probably an accidental recording' % dur})
    im = c.get('analysis', {}).get('image') or {}
    if 'stops_p50' in im:
        if im['stops_p50'] < -3.0 and im['stops_p95'] < -0.5:
            flags.append({'flag': 'underexposed', 'severity': 'medium', 'detail': 'median %.1f stops below grey' % -im['stops_p50']})
        if im['stops_p50'] > 3.0 or im.get('clip_frac', 0) > 0.25:
            flags.append({'flag': 'overexposed', 'severity': 'medium', 'detail': '%.0f %% of the frame at sensor clip' % (100 * im.get('clip_frac', 0))})
    elif 'code_p50' in im:
        if im['code_p50'] < 0.08:
            flags.append({'flag': 'underexposed', 'severity': 'medium', 'detail': 'very dark picture'})
        if im['code_p50'] > 0.9:
            flags.append({'flag': 'overexposed', 'severity': 'medium', 'detail': 'very bright picture'})
    if shoot_sharp_median and im.get('sharpness') and im['sharpness'] < 0.55 * shoot_sharp_median:
        flags.append({'flag': 'possibly-soft', 'severity': 'low',
                      'detail': 'least detailed clip of its shoot (%.0f %% of the median): check focus' % (100 * im['sharpness'] / shoot_sharp_median)})
    mo = c.get('analysis', {}).get('motion') or {}
    # Shaky starts / ends (the record button) are expected on most hand-held clips: they are not flags, they are trimmed
    # silently from the usable range (see trims()). Only a start / end long enough to matter is surfaced.
    for k, name in (('shaky_start_s', 'shaky-start'), ('shaky_end_s', 'shaky-end')):
        if (mo.get(k) or 0) > LONG_SHAKE_S:
            span = [0.0, mo[k]] if k == 'shaky_start_s' else [round(dur - mo[k], 2), dur]
            flags.append({'flag': name, 'severity': 'low', 'detail': '%.1f s of shake (trimmed from the usable range)' % mo[k], 'span_s': span})
    if dur >= SHORT_CLIP_S and mo.get('shaky_fraction', 0) > 0.6 and not (mo.get('shaky_start_s') or mo.get('shaky_end_s')):
        flags.append({'flag': 'shaky', 'severity': 'low', 'detail': 'handheld movement through most of the clip'})
    if not c['facts'].get('log', {}).get('known'):
        flags.append({'flag': 'unknown-log-format', 'severity': 'medium', 'detail': 'gamma / gamut not in the metadata: set by hand or confirm'})
    a = c.get('analysis', {}).get('audio') or {}
    if a.get('class') == 'near-silent':
        flags.append({'flag': 'silent-audio', 'severity': 'low', 'detail': 'audio below -50 LUFS'})
    if a.get('true_peak_dbtp') is not None and a['true_peak_dbtp'] > -0.5:
        flags.append({'flag': 'audio-clipping', 'severity': 'medium', 'detail': 'true peak %.1f dBTP' % a['true_peak_dbtp']})
    am = c.get('analysis', {}).get('anamorphic') or {}
    if am.get('is_anamorphic') is None:
        flags.append({'flag': 'lens-unknown', 'severity': 'low', 'detail': am.get('reason', '')})
    return flags


def trims(c):
    """The silent trims of the usable range: [{'what': 'shaky-start'|'shaky-end', 'span_s': [a, b]}]."""
    dur = c['facts']['duration_s']
    mo = c.get('analysis', {}).get('motion') or {}
    a, b = usable_range(c)
    out = []
    if a > 0:
        out.append({'what': 'shaky-start', 'span_s': [0.0, a]})
    if b < dur:
        out.append({'what': 'shaky-end', 'span_s': [b, round(dur, 3)]})
    return out if mo else []


def usable_range(c):
    """[in_s, out_s] after cutting shaky start / end spans (never below 1 s)."""
    dur = c['facts']['duration_s']
    mo = c.get('analysis', {}).get('motion') or {}
    a, b = mo.get('shaky_start_s') or 0.0, dur - (mo.get('shaky_end_s') or 0.0)
    if b - a < 1.0:
        a, b = 0.0, dur
    return [round(a, 3), round(b, 3)]


# ---------------------------------------------------------------------------------------------------------------- g
def local_time(facts):
    s = facts.get('capture_local')
    if s:
        try:
            return dt.datetime.fromisoformat(s.replace('Z', '+00:00'))
        except ValueError:
            pass
    return None


def time_of_day(hour):
    if hour is None:
        return None
    if 5 <= hour < 8:
        return 'early morning'
    if 8 <= hour < 12:
        return 'morning'
    if 12 <= hour < 17:
        return 'afternoon'
    if 17 <= hour < 21:
        return 'evening'
    return 'night'


def light_facts(c, device_doubt=False):
    """{'exterior': bool|None, 'light': 'daylight'|'warm'|'cool'|None, 'low_light': bool|None, 'clock_doubt': bool}
    device_doubt: the clock of this camera body was found wrong on some clip of the library: no time of day at all."""
    f = c['facts']
    s = f.get('camera', {}).get('settings', {})
    ev = f.get('ev100')
    k = s.get('wb_kelvin')
    lt = local_time(f)
    hour = lt.hour if lt else None
    out = {'ev100': ev, 'wb_kelvin': k, 'hour': hour}
    if ev is not None:
        out['exterior'] = True if ev >= 11.0 else (False if ev <= 8.0 else None)
        out['low_light'] = ev <= 6.0
    else:
        iso = s.get('iso')
        out['exterior'] = None
        out['low_light'] = bool(iso and iso >= 3200) or None
    if k:
        out['light'] = 'warm' if k < 3900 else ('cool' if k > 6800 else 'daylight')
    else:
        out['light'] = None
    tod = time_of_day(hour)
    out['clock_doubt'] = bool(tod == 'night' and ev is not None and ev >= 9.0)
    out['time_of_day'] = None if (out['clock_doubt'] or device_doubt) else tod
    return out


def tags(c, device_doubt=False):
    t = []
    f = c['facts']
    cam = f.get('camera', {})
    s = cam.get('settings', {})
    if cam.get('model'):
        t.append('camera:' + cam['model'])
    am = c.get('analysis', {}).get('anamorphic') or {}
    if am.get('is_anamorphic'):
        t.append('anamorphic')
    elif am.get('is_anamorphic') is False:
        t.append('spherical')
    if cam.get('source') == 'sony-rtmd':
        t.append('lens:electronic' if s.get('f_number') else 'lens:manual')
    lg = f.get('log', {})
    t.append('log:' + lg['gamma'] if lg.get('known') and lg.get('is_log') else ('gamma:' + lg.get('gamma', 'unknown')))
    iso = s.get('iso')
    if iso:
        t.append('iso:' + ('base' if iso <= 800 else 'mid' if iso <= 3200 else 'high'))
    if s.get('wb_mode'):
        t.append('wb:' + s['wb_mode'])
    lf = light_facts(c, device_doubt)
    if lf.get('time_of_day'):
        t.append(lf['time_of_day'].replace(' ', '-'))
    if lf.get('exterior') is True:
        t.append('exterior')
    elif lf.get('exterior') is False:
        t.append('interior-or-night')
    if lf.get('low_light'):
        t.append('low-light')
    if lf.get('light'):
        t.append('light:' + lf['light'])
    dur = f['duration_s']
    t.append('length:' + ('under-2s' if dur < 2 else 'short' if dur < 10 else 'medium' if dur < 60 else 'long'))
    a = c.get('analysis', {}).get('audio') or {}
    if a.get('class') in ('speech or activity',):
        t.append('audio:activity')
    elif a.get('class') == 'ambience':
        t.append('audio:ambience')
    mo = c.get('analysis', {}).get('motion') or {}
    if mo.get('jitter_pct') is not None:
        # keyframe sampling quantises the median to whole pixels of a 128 px frame (0.78 %): 0 means no motion
        t.append('motion:steady' if mo['jitter_pct'] < 0.5 else 'motion:handheld')
    vis = c.get('analysis', {}).get('vision') or {}
    # rule 2 (no faces): nothing groups or filters people by their faces unless the artist asks for it, so there is
    # no 'has-faces' tag; the measurement stays in analysis.vision for the colour tools' skin reference only
    if vis.get('animals_frac', 0) >= 0.15:
        t.append('has-animals')
    if any(f['severity'] != 'low' for f in c.get('flags', [])):
        t.append('needs-attention')
    return t
