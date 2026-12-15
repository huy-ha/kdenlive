#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Automatic technical grade, solver v2 (rules, justification and evidence format: SOLVER.md).

  grade.py measure  CACHE OUT [--faces JSONL] [--squeeze SQ.json] [--jobs 4]    per-clip measurements + pixel samples -> OUT/stats.json, OUT/samples/
  grade.py solve    CACHE OUT [--edl EDL.json ...]          grades + evidence + flags -> OUT/grades.json (+ OUT/edl/<name>/edl.json)
  grade.py bake     CACHE OUT [--size 65]                   one .cube per grade id -> OUT/luts/<id>.cube
  grade.py sheets   CACHE OUT [--v1 GRADES.json] [--squeeze SQ.json]   contact sheets per shoot -> OUT/sheets/
  grade.py all      CACHE OUT [all options]

CACHE is the analysis cache (clips.json, frames_log/<clip>/NNNNN.jpg, one frame per second, frame N at t = N-1 s).
The solve works on pixel samples stored by `measure` and evaluates every candidate through the real engine
(colorsci.grade_stages), so what is measured is what the LUT will do. Order of the solve (each step's rule is
documented where it is implemented and in SOLVER.md):

  1. black: one neutral veil per clip from the joint darkest pixels (equal values on the three camera channels)
  2. preferred exposure per clip, with a target key that follows the scene's absolute luminance (night stays night)
  3. exposure: lighting groups; inside a group one mapping of scene luminance from the camera's EV (ISO, shutter,
     f-number), anchored by statistics, then a partial, compressive adaptation towards each clip's own preference;
     statistics within a camera set-up where EV is unusable (no aperture data, likely variable ND)
  4. white balance from bright near-neutral surfaces, held near the shoot's solution, removed partially along the
     daylight locus (degree of adaptation from the scene luminance, warm practical light partly kept) and across it
  5. highlights: measured sensor clip level, one scene white per lighting group
  6. display black consistency within a lighting group (flare removal only, never a lift)
  7. saturation: memory colours (foliage, sky, skin) matched within a shoot, inside conservative limits
  8. skin: hue and exposure consistency within a scene; global fix when the surround agrees, else a gentle secondary
  9. optional segment grades (`<clip>@<n>`) when an EDL is given and a segment differs materially from its clip
"""
import argparse
import datetime
import json
import math
import os
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import colorsci as cs  # noqa: E402

FFMPEG = '/opt/homebrew/bin/ffmpeg'
SOLVER = 'grade.py solver v2.2'
TARGET_VERSION = 2     # grade format written (colorsci version 2 dicts)
W, H = 480, 270                     # measuring resolution (area-averaged from the 960x540 cache: tames sensor noise)
SAMPLES_PER_FRAME = 3000
FACE_SAMPLES = 300

# --- exposure --------------------------------------------------------------------------------------------------------
T35 = -0.80             # stops: where the 35th percentile of scene luminance should render in normal light (v1 value, kept:
                        # the middle of everything but the brightest third, so back-light does not drag the subject down)
H_MAX = 3.8             # diffuse highlights (95th percentile of unclipped pixels) not above this (about 86 % display)
Q_FLOOR = -1.45         # highlights are never protected at the price of a 35th percentile below this
K_METER = 12.5          # reflected-light meter calibration constant (ISO 2720): L = K * 2^EV100 / 100 cd/m2 at mid grey
H_TGT = 2.6             # stops: where diffuse whites (95th percentile, unclipped) should render in normal light (about 78 % Y')
W_HI = 0.5              # weight of that highlight anchor against the mid-tone anchor in normal light (colourist practice:
                        # set whites and mid-tones; v1 used the mid-tones only and left white dogs and cabinets grey)
L_DIM = 30.0            # cd/m2: bright surfaces (95th percentile) dimmer than this mean a dim scene (an evening room's
                        # walls under lamps 1-10, a lit pavement at night 0.3-5, daylight 300+) ...
DIM_PER_STOP = {'key': -0.25, 'white': -0.06, 'w_hi': 0.08}   # ... per stop of dimness: the mid-tone target drops
                        # (dim scenes look darker AND flatter: Bartleson-Breneman, mesopic vision), whites a little less,
                        # and the whites weigh more (in a dim scene the 35th percentile is mostly darkness, not subject)
DIM_STOPS_MAX = 6.0
ADAPT_KEEP = 0.55       # share of a clip's departure from the group mapping that stays visible for small departures ...
ADAPT_MAX = 1.1         # ... saturating at this many stops (an alley stays darker than the street, but not 2 stops)
ND_MAD_FULL = 0.6       # stops: residual spread up to which the EV prediction is fully trusted (own exposures of one room
                        # spread by about 0.6 stop from content alone, so this much scatter is no evidence against physics)
ND_MAD = 1.2            # ... and above which it is not trusted at all (an ND or the light changed without a settings change).
                        # Between the two the physics mapping is BLENDED with the set-up statistics with weight
                        # (ND_MAD - mad) / (ND_MAD - ND_MAD_FULL): evidence against physics grows gradually, so a slightly
                        # different frame sample moves the result slightly instead of flipping a whole shoot (round-2 review)
EXHAUSTED_ISO = 3200
ND_RANGE = 1.0          # with an EV range of at least this many stops the test has power: the clips' own exposures must
ND_SLOPE = 0.35         # follow the EV differences with a slope of at least this (physics says 1, content noise lowers it;
                        # a variable ND cancels the aperture changes and gives about 0: S1 measured 0.16, S3 0.45)
STAT_PULL, STAT_PULL_MAX = 0.35, 0.4   # without physics: share (and stop limit) of the pull towards the set-up median; equal
                        # settings only weakly suggest equal light (a night walk moves from lit plaza to dark bridge)
GROUP_GAP_S = 20 * 60   # a new lighting group after this long a pause (sun and lamps change)
GROUP_GAP_DL = 1.0       # ... (indoors only when the bright surfaces' luminance also changed by this many stops)
GROUP_DL = 3.5          # ... or when the bright surfaces' absolute luminance jumps by more than this many stops (indoor <-> outdoor)
E_MIN = -4.0
LIFT_MAX = {800: 2.2, 1600: 2.0, 3200: 1.7, 6400: 1.4, 12800: 1.1, 25600: 0.8}   # brightening limit by ISO (noise)

# --- black / flare ---------------------------------------------------------------------------------------------------
DARK_SHARE = 0.01       # the joint dark set: the darkest 1 % of pixels by max(R, G, B)
REAL_BLACK = 2.0 ** -5.5    # a scene's darkest 1 % is assumed to reach at least 5.5 stops below the median luminance
                            # (S-Log3 holds ~14 stops; diffuse scenes span 5-7 stops); only light above it is veil
FLARE_STRENGTH = 0.85   # fraction of the excess veil removed (the estimate is noisy; never chase it to zero)
FLARE_CAP = 0.20        # never subtract more than this (scene-linear, grey = 0.18; the anamorphic lens's veil reaches 0.19;
                        # the engine's limit for 'black' is 0.2). The display crush guard (CRUSH_Y) is the real limit
HL_CLIP_MAX = 1.0        # most highlights lift used to bring a low sensor clip (under base ISO) to white
CLIP_Y_MIN = 0.92        # display Y' that a neutral at a clip's own sensor clip level must reach (no grey ceiling)
FLARE_SAFE = 0.85       # never subtract more than this share of the darkest 0.5 % min-channel level (no crushing)
P1_TARGET = (0.02, 0.04)    # display Y range for the group black target (the v1 reviewers asked for p1 at 2-4 %)
HEAVY_FLARE = 0.06       # scene-linear veil (a third of mid grey) above which a human should look at the shadows
DARK_EVAL = 0.04         # share of darkest pixels evaluated in black searches
CRUSH_Y = 0.008          # display Y' that the darkest 0.5 % must keep after veil removal (real shadow detail is never crushed)
P1_TOL = 0.012          # a clip may sit this far above the group's black target before more veil is removed

# --- white balance ---------------------------------------------------------------------------------------------------
WB_SIGMA = 0.10         # mean-shift kernel in log2 chroma (about 7 % per channel)
WB_REMOVE = 0.85        # share of the measured cast removed at full adaptation (the estimate may be a coloured surface)
WB_TINT_REMOVE = 0.85   # share of the green/magenta component removed (no natural illuminant lies off the locus)
WB_WARM_KEEP_AT = 47.0  # mired warmer than D65 (about 5000 K): a warmer cast than this is practical light, ...
WB_WARM_EXCESS = 0.35   # ... of which only this share of the excess is removed (incomplete adaptation to tungsten)
WB_HOLD = {'Preset': 0.1, 'Automatic': 0.6}    # share of a clip's deviation from its shoot kept (scaled by confidence):
                        # with one fixed preset in one light the recorded colour is identical, so clip differences are content
WB_PRESET_TRUST = 0.6   # with a fixed preset the operator chose the white point: only this share of the removal applies
                        # (the measured residual is more likely sky / shade / content than an illuminant error)
WB_MAX_MIRED = 160.0    # largest removal along the locus (D65 -> about 3200 K)
WB_MAX_TINT = 0.03      # largest tint (Duv) removal
MIXED_DIST = 0.25        # log2 chroma between two bright near-neutral clusters (about 35 mired along the locus) ...
MIXED_SHARE = 0.35       # ... with the second holding at least this share of the first's pixels: mixed lighting

# --- saturation / skin -----------------------------------------------------------------------------------------------
SAT_LIMITS = (0.85, 1.30)
SAT_GAIN = 0.6          # share of a memory-colour chroma mismatch corrected
SKIN_LINE = 123.0       # deg, vectorscope skin-tone line (scopes.SKIN_TONE_LINE_DEG)
SKIN_HUE_TOL = 4.0      # deg from the scene's skin hue before a correction (skin.py threshold)
SKIN_LINE_TOL = 12.0
SKIN_PLAUSIBLE = 35.0   # deg from the skin line beyond which face-box pixels are not treated as skin
SKIN_STOP_TOL = 0.5
SKIN_SEC_MAX = 6.0      # deg OkLCh, gentle secondary limit (practitioner limit 5-10 deg)
SKIN_EXP_GAIN, SKIN_EXP_MAX = 0.6, 0.5   # share of a skin exposure departure corrected, and its limit (stops): the same
                        # person must not jump in brightness between shots; the rest may be real (a back-lit face)
SKIN_GLOBAL_MAX = 0.04  # log2 chroma: largest global neutral nudge for skin when the surround agrees

GRADE_KEYS_OUT = ('version', 'gamma', 'gamut', 'black', 'flare', 'clip_code', 'exposure', 'neutral', 'contrast', 'saturation',
                  'scene_white', 'secondaries', 'exposure_hold', 'light_change', 'highlights', 'technical')

# --- night / low-key intent ------------------------------------------------------------------------------------------
# A take is low-key BY INTENT when the camera says the operator had no light to spare and the picture says night: the
# bright surfaces are dim in absolute terms (meter equation, L_DIM) or the gain is high at a slow shutter, AND the
# picture is lamps / lit patches against a dark surround (point light sources). Such a take keeps the camera's
# exposure; only takes of one light environment are normalised towards their common night key, a bright outlier by a
# share of its distance (it was exposed like dusk), a dark one by less (lifting night footage lifts its noise). The
# daylight placement of the old solve is kept as an OFFER ("lift it"), never applied.
NIGHT_L = 12.0          # cd/m2: bright surfaces (95th percentile) below this are a night / lamp-lit scene ...
NIGHT_GAIN_DB = 18.0    # ... or the gain at least this (ISO ~5000 on the FX3A) at a shutter no faster than 1/(1.5 fps)
NIGHT_SURROUND = 0.25   # ... with a dark surround: the median scene luminance at most this share of mid grey (2 stops under)
NIGHT_POINTS = 3.0      # ... and point light sources: the 99.5th percentile at least this many stops above the median
NIGHT_KEY_RANGE = (0.14, 0.26)   # display Y' of the environment's night key (median of its low-key takes' medians) ...
NIGHT_KEY_PER_STOP = (0.04, 0.36)   # ... whose upper end rises by this per stop of the environment's bright-surface
                        # luminance above 1 cd/m2, up to this (a lamp-lit room at 3-10 cd/m2 is lighter than a street)
NIGHT_DEAD = 0.25       # stops: a take this close to the key keeps the camera's exposure exactly
NIGHT_DOWN = 0.65       # share of the distance a take brighter than the key is brought down (a hand grade of such takes: 0.57-0.77)
NIGHT_UP = 0.35         # share of the distance a take darker than the key is lifted ...
NIGHT_LIFT_MAX = ((6400, 0.6), (25600, 0.45), (10 ** 9, 0.3))   # ... at most this many stops by ISO (noise)
NIGHT_P1 = 0.035        # display Y' the darkest 1 % of a low-key take should not exceed (hand practice: 1-4 %)
NIGHT_FLARE_CAP = 0.012     # largest hue-preserving flare for it (scene-linear, in front of the exposure)
NIGHT_TRUE_BLACK = NIGHT_POINTS   # a low-key take without light sources in frame (nothing NIGHT_POINTS stops above its
                            # median: a pale floor seen from above) has no true black either: its blacks are left alone
ENV_DIST = 0.45         # log2 chroma: two takes (or two parts of one take) whose bright surfaces differ by more than this
                        # are in different light (warm lamps against cool-white LED: about 0.9; content of one light,
                        # e.g. a sky-lit view against lamp-lit paving under the same lamps: up to 0.3)
ENV_MIN_SHARE = 0.15    # a light change inside a take needs at least this share of the take on each side
ENV_TOL = 0.20          # log2 chroma: a frame within this of a side's median belongs to it (the rest is the cross-fade)


def r(x, n=4):
    return None if x is None else round(float(x), n)


# =====================================================================================================================
# measure


def load_frames(frames_dir, n_frames):
    step = 1 if n_frames <= 30 else (2 if n_frames <= 60 else 3)
    cmd = [FFMPEG, '-hide_banner', '-loglevel', 'error', '-framerate', '1', '-i', os.path.join(frames_dir, '%05d.jpg'),
           '-vf', "select='not(mod(n,%d))',scale=%d:%d:flags=area" % (step, W, H), '-fps_mode', 'passthrough',
           '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-']
    raw = subprocess.run(cmd, capture_output=True).stdout
    n = len(raw) // (W * H * 3)
    return np.frombuffer(raw[:n * W * H * 3], np.uint8).reshape(n, H, W, 3), [i * step for i in range(n)]


def cset_gain(rec):
    return (rec.get('camera_settings_at_start') or {}).get('gain_db')


def iso_of(cset):
    """The ISO of a camera setting: Sony's 16-bit field saturates at 65535 above ISO 51200; then from the gain
    (ingest/probe.py iso_from_gain: ISO 640 at 0 dB in S-Log3 on the FX3 family)."""
    iso = cset.get('iso')
    if iso and iso >= 65535 and cset.get('gain_db') is not None:
        return int(round(640.0 * 10 ** (float(cset['gain_db']) / 20.0)))
    return iso


def stops_below_base(gain_db):
    """Stops of NEGATIVE camera gain (an ISO under the camera's base, e.g. ISO 160 = -12 dB on the FX3 family): the
    sensor clips that many stops lower on the S-Log3 code (measured: ISO 160 clips at 0.7175 in 16-bit, 0.870 at ISO
    640..3200, i.e. 2.0 stops x 0.0770 lower). Gains read unsigned by old libraries (655.36 - x) count as -x."""
    if gain_db is None:
        return 0.0
    g = float(gain_db)
    if g > 327.67:
        g -= 655.36
    return max(0.0, -g) / (20.0 * math.log10(2.0))


def expected_clip_code(base_clip, gain_db):
    """The sensor clip code at this gain from the camera's clip code at or above its base ISO."""
    return float(base_clip) - stops_below_base(gain_db) * cs.SLOG3_STOP


def ev100(cset, f_number=None):
    f = f_number or cset.get('f_number')
    if not (f and cset.get('shutter_s') and cset.get('iso')):
        return None
    return float(math.log2(f * f / cset['shutter_s']) - math.log2(cset['iso'] / 100.0))


def gamut_of(rec):
    g = rec['camera_settings_at_start'].get('gamma') or 'S-Gamut3/S-Log3'
    return 'S-Gamut3.Cine' if 'Cine' in g else 'S-Gamut3'


def _measure_job(job):
    rec, faces, sdir, sq = job
    st = measure_clip(rec, faces, sdir, sq)
    return rec['clip'], st


ANAMORPHIC_CANVAS = 2.388   # render.py: a cut with an anamorphic clip is 3840x1608; such a clip is cropped to it


def display_columns(squeeze):
    """Columns of the W-wide measuring frame that survive render.py's crop: an anamorphic clip (stored squeezed) is
    de-squeezed and cropped at the sides to the 2.39:1 canvas; a spherical clip keeps its full width (on a 2.39:1 canvas
    it loses top and bottom, which the clip-level statistics ignore)."""
    if squeeze <= 1.01 or W * squeeze / H <= ANAMORPHIC_CANVAS:
        return 0, W
    cw = int(round(H * ANAMORPHIC_CANVAS / squeeze))
    return (W - cw) // 2, (W - cw) // 2 + cw


def measure_clip(rec, faces, samples_dir=None, squeeze=None):
    """Per-clip measurements (returned, JSON-serialisable) and pixel samples (written to samples_dir/<clip>.npz; default:
    a 'grade_samples' folder beside the clip's frames_log folder, i.e. inside the library that owns the frames; the
    path is recorded in the result). Stable API used by ingest/colour.py."""
    sdir = samples_dir or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(rec['frames_log_dir']))), 'grade_samples')
    os.makedirs(sdir, exist_ok=True)
    t0 = time.time()
    frames, idx = load_frames(rec['frames_log_dir'], rec['n_cached_frames'])
    if len(frames) == 0:
        return None
    gamut = gamut_of(rec)
    luma_cam = cs.rgb_to_xyz_matrix(cs.PRIMARIES[gamut])[1]
    sq = float(squeeze if squeeze is not None else rec.get('squeeze', 1.0) or 1.0)
    x0c, x1c = display_columns(sq)
    full = frames
    frames = np.ascontiguousarray(frames[:, :, x0c:x1c])     # what the viewer sees (faces keep full-frame coordinates)
    wd = x1c - x0c
    rng = np.random.default_rng(int(''.join(ch for ch in rec['clip'] if ch.isdigit()) or 0))
    pos = rng.choice(wd * H, SAMPLES_PER_FRAME, replace=False)
    samples = frames.reshape(len(frames), -1, 3)[:, pos]
    # veil from the joint dark set, per frame
    veils, p05, med = [], [], []
    for f in frames:
        code = f.reshape(-1, 3).astype(np.float64) / 255.0
        lin = cs.slog3_to_linear(code)
        mx = lin.max(-1)
        dark = mx <= np.percentile(mx, DARK_SHARE * 100)
        veils.append(float(np.median(lin[dark].min(-1))))
        p05.append(float(np.percentile(lin.min(-1), 0.5)))
        med.append(float(np.median(lin @ luma_cam)))
    # sensor clip level: a plateau at the top of the max-channel histogram
    mc = frames.max(-1).ravel()
    top = int(np.percentile(mc, 99.995))
    plateau = float((mc >= top - 2).mean())
    # below the base ISO the sensor clips lower (stops_below_base): the plateau is looked for from there
    floor = 215 - int(round(255 * stops_below_base(cset_gain(rec)) * cs.SLOG3_STOP))
    clip_code = (top - 1) / 255.0 if (plateau >= 5e-4 and top >= floor) else None
    # face samples (central part of each detected face box: cheeks / forehead, away from hair and background)
    fcode, fframe, fsize = [], [], []
    for k, i in enumerate(idx):
        for f in faces.get('%05d.jpg' % (i + 1), []):
            x, y, w, h = f['box']
            if w * h < 0.0012 or f.get('conf', 0) < 0.4:
                continue
            x0, x1 = int((x + 0.22 * w) * W), int(math.ceil((x + 0.78 * w) * W))
            y0, y1 = int((y + 0.25 * h) * H), int(math.ceil((y + 0.80 * h) * H))
            x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, W), min(y1, H)
            if x1 - x0 < 3 or y1 - y0 < 3:
                continue
            px = full[k, y0:y1, x0:x1].reshape(-1, 3)
            if len(px) > FACE_SAMPLES:
                px = px[rng.choice(len(px), FACE_SAMPLES, replace=False)]
            fcode.append(px)
            fframe += [i] * len(px)
            fsize += [w * h] * len(px)
    spath = os.path.join(sdir, rec['clip'] + '.npz')
    np.savez_compressed(spath, code=samples, frame=np.array(idx),
                        face_code=(np.concatenate(fcode) if fcode else np.zeros((0, 3), np.uint8)),
                        face_frame=np.array(fframe, int), face_size=np.array(fsize))
    cset = rec['camera_settings_at_start']
    # the moment each sampled frame shows, and the exposure hold there (the solve measures a held take as it will be seen)
    ft = rec.get('frame_times') if rec.get('frame_times_basis') == 'frame' else None
    times = [float(ft[i]) if ft and i < len(ft) else float(i) * float(rec.get('frame_step_s') or 1.0) for i in idx]
    hold = rec.get('exposure_hold')
    try:
        import exposurehold
        hold_e = [round(float(exposurehold.e_at(hold, t)), 4) for t in times] if exposurehold.is_active(hold) else None
    except ImportError:
        hold_e = None
    return {
        'clip': rec['clip'], 'gamut': gamut, 'samples_path': spath, 'squeeze': sq, 'columns': [x0c, x1c], 'frames': idx, 'n_frames': len(idx),
        'veil_frames': [r(v, 5) for v in veils], 'veil': r(np.median(veils), 5),
        'min_p05': r(np.median(p05), 5), 'median_lin': r(np.median(med), 5),
        'clip_code_measured': r(clip_code), 'clip_plateau_share': r(plateau, 6),
        'face_pixels': int(sum(len(c) for c in fcode)), 'face_frames': len(set(fframe)),
        'ev100': r(ev100(dict(cset, iso=iso_of(cset))), 3), 'iso': iso_of(cset), 'shutter': cset.get('shutter'), 'shutter_s': cset.get('shutter_s'),
        'gain_db': cset.get('gain_db'), 'wb_mode': cset.get('wb_mode'), 'wb_kelvin': cset.get('wb_kelvin'), 'camera': rec.get('camera_model'),
        'fps': rec.get('fps'), 'frame_times': [round(t, 3) for t in times], 'hold_e': hold_e, 'exposure_hold': hold if hold_e else None,
        'gain_db_range': rec.get('gain_db_range'), 'iso_range': rec.get('iso_range'),
        'f_number': cset.get('f_number'), 'lens_data': bool(rec.get('lens_reports_aperture')),
        'awb': cset.get('awb_mode'), 'wb_preset_code': cset.get('wb_preset_code'),
        'settings_changed': rec.get('camera_settings_changed_during_clip', []),
        'start': rec['creation_time_utc_container'], 'duration_s': rec['duration_s'],
        'measure_s': r(time.time() - t0, 2),
    }


