#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Kdenlive contributors
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Qt Quick scene-graph timing: start the application with render-loop / renderer / RHI logging, then turn the
log into frame-time histograms and a hitch count.

  qsg_timing.py env                      print the environment (for any launcher, e.g. Xcode or a shell)
  qsg_timing.py launch --build B --instance I [--open P]
                                         start a copy through agentic/run-dev.sh with that environment
  qsg_timing.py run --build B --instance I [--open P] [--script S.json] [--seconds N] [-o out.json]
                                         launch, optionally open a project and play a list of kdlctl
                                         commands, wait, stop the copy, parse its log
  qsg_timing.py parse LOG [--vsync-ms 8.33] [-o out.json]
                                         parse a log written with that environment

Logging used (Qt 6.12; verified on this Mac against the running application):
  QT_LOGGING_RULES = qt.scenegraph.general, qt.scenegraph.time.renderloop, qt.scenegraph.time.renderer,
                     qt.scenegraph.time.texture, qt.scenegraph.time.compilation, qt.scenegraph.time.glyph,
                     qt.rhi.general  (all =true)
  QSG_INFO = 1
  QT_MESSAGE_PATTERN = "%{time process}|%{threadid}|%{category}|%{message}"   (timestamps for intervals)
Lines it understands (examples captured from the application):
  qt.scenegraph.time.renderer: time in renderer: total=11ms, preprocess=1, updates=0, rendering=10
      one per frame of every scene graph (QQuickWidget timeline / monitors and QQuickWindows)
  qt.scenegraph.time.renderloop: [window 0x..][render thread 0x..] syncAndRender: frame rendered in 30ms,
      sync=19, render=11, swap=0                       (threaded loop: QQuickWindow / QQuickView only)
  qt.scenegraph.time.renderloop: [window 0x..][gui thread] Frame prepared, polish=0 ms, lock=0 ms,
      blockedForSync=33 ms, animations=0 ms
  qt.scenegraph.general: Animation Driver: using vsync: 8.33 ms           (display refresh period)
  qt.rhi.general: Metal device: Apple M3 Max                           (backend)
  qt.scenegraph.time.texture: ... upload ... in: Nms (WxH)              (negative values are Qt noise)
Timings in these lines have 1 ms resolution: use them for histograms and hitch counts, and the os_signpost
intervals (SIGNPOSTS.md) or Instruments' Animation Hitches for sub-millisecond work.

A "hitch" here is a frame whose CPU-side render time (renderer total, or renderloop "frame rendered in")
exceeds one refresh period, i.e. a frame that cannot have been presented on time. The hitch-time ratio
(ms of excess per second of activity) follows Apple's guidance: <= 10 ms/s good, <= 25 warning, > 50 critical.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness_common as hc  # noqa: E402

RULES = ";".join("%s=true" % c for c in (
    "qt.scenegraph.general", "qt.scenegraph.time.renderloop", "qt.scenegraph.time.renderer",
    "qt.scenegraph.time.texture", "qt.scenegraph.time.compilation", "qt.scenegraph.time.glyph", "qt.rhi.general"))
PATTERN = "%{time process}|%{threadid}|%{category}|%{message}"


def environment():
    return {"QT_LOGGING_RULES": RULES, "QSG_INFO": "1", "QT_MESSAGE_PATTERN": PATTERN}


# ----------------------------------------------------------------------------------------------------------------
# parsing

RE_RENDERER = re.compile(r"time in renderer: total=(\d+)ms, preprocess=(\d+), updates=(\d+), rendering=(\d+)")
RE_RENDERED = re.compile(r"\[window (0x[0-9a-f]+)\].*frame rendered in (\d+)ms, sync=(\d+), render=(\d+), swap=(\d+)")
RE_PREPARED = re.compile(r"\[window (0x[0-9a-f]+)\].*Frame prepared, polish=(\d+) ms, lock=(\d+) ms, "
                         r"blockedForSync=(\d+) ms, animations=(\d+) ms")
RE_VSYNC = re.compile(r"using vsync: ([\d.]+) ms")
RE_TEXTURE = re.compile(r"in: (-?\d+)ms \((\d+)x(\d+)\)")
RE_COMPILE = re.compile(r"(\d+) ?ms")


def split_line(line):
    """-> (seconds or None, thread or None, category or None, message)."""
    parts = line.rstrip("\n").split("|", 3)
    if len(parts) == 4:
        try:
            return float(parts[0]), parts[1], parts[2], parts[3]
        except ValueError:
            pass
    m = re.match(r"(qt\.[\w.]+): (.*)", line.rstrip("\n"))
    if m:
        return None, None, m.group(1), m.group(2)
    return None, None, None, line.rstrip("\n")


def histogram(values, edges):
    counts = Counter()
    for v in values:
        for lo, hi in zip(edges, edges[1:]):
            if lo <= v < hi:
                counts["%g-%g" % (lo, hi)] += 1
                break
        else:
            counts[">=%g" % edges[-1]] += 1
    order = ["%g-%g" % (lo, hi) for lo, hi in zip(edges, edges[1:])] + [">=%g" % edges[-1]]
    return {k: counts.get(k, 0) for k in order}


