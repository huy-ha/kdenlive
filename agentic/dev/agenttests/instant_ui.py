#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The instant layer's interface (src/agent/README.md section 10) with real input events, in the REAL application.

  python3 agentic/dev/agenttests/instant_ui.py --socket /tmp/kdl-twotier-<instance>.sock --out <dir> [--fixture <dir>] [--repeat 5]

Builds the evaluation state (fixture.py: synthetic media), then:
  - clicks each launcher (Trim, Colour, Levels, Looks, Footage) and checks the card and its target;
  - types "/" commands in the composer and presses Return, Down, Tab and Escape; checks the menu and the cards;
  - presses the Chat menu's shortcuts (Cmd+Option+1..5);
  - disables a launcher (no selection, playhead past the end) and checks its reason;
  - times every action from the input event to the card in the conversation (budget 150 ms warm, median) and reads the
    editor's own time (trace instant.action: total_ms from the tool call to the card posted).
Screenshots of the composer with the launchers and with the slash menu open go to <out>. Exit 1 on a failure.
"""
import argparse
import json
import os
import statistics
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from editor import Editor  # noqa: E402
import run as suite_run  # noqa: E402

BUDGET_MS = 150.0


class UI:
    def __init__(self, sock, out):
        self.ed = Editor(sock)
        self.out = out
        self.fails = []
        self.times = {}
        self.widget = None
        self.ids = {}

    def check(self, cond, what):
        print(("ok    " if cond else "FAIL  ") + what, flush=True)
        if not cond:
            self.fails.append(what)
        return cond

    def item(self, name):
        r = self.ed.ok("debug.qmltree", {"target": "name:chatView", "filter": name, "max": 5})
        self.widget = r.get("widget")
        for line in r["text"].splitlines():
            if "name=%s " % name in line or line.rstrip().endswith("name=" + name):
                self.ids[name] = int(line.split("#", 1)[1].split(" ", 1)[0])
                rect = line.split("[", 1)[1].split("]", 1)[0]
                xy, wh = rect.split(" ")
                x, y = [int(float(v)) for v in xy.split(",")]
                w, h = [int(float(v)) for v in wh.split("x")]
                return x, y, w, h
        return None

    def qml(self, expr, item=None):
        a = {"target": "name:chatView", "expr": expr}
        if item:
            self.item(item)
            a["item"] = self.ids[item]
        return self.ed.ok("debug.qml", a).get("value")

    def click(self, name):
        r = self.item(name)
        if not r:
            raise RuntimeError("no item %s" % name)
        x, y, w, h = r
        self.ed.ok("ui.click", {"target": self.widget, "x": x + w // 2, "y": y + h // 2})

    def messages(self):
        return self.ed.ok("chat.messages", {"last": 200})["messages"]

    def count(self):
        return self.ed.ok("chat.messages", {"last": 0})["count"]

    def wait_card(self, before, kinds, timeout=8.0):
        """polls the message count (a small reply), then reads only the new messages"""
        t0 = time.time()
        while time.time() - t0 < timeout:
            n = self.count()
            if n > before:
                for m in self.ed.ok("chat.messages", {"last": n - before})["messages"]:
                    if m.get("kind") == "card" and m.get("card") in kinds:
                        return m, (time.time() - t0) * 1000
            time.sleep(0.002)
        return None, None

    def last_instant(self):
        lines = self.ed.ok("trace.tail", {"n": 5, "type": "instant.action"})["lines"]
        return json.loads(lines[-1]) if lines else {}

    def timed(self, label, action, kinds):
        """the input event, then the card: ms from sending the event to the card in the conversation"""
        before = self.count()
        t0 = time.time()
        action()
        sent = (time.time() - t0) * 1000
        card, ms = self.wait_card(before, kinds)
        total = None if ms is None else sent + ms
        ev = self.last_instant() if card else {}
        self.times.setdefault(label, []).append({"input_to_card_ms": total, "editor_total_ms": ev.get("total_ms"), "editor_card_ms": ev.get("card_ms")})
        return card, total, ev

    def shot(self, name):
        p = os.path.join(self.out, name)
        self.ed.ok("ui.screenshot", {"target": "name:chatView", "path": p, "scale": 1})
        return p


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fixture", default="")
    ap.add_argument("--repeat", type=int, default=3)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    # the evaluation state of the suite (clip 2 selected, the playhead just before the cut after clip 4)
    s = suite_run.Suite(types.SimpleNamespace(socket=a.socket, out=a.out, fixture=a.fixture, rebuild=False, real_editor=False, cold=False))
    s.setup()
    s.reset({"id": "instant"})
    ui = UI(a.socket, a.out)
    ed = ui.ed
    seq = ed.ok("sequence.get", {})
    v1 = sorted([c for c in seq["clips"] if c["track"] == "V1"], key=lambda c: c["position"])
    print("fixture: %d clips on V1" % len(v1), flush=True)
    ui.shot("composer-launchers.png")

    # ---- launchers (pointer clicks)
    expect = {"trim": "trim", "colour": "color", "levels": "audio", "looks": "grade-options", "footage": "library"}
    for rep in range(a.repeat):
        for name, card in expect.items():
            if rep > 0 and name in ("looks",):
                continue  # renders frames: once is enough
            c, ms, ev = ui.timed("launcher:" + name, lambda n=name: ui.click("launcher_" + n), {card})
            ok = ui.check(c is not None, "launcher %s opens the %s card (%s ms; editor %s ms)" % (name, card, None if ms is None else round(ms), ev.get("total_ms")))
            if ok and rep == 0:
                ui.check(ev.get("origin") == "launcher" and ev.get("ok") is True, "launcher %s traced as instant.action (target %s: %s)" % (name, ev.get("target"), ev.get("resolved")))
                if name == "trim":
                    p = c.get("payload") or {}
                    ui.check(bool(p.get("cutId") or p.get("cut")), "trim card has a cut (%s)" % p.get("cutId"))
                if name == "colour":
                    ui.check((c.get("payload") or {}).get("clipId") == v1[1]["id"] or "shot 2" in (ev.get("resolved") or ""),
                             "colour card is on the selected clip 2 (%s)" % ev.get("resolved"))

    ed.ok("chat.clear", {})
    # ---- slash commands (real keys into the composer)
    ui.click("composerField")
    ed.ok("ui.type", {"target": ui.widget, "text": "/tr"})
    time.sleep(0.15)
    vis = ui.qml("visible", "slashMenu")
    ui.check(vis is True, "typing \"/tr\" opens the slash menu")
    n = ui.qml("matches.length", "slashMenu")
    ui.check(n == 1, "the menu filters to one command for \"/tr\" (%s)" % n)
    ui.shot("composer-slash-menu.png")
    c, ms, ev = ui.timed("slash:/tr+Return", lambda: ed.ok("ui.key", {"target": ui.widget, "keys": "Return"}), {"trim"})
    ui.check(c is not None and ev.get("origin") == "slash", "Return runs /trim locally (%s ms)" % (None if ms is None else round(ms)))
    ui.check(ui.qml("text", "composerField") == "", "the field is empty after a command")
    for rep in range(a.repeat):
        ed.ok("ui.type", {"target": ui.widget, "text": "/colour last"})
        c, ms, ev = ui.timed("slash:/colour last", lambda: ed.ok("ui.key", {"target": ui.widget, "keys": "Return"}), {"color"})
        if rep == 0:
            ui.check(c is not None and ("shot %d" % len(v1) in (ev.get("resolved") or "") or "(%d)" % len(v1) in (ev.get("resolved") or "")), "/colour last opens the colour card on the last clip (%s; %s ms)"
                     % (ev.get("resolved"), None if ms is None else round(ms)))
    ed.ok("ui.type", {"target": ui.widget, "text": "/trim 3"})
    c, ms, ev = ui.timed("slash:/trim 3", lambda: ed.ok("ui.key", {"target": ui.widget, "keys": "Return"}), {"trim"})
    ui.check(c is not None and ev.get("target") == "cut:3", "/trim 3 opens the cut after clip 3 (%s)" % ev.get("target"))
    # Down moves the highlight: "/" then Down = the second command (Colour)
    ed.ok("ui.type", {"target": ui.widget, "text": "/"})
    time.sleep(0.1)
    ed.ok("ui.key", {"target": ui.widget, "keys": "Down"})
    cur = ui.qml("current ? current.name : ''", "slashMenu")
    ui.check(cur == "colour", "Down highlights the second command (%s)" % cur)
    # Right (at the end of the text) completes
    ed.ok("ui.key", {"target": ui.widget, "keys": "Right"})
    ui.check(ui.qml("text", "composerField") == "/colour ", "Right completes to \"/colour \" (%r)" % ui.qml("text", "composerField"))
    # Escape closes the menu and keeps the text
    ed.ok("ui.key", {"target": ui.widget, "keys": "Escape"})
    time.sleep(0.1)
    ui.check(ui.qml("visible", "slashMenu") is False and ui.qml("text", "composerField") == "/colour ", "Escape closes the menu and keeps the text")
    # clear the field without keys: Cmd+A / Backspace are the timeline's Select All and Delete when they reach it
    ui.qml("text = ''", "composerField")
    # a refused command: a sentence, no model
    ui.click("composerField")
    before = len(ui.messages())
    ed.ok("ui.type", {"target": ui.widget, "text": "/trim 99"})
    ed.ok("ui.key", {"target": ui.widget, "keys": "Return"})
    time.sleep(0.4)
    new = ui.messages()[before:]
    ui.check(any(m.get("kind") == "status" and "no cut after shot 99" in m.get("text", "").lower() for m in new), "/trim 99 says why in a sentence (%s)"
             % [m.get("text") for m in new])

    # ---- the Chat menu's shortcuts
    # window-level shortcuts fire only while the application is frontmost (a test never takes the focus from the
    # artist): then the menu action itself is triggered, and its shortcut is checked in the action list
    acts = {x.split(" | ")[0]: x for x in ed.ok("ui.actions", {"filter": "chat_open_"}).get("text", "").splitlines()}
    for key, action, card in (("Ctrl+Alt+1", "chat_open_trim", "trim"), ("Ctrl+Alt+2", "chat_open_colour", "color"),
                              ("Ctrl+Alt+3", "chat_open_levels", "audio"), ("Ctrl+Alt+5", "chat_open_library", "library")):
        ui.check(key in acts.get(action, ""), "%s has the shortcut %s" % (action, key))
        active = ed.ok("ui.windows", {}).get("applicationActive")
        fire = (lambda k=key: ed.ok("ui.key", {"target": "main", "keys": k})) if active else (lambda n=action: ed.ok("ui.trigger", {"name": n}))
        c, ms, ev = ui.timed("menu:" + key, fire, {card})
        ui.check(c is not None and ev.get("origin") == "menu", "%s (%s) opens the %s card (%s ms)" % (key if active else action, "key" if active else "trigger",
                                                                                                card, None if ms is None else round(ms)))

    # ---- a launcher that cannot act says why (no selection, the playhead past the end)
    ed.ok("ui.select", {"clipIds": []})
    end = max(c["position"] + c["duration"] for c in seq["clips"])
    ed.ok("monitor.seek", {"position": end + 50})
    time.sleep(0.6)
    cmds = {c["name"]: c for c in ed.ok("instant.commands", {})["commands"]}
    ui.check(cmds["colour"]["enabled"] is False and "select a shot" in cmds["colour"]["why"].lower(), "Colour is disabled with a reason: %r" % cmds["colour"]["why"])
    # the composer refreshes the buttons on a context change, on focus and when the pointer comes over the row
    x, y, w, h = ui.item("launcher_colour")
    ed.ok("ui.click", {"target": ui.widget, "x": x + w // 2, "y": y + h // 2, "kind": "move"})
    time.sleep(0.5)
    en = ui.qml("enabled", "launcher_colour")
    ui.check(en is False, "the Colour button is disabled in the composer (%s)" % en)
    ui.check(cmds["stop"]["enabled"] is False and cmds["stop"]["why"] == "Nothing is running.", "/stop is disabled when no task runs")
    ui.shot("composer-disabled.png")

    # ---- times
    print("\ntimes (ms, input event sent -> card in the conversation; the editor's own total in brackets)")
    allwarm = []
    for label, xs in ui.times.items():
        t = [x["input_to_card_ms"] for x in xs if x["input_to_card_ms"] is not None]
        e = [x["editor_total_ms"] for x in xs if x["editor_total_ms"] is not None]
        if not t:
            continue
        warm = t[1:] if len(t) > 1 else t
        allwarm += [x for x, lab in zip(warm, [label] * len(warm)) if not label.startswith("launcher:looks")]
        print("  %-22s n=%d  median %6.1f  worst %6.1f   [editor median %s]" % (label, len(t), statistics.median(t), max(t),
                                                                              "%.0f" % statistics.median(e) if e else "-"))
    med = statistics.median(allwarm) if allwarm else None
    ui.check(med is not None and med <= BUDGET_MS, "key press / click to card, warm, median %.1f ms <= %d ms (looks excluded: it renders frames)" % (med or -1, BUDGET_MS))
    with open(os.path.join(a.out, "instant_ui.json"), "w") as f:
        json.dump({"times": ui.times, "fails": ui.fails, "median_warm_ms": med}, f, indent=1)
    print("INSTANT UI: " + ("all passed" if not ui.fails else "%d failed: %s" % (len(ui.fails), ui.fails)))
    sys.exit(1 if ui.fails else 0)


if __name__ == "__main__":
    main()