def load_faces(path):
    faces = {}
    if not path or not os.path.exists(path):
        return faces
    for line in open(path):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get('faces'):
            faces.setdefault(d['clip'], {})[d['file']] = d['faces']
    return faces


def sessions_of(clips, gap_s=2 * 3600):
    def start(rec):
        return datetime.datetime.fromisoformat(rec['creation_time_utc_container'].replace('Z', '+00:00'))
    groups, prev_end = [], None
    for rec in sorted(clips, key=start):
        s = start(rec)
        if prev_end is None or (s - prev_end).total_seconds() > gap_s:
            groups.append([])
        groups[-1].append(rec['clip'])
        prev_end = s + datetime.timedelta(seconds=rec['duration_s'])
    return groups


def cmd_measure(a):
    t0 = time.time()
    clips = json.load(open(os.path.join(a.cache, 'clips.json')))
    faces = load_faces(a.faces)
    squeeze = json.load(open(a.squeeze)) if a.squeeze else {}
    sdir = os.path.join(a.out, 'samples')
    os.makedirs(sdir, exist_ok=True)
    stats = {}
    with ProcessPoolExecutor(max_workers=a.jobs) as ex:
        for clip, st in ex.map(_measure_job, [(rec, faces.get(rec['clip'], {}), sdir, squeeze.get(rec['clip'], 1.0)) for rec in clips]):
            if st:
                stats[clip] = st
                print('%s veil %.4f clip %s faces %d ev %s (%.1fs)' % (clip, st['veil'], st['clip_code_measured'], st['face_pixels'],
                                                                     st['ev100'], st['measure_s']), flush=True)
    json.dump({'solver': SOLVER, 'stats': stats, 'sessions': sessions_of(clips), 'faces_source': a.faces,
               'timing_s': r(time.time() - t0, 1)}, open(os.path.join(a.out, 'stats.json'), 'w'), indent=1)
    print('measured %d clips in %.1f s' % (len(stats), time.time() - t0))


# =====================================================================================================================
# engine helpers (everything measured through the real grade transform)


def luma(code):
    return code @ np.array([0.2126, 0.7152, 0.0722])


def cbcr_angle(code):
    """Median vectorscope angle (deg CCW from +Cb) and radius of display code values."""
    y = luma(code)
    cb = (code[:, 2] - y) / 1.8556
    cr = (code[:, 0] - y) / 1.5748
    mb, mr = float(np.median(cb)), float(np.median(cr))
    return math.degrees(math.atan2(mr, mb)) % 360.0, math.hypot(mb, mr)


def oklch(code, gamma=2.4):
    lab = cs.linear709_to_oklab(cs.bt1886_decode(np.clip(code, 0, 1), gamma))
    return lab[:, 0], np.hypot(lab[:, 1], lab[:, 2]), np.degrees(np.arctan2(lab[:, 2], lab[:, 1])) % 360.0


def neutral_to_steps(rg, bg):
    """A working-space neutral (log2 R/G, log2 B/G) -> (temp, tint) steps of colorsci's white unit relative to D65."""
    xyz = cs.M_WORK_TO_XYZ @ np.array([2.0 ** rg, 1.0, 2.0 ** bg])
    uv = cs.xy_to_uv((xyz / xyz.sum())[:2])
    d = uv - cs.D65_UV
    return float(d @ cs.WARM_AXIS / cs.WHITE_STEP_UV), float(d @ cs.MAGENTA_AXIS / cs.WHITE_STEP_UV)


def steps_to_neutral(temp, tint):
    uv = cs.D65_UV + cs.WHITE_STEP_UV * (temp * cs.WARM_AXIS + tint * cs.MAGENTA_AXIS)
    x, y = cs.uv_to_xy(uv)
    rgb = cs.M_XYZ_TO_WORK @ np.array([x / y, 1.0, (1 - x - y) / y])
    return float(math.log2(rgb[0] / rgb[1])), float(math.log2(rgb[2] / rgb[1]))


