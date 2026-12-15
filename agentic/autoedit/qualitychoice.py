#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[qualitychoice] "How good should the files be?" answered with pictures and sizes, not a number (README 34).

The same few seconds of a few takes are exported through the real exporter at several picture-quality levels (at the
size and rate of the deliverable, slow motion included), and the same place of the same moment is cut out of each at
ACTUAL PIXELS (one file pixel = one picture pixel; never scaled). One sheet: a row per take, a column per level, every
cell labelled with its level, and over each column the measured size of the WHOLE set at that level (the samples' own
bits per second x the set's length, plus the sound), with the spread between the samples as a range. The artist
picks a column; nothing is exported for keeping here.

The region is the one deliver.pick_region chooses (most fine detail, no skin-coloured pixels: measured colour only).

API:
    choose(samples, outdir, set_seconds, qualities=(82, 70, 60, 50), seconds=4.0, size=None, out_fps=None,
           sound_bps=0, work=None) -> {'sheet', 'levels': [{'quality', 'words', 'mbps', 'set_bytes', 'set_low',
           'set_high', 'set_words'}], 'cells', 'line', 'took_s'}
        samples: [{'source', 'grade', 'look'?, 'ss'?, 'label'?}]   (ss: where the few seconds start; default middle)
usage:
    qualitychoice.py REQ.json OUTDIR     REQ {samples, set_seconds, qualities?, seconds?, size?, out_fps?, sound_bps?}
    qualitychoice.py job JOB.json OUTDIR [--slow]     the app's export job: its longest takes, the whole set's length
"""
import json
import math
import os
import shutil
import sys
import tempfile
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fastexport as FX  # noqa: E402

LEVEL_WORDS = {90: 'finest', 82: 'very fine', 70: 'fine', 60: 'good', 50: 'lighter', 40: 'light', 30: 'lightest'}


def level_words(q):
    k = min(LEVEL_WORDS, key=lambda v: abs(v - q))
    return LEVEL_WORDS[k]


def gb_words(b):
    if b < 1e9:
        return '%d MB' % round(b / 1e6)
    return '%.1f GB' % (b / 1e9)


def _crop_at(path, frame_index, w, h, reg, scale_xy):
    import deliver as D
    img = D._decode(path, None, frame_index=frame_index, w=w, h=h)
    sx, sy = scale_xy
    x, y = int(reg['x'] * sx), int(reg['y'] * sy)
    cw, ch = min(max(2, int(reg['w'] * sx)), w), min(max(2, int(reg['h'] * sy)), h)   # the same place, at THIS file's own pixels (never resized)
    x, y = max(0, min(x, w - cw)), max(0, min(y, h - ch))
    return np.ascontiguousarray(img[y:y + ch, x:x + cw])


def choose(samples, outdir, set_seconds, qualities=(82, 70, 60, 50), seconds=4.0, size=None, out_fps=None, sound_bps=0, work=None,
           crop=(480, 270)):
    import deliver as D
    t0 = time.time()
    os.makedirs(outdir, exist_ok=True)
    qualities = sorted({int(q) for q in qualities}, reverse=True)
    rows = []
    rates = {q: [] for q in qualities}
    for si, sm in enumerate(samples):
        info = FX.probe(sm['source'])
        clip_s = info['frames'] / float(info['fps'])
        dur = min(float(seconds), clip_s)
        ss = sm.get('ss')
        ss = max(0.0, (clip_s - dur) / 2.0) if ss is None else max(0.0, min(float(ss), clip_s - dur))
        canvas = (info['width'], info['height'])
        reg = D.pick_region(sm['source'], ss, ss + dur, canvas, crop=crop, candidates=4)
        cells = []
        for q in qualities:
            o = {'ss': ss, 't': dur, 'quality': q, 'audio': 'none', 'cache': False, 'record': False, 'size_book': False, 'verify': False}
            if size:
                o['size'] = tuple(size)
            if out_fps:
                o['out_fps'] = out_fps
            if work:
                o['work'] = work
            p = FX.plan_clip(sm['source'], sm['grade'], look=sm.get('look'), options=o)
            tmpd = tempfile.mkdtemp(prefix='qc-', dir=work or FX.default_work()) if (work or FX.default_work()) else tempfile.mkdtemp()
            try:
                piece = os.path.join(tmpd, 'piece.mov')
                FX.run(p, piece)
                b = os.path.getsize(piece)
                play_s = p.frames / float(p.out_fps or p.fps)
                rate = b * 8 / play_s
                rates[q].append(rate)
                f0 = math.ceil(p.ss * p.fps - 1e-6)
                k = max(0, min(p.frames - 1, int(round(reg['time_s'] * float(p.fps))) - f0))
                ow, oh = p.out_size
                img = _crop_at(piece, k, ow, oh, reg, (ow / float(canvas[0]), oh / float(canvas[1])))
            finally:
                shutil.rmtree(tmpd, ignore_errors=True)
            name = 'take%d-q%d.png' % (si + 1, q)
            D._png(img, os.path.join(outdir, name))
            cells.append({'quality': q, 'png': os.path.join(outdir, name), 'mbps': round(rate / 1e6, 2), 'bytes': b, 'px': [int(img.shape[1]), int(img.shape[0])]})
        rows.append({'label': sm.get('label') or 'take %d' % (si + 1), 'region': reg, 'cells': cells})
    levels = []
    for q in qualities:
        r = np.array(rates[q])
        snd = float(sound_bps) * set_seconds / 8
        mid, lo, hi = (float(np.mean(r)) * set_seconds / 8 + snd, float(r.min()) * set_seconds / 8 + snd, float(r.max()) * set_seconds / 8 + snd)
        levels.append({'quality': q, 'words': level_words(q), 'mbps': round(float(np.mean(r)) / 1e6, 2), 'set_bytes': int(mid),
                       'set_low': int(lo), 'set_high': int(hi),
                       'set_words': gb_words(mid) if hi - lo < 0.2 * mid else '%s to %s' % (gb_words(lo), gb_words(hi))})
    sheet = os.path.join(outdir, 'quality-choice.png')
    _sheet(rows, levels, sheet)
    small, big = levels[-1], levels[0]
    line = ('The same moments at %d levels of picture quality, side by side at 100 %%, nothing enlarged. The whole set would be about '
            '%s at "%s" and %s at "%s". Pick the column where you stop seeing a difference.' % (
                len(levels), big['set_words'], big['words'], small['set_words'], small['words']))
    res = {'sheet': sheet, 'levels': levels, 'rows': rows, 'line': line, 'took_s': round(time.time() - t0, 2),
           'measured': '%d takes x %d levels, %.1f s each, through the exporter' % (len(samples), len(qualities), float(seconds))}
    with open(os.path.join(outdir, 'quality-choice.json'), 'w') as f:
        json.dump(res, f, indent=1)
    return res


def _sheet(rows, levels, path):
    from PIL import Image, ImageDraw, ImageFont

    def font(sz):
        for p in ('/System/Library/Fonts/Helvetica.ttc', '/System/Library/Fonts/SFNS.ttf'):
            try:
                return ImageFont.truetype(p, sz)
            except OSError:
                pass
        return ImageFont.load_default()
    cw = max(c['px'][0] for r in rows for c in r['cells'])
    ch = max(c['px'][1] for r in rows for c in r['cells'])
    pad, head, lab = 12, 64, 26
    W = pad + len(levels) * (cw + pad)
    H = head + len(rows) * (ch + lab + pad) + pad
    im = Image.new('RGB', (W, H), (24, 24, 24))
    d = ImageDraw.Draw(im)
    f1, f2 = font(20), font(16)
    for j, lv in enumerate(levels):
        x = pad + j * (cw + pad)
        d.text((x, 10), lv['words'], font=f1, fill=(240, 240, 240))
        d.text((x, 36), 'whole set: %s' % lv['set_words'], font=f2, fill=(200, 200, 200))
    for i, r in enumerate(rows):
        y = head + i * (ch + lab + pad)
        for j, c in enumerate(r['cells']):
            x = pad + j * (cw + pad)
            with Image.open(c['png']) as cim:
                im.paste(cim, (x, y + lab))
            d.text((x, y + 4), '%s · %s' % (r['label'], level_words(c['quality'])), font=f2, fill=(220, 220, 220))
    im.save(path)


def samples_of_job(job, slow=False, most=3):
    """the samples and the set's length for an export job as the app writes it (export.py's JOB.json): the longest few
    takes, their grades and the film's look; slowed takes counted at their slowed length"""
    import colorsci as cs
    import slowmo
    clips = {c['clip']: c for c in json.load(open(os.path.join(job['cache'], 'clips.json')))}
    grades = cs.load_grades(job['grades'])
    film = job.get('fps') or '24000/1001'
    items = [it for it in job.get('items') or [] if it.get('clip') in clips]
    set_s, rows = 0.0, []
    for it in items:
        c = clips[it['clip']]
        a = float(it.get('in_s') or 0.0)
        b = float(it['out_s']) if it.get('out_s') is not None else float(c['duration_s'])
        k = slowmo.factor(FX.probe(c['source_path'])['fps'], film) if slow else None
        set_s += (b - a) * (float(k) if k else 1.0)
        rows.append((b - a, it, c))
    rows.sort(key=lambda r: -r[0])
    out = []
    for n, (dur, it, c) in enumerate(rows[:most]):
        g = grades.get(it.get('grade') or it['clip'])
        if g is None:
            continue
        out.append({'source': c['source_path'], 'grade': g, 'look': job.get('look'), 'ss': float(it.get('in_s') or 0) + max(0.0, dur / 2 - 2.0),
                    'label': it.get('name') or 'take %d' % (n + 1)})
    return out, set_s


