#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Crash reproducer: the artist quits (gracefully) while the timeline plays and the cards' exact-frame tools render.

  python3 agentic/dev/tooltests/quitstress.py --build /path/to/_build/x --instance quit --out DIR [--quits 12] [--threads 6]

Each round starts the application (hidden), builds playstress.py's synthetic document (saved, so the quit asks nothing),
plays the main sequence, lets --threads client threads render exact frames, trim-card frames and full contact sheets
(each of these loads the sequence's XML and decodes on a worker thread), then asks for a normal quit after a random
1-6 s. A worker that still held MLT producers or frames when MLT's factory and caches were closed crashed in
mlt_cache_item_close() or in the XML producer. Reports per round: quit time, whether it crashed or hung.
Exit code 0 when no round crashed or hung.
"""
import argparse
import glob
import os
import random
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from playstress import USER, Stress, app_ctl, crash_reports_since, make_media  # noqa: E402
from scenario import Editor  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--build", required=True)
    ap.add_argument("--instance", default="quit")
    ap.add_argument("--out", required=True)
    ap.add_argument("--env", action="append", default=[])
    ap.add_argument("--quits", type=int, default=12)
    ap.add_argument("--threads", type=int, default=6)
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--max-quit", type=float, default=20.0, help="seconds after which a quit counts as hung")
    a = ap.parse_args()
    a.intensity, a.verbose, a.pid = 1.0, False, None
    os.makedirs(a.out, exist_ok=True)
    media = make_media(a.out)
    name = "%s-%s" % (os.path.basename(a.build.rstrip("/")), a.instance)
    sock, run = "/tmp/kdl-%s.sock" % name, "/tmp/kdl-%s" % name
    rnd = random.Random(a.seed)
    crashes, hangs, times = 0, 0, []
    for it in range(a.quits):
        app_ctl(a, "stop")
        print(app_ctl(a, "start").strip().splitlines()[-1], flush=True)
        a.pid = int(open(os.path.join(run, "pid")).read())
        started = time.time()
        st = Stress(a, Editor(sock))
        st.setup(media)
        st.play()
        stop = threading.Event()

        def worker(i):
            r = random.Random(100 * it + i)
            ops = ["frame_full", "render_frame", "sheet", "frame_full"]
            while not stop.is_set():
                try:
                    st.op(r.choice(ops), r)
                except Exception:
                    return

        ts = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(a.threads)]
        for t in ts:
            t.start()
        time.sleep(rnd.uniform(1, 6))
        t0 = time.monotonic()
        try:
            st.ed.call("app.quit", {"force": False}, USER, timeout=10)
        except Exception:
            pass
        while time.monotonic() - t0 < a.max_quit:
            try:
                os.kill(a.pid, 0)
            except OSError:
                break
            time.sleep(0.05)
        quit_s = time.monotonic() - t0
        stop.set()
        for t in ts:
            t.join(timeout=30)
        try:
            os.kill(a.pid, 0)
            hung = True
        except OSError:
            hung = False
        logs = sorted(glob.glob(os.path.join(run, "app-*.log")), key=os.path.getmtime)
        log = open(logs[-1], errors="replace").read() if logs else ""
        time.sleep(3)
        reps = [p for p in crash_reports_since(started) if ('"pid":%d' % a.pid) in open(p, errors="replace").read().replace(" ", "")]
        crashed = "agentic crash handler" in log or bool(reps)
        joined = [l for l in log.splitlines() if "MLT workers" in l]
        crashes += crashed
        hangs += hung
        if not crashed and not hung:
            times.append(quit_s)
        print("quit %2d: %s after %.2f s%s %s" % (it + 1, "HUNG" if hung else ("CRASHED" if crashed else "clean"), quit_s,
                                                 (" " + reps[0]) if reps else "", joined[-1].split("agentic: ")[-1] if joined else ""), flush=True)
        app_ctl(a, "stop")
    times.sort()
    print("SUMMARY: %d quits, %d crashed, %d hung; clean quit time median %.2f s, worst %.2f s" %
          (a.quits, crashes, hangs, times[len(times) // 2] if times else 0, times[-1] if times else 0))
    return 1 if crashes or hangs else 0


if __name__ == "__main__":
    sys.exit(main())
