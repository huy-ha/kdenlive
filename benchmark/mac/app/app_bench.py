#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Kdenlive contributors
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""End-to-end application timings through the in-app automation server (src/agent/automationserver.*).

Scenarios (see SCENARIOS.md):
  startup   S1: process exec -> automation socket answers ping (wall clock, polled every 20 ms). The process
            start time comes from the kernel (sysctl kern.proc.pid, microseconds), so the run-dev.sh shell and
            settings set-up before exec are reported separately as launcher_s. The automation server starts
            after MainWindow::show() (main.cpp, after initGUI) and answers only once the event loop runs, so
            the window is always visible when the socket answers: "window visible" is not a separate metric
            (recorded per run as window_visible_at_socket). The first run after a build is the cold dyld /
            file-cache launch: --warmup N discards N launches first, and the result also carries run 1
            separately (cold_socket_s) when --warmup is 0.
  open      S2: "open" a project -> document URL switched, every bin clip ready, timeline populated
            (then the copy is stopped; each repeat is a fresh launch, so the open is "warm file cache, cold app")

  app_bench.py startup --build B [--instance I] [--repeat 5] [-o out.json]
  app_bench.py open --build B --project P.kdenlive [--instance I] [--repeat 3] [-o out.json]

Each repeat starts its own copy with agentic/run-dev.sh (own socket, log, settings file) and stops it again.
Pass a COPY of a project (opening writes a .lock file beside it and may update thumbnails).
"""
import argparse
import ctypes
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness_common as hc  # noqa: E402
import qsg_timing as qt  # noqa: E402  (run_dev, run_dir, kdl)

POLL = 0.02


class _Timeval(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_usec", ctypes.c_int32)]


def process_start_wall(pid):
    """Process start time (time.time() scale) from sysctl kern.proc.pid: kinfo_proc
    begins with extern_proc, whose first member is p_starttime (struct timeval)."""
    try:
        libc = ctypes.CDLL("/usr/lib/libc.dylib", use_errno=True)
        mib = (ctypes.c_int * 4)(1, 14, 1, int(pid))  # CTL_KERN, KERN_PROC, KERN_PROC_PID
        buf = ctypes.create_string_buffer(1024)
        size = ctypes.c_size_t(len(buf))
        if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, 0) != 0 or size.value < ctypes.sizeof(_Timeval):
            return None
        tv = _Timeval.from_buffer_copy(buf.raw[: ctypes.sizeof(_Timeval)])
        return tv.tv_sec + tv.tv_usec / 1e6 if tv.tv_sec else None
    except (OSError, AttributeError, ValueError):
        return None


def try_kdl(sock, cmd, **args):
    try:
        return qt.kdl(sock, cmd, timeout=5.0, **args)
    except (OSError, ValueError, RuntimeError):
        return None


def launch(build, instance):
    """Start a copy; return (t0, socket, run_dir, Popen of run-dev.sh)."""
    exe = os.path.join(build, "bin", "kdenlive.app", "Contents", "MacOS", "kdenlive")
    if not os.path.exists(exe):
        hc.die("no application at %s: build it first (agentic/dev/build.sh all %s)" % (exe, build))
    rdir = qt.run_dir(build, instance)
    sock = rdir + ".sock"
    if os.path.exists(os.path.join(rdir, "pid")):
        qt.run_dev(build, instance, "stop")
    env = dict(os.environ, KDL_BUILD=build, KDL_INSTANCE=instance)
    script = os.path.join(qt.worktree_root(), "agentic", "run-dev.sh")
    t0 = time.time()  # wall clock: compared with the kernel's process start time
    proc = subprocess.Popen([script, "start"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return t0, sock, rdir, proc


def wait_for(predicate, timeout, what):
    """Poll; return (time.time() when the predicate first held, its value)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return time.time(), value
        time.sleep(POLL)
    raise TimeoutError("timed out after %.0f s waiting for %s" % (timeout, what))


def main_window_visible(sock):
    res = try_kdl(sock, "windows")
    if not res:
        return None
    for w in res.get("windows", []):
        if w.get("class") == "MainWindow" and w.get("visible", True):
            return w
    return None


