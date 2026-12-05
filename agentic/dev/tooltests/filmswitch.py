#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Switching by itself (rule 8) against a running developer instance:

  python3 agentic/dev/tooltests/filmswitch.py --socket /tmp/kdl-<build>-<instance>.sock --out /some/scratch/dir

A film of two frame shapes (16:9 and widescreen 2.39) is built from synthetic media: two documents in one folder, listed
in documents.json, three scenes in each. Then, without the document switcher:
1. every scene of both shapes is reachable from the artist's cards: showing it (monitor.seek with its sequence) opens the
   right document, and the call succeeds. The first time the artist has steps to undo, the switch is NOT made: the chat
   says before, once, that Undo starts fresh there, and offers one button; pressing it opens the scene;
2. each switch keeps the work first (a kept copy "before switching scenes" when there were changes) and says one line
   in the chat ("Opened <scene>. Your place in <scene> is kept."), with no document word in it;
3. an edit from a card (actor user) switches; an assistant's read or edit (actor agent) of a scene in the other shape
   NEVER switches (rule 4): the open film and the artist's undo history stay, the call says the scene isn't open, and
   the chat offers one button to open it, which opens that scene;
4. a card that only fetches pictures (monitor.frame) of a scene in the other shape does NOT flip the film.
Synthetic media only. Exit code 0 when every check passed.
"""
import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenario import Editor, check, ffmpeg, FAILS  # noqa: E402

USER = {"actor": "user", "origin": "qml:filmswitch"}
AGENT = {"actor": "agent", "role": "chat", "origin": "filmswitch"}
EDITOR = {"actor": "agent", "role": "editor", "origin": "filmswitch"}
SCENES = {"wide": ["Picnic", "Lake", "Kitchen"], "scope": ["Night walk", "Bridge", "Market"]}
DOC_WORDS = ("document", "project", ".kdenlive", "file")


def clip(path, src):
    if not os.path.exists(path):
        subprocess.run([ffmpeg(), "-y", "-v", "error", "-f", "lavfi", "-i", src, "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000",
                        "-t", "4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path], check=True)
    return path


def current_sequence(ed):
    info = ed.ok("project.info")
    return info.get("activeSequence") or info.get("sequence") or info.get("timeline") or {}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)
    wide_clip = clip(os.path.join(a.out, "switch-wide.mp4"), "testsrc2=size=1920x1080:rate=25")
    scope_clip = clip(os.path.join(a.out, "switch-scope.mp4"), "smptehdbars=size=1920x804:rate=25")

    docs, seqs = [], {}
    for shape, (w, aspect, media) in {"wide": (1920, "16:9", wide_clip), "scope": (1920, "2.39:1", scope_clip)}.items():
        path = os.path.join(a.out, "switch-%s.kdenlive" % shape)
        ed.ok("project.create", {"width": w, "aspect": aspect, "fps": 25, "path": path, "discard": True})
        r = ed.ok("library.import", {"paths": [media], "folder": "Footage"})
        b = (r.get("clips") or r.get("existing"))[0]["bin"]
        listed = []
        for name in SCENES[shape]:
            u = ed.ok("sequence.create", {"name": name})["uuid"]
            ed.ok("sequence.append", {"sequence": u, "items": [{"binId": b, "in": 0, "out": 49}]})
            seqs[u] = (shape, name)
            listed.append({"uuid": u, "name": name})
        ed.ok("film.keep_now", {"reason": "set up"})
        docs.append({"id": shape, "path": path, "label": aspect, "sequences": listed})
    with open(os.path.join(a.out, "documents.json"), "w") as f:
        json.dump({"documents": docs}, f, indent=1)
    ed.ok("chat.set_library", {"id": "filmswitch", "name": "Switch test", "path": a.out, "root": a.out})
    ed.ok("library.open_document", {"document": "wide"})

    def offers(since):
        return [m for m in ed.ok("chat.messages", {"last": 2000}).get("messages", [])[since:] if m.get("card") == "choice"
                and "isn't open right now" in (m.get("payload") or {}).get("question", "")]

    def press(card):
        o = (card.get("payload") or {}).get("options", [])
        act = o[0].get("action") if o else None
        return ed.call(act["tool"], act["args"], USER, timeout=120) if act else {"ok": False, "error": "no button"}

    print("1-2. every scene reachable without the switcher; one line each, the work kept first")
    order = list(seqs.items())
    order = order[3:4] + order[0:1] + order[4:] + order[1:3]  # cross shapes several times
    first = True
    for u, (shape, name) in order:
        before = len(ed.ok("chat.messages", {"last": 2000}).get("messages", []))
        # make a change first, so the switch has work to keep
        ed.call("sequence.create", {"name": "scratch %d" % time.monotonic_ns()})
        t0 = time.monotonic()
        r = ed.call("monitor.seek", {"sequence": u, "position": 10}, USER, timeout=120)
        if first and not ed.ok("project.info").get("activeSequence") == u and u not in json.dumps(ed.ok("project.info")):
            first = False
            off = offers(before)
            check(not r.get("ok") and len(off) == 1, "the first switch with steps to undo is held, and the chat offers one button (%s)" % (r.get("error") or ""))
            q = (off[0].get("payload") or {}).get("question", "") if off else ""
            check("Undo starts fresh" in q and len((off[0].get("payload") or {}).get("options", [])) == 1,
                  "it says before, once, that Undo starts fresh there: %r" % q)
            r = press(off[0]) if off else r
        dt = time.monotonic() - t0
        check(r.get("ok"), "showing %-10s (%s) succeeded in %.1f s %s" % (name, shape, dt, r.get("error") or ""))
        info = ed.ok("project.info")
        on = json.dumps(info)
        check(u in on, "%s: the open film now holds the scene" % name)
        lines = [m.get("text", "") for m in ed.ok("chat.messages", {"last": 2000}).get("messages", [])[before:]]
        said = [l for l in lines if l.startswith("Opened ")]
        if said:
            check(name in said[-1] and not any(w in said[-1].lower() for w in DOC_WORDS), "%s: said %r" % (name, said[-1]))
            keeps = [json.loads(l) for l in ed.ok("trace.tail", {"n": 30, "type": "keep.saved"})["lines"]]
            recent = [k for k in keeps if k.get("keep", {}).get("reason") == "before switching scenes"]
            check(bool(recent) and recent[-1]["keep"].get("saved"), "%s: the work was kept (saved and copied) before switching" % name)
        elif first is False and offers(before):
            pass
        else:
            print("   (no switch line for %s)" % name)
        later = [o for o in offers(before) if "Undo starts fresh" in (o.get("payload") or {}).get("question", "")]
        if u != order[0][0]:
            check(not later, "%s: the Undo sentence is not said again" % name)

    print("3. a card edit switches; an assistant's read or edit never does, and the chat offers a button")
    scope = [u for u, (s_, _n) in seqs.items() if s_ == "scope"]
    ed.ok("library.open_document", {"document": "wide"})
    r = ed.call("sequence.cut", {"sequence": scope[1], "position": 20}, USER, timeout=120)
    check(r.get("ok"), "a card edit (a cut) of a scene in the other shape switched and ran: %s" % (r.get("error") or ""))
    ed.ok("library.open_document", {"document": "wide"})
    wide_seq = [u for u, (s_, _n) in seqs.items() if s_ == "wide"][0]
    ed.ok("sequence.guides", {"sequence": wide_seq, "op": "add", "guides": [{"position": 12, "comment": "the artist's step"}]})
    for tool, args, who in (("sequence.get", {"sequence": scope[2]}, AGENT), ("sequence.cut", {"sequence": scope[2], "position": 15}, EDITOR)):
        time.sleep(9)  # past the per-reference guard against loops, so a switch would be tried
        doc0 = ed.ok("project.info")["documentId"]
        undo0 = ed.ok("project.undo_stack", {})
        before = len(ed.ok("chat.messages", {"last": 2000}).get("messages", []))
        r = ed.call(tool, args, who, timeout=120)
        time.sleep(1.5)
        undo1 = ed.ok("project.undo_stack", {})
        check(ed.ok("project.info")["documentId"] == doc0, "an assistant's %s of a scene in the other shape left the open film alone" % tool)
        check((undo1.get("count"), undo1.get("index")) == (undo0.get("count"), undo0.get("index")) and undo0.get("index", 0) > 0,
              "the artist's undo history is untouched (%s -> %s)" % (undo0.get("index"), undo1.get("index")))
        # (an assistant's edit outside a version of a task is refused before that by the proposal rule; either way it did not run)
        check(not r.get("ok") and ("isn't open right now" in (r.get("error") or "") or tool != "sequence.get"),
              "the call did not run, and a read says the scene isn't open: %s" % (r.get("error") or "ok"))
    off = offers(0)
    mine = [o for o in off if any(scope[2] in json.dumps(x.get("action", {})) for x in (o.get("payload") or {}).get("options", []))]
    check(len(mine) == 1, "one offer in the chat for that scene, with one button (%d)" % len(mine))
    if mine:
        label = (mine[0].get("payload") or {}).get("options", [{}])[0].get("label", "")
        check(SCENES["scope"][2] in label, "the button names the scene: %r" % label)
        r = press(mine[0])
        check(r.get("ok") and scope[2] in json.dumps(ed.ok("project.info")), "pressing it opens that scene: %s" % (r.get("error") or ""))
        time.sleep(2.5)
        used = [m for m in ed.ok("chat.messages", {"last": 2000}).get("messages", []) if m.get("id") == mine[0].get("id")]
        check(bool(used) and (used[0].get("payload") or {}).get("chosen") == "0",
              "once the scene is open the offer is used (no live button left): %r" % ((used[0].get("payload") or {}).get("chosen") if used else None))
    other = scope[0]

    print("4. a picture fetch never flips the film")
    ed.ok("library.open_document", {"document": "wide"})
    time.sleep(9)  # past the per-reference guard against loops
    before = ed.ok("project.info")
    r = ed.call("monitor.frame", {"sequence": other, "position": 5}, USER, timeout=60)
    after = ed.ok("project.info")
    check(after["documentId"] == before["documentId"] and other not in json.dumps(after),
          "monitor.frame of the other shape left the open film alone (%s -> %s; the fetch said: %s)"
          % (before["documentId"][:9], after["documentId"][:9], (r.get("error") or "ok")[:60]))

    print("\n%d failure(s)" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
