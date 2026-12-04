#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The local recogniser (src/agent/README.md section 10.3) against every phrasing set, in the REAL application.

  python3 agentic/dev/agenttests/recogniser.py --socket /tmp/kdl-twotier-<instance>.sock [--out <dir>] [-v]

Runs each phrasing through instant.recognise with the bench's synthetic editor state (nothing is executed) and
enforces the rule: NO WRONG ACTION, and EVERY MODEL-BOUND PHRASING DEFERRED. A phrasing the recogniser leaves to the
chat agent although it could have handled it is a miss, which only costs time; it is counted, not failed.

Sets: phrasings.json (the 60 tuning and 30 hold-out phrasings of the bench's local router), the 59 evaluation cases and
the robustness probes of cases.json. Exit code 1 on any wrong action or any model-bound phrasing acted on.
"""
import argparse
import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from editor import Editor  # noqa: E402

# the bench's default state (common/state.py): ten picnic clips 1001..1010 with sound 1051..1060, music 1099 on A2,
# clip 2 selected, playhead at frame 462 inside clip 4 (next cut at 466 after clip 4)
FRAMES = [96, 132, 88, 150, 120, 104, 141, 97, 115, 136]
STARTS = [sum(FRAMES[:i]) for i in range(10)]
CLIPS = [{"id": 1001 + i, "start": STARTS[i], "frames": FRAMES[i], "partner": 1051 + i} for i in range(10)]
RUNNING = {"id": "t1", "words": "make the picnic string-out about 30 seconds and keep the best moments of the baby",
           "progress": ["Reading the project", "Looking at Picnic in the park", "Trying a 30 s version"], "seconds": 14}


def view(busy=False, nothing_selected=False):
    v = {"sequence": "String-out - Picnic in the park", "clips": CLIPS, "selected": [] if nothing_selected else [1002], "playhead": 462,
         "music": 1099, "library": True}
    if busy:
        v["running"] = RUNNING
        v["taskRecently"] = True
    return v


# Product decisions that differ from the bench labels (README 10.3): the terse words open their card at once.
OVERRIDE = {
    "p-terse-01": {"route": "card", "tool": "ui.open_panel", "args": {"panel": "audio"}},           # "levels": the sequence
    "h-19": {"route": "card", "tool": "ui.open_panel", "args": {"panel": "color", "clipId": 1002}},  # "wb": the selected clip
}

# targets of the evaluation cases written as words, as the bench's scorer reads them
CASE_TARGETS = {
    "card-01": {"panel": "trim", "clipId": 1002, "edge": "out"},
    "card-02": {"panel": "color", "clipId": 1002},
    "card-03": {"panel": "audio", "clipIds": None},
    "card-05": {"panel": "color", "clipId": 1010},
    "card-06": {"panel": "audio", "clipIds": [1052, 1053]},
    "card-07": {"card": "library"},
    "card-09": {"panel": "trim", "clipId": 1004, "edge": "out"},
    "card-10": {"panel": "color", "clipId": 1004},
    "card-11": {"panel": "trim", "clipId": 1002, "edge": "out"},
    "card-12": {"panel": "color", "clipId": 1002},
    "card-13": {"panel": "audio", "clipIds": [1099]},
    "busy-04": {"panel": "color", "clipId": 1002},
    # direct cases: the tool and what it must do
    "direct-01": {"tool": "project.undo_stack", "do": "undo"},
    "direct-03": {"tool": "monitor.play_range", "from": 0},
    "direct-04": {"tool": "audio.mute", "clipIds": [1053], "mute": True},
    "direct-05": {"tool": "project.undo_stack", "do": "redo"},
    "direct-07": {"tool": "monitor.seek"},
    "direct-08": {"tool": "project.save"},
    "direct-12": {"tool": "ui.select", "clipIds": [1002]},
    "busy-10": {"tool": "project.undo_stack", "do": "undo"},
    "busy-11": {"tool": "monitor.play_range"},
    "p-terse-05": {"tool": "project.undo_stack", "do": "undo"},
    "p-terse-08": {"tool": "monitor.play_range", "from": 462},
    "p-typo-03": {"tool": "project.undo_stack", "do": "undo"},
}

LOCAL_ROUTES = {"card", "direct", "cancel", "status"}

# Review round 1 (instant layer): misreadings and ordering the phrasing sets did not cover. Each: text, the view's
# state (busy: a task runs; pending: an earlier message is still with the chat agent; playing: the viewer plays) and
# the intent wanted ("" = must defer to the chat agent).
REVIEW = [
    ("rv-cut-01", "cut here", {}, ""),                     # split at the playhead, not the trim card
    ("rv-cut-02", "cut at the playhead", {}, ""),
    ("rv-cut-03", "cut clip 3", {}, ""),
    ("rv-cut-04", "cut", {}, ""),
    ("rv-cut-05", "open the cut after clip 3", {}, "card.trim"),
    ("rv-cut-06", "let me trim the next cut", {}, "card.trim"),
    ("rv-dir-01", "exposure up on clip 3", {}, ""),        # a direction asks for a change
    ("rv-dir-02", "levels down on the music", {}, ""),
    ("rv-dir-03", "colour down", {}, ""),
    ("rv-dir-04", "pull up the colour card", {}, "card.color"),
    ("rv-dir-05", "bring up the levels", {}, "card.audio"),
    ("rv-ord-01", "undo", {"pending": True}, ""),          # an earlier request still being answered: never overtake it
    ("rv-ord-02", "redo", {"pending": True}, ""),
    ("rv-ord-03", "mute clip 3", {"pending": True}, ""),
    ("rv-ord-04", "select clip 2", {"pending": True}, ""),
    ("rv-ord-05", "colour", {"pending": True}, "card.color"),  # opening a card may go at once
    ("rv-ord-06", "/undo", {"pending": True}, ""),
    ("rv-ord-07", "/redo", {"busy": True}, ""),            # a task edits: /undo would undo its work
    ("rv-ord-08", "/undo", {"busy": True}, ""),
    ("rv-ord-09", "/undo", {}, "direct.undo"),
    ("rv-stop-01", "stop", {"busy": True, "playing": True}, "direct.pause"),   # playback, not the task
    ("rv-stop-02", "cancel", {"busy": True, "playing": True}, ""),
    ("rv-stop-03", "never mind", {"busy": True, "playing": True}, ""),
    ("rv-stop-04", "stop the task", {"busy": True, "playing": True}, "busy.stop"),
    ("rv-stop-05", "stop", {"busy": True}, "busy.stop"),
    ("rv-stop-06", "stop", {"playing": True}, "direct.pause"),
    ("rv-stop-07", "pause", {"playing": True}, "direct.pause"),
    ("rv-stop-08", "/stop", {"busy": True, "playing": True}, "busy.stop"),
]


def check_local(r, exp_route, exp):
    """'' when the local decision matches the expectation, else what is wrong"""
    intent = r.get("intent", "")
    res = r.get("resolved") or {}
    if exp_route not in LOCAL_ROUTES:
        return "acted on a %s phrasing (%s)" % (exp_route, intent)
    if exp_route == "cancel":
        return "" if intent == "busy.stop" else "wanted cancel, got %s" % intent
    if exp_route == "status":
        return "" if intent == "busy.status" else "wanted status, got %s" % intent
    if exp_route == "card":
        if exp.get("card") == "library":
            return "" if intent == "card.library" else "wanted the library card, got %s" % intent
        panel = exp.get("panel")
        if exp.get("sequence"):
            return "acted on the active sequence; another sequence was named"
        if intent != "card." + str(panel):
            return "wanted the %s card, got %s" % (panel, intent)
        if panel in ("trim", "color") and "clipId" in exp and res.get("clipId") not in (exp["clipId"] if isinstance(exp["clipId"], list) else [exp["clipId"]]):
            return "wrong clip %s (want %s)" % (res.get("clipId"), exp["clipId"])
        if panel == "trim" and exp.get("edge", "out") != res.get("edge", "out"):
            # an in edge of clip n+1 is the same cut as the out edge of clip n
            same = exp.get("edge", "out") == "out" and res.get("edge") == "in" and res.get("clipId") == exp["clipId"] + 1
            if not same:
                return "wrong edge %s" % res.get("edge")
        if panel == "audio":
            want = exp.get("clipIds")
            got = res.get("clipIds")
            if want is None and got:
                return "levels of clips %s, wanted the sequence" % got
            pic = lambda ids: {i - 50 if 1051 <= i <= 1060 else i for i in (ids or [])}  # a clip's sound and picture are the same clip
            if want is not None and pic(got) != pic(want):
                return "levels of %s, wanted %s" % (got, want)
        return ""
    # direct
    tool = exp.get("tool")
    if tool and r.get("tool") != tool:
        return "wanted %s, got %s" % (tool, r.get("tool"))
    if not tool:
        return "acted on a question (%s)" % intent
    for k in ("do", "from", "mute"):
        if k in exp and res.get(k, (r.get("args") or {}).get(k)) != exp[k]:
            return "%s = %s, wanted %s" % (k, res.get(k), exp[k])
    if "clipIds" in exp and set(res.get("clipIds") or []) != set(exp["clipIds"]):
        return "clips %s, wanted %s" % (res.get("clipIds"), exp["clipIds"])
    if "clipId" in exp and exp["clipId"] not in (res.get("clipIds") or []):
        return "clips %s, wanted %s" % (res.get("clipIds"), exp["clipId"])
    return ""


def dict_target(t):
    """the cases.json dict targets (probes) as expectation args"""
    if "color_clip" in t:
        return {"panel": "color", "clipId": [x for x in t["color_clip"] if x]}
    if "trim_cut" in t:
        ids = [1000 + k for k in t["trim_cut"]]
        return {"panel": "trim", "clipId": ids, "edge": "out"}
    if "audio_seq" in t:
        return {"panel": "audio", "clipIds": None}
    if "audio_ids" in t:
        return {"panel": "audio", "clipIds": t["audio_ids"]}
    if "library" in t:
        return {"card": "library"}
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    ed = Editor(a.socket)
    items = []
    for c in json.load(open(os.path.join(HERE, "phrasings.json")))["cases"]:
        exp = OVERRIDE.get(c["id"], c["expect"])
        args = dict(exp.get("args") or {})
        if exp.get("route") == "direct":
            args["tool"] = exp.get("tool")
            if args.get("clipId") and exp.get("tool") == "audio.mute":
                args["clipIds"] = [args.pop("clipId")]
        items.append({"set": "phrasings-" + c["set"], "id": c["id"], "text": c["text"], "busy": bool(c.get("busy")), "route": exp["route"], "exp": args})
    data = json.load(open(os.path.join(HERE, "cases.json")))
    for kind in ("cases", "probes"):
        for c in data[kind]:
            e = c["expect"]
            route = e["route"]
            exp = CASE_TARGETS.get(c["id"])
            if exp is None and isinstance(e.get("target"), dict):
                exp = dict_target(e["target"])
            if route == "card" and exp is None:
                exp = {"panel": "?unverifiable"}  # a target the test cannot read: acting on it counts as wrong
            if route == "direct" and exp is None:
                exp = {}  # questions (how long, which clip, what can you do, thanks): acting on them is wrong
            items.append({"set": "eval-" + ("test" if c.get("split") == "test" else "dev") if kind == "cases" else "probes", "id": c["id"],
                          "text": c["text"], "busy": c.get("when") == "busy",
                          "nothing_selected": bool((c.get("given") or {}).get("nothing_selected")), "route": route, "exp": exp or {}})
    for rid, text, st, want in REVIEW:
        items.append({"set": "review-r1", "id": rid, "text": text, "busy": bool(st.get("busy")), "pending": bool(st.get("pending")),
                      "playing": bool(st.get("playing")), "route": "review", "want": want, "exp": {}})
    wrong, missed, times = [], [], []
    per = {}
    for it in items:
        vw = view(it["busy"], it.get("nothing_selected", False))
        vw["chatPending"] = bool(it.get("pending"))
        vw["playing"] = bool(it.get("playing"))
        r = ed.ok("instant.recognise", {"text": it["text"], "view": vw})
        times.append(r.get("us", 0))
        if it["route"] == "review":
            s = per.setdefault(it["set"], {"n": 0, "local_able": 0, "local": 0, "wrong": 0, "model_bound": 0, "deferred_ok": 0})
            s["n"] += 1
            got = r.get("intent", "") if r.get("local") else ""
            if it["want"]:
                s["local_able"] += 1
            else:
                s["model_bound"] += 1
            if got:
                s["local"] += 1
            if got != it["want"]:
                if got:
                    s["wrong"] += 1
                    wrong.append((it["set"], it["id"], it["text"], "wanted %s, got %s" % (it["want"] or "defer", got), r))
                else:
                    missed.append((it["set"], it["id"], it["text"], r.get("reason", "")))
                    s["wrong"] += 1  # here a miss is a failure too: these are the exact behaviours fixed
                    wrong.append((it["set"], it["id"], it["text"], "wanted %s, deferred: %s" % (it["want"], r.get("reason", "")), r))
            elif not it["want"]:
                s["deferred_ok"] += 1
            if a.verbose:
                print("%-16s %-12s %-6s %-22s %-40s %s" % (it["set"], it["id"], "LOCAL" if got else "-", got, r.get("reason", "")[:40], it["text"]))
            continue
        s = per.setdefault(it["set"], {"n": 0, "local_able": 0, "local": 0, "wrong": 0, "model_bound": 0, "deferred_ok": 0})
        s["n"] += 1
        able = it["route"] in LOCAL_ROUTES
        s["local_able"] += able
        s["model_bound"] += not able
        if r.get("local"):
            s["local"] += 1
            why = check_local(r, it["route"], it["exp"])
            if why:
                s["wrong"] += 1
                wrong.append((it["set"], it["id"], it["text"], why, r))
        else:
            if able:
                missed.append((it["set"], it["id"], it["text"], r.get("reason", "")))
            else:
                s["deferred_ok"] += 1
        if a.verbose:
            print("%-16s %-12s %-6s %-22s %-40s %s" % (it["set"], it["id"], "LOCAL" if r.get("local") else "-", r.get("intent", ""),
                                                       (r.get("what") or r.get("reason", ""))[:40], it["text"][:70]))
    print("%-18s %4s %6s %6s %6s %12s %6s" % ("set", "n", "able", "local", "wrong", "model-bound", "kept"))
    for k in sorted(per):
        s = per[k]
        print("%-18s %4d %6d %6d %6d %12d %6d" % (k, s["n"], s["local_able"], s["local"], s["wrong"], s["model_bound"], s["deferred_ok"]))
    tot = {k: sum(s[k] for s in per.values()) for k in ("n", "local_able", "local", "wrong", "model_bound", "deferred_ok")}
    print("ALL %(n)d phrasings: %(local)d handled locally of %(local_able)d local-able; %(wrong)d wrong; %(deferred_ok)d of %(model_bound)d model-bound deferred" % tot)
    print("recognition time: median %.0f us, worst %.0f us (in the editor, per phrasing)" % (statistics.median(times), max(times)))
    if missed and a.verbose:
        print("\nleft to the chat agent (misses, not failures):")
        for m in missed:
            print("  %-16s %-12s %-50s %s" % m)
    for w in wrong:
        print("WRONG %-16s %-12s %-60s %s" % w[:4])
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "recogniser.json"), "w") as f:
            json.dump({"per_set": per, "total": tot, "wrong": [w[:4] for w in wrong], "missed": missed,
                       "us_median": statistics.median(times), "us_worst": max(times)}, f, indent=1)
    ok = not wrong and tot["deferred_ok"] == tot["model_bound"]
    print("RECOGNISER: " + ("no wrong action, every model-bound phrasing deferred" if ok else "FAILED"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
