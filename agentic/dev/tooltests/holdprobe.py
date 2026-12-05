#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""What may run while a chunked tool (sequence.append, library.import) holds the tool registry, against a running
developer instance (run-dev.sh sets the developer socket):

  python3 agentic/dev/tooltests/holdprobe.py --socket /tmp/kdl-agentic-<instance>.sock --out /some/scratch/dir

1. During a long append: reads answer between chunks; the artist's card edit of a clip being appended waits until the
   append is done, and a later card edit of another clip does not overtake it; a real Cmd+Z / Ctrl+Z key press (QTest key
   event on the main window) undoes nothing. Afterwards the undo stack is append, grade, gain, and undoing them one by
   one and redoing them restores each state exactly.
2. The artist opens another document (debug.open_document = File > Open, not through the queue) while library.import
   or sequence.append runs: the tool stops with a plain error and nothing lands in the other document.
Synthetic media only (ffmpeg test sources). Exit code 0 when every check passed.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenario import Editor, check, ffmpeg, FAILS  # noqa: E402

USER = {"actor": "user", "origin": "qml:holdprobe"}


def make_clip(path, src="testsrc2=size=1920x1080:rate=25", seconds=4):
    if not os.path.exists(path):
        subprocess.run([ffmpeg(), "-y", "-v", "error", "-f", "lavfi", "-i", src, "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                        "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "10", "-c:a", "aac", "-shortest", path], check=True)
    return path


class Timed(threading.Thread):
    """One tool call in the background; records when it answered."""

    def __init__(self, ed, tool, args, ctx=None):
        super().__init__(daemon=True)
        self.ed, self.tool, self.args, self.ctx = ed, tool, args, ctx
        self.result = None
        self.end = None

    def run(self):
        self.result = self.ed.call(self.tool, self.args, self.ctx, timeout=600)
        self.end = time.monotonic()


def video_clips(ed, seq):
    return [c for c in ed.ok("sequence.get", {"sequence": seq})["clips"] if c["track"].startswith("V")]


