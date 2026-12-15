# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""noiseprofile.py: [denoise] the camera noise of a clip measured from the footage itself (no parameters for the artist).
Pairs of consecutive frames are decoded at a few times (10-bit 4:2:2, the camera's own code values); in 16x16 blocks the
frame difference of a block that does not change (flat or static) is pure noise: var(d) = 2 sigma^2. Per signal level
(64-code bins of the 10-bit luma) the low quantile of the block sigmas (corrected for its sampling bias) is the noise there;
moving or textured blocks only raise a block's sigma, never lower it, so the low quantile finds the noise floor.
Returns {'luma': [sigma at level 32, 96, ..., 992] (10-bit codes), 'chroma': [...] (same levels of luma), 'blocks': n}."""
import subprocess
import numpy as np

VERSION = 3

BINS = 16          # 64-code bins over 0..1023
Q = 0.15           # quantile of the block sigmas taken in each bin
BS = 16
MIN_BLOCKS = 300   # blocks a level needs to count as measured


def _frames(ffmpeg, src, t, w, h, n=2):
    r = subprocess.run([ffmpeg, '-v', 'error', '-ss', '%.3f' % t, '-noautorotate', '-i', src, '-frames:v', str(n), '-f', 'rawvideo',
                        '-pix_fmt', 'yuv422p10le', '-'], capture_output=True, check=True)
    a = np.frombuffer(r.stdout, '<u2')
    fs = w * h * 2
    out = []
    for k in range(len(a) // fs):
        f = a[k * fs:(k + 1) * fs]
        Y = f[:w * h].reshape(h, w).astype(np.float32)
        cb = f[w * h:w * h * 3 // 2].reshape(h, w // 2).astype(np.float32)
        cr = f[w * h * 3 // 2:].reshape(h, w // 2).astype(np.float32)
        out.append((Y, cb, cr))
    return out


def _blocks(a, bs):
    h, w = a.shape
    h, w = h // bs * bs, w // bs * bs
    return a[:h, :w].reshape(h // bs, bs, w // bs, bs).swapaxes(1, 2).reshape(h // bs, w // bs, bs * bs)


def measure_pairs(pairs):
    """pairs: [((Y0, cb0, cr0), (Y1, cb1, cr1)), ...] -> profile dict"""
    lv, sy, sc = [], [], []
    for (a, b) in pairs:
        Y0, Y1 = a[0], b[0]
        d = _blocks(Y1 - Y0, BS)
        m = _blocks(0.5 * (Y0 + Y1), BS).mean(-1)
        sy.append((d.std(-1) / np.sqrt(2)).ravel())
        lv.append(m.ravel())
        # chroma blocks: 8 wide x 16 high in chroma samples = the same 16x16 luma area
        dc = []
        for c0, c1 in ((a[1], b[1]), (a[2], b[2])):
            dd = (c1 - c0)
            hh, ww = dd.shape
            hh, ww = hh // 16 * 16, ww // 8 * 8
            dc.append(dd[:hh, :ww].reshape(hh // 16, 16, ww // 8, 8).swapaxes(1, 2).reshape(hh // 16, ww // 8, 128).std(-1) / np.sqrt(2))
        k = min(dc[0].shape[0], d.shape[0]), min(dc[0].shape[1], d.shape[1])
        sc.append((0.5 * (dc[0][:k[0], :k[1]] + dc[1][:k[0], :k[1]])).ravel())
        lv[-1] = m[:k[0], :k[1]].ravel(); sy[-1] = sy[-1].reshape(d.shape[:2])[:k[0], :k[1]].ravel()
    lv, sy, sc = np.concatenate(lv), np.concatenate(sy), np.concatenate(sc)
    # sampling bias of the quantile of a sample std (n values): ~ 1 + z_q / sqrt(2 n)
    z = 1.0364
    cy, cc = 1 - z / np.sqrt(2 * BS * BS), 1 - z / np.sqrt(2 * 128)
    luma, chroma, count = [], [], []
    for i in range(BINS):
        sel = (lv >= i * 64) & (lv < (i + 1) * 64) & (sy > 0)
        count.append(int(sel.sum()))
        if sel.sum() >= MIN_BLOCKS:
            q = np.quantile(sy[sel], Q)
            luma.append(float(q / cy))
            # chroma: the median over the same quiet blocks (its own low quantile finds blocks the codec flattened)
            quiet = sel & (sy <= np.quantile(sy[sel], 2 * Q))
            chroma.append(float(np.median(sc[quiet])))
        else:
            luma.append(None); chroma.append(None)
    luma, chroma = fill(luma), fill(chroma)
    # the codec often keeps a quiet block's chroma unchanged from frame to frame (skip blocks: a frame difference of 0),
    # so the temporal chroma measure reads low; it is floored at a quarter of the luma noise (the ratio of the synthetic
    # camera model and of the first, quiet-block-free measures; NOTEBOOK N1)
    chroma = [max(c, 0.25 * l) for c, l in zip(chroma, luma)]
    # the log curve: noise in codes does not grow with the level (measured and fitted, NOTEBOOK N1); a bright bin with
    # few blocks (textured lights) would otherwise read texture as noise
    first = next((i for i, c in enumerate(count) if c >= MIN_BLOCKS), 0)
    for i in range(first + 1, BINS):
        luma[i] = min(luma[i], luma[i - 1]); chroma[i] = min(chroma[i], chroma[i - 1])
    return {'luma': luma, 'chroma': chroma, 'count': count, 'measured': [c >= MIN_BLOCKS for c in count]}


def fill(v):
    """bins without enough blocks take the nearest measured bin (flat extrapolation)"""
    idx = [i for i, x in enumerate(v) if x is not None]
    if not idx:
        return [0.0] * len(v)
    return [round(float(v[i] if v[i] is not None else v[min(idx, key=lambda j: abs(j - i))]), 3) for i in range(len(v))]


def profile(src, ffmpeg='ffmpeg', w=3840, h=2160, duration=None, n=4):
    dur = duration or 10.0
    ts = [dur * (k + 0.5) / n for k in range(n)]
    pairs = []
    for t in ts:
        fr = _frames(ffmpeg, src, t, w, h, 2)
        if len(fr) == 2:
            pairs.append((fr[0], fr[1]))
    return measure_pairs(pairs)


if __name__ == '__main__':
    import sys, json
    print(json.dumps(profile(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else 'ffmpeg', duration=float(sys.argv[3]) if len(sys.argv) > 3 else None)))
