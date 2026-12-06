#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[duet] Tasks with threads and children, films, the look of the chat, against a running developer instance:

  python3 agentic/dev/tooltests/duettasks.py --socket /tmp/kdl-flow-<instance>.sock --out DIR [--shots]

1. task.post makes a parent "Grade and export" with two children; the parent's status, progress and time left roll up
   (working while a child works; needs-you wins; ready when both are ready); the board groups it under its status;
2. a task becoming ready or needing the artist gets a dot (unread); task.open clears it;
3. task.reply puts the artist's words in that task's thread only (the other task's thread is untouched);
4. task.done marks it done (and the parent stops counting time);
5. task.status of the two-tier agent carries board fields (task.board answers; films.list starts with Everything);
6. ui.appearance: dark by default, light only when asked, back to dark;
7. the QML of the new face is there: sidebar, tab bar, tasks view, thread, presence mark, the films offer, the product
   name from one setting (static);
8. --shots: screenshots of the window in both looks with a thread open.
Synthetic data only. Exit code 0 when every check passed.
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenario import Editor, check, FAILS  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
QML = os.path.join(ROOT, "src", "agent", "qml")


def static():
    print("static: the new face")
    for f, needle in [("views/Sidebar.qml", "filmsSidebar"), ("views/TabBar.qml", "tabBar"), ("views/TasksView.qml", "tasksView"),
                      ("views/TaskThread.qml", "taskThread"), ("controls/PresenceMark.qml", "mode"), ("ChatView.qml", "filmOffer"),
                      ("ChatView.qml", "threadBeside"), ("ChatView.qml", "chatLayout"), ("views/ChatHeader.qml", "PresenceMark"),
                      ("Composer.qml", "is AI and can make mistakes")]:
        p = os.path.join(QML, f)
        check(os.path.exists(p) and needle in open(p).read(), "%s has %s" % (f, needle))
    # the name: only in chatcontroller.cpp (one setting)
    hits = []
    for d, _, fs in os.walk(os.path.join(ROOT, "src", "agent")):
        for f in fs:
            if f.endswith((".qml", ".cpp", ".js")) and "/dev" not in d:
                if re.search(r'"Dailies"', open(os.path.join(d, f), errors="ignore").read()):
                    hits.append(f)
    check(hits == ["chatcontroller.cpp"], "the product's name is written in one place only (%s)" % hits)
    # 'well' stays for pictures: the composer field has its own token
    check("Theme.well" not in open(os.path.join(QML, "Composer.qml")).read(), "the composer field does not use the picture surround")


def live(ed, out, shots):
    print("live: tasks")
    P = ed.ok("task.post", {"title": "Grade and export the test shoot", "status": "working"})
    pid = P["id"]
    a = ed.ok("task.post", {"title": "Grade the test shoot", "parent": pid, "status": "working", "progress": 0.5, "etaS": 90})
    b = ed.ok("task.post", {"title": "Export the test shoot", "parent": pid, "status": "working", "progress": 0.1, "etaS": 300})
    t = ed.ok("task.thread", {"id": pid})
    check(len(t.get("childTasks", [])) == 2, "the parent lists its two children")
    check(t["status"] == "working" and abs(t["progress"] - 0.3) < 0.01 and t["etaS"] == 300,
          "the parent rolls up: working, progress 0.3, 300 s left (%s, %s, %s)" % (t["status"], t["progress"], t["etaS"]))
    ed.ok("task.post", {"id": a["id"], "status": "needs-you", "detail": "Which look?"})
    t = ed.ok("task.thread", {"id": pid})
    check(t["status"] == "needs-you", "a child that needs the artist makes the parent need them")
    ch = [c for c in t["childTasks"] if c["id"] == a["id"]][0]
    check(ch["unread"] is True, "a child that needs the artist gets a dot")
    ed.ok("task.open", {"id": a["id"]}, ctx={"actor": "user"})
    check(ed.ok("task.thread", {"id": a["id"]})["unread"] is False, "opening its thread clears the dot")
    ed.ok("task.open", {"id": ""}, ctx={"actor": "user"})
    ed.ok("task.post", {"id": a["id"], "status": "ready"})
    ed.ok("task.post", {"id": b["id"], "status": "ready", "message": "All 14 shots are exported."})
    t = ed.ok("task.thread", {"id": pid})
    check(t["status"] == "ready" and t["etaS"] == -1 and t.get("childrenDone") == 2, "both children ready: the parent is ready, no time left")
    board = ed.ok("task.board", {"film": "*"})
    check(any(x["id"] == pid for x in board["groups"]["ready"]), "the board shows the parent under Ready for review")
    check(not any(x["id"] == a["id"] for x in board["groups"]["ready"]), "children are not listed as groups of their own")
    other = ed.ok("task.post", {"title": "Another task", "status": "working"})
    ed.ok("task.reply", {"id": pid, "text": "Keep the sky warmer"}, ctx={"actor": "user"})
    th = ed.ok("task.thread", {"id": pid})["thread"]
    check(any(m["kind"] == "user" and m["text"] == "Keep the sky warmer" for m in th), "the reply is in that task's thread")
    check(not ed.ok("task.thread", {"id": other["id"]})["thread"], "and in no other thread")
    ed.ok("task.done", {"id": pid}, ctx={"actor": "user"})
    check(ed.ok("task.thread", {"id": pid})["status"] == "done", "the check mark makes the task done")
    ed.ok("task.done", {"id": other["id"]}, ctx={"actor": "user"})
    films = ed.ok("films.list")["films"]
    check(films and films[0].get("everything") is True, "films start with Everything")
    st = ed.ok("task.status")
    check("tasks" in st, "task.status answers")

    print("live: the look")
    check(ed.ok("ui.appearance")["appearance"] == "dark", "dark by default")
    if shots:
        ed.ok("task.open", {"id": pid}, ctx={"actor": "user"})
        ed.ok("ui.screenshot", {"target": "main", "path": os.path.join(out, "window-dark.png")})
    check(ed.ok("ui.appearance", {"variant": "light"}, ctx={"actor": "user"})["appearance"] == "light", "light when asked")
    if shots:
        ed.ok("ui.screenshot", {"target": "main", "path": os.path.join(out, "window-light.png")})
    check(ed.ok("ui.appearance", {"variant": "dark"}, ctx={"actor": "user"})["appearance"] == "dark", "back to dark")
    ed.ok("task.open", {"id": ""}, ctx={"actor": "user"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket")
    ap.add_argument("--out", default="/tmp")
    ap.add_argument("--shots", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    static()
    if a.socket:
        live(Editor(a.socket), a.out, a.shots)
    print("FAIL (%d)" % len(FAILS) if FAILS else "PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
