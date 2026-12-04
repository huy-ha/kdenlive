#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Kdenlive contributors
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Media-pipeline benchmarks for Kdenlive on macOS (decode, seek, proxies, filters, export).

Standard library only. Needs an ffmpeg build (ideally the one the editor links
against, e.g. KDE Craft's) and, for in-process seek latency, a C compiler to
build seekprobe.c against that ffmpeg's libraries. See README.md.
"""

import argparse
import datetime
import hashlib
import json
import os
import platform
import random
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time

SCHEMA = "kdenlive-mac-media-bench"
# 2: seeks pre-seek 2 s like MLT for codecs with B frames; the h264-8bit-420-lgop
#    source is open-GOP, IBBP, full range; filters are paired differences.
SCHEMA_VERSION = 2
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CACHE = os.path.join(HERE, ".cache")
DEFAULT_RESULTS = os.path.join(HERE, "results")

# ---------------------------------------------------------------------------
# Suites
# ---------------------------------------------------------------------------

SUITES = {
    "quick": {
        "synthetic_seconds": 6,
        "synthetic": ["h264-8bit-420-lgop", "h264-10bit-422-intra", "hevc-10bit-420-lgop"],
        "reps": 3,
        "warmup": 1,
        "decode_seconds": 6,
        "seek_random": 12,
        "seek_backward": 12,
        "seek_passes": 2,
        "proxy_seconds": 3,
        "proxy_sizes": ["960x540"],
        "proxy_seek_hw": False,
        "filter_frames": 120,  # minimum; grown until a filtered run lasts MIN_RUN_S
        "filter_sizes": ["3840x2160", "960x540"],
        "export_seconds": 2,
        "export_reps": 2,
    },
    "full": {
        "synthetic_seconds": 20,
        "synthetic": ["h264-8bit-420-lgop", "h264-10bit-422-lgop", "h264-10bit-422-intra",
                      "hevc-10bit-420-lgop"],
        "reps": 5,
        "warmup": 1,
        "decode_seconds": 20,
        "seek_random": 40,
        "seek_backward": 48,
        "seek_passes": 3,
        "proxy_seconds": 10,
        "proxy_sizes": ["960x540", "1280x720", "1920x1080"],
        "proxy_seek_hw": True,
        "filter_frames": 240,
        "filter_sizes": ["3840x2160", "1920x1080", "960x540"],
        "export_seconds": 6,
        "export_reps": 3,
    },
}

# Harness check, not a measurement: one source, one repetition, no warm-up.
SUITES["smoke"] = dict(SUITES["quick"], synthetic_seconds=3, synthetic=["h264-8bit-420-lgop"], reps=1, warmup=0,
                       decode_seconds=3, seek_random=4, seek_backward=4, seek_passes=1, proxy_seconds=1,
                       filter_frames=24, filter_sizes=["960x540"], export_seconds=1, export_reps=1)

ALL_BENCHES = ["decode", "seek", "proxy", "filter", "export"]

# Synthetic stand-ins for camera footage. Every source: 3840x2160 23.976p,
# moving test pattern plus temporal noise, so the entropy (and thus decode
# cost per frame) is close to real camera footage at the given bitrate.
SYNTHETIC = {
    # Sony a6500 / a7 XAVC S 4K: H.264 High, Long-GOP, ~100 Mb/s, 8-bit 4:2:0.
    "h264-8bit-420-lgop": {
        # As measured on a6500 clips with ffprobe: open GOP of 12, fixed M=3 cadence
        # (I B B P B B P ..., leading B frames before every I), full-range yuvj420p.
        # b-adapt=0 keeps the B frames that x264's adaptive decision drops on noise.
        "desc": "XAVC S 4K stand-in: H.264 High L5.1, open GOP 12, M=3 (IBBP), 100 Mb/s, 8-bit 4:2:0 full range",
        "pix_fmt": "yuvj420p",
        "venc": ["-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high", "-level:v", "5.1",
                 "-b:v", "100M", "-maxrate", "100M", "-bufsize", "100M", "-g", "12", "-bf", "2",
                 "-x264-params", "nal-hrd=vbr:b-adapt=0:open-gop=1:keyint=12:min-keyint=12:scenecut=0",
                 "-color_range", "pc"],
    },
    # XAVC S 4:2:2 10-bit (a7S III / FX3): H.264 High 4:2:2, Long-GOP, ~140 Mb/s.
    "h264-10bit-422-lgop": {
        "desc": "XAVC S 4:2:2 10-bit stand-in: H.264 High 4:2:2, Long-GOP, 140 Mb/s",
        "pix_fmt": "yuv422p10le",
        "venc": ["-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high422",
                 "-b:v", "140M", "-maxrate", "140M", "-bufsize", "140M", "-g", "12", "-bf", "2"],
    },
    # XAVC S-I 4K: H.264 High 4:2:2 Intra, 10-bit, ~240-600 Mb/s.
    "h264-10bit-422-intra": {
        "desc": "XAVC S-I stand-in: H.264 High 4:2:2 all-intra, ~300 Mb/s, 10-bit",
        "pix_fmt": "yuv422p10le",
        "venc": ["-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high422",
                 "-b:v", "300M", "-maxrate", "300M", "-bufsize", "30M", "-g", "1", "-bf", "0"],
    },
    # XAVC HS 4K: HEVC Main10, Long-GOP, ~100 Mb/s, 10-bit 4:2:0. VideoToolbox is
    # used because many libx265 builds (Craft's included) are 8-bit only.
    "hevc-10bit-420-lgop": {
        "desc": "XAVC HS stand-in: HEVC Main10 Long-GOP, 100 Mb/s, 10-bit 4:2:0 (hevc_videotoolbox)",
        "pix_fmt": "p010le",
        "venc": ["-c:v", "hevc_videotoolbox", "-profile:v", "main10", "-b:v", "100M",
                 "-g", "24", "-tag:v", "hvc1"],
    },
}

# Proxy / intermediate candidates: (name, encoder, args, pix_fmt, container)
PROXY_FORMATS = [
    ("prores-proxy-vt", "prores_videotoolbox", ["-profile:v", "proxy"], "p210le", "mov"),
    ("prores-lt-vt", "prores_videotoolbox", ["-profile:v", "lt"], "p210le", "mov"),
    ("prores-proxy-ks", "prores_ks", ["-profile:v", "0", "-vendor", "apl0"], "yuv422p10le", "mov"),
    ("prores-lt-ks", "prores_ks", ["-profile:v", "1", "-vendor", "apl0"], "yuv422p10le", "mov"),
    ("h264-intra-x264", "libx264", ["-preset", "veryfast", "-crf", "20", "-g", "1", "-bf", "0"], "yuv420p", "mov"),
    ("h264-intra-vt", "h264_videotoolbox", ["-q:v", "65", "-g", "1", "-bf", "0", "-prio_speed", "1"], "nv12", "mov"),
    ("dnxhr-lb", "dnxhd", ["-profile:v", "dnxhr_lb"], "yuv422p", "mov"),
    ("mjpeg", "mjpeg", ["-q:v", "3"], "yuvj420p", "mov"),
]

# Export encoders at representative 4K delivery settings.
EXPORT_FORMATS = [
    ("h264-vt-50M", "h264_videotoolbox", ["-b:v", "50M", "-profile:v", "high"], "nv12", "mp4"),
    ("hevc-vt-8bit-40M", "hevc_videotoolbox", ["-b:v", "40M", "-profile:v", "main", "-tag:v", "hvc1"], "nv12", "mp4"),
    ("hevc-vt-10bit-40M", "hevc_videotoolbox", ["-b:v", "40M", "-profile:v", "main10", "-tag:v", "hvc1"], "p010le", "mp4"),
    ("prores-422-vt", "prores_videotoolbox", ["-profile:v", "standard"], "p210le", "mov"),
    ("prores-hq-vt", "prores_videotoolbox", ["-profile:v", "hq"], "p210le", "mov"),
    ("x264-medium-crf18", "libx264", ["-preset", "medium", "-crf", "18"], "yuv420p", "mp4"),
    ("x265-medium-crf20", "libx265", ["-preset", "medium", "-crf", "20", "-tag:v", "hvc1"], "yuv420p", "mp4"),
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def log(msg):
    print(msg, file=sys.stderr, flush=True)


def run(cmd, **kw):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)


def sh(cmd):
    try:
        return run(cmd).stdout.strip()
    except OSError:
        return ""


def percentile(sorted_values, q):
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = (len(sorted_values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def stats(values):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    q1, q3 = percentile(v, 0.25), percentile(v, 0.75)
    return {
        "n": len(v), "median": statistics.median(v), "min": v[0], "max": v[-1],
        "mean": statistics.fmean(v), "q1": q1, "q3": q3, "iqr": q3 - q1,
        "p90": percentile(v, 0.90), "samples": [round(x, 4) for x in values if x is not None],
    }


class Context:
    """Holds tool paths, settings and the path scrubber."""

    def __init__(self, args):
        self.args = args
        self.suite = SUITES[args.suite]
        self.ffmpeg = args.ffmpeg
        self.ffprobe = args.ffprobe
        self.cache = os.path.abspath(args.cache)
        self.tmp = tempfile.mkdtemp(prefix="kdl-media-bench-", dir=args.tmp)
        self.source_dir = os.path.abspath(args.source) if args.source else None
        self.reps = args.reps or self.suite["reps"]
        self.warmup = self.suite["warmup"] if args.warmup is None else args.warmup
        self.results = []
        self.aliases = {}  # real clip path -> anonymous id
        self.seekprobe = None
        self.seekprobe_error = None
        self.encoders = set()
        self.hwaccels = set()
        self.filters = set()

    def scrub(self, text):
        """Replace machine-specific paths so result files can be committed."""
        s = str(text)
        pairs = [(p, "$SOURCE/" + a) for p, a in self.aliases.items()]
        pairs += [(self.tmp, "$TMP"), (self.cache, "$CACHE")]
        if self.source_dir:
            pairs.append((self.source_dir, "$SOURCE"))
        pairs += [(self.ffmpeg, "ffmpeg"), (self.ffprobe, "ffprobe")]
        if self.seekprobe:
            pairs.append((self.seekprobe, "seekprobe"))
        pairs.append((os.path.expanduser("~"), "~"))
        for old, new in sorted(pairs, key=lambda p: -len(p[0])):
            if old:
                s = s.replace(old, new)
        return s

    def scrub_cmd(self, cmd):
        return " ".join(self.scrub(c) if " " not in c else "'" + self.scrub(c) + "'" for c in cmd)

    def add(self, rid, group, metric, unit, better, values, cmd=None, extra=None):
        st = stats(values)
        rec = {"id": rid, "group": group, "metric": metric, "unit": unit, "better": better,
               "stats": st, "loadavg_1m": round(os.getloadavg()[0], 2)}
        if cmd:
            rec["cmd"] = self.scrub_cmd(cmd)
        if extra:
            rec["extra"] = json.loads(self.scrub(json.dumps(extra)))
        if st is None:
            rec["skipped"] = True
        self.results.append(rec)
        if st:
            log(f"  {rid} {metric}: median {st['median']:.2f} {unit} (min {st['min']:.2f}, IQR {st['iqr']:.2f}, n={st['n']})")
        return rec

    def skip(self, rid, group, reason):
        self.results.append({"id": rid, "group": group, "skipped": True, "reason": self.scrub(reason)})
        log(f"  {rid}: skipped ({reason})")


def find_tool(name, explicit):
    for origin, given in (("--" + name, explicit), ("$BENCH_" + name.upper(), os.environ.get("BENCH_" + name.upper()))):
        if given:
            path = given if os.path.sep in given else (shutil.which(given) or given)
            path = os.path.abspath(path)
            if not (os.path.isfile(path) and os.access(path, os.X_OK)):
                sys.exit(f"{name} given by {origin} is not an executable file: {given}")
            return path
    # Prefer the editor's own dependency tree (KDE Craft), then PATH.
    for root in (os.environ.get("CRAFTROOT"), os.path.expanduser("~/CraftRoot")):
        if root and os.access(os.path.join(root, "bin", name), os.X_OK):
            return os.path.join(root, "bin", name)
    found = shutil.which(name)
    if not found:
        sys.exit(f"{name} not found: pass --{name}")
    return found


def ffmpeg_caps(ctx):
    ctx.encoders = set(re.findall(r"^ V\S*\s+(\S+)", sh([ctx.ffmpeg, "-hide_banner", "-encoders"]), re.M))
    ctx.hwaccels = set(sh([ctx.ffmpeg, "-hide_banner", "-hwaccels"]).split()[3:])
    ctx.filters = set(re.findall(r"^ \S+\s+(\S+)\s+\S+->", sh([ctx.ffmpeg, "-hide_banner", "-filters"]), re.M))


def probe(ctx, path):
    out = run([ctx.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=codec_name,codec_tag_string,profile,pix_fmt,color_range,width,height,avg_frame_rate,bit_rate,nb_frames:format=duration,bit_rate,size",
               "-of", "json", path]).stdout
    try:
        j = json.loads(out)
    except ValueError:
        return {}
    s = (j.get("streams") or [{}])[0]
    f = j.get("format", {})
    num, _, den = (s.get("avg_frame_rate") or "0/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 0
    return {
        "codec": s.get("codec_name"), "codec_tag": s.get("codec_tag_string"), "profile": s.get("profile"),
        "pix_fmt": s.get("pix_fmt"),
        "color_range": s.get("color_range"),
        "width": s.get("width"), "height": s.get("height"), "fps": round(fps, 4),
        "duration_s": float(f.get("duration", 0) or 0),
        "bit_rate_mbps": round(float(f.get("bit_rate", 0) or 0) / 1e6, 2),
        "size_bytes": int(f.get("size", 0) or 0),
    }


def gop_structure(ctx, path, seconds=2.0):
    """Picture types of the first `seconds` in presentation order (e.g. 'BBIBBPBBP...'),
    the GOP lengths and whether the GOPs look open, so synthetic and real sources can
    be compared."""
    out = run([ctx.ffprobe, "-v", "error", "-select_streams", "v:0", "-read_intervals", f"%+{seconds}",
               "-show_entries", "frame=pict_type,key_frame", "-of", "json", path]).stdout
    try:
        frames = [(f.get("key_frame") == 1, (f.get("pict_type") or "?")[0]) for f in json.loads(out).get("frames", [])]
    except ValueError:
        frames = []
    if not frames:
        return {}
    # Heuristic: in an open GOP the I frame is preceded in display order by the B
    # frames that reference it (a6500: "BBIBBP..."); a closed GOP ends on a P frame.
    seq = "".join(t for _, t in frames)
    keys = [i for i, (k, _) in enumerate(frames) if k]
    gops = [b - a for a, b in zip(keys, keys[1:])]
    open_gop = any(i >= 1 and seq[i - 1] == "B" for i in keys[1:])
    return {"pict_types_first_s": seq, "gop_lengths": sorted(set(gops)), "open_gop": open_gop,
            "b_frames": seq.count("B"), "p_frames": seq.count("P")}


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

def sysctl(name):
    return sh(["sysctl", "-n", name])


def capture_env(ctx):
    ncpu = os.cpu_count() or 1
    batt = sh(["pmset", "-g", "batt"])
    m = re.search(r"drawing from '([^']+)'", batt)
    pm = sh(["pmset", "-g"])
    lpm = re.search(r"^\s*(lowpowermode|powermode)\s+(\d+)", pm, re.M)
    therm = sh(["pmset", "-g", "therm"])
    thermal = "nominal" if ("No thermal warning level has been recorded" in therm or not therm) else therm
    speed = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", therm)
    if speed and int(speed.group(1)) < 100:
        thermal = f"cpu_speed_limit={speed.group(1)}"
    ffv = sh([ctx.ffmpeg, "-hide_banner", "-version"]).splitlines()
    return {
        "hw_model": sysctl("hw.model"),
        "chip": sysctl("machdep.cpu.brand_string"),
        "cores_physical": int(sysctl("hw.physicalcpu") or 0),
        "cores_logical": ncpu,
        "cores_performance": int(sysctl("hw.perflevel0.physicalcpu") or 0),
        "cores_efficiency": int(sysctl("hw.perflevel1.physicalcpu") or 0),
        "memory_gb": round(int(sysctl("hw.memsize") or 0) / 2**30, 1),
        "macos": sh(["sw_vers", "-productVersion"]) + " (" + sh(["sw_vers", "-buildVersion"]) + ")",
        "python": platform.python_version(),
        "ffmpeg_version": ffv[0] if ffv else "",
        "ffmpeg_libs": [l.strip() for l in ffv if l.strip().startswith("libav")],
        "power_source": m.group(1) if m else "unknown",
        "low_power_mode": (lpm.group(1) + "=" + lpm.group(2)) if lpm else "unknown",
        "low_power_active": bool(lpm and lpm.group(1) == "lowpowermode" and lpm.group(2) == "1"),
        "thermal": thermal,
    }


def busy_threshold(ncpu):
    # A quiet Mac idles well below 1.0. Above this the numbers are provisional.
    return max(2.0, 0.15 * ncpu)


# ---------------------------------------------------------------------------
# Synthetic sources and LUT
# ---------------------------------------------------------------------------

def synthetic_source(ctx, key, seconds):
    spec = SYNTHETIC[key]
    enc = spec["venc"][1]
    if enc not in ctx.encoders:
        return None, f"encoder {enc} not available"
    sig = hashlib.sha1(json.dumps([spec, seconds, 2]).encode()).hexdigest()[:8]
    path = os.path.join(ctx.cache, "sources", f"{key}-{seconds}s-{sig}.mov")
    if os.path.exists(path):
        return path, None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # testsrc2 moves; temporal noise (like sensor noise in S-Log3 shadows)
    # defeats inter prediction the way real footage does.
    vf = f"noise=alls=14:allf=t+u,format={spec['pix_fmt']}"
    cmd = [ctx.ffmpeg, "-hide_banner", "-v", "error", "-y", "-f", "lavfi",
           "-i", f"testsrc2=s=3840x2160:r=24000/1001:d={seconds}", "-vf", vf] + spec["venc"] + \
          ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-an", path + ".part.mov"]
    log(f"generating synthetic source {key} ({seconds} s) ...")
    t = time.monotonic()
    r = run(cmd)
    if r.returncode != 0:
        return None, "generation failed: " + r.stderr[-400:]
    os.replace(path + ".part.mov", path)
    log(f"  done in {time.monotonic() - t:.1f} s")
    return path, None


def lut_file(ctx):
    """A 33-point .cube with a non-trivial, smooth transform (log-to-display-like curve
    plus a hue twist), so every lookup lands between lattice points."""
    path = os.path.join(ctx.cache, "lut33.cube")
    if os.path.exists(path):
        return path
    os.makedirs(ctx.cache, exist_ok=True)
    n = 33
    lines = ["TITLE \"kdenlive-bench synthetic grade\"", f"LUT_3D_SIZE {n}"]
    def curve(x):
        return max(0.0, min(1.0, (1.0 / (1.0 + 2.71828 ** (-7.0 * (x - 0.45))) - 0.04) * 1.08))
    for b in range(n):
        for g in range(n):
            for r in range(n):
                R, G, B = r / (n - 1), g / (n - 1), b / (n - 1)
                R2, G2, B2 = curve(0.9 * R + 0.1 * G), curve(0.05 * R + 0.9 * G + 0.05 * B), curve(0.1 * G + 0.9 * B)
                lines.append(f"{R2:.6f} {G2:.6f} {B2:.6f}")
    with open(path + ".part", "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(path + ".part", path)
    return path


# ---------------------------------------------------------------------------
# ffmpeg timing
# ---------------------------------------------------------------------------

def timed_ffmpeg(ctx, args):
    """Run ffmpeg with -benchmark; return (rtime seconds, frames, cmd, wall seconds of the process).

    What rtime covers (checked in fftools/ffmpeg.c, ffmpeg_demux.c, ffmpeg_dec.c and
    ffmpeg_enc.c of FFmpeg 7.x and 8.0): main() takes the start timestamp after
    ffmpeg_parse_options(), which opens and probes every input and opens every
    decoder (ist_use -> dec_init -> avcodec_open2, including creating the
    hardware device). Encoders are opened lazily on their first frame inside
    transcode(). So rtime EXCLUDES process start-up, container probing and
    decoder open, and INCLUDES the VideoToolbox decode session creation (made in
    get_format on the first packet), filter graph set-up, encoder open and the
    first frame. See TIMING_NOTE."""
    cmd = [ctx.ffmpeg, "-hide_banner", "-nostdin", "-benchmark", "-nostats", "-progress", "pipe:1"] + args
    t = time.monotonic()
    r = run(cmd)
    wall = time.monotonic() - t
    if r.returncode != 0:
        if r.returncode < 0:
            try:
                why = "killed by signal " + signal.Signals(-r.returncode).name
            except ValueError:
                why = f"killed by signal {-r.returncode}"
        else:
            why = f"exit status {r.returncode}"
        lines = [l for l in r.stderr.strip().splitlines() if l.strip()]
        # Errors are printed last, but x264/x265 print their statistics after them;
        # keep the lines that look like errors, else the tail.
        errs = [l for l in lines if re.search(r"error|invalid|unrecognized|not found|failed|cannot|unknown", l, re.I)]
        raise RuntimeError(f"ffmpeg {why}: " + " | ".join((errs or lines)[-4:])[-500:])
    frames = [int(x) for x in re.findall(r"^frame=(\d+)", r.stdout, re.M)]
    m = re.search(r"rtime=([\d.]+)s", r.stderr)
    rtime = float(m.group(1)) if m else wall
    return rtime, (frames[-1] if frames else 0), cmd, wall


TIMING_NOTE = ("ffmpeg -benchmark rtime: excludes process start-up, input probing and decoder open (done "
               "during option parsing); includes the VideoToolbox session creation, filter set-up, encoder open "
               "and the first frame")


# Shortest run that ffmpeg -benchmark timings may rest on: below this a run of a
# few milliseconds quantises (72 frames / 0.036 s = exactly 2000 fps).
MIN_RUN_S = 1.0


def calibrate(run_k, k, max_k=1000):
    """Grow the integer work parameter k (loops, frames) until run_k(k) takes at least
    MIN_RUN_S seconds. Returns (k, seconds of the last run). The calibration runs
    also serve as the warm-up."""
    t = run_k(k)
    while t < MIN_RUN_S and k < max_k:
        k = min(max_k, max(k + 1, int(k * MIN_RUN_S * 1.3 / max(t, 1e-3)) + 1))
        t = run_k(k)
    return k, t


def repeat(ctx, fn, reps=None, warmup=None):
    reps = reps or ctx.reps
    warmup = ctx.warmup if warmup is None else warmup
    out = []
    for i in range(warmup + reps):
        try:
            res = fn()
        except RuntimeError:
            res = fn()  # one retry for transient failures (e.g. a job killed on a busy machine)
        if i >= warmup:
            out.append(res)
    return out


# ---------------------------------------------------------------------------
# (a) Decode throughput
# ---------------------------------------------------------------------------

DECODE_MODES = [
    ("sw", []),
    ("vt-readback", ["-hwaccel", "videotoolbox"]),
    ("vt-noreadback", ["-hwaccel", "videotoolbox", "-hwaccel_output_format", "videotoolbox_vld"]),
]


def vt_check(ctx, path):
    """Does VideoToolbox really decode this source? ffmpeg falls back to software
    without failing, so a 'vt' throughput could silently be a software number.
    Returns (hw_active: True/False/None, detail)."""
    if ctx.seekprobe:
        try:
            op, _, _ = run_seekprobe(ctx, path, [], True, 0, warmup=0)
            return bool(op.get("hw_active")), {"via": "seekprobe", "decoder": op.get("decoder"),
                                               "sw_pix_fmt": op.get("sw_pix_fmt"), "hw_refused": op.get("hw_refused")}
        except RuntimeError as e:
            return False, {"via": "seekprobe", "error": str(e)[-200:]}
    # Without seekprobe: keep the frames on the GPU and download them explicitly;
    # hwdownload fails on a software frame, so success means VT decoded.
    r = run([ctx.ffmpeg, "-v", "error", "-hwaccel", "videotoolbox", "-hwaccel_output_format", "videotoolbox_vld",
             "-i", path, "-map", "0:v:0", "-an", "-frames:v", "3", "-vf", "hwdownload", "-f", "null", "-"])
    if r.returncode == 0:
        return True, {"via": "ffmpeg hwdownload"}
    return None, {"via": "ffmpeg hwdownload", "error": r.stderr.strip()[-200:]}


def bench_decode(ctx, src_id, path, info, seconds):
    hw_active, hw_detail = (None, {})
    if "videotoolbox" in ctx.hwaccels:
        hw_active, hw_detail = vt_check(ctx, path)
        log(f"  VideoToolbox decodes {src_id}: {hw_active}")
    for mode, hw in DECODE_MODES:
        if hw and "videotoolbox" not in ctx.hwaccels:
            ctx.skip(f"decode/{src_id}/{mode}", "decode", "no videotoolbox hwaccel")
            continue
        if hw and hw_active is False:
            ctx.skip(f"decode/{src_id}/{mode}", "decode",
                     "VideoToolbox does not decode this source (ffmpeg would fall back to software): "
                     + json.dumps(hw_detail))
            continue
        args = hw + ["-t", str(seconds), "-i", path, "-map", "0:v:0", "-an", "-f", "null", "-"]
        # vt-readback: with -hwaccel and no -hwaccel_output_format ffmpeg copies every
        # decoded frame into system memory (what MLT does today).
        try:
            samples = repeat(ctx, lambda: timed_ffmpeg(ctx, args))
        except RuntimeError as e:
            ctx.skip(f"decode/{src_id}/{mode}", "decode", str(e))
            continue
        fps = [f / t for t, f, _, _ in samples if t > 0]
        frames = samples[0][1]
        extra = {"frames": frames, "source": info, "method": TIMING_NOTE}
        if hw:
            # None = could not be verified (no seekprobe and the hwdownload check failed).
            extra["hw_active"] = hw_active
            extra["hw_check"] = hw_detail
        rec = ctx.add(f"decode/{src_id}/{mode}", "decode", "fps", "fps", "higher", fps, samples[0][2], extra)
        if hw and hw_active is None:
            rec["suspect"] = "VideoToolbox use not verified"


# ---------------------------------------------------------------------------
# (b) Seek latency (in-process via seekprobe)
# ---------------------------------------------------------------------------

def build_seekprobe(ctx):
    src = os.path.join(HERE, "seekprobe.c")
    prefix = ctx.args.ffmpeg_prefix or os.path.dirname(os.path.dirname(os.path.realpath(ctx.ffmpeg)))
    if not os.path.exists(os.path.join(prefix, "include", "libavcodec", "avcodec.h")):
        ctx.seekprobe_error = "no FFmpeg headers under ffmpeg prefix; pass --ffmpeg-prefix"
        return
    with open(src, "rb") as f:
        sig = hashlib.sha1(f.read() + prefix.encode()).hexdigest()[:10]
    out = os.path.join(ctx.cache, "bin", f"seekprobe-{sig}")
    if os.access(out, os.X_OK):
        ctx.seekprobe = out
        return
    os.makedirs(os.path.dirname(out), exist_ok=True)
    sdk = sh(["xcrun", "--sdk", "macosx", "--show-sdk-path"])
    compilers = []
    if sdk:
        # Pin the SDK: mixed Xcode / Command Line Tools installs otherwise pick an
        # SDK the linker cannot read.
        compilers.append(["xcrun", "--sdk", "macosx", "clang", "-isysroot", sdk])
    compilers.append(["cc"])
    errors = []
    for cc in compilers:
        cmd = cc + ["-O2", "-o", out, src, f"-I{prefix}/include", f"-L{prefix}/lib", f"-Wl,-rpath,{prefix}/lib",
                    "-lavformat", "-lavcodec", "-lavutil"]
        env = dict(os.environ, SDKROOT=sdk) if sdk else None
        r = run(cmd, env=env)
        if r.returncode == 0:
            ctx.seekprobe = out
            return
        errors.append(r.stderr[-300:])
    ctx.seekprobe_error = "seekprobe build failed: " + " | ".join(errors)


def run_seekprobe(ctx, path, targets, hw, passes, warmup=3, readback=True, threads=None):
    try:
        return _run_seekprobe(ctx, path, targets, hw, passes, warmup, readback, threads)
    except RuntimeError:
        # One retry: VideoToolbox session creation can fail transiently on a busy machine.
        return _run_seekprobe(ctx, path, targets, hw, passes, warmup, readback, threads)


def _run_seekprobe(ctx, path, targets, hw, passes, warmup, readback, threads):
    cmd = [ctx.seekprobe]
    if threads is not None:
        cmd += ["--threads", str(threads)]
    if hw:
        cmd += ["--hwaccel", "videotoolbox"]
        if not readback:
            cmd += ["--no-readback"]
    cmd += ["--targets", ",".join(f"{t:.6f}" for t in targets), "--passes", str(passes),
            "--warmup", str(warmup), path]
    r = run(cmd)
    recs = [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")]
    if r.returncode != 0 or not recs or recs[0].get("type") != "open":
        raise RuntimeError((recs[-1] if recs else {}).get("detail") or r.stderr[-300:] or "seekprobe failed")
    return recs[0], [x for x in recs[1:] if x.get("type") == "seek" and x["pass"] >= 1], cmd


# A case whose seeks land on the wrong frame more often than this is skipped.
MAX_BAD_SEEK_FRACTION = 0.05


def check_seeks(seeks, fps):
    """Split seeks into valid ones and ones that delivered the wrong frame or hit EOF.

    seekprobe delivers the first frame with pts >= target - half a frame, so a correct
    seek lands within [target - 1/2 frame, target + 1 frame). seekprobe also sets
    eof when it had to drain the decoder at the end of the file; that only makes a
    seek invalid when the delivered frame is not the requested one (it then is the
    last frame of the file), so the pts test covers it."""
    tol = 1.0 / (fps or 24) + 1e-3
    good, bad = [], []
    for s in seeks:
        pts = s.get("pts_s", -1.0)
        if pts < 0 or abs(pts - s["target_s"]) > tol:
            bad.append(s)
        else:
            good.append(s)
    return good, bad


def record_seeks(ctx, rid, group, metric, seeks, fps, cmd, extra):
    """ctx.add for seek latencies, excluding wrong-frame / EOF seeks; skips the case
    when more than MAX_BAD_SEEK_FRACTION of them are wrong."""
    good, bad = check_seeks(seeks, fps)
    extra = dict(extra, seeks=len(seeks), bad_seeks=len(bad))
    if bad:
        extra["bad_seek_examples"] = [{k: b.get(k) for k in ("target_s", "pts_s", "eof")} for b in bad[:5]]
    if not seeks or len(bad) > MAX_BAD_SEEK_FRACTION * len(seeks):
        ctx.skip(rid if metric == "latency_ms" else f"{rid}/{metric}", group,
                 f"{len(bad)} of {len(seeks)} seeks delivered the wrong frame or hit EOF: "
                 + json.dumps(extra.get("bad_seek_examples", [])))
        return None
    return ctx.add(rid, group, metric, "ms", "lower", [s["latency_ms"] for s in good], cmd, extra)


def seek_targets(info, n_random, n_back):
    dur = info.get("duration_s") or 0
    fps = info.get("fps") or 24
    rng = random.Random(20261204)
    hi = max(0.1, dur - 1.0)
    rnd = [round(rng.uniform(0.0, hi), 4) for _ in range(n_random)]
    # Scrubbing backwards: one frame at a time from 60 % of the clip (or from the
    # end of a short clip), the worst case for Long-GOP decoding.
    start = min(dur * 0.6 + n_back / fps, max(0.0, dur - 2.0 / fps))
    back = [round(start - i / fps, 6) for i in range(n_back) if start - i / fps >= 0]
    return {"random": rnd, "backward-1f": back}


# Seek modes: decoder threads 0 = automatic (frame threading, what MLT gets by
# default). Frame threading holds back ~thread_count packets after every flush,
# which adds that many frames of latency to each seek; the "-1thread" modes show
# the latency without it.
SEEK_MODES = {"sw": (False, None), "vt": (True, None), "sw-1thread": (False, 1), "vt-1thread": (True, 1)}


def bench_seek(ctx, src_id, path, info, modes=tuple(SEEK_MODES), prefix="seek"):
    if not ctx.seekprobe:
        bench_seek_fallback(ctx, src_id, path, info, prefix)
        return
    tg = seek_targets(info, ctx.suite["seek_random"], ctx.suite["seek_backward"])
    for mode in modes:
        hw, threads = SEEK_MODES[mode]
        if hw and "videotoolbox" not in ctx.hwaccels:
            continue
        opens = []
        for pattern, targets in tg.items():
            rid = f"{prefix}/{src_id}/{pattern}/{mode}"
            try:
                op, seeks, cmd = run_seekprobe(ctx, path, targets, hw, ctx.suite["seek_passes"], threads=threads)
            except RuntimeError as e:
                ctx.skip(rid, "seek", str(e))
                continue
            opens.append(op)
            if not seeks:
                ctx.skip(rid, "seek", "seekprobe reported no seeks")
                continue
            record_seeks(ctx, rid, "seek", "latency_ms", seeks, info.get("fps"), cmd,
                         {"open": op, "frames_decoded_median": statistics.median([s["frames"] for s in seeks]),
                          "packets_sent_median": statistics.median([s["packets"] for s in seeks]),
                          "decode_errors": sum(s.get("errors", 0) for s in seeks),
                          "hw_frames": sum(s["hw"] for s in seeks),
                          "method": "seekprobe: one process, one decoder; av_seek_frame(BACKWARD) to target - preseek (2 s when the codec has B frames, as MLT's avformat producer) + flush + decode to target (+readback); seeks that deliver the wrong frame are excluded; open and first frame reported separately"})
        # Open-to-first-frame: one sample per seekprobe process; top up with
        # open-only runs so the metric has as many samples as the other cases.
        for _ in range(max(0, ctx.reps - len(opens))):
            try:
                opens.append(run_seekprobe(ctx, path, [], hw, 0, warmup=0, threads=threads)[0])
            except RuntimeError:
                break
        if opens:
            ctx.add(f"{prefix}/{src_id}/open/{mode}", "seek", "open_to_first_frame_ms", "ms", "lower",
                    [o["total_ms"] for o in opens], None,
                    {"open_ms": [o["open_ms"] for o in opens], "decoder_init_ms": [o["decoder_init_ms"] for o in opens],
                     "first_frame_ms": [o["first_frame_ms"] for o in opens],
                     "hw_active": [o["hw_active"] for o in opens],
                     "note": "the first sample may include a cold file cache"})


def bench_seek_fallback(ctx, src_id, path, info, prefix):
    """Without a compiler: one ffmpeg process per seek, minus the median cost of a
    process that decodes the very first frame. Coarser; flagged in 'method'."""
    tg = seek_targets(info, min(8, ctx.suite["seek_random"]), 0)["random"]
    def one(t):
        a = time.monotonic()
        run([ctx.ffmpeg, "-v", "error", "-ss", str(t), "-i", path, "-frames:v", "1", "-f", "null", "-"])
        return (time.monotonic() - a) * 1000
    base = statistics.median([one(0) for _ in range(3)])
    lat = [max(0.0, one(t) - base) for t in tg]
    ctx.add(f"{prefix}/{src_id}/random/sw-process", "seek", "latency_ms", "ms", "lower", lat,
            [ctx.ffmpeg, "-ss", "T", "-i", path, "-frames:v", "1", "-f", "null", "-"],
            {"method": "fallback: per-process ffmpeg -ss minus a seek-to-0 baseline", "reason": ctx.seekprobe_error})


# ---------------------------------------------------------------------------
# (c) Proxy / intermediate matrix
# ---------------------------------------------------------------------------

def bench_proxy(ctx, src_id, path, info):
    seconds = ctx.suite["proxy_seconds"]
    for size in ctx.suite["proxy_sizes"]:
        w, h = size.split("x")
        for name, enc, eargs, pix, cont in PROXY_FORMATS:
            rid = f"proxy/{src_id}/{name}/{size}"
            if enc not in ctx.encoders:
                ctx.skip(rid, "proxy", f"encoder {enc} not available")
                continue
            out = os.path.join(ctx.tmp, f"proxy-{name}-{size}.{cont}")
            args = ["-y", "-t", str(seconds), "-i", path, "-map", "0:v:0", "-an",
                    "-vf", f"scale={w}:{h}:flags=bicubic,format={pix}", "-c:v", enc] + eargs + [out]
            try:
                samples = repeat(ctx, lambda: timed_ffmpeg(ctx, args), reps=max(2, ctx.reps - 1))
            except RuntimeError as e:
                ctx.skip(rid, "proxy", str(e))
                continue
            pinfo = probe(ctx, out)
            frames = samples[0][1]
            ctx.add(rid, "proxy", "encode_fps", "fps", "higher", [f / t for t, f, _, _ in samples], samples[0][2],
                    {"includes": "decode of the 4K source + scale + encode", "frames": frames, "output": pinfo})
            dur = pinfo.get("duration_s") or seconds
            ctx.add(rid, "proxy", "bytes_per_s_of_footage", "MB/s", "info",
                    [pinfo.get("size_bytes", 0) / dur / 1e6], None)
            # A few seconds of a small proxy decode in milliseconds; loop the file so
            # that every run lasts at least MIN_RUN_S and the timing does not quantise.
            try:
                loops, _ = calibrate(lambda k: timed_ffmpeg(ctx, ["-stream_loop", str(k - 1), "-i", out, "-an",
                                                                  "-f", "null", "-"])[0], 1)
                dargs = ["-stream_loop", str(loops - 1), "-i", out, "-an", "-f", "null", "-"]
                ds = repeat(ctx, lambda: timed_ffmpeg(ctx, dargs), warmup=0)
            except RuntimeError as e:
                ctx.skip(rid + "/decode", "proxy", str(e))
            else:
                ctx.add(rid, "proxy", "decode_fps_sw", "fps", "higher", [f / t for t, f, _, _ in ds], ds[0][2],
                        {"loops": loops, "frames": ds[0][1], "method": TIMING_NOTE})
            modes = ("sw", "vt") if ctx.suite["proxy_seek_hw"] else ("sw",)
            if ctx.seekprobe:
                tg = seek_targets(pinfo, ctx.suite["seek_random"], 0)["random"]
                for mode in modes:
                    try:
                        op, seeks, cmd = run_seekprobe(ctx, out, tg, mode == "vt", ctx.suite["seek_passes"])
                    except RuntimeError as e:
                        ctx.skip(rid + f"/seek-{mode}", "proxy", str(e))
                        continue
                    record_seeks(ctx, rid, "proxy", f"seek_random_ms_{mode}", seeks, pinfo.get("fps"), cmd,
                                 {"hw_active": op["hw_active"]})
            os.remove(out)


# ---------------------------------------------------------------------------
# (d) Filter cost
# ---------------------------------------------------------------------------

def filter_cases(lut, size):
    w, h = (int(x) for x in size.split("x"))
    lut_e = lut.replace(":", "\\:")
    d = {
        # Pixel-format conversions on the grade path (8-bit 4:2:0 camera -> RGB for LUT / display).
        "pixfmt-yuv420p-to-rgb24": ("yuv420p", "format=rgb24"),
        # The a6500 records full-range yuvj420p; swscale takes a different path for it.
        "pixfmt-yuvj420p-to-rgb24": ("yuvj420p", "format=rgb24"),
        "pixfmt-yuv420p-to-rgba64": ("yuv420p", "format=rgba64le"),
        "pixfmt-yuv420p-to-yuv422p10": ("yuv420p", "format=yuv422p10le"),
        "pixfmt-yuv422p10-to-rgb48": ("yuv422p10le", "format=rgb48le"),
        "pixfmt-yuv420p-to-nv12": ("yuv420p", "format=nv12"),
        # 33-point 3D LUT, tetrahedral, on 8-bit and 16-bit RGB (measured net of the conversion).
        "lut3d-tetra-rgb24": ("rgb24", f"lut3d=file={lut_e}:interp=tetrahedral"),
        "lut3d-tetra-rgb48": ("rgb48le", f"lut3d=file={lut_e}:interp=tetrahedral"),
        "lut3d-trilinear-rgb24": ("rgb24", f"lut3d=file={lut_e}:interp=trilinear"),
    }
    if size == "3840x2160":
        d.update({
            "scale-4k-to-1080-bicubic": ("yuv420p", "scale=1920:1080:flags=bicubic"),
            "scale-4k-to-540-bilinear": ("yuv420p", "scale=960:540:flags=bilinear"),
            "scale-4k-to-540-fastbilinear": ("yuv420p", "scale=960:540:flags=fast_bilinear"),
            # 1.6x anamorphic de-squeeze for display: keep width, divide height.
            "desqueeze-1.6x-full": ("yuv420p", f"scale={w}:{int(round(h / 1.6 / 2) * 2)}:flags=bicubic"),
            "desqueeze-1.6x-to-preview": ("yuv420p", "scale=1536:540:flags=bilinear"),
            "zscale-4k-to-1080-spline36": ("yuv420p", "zscale=w=1920:h=1080:filter=spline36"),
        })
    return d


def still_frame(ctx, src_path, size, pix_fmt):
    """First frame of the source at the test size and pixel format, as a one-frame raw file."""
    out = os.path.join(ctx.cache, "frames", f"{os.path.basename(src_path)}-{size}-{pix_fmt}.nut")
    if not os.path.exists(out):
        os.makedirs(os.path.dirname(out), exist_ok=True)
        w, h = size.split("x")
        r = run([ctx.ffmpeg, "-v", "error", "-y", "-i", src_path, "-frames:v", "1", "-an",
                 "-vf", f"scale={w}:{h}:flags=bicubic,format={pix_fmt}", "-c:v", "rawvideo", out + ".part.nut"])
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-300:])
        os.replace(out + ".part.nut", out)
    return out


def bench_filter(ctx, src_path):
    lut = lut_file(ctx)
    n0 = ctx.suite["filter_frames"]
    for size in ctx.suite["filter_sizes"]:
        def one(frame, flt, n):
            # One raw frame looped n times from memory; no decode in the loop.
            vf = f"loop=loop={n - 1}:size=1:start=0" + ("," + flt if flt else "")
            t, frames, cmd, _ = timed_ffmpeg(ctx, ["-i", frame, "-an", "-vf", vf, "-f", "null", "-"])
            if frames != n:
                raise RuntimeError(f"expected {n} frames, got {frames}")
            return t, cmd
        for name, (pre, flt) in filter_cases(lut, size).items():
            rid = f"filter/{size}/{name}"
            fname = flt.split("=")[0]
            if fname not in ctx.filters:
                ctx.skip(rid, "filter", f"filter {fname} not available")
                continue
            try:
                frame = still_frame(ctx, src_path, size, pre)
                # Enough frames that the filtered run lasts MIN_RUN_S (also the warm-up).
                n, _ = calibrate(lambda k: one(frame, flt, k)[0], n0, max_k=20000)
                # Interleave runs without and with the filter and difference each
                # pair, so that load changes during the case hit both halves alike.
                per_frame, base, cmd = [], [], None
                for _ in range(ctx.reps):
                    tb, _ = one(frame, "", n)
                    tf, cmd = one(frame, flt, n)
                    base.append(tb)
                    per_frame.append((tf - tb) * 1000.0 / n)
            except RuntimeError as e:
                ctx.skip(rid, "filter", str(e))
                continue
            rec = ctx.add(rid, "filter", "ms_per_frame", "ms", "lower", [max(0.0, x) for x in per_frame], cmd,
                          {"frames": n, "baseline_s": [round(x, 4) for x in base], "input_pix_fmt": pre,
                           "raw_pair_differences_ms": [round(x, 4) for x in per_frame],
                           "method": "per interleaved pair: (run with filter - run without) / frames; one raw frame "
                                     "looped in memory; frames chosen so the filtered run lasts >= 1 s; default "
                                     "filter threading"})
            if rec and rec["stats"] and min(per_frame) < 0:
                rec["suspect"] = "a run without the filter was slower than the run with it (noise)"


# ---------------------------------------------------------------------------
# (e) Export encoders
# ---------------------------------------------------------------------------

def bench_export(ctx, src_id, path):
    seconds = ctx.suite["export_seconds"]
    for name, enc, eargs, pix, cont in EXPORT_FORMATS:
        rid = f"export/{src_id}/{name}"
        if enc not in ctx.encoders:
            ctx.skip(rid, "export", f"encoder {enc} not available")
            continue
        out = os.path.join(ctx.tmp, f"export-{name}.{cont}")
        args = ["-y", "-t", str(seconds), "-i", path, "-map", "0:v:0", "-an", "-vf", f"format={pix}",
                "-c:v", enc] + eargs + [out]
        try:
            s = repeat(ctx, lambda: timed_ffmpeg(ctx, args), reps=ctx.suite["export_reps"])
        except RuntimeError as e:
            ctx.skip(rid, "export", str(e))
            continue
        info = probe(ctx, out)
        rec = ctx.add(rid, "export", "fps", "fps", "higher", [f / t for t, f, _, _ in s], s[0][2],
                      {"includes": "decode of the 4K source + pixel format conversion + encode", "output": info})
        # hevc-hvc1-tag: Apple players only open HEVC in mp4/mov when tagged hvc1 (not hev1)
        if rec and info.get("codec") == "hevc" and cont in ("mp4", "mov") and info.get("codec_tag") != "hvc1":
            rec["suspect"] = f"HEVC written with tag {info.get('codec_tag')}, expected hvc1"
            log(f"  WARNING {rid}: {rec['suspect']}")
        ctx.add(rid, "export", "bitrate_mbps", "Mb/s", "info", [info.get("bit_rate_mbps", 0)], None)
        os.remove(out)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def collect_sources(ctx):
    srcs = []
    if ctx.source_dir:
        files = sorted(f for f in os.listdir(ctx.source_dir)
                       if f.lower().endswith((".mp4", ".mov", ".mxf", ".mts", ".m4v")) and not f.startswith("."))
        if ctx.args.source_files:
            wanted = set(ctx.args.source_files.split(","))
            files = [f for f in files if f in wanted]
        files = files[: ctx.args.max_sources]
        for i, f in enumerate(files, 1):
            p = os.path.join(ctx.source_dir, f)
            info = probe(ctx, p)
            info["gop"] = gop_structure(ctx, p)
            # Real clips are private: results carry only an anonymous id and technical properties.
            ctx.aliases[p] = f"real-{i}"
            srcs.append((f"real-{i}", p, info))
    else:
        keys = ctx.args.synthetic.split(",") if ctx.args.synthetic else ctx.suite["synthetic"]
        for key in keys:
            p, err = synthetic_source(ctx, key, ctx.suite["synthetic_seconds"])
            if not p:
                ctx.skip(f"source/{key}", "source", err)
                continue
            info = probe(ctx, p)
            info["gop"] = gop_structure(ctx, p)
            info["desc"] = SYNTHETIC[key]["desc"]
            srcs.append((key, p, info))
    return srcs


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--suite", choices=SUITES, default="quick")
    ap.add_argument("--bench", default=",".join(ALL_BENCHES), help="comma list of: " + ",".join(ALL_BENCHES))
    ap.add_argument("--source", help="directory with real clips to benchmark instead of synthetic sources")
    ap.add_argument("--source-files", help="comma list of file names inside --source")
    ap.add_argument("--max-sources", type=int, default=3)
    ap.add_argument("--synthetic", help="comma list of synthetic sources: " + ",".join(SYNTHETIC))
    ap.add_argument("--ffmpeg"), ap.add_argument("--ffprobe")
    ap.add_argument("--ffmpeg-prefix", help="FFmpeg install prefix with include/ and lib/ for seekprobe")
    ap.add_argument("--reps", type=int), ap.add_argument("--warmup", type=int)
    ap.add_argument("--cache", default=os.environ.get("KDL_BENCH_CACHE", DEFAULT_CACHE))
    ap.add_argument("--tmp", default=None, help="scratch directory for transcodes (default: system temp)")
    ap.add_argument("--out", help="result JSON path (default: results/<timestamp>-<suite>-<kind>.json)")
    ap.add_argument("--label", default="", help="free-text label stored in the result (e.g. a commit)")
    args = ap.parse_args()
    args.ffmpeg = find_tool("ffmpeg", args.ffmpeg)
    args.ffprobe = find_tool("ffprobe", args.ffprobe or (os.path.join(os.path.dirname(args.ffmpeg), "ffprobe")
                                                         if os.path.exists(os.path.join(os.path.dirname(args.ffmpeg), "ffprobe")) else None))
    ctx = Context(args)
    benches = [b for b in args.bench.split(",") if b]
    ffmpeg_caps(ctx)
    load_start = os.getloadavg()
    started = datetime.datetime.now(datetime.timezone.utc)
    env = capture_env(ctx)
    log(f"ffmpeg: {env['ffmpeg_version']}; load {load_start[0]:.2f}; power {env['power_source']}")
    if "seek" in benches or "proxy" in benches or "decode" in benches:
        build_seekprobe(ctx)
        if ctx.seekprobe_error:
            log("seekprobe unavailable: " + ctx.seekprobe_error)
    t0 = time.monotonic()
    try:
        sources = collect_sources(ctx)
        for sid, path, info in sources:
            log(f"source {sid}: {info.get('codec')} {info.get('profile')} {info.get('pix_fmt')} "
                f"{info.get('width')}x{info.get('height')} {info.get('fps')} fps {info.get('bit_rate_mbps')} Mb/s")
            ctx.results.append({"id": f"source/{sid}", "group": "source", "info": json.loads(ctx.scrub(json.dumps(info)))})
            if "decode" in benches:
                bench_decode(ctx, sid, path, info, min(ctx.suite["decode_seconds"], info.get("duration_s") or 1e9))
            if "seek" in benches:
                bench_seek(ctx, sid, path, info)
        first = sources[0] if sources else None
        if first and "proxy" in benches:
            bench_proxy(ctx, first[0], first[1], first[2])
        if first and "filter" in benches:
            bench_filter(ctx, first[1])
        if first and "export" in benches:
            bench_export(ctx, first[0], first[1])
    finally:
        shutil.rmtree(ctx.tmp, ignore_errors=True)
    load_end = os.getloadavg()
    thr = busy_threshold(env["cores_logical"])
    reasons = []
    if load_start[0] > thr or load_start[1] > thr:
        reasons.append(f"load average at start {load_start[0]:.2f}/{load_start[1]:.2f} > {thr:.1f}")
    busy_cases = [r for r in ctx.results if r.get("loadavg_1m", 0) > thr]
    if env["power_source"] != "AC Power":
        reasons.append("not on mains power")
    if env["low_power_active"]:
        reasons.append("low power mode")
    if env["thermal"] != "nominal":
        reasons.append("thermal: " + env["thermal"])
    if args.suite == "smoke":
        reasons.append("smoke suite (harness check, 1 repetition)")
    if ctx.seekprobe_error and "seek" in benches:
        reasons.append("seek measured with per-process fallback")
    result = {
        "schema": SCHEMA, "schema_version": SCHEMA_VERSION,
        "suite": args.suite, "benches": benches, "label": args.label,
        "source_kind": "real" if args.source else "synthetic",
        "started_utc": started.isoformat(timespec="seconds"), "duration_s": round(time.monotonic() - t0, 1),
        "env": dict(env, loadavg_start=[round(x, 2) for x in load_start], loadavg_end=[round(x, 2) for x in load_end],
                    busy_threshold=thr, note_loadavg_end="includes the benchmark's own load"),
        "provisional": bool(reasons), "provisional_reasons": reasons,
        "cases_under_load": len(busy_cases),
        "results": ctx.results,
    }
    measured = sum(1 for r in ctx.results if r.get("stats"))
    if not measured:
        log("ERROR: no case produced a measurement, so no result file was written. Skip reasons:")
        for r in ctx.results:
            if r.get("skipped"):
                log(f"  {r['id']}: {r.get('reason', '')[:200]}")
        return 1
    out = args.out or os.path.join(DEFAULT_RESULTS, started.strftime("%Y%m%dT%H%M%SZ") +
                                   f"-{args.suite}-{result['source_kind']}.json")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w") as f:
        json.dump(result, f, indent=1)
        f.write("\n")
    log(f"wrote {out}{' (PROVISIONAL: ' + '; '.join(reasons) + ')' if reasons else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
