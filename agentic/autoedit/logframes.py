# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Which cached log frame shows a moment of a take, and the moment each one shows.

The ingest writes file i (from 0) of frames_log/<clip>/ with fps=1/step:round=down: it is the LAST frame before
(i + 1) x step, and the library's "times" say so (ingest/media.py log_frame_times, times_basis 'frame'). Every reader
that picks a cached frame for a time (shotmatch.py, service.py frame_path, the app's logFrame in tools_gradecards.cpp)
takes the frame whose time is nearest, never the old one-step-early reading (file int(t / step) as if it showed
i x step). A library made before the times were exact gets the same rule computed from its step and frame rate.

A record is a library clip ({'frames': {'times', 'times_basis', 'step_s'}, 'facts': {'video': {'fps'}}}) or an
analysis-cache record of clips.json ({'frame_times', 'frame_times_basis', 'frame_step_s', 'fps'}).
"""
import math


def _fps(rec):
    v = ((rec.get('facts') or {}).get('video') or {})
    fr = str(v.get('fps_rational') or '')
    if '/' in fr:
        a, b = fr.split('/', 1)
        try:
            if float(b) > 0:
                return float(a) / float(b)
        except ValueError:
            pass
    for f in (v.get('fps'), rec.get('fps')):
        try:
            if f and float(f) > 0:
                return float(f)
        except (TypeError, ValueError):
            pass
    return None


def times(rec, n):
    """The source time (s) of each of the record's first N cached frames."""
    rec = rec or {}
    fr = rec.get('frames') if isinstance(rec.get('frames'), dict) else {}
    t = fr.get('times') if fr.get('times_basis') == 'frame' else rec.get('frame_times') if rec.get('frame_times_basis') == 'frame' else None
    if t and len(t) >= n:
        return [float(x) for x in t[:n]]
    step = float(fr.get('step_s') or rec.get('frame_step_s') or 1.0)
    fps = _fps(rec)
    if not fps:
        return [i * step for i in range(n)]
    return [max(0, math.ceil((i + 1) * step * fps - 1e-6) - 1) / fps for i in range(n)]


def nearest(ts, t):
    """Index (from 0) of the time in TS nearest T (the earlier one on a tie)."""
    best = 0
    for i, x in enumerate(ts):
        if abs(x - t) < abs(ts[best] - t) - 1e-9:
            best = i
    return best


def pick(rec, n, t):
    """(index from 0, that frame's time) of the cached frame that shows the moment nearest T."""
    ts = times(rec, n)
    if not ts:
        return 0, float(t)
    i = nearest(ts, float(t))
    return i, ts[i]
