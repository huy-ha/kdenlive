#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""What the structured edit trace and contact sheets cost on the GUI thread of a large project.

  KDL_BUILD=... KDL_INSTANCE=tt agentic/run-dev.sh start
  python3 agentic/dev/tooltests/tracecost.py --socket /tmp/kdl-agentic-tt.sock --out /some/scratch/dir [--clips 2000] [--report]

Builds (once, cached as <out>/bench.kdenlive) a synthetic document: 60 tiny generated clips in the bin, one sequence of
--clips clips on V1 with three effects each (brightness, gamma, lift/gain), 200 of them grouped. Then, with the developer
tools debug.trace_stats (GUI-thread time of src/agent/timelinetrace.cpp) and debug.param_step (one merge step of an
effect-panel slider):

  - one full trace snapshot (reported only);
  - ordinary edits (move, trim, add an effect, a parameter, guide, group, undo, redo): GUI-thread trace time per edit
    must stay under 5 ms, and the edit must still appear in the trace with the right op;
  - a 3 s slider drag (90 merge steps): no snapshot while the gesture lasts, one timeline.edit at its end that holds the
    value before the gesture and after it;
  - selecting everything (the transient selection group) must not be traced as a group, an explicit group must;
  - monitor.contact_sheet with 200 positions is refused with a plain message; 64 cells of 1920 px are scaled down to a
    bounded sheet, and the GUI thread keeps answering app.ping while it is made.

Exit code 0 when every check passed. --report prints the numbers only (no budget checks), for before / after tables.
With KDL_TRACE_VERIFY=1 in the application's environment every partial read is also compared with a full snapshot
(debug.trace_stats verified / mismatches); run with --report then, and this script checks that none differed.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenario import Editor, FAILS, check, ffmpeg  # noqa: E402

BUDGET_MS = 5.0
USER = {"actor": "user", "origin": "tracecost"}


