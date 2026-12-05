#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""No save (rule 6) and nothing under the artist's hands (rule 4), against a running developer instance:

  KDL_KEEP_INTERVAL_MS=3000 KDL_KEEP_IDLE_MS=1500 run-dev.sh start   (short intervals for part 2)
  python3 agentic/dev/tooltests/keepcost.py --socket /tmp/kdl-<build>-<instance>.sock --out /some/scratch/dir

1. What keeping costs on the interface thread: a true save plus a snapshot of a film whose cut has 30 shots, then 300
   (median of 3 keeps each; keep.saved records saveMs and copyMs).
2. Keeping waits for a pause: with changes pending it does not happen while the cut plays or while a mouse button is
   held, and it does happen once the artist pauses. The snapshots stay bounded (KDL_KEEP_MAX, default 30).
Synthetic media only. Exit code 0 when every check passed.
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenario import Editor, check, ffmpeg, FAILS  # noqa: E402


def clip(path):
    if not os.path.exists(path):
        subprocess.run([ffmpeg(), "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25", "-f", "lavfi", "-i",
                        "sine=frequency=330:sample_rate=48000", "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-shortest", path], check=True)
    return path


def keeps(ed, n=50):
    return [json.loads(l).get("keep", {}) for l in ed.ok("trace.tail", {"n": n, "type": "keep.saved"})["lines"]]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)
    media = clip(os.path.join(a.out, "keep-media.mp4"))

    print("1. the cost of keeping, on the interface thread")
    costs = {}
    for shots in (30, 300):
        doc = os.path.join(a.out, "keep-%d.kdenlive" % shots)
        ed.ok("project.create", {"width": 1280, "aspect": "16:9", "fps": 25, "path": doc, "discard": True})
        r = ed.ok("library.import", {"paths": [media], "folder": "Footage"})
        b = (r.get("clips") or r.get("existing"))[0]["bin"]
        u = ed.ok("sequence.create", {"name": "Cut of %d" % shots})["uuid"]
        items = [{"binId": b, "in": (i * 7) % 400, "out": (i * 7) % 400 + 11} for i in range(shots)]
        ed.ok("sequence.append", {"sequence": u, "items": items}, timeout=900)
        samples = []
        for i in range(3):
            ed.ok("sequence.cut", {"sequence": u, "position": 30 + i * 12})  # a change, so the save is real
            k = ed.ok("film.keep_now", {"reason": "cost probe"})
            samples.append((k["saveMs"], k["copyMs"], k["bytes"]))
        med = statistics.median(s[0] for s in samples)
        costs[shots] = {"saveMs": [s[0] for s in samples], "copyMs": [s[1] for s in samples], "bytes": samples[-1][2]}
        print("   %3d shots: save %s ms, copy %s ms, %d kB" % (shots, costs[shots]["saveMs"], costs[shots]["copyMs"], samples[-1][2] // 1024))
        check(med < 1500, "%d shots: a keep costs %d ms on the interface thread (median)" % (shots, med))

    st = ed.ok("film.kept")["state"]
    print("2. keeping waits for a pause (interval %d ms)" % st["interval"])
    if st["interval"] > 5000:
        print("   skipped: start the instance with KDL_KEEP_INTERVAL_MS=3000 KDL_KEEP_IDLE_MS=1500 for this part")
    else:
        # u: the 300-shot cut of part 1 (the open film)
        n0 = len(keeps(ed))
        ed.ok("sequence.cut", {"sequence": u, "position": 100})
        ed.ok("monitor.play_range", {"from": 0, "to": 300})
        time.sleep(0.5)
        playing = ed.ok("guard.status")["pause"]["playing"]
        check(playing, "the cut plays")
        time.sleep(6)
        during = len(keeps(ed)) - n0
        check(not playing or during == 0, "no keep while the cut plays (%d)" % during)
        ed.call("monitor.pause", {})
        ed.call("monitor.seek", {"position": 0})
        # a held mouse button: no keep while it is down
        ed.ok("ui.click", {"target": "main", "x": 5, "y": 5, "kind": "press"})
        n1 = len(keeps(ed))
        time.sleep(6)
        check(len(keeps(ed)) == n1 or ed.ok("guard.status")["pause"]["pointerDown"] is False, "no keep while a mouse button is held (%d)" % (len(keeps(ed)) - n1))
        ed.ok("ui.click", {"target": "main", "x": 5, "y": 5, "kind": "release"})
        ok = False
        for _ in range(30):
            time.sleep(0.5)
            if len(keeps(ed)) > n1 and not ed.ok("film.kept")["state"]["modified"]:
                ok = True
                break
        check(ok, "once the artist pauses, the film is kept by itself")
        last = keeps(ed)[-1]
        check(last.get("reason", "") == "", "the automatic keep has no reason; it is labelled by its time: %r" % ed.ok("film.kept")["kept"][0]["label"])
        check(len(ed.ok("film.kept")["kept"]) <= st["max"], "snapshots stay bounded (%d <= %d)" % (len(ed.ok("film.kept")["kept"]), st["max"]))

    with open(os.path.join(a.out, "keepcost.json"), "w") as f:
        json.dump({"costs": costs, "fails": FAILS}, f, indent=1)
    print("\n%d failure(s)" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