def planck_uv(T):
    """CIE 1960 uv of the Planckian locus at T kelvin (Kim et al. 2002 cubic-spline approximation in xy, valid
    1667-25000 K, error well under 1e-3 in xy; checked against colour-science in scratchpad/colorist/solver_t3_locus.py)."""
    T = np.clip(np.asarray(T, dtype=np.float64), 1667.0, 25000.0)
    x = np.where(T <= 4000.0, -0.2661239e9 / T ** 3 - 0.2343589e6 / T ** 2 + 0.8776956e3 / T + 0.179910,
                 -3.0258469e9 / T ** 3 + 2.1070379e6 / T ** 2 + 0.2226347e3 / T + 0.240390)
    y = np.where(T <= 2222.0, -1.1063814 * x ** 3 - 1.34811020 * x ** 2 + 2.18555832 * x - 0.20219683,
                 np.where(T <= 4000.0, -0.9549476 * x ** 3 - 1.37418593 * x ** 2 + 2.09137015 * x - 0.16748867,
                          3.0817580 * x ** 3 - 5.87338670 * x ** 2 + 3.75112997 * x - 0.37001483))
    d = -2.0 * x + 12.0 * y + 3.0
    return np.stack([4.0 * x / d, 6.0 * y / d], -1)


_MIRED_GRID = np.arange(40.0, 600.01, 0.25)
_LOCUS_GRID = planck_uv(1e6 / _MIRED_GRID)
MIRED_D65 = 1e6 / 6504.0


def natural_duv(mired):
    """Duv of the natural illuminant at this colour temperature: daylight (the D series) sits about +0.0032 above the
    Planckian locus from 5000 K up, incandescent and halogen sit on it below 4000 K; blended between. A cast with this
    Duv has no tint: only departures from it are green/magenta."""
    s = float(np.clip((250.0 - mired) / 50.0, 0.0, 1.0))
    return 0.0032 * s * s * (3 - 2 * s)


def xy1960(rg, bg):
    xyz = cs.M_WORK_TO_XYZ @ np.array([2.0 ** rg, 1.0, 2.0 ** bg])
    x, y = (xyz / xyz.sum())[:2]
    d = -2.0 * x + 12.0 * y + 3.0
    return np.array([4.0 * x / d, 6.0 * y / d])


def neutral_to_locus(rg, bg):
    """A working-space neutral (log2 R/G, log2 B/G) -> (mired, tint): mired of the nearest point of the Planckian
    locus (CCT), and tint = Duv relative to the natural illuminant at that CCT (positive = green), so an on-locus
    tungsten source or a D-series daylight has tint 0 (the tester found the v2.0 straight D65 tangent axes gave
    2700 K a tint of +16 steps)."""
    uv = xy1960(rg, bg)
    dd = np.sum((_LOCUS_GRID - uv) ** 2, -1)
    i = int(np.clip(np.argmin(dd), 1, len(_MIRED_GRID) - 2))
    # parabolic refinement of the closest grid point
    a, b, cc = dd[i - 1], dd[i], dd[i + 1]
    den = a - 2 * b + cc
    t = 0.5 * (a - cc) / den if den > 1e-18 else 0.0
    m = float(_MIRED_GRID[i] + float(np.clip(t, -1, 1)) * 0.25)
    p = planck_uv(1e6 / m)
    tan = planck_uv(1e6 / (m + 0.5)) - planck_uv(1e6 / (m - 0.5))
    nrm = np.array([-tan[1], tan[0]]) * (1 if tan[0] < 0 else -1)     # unit normal pointing to +v (green side)
    nrm = nrm / np.hypot(*nrm)
    if nrm[1] < 0:
        nrm = -nrm
    duv = float(np.sign((uv - p) @ nrm) * np.hypot(*(uv - p)))
    return m, duv - natural_duv(m)


def locus_to_neutral(mired, tint):
    m = float(np.clip(mired, 40.0, 599.0))
    p = planck_uv(1e6 / m)
    tan = planck_uv(1e6 / (m + 0.5)) - planck_uv(1e6 / (m - 0.5))
    nrm = np.array([-tan[1], tan[0]])
    nrm = nrm / np.hypot(*nrm)
    if nrm[1] < 0:
        nrm = -nrm
    u, v = p + (tint + natural_duv(m)) * nrm
    x, y = 3 * u / (2 * u - 8 * v + 4), 2 * v / (2 * u - 8 * v + 4)
    rgb = cs.M_XYZ_TO_WORK @ np.array([x / y, 1.0, (1 - x - y) / y])
    return float(math.log2(rgb[0] / rgb[1])), float(math.log2(rgb[2] / rgb[1]))


def degree_of_adaptation(la):
    """CIECAM02 degree of adaptation D for adapting luminance la (cd/m2), average surround (F = 1)."""
    return float(1.0 - (1.0 / 3.6) * math.exp((-la - 42.0) / 92.0))


class Clip:
    """Per-clip working state in the solve: the samples, the measurements and the grade being built."""

    def __init__(self, st):
        self.st = st
        self.id = st['clip']
        z = np.load(st['samples_path'])
        self.code_u8 = z['code']                       # frames x samples x 3
        self.frames = list(z['frame'])
        self.code = self.code_u8.reshape(-1, 3).astype(np.float64) / 255.0
        self.frame_of = np.repeat(np.array(self.frames), self.code_u8.shape[1])
        self.raw_max = self.code.max(-1)               # sensor clip is judged on the camera's own codes
        if st.get('hold_e') and len(st['hold_e']) == len(self.frames):
            # a held take is measured as it will be seen: each sampled frame through its exposure hold (a gain in
            # scene-linear light, applied on the camera code like the exporter's nodes do through the grade)
            e = np.repeat(np.asarray(st['hold_e'], float), self.code_u8.shape[1])[:, None]
            self.code = np.clip(cs.linear_to_slog3(cs.slog3_to_linear(self.code) * 2.0 ** e), 0.0, 1.0)
        self.offers = {}
        self.face = z['face_code'].astype(np.float64) / 255.0
        self.face_frame = z['face_frame']
        self.face_size = z['face_size']
        n = len(self.code)
        self.sub = np.sort(np.random.default_rng(1).choice(n, min(n, 24000), replace=False))   # for iterative searches
        # the darkest DARK_EVAL share by camera luminance: the display's low percentiles are found among them (the grade
        # is monotonic in luminance up to small hue effects), which makes the black searches 25x cheaper
        lum = cs.slog3_to_linear(self.code) @ cs.rgb_to_xyz_matrix(cs.PRIMARIES[st['gamut']])[1]
        self.dark = np.sort(np.argsort(lum)[:max(200, int(DARK_EVAL * n))])
        self.g = {'version': 2, 'gamma': 'S-Log3', 'gamut': st['gamut'], 'black': [0.0, 0.0, 0.0], 'exposure': 0.0,
                  'neutral': [0.0, 0.0], 'saturation': 1.0, 'scene_white': 'auto'}
        if st.get('clip_code_measured'):
            lo = 0.84 - stops_below_base(st.get('gain_db')) * cs.SLOG3_STOP
            self.g['clip_code'] = float(np.clip(st['clip_code_measured'], lo, 0.92))
        self.ev = {}       # evidence: parameter -> record
        self.flags = {}    # topic -> text (a later step overwrites an earlier statement on the same topic)

    def flag(self, topic, text):
        self.flags[topic] = text

    def restrict(self, frames):
        """Keep only the samples of these cached frames (one light environment of a take that moves between two)."""
        keep = np.isin(self.frame_of, list(frames))
        self.code, self.frame_of, self.raw_max = self.code[keep], self.frame_of[keep], self.raw_max[keep]
        self.frames = [f for f in self.frames if f in set(frames)]
        n = len(self.code)
        self.sub = np.sort(np.random.default_rng(1).choice(n, min(n, 24000), replace=False))
        lum = cs.slog3_to_linear(self.code) @ cs.rgb_to_xyz_matrix(cs.PRIMARIES[self.st['gamut']])[1]
        self.dark = np.sort(np.argsort(lum)[:max(200, int(DARK_EVAL * n))])

    def note(self, param, value, rule, conf, **meas):
        self.ev[param] = {'value': value, 'rule': rule, 'confidence': r(conf, 2), 'measured': meas}

    def stages(self, g=None, code=None, sel=None):
        c = self.code if code is None else code
        if sel is not None:
            c = c[sel]
        return cs.grade_stages(c, self.g if g is None else g)


# =====================================================================================================================
# 1. black


def solve_black(c):
    """Rule: lens flare / haze is an additive veil in linear light, roughly neutral. Its level is read from the joint
    darkest pixels (darkest 1 % by max(R,G,B), their min channel), so a dark saturated object is not taken for veil.
    A real scene reaches REAL_BLACK x its median in its darkest 1 %; only the excess is veil. (solve_blacks may remove
    more to match the group's display blacks, but never beyond the same FLARE_SAFE limit, and the darkest 0.5 % keep
    CRUSH_Y on the display.) Equal values on the three
    camera channels remove it without tinting the shadows (the per-channel v1 estimate tinted them) and restore
    contrast AND saturation, which a ratio-preserving toe ('flare') cannot do. Never more than FLARE_SAFE of the
    darkest 0.5 % min-channel level, so nothing real goes below black."""
    st = c.st
    veil = st['veil']
    floor = REAL_BLACK * st['median_lin']
    excess = max(0.0, veil - floor)
    b = min(FLARE_STRENGTH * excess, FLARE_CAP, FLARE_SAFE * max(st['min_p05'], 0.0))
    spread = float(np.std(st['veil_frames'])) if len(st['veil_frames']) > 1 else 0.0
    conf = float(np.clip(1.0 - spread / max(veil, 1e-4), 0.2, 1.0))
    c.b_safe = FLARE_SAFE * max(st['min_p05'], 0.0)
    c.g['black'] = [b, b, b]
    c.note('black', r(b, 5), 'neutral veil = joint-dark level - %.4g x median (real-black floor), x%.2f, capped' % (REAL_BLACK, FLARE_STRENGTH),
           conf, veil=veil, median_lin=st['median_lin'], floor=r(floor, 5), min_p05=st['min_p05'], frame_spread=r(spread, 5))


# =====================================================================================================================
# 2. preferred exposure, absolute luminance


def scene_stops(c, g=None):
    gg = dict(c.g if g is None else g, exposure=0.0, neutral=[0.0, 0.0], saturation=1.0)
    work = cs.camera_to_working(c.code, gg['gamut'], gg['black'])
    lum = np.maximum(work @ cs.LUMA_WORK, 1e-6)
    return np.log2(lum / 0.18), c.raw_max >= c.g.get('clip_code', cs.DEFAULT_GRADE['clip_code']) - 0.01


def own_exposure(c, sel=None):
    """Two anchors, mid-tones (35th percentile at the key target) and diffuse whites (95th percentile of unclipped pixels
    at the white target), weighted by the scene's dimness; never diffuse whites above H_MAX unless that would put the
    35th percentile below Q_FLOOR (back-light and light sources may clip)."""
    stops, clipped = scene_stops(c)
    if sel is not None:
        stops, clipped = stops[sel], clipped[sel]
    p35 = float(np.percentile(stops, 35))
    unc = stops[~clipped] if (~clipped).sum() > 200 else stops
    p95u = float(np.percentile(unc, 95))
    dim = c.dim
    tkey = T35 + DIM_PER_STOP['key'] * dim
    twhite = H_TGT + DIM_PER_STOP['white'] * dim
    w = min(0.9, W_HI + DIM_PER_STOP['w_hi'] * dim)
    e = (1 - w) * (tkey - p35) + w * (twhite - p95u)
    e = min(e, max(H_MAX - p95u, Q_FLOOR - p35))
    return e, p35, p95u


def solve_own(c):
    """Rule: the absolute luminance of the scene's bright surfaces (camera EV100 + the measured 95th percentile, by the
    reflected-light meter equation) says how dark the scene really was. Below L_DIM the targets drop and the whites
    weigh more (DIM_PER_STOP): night stays night, a lamp-lit room stays a dim room, but white objects stay white."""
    st = c.st
    stops, clipped = scene_stops(c)
    unc = stops[~clipped] if (~clipped).sum() > 200 else stops
    p95u = float(np.percentile(unc, 95))
    ev = st['ev100']
    assumed = None
    if ev is None:
        # the anamorphic lens reports nothing; it is a fast manual lens (T2.9): assume it was used wide open. That is a
        # lower bound on the light (low confidence); it is used only for the dimness of the scene, never for matching
        ev = ev100({'shutter_s': st['shutter_s'], 'iso': st['iso']}, 2.9)
        assumed = 'f/2.9 assumed (no lens data)'
    c.l_key = K_METER * 2.0 ** ev / 100.0 * 2.0 ** p95u     # cd/m2 of the 95th percentile (0.18 * 2^p / 0.18)
    c.dim = float(np.clip(math.log2(L_DIM / max(c.l_key, 1e-4)), 0.0, DIM_STOPS_MAX))
    e, p35, p95u = own_exposure(c)
    c.own = e
    c.note('key', {'mid_target': r(T35 + DIM_PER_STOP['key'] * c.dim, 3), 'white_target': r(H_TGT + DIM_PER_STOP['white'] * c.dim, 3),
                   'white_weight': r(min(0.9, W_HI + DIM_PER_STOP['w_hi'] * c.dim), 2)},
           'targets from the dimness of the scene: %.2f stops below %.0f cd/m2' % (c.dim, L_DIM), 0.5 if assumed else 0.8,
           bright_surface_luminance_cd_m2=r(c.l_key, 4), ev100=r(ev, 2), aperture=assumed or st['f_number'], p35_stops=r(p35, 3),
           p95_unclipped_stops=r(p95u, 3), own_exposure=r(e, 3))


# =====================================================================================================================
# 3. exposure: lighting groups, EV mapping, partial adaptation


