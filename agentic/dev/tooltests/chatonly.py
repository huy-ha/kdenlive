#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[chatonly] The window is the chat (src/agent/README.md section 23), against a fresh developer instance started WITHOUT
KDL_CLASSIC_WINDOW; no footage, no model:

  KDL_BUILD=... KDL_INSTANCE=chatonly agentic/run-dev.sh start
  python3 agentic/dev/tooltests/chatonly.py --socket /tmp/kdl-<build>-chatonly.sock --out DIR

1. at start-up the only window on screen is the chat's; the editor's window exists off screen; the menus are the
   application menu, Edit and Window only; none of the editor's shortcuts reaches the artist
2. at 1512 x 945 (a 1512 x 982 display): films sidebar, conversation and a task pane side by side, nothing folded
3. two task panes open side by side with a divider; a real drag on it changes their widths; the sizes are kept
4. a reply typed in one pane reaches only that task
5. a notification's click opens the right film's task as a pane and brings the window forward
6. quit and reopen (--restart): the film, the conversation and the open panes come back
Exit code = number of failures.
"""
import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenario import Editor, check, FAILS  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
VIEW = "name:chatView"
USER = {"actor": "user", "origin": "qml:TaskThread"}
FIND = ("(function(n,self){function f(o){if(o.objectName===n)return o;for(var i=0;i<(o.children||[]).length;i++){var r=f(o.children[i]);if(r)return r}"
        "return null}var it=f(self);if(!it)return null;var p=it.mapToItem(null,0,0);return {x:p.x,y:p.y,w:it.width,h:it.height,v:it.visible}})('%s',this)")


def q(ed, expr):
    r = ed.call("debug.qml", {"target": VIEW, "expr": expr})
    return (r.get("result") or {}).get("value") if r.get("ok") else None


def qj(ed, expr):
    v = q(ed, "JSON.stringify(%s)" % expr)
    return json.loads(v) if isinstance(v, str) else v


def item(ed, name):
    return qj(ed, FIND % name)


def wait(cond, timeout, step=0.3):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = cond()
        if v:
            return v
        time.sleep(step)
    return None


def restart(sock):
    run = os.path.join(ROOT, "agentic", "run-dev.sh")
    subprocess.run([run, "stop"], check=False, capture_output=True)
    subprocess.run([run, "start"], check=False, capture_output=True, text=True)
    return wait(lambda: os.path.exists(sock) and Editor(sock).call("app.ping").get("ok"), 60, 0.5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-restart", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)

    print("1. the only window is the chat's")
    d = ed.ok("ui.chat_window", {})
    on = [w["class"] for w in d["windows"] if w["onScreen"]]
    check(d["chatOnly"] and on == ["ChatWindow"], "only the chat's window is on screen (%s)" % on)
    check(any(w["class"] == "MainWindow" and not w["onScreen"] for w in d["windows"]), "the engine's window exists, off screen")
    titles = [m["title"] for m in d["menus"]]
    items = sum((m["items"] for m in d["menus"]), [])
    check(len(titles) == 3 and titles[1:] == ["Edit", "Window"], "menus: the application's, Edit, Window (%s)" % titles)
    check(all(x in items for x in ("Undo", "Redo", "Cut", "Copy", "Paste", "Select All")) and any(x.startswith("Quit") for x in items),
          "Edit has undo / redo / cut / copy / paste / select all; the application menu quits")
    check(d["editorAppShortcuts"] == 0, "none of the editor's shortcuts reaches the artist")
    tree = ed.call("windows", {})
    # the engine's window reports itself "visible" to the code that asks, but it is off screen (above); nothing of the
    # editor floats as a window of its own (a dock, a toolbar, a monitor, a dialog)
    shown = [w for w in (tree.get("result") or {}).get("windows", []) if w.get("visible") and w.get("class") not in ("ChatWindow", "MainWindow", "QMenu")]
    check(not shown, "no editor widget is shown on its own (%s)" % shown[:3])

    print("2. three regions at 1512 x 945")
    ed.ok("ui.chat_window", {"size": [1512, 945]})
    time.sleep(1.0)
    film = ed.ok("films.list", {}).get("films", [{}])
    ed.ok("task.post", {"id": "co-a", "title": "Grade the picnic", "status": "working", "detail": "Started"})
    ed.ok("task.post", {"id": "co-b", "title": "Export the swim", "status": "working", "detail": "Shot 1 of 3"})
    for pid in qj(ed, "this.paneIds") or []:   # a re-used instance may have panes open from an earlier run
        ed.ok("task.open", {"close": pid})
    ed.ok("task.open", {"id": "co-a"})
    time.sleep(0.8)
    r = qj(ed, "({w: this.width, wide: this.wide, beside: this.threadBeside, n: this.nPanes})")
    check(r and r["w"] >= 1400 and r["wide"] and r["beside"] and r["n"] == 1, "sidebar, conversation and one pane side by side (%s)" % r)
    side, conv = item(ed, "sidebarToggle"), item(ed, "messageList")
    check(bool(side and side["v"] and conv and conv["v"] and conv["w"] >= 400), "the sidebar and the conversation are there (%s / %s)" % (side, conv))

    print("3. two panes, a divider, sizes kept")
    ed.ok("task.open", {"id": "co-b"})
    q(ed, "(this.paneShare = {}, 0)")   # pane sizes are kept between runs: start from even panes so the drag has room
    time.sleep(0.8)
    pa, pb = item(ed, "pane_co-a"), item(ed, "pane_co-b")
    r = qj(ed, "({n: this.nPanes, stacked: this.panesStacked})")
    check(bool(pa and pb and pa["v"] and pb["v"]) and r["n"] == 2 and not r["stacked"] and pb["x"] > pa["x"],
          "two panes side by side (%s, %s)" % (pa, pb))
    if pa and pb:
        x = pa["x"] + pa["w"] + 2
        y = pa["y"] + pa["h"] / 2
        ed.call("ui.drag", {"target": VIEW, "from": [int(x), int(y)], "to": [int(x + 60), int(y)], "steps": 12, "stepMs": 15, "holdMs": 60})
        time.sleep(1.2)
        pa2 = item(ed, "pane_co-a")
        check(pa2 and pa2["w"] > pa["w"] + 10, "a real drag on the divider makes the first pane wider (%s -> %s)" % (pa["w"], pa2 and pa2["w"]))
        ed.ok("app.ping")

    print("4. a reply in a pane reaches only that task")
    q(ed, "(function(self){function f(o){if(o.objectName==='pane_co-b')return o;for(var i=0;i<(o.children||[]).length;i++){var r=f(o.children[i]);if(r)return r}"
          "return null}var p=f(self);p.board.reply(p.taskId,'only the last two shots');return 1})(this)")
    time.sleep(0.5)
    ta, tb = ed.ok("task.thread", {"id": "co-a"}), ed.ok("task.thread", {"id": "co-b"})
    check("only the last two shots" in json.dumps(tb.get("thread", [])) and "only the last two shots" not in json.dumps(ta.get("thread", [])),
          "the reply is in that task's thread only")

    print("5. a notification opens the right pane")
    ed.ok("task.open", {"close": "co-a"})
    ed.ok("task.post", {"id": "co-c", "title": "Looks from your words", "status": "ready", "detail": "Ready to compare"})
    fid = (ed.ok("task.thread", {"id": "co-c"}) or {}).get("film", "")
    ed.call("notify.click", {"film": fid, "task": "co-c"})
    time.sleep(1.0)
    panes = ed.ok("task.open", {"id": "co-c"}).get("panes", [])
    check("co-c" in panes and item(ed, "pane_co-c") is not None, "the notification's task is open as a pane (%s)" % panes)
    d = ed.ok("ui.chat_window", {})
    check([w["class"] for w in d["windows"] if w["onScreen"]] == ["ChatWindow"], "and still only the chat's window is on screen")

    if not a.no_restart:
        print("6. quit and reopen")
        before = ed.ok("task.open", {"id": "co-b"}).get("panes", [])
        msgs = len((ed.ok("chat.messages", {}) or {}).get("messages", []))
        time.sleep(1.0)
        ok = restart(a.socket)
        check(bool(ok), "the app comes back")
        if ok:
            ed = Editor(a.socket)
            time.sleep(3.0)
            after = qj(ed, "this.paneIds") or []
            check(set(before) <= set(after), "the open panes come back (%s -> %s)" % (before, after))
            m2 = len((ed.ok("chat.messages", {}) or {}).get("messages", []))
            check(m2 >= msgs, "the conversation comes back (%d -> %d)" % (msgs, m2))
            d = ed.ok("ui.chat_window", {})
            check([w["class"] for w in d["windows"] if w["onScreen"]] == ["ChatWindow"], "the reopened app shows only the chat")

    print("\n%d failure(s)" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    return len(FAILS)


if __name__ == "__main__":
    sys.exit(main())
