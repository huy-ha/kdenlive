#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Crash reproducer: what the cards and agents do while the artist watches the timeline play.

  python3 agentic/dev/tooltests/playstress.py --socket /tmp/kdl-twotier-<instance>.sock --out /some/scratch/dir \
      [--minutes 5] [--threads 6] [--ops frame_full,frame_fast,render_frame,trim,sheet,panel,grade,undo,save,switch,restore]

or let it start / restart the application itself and measure the time to the first crash over several runs:

  python3 agentic/dev/tooltests/playstress.py --build /path/to/_build/x --instance hunt --out DIR --runs 10 --minutes 5

Synthetic media only (ffmpeg test patterns with tones; two of them 4K so that decoding is real). Setup: a document with a
sequence of 30 clips on two video tracks (their audio on the audio tracks), a second sequence, a proposal copy, all open
in tabs. Then the project monitor loops playback while --threads client threads hammer the chosen operations.
Exit code 0 when the application survived every run; 1 when it crashed (the crash log path is printed).

Teardown reproducer (sequences closed, rebuilt, switched and the document replaced while the viewer plays; it crashed on
consumer_read_ahead_thread in mlt_tractor.c producer_get_frame until the project monitor was parked around those
changes, Monitor::park()):

  python3 agentic/dev/tooltests/playstress.py --build ... --instance hunt --out DIR --runs 3 --minutes 5 --threads 12 \
      --ops restore,switch,save,undo,frame_full,sheet

--stall N measures what the parking costs the artist (playback stop per switch, undo/redo of a copy, restore).
Quitting while tools render: quitstress.py.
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
from scenario import Editor, ffmpeg  # noqa: E402

ALL_OPS = ["frame_full", "frame_fast", "render_frame", "trim", "sheet", "panel", "grade", "undo", "save", "switch", "restore"]
USER = {"actor": "user", "origin": "qml:playstress"}
HERE = os.path.dirname(os.path.abspath(__file__))
RUN_DEV = os.path.normpath(os.path.join(HERE, "..", "..", "run-dev.sh"))


def make_media(out):
    ff = ffmpeg()
    specs = [("ps-bars.mp4", "smptehdbars=size=1920x1080:rate=25", 440),
             ("ps-pattern.mp4", "testsrc2=size=1920x1080:rate=25", 550),
             ("ps-mandel.mp4", "mandelbrot=size=1920x1080:rate=25", 660),
             ("ps-life.mp4", "testsrc=size=1920x1080:rate=25", 770),
             ("ps-4k-a.mp4", "testsrc2=size=3840x2160:rate=25", 330),
             ("ps-4k-b.mp4", "smptehdbars=size=3840x2160:rate=25", 220)]
    paths = []
    for name, src, hz in specs:
        p = os.path.join(out, name)
        paths.append(p)
        if not os.path.exists(p):
            subprocess.run([ff, "-y", "-v", "error", "-f", "lavfi", "-i", src, "-f", "lavfi", "-i", "sine=frequency=%d:sample_rate=48000" % hz,
                            "-t", "12", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "25", "-c:a", "aac", "-ac", "2",
                            "-shortest", p + ".part.mp4"], check=True)
            os.rename(p + ".part.mp4", p)
    return paths


class Dead(Exception):
    pass