def make_media(out, n=60):
    d = os.path.join(out, "media")
    os.makedirs(d, exist_ok=True)
    paths = []
    for i in range(n):
        p = os.path.join(d, "c%03d.mp4" % i)
        paths.append(p)
        if os.path.exists(p):
            continue
        subprocess.run([ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=192x108:rate=24000/1001", "-vf",
                        "hue=h=%d" % (i * 6), "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "12", p], check=True)
    return paths


def trace_edits(ed, since_seq):
    lines = ed.ok("trace.tail", {"n": 400, "type": "timeline.edit"})
    evs = []
    for l in lines.get("lines", lines.get("events", [])):
        e = json.loads(l) if isinstance(l, str) else l
        if e.get("seq", 0) > since_seq:
            evs.append(e)
    return evs


def last_seq(ed):
    lines = ed.ok("trace.tail", {"n": 1})
    ls = lines.get("lines", lines.get("events", []))
    if not ls:
        return 0
    e = json.loads(ls[-1]) if isinstance(ls[-1], str) else ls[-1]
    return e.get("seq", 0)


class Pinger:
    """Measures how long the GUI thread stays unresponsive: app.ping every 20 ms, the longest round trip."""

    def __init__(self, sock):
        self.ed = Editor(sock)
        self.worst = 0.0
        self.stop = False
        self.t = threading.Thread(target=self.run, daemon=True)

    def run(self):
        while not self.stop:
            t0 = time.time()
            try:
                self.ed.call("app.ping", timeout=60)
            except Exception:
                pass
            self.worst = max(self.worst, time.time() - t0)
            time.sleep(0.02)

    def __enter__(self):
        self.t.start()
        return self

    def __exit__(self, *a):
        self.stop = True
        self.t.join()


def build(ed, out, nclips):
    doc = os.path.join(out, "bench-%d.kdenlive" % nclips)
    if os.path.exists(doc):
        ed.ok("project.open", {"path": doc, "discard": True}, timeout=900)
        time.sleep(3)
        return doc
    media = make_media(out)
    ed.ok("project.create", {"width": 1920, "height": 1080, "fps": "24000/1001", "discard": True})
    r = ed.ok("library.import", {"paths": media, "folder": "Bench"}, timeout=600)
    bins = [c["bin"] for c in r["clips"] + r["existing"]]
    s = ed.ok("sequence.create", {"name": "Bench", "videoTracks": 1, "audioTracks": 1})
    seq = s["uuid"]
    items = [{"binId": bins[i % len(bins)], "in": 0, "out": 11} for i in range(nclips)]
    r = ed.ok("sequence.append", {"sequence": seq, "items": items}, timeout=1800)
    ids = r["clipIds"]
    ed.ok("sequence.activate", {"sequence": seq})
    t0 = time.time()
    for k, cid in enumerate(ids):
        ed.ok("sequence.add_effect", {"clipId": cid, "effect": "brightness", "params": {"level": 1.0}})
        ed.ok("sequence.add_effect", {"clipId": cid, "effect": "gamma"})
        ed.ok("sequence.add_effect", {"clipId": cid, "effect": "lift_gamma_gain"})
        if k % 200 == 0:
            print("    effects on %d / %d clips (%.0f s)" % (k, len(ids), time.time() - t0), flush=True)
    lo = nclips // 20
    ed.ok("ui.select", {"sequence": seq, "clipIds": ids[lo:lo + min(200, nclips // 2)]})
    ed.ok("ui.trigger", {"name": "group_clip"})
    ed.ok("ui.select", {"sequence": seq, "clipIds": []})
    ed.ok("project.save", {"path": doc})
    return doc


def edit_cost(ed, what, fn, wait=1.1):
    since = last_seq(ed)
    ed.ok("debug.trace_stats", {"reset": True})
    fn()
    time.sleep(wait)
    ed.ok("app.ping")
    st = ed.ok("debug.trace_stats")
    evs = trace_edits(ed, since)
    kinds = sorted({k for e in evs for k in e.get("data", e).get("kinds", [])})
    return st, kinds


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--clips", type=int, default=2000)
    ap.add_argument("--report", action="store_true", help="numbers only, no budget checks")
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    ed = Editor(a.socket)
    numbers = {}

    print("1. the benchmark document (%d clips x 3 effects, 200 grouped)" % a.clips)
    t0 = time.time()
    build(ed, out, a.clips)
    seqs = {s["name"]: s for s in ed.ok("sequence.list")["sequences"]}
    seq = seqs["Bench"]["uuid"]
    ed.ok("sequence.activate", {"sequence": seq})
    g = ed.ok("sequence.get", {"sequence": seq})
    vclips = [c for c in g["clips"] if c["track"].startswith("V")]
    print("    ready in %.0f s: %d clips on V" % (time.time() - t0, len(vclips)))
    check(len(vclips) == a.clips, "%d clips in the benchmark sequence" % len(vclips))
    time.sleep(2)
    ed.ok("app.ping")

    print("2. one full snapshot")
    st = ed.ok("debug.trace_stats", {"measureFull": True, "reset": True})
    numbers["full snapshot ms"] = round(st["fullSnapshotMs"], 1)
    print("    full snapshot: %.1f ms" % st["fullSnapshotMs"])

    print("3. ordinary edits: GUI-thread trace time each")
    c0, c1, c9 = vclips[0]["id"], vclips[1]["id"], vclips[-1]["id"]
    last_end = max(c["position"] + c["duration"] for c in vclips)
    edits = [
        ("move", lambda: ed.ok("sequence.move", {"sequence": seq, "clipId": c9, "position": last_end + 50}, USER), "move|shift"),
        ("trim", lambda: ed.ok("sequence.trim", {"sequence": seq, "clipId": c9, "edge": "out", "by": -2}, USER), "trim"),
        ("add effect", lambda: ed.ok("sequence.add_effect", {"clipId": c1, "effect": "sepia"}, USER), "effect_add"),
        ("parameter", lambda: ed.ok("debug.param_step", {"clipId": c0, "effect": "brightness", "param": "level", "value": "0.8"}, USER), "effect_param"),
        ("guide", lambda: ed.ok("sequence.guides", {"sequence": seq, "op": "add", "guides": [{"position": 30, "comment": "bench"}]}, USER), "guide_add"),
        ("undo", lambda: ed.ok("project.undo_stack", {"do": "undo"}), "guide_remove"),
        ("redo", lambda: ed.ok("project.undo_stack", {"do": "redo"}), "guide_add"),
    ]
    for name, fn, op in edits:
        st, kinds = edit_cost(ed, name, fn)
        numbers["edit %s ms" % name] = round(st["totalMs"], 2)
        print("    %-10s %6.2f ms GUI thread (full %d, partial %d), traced %s" % (name, st["totalMs"], st["full"], st["partial"], kinds))
        check(bool(set(op.split("|")) & set(kinds)), "%s is traced as %s" % (name, op))
        if not a.report:
            check(st["totalMs"] < BUDGET_MS, "%s: trace time %.2f ms < %.0f ms" % (name, st["totalMs"], BUDGET_MS))

    print("4. a 3 s slider drag (90 merge steps)")
    ed.ok("debug.param_step", {"clipId": c0, "effect": "brightness", "param": "level", "value": "0.500"}, USER)
    time.sleep(1.2)
    since = last_seq(ed)
    ed.ok("debug.trace_stats", {"reset": True})
    t0 = time.time()
    for i in range(90):
        ed.ok("debug.param_step", {"clipId": c0, "effect": "brightness", "param": "level", "value": "%.3f" % (0.5 + i * 0.01)}, USER)
        time.sleep(max(0, t0 + (i + 1) / 30.0 - time.time()))
    during = ed.ok("debug.trace_stats")
    time.sleep(1.2)
    ed.ok("app.ping")
    after = ed.ok("debug.trace_stats")
    evs = [e for e in trace_edits(ed, since) if "effect_param" in e.get("data", e).get("kinds", [])]
    numbers["drag snapshots during"] = during["full"] + during["partial"]
    numbers["drag GUI ms during"] = round(during["totalMs"], 1)
    numbers["drag GUI ms total"] = round(after["totalMs"], 1)
    print("    during the drag: %d snapshots, %.1f ms; after it ended: %d snapshots, %.1f ms total, %d deferred merges, %d events"
          % (during["full"] + during["partial"], during["totalMs"], after["full"] + after["partial"], after["totalMs"], after["deferredMerges"], len(evs)))
    check(len(evs) == 1, "the drag is one timeline.edit (%d)" % len(evs))
    if evs:
        ch = [c for op in evs[0].get("data", evs[0])["ops"] if op["op"] == "effect_param" for c in op["changes"] if c["param"] == "level"]
        check(ch and abs(float(ch[0]["before"]) - 0.5) < 1e-6 and abs(float(ch[0]["after"]) - 1.39) < 1e-6,
              "it holds the value before (0.5) and after the gesture (1.39): %s" % ch)
    if not a.report:
        check(during["full"] == 0 and during["partial"] <= 1 and during["totalMs"] < BUDGET_MS,
              "no snapshot while the gesture lasts (at most its first step: %d partial, %d full, %.2f ms)" % (during["partial"], during["full"], during["totalMs"]))
        check(after["totalMs"] < BUDGET_MS * 2, "the whole drag costs %.2f ms of trace time" % after["totalMs"])

    print("5. select all (transient selection group), then group two clips")
    st, kinds = edit_cost(ed, "select", lambda: (ed.ok("ui.select", {"sequence": seq, "clipIds": [c["id"] for c in vclips]}),
                                                 ed.ok("sequence.move", {"sequence": seq, "clipId": c9, "delta": 5}, USER)))
    print("    edit with everything selected: %.2f ms (full %d, partial %d), traced %s" % (st["totalMs"], st["full"], st["partial"], kinds))
    check("group" not in kinds, "selecting everything is not traced as a group (%s)" % kinds)
    numbers["edit with all selected ms"] = round(st["totalMs"], 2)
    if not a.report:
        check(st["totalMs"] < BUDGET_MS, "an edit with everything selected: %.2f ms" % st["totalMs"])
    k = len(vclips) * 4 // 5
    ed.ok("ui.select", {"sequence": seq, "clipIds": [vclips[k]["id"], vclips[k + 1]["id"]]})
    st, kinds = edit_cost(ed, "group", lambda: ed.ok("ui.trigger", {"name": "group_clip"}))
    check("group" in kinds, "an explicit group is traced (%s)" % kinds)
    numbers["edit group ms"] = round(st["totalMs"], 2)
    ed.ok("ui.select", {"sequence": seq, "clipIds": []})

    print("6. contact sheets")
    positions = [i * 24 for i in range(200)]
    with Pinger(a.socket) as p:
        t0 = time.time()
        r = ed.call("monitor.contact_sheet", {"sequence": seq, "positions": positions, "columns": 12, "cellWidth": 1920,
                                              "path": os.path.join(out, "sheet200.jpg")}, timeout=900)
        dt = time.time() - t0
    numbers["sheet 200 positions"] = "ok %dx%d" % (r["result"]["width"], r["result"]["height"]) if r.get("ok") else "refused"
    numbers["sheet 200 s"] = round(dt, 2)
    numbers["sheet 200 worst ping s"] = round(p.worst, 2)
    print("    200 positions: %s in %.1f s, worst GUI ping %.2f s (%s)" % ("ok" if r.get("ok") else "refused", dt, p.worst, r.get("error", "")))
    if not a.report:
        check(not r.get("ok") and "64" in r.get("error", ""), "200 positions are refused with a plain message")
    # the sheet itself (64 cells asked at 1920 px: once 7,700 x 17,636 px, drawn and encoded on the GUI thread), on a
    # short sequence so that what is measured is the sheet, not the XML of a long sequence (see below)
    small = ed.ok("sequence.create", {"name": "Small %d" % int(time.time()), "videoTracks": 1, "audioTracks": 1})["uuid"]
    ed.ok("sequence.append", {"sequence": small, "items": [{"binId": vclips[i]["bin"], "in": 0, "out": 23} for i in range(4)]})
    with Pinger(a.socket) as p:
        t0 = time.time()
        r = ed.call("monitor.contact_sheet", {"sequence": small, "at": "even", "count": 64, "columns": 4, "cellWidth": 1920,
                                              "path": os.path.join(out, "sheet64.jpg")}, timeout=900)
        dt = time.time() - t0
    ok = r.get("ok")
    res = r.get("result", {})
    numbers["sheet 64x1920"] = "%sx%s" % (res.get("width"), res.get("height"))
    numbers["sheet 64x1920 s"] = round(dt, 2)
    numbers["sheet 64x1920 worst ping s"] = round(p.worst, 2)
    print("    64 cells at 1920 px: %s %sx%s in %.1f s, worst GUI ping %.2f s" % ("ok" if ok else r.get("error"), res.get("width"), res.get("height"), dt, p.worst))
    check(ok, "a 64-cell sheet is made")
    if not a.report and ok:
        check(res["width"] <= 4096 + 64 and res["width"] * res["height"] <= 34e6, "the sheet is bounded (%dx%d)" % (res["width"], res["height"]))
        check(p.worst < 0.15, "the GUI thread kept answering while it was made (worst %.2f s)" % p.worst)
    # cells without cached ingest frames are rendered from the sequence's XML, which is written on the GUI thread
    # (reported only: proportional to the sequence's length)
    with Pinger(a.socket) as p:
        t0 = time.time()
        r = ed.call("monitor.contact_sheet", {"sequence": seq, "at": "even", "count": 16, "path": os.path.join(out, "sheet16.jpg")}, timeout=900)
        dt = time.time() - t0
    numbers["sheet of the long sequence s"] = round(dt, 2)
    numbers["sheet of the long sequence worst ping s"] = round(p.worst, 2)
    print("    16 rendered cells of the %d-clip sequence: %s in %.1f s, worst GUI ping %.2f s" % (len(vclips), "ok" if r.get("ok") else r.get("error"), dt, p.worst))
    for f in ("sheet64.jpg", "sheet16.jpg"):
        if os.path.exists(os.path.join(out, f)):
            os.remove(os.path.join(out, f))

    st = ed.ok("debug.trace_stats")
    if st.get("verified"):
        # the application runs with KDL_TRACE_VERIFY: every partial read was compared with a full one (use --report then:
        # the comparison costs a full snapshot per edit)
        check(st["mismatches"] == 0, "%d partial reads equal full ones (%d differ; last: %s)" % (st["verified"], st["mismatches"], st.get("lastMismatch")))

    print("\nnumbers: " + json.dumps(numbers, indent=1))
    with open(os.path.join(out, "numbers-%d.json" % int(time.time())), "w") as f:
        json.dump(numbers, f, indent=1)
    print("\n%d failures" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
