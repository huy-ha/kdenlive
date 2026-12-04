"""Warp-file and analysis-file container, format version 1 (native: ``WarpFile``; read by the MLT filter).

Both side-cars use one container so the editor needs a single reader:

    offset  size  content
    0       8     magic  b"KDWSTAB\\0"
    8       4     uint32 LE  container version (= 1)
    12      4     uint32 LE  header length N (bytes, the JSON is space-padded so that 16 + N is a multiple of 16)
    16      N     UTF-8 JSON header
    16+N    ...   payload: the arrays listed in header["arrays"], in order, each C-contiguous little-endian
                  float32 (dtype "f4") or int32 ("i4"), each starting on a 16-byte boundary.

Header (kind = "warp"):
    kind, version (warp format 1), generator, created,
    source   {file, size, mtime, frames, fps, width, height, par}   - what the warp is keyed to;
             the editor re-analyses when size / mtime / frames do not match.
    frame0   source frame index of warp frame 0 (0 = clip start; trimming never changes it)
    mesh     [NVX, NVY] = [17, 17] vertices; vertex (i, j) sits at normalised input point (i/16, j/16)
    coords   "normalised": x / width, y / height of the STORED (squeezed) frame; resolution independent
    model    "output = c + scale[t] * (p + U[t](p) - c), c = (0.5, 0.5); U piecewise linear on the two
              triangles of each cell, diagonal (i,j)-(i+1,j+1)"
    framing  stabilize_only | crop | crop_autoscale | synthesize_edges ;  crop_k  window size for "crop"
    params   the Premiere-style controls used (see params.py)
    arrays   [{"name", "dtype", "shape"}]:  U [T,17,17,2] f4, scale [T] f4, level [T-1] i4,
             required [T] f4  (+ optional P [T,17,17,2] smoothed vertex paths, for synthesize_edges)

Header (kind = "analysis"): source, analysis {aw, ah, squeeze, fps, noise}, arrays glob / resid
[T-1,17,17,2] (display px of the 960-wide analysis proxy), level [T-1], blur [T], rel_sharp [T], texw [17,17].

Applying a warp at another resolution: multiply normalised positions by the target width / height. The
warp of a squeezed clip is the same whether it is applied before or after a horizontal de-squeeze (a
horizontal scale commutes with normalised coordinates), so proxies, previews and 4K export share one file.
"""
from __future__ import annotations

import json
import os
import struct
import time

import numpy as np

MAGIC = b"KDWSTAB\0"
CONTAINER_VERSION = 1
WARP_FORMAT_VERSION = 1
_DT = {"f4": np.dtype("<f4"), "i4": np.dtype("<i4")}


def source_key(path, info=None):
    st = os.stat(path)
    k = dict(file=os.path.basename(path), size=int(st.st_size), mtime=int(st.st_mtime))
    if info:
        k.update(frames=int(info.get("n", 0)), fps=info.get("fps_str"), width=info["w"], height=info["h"])
    return k


def write(path, header, arrays):
    """arrays: dict name -> ndarray (float -> f4, int -> i4). Atomic (temp file + rename)."""
    meta, blobs = [], []
    for name, a in arrays.items():
        a = np.asarray(a)
        dt = "i4" if np.issubdtype(a.dtype, np.integer) else "f4"
        a = np.ascontiguousarray(a.astype(_DT[dt]))
        meta.append(dict(name=name, dtype=dt, shape=list(a.shape)))
        blobs.append(a.tobytes())
    h = dict(header, arrays=meta)
    hj = json.dumps(h, sort_keys=True).encode()
    hj += b" " * ((-(16 + len(hj))) % 16)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(MAGIC + struct.pack("<II", CONTAINER_VERSION, len(hj)) + hj)
        for b in blobs:
            f.write(b)
            f.write(b"\0" * ((-len(b)) % 16))
    os.replace(tmp, path)


def read(path):
    """-> (header dict, {name: ndarray}). Raises ValueError on a bad magic / unknown version / truncation."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != MAGIC:
        raise ValueError(f"{path}: not a warp-stabiliser file")
    ver, n = struct.unpack("<II", data[8:16])
    if ver != CONTAINER_VERSION:
        raise ValueError(f"{path}: container version {ver} not supported")
    h = json.loads(data[16:16 + n].decode())
    off = 16 + n
    out = {}
    for m in h["arrays"]:
        dt = _DT[m["dtype"]]
        cnt = int(np.prod(m["shape"])) if m["shape"] else 1
        nb = cnt * dt.itemsize
        if off + nb > len(data):
            raise ValueError(f"{path}: truncated in array {m['name']}")
        out[m["name"]] = np.frombuffer(data, dt, cnt, off).reshape(m["shape"]).copy()
        off += nb + ((-nb) % 16)
    return h, out


def write_warp(path, R, A, params, src_key, framing):
    T = len(R["Un"])
    header = dict(kind="warp", version=WARP_FORMAT_VERSION, generator="warpstab-reference",
                  created=time.strftime("%Y-%m-%dT%H:%M:%S"), source=dict(src_key, par=A["squeeze"]), frame0=0,
                  mesh=[17, 17], coords="normalised",
                  model="output = c + scale[t] * (p + U[t](p) - c), c = (0.5, 0.5); U piecewise linear on the two "
                        "triangles of each cell, diagonal (i,j)-(i+1,j+1)",
                  framing=framing, crop_k=float(R["crop_k"]), params=params)
    arrays = dict(U=R["Un"], scale=np.full(T, R["S"]), level=np.asarray(A["level"], np.int32),
                  required=R["required"])
    if framing == "synthesize_edges":
        arrays["P"] = R["P"]
    write(path, header, arrays)


def read_warp(path):
    h, a = read(path)
    if h.get("kind") != "warp":
        raise ValueError(f"{path}: kind {h.get('kind')!r}, expected 'warp'")
    if h.get("version", 0) > WARP_FORMAT_VERSION:
        raise ValueError(f"{path}: warp format {h['version']} is newer than this reader ({WARP_FORMAT_VERSION})")
    return h, a


def write_analysis(path, A, src_key):
    header = dict(kind="analysis", version=1, source=dict(src_key, par=A["squeeze"]),
                  analysis=dict(aw=A["aw"], ah=A["ah"], squeeze=A["squeeze"], fps=A["fps"], noise=A["noise"]),
                  stats=A.get("stats", []))
    write(path, header, dict(glob=A["glob"], resid=A["resid"], level=np.asarray(A["level"], np.int32),
                             blur=A["blur"], rel_sharp=A["rel_sharp"], texw=A["texw"]))


def read_analysis(path):
    h, a = read(path)
    if h.get("kind") != "analysis":
        raise ValueError(f"{path}: not an analysis file")
    A = {k: a[k].astype(np.float64) for k in ("glob", "resid", "blur", "rel_sharp", "texw")}
    A["level"] = a["level"].astype(int)
    an = h["analysis"]
    A.update(aw=int(an["aw"]), ah=int(an["ah"]), squeeze=float(an["squeeze"]), fps=float(an["fps"]),
             noise=float(an["noise"]), stats=h.get("stats", []), source=h.get("source"))
    return A