class Stress:
    def __init__(self, a, ed):
        self.a, self.ed = a, ed
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.counts = {}
        self.errors = {}
        self.dead = None
        self.seqs = []      # uuids: main, second, proposal copy
        self.clips = {}     # uuid -> [clip ids on video tracks]
        self.doc = os.path.join(a.out, "playstress.kdenlive")

    def call(self, tool, args=None, ctx=None, timeout=300):
        try:
            r = self.ed.call(tool, args, ctx, timeout=timeout)
        except (ConnectionError, FileNotFoundError, OSError, ValueError) as e:
            if not self.alive():
                raise Dead("%s: %s" % (tool, e))
            r = {"ok": False, "error": "client: %s" % e}
        return r

    def ok(self, tool, args=None, ctx=None):
        r = self.call(tool, args, ctx)
        if not r.get("ok"):
            raise RuntimeError("%s failed: %s" % (tool, r.get("error")))
        return r["result"]

    def alive(self):
        if self.a.pid:
            try:
                os.kill(self.a.pid, 0)
                return True
            except OSError:
                return False
        try:
            self.ed.call("app.ping", timeout=20)
            return True
        except Exception:
            return False

    def setup(self, media):
        ed = self
        ed.ok("project.create", {"width": 1920, "aspect": "16:9", "fps": 25, "path": self.doc, "discard": True})
        r = ed.ok("library.import", {"paths": media, "folder": "Stress"})
        bins = [c["bin"] for c in r["clips"] + r["existing"]]
        main = ed.ok("sequence.create", {"name": "Stress main", "folder": "Stress"})["uuid"]
        rnd = random.Random(7)
        for track in ("V1", "V2"):
            items = []
            for i in range(15):
                s = rnd.randrange(0, 200)
                items.append({"binId": bins[(i + (track == "V2")) % len(bins)], "in": s, "out": s + rnd.randrange(25, 75)})
            ed.ok("sequence.append", {"sequence": main, "track": track, "items": items})
        second = ed.ok("sequence.create", {"name": "Stress second", "folder": "Stress"})["uuid"]
        ed.ok("sequence.append", {"sequence": second, "items": [{"binId": b, "in": 10, "out": 80} for b in bins * 2]})
        seqs = [main, second]
        try:
            p = ed.ok("proposal.begin", {"sequence": main, "request": "stress copy"})
            pu = p.get("sequence") or p.get("uuid") or p.get("copy")
            if isinstance(pu, dict):
                pu = pu.get("uuid")
            if pu:
                seqs.append(pu)
        except RuntimeError as e:
            print("   (no proposal copy: %s)" % e)
        for s in seqs:
            self.call("sequence.activate", {"sequence": s})
        self.call("sequence.activate", {"sequence": main})
        ed.ok("project.save", {"path": self.doc})
        self.seqs = seqs
        self.refresh()

    def refresh(self):
        clips = {}
        for s in self.seqs:
            r = self.call("sequence.get", {"sequence": s})
            if r.get("ok"):
                clips[s] = [c["id"] for c in r["result"]["clips"] if c["track"].startswith("V")]
        with self.lock:
            self.clips = clips

    def pick(self, rnd):
        with self.lock:
            s = self.seqs[0] if rnd.random() < 0.7 else rnd.choice(self.seqs)
            ids = self.clips.get(s) or [0]
        return s, rnd.choice(ids)

    # ---- operations ----
    def op(self, name, rnd):
        s, cid = self.pick(rnd)
        pos = rnd.randrange(0, 600)
        if name == "frame_full":
            return self.call("monitor.frame", {"sequence": s, "position": pos, "width": 960, "quality": "full"}, USER)
        if name == "frame_fast":
            return self.call("monitor.frame", {"sequence": s, "position": pos, "width": 640, "quality": "fast"}, USER)
        if name == "render_frame":
            # the trim card's exact frame: a source frame of a timeline clip, rendered through the sequence when visible
            return self.call("monitor.render_frame", {"sequence": s, "clipId": cid, "frame": rnd.randrange(0, 250), "width": 480,
                                                      "quality": "full"}, USER)
        if name == "trim":
            f = rnd.randrange(0, 150)
            return self.call("monitor.trim_media", {"sequence": s, "clipId": cid, "kind": rnd.choice(["strip", "wave"]), "from": f, "to": f + 50,
                                                    "width": 600, "height": 48}, USER)
        if name == "sheet":
            return self.call("monitor.contact_sheet", {"sequence": s, "at": "even", "count": 8, "cellWidth": 240,
                                                       "quality": rnd.choice(["fast", "full"])})
        if name == "panel":
            return self.call("ui.open_panel", {"panel": rnd.choice(["trim", "color"]), "sequence": s, "clipId": cid})
        if name == "grade":
            return self.call("grade.set", {"sequence": s, "clipId": cid, "grade": {"exposure": round(rnd.uniform(-0.8, 0.8), 2)}, "label": "stress"}, USER)
        if name == "undo":
            return self.call("project.undo_stack", {"do": rnd.choice(["undo", "undo", "redo", "redo", "redo"])}, USER)
        if name == "save":
            return self.call("project.save", {"path": self.doc})
        if name == "switch":
            r = self.call("sequence.activate", {"sequence": rnd.choice(self.seqs)})
            self.play()
            return r
        if name == "restore":
            r = self.call("project.open", {"path": self.doc, "discard": True})
            self.refresh()
            self.play()
            return r
        raise ValueError(name)

    def play(self):
        self.call("monitor.play_range", {"from": random.randrange(0, 300), "to": 1500})

    def worker(self, i, ops):
        rnd = random.Random(1000 + i)
        try:
            while not self.stop.is_set():
                name = rnd.choice(ops)
                r = self.op(name, rnd)
                with self.lock:
                    self.counts[name] = self.counts.get(name, 0) + 1
                    if not r.get("ok"):
                        self.errors.setdefault(name, []).append((r.get("error") or "")[:100])
                if self.a.intensity < 1.0:
                    time.sleep((1.0 - self.a.intensity) * 2 * rnd.random())
        except Dead as e:
            self.dead = self.dead or str(e)
            self.stop.set()

    def looper(self):
        try:
            while not self.stop.is_set():
                self.play()
                self.stop.wait(8)
                if not self.alive():
                    self.dead = self.dead or "the application died"
                    self.stop.set()
        except Dead as e:
            self.dead = self.dead or str(e)
            self.stop.set()

    def run(self, minutes, ops, threads):
        t0 = time.monotonic()
        ts = [threading.Thread(target=self.looper, daemon=True)]
        ts += [threading.Thread(target=self.worker, args=(i, ops), daemon=True) for i in range(threads)]
        for t in ts:
            t.start()
        deadline = t0 + minutes * 60
        while not self.stop.is_set() and time.monotonic() < deadline:
            self.stop.wait(5)
            if self.a.verbose:
                print("   %5.0f s %s" % (time.monotonic() - t0, self.counts), flush=True)
        self.stop.set()
        for t in ts:
            t.join(timeout=320)
        return time.monotonic() - t0


