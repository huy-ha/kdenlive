#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""No save survives a crash (rule 6). This script starts and kills its own developer instance:

  KDL_BUILD=<build> python3 agentic/dev/tooltests/crashkeep.py --instance ck --out /some/scratch/dir

1. Start; make a film with two scenes; open the second scene; add a marker (an artist's change) and wait a few
   seconds without input (the crash-safe true save happens at the pause, about 4 s after the change).
2. Open nothing else, then kill -9 the editor (a crash: no quit path runs).
3. Start again: the editor brings back the same film AND the same scene by itself, the marker is there, and the chat
   says it in one line (no question, no computer words).
4. A quit by the artist right after a change (Command-Q) asks nothing and the change is in the film.
5. After another crash the artist makes a new film before the editor has brought the old one back: the old film never
   replaces it (rule 4: their undo history and the film they are in stay; a stale restore swapped the film out in the
   middle of an arrival in the second review of "your footage").
Synthetic media only. Exit code 0 when every check passed.
"""
import argparse
import os
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenario import Editor, check, FAILS  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RUNDEV = os.path.join(HERE, "..", "..", "run-dev.sh")


def wait_for(fn, timeout=10.0, step=0.25):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            r = fn()
        except Exception:  # the instance may still be starting
            r = None
        if r:
            return r
        time.sleep(step)
    return None


def rundev(cmd, inst, **extra):
    env = dict(os.environ, KDL_INSTANCE=inst, **extra)
    return subprocess.run(["bash", RUNDEV, cmd], env=env, capture_output=True, text=True, timeout=180)


def socket_of(inst):
    return "/tmp/kdl-%s-%s.sock" % (os.path.basename(os.environ["KDL_BUILD"].rstrip("/")), inst)


def pid_of(inst):
    with open("/tmp/kdl-%s-%s/pid" % (os.path.basename(os.environ["KDL_BUILD"].rstrip("/")), inst)) as f:
        return int(f.read().strip())


def guides(ed, seq):
    return [g.get("position") for g in ed.ok("sequence.guides", {"sequence": seq, "op": "list"}).get("guides", [])]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--instance", default="ck")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    sock = socket_of(a.instance)
    rundev("stop", a.instance)
    rundev("start", a.instance)
    try:
        ed = wait_for(lambda: Editor(sock) if Editor(sock).ok("app.ping") is not None else None, 120, 1)
        check(bool(ed), "the editor started")
        if not ed:
            return 1
        print("1. a film, a second scene, an artist's change")
        doc = os.path.join(a.out, "crash-film.kdenlive")
        for f in (doc,):
            if os.path.exists(f):
                os.remove(f)
        ed.ok("project.create", {"width": 1280, "aspect": "16:9", "fps": 25, "path": doc, "discard": True})
        ed.ok("sequence.create", {"name": "Lake"})
        second = ed.ok("sequence.create", {"name": "Bridge"})["uuid"]
        ed.ok("sequence.activate", {"sequence": second})
        ed.ok("film.keep_now", {"reason": "", "force": True})
        ed.ok("sequence.guides", {"sequence": second, "op": "add", "guides": [{"position": 48, "comment": "the moment"}]})
        check(48 in guides(ed, second), "the marker is in the scene")
        saved = wait_for(lambda: not ed.ok("film.kept")["state"]["modified"], 30, 0.5)
        state = ed.ok("film.kept")["state"]
        check(bool(saved), "the change was kept by itself at the pause (%d ms since the last save)" % state.get("msSinceSave", -1))
        print("2. a crash")
        pid = pid_of(a.instance)
        os.kill(pid, signal.SIGKILL)
        wait_for(lambda: subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode != 0, 10)
        rundev("stop", a.instance)  # clears the pid file and socket only
        print("3. the next start brings the film and the scene back")
        rundev("start", a.instance)
        ed = wait_for(lambda: Editor(sock) if Editor(sock).ok("app.ping") is not None else None, 120, 1)
        check(bool(ed), "the editor started again")
        if not ed:
            return 1
        back = wait_for(lambda: os.path.realpath(ed.ok("project.info").get("url") or "") == os.path.realpath(doc), 60, 1)
        check(bool(back), "the same film is open again (%s)" % ed.ok("project.info").get("url"))
        cur = ""
        for _ in range(20):
            cur = str(ed.ok("project.info").get("activeSequence") or "")
            if cur.strip("{}").lower() == second.strip("{}").lower():
                break
            time.sleep(0.5)
        check(cur.strip("{}").lower() == second.strip("{}").lower(), "the artist is back in the scene they were in (%s)" % cur)
        check(48 in guides(ed, second), "the marker made seconds before the crash is there")
        line = wait_for(lambda: [m for m in ed.ok("chat.messages", {"last": 50}).get("messages", []) if "closed unexpectedly" in m.get("text", "")], 10)
        check(bool(line), "one line in the chat says so: %r" % (line[0]["text"] if line else None))
        if line:
            import re
            from words import WORDS
            hits = [w for w in WORDS if re.search(r"\b%s\b" % re.escape(w), line[0]["text"], re.I)]
            check(not hits, "the line is in film words (%s)" % hits)
        check(ed.ok("guard.status")["modal"] == "", "no question was asked")
        print("4. a normal quit asks nothing and keeps the change")
        ed.ok("sequence.guides", {"sequence": second, "op": "add", "guides": [{"position": 96, "comment": "later"}]})
        # Command-Q right after the artist's own edit: the quit is marked as the artist's, so a "save changes?" question
        # would have been shown to them under the old rule (who caused it); now no question forms at all
        ed.ok("debug.as_artist")
        ed.call("app.quit", {})
        pid = pid_of(a.instance)
        gone = wait_for(lambda: subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode != 0, 30, 0.5)
        check(bool(gone), "the editor quit without a question")
        rundev("stop", a.instance)
        rundev("start", a.instance)
        ed = wait_for(lambda: Editor(sock) if Editor(sock).ok("app.ping") is not None else None, 120, 1)
        lines = [m for m in ed.ok("chat.messages", {"last": 50}).get("messages", []) if "closed unexpectedly" in m.get("text", "")] if ed else ["?"]
        time.sleep(4)
        if ed:
            lines = [m for m in ed.ok("chat.messages", {"last": 50}).get("messages", []) if "closed unexpectedly" in m.get("text", "")]
        check(len(lines) <= 1, "after a clean quit no new crash line appears (%d)" % len(lines))
        if ed:
            ed.ok("project.open", {"path": doc})
            wait_for(lambda: os.path.realpath(ed.ok("project.info").get("url") or "") == os.path.realpath(doc), 30, 1)
            check(96 in guides(ed, second), "the change made just before the quit is in the film")
        if ed:
            print("5. a crash, then the artist starts something else before the old film is back")
            ed.ok("sequence.guides", {"sequence": second, "op": "add", "guides": [{"position": 120, "comment": "again"}]})
            wait_for(lambda: not ed.ok("film.kept")["state"]["modified"], 30, 0.5)
            pid = pid_of(a.instance)
            os.kill(pid, signal.SIGKILL)
            wait_for(lambda: subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode != 0, 10)
            rundev("stop", a.instance)
            rundev("start", a.instance, KDL_KEEP_RESTORE_DELAY_MS="6000")
            ed = wait_for(lambda: Editor(sock) if Editor(sock).ok("app.ping") is not None else None, 120, 1)
            check(bool(ed), "the editor started a third time")
            if ed:
                other = os.path.join(a.out, "new-film.kdenlive")
                if os.path.exists(other):
                    os.remove(other)
                ed.ok("project.create", {"width": 1280, "aspect": "16:9", "fps": 25, "path": other, "discard": True})
                seq = str(ed.ok("project.info").get("activeSequence") or "")
                ed.ok("sequence.guides", {"sequence": seq, "op": "add", "guides": [{"position": 24, "comment": "mine"}]})
                time.sleep(10)
                url = os.path.realpath(ed.ok("project.info").get("url") or "")
                check(url == os.path.realpath(other), "the new film stays open (%s)" % url)
                undo = ed.ok("project.undo_stack", {})
                check(undo.get("count", 0) >= 1, "the artist's undo history is intact (%s)" % undo.get("commands"))
    finally:
        rundev("stop", a.instance)
    print("\n%d failure(s)" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