def stats(values):
    if not values:
        return {"count": 0}
    o = sorted(values)
    pick = lambda p: o[min(len(o) - 1, int(p * (len(o) - 1) + 0.5))]  # noqa: E731
    return {"count": len(o), "median": pick(0.5), "p95": pick(0.95), "p99": pick(0.99), "max": o[-1],
            "mean": sum(o) / len(o)}


def parse(path, vsync_ms=None):
    renderer, rendered, prepared, texture = [], [], [], []
    renderer_times, rendered_times = [], []
    info = {"backend": [], "render_loop": [], "vsync_ms": None}
    categories = Counter()
    with open(path, errors="replace") as log:
        for line in log:
            t, thread, cat, msg = split_line(line)
            if not cat or not cat.startswith("qt."):
                continue
            categories[cat] += 1
            if cat == "qt.scenegraph.time.renderer":
                m = RE_RENDERER.search(msg)
                if m:
                    renderer.append(int(m.group(1)))
                    renderer_times.append(t)
            elif cat == "qt.scenegraph.time.renderloop":
                m = RE_RENDERED.search(msg)
                if m:
                    rendered.append({"window": m.group(1), "total": int(m.group(2)), "sync": int(m.group(3)),
                                     "render": int(m.group(4)), "swap": int(m.group(5))})
                    rendered_times.append(t)
                m = RE_PREPARED.search(msg)
                if m:
                    prepared.append({"polish": int(m.group(2)), "lock": int(m.group(3)),
                                     "blocked_for_sync": int(m.group(4)), "animations": int(m.group(5))})
            elif cat == "qt.scenegraph.time.texture":
                m = RE_TEXTURE.search(msg)
                if m and int(m.group(1)) >= 0:
                    texture.append(int(m.group(1)))
            elif cat == "qt.scenegraph.general":
                m = RE_VSYNC.search(msg)
                if m:
                    info["vsync_ms"] = float(m.group(1))
                if "render loop" in msg:
                    info["render_loop"].append(msg.strip())
            elif cat == "qt.rhi.general":
                if "device" in msg.lower() or "backend" in msg.lower() or "CAMetalLayer" in msg:
                    info["backend"].append(msg.strip())
    period = vsync_ms or info["vsync_ms"] or 1000.0 / 60
    edges = [0, 2, 4, 8.34, 16.7, 33.4, 50, 100]
    frame_ms = renderer + [r["total"] for r in rendered]
    hitch_frames = [v for v in frame_ms if v > period]
    excess = sum(v - period for v in hitch_frames)
    # activity span: time from first to last timed frame (needs the timestamped message pattern)
    stamps = sorted(t for t in renderer_times + rendered_times if t is not None)
    span = (stamps[-1] - stamps[0]) if len(stamps) > 1 else None
    per_second = defaultdict(int)
    for t in stamps:
        per_second[int(t)] += 1
    busiest = max(per_second.values()) if per_second else None
    return {
        "log": os.path.abspath(path), "info": info, "period_ms": period, "categories": dict(categories),
        "renderer_total_ms": stats(renderer), "renderer_histogram": histogram(renderer, edges),
        "renderloop_frame_ms": stats([r["total"] for r in rendered]),
        "renderloop_sync_ms": stats([r["sync"] for r in rendered]),
        "renderloop_histogram": histogram([r["total"] for r in rendered], edges),
        "gui_blocked_for_sync_ms": stats([p["blocked_for_sync"] for p in prepared]),
        "texture_upload_ms": stats(texture),
        "frames": len(frame_ms), "hitches": len(hitch_frames), "hitch_excess_ms": excess,
        "activity_span_s": span, "hitch_ms_per_s": (excess / span) if span else None,
        "max_frames_in_one_second": busiest, "timestamps": bool(stamps),
    }


# ----------------------------------------------------------------------------------------------------------------
# launching (through agentic/run-dev.sh so the copy gets its own socket, log and settings)


def worktree_root():
    return os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))


def run_dev(build, instance, action, extra_env=None):
    script = os.path.join(worktree_root(), "agentic", "run-dev.sh")
    if not os.path.exists(script):
        hc.die("agentic/run-dev.sh not found next to this harness (%s)" % script)
    exe = os.path.join(build, "bin", "kdenlive.app", "Contents", "MacOS", "kdenlive")
    if action == "start" and not os.path.exists(exe):
        hc.die("no application at %s: build first (agentic/dev/build.sh all %s)" % (exe, build))
    env = dict(os.environ)
    env.update({"KDL_BUILD": build, "KDL_INSTANCE": instance})
    env.update(extra_env or {})
    out = subprocess.run([script, action], capture_output=True, text=True, env=env)
    if out.returncode != 0:
        hc.die("run-dev.sh %s failed: %s" % (action, (out.stdout + out.stderr).strip()[-800:]), 1)
    return out.stdout


