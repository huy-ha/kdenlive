#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Synthetic footage with KNOWN faults for the footage checks (README 18). No real footage, no people.

    checkmedia.py OUT_DIR        writes OUT_DIR/{garden,walk,sound}/*.mov and OUT_DIR/truth.json

garden/ four shots of one scene (a grey wall, coloured blocks, a slow drift): g1 and g2 as shot, g3 with an injected
        white-balance offset (+5 temp steps, warmer, in the grade engine's own unit) and +0.35 stop of exposure, g4 out
        of focus
walk/   the same textured scene hand-held at four strengths: steady (0.15 px), light (about 1.5 px), heavy (about 12 px)
        jitter, and a smooth pan (30 px/s) without jitter
sound/  four shots: two at the scene's level, one 10 dB louder, one with hard-clipped sound
"""
import json
import os
import subprocess
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'autoedit'))
import checks  # noqa: E402

FF = checks.FFMPEG
W, H, FPS, SECONDS = 640, 360, 25, 4
SR = 48000


def scene(rng, big=1.4):
    """A wide still: a grey wall with coloured blocks and fine texture (display code values 0..1)."""
    bw, bh = int(W * big), int(H * big)
    img = np.full((bh, bw, 3), 0.46)
    yy, xx = np.mgrid[0:bh, 0:bw]
    img += 0.05 * np.sin(xx / 23.0)[..., None] * np.cos(yy / 31.0)[..., None]
    for _ in range(18):
        x, y = rng.integers(0, bw - 80), rng.integers(0, bh - 60)
        w, h = rng.integers(20, 90), rng.integers(20, 70)
        img[y:y + h, x:x + w] = rng.random(3) * 0.7 + 0.15
    img += rng.normal(0, 0.03, img.shape)
    return np.clip(img, 0, 1)


def audio(kind, level_db, seconds=SECONDS, seed=1):
    rng = np.random.default_rng(seed)
    n = seconds * SR
    if kind == 'clipped':
        t = np.arange(n) / SR
        x = 1.6 * np.sin(2 * np.pi * 220 * t)
        return np.clip(x, -1, 1).astype(np.float32)
    x = rng.normal(0, 1, n)
    x = np.convolve(x, np.ones(8) / 8, mode='same')       # a soft, room-like noise
    x *= 10 ** (level_db / 20) / (np.sqrt(np.mean(x ** 2)) + 1e-9)
    return np.clip(x, -1, 1).astype(np.float32)


def write(path, frames_fn, snd):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    wav = path + '.f32'
    snd.tofile(wav)
    p = subprocess.Popen([FF, '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '%dx%d' % (W, H), '-r', str(FPS), '-i', '-',
                          '-f', 'f32le', '-ar', str(SR), '-ac', '1', '-i', wav, '-c:v', 'libx264', '-crf', '14', '-pix_fmt', 'yuv420p',
                          '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-c:a', 'aac', '-b:a', '192k', '-shortest', path],
                         stdin=subprocess.PIPE)
    for i in range(FPS * SECONDS):
        p.stdin.write((np.clip(frames_fn(i), 0, 1) * 255 + 0.5).astype(np.uint8).tobytes())
    p.stdin.close()
    p.wait()
    os.remove(wav)


def soft(img, r=4):
    """Out of focus: a box blur of radius r applied twice (close to a gaussian)."""
    for _ in range(2):
        for ax in (0, 1):
            c = np.cumsum(np.pad(img, [(r + 1, r) if a == ax else (0, 0) for a in range(3)], mode='edge'), axis=ax)
            img = (np.take(c, range(2 * r + 1, c.shape[ax]), axis=ax) - np.take(c, range(0, c.shape[ax] - 2 * r - 1), axis=ax)) / (2 * r + 1)
    return img


def crop_at(big, x, y):
    """Sub-pixel crop by bilinear interpolation."""
    x0, y0 = int(np.floor(x)), int(np.floor(y))
    fx, fy = x - x0, y - y0
    a = big[y0:y0 + H + 1, x0:x0 + W + 1]
    top = a[:H, :W] * (1 - fx) + a[:H, 1:W + 1] * fx
    bot = a[1:H + 1, :W] * (1 - fx) + a[1:H + 1, 1:W + 1] * fx
    return top * (1 - fy) + bot * fy


def main():
    out = sys.argv[1]
    rng = np.random.default_rng(7)
    big = scene(rng)
    truth = {}
    # garden: a slow drift, g3 warmer and brighter by known amounts
    m3 = checks.display_white_matrix(5.0, 0.0, 0.35)
    for name, m, seed in (('g1', None, 1), ('g2', None, 2), ('g3', m3, 3)):
        p = os.path.join(out, 'garden', name + '.mov')
        if not os.path.exists(p):
            write(p, lambda i, m=m: (crop_at(big, 40 + i * 0.4, 40) if m is None else checks.apply_matrix_display(crop_at(big, 40 + i * 0.4, 40), m)),
                  audio('noise', -26, seed=seed))
    p = os.path.join(out, 'garden', 'g4.mov')
    if not os.path.exists(p):
        write(p, lambda i: soft(crop_at(big, 40 + i * 0.4, 40)), audio('noise', -26, seed=4))
    truth['garden'] = {'offset': 'g3', 'temp': 5.0, 'tint': 0.0, 'exposure': 0.35, 'soft': 'g4'}
    # walk: jitter of known strengths, and a pan
    def shaky(a1, a2, pan=0.0):
        def f(i):
            t = i / FPS
            x = 60 + pan * t + a1 * np.sin(2 * np.pi * 7.3 * t) + a2 * np.sin(2 * np.pi * 11.1 * t + 0.7)
            y = 50 + a1 * 0.8 * np.sin(2 * np.pi * 5.7 * t + 1.0) + a2 * 0.5 * np.sin(2 * np.pi * 9.1 * t)
            return crop_at(big, x, y)
        return f
    for name, args in (('steady', (0.15, 0.1)), ('light', (1.5, 1.0)), ('heavy', (12.0, 8.0)), ('pan', (0.0, 0.0, 30.0))):
        p = os.path.join(out, 'walk', name + '.mov')
        if not os.path.exists(p):
            write(p, shaky(*args), audio('noise', -26, seed=11))
    truth['walk'] = {'steady': 'none', 'light': 'offer', 'heavy': 'too shaky', 'pan': 'none'}
    # sound: one 10 dB louder, one clipped
    for name, kind, lvl, seed in (('s1', 'noise', -26, 21), ('s2', 'noise', -26, 22), ('loud', 'noise', -16, 23), ('clipped', 'clipped', 0, 24)):
        p = os.path.join(out, 'sound', name + '.mov')
        if not os.path.exists(p):
            write(p, lambda i: crop_at(big, 100, 80 + i * 0.2), audio(kind, lvl, seed=seed))
    truth['sound'] = {'loud': '+10 dB', 'clipped': 'clipped'}
    with open(os.path.join(out, 'truth.json'), 'w') as f:
        json.dump(truth, f, indent=1)
    print(out)


if __name__ == '__main__':
    main()
