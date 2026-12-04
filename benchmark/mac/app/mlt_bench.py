#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Kdenlive contributors
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""MLT-level playback and render benchmark: what the Kdenlive monitor asks of MLT, without the GUI.

Sub-commands
  generate   write an MLT XML project: N clips on M tracks from the given media, each clip with a 3D LUT
             (avfilter.lut3d, as Kdenlive's LUT effect), optional anamorphic de-squeeze (force_aspect_ratio,
             as the clip property), audio gain (volume filter) and optional dissolves (luma) between clips;
             tracks are composited like a Kdenlive timeline (black background, qtblend / mix transitions).
  run        play a project and report fps, real-time factor and dropped frames, with two engines:
               --engine melt    runs melt with the null consumer (subprocess; wall clock and the progress
                                position over time; steady-state fps excludes start-up).
               --engine libmlt  drives libmlt in this process through ctypes with the null consumer and
                                paces "presentation" at the project frame rate in the consumer-frame-show
                                handler, so MLT's real-time read-ahead drops frames exactly as it does for the
                                monitor (drop_count, as VideoWidget::droppedFrames() reads it). Without
                                --pace it measures throughput instead.
  sweep      run a grid: --threads (consumer real_time = -N, i.e. N render threads without dropping),
             --real-time values, --scale (preview scale 1, 2, 4 = full / half / quarter resolution as
             Kdenlive's preview scaling sets consumer width / height / scale).
  selftest   make a synthetic 4K 23.976p Long-GOP H.264 clip and an identity LUT with ffmpeg, then run a
             small sweep. Needs no private media; good for checking the harness.

Paths are always arguments: --craft-root (the prefix that contains bin/melt, lib/libmlt-7.dylib,
plugins/mlt, share/mlt), --ffmpeg / --ffprobe. Output: JSON in the format of harness_common.py.

Examples
  P=/path/to/CraftRoot
  ./mlt_bench.py selftest --craft-root $P --workdir /tmp/mltb -o selftest.json
  ./mlt_bench.py generate --ffprobe ffprobe --media a.mp4 --media b.mp4 --clips 20 --tracks 2 \\
        --lut look.cube --desqueeze 1.6 --gain-db -3 --dissolve 12 -o proj.mlt
  ./mlt_bench.py run --craft-root $P --engine libmlt --pace --scale 2 --frames 240 proj.mlt -o play.json
  ./mlt_bench.py sweep --craft-root $P --engine melt --threads 1,2,4,8 --scale 1,2 proj.mlt -o sweep.json
"""
import argparse
import ctypes
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness_common as hc  # noqa: E402

# ----------------------------------------------------------------------------------------------------------------
# media probing and project generation


def probe(ffprobe, path):
    cmd = [ffprobe, "-v", "error", "-show_entries",
           "stream=codec_type,codec_name,width,height,r_frame_rate,nb_frames,duration,sample_aspect_ratio,pix_fmt"
           ":format=duration", "-of", "json", path]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except OSError as e:
        hc.die("cannot run ffprobe %r: %s" % (ffprobe, e))
    if out.returncode != 0:
        hc.die("ffprobe failed on %s: %s" % (path, out.stderr.strip()[:300]))
    data = json.loads(out.stdout)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if not video:
        hc.die("no video stream in %s" % path)
    rate = Fraction(video.get("r_frame_rate", "25/1"))
    duration = float(video.get("duration") or data.get("format", {}).get("duration") or 0)
    frames = int(video.get("nb_frames") or 0) or int(duration * rate)
    has_audio = any(s.get("codec_type") == "audio" for s in data.get("streams", []))
    return {"path": os.path.abspath(path), "width": int(video["width"]), "height": int(video["height"]),
            "rate": rate, "frames": frames, "codec": video.get("codec_name"), "pix_fmt": video.get("pix_fmt"),
            "audio": has_audio}


def sub(parent, tag, **attrs):
    element = ET.SubElement(parent, tag)
    for key, value in attrs.items():
        element.set(key.rstrip("_"), str(value))
    return element


def prop(parent, name, value):
    p = ET.SubElement(parent, "property", name=name)
    p.text = str(value)
    return p


def generate_project(media, clips, tracks, clip_frames, lut, desqueeze, gain_db, dissolve, compositor,
                     width=None, height=None, rate=None):
    """Return an ElementTree of an MLT project in Kdenlive's layout."""
    first = media[0]
    width = width or first["width"]
    height = height or first["height"]
    rate = Fraction(rate) if rate else first["rate"]
    if clip_frames <= dissolve * 2:
        hc.die("--clip-frames must be more than twice --dissolve")
    root = ET.Element("mlt", LC_NUMERIC="C", version="7.43.0", producer="main")
    sub(root, "profile", description="bench %dx%d %.3f" % (width, height, float(rate)), width=width, height=height,
        progressive=1, sample_aspect_num=1, sample_aspect_den=1,
        display_aspect_num=width // _gcd(width, height), display_aspect_den=height // _gcd(width, height),
        frame_rate_num=rate.numerator, frame_rate_den=rate.denominator, colorspace=709)

    per_track = [clips // tracks + (1 if t < clips % tracks else 0) for t in range(tracks)]
    step = clip_frames - dissolve  # timeline advance per clip when dissolving
    length = max(per_track) * step + dissolve if dissolve else max(per_track) * clip_frames
    black = sub(root, "producer", id="black", in_=0, out=length - 1)
    for k, v in (("length", length), ("eof", "continue"), ("resource", "black"), ("aspect_ratio", 1),
                 ("mlt_service", "color"), ("set.test_audio", 0)):
        prop(black, k, v)

    chain_index = 0

    def add_chain(source, n):
        nonlocal chain_index
        cid = "chain%d" % chain_index
        chain_index += 1
        chain = sub(root, "chain", id=cid, out=source["frames"] - 1)
        prop(chain, "length", source["frames"])
        prop(chain, "eof", "pause")
        prop(chain, "resource", source["path"])
        prop(chain, "mlt_service", "avformat-novalidate")
        prop(chain, "seekable", 1)
        if desqueeze and desqueeze != 1:
            prop(chain, "force_aspect_ratio", desqueeze)  # Kdenlive's clip property "pixel aspect ratio"
        # one chain per timeline clip, effects inside it: the layout Kdenlive writes for timeline instances
        add_filters(chain, n)
        return cid

    def add_filters(parent, n):
        if lut:
            f = sub(parent, "filter", id="lut%d" % n)
            prop(f, "mlt_service", "avfilter.lut3d")
            prop(f, "av.file", lut)
            prop(f, "av.interp", "tetrahedral")
            prop(f, "kdenlive_id", "avfilter.lut3d")
        if gain_db:
            f = sub(parent, "filter", id="gain%d" % n)
            prop(f, "mlt_service", "volume")
            prop(f, "level", gain_db)
            prop(f, "kdenlive_id", "volume")

    def clip_range(source, n):
        available = max(1, source["frames"] - clip_frames)
        start = (n * 37) % available
        return start, min(source["frames"], start + clip_frames) - 1

    track_ids = []
    n = 0
    for t in range(tracks):
        if not dissolve:
            playlist = sub(root, "playlist", id="pl%d" % t)
            for _ in range(per_track[t]):
                source = media[n % len(media)]
                cid = add_chain(source, n)
                cin, cout = clip_range(source, n)
                sub(playlist, "entry", producer=cid, in_=cin, out=cout)
                n += 1
            track_ids.append("pl%d" % t)
            continue
        # dissolves: alternate clips between two playlists that overlap by `dissolve` frames, luma between them
        lanes = [sub(root, "playlist", id="pl%da" % t), sub(root, "playlist", id="pl%db" % t)]
        positions = []
        for k in range(per_track[t]):
            source = media[n % len(media)]
            cid = add_chain(source, n)
            cin, cout = clip_range(source, n)
            lane = lanes[k % 2]
            start = k * step
            used = sum(int(e.get("out")) - int(e.get("in")) + 1 if e.tag == "entry" else int(e.get("length"))
                       for e in lane)
            if start > used:
                sub(lane, "blank", length=start - used)
            sub(lane, "entry", producer=cid, in_=cin, out=cout)
            positions.append(start)
            n += 1
        tractor = sub(root, "tractor", id="tk%d" % t, in_=0, out=length - 1)
        sub(tractor, "track", producer="pl%da" % t)
        sub(tractor, "track", producer="pl%db" % t)
        for k in range(1, per_track[t]):
            start = positions[k]
            tr = sub(tractor, "transition", id="dis%d_%d" % (t, k), in_=start, out=start + dissolve - 1)
            prop(tr, "mlt_service", "luma")
            # from lane (k-1)%2 to lane k%2
            a, b = ((0, 1) if k % 2 else (1, 0))
            prop(tr, "a_track", a)
            prop(tr, "b_track", b)
            if a > b:
                prop(tr, "reverse", 1)
            mix = sub(tractor, "transition", id="adis%d_%d" % (t, k), in_=start, out=start + dissolve - 1)
            prop(mix, "mlt_service", "mix")
            prop(mix, "a_track", min(a, b))
            prop(mix, "b_track", max(a, b))
            prop(mix, "start", 0.0 if b > a else 1.0)
            prop(mix, "end", 1.0 if b > a else 0.0)
        track_ids.append("tk%d" % t)

    main = sub(root, "tractor", id="main", in_=0, out=length - 1)
    sub(main, "track", producer="black")
    for tid in track_ids:
        sub(main, "track", producer=tid)
    for i in range(1, len(track_ids) + 1):
        mix = sub(main, "transition", id="amix%d" % i)
        for k, v in (("a_track", 0), ("b_track", i), ("mlt_service", "mix"), ("always_active", 1), ("sum", 1)):
            prop(mix, k, v)
        if compositor != "none":
            comp = sub(main, "transition", id="comp%d" % i)
            for k, v in (("a_track", 0), ("b_track", i), ("mlt_service", compositor), ("always_active", 1)):
                prop(comp, k, v)
    # MLT's XML loader resolves references in document order: every producer must precede its users
    order = {"profile": 0, "producer": 1, "chain": 2, "playlist": 3, "tractor": 4}
    children = list(root)
    for child in children:
        root.remove(child)
    for child in sorted(children, key=lambda c: (order.get(c.tag, 9), c.get("id") == "main")):
        root.append(child)
    ET.indent(root)
    return ET.ElementTree(root), length, rate


def _gcd(a, b):
    while b:
        a, b = b, a % b
    return a


def project_info(path):
    root = ET.parse(path).getroot()
    profile = root.find("profile")
    if profile is None:
        hc.die("%s has no <profile>" % path)
    rate = Fraction(int(profile.get("frame_rate_num")), int(profile.get("frame_rate_den")))
    main = root.find("tractor[@id='%s']" % root.get("producer", "main"))
    if main is None:
        tractors = root.findall("tractor")
        if not tractors:
            hc.die("%s has no <tractor>" % path)
        main = tractors[-1]
    length = int(main.get("out", 0)) + 1
    return {"width": int(profile.get("width")), "height": int(profile.get("height")), "rate": rate, "length": length}


def identity_lut(path, size=33):
    with open(path, "w") as out:
        out.write("TITLE \"identity\"\nLUT_3D_SIZE %d\n" % size)
        for b in range(size):
            for g in range(size):
                for r in range(size):
                    out.write("%.6f %.6f %.6f\n" % (r / (size - 1), g / (size - 1), b / (size - 1)))


# ----------------------------------------------------------------------------------------------------------------
# engine 1: melt subprocess


def run_melt(args, project, info, real_time, scale, frames):
    melt = os.path.join(args.craft_root, "bin", "melt")
    hc.require_tool(melt, "pass --craft-root of a prefix with bin/melt")
    env = hc.craft_env(args.craft_root)
    if args.avformat_threads is not None:
        env["MLT_AVFORMAT_THREADS"] = str(args.avformat_threads)
    width = info["width"] // scale // 2 * 2
    height = info["height"] // scale // 2 * 2
    cmd = [melt, "-progress2", project, "in=0", "out=%d" % (frames - 1), "-consumer", "null",
           "real_time=%d" % real_time, "width=%d" % width, "height=%d" % height, "scale=%g" % (1.0 / scale),
           "mlt_image_format=%s" % args.image_format, "buffer=%d" % max(25, round(float(info["rate"]))),
           "prefill=6", "drop_max=%d" % max(1, int(float(info["rate"]) / 4)), "rescale=%s" % args.rescale,
           "terminate_on_pause=1"]
    if real_time == 1 or args.verbose_melt:
        cmd.insert(1, "-verbose")  # needed for the "dropped video frame" lines
    t0 = time.monotonic()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env, bufsize=0)
    marks = []  # (seconds since start, position)
    dropped = 0
    tail = []
    buf = b""
    pattern = re.compile(rb"Current Frame:\s+(\d+)")
    while True:
        chunk = proc.stderr.read(4096)
        if not chunk:
            break
        now = time.monotonic() - t0
        buf += chunk
        *lines, buf = re.split(rb"[\r\n]", buf)
        for line in lines:
            m = pattern.search(line)
            if m:
                marks.append((now, int(m.group(1))))
            elif b"dropped video frame" in line:
                dropped += 1
            elif line.strip() and b"deprecated pixel format" not in line:
                tail = (tail + [line.decode(errors="replace")])[-8:]
    proc.wait()
    wall = time.monotonic() - t0
    if proc.returncode != 0 or not marks:
        hc.die("melt failed (exit %s): %s\n  command: %s" % (proc.returncode, "\n".join(tail), " ".join(cmd)), 1)
    first = next((t for t, p in marks if p >= 1), marks[0][0])
    # steady state: from the first mark at or past 10 % of the frames to the last mark
    cut = next(((t, p) for t, p in marks if p >= frames * 0.1), marks[0])
    last = marks[-1]
    steady = (last[1] - cut[1]) / (last[0] - cut[0]) if last[0] > cut[0] and last[1] > cut[1] else None
    return {"wall_s": wall, "fps_overall": frames / wall, "fps_steady": steady, "first_frame_s": first,
            "dropped": dropped if real_time == 1 else None, "frames": frames}


# ----------------------------------------------------------------------------------------------------------------
# engine 2: libmlt through ctypes, paced presentation


class LibMlt:
    def __init__(self, craft_root):
        lib = os.path.join(craft_root, "lib", "libmlt-7.dylib")
        if not os.path.exists(lib):
            hc.die("%s not found (pass --craft-root)" % lib)
        env = hc.craft_env(craft_root)
        for key in ("MLT_REPOSITORY", "MLT_DATA", "MLT_PROFILES_PATH", "MLT_PRESETS_PATH"):
            os.environ[key] = env[key]
        m = ctypes.CDLL(lib, mode=ctypes.RTLD_GLOBAL)
        vp, cp, ci, cd = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_double
        sig = {
            "mlt_factory_init": (vp, [cp]), "mlt_factory_close": (None, []),
            "mlt_profile_init": (vp, [cp]), "mlt_profile_close": (None, [vp]),
            "mlt_factory_producer": (vp, [vp, cp, cp]), "mlt_factory_consumer": (vp, [vp, cp, cp]),
            "mlt_producer_service": (vp, [vp]), "mlt_producer_set_speed": (ci, [vp, cd]),
            "mlt_producer_set_in_and_out": (ci, [vp, ci, ci]), "mlt_producer_seek": (ci, [vp, ci]),
            "mlt_producer_close": (None, [vp]),
            "mlt_consumer_connect": (ci, [vp, vp]), "mlt_consumer_start": (ci, [vp]),
            "mlt_consumer_stop": (ci, [vp]), "mlt_consumer_is_stopped": (ci, [vp]),
            "mlt_consumer_close": (None, [vp]),
            "mlt_properties_set": (ci, [vp, cp, cp]), "mlt_properties_get_int": (ci, [vp, cp]),
            "mlt_properties_get_double": (cd, [vp, cp]),
            "mlt_events_listen": (vp, [vp, vp, cp, vp]),
            "mlt_frame_get_image": (ci, [vp, ctypes.POINTER(vp), ctypes.POINTER(ci), ctypes.POINTER(ci),
                                         ctypes.POINTER(ci), ci]),
            "mlt_frame_get_position": (ci, [vp]), "mlt_image_format_id": (ci, [cp]),
            "mlt_log_set_level": (None, [ci]),
        }
        for name, (res, argtypes) in sig.items():
            fn = getattr(m, name)
            fn.restype = res
            fn.argtypes = argtypes
        self.m = m
        self.repo = m.mlt_factory_init(env["MLT_REPOSITORY"].encode())
        if not self.repo:
            hc.die("mlt_factory_init failed for %s" % env["MLT_REPOSITORY"])
        m.mlt_log_set_level(int(os.environ.get("MLT_BENCH_LOGLEVEL", "16")))  # MLT_LOG_ERROR: keep stderr quiet


LISTENER = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


def run_libmlt(args, project, info, real_time, scale, frames, lib):
    m = lib.m
    rate = float(info["rate"])
    period = 1.0 / rate
    profile = m.mlt_profile_init(None)
    t_open = time.monotonic()
    producer = m.mlt_factory_producer(profile, b"xml", project.encode())
    open_s = time.monotonic() - t_open
    if not producer:
        hc.die("MLT could not load %s" % project)
    m.mlt_producer_set_in_and_out(producer, 0, frames - 1)
    consumer = m.mlt_factory_consumer(profile, b"null", None)
    if not consumer:
        hc.die("no null consumer in this MLT")
    settings = {"real_time": real_time, "terminate_on_pause": 1, "mlt_image_format": args.image_format,
                "width": info["width"] // scale // 2 * 2, "height": info["height"] // scale // 2 * 2,
                "scale": 1.0 / scale, "buffer": max(25, round(rate)), "prefill": 6,
                "drop_max": max(1, int(rate / 4)), "rescale": args.rescale, "audio_off": 0 if args.audio else 1,
                "frequency": 48000, "channels": 2}
    for k, v in settings.items():
        m.mlt_properties_set(consumer, k.encode(), str(v).encode())
    fmt_id = m.mlt_image_format_id(args.image_format.encode())

    shown = []  # (t, rendered, position)
    state = {"t0": None, "late": 0}
    pace = args.pace

    def on_show(_owner, _data, event):
        frame = event
        now = time.monotonic()
        if state["t0"] is None:
            state["t0"] = now
        k = len(shown)
        if pace:
            due = state["t0"] + k * period
            if now < due:
                time.sleep(due - now)
                now = time.monotonic()
            elif now - due > period:
                state["late"] += 1
        rendered = m.mlt_properties_get_int(frame, b"rendered")
        if rendered and not args.skip_get_image:
            buf, f, w, h = ctypes.c_void_p(), ctypes.c_int(fmt_id), ctypes.c_int(settings["width"]), \
                ctypes.c_int(settings["height"])
            m.mlt_frame_get_image(frame, ctypes.byref(buf), ctypes.byref(f), ctypes.byref(w), ctypes.byref(h), 0)
            if k == 0 and buf.value and args.image_format == "yuv422":
                # guard against a project that silently renders nothing (a broken reference gives black frames)
                middle = ctypes.string_at(buf.value + (w.value * h.value // 2) * 2 // 4 * 4, 64)
                state["black"] = middle == b"\x10\x80" * 32
        shown.append((now, rendered, m.mlt_frame_get_position(frame)))
        if os.environ.get("MLT_BENCH_DEBUG"):
            print("show %d t=%.4f pos=%d rendered=%d" % (k, now - t_start, shown[-1][2], rendered), file=sys.stderr)

    callback = LISTENER(on_show)
    m.mlt_events_listen(consumer, None, b"consumer-frame-show", ctypes.cast(callback, ctypes.c_void_p))
    m.mlt_consumer_connect(consumer, m.mlt_producer_service(producer))
    m.mlt_producer_set_speed(producer, 1.0)
    t_start = time.monotonic()
    m.mlt_consumer_start(consumer)
    deadline = t_start + max(60.0, frames / rate * 20)
    while not m.mlt_consumer_is_stopped(consumer):
        if time.monotonic() > deadline:
            print("WARNING: timed out waiting for the consumer", file=sys.stderr)
            break
        time.sleep(0.02)
    drop_count = m.mlt_properties_get_int(consumer, b"drop_count")
    m.mlt_consumer_stop(consumer)
    m.mlt_consumer_close(consumer)
    m.mlt_producer_close(producer)
    m.mlt_profile_close(profile)
    if not shown:
        hc.die("no frame was shown (check the project with melt first)", 1)
    if state.get("black"):
        print("WARNING: the first frame is black: the project probably renders no media (check it with melt)",
              file=sys.stderr)
    times = [t for t, _, _ in shown]
    deltas = [(b - a) * 1000.0 for a, b in zip(times, times[1:])]
    wall = times[-1] - t_start
    span = times[-1] - times[0]
    rendered = sum(1 for _, r, _ in shown if r)
    # a "hitch": a presentation interval longer than 1.5 frame periods
    hitches = sum(1 for d in deltas if d > 1.5 * period * 1000.0)
    return {"wall_s": wall, "open_s": open_s, "first_frame_s": times[0] - t_start,
            "fps_overall": len(shown) / wall, "fps_steady": (len(shown) - 1) / span if span > 0 else None,
            "fps_rendered": rendered / span if span > 0 else None,
            "dropped": drop_count if real_time == 1 else None, "not_rendered": len(shown) - rendered,
            "frames": len(shown), "late_presentations": state["late"] if pace else None,
            "interval_ms": {"median": statistics.median(deltas) if deltas else None,
                            "p95": _percentile(deltas, 95), "p99": _percentile(deltas, 99),
                            "max": max(deltas) if deltas else None},
            "hitches": hitches if pace else None, "first_frame_black": bool(state.get("black"))}


def _percentile(values, p):
    if not values:
        return None
    ordered = sorted(values)
    k = min(len(ordered) - 1, max(0, int(round(p / 100.0 * (len(ordered) - 1)))))
    return ordered[k]


# ----------------------------------------------------------------------------------------------------------------
# reporting


def measure(args, project, report, real_time, scale, lib=None):
    info = project_info(project)
    frames = min(args.frames or info["length"], info["length"])
    label = "%s/%s/rt=%d/scale=%d%s" % (args.name or os.path.splitext(os.path.basename(project))[0], args.engine,
                                         real_time, scale, "/paced" if args.engine == "libmlt" and args.pace else "")
    runs = []
    for i in range(args.repeat):
        if args.engine == "melt":
            r = run_melt(args, project, info, real_time, scale, frames)
        else:
            r = run_libmlt(args, project, info, real_time, scale, frames, lib)
        runs.append(r)
        print("  %s run %d: fps steady %s, first frame %.2fs, dropped %s (load %s)" % (
            label, i + 1, _fmt(r["fps_steady"]), r["first_frame_s"], r.get("dropped"), hc.loadavg()[0]),
            file=sys.stderr)
    rate = float(info["rate"])
    fps = [r["fps_steady"] or r["fps_overall"] for r in runs]
    extra = {"frames": frames, "width": info["width"] // scale, "height": info["height"] // scale,
             "project_fps": rate, "runs": runs}
    report.add(hc.result(label, "fps", "frame/s", fps, "higher", extra))
    report.add(hc.result(label, "realtime_factor", "x", [f / rate for f in fps], "higher"))
    report.add(hc.result(label, "first_frame", "s", [r["first_frame_s"] for r in runs], "lower"))
    if args.engine == "libmlt":
        report.add(hc.result(label, "project_load", "s", [r["open_s"] for r in runs], "lower"))
    if real_time == 1:
        report.add(hc.result(label, "dropped_frames", "frame", [r["dropped"] for r in runs], "lower"))
        report.add(hc.result(label, "dropped_fraction", "ratio", [r["dropped"] / max(1, r["frames"]) for r in runs],
                             "lower"))
    if args.engine == "libmlt" and args.pace:
        report.add(hc.result(label, "hitches", "count", [r["hitches"] for r in runs], "lower"))
        report.add(hc.result(label, "interval_p99", "ms", [r["interval_ms"]["p99"] for r in runs], "lower"))


def _fmt(v):
    return "%.1f" % v if isinstance(v, (int, float)) else str(v)


def ints(text):
    return [int(x) for x in str(text).split(",") if x.strip()]


# ----------------------------------------------------------------------------------------------------------------


def cmd_generate(args):
    media_paths = []
    for m in args.media:
        if os.path.isdir(m):
            media_paths += sorted(os.path.join(m, f) for f in os.listdir(m)
                                  if f.lower().endswith((".mp4", ".mov", ".mxf", ".mkv", ".m4v")))
        else:
            media_paths.append(m)
    if not media_paths:
        hc.die("no media given (--media FILE or DIR, repeatable)")
    media = [probe(args.ffprobe, p) for p in media_paths[: max(args.clips, 1)]]
    lut = os.path.abspath(args.lut) if args.lut else None
    if lut and not os.path.exists(lut):
        hc.die("LUT not found: %s" % lut)
    tree, length, rate = generate_project(media, args.clips, args.tracks, args.clip_frames, lut, args.desqueeze,
                                          args.gain_db, args.dissolve, args.compositor, args.width, args.height,
                                          args.rate)
    tree.write(args.output, encoding="utf-8", xml_declaration=True)
    print("wrote %s: %d clips on %d tracks, %d frames at %.3f fps" % (args.output, args.clips, args.tracks, length,
                                                                     float(rate)), file=sys.stderr)


def cmd_run(args, sweep=False):
    project = os.path.abspath(args.project)
    if not os.path.exists(project):
        hc.die("project not found: %s" % project)
    report = hc.Report("mlt_bench", {k: v for k, v in vars(args).items() if k != "func"},
                       source_kind=args.source_kind, label=args.label)
    lib = LibMlt(args.craft_root) if args.engine == "libmlt" else None
    if sweep:
        rts = [-n for n in ints(args.threads)] + ints(args.real_time)
        scales = ints(args.scale)
    else:
        rts = [args.real_time_single]
        scales = [args.scale_single]
    for rt in rts:
        if rt == 0:
            print("NOTE: real_time=0 renders no image in the null consumer's own thread; only the image fetch in"
                  " the show handler (libmlt engine) is timed", file=sys.stderr)
        for scale in scales:
            measure(args, project, report, rt, scale, lib)
    report.finish(args.output, args.provisional)


def default_tool(args, name):
    """--ffmpeg / --ffprobe default to <craft-root>/bin/<name> (the FFmpeg the editor links against), then PATH."""
    explicit = getattr(args, name)
    if explicit:
        return explicit
    craft = os.path.join(args.craft_root, "bin", name) if getattr(args, "craft_root", None) else ""
    if craft and os.access(craft, os.X_OK):
        return craft
    return name


def h264_encoder(ffmpeg):
    """libx264 when the build has it, else h264_videotoolbox; dies naming what is missing."""
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=60).stdout
    except OSError as e:
        hc.die("cannot run ffmpeg %r: %s" % (ffmpeg, e))
    names = set(re.findall(r"^ V\S*\s+(\S+)", out, re.M))
    if "libx264" in names:
        return ["-c:v", "libx264", "-preset", "veryfast", "-b:v", "100M", "-maxrate", "100M", "-bufsize", "200M",
                "-g", "12", "-bf", "2"]
    if "h264_videotoolbox" in names:
        print("NOTE: %s has no libx264 encoder; using h264_videotoolbox for the synthetic clip" % ffmpeg,
              file=sys.stderr)
        return ["-c:v", "h264_videotoolbox", "-profile:v", "high", "-b:v", "100M", "-g", "12", "-bf", "2"]
    hc.die("%s has neither the libx264 nor the h264_videotoolbox encoder: pass --ffmpeg of a build with one "
           "(e.g. <craft-root>/bin/ffmpeg)" % ffmpeg)


def cmd_selftest(args):
    args.ffmpeg = default_tool(args, "ffmpeg")
    args.ffprobe = default_tool(args, "ffprobe")
    ffmpeg = hc.require_tool(args.ffmpeg, "pass --ffmpeg")
    venc = h264_encoder(ffmpeg)
    os.makedirs(args.workdir, exist_ok=True)
    clip = os.path.join(args.workdir, "synthetic-uhd-23976.mp4")
    if not os.path.exists(clip):
        print("making %s (%d s 3840x2160 23.976p H.264 Long-GOP, 8-bit 4:2:0, ~100 Mb/s)" % (clip, args.seconds),
              file=sys.stderr)
        cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
               "testsrc2=size=3840x2160:rate=24000/1001:duration=%d" % args.seconds,
               "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=%d" % args.seconds,
               ] + venc + ["-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", clip]
        if subprocess.run(cmd).returncode != 0:
            hc.die("ffmpeg could not make the synthetic clip with %s (encoder %s)" % (ffmpeg, venc[1]))
    lut = os.path.join(args.workdir, "identity33.cube")
    if not os.path.exists(lut):
        identity_lut(lut)
    media = [probe(args.ffprobe, clip)]
    project = os.path.join(args.workdir, "selftest.mlt")
    tree, length, _ = generate_project(media, args.clips, 1, args.clip_frames, lut, args.desqueeze, -3.0, 0,
                                       "qtblend")
    tree.write(project, encoding="utf-8", xml_declaration=True)
    print("project %s (%d frames)" % (project, length), file=sys.stderr)
    args.project = project
    args.name = "selftest"
    cmd_run(args, sweep=True)


def add_run_options(p):
    p.add_argument("--craft-root", required=True, help="prefix with bin/melt, lib/libmlt-7.dylib, plugins/mlt")
    p.add_argument("--engine", choices=["melt", "libmlt"], default="melt")
    p.add_argument("--pace", action="store_true", help="libmlt: present at the project frame rate (playback)")
    p.add_argument("--frames", type=int, default=0, help="frames to play (default: whole project)")
    p.add_argument("--repeat", type=int, default=3)
    p.add_argument("--image-format", default="yuv422", help="consumer mlt_image_format (Kdenlive: yuv422)")
    p.add_argument("--rescale", default="bilinear", help="consumer rescale (Kdenlive default: bilinear)")
    p.add_argument("--avformat-threads", type=int, default=None, help="set MLT_AVFORMAT_THREADS")
    p.add_argument("--audio", action="store_true", help="libmlt: also pull audio (as the monitor does)")
    p.add_argument("--skip-get-image", action="store_true", help="libmlt: do not fetch the image in the handler")
    p.add_argument("--verbose-melt", action="store_true")
    p.add_argument("--name", default="")
    p.add_argument("--label", default="", help="free text stored with the results (e.g. a git revision)")
    p.add_argument("--source-kind", choices=["synthetic", "real"], default="synthetic",
                   help="real when the project uses camera footage (bench.py's notion)")
    p.add_argument("--provisional", action="store_true", help="mark the results provisional in any case")
    p.add_argument("-o", "--output", default="-")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subs = parser.add_subparsers(dest="command", required=True)

    g = subs.add_parser("generate", help="write an MLT XML benchmark project")
    g.add_argument("--media", action="append", default=[], required=True, help="media file or directory")
    g.add_argument("--ffprobe", default="ffprobe")
    g.add_argument("--clips", type=int, default=10)
    g.add_argument("--tracks", type=int, default=1)
    g.add_argument("--clip-frames", type=int, default=120)
    g.add_argument("--lut", help=".cube file for avfilter.lut3d on every clip")
    g.add_argument("--desqueeze", type=float, default=0, help="pixel aspect, e.g. 1.6 for the anamorphic lens")
    g.add_argument("--gain-db", type=float, default=0)
    g.add_argument("--dissolve", type=int, default=0, help="frames of luma dissolve between clips (0: cuts)")
    g.add_argument("--compositor", default="qtblend", help="track compositing transition (qtblend, "
                   "frei0r.cairoblend, none)")
    g.add_argument("--width", type=int)
    g.add_argument("--height", type=int)
    g.add_argument("--rate", help="frame rate as a fraction, e.g. 24000/1001 (default: first clip)")
    g.add_argument("-o", "--output", required=True)
    g.set_defaults(func=cmd_generate)

    r = subs.add_parser("run", help="play one configuration")
    r.add_argument("project")
    r.add_argument("--real-time", dest="real_time_single", type=int, default=1,
                   help="consumer real_time: 1 drop frames (monitor default), -1 no dropping, -N N threads")
    r.add_argument("--scale", dest="scale_single", type=int, default=1, help="preview scale divisor: 1, 2, 4")
    add_run_options(r)
    r.set_defaults(func=lambda a: cmd_run(a, sweep=False))

    s = subs.add_parser("sweep", help="grid over threads, real_time and preview scale")
    s.add_argument("project")
    s.add_argument("--threads", default="1,2,4,8", help="render thread counts (real_time = -N)")
    s.add_argument("--real-time", default="1", help="extra real_time values, e.g. 1")
    s.add_argument("--scale", default="1,2", help="preview scale divisors")
    add_run_options(s)
    s.set_defaults(func=lambda a: cmd_run(a, sweep=True))

    t = subs.add_parser("selftest", help="synthetic 4K clip + identity LUT + small sweep")
    t.add_argument("--ffmpeg", help="default: <craft-root>/bin/ffmpeg, then PATH")
    t.add_argument("--ffprobe", help="default: <craft-root>/bin/ffprobe, then PATH")
    t.add_argument("--workdir", required=True)
    t.add_argument("--seconds", type=int, default=10)
    t.add_argument("--clips", type=int, default=4)
    t.add_argument("--clip-frames", type=int, default=48)
    t.add_argument("--desqueeze", type=float, default=0)
    t.add_argument("--threads", default="1,4")
    t.add_argument("--real-time", default="1")
    t.add_argument("--scale", default="1,2")
    add_run_options(t)
    t.set_defaults(func=cmd_selftest)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
