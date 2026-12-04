"""Shared constants and helpers: mesh layout, logging, homography helpers."""
from __future__ import annotations

import os
import sys

import cv2
import numpy as np

FFMPEG = "/opt/homebrew/bin/ffmpeg"
FFPROBE = "/opt/homebrew/bin/ffprobe"
GX, GY = 16, 16                    # mesh cells (MeshFlow: 16 x 16)
NVX, NVY = GX + 1, GY + 1
ANALYSIS_WIDTH = 960               # analysis always happens on a 960-wide luma proxy (resolution independence)
cv2.setNumThreads(int(os.environ.get("WS_CV_THREADS", "4")))
cv2.setRNGSeed(12345)              # USAC/RANSAC sampling deterministic for a given input

LEVEL_NAMES = {4: "mesh", 3: "affine", 2: "similarity", 1: "translation", 0: "none"}

LOG: list[str] = []


def log(msg: str):
    LOG.append(msg)
    print(msg, file=sys.stderr, flush=True)


def ranges(idx) -> str:
    idx = list(idx)
    if not idx:
        return "none"
    out, s, p = [], idx[0], idx[0]
    for i in idx[1:]:
        if i != p + 1:
            out.append(f"{s}-{p}" if s != p else f"{s}")
            s = i
        p = i
    out.append(f"{s}-{p}" if s != p else f"{s}")
    return ",".join(out)


def apply_h(Hm, p):
    q = np.c_[p, np.ones(len(p))] @ Hm.T
    return q[:, :2] / q[:, 2:3]


def vertex_grid(W, H):
    xs = np.linspace(0, W, NVX)
    ys = np.linspace(0, H, NVY)
    return np.stack(np.meshgrid(xs, ys), -1)  # (NVY, NVX, 2)