def undo_texts(ed, n=6):
    st = ed.ok("project.undo_stack", {"last": n})
    return st["index"], [re.sub(r"^\s*\d+\s+(\d\d:\d\d\s+)?", "", c) for c in st["commands"]]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--items", type=int, default=240)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)
    bars = make_clip(os.path.join(a.out, "hold-bars.mp4"), "smptehdbars=size=1920x1080:rate=25")
    pattern = make_clip(os.path.join(a.out, "hold-pattern.mp4"))

    print("1. a long append; card edits, reads and a real undo key press meanwhile")
    doc_a = os.path.join(a.out, "hold-a.kdenlive")
    ed.ok("project.create", {"width": 1920, "aspect": "16:9", "fps": 25, "path": doc_a, "discard": True})
    r = ed.ok("library.import", {"paths": [bars, pattern], "folder": "Hold"})
    ids = {c["name"]: c["bin"] for c in r["clips"] + r["existing"]}
    b_bars, b_pat = ids["hold-bars.mp4"], ids["hold-pattern.mp4"]
    seq = ed.ok("sequence.create", {"name": "Hold", "folder": "Hold"})["uuid"]
    pre = ed.ok("sequence.append", {"sequence": seq, "items": [{"binId": b_pat, "in": 0, "out": 24}]})["clipIds"][0]
    base_index, _ = undo_texts(ed)
    items = [{"binId": b_bars if i % 2 else b_pat, "in": (i * 3) % 60, "out": (i * 3) % 60 + 5} for i in range(a.items)]
    t0 = time.monotonic()
    append = Timed(ed, "sequence.append", {"sequence": seq, "items": items})
    append.start()
    # reads pass between chunks: wait until the first appended clips are visible
    new_id, read_latency = None, []
    while append.is_alive() and new_id is None:
        s = time.monotonic()
        clips = video_clips(ed, seq)
        read_latency.append(time.monotonic() - s)
        fresh = [c["id"] for c in clips if c["id"] != pre]
        if fresh:
            new_id = fresh[0]
    check(new_id is not None, "a clip of the running append is visible to sequence.get (read lane)")
    check(read_latency and max(read_latency) < 3.0, "reads answer between chunks (slowest %.2f s)" % max(read_latency or [0]))
    if new_id is None:
        append.join()
        return finish()
    grade = Timed(ed, "grade.set", {"sequence": seq, "clipId": new_id, "grade": {"exposure": 0.7}, "label": "probe grade"}, USER)
    grade.start()
    time.sleep(0.2)
    gain = Timed(ed, "audio.set_gain", {"sequence": seq, "clipId": pre, "db": -6}, USER)
    gain.start()
    time.sleep(0.2)
    regrade = Timed(ed, "grade.set", {"sequence": seq, "clipId": new_id, "grade": {"exposure": -0.4}, "label": "probe regrade"}, USER)
    regrade.start()
    time.sleep(0.2)
    ed.ok("ui.key", {"target": "main", "keys": "Ctrl+Z"})
    still_running = append.is_alive()
    for t in (append, grade, gain, regrade):
        t.join()
    print("   append of %d items took %.1f s" % (len(items), append.end - t0))
    check(still_running, "the append was still running when the key was pressed (otherwise this run proves nothing)")
    check(append.result.get("ok") and len(append.result["result"]["clipIds"]) == len(items),
          "append finished with %d clips (%s)" % (len(items), (append.result.get("error") or "")[:80]))
    check(grade.result.get("ok") and regrade.result.get("ok"), "card grades of an appended clip ran (%s)" % (grade.result.get("error") or "")[:80])
    check(grade.end >= append.end, "the card edit of a clip being appended waited for the append")
    check(gain.result.get("ok") and gain.end >= append.end,
          "a later card edit of another clip (that alone could pass) waited behind the artist's earlier one")
    gg = ed.ok("grade.get", {"sequence": seq, "clipId": new_id})["grades"][0]
    check(gg["grade"].get("exposure") == -0.4, "two card grades of one clip apply in order: the newer wins (%s)" % gg["grade"].get("exposure"))
    check(len(video_clips(ed, seq)) == len(items) + 1, "the key press undid nothing (%d video clips)" % len(video_clips(ed, seq)))
    index, texts = undo_texts(ed)
    tail = texts[-4:]
    check(index == base_index + 4 and tail[0] == "Add %d shots to the cut" % len(items) and sorted(t.split()[0] for t in tail[1:]) == ["Audio", "probe", "probe"],
          "undo stack: one append step, then the three card edits (%s)" % tail)
    ed.ok("project.undo_stack", {"do": "undo"})
    ed.ok("project.undo_stack", {"do": "undo"})
    ed.ok("project.undo_stack", {"do": "undo"})
    check(ed.ok("project.undo_stack")["index"] == base_index + 1, "undo 1-3: the card edits")
    gg = ed.ok("grade.get", {"sequence": seq, "clipId": new_id})["grades"][0]
    check(not gg.get("grade", {}).get("exposure"), "the appended clip is ungraded again")
    ed.ok("project.undo_stack", {"do": "undo"})
    check(len(video_clips(ed, seq)) == 1, "undo 4: the whole append (one step)")
    for _ in range(4):
        ed.ok("project.undo_stack", {"do": "redo"})
    check(len(video_clips(ed, seq)) == len(items) + 1, "redo: the clips are back")
    gg = ed.ok("grade.get", {"sequence": seq, "clipId": new_id})["grades"][0]
    check(gg["grade"].get("exposure") == -0.4, "redo: the newer grade is back on the same clip")
    ed.ok("project.save", {"path": doc_a})

    print("1b. a card edit of a clip that is NOT being appended, with nothing of the artist's queued before it")
    ed.ok("debug.pace_chunks", {"pauseMs": 300, "maxItems": 2})
    base_index, _ = undo_texts(ed)
    paced = Timed(ed, "sequence.append", {"sequence": seq, "items": items[:20]})
    paced.start()
    time.sleep(0.5)
    lone = Timed(ed, "audio.set_gain", {"sequence": seq, "clipId": pre, "db": -9}, USER)
    lone.start()
    was_running = paced.is_alive()
    # the artist's own reads must not wait behind that waiting edit: a card keeps showing the project while it waits
    time.sleep(0.3)
    read_waits, read_ok = [], True
    for tool, args in (("sequence.get", {"sequence": seq}), ("grade.get", {"sequence": seq, "clipId": pre}),
                       ("monitor.frame", {"sequence": seq, "position": 5, "width": 320})):
        if not paced.is_alive():
            break
        s0 = time.monotonic()
        r = ed.call(tool, args, USER, timeout=120)
        if paced.is_alive():      # answered while the append was still running: this is the case under test
            read_waits.append((tool, time.monotonic() - s0))
            read_ok = read_ok and bool(r.get("ok"))
    gain_waiting = lone.is_alive()
    paced.join()
    lone.join()
    ed.ok("debug.pace_chunks", {"pauseMs": -1, "maxItems": 0})
    check(was_running, "the paced append was still running when the card edit was sent")
    check(paced.result.get("ok") and lone.result.get("ok"), "append and card gain both succeeded (%s)" % (lone.result.get("error") or "")[:80])
    check(lone.end >= paced.end, "the card edit of another clip waited for the append (it would land in its undo macro)")
    check(len(read_waits) >= 2 and read_ok and gain_waiting,
          "the artist's reads answered during the append while their own edit waited (%s)" % ", ".join("%s %.2f s" % x for x in read_waits))
    check(all(w < 2.0 for _, w in read_waits), "none of those reads waited for the append (slowest %.2f s)" % max([w for _, w in read_waits] or [0]))
    index, texts = undo_texts(ed)
    check(index == base_index + 2 and texts[-2] == "Add 20 shots to the cut" and texts[-1].split()[0] == "Audio",
          "undo stack: the append, then the artist's gain as its own step (%s)" % texts[-2:])
    time.sleep(0.5)  # the trace compares snapshots off the undo signal, a moment later
    lines = ed.ok("trace.tail", {"n": 60}).get("lines", [])
    edits = [l if isinstance(l, dict) else json.loads(l) for l in lines]
    edits = [e for e in edits if isinstance(e, dict) and e.get("type") == "timeline.edit"]
    last = edits[-1] if edits else {}
    who = (last.get("actor") or {}).get("kind") if isinstance(last.get("actor"), dict) else last.get("actor")
    check(who == "user", "the gain's timeline.edit trace event is the artist's (actor %s)" % who)
    ed.ok("project.undo_stack", {"do": "undo"})
    ed.ok("project.undo_stack", {"do": "undo"})
    check(len(video_clips(ed, seq)) == len(items) + 1, "undoing both leaves the earlier state (the append undone, the gain undone)")
    ed.ok("project.save", {"path": doc_a})

    print("2. another document opened while a chunked import runs")
    doc_b = os.path.join(a.out, "hold-b.kdenlive")
    ed.ok("project.create", {"width": 1920, "aspect": "16:9", "fps": 25, "path": doc_b, "discard": True})
    ed.ok("project.save", {"path": doc_b})
    ed.ok("project.open", {"path": doc_a, "discard": True})
    many = os.path.join(a.out, "many-%d" % int(time.time()))  # new names every run: nothing is "already in the bin"
    os.makedirs(many, exist_ok=True)
    small = make_clip(os.path.join(a.out, "hold-small.mp4"), "testsrc2=size=320x180:rate=25", 1)
    for i in range(10):
        p = os.path.join(many, "copy%02d.mp4" % i)
        if not os.path.exists(p):
            os.link(small, p)
    # slow chunks (2 files each, 1.5 s apart) so the switch lands between two chunks with every clip of the first loaded:
    # opening a document while a clip is still loading can hang Kdenlive itself (ClipLoadTask's blocking setProducer
    # against TaskManager::slotCancelJobs), which is not what this probe is about
    ed.ok("debug.pace_chunks", {"pauseMs": 1500, "maxItems": 2})
    # a slow import answers only when every chunk has run (a clip of the first chunk being ready is not the end)
    whole = Timed(ed, "library.import", {"paths": [os.path.join(many, "copy0%d.mp4" % i) for i in range(5)], "folder": "Whole"})
    whole.start()
    whole.join()
    check(whole.result.get("ok") and len(whole.result["result"]["clips"]) == 5,
          "a paced import of 5 files returns all 5 (%s)" % str(whole.result.get("result", whole.result))[:120])
    ed.ok("project.open", {"path": doc_b, "discard": True})
    ed.ok("project.open", {"path": doc_a, "discard": True})
    many = many + "-b"
    os.makedirs(many, exist_ok=True)
    for i in range(10):
        os.link(small, os.path.join(many, "copy%02d.mp4" % i))
    before_a = len(ed.ok("project.info", {"clips": False})["binClips"])
    imp = Timed(ed, "library.import", {"paths": [many], "folder": "Many"})
    t_imp = time.monotonic()
    imp.start()
    while imp.is_alive() and len(ed.ok("project.info", {"clips": False})["binClips"]) < before_a + 2:
        time.sleep(0.02)
    time.sleep(0.6)
    running = imp.is_alive()
    t_open = time.monotonic() - t_imp
    ed.ok("debug.open_document", {"path": doc_b})
    imp.join()
    print("   other document opened %.1f s into the import; the import answered after %.1f s" % (t_open, imp.end - t_imp))
    check(running, "the import was still running when the other document was opened")
    check(not imp.result.get("ok") and "switched" in (imp.result.get("error") or ""), "the import stopped (%s)" % (imp.result.get("error") or str(imp.result)[:300]))
    time.sleep(1.0)
    info = ed.ok("project.info", {"clips": False})
    check(info.get("url", info.get("file", "")).endswith("hold-b.kdenlive") or doc_b in str(info)[:4000], "document B is open")
    names = [c["name"] for c in info["binClips"]]
    check(not any(n.startswith("copy") for n in names) and "Many" not in str(info.get("folders", "")), "nothing was imported into document B (%s)" % names[:6])
    _, texts = undo_texts(ed, 10)
    check(not any(t.startswith(("Import", "Bring in")) for t in texts), "document B's undo history has no import step (%s)" % texts[-3:])
    check(ed.ok("debug.orphan_models")["orphans"] == 0, "no timeline model of document A is kept alive by a tool")

    print("3. another document opened while a chunked append runs")
    ed.ok("project.open", {"path": doc_a, "discard": True})
    seq_a = [s for s in ed.ok("sequence.list")["sequences"] if s["name"] == "Hold"][0]["uuid"]
    ed.ok("debug.pace_chunks", {"pauseMs": 1500, "maxItems": 3})
    app2 = Timed(ed, "sequence.append", {"sequence": seq_a, "items": items[:30]})
    app2.start()
    n0 = len(video_clips(ed, seq_a))
    while app2.is_alive() and len(video_clips(ed, seq_a)) <= n0:
        time.sleep(0.01)
    time.sleep(0.3)
    running = app2.is_alive()
    ed.ok("debug.open_document", {"path": doc_b})
    app2.join()
    check(running, "the append was still running when the other document was opened")
    check(not app2.result.get("ok") and "switched" in (app2.result.get("error") or ""), "the append stopped (%s)" % (app2.result.get("error") or "ok")[:90])
    time.sleep(1.0)
    _, texts = undo_texts(ed, 10)
    check(not any(t.startswith(("Append", "Add ")) for t in texts), "document B's undo history has no append step (%s)" % texts[-3:])
    check(ed.ok("debug.orphan_models")["orphans"] == 0,
          "the append keeps no timeline model of document A alive (it died with its document, not later with the tool)")

    ed.ok("debug.pace_chunks", {"pauseMs": -1, "maxItems": 0})
    ed.ok("app.ping")
    return finish()


def finish():
    print("\n%d failures" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