def run_dir(build, instance):
    return "/tmp/kdl-%s%s" % (os.path.basename(os.path.normpath(build)), "-" + instance if instance else "")


def kdl(sock, cmd, timeout=60.0, **args):
    sys.path.insert(0, os.path.join(worktree_root(), "agentic"))
    import kdlctl  # noqa: E402  (agentic/kdlctl.py)
    res = kdlctl.call(sock, cmd, args, timeout=timeout)
    if not res.get("ok"):
        raise RuntimeError("%s: %s" % (cmd, res.get("error")))
    return res.get("result")


def cmd_run(args):
    env = environment()
    out = run_dev(args.build, args.instance, "start", env)
    sock = run_dir(args.build, args.instance) + ".sock"
    log = os.path.realpath(os.path.join(run_dir(args.build, args.instance), "app.log"))
    print(out.strip(), file=sys.stderr)
    report = hc.Report("qsg_timing", {k: v for k, v in vars(args).items() if k != "func"})
    try:
        if args.open:
            kdl(sock, "open", path=os.path.abspath(args.open))
            time.sleep(args.settle)
        if args.script:
            for step in json.load(open(args.script)):
                if "sleep" in step:
                    time.sleep(float(step["sleep"]))
                    continue
                step = dict(step)
                kdl(sock, step.pop("cmd"), **step)
        time.sleep(args.seconds)
    finally:
        if not args.keep:
            run_dev(args.build, args.instance, "stop")
    parsed = parse(log, args.vsync_ms)
    report.doc["summary"] = parsed
    add_metrics(report, args.name or "qsg", parsed)
    report.finish(args.output, args.provisional)


def add_metrics(report, name, parsed):
    report.add(hc.result(name, "renderer_total_p95", "ms", [parsed["renderer_total_ms"].get("p95")], "lower",
                         {"histogram": parsed["renderer_histogram"], "stats": parsed["renderer_total_ms"]}))
    if parsed["renderloop_frame_ms"].get("count"):
        report.add(hc.result(name, "renderloop_frame_p95", "ms", [parsed["renderloop_frame_ms"]["p95"]], "lower",
                             {"histogram": parsed["renderloop_histogram"]}))
    report.add(hc.result(name, "hitches", "frame", [parsed["hitches"]], "lower",
                         {"frames": parsed["frames"], "period_ms": parsed["period_ms"]}))
    if parsed["hitch_ms_per_s"] is not None:
        report.add(hc.result(name, "hitch_time_ratio", "ms/s", [parsed["hitch_ms_per_s"]], "lower"))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subs = p.add_subparsers(dest="cmd", required=True)
    e = subs.add_parser("env")
    e.add_argument("--shell", action="store_true", help="print export lines")
    e.set_defaults(func=lambda a: print("\n".join(("export %s='%s'" if a.shell else "%s=%s") % kv
                                                  for kv in environment().items())))

    def launch_opts(q):
        q.add_argument("--build", required=True, help="CMake build directory (contains bin/kdenlive.app)")
        q.add_argument("--instance", default="qsg", help="KDL_INSTANCE name, unique to you")
        q.add_argument("--open", help="project to open after start")

    la = subs.add_parser("launch")
    launch_opts(la)

    def do_launch(a):
        print(run_dev(a.build, a.instance, "start", environment()).strip())
        if a.open:
            kdl(run_dir(a.build, a.instance) + ".sock", "open", path=os.path.abspath(a.open))
    la.set_defaults(func=do_launch)

    r = subs.add_parser("run")
    launch_opts(r)
    r.add_argument("--script", help="JSON list of kdlctl steps, e.g. [{\"cmd\":\"wheel\",\"target\":\"timeline\","
                   "\"dy\":-120},{\"sleep\":0.5}]")
    r.add_argument("--seconds", type=float, default=5.0, help="extra wait after the script")
    r.add_argument("--settle", type=float, default=5.0, help="wait after --open")
    r.add_argument("--keep", action="store_true", help="leave the copy running")
    r.add_argument("--vsync-ms", type=float)
    r.add_argument("--name", default="")
    r.add_argument("--provisional", action="store_true")
    r.add_argument("-o", "--output", default="-")
    r.set_defaults(func=cmd_run)

    pa = subs.add_parser("parse")
    pa.add_argument("log")
    pa.add_argument("--vsync-ms", type=float)
    pa.add_argument("--name", default="")
    pa.add_argument("--provisional", action="store_true")
    pa.add_argument("-o", "--output", default="-")

    def do_parse(a):
        report = hc.Report("qsg_timing", {"log": a.log})
        parsed = parse(a.log, a.vsync_ms)
        report.doc["summary"] = parsed
        add_metrics(report, a.name or "qsg", parsed)
        report.finish(a.output, a.provisional)
    pa.set_defaults(func=do_parse)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
