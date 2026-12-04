"""Stage 7 - render (native: MLT filter + Metal).

Render. Forward-mesh warp of the untouched Y, U, V planes (4:2:0, no RGB round trip).

Default: the Metal tool metal/meshwarp (each mesh cell = 2 textured triangles, Lanczos-3 in the fragment
shader). Fallback (--renderer cpu, or if Metal is unavailable): the same piecewise-linear triangle mesh
rasterised on the CPU (exact per-triangle inverse affine maps, cv2.remap with Lanczos-4). Both use the same
warp definition, so either can re-apply a saved warp at any resolution.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time

import cv2
import numpy as np

from .common import GX, GY, NVX, NVY, log, vertex_grid
from .videoio import raw_reader_proc, yuv_reader, yuv_writer

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
METAL_SRC = os.path.join(HERE, "metal", "meshwarp.swift")
METAL_BIN = os.path.join(HERE, "metal", "meshwarp")


def metal_binary():
    if os.path.exists(METAL_BIN) and os.path.getmtime(METAL_BIN) >= os.path.getmtime(METAL_SRC):
        return METAL_BIN
    if shutil.which("swiftc") is None:
        return None
    r = subprocess.run(["swiftc", "-O", METAL_SRC, "-o", METAL_BIN, "-framework", "Metal"], capture_output=True)
    return METAL_BIN if r.returncode == 0 else None


def out_positions(Un_t, S):
    """Normalised output positions of the mesh vertices: c + S (v + U - c)."""
    V = vertex_grid(1.0, 1.0)
    return 0.5 + S * (V + Un_t - 0.5)


def border_y(info):
    return 0


# --------------------------------------------------------------------------------- CPU fallback
def inverse_maps(pos, w, h):
    """Exact inverse of the piecewise-linear triangle mesh for a w x h plane: (mapx, mapy) in source pixels,
    -1 where no triangle covers the output pixel."""
    po = pos * [w, h] - 0.5
    ps = vertex_grid(1.0, 1.0) * [w, h] - 0.5
    ids = np.full((h, w), -1, np.int32)
    A = []
    tri = 0
    for j in range(GY):
        for i in range(GX):
            for (a, b, c) in (((j, i), (j, i + 1), (j + 1, i + 1)), ((j, i), (j + 1, i + 1), (j + 1, i))):
                o = np.array([po[a], po[b], po[c]], np.float32)
                s = np.array([ps[a], ps[b], ps[c]], np.float32)
                M = cv2.getAffineTransform(o, s) if abs((o[1, 0] - o[0, 0]) * (o[2, 1] - o[0, 1]) - (o[1, 1] - o[0, 1]) * (o[2, 0] - o[0, 0])) > 1e-6 else np.zeros((2, 3))
                A.append(M)
                cv2.fillConvexPoly(ids, np.round(o * 16).astype(np.int32), tri, lineType=cv2.LINE_8, shift=4)
                tri += 1
    A = np.array(A, np.float32)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    k = np.maximum(ids, 0)
    mx = A[k, 0, 0] * xx + A[k, 0, 1] * yy + A[k, 0, 2]
    my = A[k, 1, 0] * xx + A[k, 1, 1] * yy + A[k, 1, 2]
    mx[ids < 0] = -1e4
    my[ids < 0] = -1e4
    return mx, my


def warp_cpu(Y, U, V, pos, by):
    h, w = Y.shape
    mx, my = inverse_maps(pos, w, h)
    Yo = cv2.remap(Y, mx, my, cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_CONSTANT, borderValue=by)
    cx, cy = inverse_maps(pos, w // 2, h // 2)
    Uo = cv2.remap(U, cx, cy, cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_CONSTANT, borderValue=128)
    Vo = cv2.remap(V, cx, cy, cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_CONSTANT, borderValue=128)
    valid = (mx >= 0.5) & (mx <= w - 1.5) & (my >= 0.5) & (my <= h - 1.5)
    return Yo, Uo, Vo, valid


# --------------------------------------------------------------------------------- crop mask
def apply_crop(Yo, Uo, Vo, crop_k, by):
    h, w = Yo.shape
    x0, x1 = int(round((0.5 - crop_k / 2) * w)), int(round((0.5 + crop_k / 2) * w))
    y0, y1 = int(round((0.5 - crop_k / 2) * h)), int(round((0.5 + crop_k / 2) * h))
    m = np.zeros((h, w), bool)
    m[y0:y1, x0:x1] = True
    Yo = Yo.copy(); Uo = Uo.copy(); Vo = Vo.copy()
    Yo[~m] = by
    Uo[~m[::2, ::2]] = 128
    Vo[~m[::2, ::2]] = 128
    return Yo, Uo, Vo


# --------------------------------------------------------------------------------- main entry
def render(inp, outp, info, Un, S, framing, crop_k, timers, renderer="metal", neigh_h=None, synth_range=12):
    w, h = info["w"], info["h"]
    by = border_y(info)
    a0 = time.perf_counter()
    T = len(Un)
    if framing == "synthesize_edges":
        renderer = "cpu"
    exe = metal_binary() if renderer == "metal" else None
    if renderer == "metal" and exe is None:
        log("Metal renderer unavailable; using the CPU fallback")
    if exe:
        _render_metal(exe, inp, outp, info, Un, S, framing, crop_k, by)
        timers["render"] = time.perf_counter() - a0
        timers["renderer"] = "metal"
        return
    wr = yuv_writer(outp, info)
    hist, pending = [], []
    for t, (Y, U, V) in enumerate(yuv_reader(inp, info)):
        if t >= T:
            break
        Yo, Uo, Vo, valid = warp_cpu(Y, U, V, out_positions(Un[t], S), by)
        if framing == "crop":
            Yo, Uo, Vo = apply_crop(Yo, Uo, Vo, crop_k, by)
        if framing == "synthesize_edges":
            hist.append((t, Yo, Uo, Vo, valid))
            pending.append(t)
            while pending and pending[0] + synth_range <= t:
                _emit_synth(wr, hist, pending.pop(0), neigh_h)
                if pending:
                    hist = [x for x in hist if x[0] >= pending[0] - synth_range]
            continue
        wr.stdin.write(Yo.tobytes() + Uo.tobytes() + Vo.tobytes())
    while pending:
        _emit_synth(wr, hist, pending.pop(0), neigh_h)
    wr.stdin.close()
    wr.wait()
    timers["render"] = time.perf_counter() - a0
    timers["renderer"] = "cpu"


def _render_metal(exe, inp, outp, info, Un, S, framing, crop_k, by):
    w, h = info["w"], info["h"]
    src = raw_reader_proc(inp, info)
    mw = subprocess.Popen([exe, str(w), str(h), str(NVX), str(NVY), str(by), "1"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE)
    wr = yuv_writer(outp, info)
    fs = w * h * 3 // 2
    T = len(Un)

    def feed():
        try:
            for t in range(T):
                b = src.stdout.read(fs)
                if len(b) < fs:
                    break
                mw.stdin.write(out_positions(Un[t], S).astype(np.float32).tobytes() + b)
        finally:
            mw.stdin.close()
            src.stdout.close()
    th = threading.Thread(target=feed, daemon=True)
    th.start()
    while True:
        b = mw.stdout.read(fs)
        if len(b) < fs:
            break
        if framing == "crop":
            a = np.frombuffer(b, np.uint8)
            Yo, Uo, Vo = apply_crop(a[:w * h].reshape(h, w), a[w * h:w * h * 5 // 4].reshape(h // 2, w // 2),
                                    a[w * h * 5 // 4:].reshape(h // 2, w // 2), crop_k, by)
            b = Yo.tobytes() + Uo.tobytes() + Vo.tobytes()
        wr.stdin.write(b)
    th.join()
    mw.wait()
    src.wait()
    wr.stdin.close()
    wr.wait()
    if mw.returncode != 0:
        raise RuntimeError("meshwarp failed")


# --------------------------------------------------------------------------------- synthesize_edges (stretch)
def neighbour_h(P, R):
    """Homographies (normalised output coords) taking stabilised frame r onto stabilised frame t, from the
    smoothed vertex paths P (T,NVY,NVX,2) normalised."""
    T = P.shape[0]
    Vn = vertex_grid(1.0, 1.0).reshape(-1, 2)
    out = {}
    for t in range(T):
        for r in range(max(0, t - R), min(T, t + R + 1)):
            if r != t:
                Hm, _ = cv2.findHomography(Vn, Vn + (P[t] - P[r]).reshape(-1, 2), 0)
                out[(r, t)] = Hm
    return out


def _emit_synth(wr, hist, t, NH):
    """Fill undefined border pixels of frame t from neighbouring stabilised frames (nearest in time first);
    the rest by Telea inpainting. No consistency check: moving subjects can ghost (stretch goal)."""
    byt = {x[0]: x for x in hist}
    _, Y, U, V, valid = byt[t]
    Y, U, V = Y.copy(), U.copy(), V.copy()
    # dilate the hole by 3 px: the Lanczos kernel mixes border values into the first pixels inside
    hole = cv2.dilate((~valid).astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
    if hole.any() and NH:
        h, w = Y.shape
        R = 12
        for d in sorted(range(-R, R + 1), key=abs):
            if d == 0 or (t + d) not in byt or not hole.any():
                continue
            _, Yr, Ur, Vr, vr = byt[t + d]
            Hn = NH.get((t + d, t))
            if Hn is None:
                continue
            Hp = np.diag([w, h, 1.0]) @ Hn @ np.diag([1 / w, 1 / h, 1.0])
            Yw = cv2.warpPerspective(Yr, Hp, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            vw = cv2.warpPerspective(vr.astype(np.uint8), Hp, (w, h), flags=cv2.INTER_NEAREST) > 0
            vw = cv2.erode(vw.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
            fill = hole & vw
            if fill.any():
                Y[fill] = Yw[fill]
                Hc = np.diag([w / 2, h / 2, 1.0]) @ Hn @ np.diag([2 / w, 2 / h, 1.0])
                fc = fill[::2, ::2]
                U[fc] = cv2.warpPerspective(Ur, Hc, (w // 2, h // 2), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)[fc]
                V[fc] = cv2.warpPerspective(Vr, Hc, (w // 2, h // 2), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)[fc]
                hole &= ~fill
    if hole.any():
        m8 = hole.astype(np.uint8) * 255
        Y = cv2.inpaint(Y, m8, 3, cv2.INPAINT_TELEA)
        mc = m8[::2, ::2]
        U = cv2.inpaint(U, mc, 3, cv2.INPAINT_TELEA)
        V = cv2.inpaint(V, mc, 3, cv2.INPAINT_TELEA)
    wr.stdin.write(Y.tobytes() + U.tobytes() + V.tobytes())
