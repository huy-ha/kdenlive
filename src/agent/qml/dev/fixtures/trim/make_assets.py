# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Generate the synthetic pictures used by the trim card fixtures (no footage, nothing personal).

    python make_assets.py            # writes next to this file

Frames: out_NNNN.jpg / in_NNNN.jpg, one per 4 source frames, labelled with the side, clip and source frame, with a bar
that moves with time (so a moving cut is visible). Strips: out_strip.jpg / in_strip.jpg, 16 cells side by side.
Waveforms: out_wave.png / in_wave.png (transparent, grey envelope).
"""
import math
import os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
STEP = 4
SIDES = {
    # name, source range [from, to), base colours (top-left, bottom-right)
    "out": ("C015", 300, 460, (40, 70, 110), (90, 140, 150)),
    "in": ("C016", 0, 160, (150, 90, 50), (210, 170, 110)),
}


def font(size):
    for p in ("/System/Library/Fonts/SFNSMono.ttf", "/System/Library/Fonts/Menlo.ttc", "/System/Library/Fonts/Helvetica.ttc"):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                pass
    return ImageFont.load_default()


def frame(side, f, w, h, labels=True):
    name, lo, hi, c0, c1 = SIDES[side]
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(h):
        for x in range(w):
            t = (x / w + y / h) / 2
            px[x, y] = tuple(int(c0[k] + (c1[k] - c0[k]) * t) for k in range(3))
    d = ImageDraw.Draw(im)
    # a bar that sweeps with time, and a grey chart strip at the bottom
    bx = int(((f % 48) / 48) * w)
    d.rectangle([bx, 0, bx + max(2, w // 40), h], fill=(235, 235, 235))
    for i in range(6):
        g = int(30 + i * 40)
        d.rectangle([i * w // 6, int(h * 0.86), (i + 1) * w // 6, h], fill=(g, g, g))
    if labels:
        d.text((w * 0.05, h * 0.08), ("OUT " if side == "out" else "IN ") + name, font=font(max(10, h // 7)), fill=(250, 250, 250))
        d.text((w * 0.05, h * 0.30), "src %04d" % f, font=font(max(9, h // 9)), fill=(240, 240, 240))
    return im


def main():
    for side, (name, lo, hi, _c0, _c1) in SIDES.items():
        for f in range(lo, hi, STEP):
            frame(side, f, 384, 216).save(os.path.join(HERE, "%s_%04d.jpg" % (side, f // STEP)), quality=70)
        cells = 16
        cw, ch = 96, 54
        strip = Image.new("RGB", (cw * cells, ch))
        for i in range(cells):
            f = lo + (hi - lo) * i // cells
            strip.paste(frame(side, f, cw, ch, labels=False), (i * cw, 0))
        strip.save(os.path.join(HERE, "%s_strip.jpg" % side), quality=75)
        ww, wh = 1280, 48
        wave = Image.new("RGBA", (ww, wh), (0, 0, 0, 0))
        d = ImageDraw.Draw(wave)
        seed = 1.7 if side == "out" else 3.1
        for x in range(ww):
            env = 0.25 + 0.55 * abs(math.sin(x / 61.0 * seed)) * (0.6 + 0.4 * math.sin(x / 7.3 + seed))
            a = max(1, int(env * wh / 2))
            d.line([(x, wh // 2 - a), (x, wh // 2 + a)], fill=(200, 200, 200, 210))
        wave.save(os.path.join(HERE, "%s_wave.png" % side))


if __name__ == "__main__":
    main()
