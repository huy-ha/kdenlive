"""Video I/O through the fixed ffmpeg binary: probe, analysis-proxy luma decode, untouched YUV planes, writer."""
from __future__ import annotations

import json
import subprocess

import numpy as np

from .common import FFMPEG, FFPROBE, ANALYSIS_WIDTH


def probe(path):
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                          "stream=width,height,r_frame_rate,pix_fmt,color_range,nb_read_packets", "-of", "json", path],
                         capture_output=True, text=True, check=True).stdout
    s = json.loads(out)["streams"][0]
    num, den = map(int, s["r_frame_rate"].split("/"))
    return dict(w=int(s["width"]), h=int(s["height"]), fps_str=s["r_frame_rate"], fps=num / den,
                pix_fmt=s.get("pix_fmt", "yuv420p"), range=s.get("color_range", "tv"),
                n=int(s.get("nb_read_packets", 0)))


def analysis_size(info):
    """The analysis proxy is ALWAYS 960 px wide (stored pixels), whatever the input resolution, so the
    tracker sees the same image whether it is given the 540p proxy, a 1080p decode or the 4K original."""
    aw = ANALYSIS_WIDTH
    ah = int(round(info["h"] * aw / info["w"] / 2)) * 2
    return aw, ah


def read_luma(path, aw, ah):
    """Decode the luma plane scaled to the analysis size with a fixed area filter. When the input already is
    aw x ah the scaler is a no-op."""
    cmd = [FFMPEG, "-v", "error", "-nostdin", "-threads", "4", "-i", path, "-vf",
           f"scale={aw}:{ah}:flags=area+accurate_rnd", "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, ah, aw)


def _pf(info):
    return "yuvj420p" if info["pix_fmt"] == "yuvj420p" else "yuv420p"


def yuv_reader(path, info):
    """Yield (Y, U, V) planes of the original, untouched (4:2:0)."""
    w, h = info["w"], info["h"]
    p = subprocess.Popen([FFMPEG, "-v", "error", "-nostdin", "-threads", "4", "-i", path, "-f", "rawvideo",
                          "-pix_fmt", _pf(info), "-"], stdout=subprocess.PIPE)
    fs = w * h * 3 // 2
    while True:
        b = p.stdout.read(fs)
        if len(b) < fs:
            break
        a = np.frombuffer(b, np.uint8)
        y = a[:w * h].reshape(h, w)
        u = a[w * h:w * h + w * h // 4].reshape(h // 2, w // 2)
        v = a[w * h + w * h // 4:].reshape(h // 2, w // 2)
        yield y, u, v
    p.stdout.close()
    p.wait()


def raw_reader_proc(path, info):
    """ffmpeg process producing raw 4:2:0 frames on stdout (fed straight into the Metal renderer)."""
    return subprocess.Popen([FFMPEG, "-v", "error", "-nostdin", "-threads", "4", "-i", path, "-f", "rawvideo",
                             "-pix_fmt", _pf(info), "-"], stdout=subprocess.PIPE)


def writer_cmd(path, info):
    pf = _pf(info)
    rng = "pc" if info["range"] == "pc" or pf == "yuvj420p" else "tv"
    return [FFMPEG, "-v", "error", "-nostdin", "-y", "-f", "rawvideo", "-pix_fmt", pf, "-s", f"{info['w']}x{info['h']}",
            "-r", info["fps_str"], "-i", "-", "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "12", "-g", "12",
            "-bf", "0", "-pix_fmt", pf, "-color_range", rng, "-movflags", "+faststart", "-threads", "4", path]


def yuv_writer(path, info, stdin=subprocess.PIPE):
    return subprocess.Popen(writer_cmd(path, info), stdin=stdin)
