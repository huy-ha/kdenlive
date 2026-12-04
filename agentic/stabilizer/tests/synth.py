"""Synthetic test footage with a known camera trajectory, and a measurement of the camera motion of a video."""
from __future__ import annotations

import subprocess

import cv2
import numpy as np

FFMPEG = "/opt/homebrew/bin/ffmpeg"
FPS = 24000 / 1001


def texture(w=2600, h=1600, seed=1):
    """Random multi-scale texture with corners everywhere, values kept in 40..215 (no black anywhere)."""
    rng = np.random.default_rng(seed)
    img = np.zeros((h, w), np.float32)
    for s, amp in ((2, 40), (6, 50), (20, 60)):
        n = rng.standard_normal((h // s + 1, w // s + 1)).astype(np.float32)
        img += amp * cv2.resize(n, (w, h), interpolation=cv2.INTER_CUBIC)[:h, :w]
    for _ in range(400):
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        r = int(rng.integers(6, 30))
        cv2.rectangle(img, (x, y), (x + r, y + r), float(rng.uniform(-90, 90)), -1)
    img = cv2.GaussianBlur(img, (0, 0), 1.0)
    return np.clip(128 + img, 40, 215).astype(np.uint8)


def trajectory(T, pan_px=0.0, jitter_px=6.0, jitter_deg=0.3, seed=2):
    """Camera (tx, ty, angle) per frame: a constant-velocity pan of pan_px/frame plus 2.5-6 Hz jitter."""
    rng = np.random.default_rng(seed)
    t = np.arange(T) / FPS
    jit = np.zeros((T, 3))
    for k, amp in enumerate((jitter_px, jitter_px, jitter_deg)):
        for _ in range(3):
            f, ph = rng.uniform(2.5, 6.0), rng.uniform(0, 2 * np.pi)
            jit[:, k] += amp / 3 ** 0.5 * np.sin(2 * np.pi * f * t + ph)
    smooth = np.zeros((T, 3))
    smooth[:, 0] = pan_px * np.arange(T)
    return smooth, jit


def render(path, tex, cam, w=960, h=540):
    """Write a video: frame t shows the texture through a camera at cam[t] = (tx, ty, deg)."""
    p = subprocess.Popen([FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{w}x{h}",
                          "-r", "24000/1001", "-i", "-", "-c:v", "libx264", "-crf", "8", "-g", "12", "-bf", "0",
                          "-pix_fmt", "yuv420p", path], stdin=subprocess.PIPE)
    H, W = tex.shape
    for tx, ty, deg in cam:
        M = cv2.getRotationMatrix2D((W / 2 + tx, H / 2 + ty), deg, 1.0)
        M[:, 2] += [w / 2 - (W / 2 + tx), h / 2 - (H / 2 + ty)]
        p.stdin.write(cv2.warpAffine(tex, M, (w, h), flags=cv2.INTER_CUBIC).tobytes())
    p.stdin.close()
    assert p.wait() == 0


def read_gray(path):
    out = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         capture_output=True, check=True).stdout
    w, h = probe_size(path)
    return np.frombuffer(out, np.uint8).reshape(-1, h, w)


def probe_size(path):
    o = subprocess.run(["/opt/homebrew/bin/ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height", "-of", "csv=p=0", path], capture_output=True, text=True).stdout
    w, h = map(int, o.strip().split(","))
    return w, h


def measured_path(frames, margin=0.2):
    """Cumulative (tx, ty, deg) of the content between consecutive frames (similarity, RANSAC), measured on the
    central (1 - 2 margin) region so moving borders do not count."""
    T, h, w = frames.shape
    acc = np.zeros((T, 3))
    for t in range(1, T):
        a, b = frames[t - 1], frames[t]
        p0 = cv2.goodFeaturesToTrack(a, 400, 0.01, 8)
        p0 = p0[(p0[:, 0, 0] > margin * w) & (p0[:, 0, 0] < (1 - margin) * w) &
                (p0[:, 0, 1] > margin * h) & (p0[:, 0, 1] < (1 - margin) * h)]
        p1, st, _ = cv2.calcOpticalFlowPyrLK(a, b, p0, None, winSize=(21, 21), maxLevel=3)
        ok = st.ravel() == 1
        M, _ = cv2.estimateAffinePartial2D(p0[ok], p1[ok], method=cv2.RANSAC, ransacReprojThreshold=1.0)
        # content moves by -camera motion
        acc[t] = acc[t - 1] + [-M[0, 2], -M[1, 2], -np.degrees(np.arctan2(M[1, 0], M[0, 0]))]
    return acc


def highpass(x, sigma=6.0):
    from scipy.ndimage import gaussian_filter1d
    return x - gaussian_filter1d(x, sigma, axis=0, mode="nearest")