def adapt(d):
    """Departure d (stops) of a clip's own preference from the group mapping -> how much of it is applied. The part that
    stays visible grows like ADAPT_KEEP * d for small d and saturates at ADAPT_MAX (compressive: the eye adapts
    partially; a dark alley stays darker than the street, but not by 2 stops)."""
    kept = ADAPT_MAX * math.tanh(ADAPT_KEEP * d / ADAPT_MAX)
    return d - kept


def lighting_groups(clips):
    groups, prev = [], None
    for c in clips:
        t = datetime.datetime.fromisoformat(c.st['start'].replace('Z', '+00:00'))
        new = prev is None
        if prev is not None:
            pc, pend = prev
            dl = abs(math.log2(max(c.l_key, 1e-4) / max(pc.l_key, 1e-4)))
            # a long pause matters for daylight (the sun moves) or when the bright surfaces changed; a lamp-lit room with
            # unchanged luminance is the same light after any pause
            daylight = min(c.l_key, pc.l_key) >= L_DIM
            new = ((t - pend).total_seconds() > GROUP_GAP_S and (daylight or dl > GROUP_GAP_DL)) or dl > GROUP_DL \
                or getattr(c, 'env', None) != getattr(pc, 'env', None)
        if new:
            groups.append([])
        groups[-1].append(c)
        prev = (c, t + datetime.timedelta(seconds=c.st['duration_s']))
    return groups


def shutter_seconds(st):
    if st.get('shutter_s'):
        return float(st['shutter_s'])
    sh = str(st.get('shutter') or '')
    try:
        if '/' in sh:
            n, d = sh.split('/')
            return float(n) / float(d)
        return float(sh) if sh else None
    except ValueError:
        return None


def relative_ev(st):
    """EV of the camera settings without the aperture: log2(1/t) - log2(ISO/100). For a lens that reports no aperture
    this is the exact EV difference between clips under the assumption that the (manual) aperture was not touched."""
    t = shutter_seconds(st)
    if not t or not st.get('iso'):
        return None
    return math.log2(1.0 / t) - math.log2(st['iso'] / 100.0)


def ev_fit(members, evs, label, report):
    """One EV population: anchor (median residual of own exposure vs EV difference), and the trust test: residual
    spread <= ND_MAD and, with enough EV range for the test to have power, a slope of own exposure on EV >= ND_SLOPE.
    Returns (trusted, ref, anchor, mad, slope)."""
    ref = float(np.median([evs[c.id] for c in members]))
    x = np.array([evs[c.id] - ref for c in members])
    y = np.array([c.own for c in members])
    resid = y - x
    anchor = float(np.median(resid))
    mad = float(np.median(np.abs(resid - anchor)))
    rng_ev = float(x.max() - x.min())
    slope = float(np.polyfit(x, y, 1)[0]) if rng_ev >= ND_RANGE else None
    trusted = mad < ND_MAD and (slope is None or slope >= ND_SLOPE)
    # exhausted exposure: every clip at a high ISO and at (or below) the slowest normal shutter for its frame rate. The
    # operator had no light left: a lens without electronic aperture is then wide open (it cannot be opened further and
    # nobody stops down at ISO 3200+), so the aperture-unchanged assumption is physically safe; a low slope then means
    # the operator rode ISO with the scene's brightness, which is exactly what the EV mapping must keep.
    exhausted = all(c.st['ev100'] is None and (c.st.get('iso') or 0) >= EXHAUSTED_ISO
                    and (shutter_seconds(c.st) or 0) >= 1.0 / (2.0 * (c.st.get('fps') or 24.0)) for c in members)
    if not trusted and exhausted and mad < ND_MAD:
        trusted = True
        label += '; exposure exhausted (ISO >= %d at the slowest shutter): lens wide open, slope test waived' % EXHAUSTED_ISO
    weight = float(np.clip((ND_MAD - mad) / (ND_MAD - ND_MAD_FULL), 0.0, 1.0)) if trusted else 0.0
    report.append('  EV test (%s, %d clips): range %.2f st, slope of own exposure on EV difference %s (physics: 1), residual MAD %.2f '
                  '(full trust <= %.1f, none >= %.1f) -> %s'
                  % (label, len(members), rng_ev, 'n/a' if slope is None else '%.2f' % slope, mad, ND_MAD_FULL, ND_MAD,
                     ('used, physics weight %.2f' % weight) if trusted else 'REJECTED'))
    if trusted and weight < 1.0:
        for c in members:
            c.flag('physics', 'exposure physics only partly trusted (%s: residual spread %.2f st, physics weight %.2f, blended with '
                   'set-up statistics): check that the exposures within the shoot feel consistent' % (label, mad, weight))
    if not trusted:
        for c in members:
            c.flag('nd', 'EV differences do not explain the brightness (%s: slope %s, residual spread %.2f st): variable ND or changing '
                   'light likely, statistics within (ISO, shutter) set-ups used' % (label, 'n/a' if slope is None else '%.2f' % slope, mad))
    return trusted, ref, anchor, mad, slope, weight


def solve_exposure(group, report):
    """Two EV populations per lighting group: clips with lens data (full EV100) and clips without (the manual anamorphic
    lens: relative EV from ISO and shutter, aperture assumed unchanged within the group - their absolute offset to the
    lens population is unknown, so each population has its own anchor). Each population that passes the trust test is
    mapped by physics; the rest fall back to statistics within a set-up. After an ND rejection the f-number no longer
    defines brightness, so set-ups are keyed by (ISO, shutter) only."""
    phys = {}
    pweight = {}            # clip -> (physics weight, residual MAD) for populations that passed the trust test
    rejected = set()
    pops = [('lens data, EV100', [c for c in group if c.st['ev100'] is not None], lambda st: st['ev100']),
            ('no lens data, relative EV from ISO and shutter, aperture assumed unchanged',
             [c for c in group if c.st['ev100'] is None and relative_ev(c.st) is not None], relative_ev)]
    for label, members, fn in pops:
        if not members:
            continue
        evs = {c.id: fn(c.st) for c in members}
        if len(members) == 1:
            c = members[0]
            phys[c.id] = (c.own, 'physics: single clip (%s) is its own anchor' % label, 0.0)
            continue
        trusted, ref, anchor, mad, slope, weight = ev_fit(members, evs, label, report)
        if trusted:
            for c in members:
                phys[c.id] = (anchor + (evs[c.id] - ref), 'physics (%s): group anchor %+.2f + EV difference %+.2f'
                              % (label, anchor, evs[c.id] - ref), mad)
                pweight[c.id] = (weight, mad)
        else:
            rejected.update(c.id for c in members)
    # a lone clip of a population in a group whose other population has a physical mapping: shift it like the group
    multi = [c for c in group if c.id in phys and not phys[c.id][1].startswith('physics: single')]
    if multi:
        off = float(np.median([phys[c.id][0] - c.own for c in multi]))
        for c in group:
            if c.id in phys and phys[c.id][1].startswith('physics: single'):
                phys[c.id] = (c.own + off, 'statistics: lone clip shifted like the rest of the group (%+.2f st)' % off, 0.0)
    # statistics within a camera set-up for the rest
    rest = [c for c in group if c.id not in phys or pweight.get(c.id, (1.0,))[0] < 1.0]
    setups = {}
    stat = {}
    for c in rest:
        key = (c.st['iso'], c.st['shutter']) if c.id in rejected else (c.st['iso'], c.st['shutter'], c.st['f_number'])
        setups.setdefault(key, []).append(c)
    for key, members in setups.items():
        m = float(np.median([c.own for c in members]))
        for c in members:
            stat[c.id] = (m, 'statistics: set-up median of own exposures (ISO %s, %s%s)%s' % (
                key[0], key[1], (', ' + str(key[2] or 'no lens data')) if len(key) > 2 else '',
                '; this set-up holds only this clip, so it is effectively per-clip' if len(members) == 1 else ''),
                float(np.median([abs(x.own - m) for x in members])))
    def place(base, why):
        d = c.own - base
        if why.startswith('physics'):
            return base + adapt(d), d, d - adapt(d)
        e = c.own - float(np.clip(STAT_PULL * d, -STAT_PULL_MAX, STAT_PULL_MAX))
        return e, d, e - base
    for c in group:
        w = pweight.get(c.id, (1.0, None))[0] if c.id in phys else 0.0
        if c.id in phys and w >= 1.0:
            base, why, mad = phys[c.id]
            e, d, kept = place(base, why)
        elif c.id not in phys:
            base, why, mad = stat[c.id]
            e, d, kept = place(base, why)
        else:
            # partly trusted physics: blend the two placements (see ND_MAD_FULL / ND_MAD)
            pb, pwhy, mad = phys[c.id]
            sb, swhy, _ = stat[c.id]
            ep, dp, _ = place(pb, pwhy)
            es, ds, _ = place(sb, swhy)
            e = w * ep + (1 - w) * es
            base = w * pb + (1 - w) * sb
            d = c.own - base
            kept = e - base
            why = 'physics blended with statistics, physics weight %.2f (residual spread %.2f st): [%s] + [%s]' % (w, mad, pwhy, swhy)
        lift = LIFT_MAX.get(c.st['iso'], 1.0 if (c.st['iso'] or 0) > 25600 else 2.0)
        e = float(np.clip(e, E_MIN, lift))
        c.g['exposure'] = e
        c.note('exposure', r(e, 3), why + '; departure of the own exposure %+.2f st, of which %.2f st stays visible' % (d, kept),
               r(0.6 + 0.25 * w, 2) if why.startswith('physics') else 0.6, own_exposure=r(c.own, 3), mapping=r(base, 3), departure=r(d, 3),
               group_residual_mad=r(mad, 3), physics_weight=r(w, 3), lift_limit=lift)
        if e > 1.0 and (c.st['iso'] or 0) >= 6400:
            c.flag('noise', 'under-exposed at ISO %s, lifted %+.1f st: noise' % (c.st['iso'], e))


# =====================================================================================================================
# 3b. light environments and the night (low-key) intent


def frame_chroma(c):
    """Per cached frame: (frame, log2 R/G, log2 B/G) of its bright near-neutral-ish surfaces (the brightest 30 % of the
    unclipped pixels, after veil removal): what the light makes of the scene's lit surfaces."""
    work = cs.camera_to_working(c.code, c.st['gamut'], c.g['black'])
    lum = work @ cs.LUMA_WORK
    ok = (c.raw_max < c.g.get('clip_code', 0.875) - 0.03) & (work.min(-1) > 1e-4)
    out = []
    for f in c.frames:
        m = ok & (c.frame_of == f)
        if m.sum() < 60:
            continue
        m &= lum >= np.percentile(lum[m], 70)
        px = work[m]
        out.append((f, float(np.median(np.log2(px[:, 0] / px[:, 1]))), float(np.median(np.log2(px[:, 2] / px[:, 1])))))
    return out


def split_light(c):
    """A take that moves between two lights (a pan from a lamp-lit room to the city through a window): the contiguous
    split of its frames' chroma with the largest distance between the two sides' medians, when that distance exceeds
    ENV_DIST and each side holds ENV_MIN_SHARE of the take. Returns (frames A, frames B, t_fade_start, t_fade_end) or None."""
    fc = frame_chroma(c)
    n = len(fc)
    if n < 6:
        return None
    a = np.array([[x[1], x[2]] for x in fc])
    best = None
    for k in range(max(2, int(math.ceil(ENV_MIN_SHARE * n))), n - max(2, int(math.ceil(ENV_MIN_SHARE * n))) + 1):
        d = float(np.hypot(*(np.median(a[:k], 0) - np.median(a[k:], 0))))
        if best is None or d > best[0]:
            best = (d, k)
    if best is None or best[0] <= ENV_DIST:
        return None
    k = best[1]
    ma, mb = np.median(a[:k], 0), np.median(a[k:], 0)
    ina = np.hypot(*(a - ma).T) <= ENV_TOL
    inb = np.hypot(*(a - mb).T) <= ENV_TOL
    first_b = next((i for i in range(n) if inb[i] and all(inb[i:i + 2])), k)
    last_a = max([i for i in range(first_b) if ina[i]] or [k - 1])
    times = dict(zip(c.st['frames'], c.st.get('frame_times') or c.st['frames']))
    fa = [fc[i][0] for i in range(last_a + 1) if ina[i]]
    fb = [fc[i][0] for i in range(first_b, n) if inb[i]]
    if len(fa) < 2 or len(fb) < 2:
        return None
    return fa, fb, float(times[fc[last_a][0]]), float(times[fc[first_b][0]]), [r(v, 3) for v in ma], [r(v, 3) for v in mb]


def light_environments(shoot):
    """Takes in one light: the same camera white-balance setting (mode, and the preset's Kelvin), bright surfaces of
    the same chromaticity (within ENV_DIST of the environment's median) and, in daylight, no long pause (lamps do not
    move; the sun does). A take joins the closest environment that fits, so a short excursion into another light (or
    the second part of a take) does not split the ones around it. One neutral per environment (solve_wb), one night
    key (solve_night); the steady white balance matches takes only inside one (wbsteady, via the evidence)."""
    envs = []
    for c in shoot:
        mode = str(c.st.get('wb_mode') or c.st.get('awb') or '').lower()
        key = ('auto',) if mode.startswith('auto') else (mode, c.st.get('wb_kelvin'), c.st.get('wb_preset_code'))
        fc = frame_chroma(c)
        ch = np.median(np.array([[x[1], x[2]] for x in fc]), 0) if fc else None
        c.light = None if ch is None else [r(v, 3) for v in ch]
        t = datetime.datetime.fromisoformat(c.st['start'].replace('Z', '+00:00'))
        best = None
        for e in envs:
            if e['key'] != key:
                continue
            gap = (t - e['end']).total_seconds()
            if gap > GROUP_GAP_S and max(c.l_key, e['l_key']) >= L_DIM:
                continue
            cent = np.median(np.array(e['ch']), 0) if e['ch'] else None
            d = float(np.hypot(*(ch - cent))) if ch is not None and cent is not None else 0.0
            if d <= ENV_DIST and (best is None or d < best[0]):
                best = (d, e)
        if best is None:
            envs.append({'key': key, 'clips': [], 'ch': [], 'end': t, 'l_key': c.l_key})
            e = envs[-1]
        else:
            e = best[1]
        e['clips'].append(c)
        if ch is not None:
            e['ch'].append(ch)
        e['end'] = max(e['end'], t + datetime.timedelta(seconds=float(c.st['duration_s'])))
        e['l_key'] = max(e['l_key'], c.l_key)
    return [e['clips'] for e in envs]


