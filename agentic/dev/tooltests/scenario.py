#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Socket-level test of the editor's tool families (src/agent/tools_*.cpp) against a running instance.

  KDL_BUILD=... KDL_INSTANCE=tt agentic/run-dev.sh start
  python3 agentic/dev/tooltests/scenario.py --socket /tmp/kdl-agentic-tt.sock --out /some/scratch/dir [--shots]

Uses only synthetic media made with ffmpeg (bars, test patterns, tones; one clip stored 1.6x squeezed). Steps: a 2.39:1
document, import three clips, de-squeeze the anamorphic one, a sequence, append, fill the frame, grades and audio gains,
a roll trim of two frames, a proposal with three changes, diff, merge, undo everything step by step back to the empty
document and redo, save, reopen and compare. Every step asserts on tool results; --shots also grabs the window.
Exit code 0 when every check passed.
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time

FAILS = []


class Editor:
    def __init__(self, sock):
        self.sock = sock

    def call(self, tool, args=None, ctx=None, timeout=180.0):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(self.sock)
        req = {"id": 1, "cmd": "call", "args": {"tool": tool, "args": args or {}, "ctx": ctx or {"actor": "automation", "origin": "scenario"}}}
        s.sendall((json.dumps(req) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(1 << 16)
            if not chunk:
                break
            buf += chunk
        s.close()
        return json.loads(buf.decode())

    def ok(self, tool, args=None, ctx=None, timeout=180.0):
        r = self.call(tool, args, ctx, timeout)
        if not r.get("ok"):
            raise RuntimeError("%s failed: %s" % (tool, r.get("error")))
        return r["result"]


def check(cond, what):
    print(("  ok    " if cond else "  FAIL  ") + what)
    if not cond:
        FAILS.append(what)
    return cond


def ffmpeg():
    for p in (os.environ.get("FFMPEG"), "/opt/homebrew/bin/ffmpeg", shutil.which("ffmpeg")):
        if p and os.path.exists(p):
            return p
    sys.exit("ffmpeg not found (set FFMPEG)")


def make_media(out):
    """Three 5 s clips, 1920x1080 23.976 with a tone each: bars, a test pattern, and a test pattern stored 1.6x squeezed.
    The pictures are washed out (low contrast, lifted blacks) so that a grade visibly changes them."""
    ff = ffmpeg()
    flat = "eq=contrast=0.55:brightness=0.12:saturation=0.6"
    specs = {
        "bars.mp4": ("smptehdbars=size=1920x1080:rate=24000/1001", flat, "sine=frequency=440:sample_rate=48000,volume=-30dB"),
        "pattern.mp4": ("testsrc2=size=1920x1080:rate=24000/1001", flat, "sine=frequency=660:sample_rate=48000,volume=-12dB"),
        "anamorphic.mp4": ("testsrc2=size=3072x1080:rate=24000/1001", "scale=1920:1080,setsar=1," + flat, "sine=frequency=330:sample_rate=48000,volume=-20dB"),
    }
    paths = []
    for name, (src, vf, af) in specs.items():
        path = os.path.join(out, name)
        paths.append(path)
        if os.path.exists(path):
            continue
        subprocess.run([ff, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", src, "-f", "lavfi", "-i", af, "-t", "5",
                        "-vf", vf, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "12", "-c:a", "aac", "-ac", "2", "-shortest", path], check=True)
    return paths


def mean_luma(path):
    """Average brightness of a PNG (0-255), with Qt-free Python: reads through ffmpeg."""
    out = subprocess.run([ffmpeg(), "-v", "error", "-i", path, "-vf", "scale=64:-2,format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return sum(out) / max(1, len(out))


def wait_idle(ed, seconds=1.0):
    time.sleep(seconds)
    ed.ok("app.ping")


def snapshot(ed, seq):
    g = ed.ok("sequence.get", {"sequence": seq})
    return [(c["track"], c["bin"], c["position"], c["in"], c["out"], c.get("effects", "")) for c in g["clips"]]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--shots", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)

    def shot(name):
        if a.shots:
            time.sleep(1.5)
            ed.ok("ui.screenshot", {"target": "main", "path": os.path.join(a.out, name + ".png"), "maxWidth": 1800})

    def frame(name, seq=None, pos=60):
        args = {"position": pos, "width": 640, "path": os.path.join(a.out, name + ".png")}
        if seq:
            args["sequence"] = seq
        return ed.ok("monitor.frame", args)

    media = make_media(a.out)
    print("1. a 2.39:1 document")
    doc = os.path.join(a.out, "scenario.kdenlive")
    r = ed.ok("project.create", {"width": 3840, "aspect": "2.39:1", "fps": "24000/1001", "path": doc, "discard": True})
    check(r["profile"]["width"] == 3840 and r["profile"]["height"] == 1608, "profile 3840x1608 (%sx%s)" % (r["profile"]["width"], r["profile"]["height"]))
    check(abs(r["profile"]["fps"] - 23.976) < 0.01, "23.976 fps")
    undo_base = ed.ok("project.undo_stack")["index"]

    print("2. import three clips into a bin folder")
    r = ed.ok("library.import", {"paths": media, "folder": "Shoot 1"})
    ids = {os.path.basename(m): None for m in media}
    for c in r["clips"] + r["existing"]:
        for m in ids:
            if c["name"].startswith(m.split(".")[0]):
                ids[m] = c["bin"]
    check(all(ids.values()) and len(r["clips"]) == 3, "imported 3 clips %s" % ids)
    bars, pattern, anam = ids["bars.mp4"], ids["pattern.mp4"], ids["anamorphic.mp4"]
    lst = ed.ok("library.list", {"folder": "Shoot 1"})
    check(lst["total"] == 3, "library.list folder filter finds 3")

    print("3. de-squeeze and tag the anamorphic clip")
    r = ed.ok("library.set_clip", {"binId": anam, "pixelAspect": 1.6, "addTags": ["anamorphic"], "rating": 4, "description": "1.6x lens"})
    c = ed.ok("library.clip", {"binId": anam})
    check(abs(c["pixelAspect"] - 1.6) < 1e-3, "pixel aspect 1.6")
    check("anamorphic" in c.get("tags", []), "tag 'anamorphic' (application colour tag)")
    check(c.get("rating") == 4, "rating 4")

    print("4. a sequence; append the three clips")
    s = ed.ok("sequence.create", {"name": "Scene 1", "folder": "Shoot 1", "videoTracks": 2, "audioTracks": 2})
    seq = s["uuid"]
    r = ed.ok("sequence.append", {"sequence": seq, "items": [{"binId": bars, "in": 0, "out": 47}, {"binId": anam, "in": 0, "out": 47}, {"binId": pattern, "in": 12, "out": 59}]})
    v = r["clipIds"]
    check(len(v) == 3 and r["duration"] == 144, "3 clips, 144 frames (%s)" % r["duration"])
    g = ed.ok("sequence.get", {"sequence": seq})
    audio = {c["partner"]: c["id"] for c in g["clips"] if c["track"].startswith("A") and "partner" in c}
    check(all(x in audio for x in v), "every video clip has an audio partner")
    r = ed.ok("sequence.insert", {"sequence": seq, "binId": bars, "track": "V2", "position": 200, "in": 0, "out": 23})
    check(r["position"] == 200 and r["duration"] == 24, "insert on V2 at 200")
    ed.ok("sequence.remove", {"sequence": seq, "clipIds": [r["id"]]})
    shot("01-assembled")

    print("5. fill the 2.39:1 frame")
    before = frame("frame-anam-before-fill", seq, 60)
    r = ed.ok("transform.fill", {"sequence": seq, "all": True})
    scales = {c["clipId"]: c["scale"] for c in r["clips"]}
    check(abs(scales[v[0]] - (2.388 / (16 / 9))) < 0.02, "16:9 clip scaled x%.3f" % scales[v[0]])
    check(abs(scales[v[1]] - (1920 * 1.6 / 1080) / (3840 / 1608)) < 0.02, "1.6x anamorphic scaled x%.3f" % scales[v[1]])
    after = frame("frame-anam-after-fill", seq, 60)
    shot("02-filled")

    print("6. grades")
    ed.ok("monitor.seek", {"sequence": seq, "position": 20})
    p0 = frame("grade-0-none", seq, 20)
    l0 = mean_luma(p0["path"])
    r = ed.ok("grade.set", {"sequence": seq, "clipId": v[0], "grade": {"exposure": 1.0, "contrast": 1.2}})
    check(r["graded"][0]["created"] and r["graded"][0]["lut"].endswith(".cube"), "LUT effect created")
    shot("03-graded")
    p1 = frame("grade-1-exposure+1", seq, 20)
    l1 = mean_luma(p1["path"])
    check(abs(l1 - l0) > 3, "grade changes the rendered frame (luma %.1f > %.1f)" % (l0, l1))
    r = ed.ok("grade.set", {"sequence": seq, "clipId": v[0], "grade": {"exposure": -1.0}, "merge": True})
    check(not r["graded"][0]["created"], "second grade updates the same effect")
    p2 = frame("grade-2-exposure-1", seq, 20)
    l2 = mean_luma(p2["path"])
    check(l2 < l1 - 3, "changing av.file updates the picture (luma %.1f > %.1f)" % (l1, l2))
    shot("04-regraded")
    gg = ed.ok("grade.get", {"sequence": seq, "clipId": v[0]})["grades"][0]
    check(gg["grade"].get("exposure") == -1.0 and gg["grade"].get("contrast") == 1.2, "grade dict stored and merged")
    ed.ok("grade.set", {"sequence": seq, "clipId": v[1], "grade": {"exposure": 0.5, "saturation": 1.2}})
    bad = ed.call("grade.set", {"sequence": seq, "clipId": v[2], "grade": {"expsure": 1}})
    check(not bad["ok"] and "expsure" in bad.get("error", ""), "an invalid grade is refused with the engine's message")

    print("7. audio")
    m = ed.ok("audio.measure", {"sequence": seq, "clipIds": v})
    lufs = {c["clipId"]: c.get("lufs") for c in m["clips"]}
    check(all(isinstance(x, float) or isinstance(x, int) for x in lufs.values()), "measured %s" % lufs)
    r = ed.ok("audio.set_gain", {"sequence": seq, "clipId": v[0], "db": -3})
    check(r["clips"][0]["gain"] == -3 and r["clips"][0]["clipId"] == audio[v[0]], "gain -3 dB on the audio partner")
    r = ed.ok("audio.normalize", {"sequence": seq, "target": "web"})
    gains = {c["clipId"]: c.get("gain") for c in r["clips"]}
    check(len([x for x in gains.values() if x is not None]) == 3, "normalised 3 clips to -16 LUFS: %s" % gains)

    print("8. roll the first cut by two frames")
    r = ed.ok("sequence.trim", {"sequence": seq, "clipId": v[0], "edge": "out", "by": 2, "mode": "roll"})
    check(r["clip"]["out"] == 49 and r["neighbour"]["in"] == 2 and r["duration"] == 144, "cut moved +2: A out 49, B in 2, length unchanged")
    r = ed.ok("sequence.trim", {"sequence": seq, "clipId": v[2], "edge": "out", "to": 57})
    check(r["clip"]["out"] == 57, "trim last clip end to 57")
    shot("05-trimmed")
    pre_proposal = snapshot(ed, seq)

    print("9. a proposal with three changes; diff; merge")
    pr = ed.ok("proposal.begin", {"sequence": seq, "request": "tighter and warmer"})
    pid = pr["proposalId"]
    ctx = {"actor": "agent", "taskId": "t-scenario", "proposalId": pid, "origin": "scenario"}
    check(pr["sequence"]["clips"] == 6, "proposal copy has the 6 clips")
    g = ed.ok("sequence.get", {}, ctx)
    check(g["uuid"] != seq and g["uuid"] == pr["copy"], "edits with the proposal id resolve to the copy")
    pv = [c["id"] for c in g["clips"] if c["track"] == "V1"]
    ed.ok("sequence.trim", {"clipId": pv[1], "edge": "out", "by": -12, "mode": "ripple"}, ctx)
    ed.ok("grade.set", {"clipId": pv[2], "grade": {"temp": 15}, "merge": True}, ctx)
    ed.ok("audio.set_gain", {"clipId": v[0], "db": -6}, ctx)  # an id of the original, translated to the copy
    check(snapshot(ed, seq) == pre_proposal, "the original is untouched")
    d = ed.ok("proposal.diff", {"id": pid})
    print("    diff:\n      " + d["text"].replace("\n", "\n      "))
    check(len(d["trimmed"]) >= 1 and len(d["graded"]) == 1 and len(d["gain"]) == 1, "diff: trimmed %d, regraded %d, gain %d" % (len(d["trimmed"]), len(d["graded"]), len(d["gain"])))
    ed.ok("proposal.preview", {"id": pid})
    shot("06-proposal")
    r = ed.ok("proposal.merge", {"id": pid})
    check(r["current"]["name"] == "Scene 1" and r["archived"]["name"] == "Scene 1 v1", "merged: current 'Scene 1', archived 'Scene 1 v1'")
    check(r["current"]["active"], "merged version is active")
    seqs = {s["name"]: s for s in ed.ok("sequence.list")["sequences"]}
    check("Scene 1 v1" in seqs, "archived version listed")
    final = snapshot(ed, r["current"]["uuid"])
    shot("07-merged")
    stack = ed.ok("project.undo_stack", {"last": 60})
    print("    undo history:\n      " + "\n      ".join(stack["commands"][-30:]))

    print("10. undo everything step by step, then redo")
    steps = stack["index"] - undo_base
    for i in range(steps):
        ed.ok("project.undo_stack", {"do": "undo"})
        wait_idle(ed, 0.4)
    st = ed.ok("project.undo_stack")
    info = ed.ok("project.info")
    check(st["index"] == undo_base, "undone %d steps back to index %d" % (steps, st["index"]))
    check(info["binClips"] <= 1 and len(info["sequences"]) == 1, "empty project again (%d bin clips, %d sequences)" % (info["binClips"], len(info["sequences"])))
    shot("08-undone")
    for i in range(steps):
        ed.ok("project.undo_stack", {"do": "redo"})
        wait_idle(ed, 0.4)
    st = ed.ok("project.undo_stack")
    check(st["index"] == stack["index"], "redone to index %d" % st["index"])
    seqs = {s["name"]: s for s in ed.ok("sequence.list")["sequences"]}
    check("Scene 1" in seqs and "Scene 1 v1" in seqs, "both versions back after redo")
    redone = snapshot(ed, seqs["Scene 1"]["uuid"]) if "Scene 1" in seqs else []
    check(redone == final, "the merged sequence is identical after undo/redo")
    if redone != final:
        print("    before:", final, "\n    after: ", redone)
    shot("09-redone")

    print("11. save, reopen, compare")
    ed.ok("project.save")
    saved = {name: snapshot(ed, s["uuid"]) for name, s in seqs.items()}
    grade_before = ed.ok("grade.get", {"sequence": seqs["Scene 1"]["uuid"], "all": True})["grades"]
    ed.ok("project.open", {"path": doc, "discard": True})
    wait_idle(ed, 2)
    seqs2 = {s["name"]: s for s in ed.ok("sequence.list")["sequences"]}
    check(set(seqs2) == set(seqs), "same sequences after reopening: %s" % sorted(seqs2))
    for name in seqs:
        if name in seqs2:
            check(snapshot(ed, seqs2[name]["uuid"]) == saved[name], "sequence '%s' identical after reopening" % name)
    grade_after = ed.ok("grade.get", {"sequence": seqs2["Scene 1"]["uuid"], "all": True})["grades"]
    check([g.get("grade") for g in grade_before] == [g.get("grade") for g in grade_after], "grade dicts survive save / load")
    check(ed.ok("proposal.list")["proposals"][0]["state"] == "merged", "proposal record survives save / load")
    shot("10-reopened")
    print("\n%d failures" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