def main(argv):
    if argv[1] == 'job':
        job = json.load(open(argv[2]))
        slow = '--slow' in argv
        samples, set_s = samples_of_job(job, slow)
        d = job.get('deliver') or {}
        size = None
        if d.get('height'):
            info = FX.probe(samples[0]['source'])
            h = int(d['height'])
            size = (int(round(info['width'] * h / float(info['height']) / 2)) * 2, h)
        snd = (int(d['aac']) * 1000) if d.get('aac') else (0 if job.get('no_sound') else 1536000)
        r = choose(samples, argv[3], set_s, size=size, out_fps=(job.get('fps') or '24000/1001') if slow else None, sound_bps=snd,
                   work=os.environ.get('KDL_EXPORT_WORK'))
        print(json.dumps({'quality_choice': {k: v for k, v in r.items() if k != 'rows'}}))
        return 0

    with open(argv[1]) as f:
        req = json.load(f)
    r = choose(req['samples'], argv[2], float(req['set_seconds']), req.get('qualities', (82, 70, 60, 50)), req.get('seconds', 4.0),
               req.get('size'), req.get('out_fps'), req.get('sound_bps', 0), req.get('work'))
    print(json.dumps({'quality_choice': {k: v for k, v in r.items() if k != 'rows'}}))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