def display_median(c, e, sel=None):
    g = dict(c.g, exposure=float(e), neutral=[0.0, 0.0], saturation=1.0)
    return float(np.median(luma(c.stages(g, sel=c.sub if sel is None else sel)['code'])))


def night_facts(c):
    """What says night: the absolute luminance of the bright surfaces, the gain at the shutter, the surround and the
    point light sources (scene-linear, at the camera's exposure, held)."""
    stops, clipped = scene_stops(c, dict(c.g, black=[0.0, 0.0, 0.0]))
    med = float(np.median(stops))
    pts = float(np.percentile(stops, 99.5)) - med
    fps = float(c.st.get('fps') or 24.0)
    sh = shutter_seconds(c.st) or 0.0
    gain = c.st.get('gain_db')
    exhausted = gain is not None and gain >= NIGHT_GAIN_DB and sh >= 1.0 / (1.5 * fps) - 1e-9
    dim = c.l_key < NIGHT_L
    low = bool(dim or (exhausted and pts >= NIGHT_POINTS and med <= math.log2(NIGHT_SURROUND)))
    return {'low_key': low, 'bright_surfaces_cd_m2': r(c.l_key, 3), 'gain_db': gain, 'shutter_s': r(sh, 5),
            'exposure_exhausted': exhausted, 'median_stops': r(med, 2), 'points_stops_above_median': r(pts, 2),
            'clipped_share': r(float(clipped.mean()), 5)}


def lift_max(iso):
    for lim, v in NIGHT_LIFT_MAX:
        if (iso or 0) <= lim:
            return v
    return NIGHT_LIFT_MAX[-1][1]


def solve_night(env, report):
    """Rule (night intent): a low-key take keeps the camera's exposure; within its light environment it is moved
    towards the environment's night key only by a share of its distance (NIGHT_DOWN / NIGHT_UP, NIGHT_DEAD, lift limit
    by ISO). What the old solve would have done is kept as the offer 'lift' (creative, never applied)."""
    low = []
    for c in env:
        c.night = night_facts(c)
        c.low_key = c.night['low_key']
        if c.low_key:
            low.append(c)
    if not low:
        return
    meds = {c.id: display_median(c, 0.0) for c in low}
    lum = float(np.median([c.l_key for c in low]))
    hi = float(np.clip(NIGHT_KEY_RANGE[1] + NIGHT_KEY_PER_STOP[0] * math.log2(max(lum, 1e-3)), NIGHT_KEY_RANGE[1], NIGHT_KEY_PER_STOP[1]))
    key = float(np.clip(np.median(list(meds.values())), NIGHT_KEY_RANGE[0], hi))
    for c in low:
        lo, hi = -3.0, 3.0
        if display_median(c, lo) > key:
            d = lo
        elif display_median(c, hi) < key:
            d = hi
        else:
            for _ in range(14):
                mid = 0.5 * (lo + hi)
                if display_median(c, mid) < key:
                    lo = mid
                else:
                    hi = mid
            d = 0.5 * (lo + hi)
        if abs(d) < NIGHT_DEAD:
            e = 0.0
        elif d < 0:
            e = NIGHT_DOWN * d
        else:
            e = min(NIGHT_UP * d, lift_max(c.st.get('iso')))
        old = c.g['exposure']
        if old > e + 0.1:
            c.offers['lift'] = {'exposure': r(old, 2), 'stops': r(old - e, 2),
                                'words': 'Brighter, towards how the eye adapts (the night opens up; the noise rises with it).'}
        c.g['exposure'] = float(e)
        c.note('exposure', r(e, 3), 'night intent: the camera\'s exposure kept; %+.2f st towards the environment\'s night key '
               '(display %.0f %%; this take %.0f %% at the camera\'s exposure, %+.2f st away)' % (e, key * 100, meds[c.id] * 100, d),
               0.75, night=c.night, night_key=r(key, 3), distance_stops=r(d, 3), daylight_solve=r(old, 3))
    report.append('  night intent (%s): key %.0f %% for %s' % (' '.join(c.id for c in env), key * 100,
                  ', '.join('%s %+.2f' % (c.id, c.g['exposure']) for c in low)))