def one_startup(args, i):
    t0, sock, rdir, proc = launch(args.build, args.instance)
    try:
        t_sock, pong = wait_for(lambda: os.path.exists(sock) and try_kdl(sock, "ping"), args.timeout, "socket ping")
        visible = bool(main_window_visible(sock))
        proc.wait(timeout=30)
        t_exec = process_start_wall(pong.get("pid", 0))
        run = {"socket_from_launch_s": t_sock - t0, "window_visible_at_socket": visible}
        if t_exec:
            run["launcher_s"] = t_exec - t0
            run["socket_s"] = t_sock - t_exec
        else:
            run["socket_s"] = t_sock - t0
            run["note"] = "process start time unavailable: socket_s includes run-dev.sh"
        return run
    finally:
        qt.run_dev(args.build, args.instance, "stop")


def project_ready(sock, path):
    res = try_kdl(sock, "project", clips=False)
    if not res or os.path.realpath(res.get("url", "")) != os.path.realpath(path):
        return None
    clips = res.get("binClips", [])
    if not clips or not all(c.get("ready") for c in clips):
        return None
    timelines = res.get("timelines", [])
    count = sum(t.get("clipCount", 0) for tl in timelines for t in tl.get("tracks", []))
    return {"bin_clips": len(clips), "timeline_clips": count} if count else None


def one_open(args, i):
    t0, sock, rdir, proc = launch(args.build, args.instance)
    try:
        wait_for(lambda: os.path.exists(sock) and main_window_visible(sock), args.timeout, "main window")
        proc.wait(timeout=30)
        time.sleep(args.idle)  # let start-up work (thumbnails of the empty project, plugin scans) settle
        t_open = time.time()
        qt.kdl(sock, "open", path=os.path.abspath(args.project))
        t_ready, info = wait_for(lambda: project_ready(sock, args.project), args.timeout, "project ready")
        return dict(info, open_s=t_ready - t_open, startup_s=t_open - t0 - args.idle)
    finally:
        qt.run_dev(args.build, args.instance, "stop")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("scenario", choices=["startup", "open"])
    p.add_argument("--build", required=True)
    p.add_argument("--instance", default="appbench")
    p.add_argument("--project")
    p.add_argument("--repeat", type=int, default=3)
    p.add_argument("--warmup", type=int, default=0, help="launches to run and discard first (cold dyld / file cache)")
    p.add_argument("--timeout", type=float, default=180.0)
    p.add_argument("--idle", type=float, default=3.0, help="open: seconds to wait after the window appears")
    p.add_argument("--name", default="")
    p.add_argument("--provisional", action="store_true")
    p.add_argument("-o", "--output", default="-")
    args = p.parse_args(argv)
    if args.scenario == "open" and (not args.project or not os.path.exists(args.project)):
        hc.die("open needs --project with an existing .kdenlive file (pass a copy)")
    report = hc.Report("app_bench", {k: v for k, v in vars(args).items()},
                       source_kind="real" if args.scenario == "open" else "synthetic")
    runs, discarded = [], []
    for i in range(args.warmup + args.repeat):
        r = one_startup(args, i) if args.scenario == "startup" else one_open(args, i)
        r["loadavg_1m"] = round(hc.loadavg()[0], 2)
        (discarded if i < args.warmup else runs).append(r)
        print("  %s %s %d: %s" % (args.scenario, "warm-up" if i < args.warmup else "run", i + 1,
                                            ", ".join("%s=%.2f" % (k, v) if isinstance(v, float) else "%s=%s" % (k, v)
                                                      for k, v in r.items())), file=sys.stderr)
    name = args.name or ("S1-startup" if args.scenario == "startup" else
                         "S2-open/" + os.path.splitext(os.path.basename(args.project))[0])
    if args.scenario == "startup":
        extra = {"runs": runs, "warmup_runs": discarded,
                 "method": "exec (kernel process start time) -> automation socket answers ping; the main window "
                           "is shown before the server starts"}
        report.add(hc.result(name, "socket_ready", "s", [r["socket_s"] for r in runs], "lower", extra))
        if "launcher_s" in runs[0]:
            report.add(hc.result(name, "launcher_overhead", "s", [r.get("launcher_s", 0) for r in runs], "lower",
                                 {"what": "run-dev.sh start until exec of the application (not the app)"}))
        if not args.warmup and len(runs) > 1:
            # Run 1 is the cold launch: report it alone and the rest as warm.
            report.add(hc.result(name, "socket_ready_cold", "s", [runs[0]["socket_s"]], "lower"))
            report.add(hc.result(name, "socket_ready_warm", "s", [r["socket_s"] for r in runs[1:]], "lower"))
    else:
        report.add(hc.result(name, "project_ready", "s", [r["open_s"] for r in runs], "lower", {"runs": runs}))
    report.finish(args.output, args.provisional)


if __name__ == "__main__":
    main()