def timing(st, n):
    """Median and worst time of the hands-on exact pictures, with the viewer idle and while it plays."""
    rnd = random.Random(5)
    calls = [("monitor.frame full 960", lambda s, c: st.call("monitor.frame", {"sequence": s, "position": rnd.randrange(0, 600), "width": 960, "quality": "full"}, USER)),
             ("trim card exact frame (monitor.render_frame full 480)",
              lambda s, c: st.call("monitor.render_frame", {"sequence": s, "clipId": c, "frame": rnd.randrange(0, 250), "width": 480, "quality": "full"}, USER)),
             ("monitor.contact_sheet full 8 cells", lambda s, c: st.call("monitor.contact_sheet", {"sequence": s, "at": "even", "count": 8, "cellWidth": 240, "quality": "full"}))]
    for playing in (False, True):
        if playing:
            st.play()
        else:
            st.call("monitor.pause", {})
        for name, fn in calls:
            ts, fails = [], 0
            for _ in range(n):
                s, c = st.seqs[0], rnd.choice(st.clips[st.seqs[0]])
                t0 = time.monotonic()
                r = fn(s, c)
                ts.append(time.monotonic() - t0)
                fails += not r.get("ok")
                if playing:
                    st.play()
            ts.sort()
            print("   TIMING %-8s %-55s median %.2f s  worst %.2f s  (%d calls, %d failed)" % ("playing" if playing else "idle", name, ts[len(ts) // 2], ts[-1], n, fails), flush=True)


def stall(st, n):
    """How long the artist's playback stops for the operations that park the project monitor (Monitor::park(): the
    consumer is stopped before a timeline is closed, rebuilt, switched or the document replaced, and restarted after).
    The application logs each park ("project monitor parked N ms"); one operation at a time, the viewer playing."""
    import re
    rnd = random.Random(9)

    def parked(since):
        r = st.ok("debug.log", {"since": since, "grep": "project monitor parked"})
        return [int(m) for m in re.findall(r"parked (\d+) ms", r.get("text", ""))], int(r.get("lastSeq", since))

    seq = int(st.ok("debug.log", {"tail": 1}).get("lastSeq", 0))
    ops = [("sequence switch (sequence.activate)", lambda: st.call("sequence.activate", {"sequence": rnd.choice(st.seqs[1:] or st.seqs)}, USER)),
           ("undo + redo of the proposal copy", lambda: (st.call("project.undo_stack", {"do": "undo"}, USER), st.call("project.undo_stack", {"do": "redo"}, USER))),
           ("document restore (project.open, same file)", lambda: st.call("project.open", {"path": st.doc, "discard": True}))]
    for name, fn in ops:
        ms, wall = [], []
        for _ in range(n):
            st.call("sequence.activate", {"sequence": st.seqs[0]}, USER)
            time.sleep(0.6)  # the viewer takes a newly shown sequence 250 ms later (Monitor::updateTimelineProducer), pausing it
            st.play()
            time.sleep(1.0)
            _, seq = parked(seq)
            t0 = time.monotonic()
            fn()
            wall.append(time.monotonic() - t0)
            time.sleep(0.5)
            got, seq = parked(seq)
            ms += got
            st.refresh()
        ms.sort()
        wall.sort()
        print("   STALL %-45s parks %3d  median %4d ms  worst %4d ms  (call median %.2f s)" % (name, len(ms), ms[len(ms) // 2] if ms else 0, ms[-1] if ms else 0, wall[len(wall) // 2]), flush=True)


def crash_reports_since(t):
    d = os.path.expanduser("~/Library/Logs/DiagnosticReports")
    return sorted(p for p in glob.glob(os.path.join(d, "kdenlive-*.ips")) if os.path.getmtime(p) >= t)


def app_ctl(a, verb):
    env = dict(os.environ, KDL_BUILD=a.build, KDL_INSTANCE=a.instance)
    env.update(dict(kv.split("=", 1) for kv in a.env))
    r = subprocess.run(["bash", RUN_DEV, verb], env=env, capture_output=True, text=True)
    return r.stdout + r.stderr


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket")
    ap.add_argument("--out", required=True)
    ap.add_argument("--build", help="start the application from this build (with --instance) for each run")
    ap.add_argument("--instance", default="hunt")
    ap.add_argument("--env", action="append", default=[], help="KEY=VALUE for the application's environment (with --build)")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--minutes", type=float, default=5)
    ap.add_argument("--threads", type=int, default=6)
    ap.add_argument("--intensity", type=float, default=1.0, help="1 = no pause between calls; lower adds random pauses")
    ap.add_argument("--ops", default=",".join(ALL_OPS))
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--timing", type=int, default=0, help="instead of the stress: time N calls each of the exact-frame tools, idle and playing")
    ap.add_argument("--stall", type=int, default=0, help="instead of the stress: measure the playback stall of N sequence switches, "
                    "undo/redo of a sequence copy and document restores")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ops = [o for o in a.ops.split(",") if o]
    bad = [o for o in ops if o not in ALL_OPS]
    if bad:
        sys.exit("unknown operations: %s" % bad)
    random.seed(a.seed)
    media = make_media(a.out)
    if a.build:
        a.socket = "/tmp/kdl-%s-%s.sock" % (os.path.basename(a.build.rstrip("/")), a.instance)
    if not a.socket:
        sys.exit("--socket or --build")
    results = []
    for run in range(a.runs):
        a.pid = None
        if a.build:
            app_ctl(a, "stop")
            print(app_ctl(a, "start").strip().splitlines()[-1])
            pidf = "/tmp/kdl-%s-%s/pid" % (os.path.basename(a.build.rstrip("/")), a.instance)
            a.pid = int(open(pidf).read())
        st = Stress(a, Editor(a.socket))
        started = time.time()
        print("run %d: setup" % (run + 1), flush=True)
        try:
            st.setup(media)
        except Dead as e:
            st.dead = "during setup: %s" % e
        except RuntimeError as e:
            if st.alive():
                print("   setup failed: %s" % e)
                results.append(("setup-failed", 0))
                continue
            st.dead = "during setup: %s" % e
        elapsed = 0.0
        if a.stall and not st.dead:
            stall(st, a.stall)
            if a.build:
                app_ctl(a, "stop")
            continue
        if a.timing and not st.dead:
            timing(st, a.timing)
            if a.build:
                app_ctl(a, "stop")
            continue
        if not st.dead:
            print("run %d: %s for %.1f min, %d threads, ops %s" % (run + 1, "stress", a.minutes, a.threads, ",".join(ops)), flush=True)
            elapsed = st.run(a.minutes, ops, a.threads)
        if st.dead or not st.alive():
            time.sleep(8)
            reps = crash_reports_since(started)
            print("   CRASH after %.0f s (%s); calls %s; reports %s" % (elapsed, st.dead, st.counts, reps or "none yet"), flush=True)
            results.append(("crash", elapsed))
        else:
            errs = {k: (len(v), v[-1]) for k, v in st.errors.items()}
            print("   survived %.0f s; calls %s; failed calls %s" % (elapsed, st.counts, errs), flush=True)
            results.append(("ok", elapsed))
        if a.build:
            app_ctl(a, "stop")
    crashes = [t for k, t in results if k == "crash"]
    print("SUMMARY: %d runs, %d crashes; seconds to crash %s; survived %s" %
          (len(results), len(crashes), [round(t) for t in crashes], [round(t) for k, t in results if k == "ok"]))
    return 1 if crashes else 0


if __name__ == "__main__":
    sys.exit(main())