def solve_night_black(c):
    """Rule (h): a low-key take's black is a hue-preserving flare (never per-channel) that puts the darkest 1 % of its
    darkest frame at NIGHT_P1 on screen, at most NIGHT_FLARE_CAP; none when the frame has no true black (its darkest
    1 % within NIGHT_TRUE_BLACK stops of its median) or is already dark enough."""
    c.g['black'] = [0.0, 0.0, 0.0]
    stops, _ = scene_stops(c, dict(c.g, black=[0.0, 0.0, 0.0]))
    span = float(np.percentile(stops, 99.5) - np.median(stops))      # light sources in frame
    lum = cs.slog3_to_linear(c.code) @ cs.rgb_to_xyz_matrix(cs.PRIMARIES[c.st['gamut']])[1]
    sel = []
    for f in c.frames:
        m = np.flatnonzero(c.frame_of == f)
        if len(m) >= 100:
            sel.append(m[np.argsort(lum[m])[:max(10, len(m) // 20)]])    # the darkest 5 % of each frame

    def p1(fl):
        g = dict(c.g, flare=float(fl))
        # the darkest 1 % of a frame = the 20th percentile of its darkest 5 %
        return min(float(np.percentile(luma(c.stages(g, sel=s)['code']), 20)) for s in sel) if sel else 0.0
    before = p1(0.0)
    f = 0.0
    if span >= NIGHT_TRUE_BLACK and before > NIGHT_P1:
        lo, hi = 0.0, NIGHT_FLARE_CAP
        if p1(hi) > NIGHT_P1:
            f = hi
        else:
            for _ in range(12):
                mid = 0.5 * (lo + hi)
                if p1(mid) > NIGHT_P1:
                    lo = mid
                else:
                    hi = mid
            f = hi
    c.g['flare'] = float(f)
    c.note('black', 0.0, 'night intent: hue-preserving flare %.4f (never per-channel black) so the darkest 1 %% of the darkest '
           'frame sits at or below %.1f %%%s' % (f, NIGHT_P1 * 100, '' if span >= NIGHT_TRUE_BLACK else '; no light source and no true black in frame: left alone'),
           0.7, flare=r(f, 5), display_p1_before=r(before, 4), display_p1_after=r(p1(f), 4), lights_above_median_stops=r(span, 2))


def camera_clip_codes(clips, report):
    """Rule (f): sensor clip is a property of the camera (and its gamma): the median of the levels measured on the clips
    of one camera that clip (a plateau at the top) is used for its clips that do not, instead of the a6500's 0.875."""
    by = {}
    for c in clips:
        if c.st.get('clip_code_measured'):
            # brought to the camera's base-ISO level (a take under the base ISO clips lower: stops_below_base)
            v = float(c.st['clip_code_measured']) + stops_below_base(c.st.get('gain_db')) * cs.SLOG3_STOP
            by.setdefault(c.st.get('camera') or '?', []).append(v)
    for cam, v in sorted(by.items()):
        report.append('  sensor clip %s: %.3f (median of %d clips that clip, at base ISO)' % (cam, float(np.median(v)), len(v)))
    for c in clips:
        v = by.get(c.st.get('camera') or '?')
        below = stops_below_base(c.st.get('gain_db'))
        if 'clip_code' not in c.g and (v or below > 0):
            base = float(np.clip(np.median(v), 0.84, 0.92)) if v else 0.8824     # ingest's measured FX3A level (8-bit cache scale)
            c.g['clip_code'] = expected_clip_code(base, c.st.get('gain_db'))
            c.clip_code_from = 'camera' if not below else 'camera, %.1f stops under base ISO' % below
        elif below > 0 and 'clip_code' in c.g:
            # a measured plateau far from where this gain clips is something else (a lamp, a white wall)
            exp_ = expected_clip_code(float(np.median(v)) if v else 0.8824, c.st.get('gain_db'))
            if abs(c.g['clip_code'] - exp_) > 0.03:
                c.g['clip_code'] = exp_
                c.clip_code_from = 'camera, %.1f stops under base ISO' % below


# =====================================================================================================================
# 4. white balance


def neutral_estimate(c, prior=(0.0, 0.0)):
    """Mean-shift on the chromaticity of bright, unclipped, near-neutral pixels (after black removal and exposure).
    Brightness weights favour bright near-neutral surfaces (walls, white fur, clouds) over the grey-world average; hue
    regions of foliage (green-dominant) are excluded because they are never neutral. Returns rg, bg, support, frame
    spread."""
    g = dict(c.g, neutral=[0.0, 0.0], saturation=1.0)
    work = cs.camera_to_working(c.code, g['gamut'], g['black']) * 2.0 ** g['exposure']
    lum = work @ cs.LUMA_WORK
    stops = np.log2(np.maximum(lum, 1e-6) / 0.18)
    ok = (stops > -1.0) & (stops < 3.2) & (c.raw_max < c.g.get('clip_code', 0.875) - 0.03) & (work.min(-1) > 1e-4)
    if ok.sum() < 300:
        return None
    px = work[ok]
    a, b = np.log2(px[:, 0] / px[:, 1]), np.log2(px[:, 2] / px[:, 1])
    fr = c.frame_of[ok]
    keep = ~((a < -0.12) & (b < -0.12)) & (np.abs(a) < 0.7) & (np.abs(b) < 0.7)
    a, b, fr, wb = a[keep], b[keep], fr[keep], 2.0 ** (0.5 * np.clip(stops[ok][keep], -1, 3))
    if len(a) < 200:
        return None
    ca, cb = prior
    for sigma in (0.25, 0.16, WB_SIGMA, WB_SIGMA):
        w = wb * np.exp(-((a - ca) ** 2 + (b - cb) ** 2) / (2 * sigma * sigma))
        if w.sum() < 1e-6:
            return None
        ca, cb = float((w * a).sum() / w.sum()), float((w * b).sum() / w.sum())
    inside = ((a - ca) ** 2 + (b - cb) ** 2) < WB_SIGMA ** 2
    support = float(inside.sum() / max(len(c.code), 1))
    # mixed lighting: a second bright near-neutral cluster of comparable weight, far from the first (two illuminants,
    # e.g. a warm lamp and cool window light on white walls). Seeded at the weighted mean of what lies outside.
    out = ~inside & (((a - ca) ** 2 + (b - cb) ** 2) < 0.6 ** 2)
    c.mixed = None
    if out.sum() > 200:
        a2, b2 = float(np.average(a[out], weights=wb[out])), float(np.average(b[out], weights=wb[out]))
        for _ in range(4):
            w2 = wb * np.exp(-((a - a2) ** 2 + (b - b2) ** 2) / (2 * WB_SIGMA ** 2))
            a2, b2 = float((w2 * a).sum() / w2.sum()), float((w2 * b).sum() / w2.sum())
        d = math.hypot(a2 - ca, b2 - cb)
        in2 = ((a - a2) ** 2 + (b - b2) ** 2) < WB_SIGMA ** 2
        c.mixed_probe = (a2, b2, float(in2.sum() / max(inside.sum(), 1)), d)
        if d > MIXED_DIST and in2.sum() > MIXED_SHARE * inside.sum():
            c.mixed = c.mixed_probe
    per = []
    for f in np.unique(fr):
        s = inside & (fr == f)
        if s.sum() > 30:
            per.append((float(np.median(a[s])), float(np.median(b[s]))))
    spread = float(np.median([math.hypot(x - ca, y - cb) for x, y in per])) if per else 0.2
    return ca, cb, support, spread


def solve_wb(shoot, report):
    """Clips recorded with different camera white-balance settings (mode or preset) are balanced separately: their
    recorded colours differ by the camera's own (unknown here, see SOLVER.md) offset, so one shoot neutral would be
    wrong for one of them."""
    parts = {}
    for c in shoot:
        parts.setdefault(getattr(c, 'env', None) or (c.st['awb'], c.st['wb_preset_code']), []).append(c)
    for key, part in parts.items():
        if len(parts) > 1:
            report.append('  light environment %s (WB %s): %s' % (key, part[0].st['awb'], ' '.join(c.id for c in part)))
        solve_wb_part(part, report)


def solve_wb_part(shoot, report):
    """Rule: estimate per clip, combine into one shoot neutral (support-weighted median: a recurring large bright
    low-chroma reference dominates), hold each clip near it (more with a fixed camera preset: the same preset in the same
    light gives identical colour), then remove the cast partially, separately along the daylight locus and across it."""
    est = {}
    for c in shoot:
        e = neutral_estimate(c)
        if e:
            e2 = neutral_estimate(c, prior=e[:2])
            est[c.id] = e2 or e
    if not est:
        return
    w = np.array([max(est[k][2], 1e-4) / (0.05 + est[k][3]) for k in est])
    vals = np.array([est[k][:2] for k in est])

    def wmed(v):
        o = np.argsort(v)
        cw = np.cumsum(w[o])
        return float(v[o][np.searchsorted(cw, cw[-1] / 2.0)])
    s_rg, s_bg = wmed(vals[:, 0]), wmed(vals[:, 1])
    s_mir, s_tint = neutral_to_locus(s_rg, s_bg)
    la = float(np.median([c.l_key for c in shoot])) * 0.2    # adapting luminance ~ 20 % of the white (CIECAM02 practice)
    D = degree_of_adaptation(la)
    report.append('  WB shoot neutral rg %+.3f bg %+.3f = %.0f K (%+.0f mired from D65), tint (Duv off the natural locus) %+.4f; '
                  'adapting luminance %.2f cd/m2 -> D %.2f' % (s_rg, s_bg, 1e6 / s_mir, s_mir - MIRED_D65, s_tint, la, D))
    for c in shoot:
        mode = c.st['awb'] or 'Automatic'
        if c.id in est:
            rg, bg, sup, spread = est[c.id]
            conf = float(np.clip(sup / 0.05, 0, 1) * np.clip(1 - spread / 0.15, 0, 1))
        else:
            rg, bg, sup, spread, conf = s_rg, s_bg, 0.0, 0.0, 0.0
        hold = WB_HOLD.get(mode, 0.5) * conf
        m_c, n_c = neutral_to_locus(rg, bg)
        # cast decomposed along the Planckian/daylight locus (mired from D65) and across it (Duv off the natural locus)
        temp = (s_mir - MIRED_D65) + hold * (m_c - s_mir)
        tint = s_tint + hold * (n_c - s_tint)
        # partial removal: along the locus with the degree of adaptation, warm practical light kept beyond a point; the
        # tint is removed separately (no natural illuminant lies off the locus), so warm light stays on the locus
        a_t = WB_REMOVE * D * (WB_PRESET_TRUST if mode == 'Preset' else 1.0)
        rem_t = a_t * temp if temp <= WB_WARM_KEEP_AT else a_t * (WB_WARM_KEEP_AT + WB_WARM_EXCESS * (temp - WB_WARM_KEEP_AT))
        rem_n = WB_TINT_REMOVE * tint * (WB_PRESET_TRUST if mode == 'Preset' else 1.0)
        rem_t, rem_n = float(np.clip(rem_t, -WB_MAX_MIRED, WB_MAX_MIRED)), float(np.clip(rem_n, -WB_MAX_TINT, WB_MAX_TINT))
        c.g['neutral'] = list(locus_to_neutral(MIRED_D65 + rem_t, rem_n))
        c.wb_est = (rg, bg)
        c.note('neutral', [r(v) for v in c.g['neutral']],
               'shoot neutral + %.2f x clip deviation (%s, confidence %.2f); removed %.0f%% along the locus (D %.2f)%s and %.0f%% of the '
               'tint (Duv off the natural locus)' % (hold, mode, conf, a_t * 100, D, ', warm excess over %.0f mired kept at %.0f%%'
                                                      % (WB_WARM_KEEP_AT, (1 - WB_WARM_EXCESS) * 100) if temp > WB_WARM_KEEP_AT else '',
                                                      WB_TINT_REMOVE * 100), 0.3 + 0.6 * conf,
               clip_estimate=[r(rg), r(bg)], clip_support=r(sup, 3), frame_spread=r(spread, 3), shoot_neutral=[r(s_rg), r(s_bg)],
               cast_mired_from_d65=r(temp, 1), cast_cct_k=round(1e6 / (MIRED_D65 + temp)), cast_tint_duv=r(tint, 4),
               removed_mired=r(rem_t, 1), removed_tint_duv=r(rem_n, 4), camera_wb=mode)
        if temp > WB_WARM_KEEP_AT:
            c.flag('warm', 'warm practical light: cast of %.0f mired (about %.0f K) partly kept on purpose' % (temp, 1e6 / (MIRED_D65 + temp)))
        if getattr(c, 'mixed', None):
            a2, b2, share, dist = c.mixed
            m2, n2 = neutral_to_locus(a2, b2)
            c.flag('mixed', 'mixed lighting: a second near-neutral cluster (%.0f %% of the main one, %.2f log2 away, %.0f K tint %+.4f) '
                   '- one global balance cannot neutralise both' % (share * 100, dist, 1e6 / m2, n2))
            c.ev['neutral']['measured']['second_cluster'] = [r(a2), r(b2), r(share, 2)]
        if conf < 0.25:
            c.flag('wb', 'white balance weakly supported (few bright near-neutral surfaces): held to the shoot')


# =====================================================================================================================
# 5./6. highlights and display blacks


def display_p1(c, g=None, sel=None, q=1):
    if sel is None:
        code = c.stages(g, sel=c.dark)['code']
        y = luma(code)
        return float(np.percentile(y, min(100.0, q * len(c.code) / len(c.dark)))), y
    code = c.stages(g, sel=sel)['code']
    y = luma(code)
    return float(np.percentile(y, q)), y


def uncrush(c, g=None, sel=None):
    """Largest neutral veil removal <= the current one that keeps the darkest 0.5 % at CRUSH_Y or above."""
    g = dict(c.g if g is None else g)
    b = g['black'][0]
    if b <= 0 or display_p1(c, g, sel, 0.5)[0] >= CRUSH_Y:
        return b
    lo, hi = 0.0, b
    for _ in range(12):
        mid = 0.5 * (lo + hi)
        if display_p1(c, dict(g, black=[mid] * 3), sel, 0.5)[0] >= CRUSH_Y:
            lo = mid
        else:
            hi = mid
    return lo


def solve_white(group, report, stage='first pass'):
    """Rule: the measured sensor clip level, pushed through each clip's layers A-B, is the scene white; one value per
    lighting group (median) so that clips cut together share one highlight curve (GRADE_ENGINE.md)."""
    w = float(np.median([auto_white(c.g) for c in group]))     # = cs.shared_scene_white(..., 'median'), memoised
    for c in group:
        own = auto_white(c.g)
        c.flags.pop('white', None)
        # a clip exposed well below the group puts its own sensor clip below the shared white: a grey ceiling (the
        # tester measured 86 % on C0076). Keep the shared white unless the clip's own clip level then renders below
        # CLIP_Y_MIN; in that case lower this clip's white just enough (bisection).
        wc = w
        if clip_white_y(c, w) < CLIP_Y_MIN:
            # not monotonic in general (after a strong balance a clipped camera neutral is no longer neutral and the
            # engine's clip desaturation caps it): the largest white on a log grid that reaches CLIP_Y_MIN, otherwise
            # the one that renders the clip level brightest
            grid = w * 2.0 ** -np.linspace(0.0, max(0.1, math.log2(w / (0.5 * min(own, w)))), 25)
            ys = np.array([clip_white_y(c, x) for x in grid])
            okw = grid[ys >= CLIP_Y_MIN]
            wc = float(okw.max()) if len(okw) else float(grid[int(np.argmax(ys))])
            if not len(okw) and stops_below_base(c.st.get('gain_db')) > 0:
                # under the base ISO the sensor clips up to two stops low: the remap's slope limit cannot take it to
                # white, a burnt-out lamp would show grey (C0101: 69 %). Lift the highlights (smooth mask above grey,
                # the colourist's +0.6) just enough that the clip level reaches CLIP_Y_MIN.
                def yh(h):
                    return clip_white_y_h(c, auto_white(dict(c.g, highlights=h)), h)
                lo_, hi_ = 0.0, HL_CLIP_MAX
                if yh(hi_) >= CLIP_Y_MIN:
                    for _ in range(14):
                        mid = 0.5 * (lo_ + hi_)
                        lo_, hi_ = (mid, hi_) if yh(mid) < CLIP_Y_MIN else (lo_, mid)
                c.g['highlights'] = round(hi_, 3)
                c.g['technical'] = sorted(set(c.g.get('technical') or []) | {'highlights'})   # kept under a recipe look
                wc = auto_white(c.g)
                c.note('highlights', r(hi_, 3), 'sensor clips %.1f stops low (camera gain under base ISO): highlights lifted so that '
                       'the clip level renders at %.0f %% Y\' (aim %.0f %%)' % (stops_below_base(c.st.get('gain_db')), yh(hi_) * 100, CLIP_Y_MIN * 100), 0.8)
                if yh(hi_) >= CLIP_Y_MIN:
                    okw = [wc]
                else:
                    ys = np.array([yh(hi_)])
            if not len(okw):
                c.flag('white', 'clipped highlights reach only %.0f %% Y\' (the balance leaves the clipped sensor level coloured)' % (ys.max() * 100))
        c.g['scene_white'] = round(wc, 4)
        c.note('scene_white', r(wc, 3), 'median over the lighting group of the sensor clip level through layers A-B%s' % (
               ', lowered for this clip so that its own sensor clip renders at %.0f %% Y\' (it sits below the group)' % (CLIP_Y_MIN * 100)
               if wc < w else ''), 0.8, clip_level_display_y=r(clip_white_y(c, wc), 3),
               clip_code=c.g.get('clip_code', cs.DEFAULT_GRADE['clip_code']), clip_plateau_share=c.st['clip_plateau_share'],
               auto_scene_white=r(own, 3), group_scene_white=r(w, 3))
    report.append('  [%s] scene white %.2f for %d clips' % (stage, w, len(group)))


_MEMO = {}


def _memo(kind, g, fn):
    key = (kind, json.dumps(g, sort_keys=True, default=float))
    if key not in _MEMO:
        _MEMO[key] = fn()
    return _MEMO[key]


def clip_white_y(c, w):
    g = dict(c.g, scene_white=float(w))
    code = np.full((1, 3), g.get('clip_code', cs.DEFAULT_GRADE['clip_code']))
    return _memo('cwy', g, lambda: float(luma(cs.grade_stages(code, g)['code'])[0]))


def clip_white_y_h(c, w, h):
    g = dict(c.g, scene_white=float(w), highlights=float(h))
    code = np.full((1, 3), g.get('clip_code', cs.DEFAULT_GRADE['clip_code']))
    return _memo('cwyh', g, lambda: float(luma(cs.grade_stages(code, g)['code'])[0]))


def auto_white(g):
    g = dict(g, scene_white='auto')
    return _memo('aw', g, lambda: cs.auto_scene_white(g))


def solve_blacks(group, report, stage='first pass'):
    """Rule: within a lighting group the display blacks (1st percentile of Y') should agree. The target is the group's
    median p1 limited to P1_TARGET; a clip above target + P1_TOL gets more (neutral) veil removed, as far as FLARE_SAFE
    allows (FLARE_SAFE x the darkest 0.5 % min-channel level). A clip below target is never lifted (its blacks are
    real). A second limit is on the display: the darkest 0.5 % keep CRUSH_Y (uncrush)."""
    for c in group:
        b = uncrush(c)
        if b < c.g['black'][0] - 1e-5:
            c.ev['black']['measured']['reduced_to_keep_shadows'] = r(b, 5)
            c.g['black'] = [b] * 3
            c.b_safe = min(c.b_safe, b)
    p1 = {c.id: display_p1(c)[0] for c in group}
    target = float(np.clip(np.median(list(p1.values())), *P1_TARGET))
    for c in group:
        before = p1[c.id]
        b0 = c.g['black'][0]
        # physical limit first (FLARE_SAFE of the darkest 0.5 % min-channel level: nothing real below black), then the
        # display crush guard
        b_lim = min(FLARE_CAP, max(c.b_safe, b0))
        b_max = uncrush(c, dict(c.g, black=[b_lim] * 3)) if before > target + P1_TOL else b0
        if b_max > b0 + 1e-4:
            lo, hi = b0, b_max
            for _ in range(14):
                mid = 0.5 * (lo + hi)
                if display_p1(c, dict(c.g, black=[mid] * 3))[0] > target + 0.004:
                    lo = mid
                else:
                    hi = mid
            c.g['black'] = [hi] * 3
            c.ev['black']['rule'] += '; raised to bring display p1 to the group target'
        after = display_p1(c)[0]
        bb = c.g['black'][0]
        below = float(np.mean(cs.slog3_to_linear(c.code[c.dark]).min(-1) < bb)) * len(c.dark) / len(c.code)
        c.ev['black'].update(value=r(bb, 5))
        c.ev['black']['measured'].update(share_of_pixels_with_a_channel_below_veil=r(below, 5), physical_limit=r(c.b_safe, 5))
        c.ev['black']['measured'].update(display_p1_before=r(before), display_p1_after=r(after), group_p1_target=r(target))
        c.flags.pop('blacks', None)
        if after > target + 0.015:
            c.flag('blacks', 'display blacks %.1f %% above the lighting group (p1 %.1f %%): content without deep shadows, or veil that the '
                   'physical limit (darkest 0.5 %% min channel) and the crush guard would not remove' % ((after - target) * 100, after * 100))
        c.flags.pop('flare', None)
        if c.g['black'][0] > HEAVY_FLARE:
            c.flag('flare', 'heavy flare/veil removed (black %.3f scene-linear): check the shadows' % c.g['black'][0])
    report.append('  [%s] display black target p1 %.1f %% (clips, p1 before this pass: %s)' % (stage, target * 100, ', '.join('%s %.1f' % (k, v * 100) for k, v in p1.items())))


# =====================================================================================================================
# 7. saturation by memory colours


def memory_chroma(c, g=None):
    code = c.stages(g)['code']
    L, C, h = oklch(code)
    out = {}
    fol = (h > 105) & (h < 160) & (C > 0.025) & (L > 0.25)
    sky = (h > 215) & (h < 270) & (C > 0.025) & (L > 0.5)
    if fol.mean() > 0.03:
        out['foliage'] = (float(np.median(C[fol])), float(fol.mean()))
    if sky.mean() > 0.03:
        out['sky'] = (float(np.median(C[sky])), float(sky.mean()))
    if len(c.face) > 100:
        fl, fc, fh = oklch(c.stages(g, code=c.face)['code'])
        ok = (fl > 0.25) & (fl < 0.95)
        if ok.sum() > 50:
            out['skin'] = (float(np.median(fc[ok])), float(ok.mean()))
    return out


def solve_saturation(shoot, report):
    """Rule: after flare removal, memory colours (foliage, sky, skin) of one shoot should have similar chroma. Each
    clip's ratio to the shoot median per class (weighted by area) is corrected by SAT_GAIN, within SAT_LIMITS. A clip
    with no memory colour keeps saturation 1."""
    mc = {c.id: memory_chroma(c) for c in shoot}
    med = {}
    for k in ('foliage', 'sky', 'skin'):
        v = [m[k][0] for m in mc.values() if k in m]
        if len(v) >= 3:
            med[k] = float(np.median(v))
    for c in shoot:
        m = mc[c.id]
        logs, ws = [], []
        for k, (ch, area) in m.items():
            if k in med:
                logs.append(math.log(med[k] / ch))
                ws.append(min(area, 0.3) + 0.05)
        s = 1.0
        if logs:
            s = float(np.clip(math.exp(SAT_GAIN * float(np.average(logs, weights=ws))), *SAT_LIMITS))
        c.g['saturation'] = round(s, 3)
        c.note('saturation', r(s, 3), 'memory-colour chroma matched to the shoot median x%.1f within %s' % (SAT_GAIN, SAT_LIMITS),
               0.6 if logs else 0.3, chroma={k: r(v[0]) for k, v in m.items()}, area={k: r(v[1], 3) for k, v in m.items()},
               shoot_median={k: r(v) for k, v in med.items()})
    report.append('  saturation: %s' % ', '.join('%s x%.2f' % (c.id, c.g['saturation']) for c in shoot))


# =====================================================================================================================
# 8. skin


def skin_measure(c, g=None):
    if len(c.face) < 150:
        return None
    st = c.stages(g, code=c.face)
    code, scene = st['code'], st['scene']
    y = luma(code)
    ok = (y > 0.12) & (y < 0.92) & (c.face.max(-1) < 0.86)
    if ok.sum() < 80:
        return None
    hue, rad = cbcr_angle(code[ok])
    hues = []
    for f in np.unique(c.face_frame[ok]):
        s = ok & (c.face_frame == f)
        if s.sum() > 40:
            hues.append(cbcr_angle(code[s])[0])
    lum = np.maximum(scene[ok] @ cs.LUMA_WORK, 1e-6)
    return {'hue': hue, 'radius': rad, 'stops': float(np.median(np.log2(lum / 0.18))), 'frames': len(hues),
            'hue_sd': float(np.std(hues)) if len(hues) > 1 else 0.0, 'clipped': float((c.face.max(-1) >= 0.86).mean()),
            'y': float(np.median(y[ok]))}


def hue_diff(a, b):
    return (a - b + 180.0) % 360.0 - 180.0


def solve_skin(shoot, report):
    """Rule (SKIN.md thresholds): skin hue within SKIN_HUE_TOL of the scene's skin hue and within SKIN_LINE_TOL of the skin
    line, skin exposure within SKIN_STOP_TOL. Fix balance globally (a small neutral nudge, at most SKIN_GLOBAL_MAX) when
    the surround agrees, i.e. when the nudge points the same way as the clip's own neutral estimate; else a gentle skin
    secondary (at most SKIN_SEC_MAX deg). Exposure: SKIN_EXP_GAIN of the departure, at most SKIN_EXP_MAX (the light on a
    face may really differ: back-light)."""
    sk = {c.id: skin_measure(c) for c in shoot}
    for c in shoot:
        m = sk[c.id]
        # plausibility: skin chromaticity lies in a narrow hue band (melanin and haemoglobin absorption) around the
        # skin line for every complexion; a face box whose pixels read far outside it under the primary balance is an
        # occluder, a misdetection or a face in coloured light, never a reason to move the grade
        if m and abs(hue_diff(m['hue'], SKIN_LINE)) > SKIN_PLAUSIBLE:
            c.flag('skin', 'face boxes read %.0f deg on the vectorscope (%.0f deg off the skin line): not used for skin '
                   'decisions; look at the shot' % (m['hue'], abs(hue_diff(m['hue'], SKIN_LINE))))
            sk[c.id] = None
    good = {k: v for k, v in sk.items() if v and v['frames'] >= 2 and v['hue_sd'] < 8}
    if len(good) < 2:
        if good:
            report.append('  skin: only one clip with reliable faces, no scene reference')
        return
    hs = np.array([v['hue'] for v in good.values()])
    ref = float((np.degrees(np.arctan2(np.median(np.sin(np.radians(hs))), np.median(np.cos(np.radians(hs)))))) % 360)
    # pull the scene reference towards the skin line when the whole scene is off it (WB is shared, so this is rare)
    if abs(hue_diff(ref, SKIN_LINE)) > SKIN_LINE_TOL:
        ref = SKIN_LINE + math.copysign(SKIN_LINE_TOL, hue_diff(ref, SKIN_LINE))
    sref = float(np.median([v['stops'] for v in good.values()]))
    lines = []
    for c in shoot:
        m = sk[c.id]
        if not m:
            continue
        if m['clipped'] > 0.05:
            c.flag('skin_clip', 'clipped skin: %.0f %% of face pixels at sensor clip' % (m['clipped'] * 100))
        if c.id not in good:
            c.note('skin', None, 'faces too few or unstable for a correction', 0.2, **{k: r(v, 3) for k, v in m.items()})
            continue
        action = []
        dh = hue_diff(ref, m['hue'])
        if abs(dh) > SKIN_HUE_TOL:
            # Jacobian of skin hue w.r.t. the neutral (finite differences through the engine)
            n0 = np.array(c.g['neutral'])
            J = []
            for d in ((0.01, 0.0), (0.0, 0.01)):
                mm = skin_measure(c, dict(c.g, neutral=list(n0 + d)))
                J.append(hue_diff(mm['hue'], m['hue']) / 0.01 if mm else 0.0)
            J = np.array(J)
            step = J * (0.6 * dh) / max(J @ J, 1e-9)
            if np.linalg.norm(step) > SKIN_GLOBAL_MAX:
                step *= SKIN_GLOBAL_MAX / np.linalg.norm(step)
            own = np.array(c.wb_est) - n0 if hasattr(c, 'wb_est') else np.zeros(2)
            agree = float(step @ own) / max(np.linalg.norm(step) * np.linalg.norm(own), 1e-9)
            if agree > 0.3 or np.linalg.norm(step) < 0.012:
                c.g['neutral'] = [float(v) for v in n0 + step]
                action.append('global neutral nudge %+.3f %+.3f (surround agrees %.2f)' % (step[0], step[1], agree))
            else:
                # gentle secondary on the skin qualifier, sized by secant through the engine
                q = dict(cs.QUALIFIERS['skin'])
                sec = {'name': 'skin-tech', 'qualifier': q, 'hue_shift': 0.0, 'strength': 0.8}
                x0, h0 = 0.0, m['hue']
                x1 = float(np.clip(dh, -SKIN_SEC_MAX, SKIN_SEC_MAX))   # OkLCh hue and vectorscope angle turn the same way
                for _ in range(3):
                    mm = skin_measure(c, dict(c.g, secondaries=[dict(sec, hue_shift=x1)]))
                    if not mm:
                        break
                    h1 = mm['hue']
                    if abs(hue_diff(h1, h0)) < 1e-3:
                        break
                    x2 = x1 + (hue_diff(ref, h1)) * (x1 - x0) / hue_diff(h1, h0) * 0.6
                    x0, h0, x1 = x1, h1, float(np.clip(x2, -SKIN_SEC_MAX, SKIN_SEC_MAX))
                if abs(x1) > 0.5:
                    c.g['secondaries'] = [dict(sec, hue_shift=round(x1, 2))]
                    action.append('skin secondary hue %+.1f deg (surround disagrees %.2f)' % (x1, agree))
        ds = sref - m['stops']
        if abs(ds) > SKIN_STOP_TOL:
            de = float(np.clip(SKIN_EXP_GAIN * ds, -SKIN_EXP_MAX, SKIN_EXP_MAX))
            c.g['exposure'] += de
            c.ev['exposure']['value'] = r(c.g['exposure'], 3)
            c.ev['exposure']['rule'] += '; skin exposure trim %+.2f (for a %.2f st departure from the scene skin)' % (de, ds)
            action.append('exposure %+.2f' % de)
        after = skin_measure(c)
        c.note('skin', {'hue_before': r(m['hue'], 1), 'hue_after': r(after['hue'], 1) if after else None},
               '; '.join(action) or 'within tolerance', 0.7, scene_hue=r(ref, 1), scene_stops=r(sref, 2), stops=r(m['stops'], 2),
               frames=m['frames'], hue_sd=r(m['hue_sd'], 1), luma=r(m['y'], 3))
        lines.append('%s %.0f->%.0f deg %+.2f st%s' % (c.id, m['hue'], after['hue'] if after else float('nan'), m['stops'],
                                                       (' [' + ', '.join(action) + ']') if action else ''))
    report.append('  skin reference %.1f deg, %+.2f st: %s' % (ref, sref, '; '.join(lines)))


# =====================================================================================================================
# 9. segment grades


def solve_segments(clips, edls, out, report):
    """Rule: a segment whose own frames prefer an exposure more than 0.3 st away from its clip's (framing changed:
    more lamp or wall in frame) gets half the difference; one whose display blacks sit more than P1_TOL above the
    clip's gets more veil removed. Such segments get a grade id '<clip>@<n>' (n = 1-based position in the EDL)."""
    extra = {}
    for path in edls:
        edl = json.load(open(path))
        name = os.path.basename(os.path.dirname(path)) or os.path.splitext(os.path.basename(path))[0]
        for n, seg in enumerate(edl.get('segments', []), 1):
            c = clips.get(seg['clip'])
            if not c:
                continue
            fr = [f for f in c.frames if seg['in_s'] - 0.5 <= f <= seg['out_s'] + 0.5]
            if len(fr) < 1 or len(fr) == len(c.frames):
                continue
            sel = np.isin(c.frame_of, fr)
            e_seg, _, _ = own_exposure(c, sel)
            e_all = c.own
            g = dict(c.g)
            why = []
            if abs(e_seg - e_all) > 0.3:
                de = float(np.clip(0.5 * (e_seg - e_all), -0.5, 0.5))
                g['exposure'] = c.g['exposure'] + de
                why.append('exposure %+.2f (segment prefers %+.2f vs clip %+.2f)' % (de, e_seg, e_all))
            p_all = display_p1(c)[0]
            p_seg = display_p1(c, g, sel)[0]
            if p_seg > p_all + P1_TOL:
                # the physical limit from the segment's own frames (median over frames of the darkest 0.5 % min channel,
                # as measure does for the clip): a flared segment has a higher floor of its own
                mins = cs.slog3_to_linear(c.code[sel]).min(-1)
                fsel = c.frame_of[sel]
                seg_p05 = float(np.median([np.percentile(mins[fsel == f], 0.5) for f in np.unique(fsel)]))
                b_seg = FLARE_SAFE * max(seg_p05, 0.0)
                lo, hi = g['black'][0], uncrush(c, dict(g, black=[min(FLARE_CAP, max(b_seg, g['black'][0]))] * 3), sel)
                for _ in range(12):
                    mid = 0.5 * (lo + hi)
                    if display_p1(c, dict(g, black=[mid] * 3), sel)[0] > p_all + 0.004:
                        lo = mid
                    else:
                        hi = mid
                if hi > g['black'][0] + 1e-4:
                    g['black'] = [hi] * 3
                    why.append('black %.4f (segment p1 %.1f %% vs clip %.1f %%; physical limit from the segment\'s darkest 0.5 %% min '
                               'channel %.4f)' % (hi, p_seg * 100, p_all * 100, b_seg))
            if why:
                gid = '%s@%d' % (c.id, n)
                if gid in extra and final_grade(extra[gid][1]) != final_grade(g):
                    gid = '%s@%s.%d' % (c.id, name, n)      # same clip at the same position in another EDL: keep both
                if gid in extra:
                    raise SystemExit('grade.py: segment grade id collision %s (EDL %s)' % (gid, name))
                extra[gid] = (c, g, why, name, n)
                seg['grade'] = gid
        od = os.path.join(out, 'edl', name)
        os.makedirs(od, exist_ok=True)
        json.dump(edl, open(os.path.join(od, 'edl.json'), 'w'), indent=1)
    for gid, (c, g, why, name, n) in extra.items():
        report.append('segment grade %s (%s #%d): %s' % (gid, name, n, '; '.join(why)))
    return extra


# =====================================================================================================================
# solve driver


def final_grade(g):
    out = {k: g[k] for k in GRADE_KEYS_OUT if k in g}
    out['black'] = [round(float(v), 5) for v in g['black']]
    out['exposure'] = round(float(g['exposure']), 3)
    out['neutral'] = [round(float(v), 4) for v in g['neutral']]
    return out


def solve(stats, sessions, edls=None, out=None):
    """Stable API (ingest/colour.py): stats {clip: measure_clip result}, sessions [[clip ids of a shoot]].
    Returns (grades, report); solve.last holds evidence, flags and timings of the last call."""
    t0 = time.time()
    _MEMO.clear()
    clips = {k: Clip(v) for k, v in stats.items()}
    t_load = time.time() - t0
    report = []
    camera_clip_codes(list(clips.values()), report)
    virtual = {}
    shoots = []
    for si, members in enumerate(sessions):
        shoot = [clips[m] for m in members if m in clips]
        if not shoot:
            continue
        shoots.append(shoot)
        report.append('shoot %d (%s..%s), %d clips' % (si + 1, members[0], members[-1], len(shoot)))
        for c in list(shoot):
            c.shoot = si + 1
            solve_black(c)
            sp = split_light(c)
            if sp:
                # the second light of the take is solved like a take of its own and handed to the export as a cross-fade
                fa, fb, ta, tb, ma, mb = sp
                v = Clip(dict(c.st, clip=c.id + '~2', start=(datetime.datetime.fromisoformat(c.st['start'].replace('Z', '+00:00'))
                                                             + datetime.timedelta(seconds=tb)).isoformat()))
                v.restrict(fb)
                c.restrict(fa)
                v.shoot, v.base, v.fade = si + 1, c, (ta, tb)
                solve_black(v)
                shoot.insert(shoot.index(c) + 1, v)
                virtual[v.id] = v
                report.append(' %s moves between two lights: chroma %s -> %s, cross-fade %.1f-%.1f s' % (c.id, ma, mb, ta, tb))
            solve_own(c)
        for v in shoot:
            if v.id in virtual:
                solve_own(v)
        envs = light_environments(shoot)
        for ei, env in enumerate(envs):
            for c in env:
                c.env = '%d.%d' % (si + 1, ei + 1)
            report.append(' light environment %d.%d: %s (bright surfaces log2 R/G, B/G %s)' % (
                si + 1, ei + 1, ' '.join(c.id for c in env), ' '.join(str(c.light) for c in env[:3])))
        groups = lighting_groups(shoot)
        for gi, grp in enumerate(groups):
            report.append(' lighting group %d: %s (key luminance %s cd/m2)' % (
                gi + 1, ' '.join(c.id for c in grp), ' '.join('%.2g' % c.l_key for c in grp)))
            for c in grp:
                c.group = '%d.%d' % (si + 1, gi + 1)
            solve_exposure(grp, report)
        for env in envs:
            solve_night(env, report)
        solve_wb(shoot, report)
        for grp in groups:
            solve_white(grp, report)
            day = [c for c in grp if not getattr(c, 'low_key', False)]
            if day:
                solve_blacks(day, report)
            for c in grp:
                if getattr(c, 'low_key', False):
                    solve_night_black(c)
        solve_saturation(shoot, report)
        solve_skin(shoot, report)
        for grp in groups:
            day = [c for c in grp if not getattr(c, 'low_key', False)]
            if day:
                solve_blacks(day, report, 'FINAL, after the skin step')   # exposure / balance may have moved
            for c in grp:
                if getattr(c, 'low_key', False):
                    solve_night_black(c)
            solve_white(grp, report, 'FINAL, after the skin step')
    extra = solve_segments(clips, edls, out, report) if edls else {}
    grades, evidence, flags, topics = {}, {}, {}, {}
    offers = {}
    for cid, c in sorted(clips.items()):
        if c.st.get('exposure_hold'):
            c.g['exposure_hold'] = c.st['exposure_hold']
        if c.offers:
            offers[cid] = c.offers
    for vid, v in virtual.items():
        c = v.base
        after = {k: final_grade(v.g)[k] for k in ('exposure', 'neutral', 'black', 'flare', 'scene_white', 'saturation') if k in final_grade(v.g)}
        c.g['light_change'] = {'v': 1, 'on': True, 'fade': [r(v.fade[0], 3), r(v.fade[1], 3)], 'after': after}
        c.ev['light_change'] = {'value': c.g['light_change'], 'rule': 'the take moves into another light: its second part solved as a '
                                'take of its own (environment %s), cross-faded' % getattr(v, 'env', '?'), 'evidence': v.ev}
        if v.offers:
            offers.setdefault(c.id, {})['after the light change'] = v.offers
    for cid, c in sorted(clips.items()):
        grades[cid] = final_grade(c.g)
        evidence[cid] = dict(c.ev, shoot=c.shoot, lighting_group=c.group, environment=getattr(c, 'env', None),
                             low_key=getattr(c, 'low_key', None), camera={k: c.st.get(k) for k in (
            'iso', 'shutter', 'f_number', 'ev100', 'awb', 'lens_data', 'gain_db', 'wb_kelvin')})
        flags[cid] = [c.flags[k] for k in sorted(c.flags)]
        topics[cid] = sorted(c.flags)
    for gid, (c, g, why, name, n) in extra.items():
        grades[gid] = final_grade(g)
        evidence[gid] = {'base': c.id, 'segment': {'edl': name, 'index': n}, 'rule': why}
        flags[gid] = [c.flags[k] for k in sorted(c.flags)]
        topics[gid] = sorted(c.flags)
    dt = time.time() - t0
    solve.last = {'evidence': evidence, 'flags': flags, 'flag_topics': topics, 'offers': offers,
                  'timing_s': {'load_samples': r(t_load, 2), 'solve_total': r(dt, 2)}}
    return grades, report


def cmd_solve(a):
    d = json.load(open(os.path.join(a.out, 'stats.json')))
    gp = os.path.join(a.out, 'grades.json')
    edls = [os.path.abspath(e) for e in a.edl or []]
    if not edls and os.path.exists(gp):
        # a re-solve without --edl must not silently drop the segment grades that EDL segments point at: reuse the EDLs of
        # the previous solve (stored in grades.json) when they still exist; otherwise say loudly what is lost
        try:
            prev = json.load(open(gp))
        except (OSError, ValueError):
            prev = {}
        stored = [e for e in prev.get('edls', []) if os.path.exists(e)]
        segs = sorted(k for k in prev.get('grades', {}) if '@' in k)
        if stored:
            edls = stored
            print('grade.py: no --edl given: reusing the %d EDL(s) of the previous solve (stored in grades.json)' % len(stored), file=sys.stderr)
        elif segs:
            print('grade.py: WARNING: no --edl given and the previous grades.json holds %d segment grades (%s) whose EDLs are not '
                  'recorded or no longer exist: they will be dropped; pass --edl again to keep them'
                  % (len(segs), ', '.join(segs[:6]) + (' ...' if len(segs) > 6 else '')), file=sys.stderr)
    grades, report = solve(d['stats'], d['sessions'], edls or None, a.out)
    last = solve.last
    flags, dt, t_load = last['flags'], last['timing_s']['solve_total'], last['timing_s']['load_samples']
    json.dump({'version': 2, 'solver': SOLVER, 'grades': grades, 'evidence': last['evidence'], 'flags': flags,
               'flag_topics': last['flag_topics'], 'edls': edls,
               'sessions': d['sessions'], 'report': report, 'timing_s': last['timing_s']},
              open(os.path.join(a.out, 'grades.json'), 'w'), indent=1)
    print('\n'.join(report))
    for cid in sorted(grades):
        g = grades[cid]
        print('%-9s exp %+.2f black %.4f wb %+.3f %+.3f sat %.2f W %.2f %s' % (cid, g['exposure'], g['black'][0], g['neutral'][0], g['neutral'][1],
                                                                          g['saturation'], g['scene_white'], ' | '.join(flags[cid])))
    print('solved %d grades in %.1f s (loading samples %.1f s)' % (len(grades), dt, t_load))


# =====================================================================================================================
# bake / sheets


def bake_one(job):
    gid, g, out, size = job
    cs.write_cube(os.path.join(out, 'luts', '%s.cube' % gid), cs.bake_lut(g, size), size, title='%s %s' % (gid, SOLVER),
                  comments=cs.describe_grade(g))
    return gid


def cmd_bake(a):
    t0 = time.time()
    d = json.load(open(os.path.join(a.out, 'grades.json')))
    os.makedirs(os.path.join(a.out, 'luts'), exist_ok=True)
    with ProcessPoolExecutor(max_workers=a.jobs) as ex:
        n = len(list(ex.map(bake_one, [(k, v, a.out, a.size) for k, v in sorted(d['grades'].items())])))
    print('baked %d LUTs (%d^3) in %.1f s' % (n, a.size, time.time() - t0))


CANVAS_ASPECT = 16.0 / 9.0


def display_geometry(arr, sq, width):
    """Final-frame geometry as render.py: an anamorphic clip de-squeezed and cropped to the 2.39:1 canvas (letterboxed
    in a 16:9 cell), a spherical clip at 16:9."""
    from PIL import Image
    im = Image.fromarray(arr)
    w, h = im.size
    aspect = ANAMORPHIC_CANVAS if sq > 1.01 else CANVAS_ASPECT
    if w * sq / h > aspect + 1e-3:
        cw = int(round(h * aspect / sq / 2)) * 2
        im = im.crop(((w - cw) // 2, 0, (w - cw) // 2 + cw, h))
    th = int(round(width / CANVAS_ASPECT))
    im = im.resize((width, int(round(width / aspect))), Image.LANCZOS)
    cell = Image.new('RGB', (width, th), (0, 0, 0))
    cell.paste(im, (0, (th - im.size[1]) // 2))
    return cell


def cmd_sheets(a):
    from PIL import Image, ImageDraw
    t0 = time.time()
    clips = {rec['clip']: rec for rec in json.load(open(os.path.join(a.cache, 'clips.json')))}
    d = json.load(open(os.path.join(a.out, 'grades.json')))
    v1 = json.load(open(a.v1))['grades'] if a.v1 and os.path.exists(a.v1) else {}
    sq = json.load(open(a.squeeze)) if a.squeeze and os.path.exists(a.squeeze) else {}
    os.makedirs(os.path.join(a.out, 'sheets'), exist_ok=True)
    tw = 320
    th = int(round(tw / CANVAS_ASPECT))
    for si, members in enumerate(d['sessions']):
        rows = []
        for cid in members:
            if cid not in d['grades']:
                continue
            n = clips[cid]['n_cached_frames']
            src = os.path.join(clips[cid]['frames_log_dir'], '%05d.jpg' % max(1, (n + 1) // 2))
            raw = np.asarray(Image.open(src).convert('RGB').resize((W * 2 // 2, H), Image.BILINEAR), dtype=np.float64) / 255.0
            cells = []
            for g in ([v1[cid]] if cid in v1 else []) + [d['grades'][cid]]:
                out = (np.clip(cs.grade_transform(raw, g), 0, 1) * 255 + 0.5).astype(np.uint8)
                cells.append(display_geometry(out, float(sq.get(cid, 1.0)), tw))
            rows.append((cid, cells))
        ncol = 2 if v1 else 1
        per_row = 2 if v1 else 4
        cell_w = ncol * (tw + 4) + 8
        nrows = (len(rows) + per_row - 1) // per_row
        sheet = Image.new('RGB', (per_row * cell_w, nrows * (th + 18)), (28, 28, 28))
        dr = ImageDraw.Draw(sheet)
        for i, (cid, cells) in enumerate(rows):
            x0, y0 = (i % per_row) * cell_w, (i // per_row) * (th + 18)
            g = d['grades'][cid]
            fl = d.get('flag_topics', {}).get(cid) or d['flags'].get(cid, [])
            dr.text((x0 + 4, y0 + 2), '%s%s  e %+.2f blk %.3f sat %.2f%s' % (cid, ' [v1|v2]' if v1 else '', g['exposure'], g['black'][0],
                                                                             g['saturation'], ('  ! ' + ','.join(fl)) if fl else ''),
                    fill=(255, 190, 90) if fl else (230, 230, 230))
            for k, im in enumerate(cells):
                sheet.paste(im, (x0 + k * (tw + 4), y0 + 16))
        p = os.path.join(a.out, 'sheets', 'shoot%d%s.jpg' % (si + 1, '_v1_v2' if v1 else ''))
        sheet.save(p, quality=90)
        print('wrote', p)
    print('sheets in %.1f s' % (time.time() - t0))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=['measure', 'solve', 'bake', 'sheets', 'all'])
    ap.add_argument('cache')
    ap.add_argument('out')
    ap.add_argument('--faces', default=None, help='JSON-lines face detections (clip, file, faces[box, conf]) for the cached frames')
    ap.add_argument('--edl', action='append', help='edit decision list(s) for segment grades (repeatable)')
    ap.add_argument('--size', type=int, default=65, help='LUT size (65 for finals, 33 for previews)')
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--v1', default=None, help='v1 grades.json to show side by side in the sheets')
    ap.add_argument('--squeeze', default=None, help='JSON {clip: squeeze} for sheet geometry')
    a = ap.parse_args()

    def need(path, hint):
        if not os.path.exists(path):
            print('grade.py: %s not found: %s' % (path, hint), file=sys.stderr)
            raise SystemExit(2)
    if a.command in ('measure', 'all'):
        need(os.path.join(a.cache, 'clips.json'), 'CACHE must be the analysis cache folder (with clips.json)')
        if a.faces:
            need(a.faces, 'pass the Vision face JSON-lines file, or omit --faces')
    if a.command in ('solve',):
        need(os.path.join(a.cache, 'clips.json'), 'CACHE must be the analysis cache folder (with clips.json)')
        need(os.path.join(a.out, 'stats.json'), 'run "grade.py measure CACHE OUT" first')
    if a.command in ('bake',):
        need(os.path.join(a.out, 'grades.json'), 'run "grade.py solve CACHE OUT" first')
    if a.command in ('sheets',):
        need(os.path.join(a.out, 'grades.json'), 'run "grade.py solve CACHE OUT" first')
        need(os.path.join(a.cache, 'clips.json'), 'CACHE must be the analysis cache folder (with clips.json)')
    for e in a.edl or []:
        need(e, 'each --edl must be an edl.json')
    steps = ['measure', 'solve', 'bake', 'sheets'] if a.command == 'all' else [a.command]
    for s in steps:
        {'measure': cmd_measure, 'solve': cmd_solve, 'bake': cmd_bake, 'sheets': cmd_sheets}[s](a)


if __name__ == '__main__':
    main()
