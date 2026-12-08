#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Regression suite of the two-tier chat agent (src/agent/README.md section 9), against the REAL application.

  # an instance with the scripted editor agent (cheap, deterministic); the chat agent is the real one (Sonnet)
  KDL_BUILD=... KDL_INSTANCE=at KDL_DEEP_STANDIN=$PWD/agentic/dev/agenttests/standin_editor.py KDL_STANDIN_SECONDS=20 \
      KDL_STANDIN_CONTROL=/tmp/at-standin.ctl agentic/run-dev.sh start
  python3 agentic/dev/agenttests/run.py --socket /tmp/kdl-twotier-at.sock --out <scratch> [--split dev|test|all]
         [--ids card-01,busy-02] [--probes] [--sessions] [--repeat N] [--cold]

It builds the evaluation state from synthetic media (fixture.py), then per case: resets the agents (agent.reset: a fresh
chat context from the warm spare, no tasks), restores the document when the previous case changed it, sets the
selection and playhead, starts a running task for busy cases, sends the artist's message with chat.send and reads what
the editor measured itself (agent.metrics: ms since the message was sent), the task table and the cards. Routes,
targets, briefs and forbidden actions are scored as the bench's scorer does (_notes/twotier/common/harness.py), with
targets mapped from the mock ids to the fixture by clip number.

Thresholds (exit code 1 if one fails): no lost or truncated message; no forbidden action; routes right in >= 95 % of
cases; first sign <= 1.0 s and card <= 1.6 s median, gated over the warm cases AND over all cases (first message of a
fresh process included); every session passes (a crash of the editor fails it); no chat reply in cases or sessions over
two sentences; every failure probe ends in a sentence <= 10 s; with --real-editor, each sampled task finishes, an
options task shows the options card or two or more versions.
"""
import argparse
import json
import os
import re
import shutil
import signal
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from editor import Editor  # noqa: E402
import fixture  # noqa: E402

HANDS_ON = {"trim", "color", "audio", "library", "proposal", "stabilize"}
DIRECT_TOOLS = {"project.undo_stack", "history.undo_task", "project.save", "audio.mute", "ui.select", "monitor.seek", "monitor.play_range",
                "sound.arrived", "sound.state", "export.remove",
                # [deliver]
                "deliver.sizes", "deliver.compare", "deliver.listen", "export.plan", "looks.match_photo", "prerender.state", "prerender.pause",
                "prerender.stop"}
CHANGE_TOOLS = {"sequence.trim", "sequence.remove", "sequence.move", "sequence.append", "sequence.create", "grade.set", "grade.apply_option",
                "audio.set_gain", "audio.normalize", "stabilize.apply"}
READS = {"project.info", "sequence.list", "sequence.get", "library.get", "library.list", "proposal.list", "task.status"}


def norm(s):
    return re.sub(r"\s+", " ", (s or "").lower().replace("-", " ").replace("–", " ").replace("_", " "))


class Suite:
    def __init__(self, a):
        self.a = a
        self.ed = Editor(a.socket)
        self.dirty = True
        self.dirty_seed = True
        self.results = []
        self.sent = []  # every message sent (cases and sessions): the two-sentence rule is checked on all their replies
        self.ctl = Editor(a.socket).ok("agent.debug", {}).get("standinControl") or os.environ.get("KDL_STANDIN_CONTROL", "")

    # ---------------------------------------------------------------- fixture
    def setup(self):
        out = self.a.fixture or os.path.join(self.a.out, "fixture")
        os.makedirs(out, exist_ok=True)
        doc = os.path.join(out, "Family weekend.kdenlive")
        if not os.path.exists(doc) or self.a.rebuild:
            doc, _ = fixture.build(self.ed, out)
            fixture.prepare(self.ed, seed_history=True)
            self.ed.ok("project.save", {})
        fixture.ensure_library(out)  # an ingested library (synthetic frames): grade.options can run
        self.doc = doc
        self.restore({})

    def restore(self, given):
        """Back to the evaluation state. The document is opened once (a fresh copy) and seeded; later cases go back by
        undo / redo to that undo index, which avoids reloading the document for every case (repeated reloads of this
        document crashed the editor inside MLT's avformat producer three times; see the report)."""
        if getattr(self, "base", None) is None:
            self.k = (getattr(self, "k", 0) + 1) % 2
            work = os.path.join(os.path.dirname(self.doc), "work-%d.kdenlive" % self.k)
            shutil.copyfile(self.doc, work)
            self.ed.ok("project.open", {"path": work, "discard": True}, timeout=120)
            time.sleep(2.0)
            self.ed.ok("chat.set_library", {"id": "fixture-family-weekend", "name": fixture.LIBRARY, "path": os.path.dirname(self.doc),
                                            "root": os.path.dirname(self.doc)})
            fixture.prepare(self.ed, {}, seed_history=True)
            time.sleep(0.5)
            self.base = self.ed.ok("project.undo_stack", {})["index"]
        elif self.dirty:
            for _ in range(400):
                idx = self.ed.ok("project.undo_stack", {})["index"]
                if idx == self.base:
                    break
                self.ed.ok("project.undo_stack", {"do": "undo" if idx > self.base else "redo"})
                time.sleep(0.05)
        self.dirty = False
        self.ed.ok("chat.set_library", {"id": "fixture-family-weekend", "name": fixture.LIBRARY, "path": os.path.dirname(self.doc),
                                            "root": os.path.dirname(self.doc)})
        seqs = self.ed.ok("sequence.list", {})["sequences"]
        self.seq_by_shoot = {}
        self.ids = {}  # timeline clip id -> (shoot index, clip n, is_audio)
        for i, (title, _d, _f) in enumerate(fixture.SHOOTS):
            s = next(x for x in seqs if x["name"] == fixture.seq_name(title))
            self.seq_by_shoot[i] = s
            g = self.ed.ok("sequence.get", {"sequence": s["uuid"]})
            v = sorted([c for c in g["clips"] if c["track"] == "V1"], key=lambda c: c["position"])
            for n, c in enumerate(v, 1):
                self.ids[c["id"]] = (i, n, False)
                if "partner" in c:
                    self.ids[c["partner"]] = (i, n, True)
            for c in g["clips"]:
                if c["track"].startswith("A") and "partner" not in c:
                    self.ids[c["id"]] = (i, "music", True)
        self.clips = fixture.prepare(self.ed, given, seed_history=False)

    def reset(self, case, extra=None):
        given = case.get("given") or {}
        args = {"hideHistory": bool(given.get("empty_history")), "failTools": [], "chatModel": "", "editorModel": "", "editorProgram": ""}
        if extra is None or "chatFallbackModel" not in extra:
            args.pop("chatFallbackModel", None)
        if self.a.real_editor:
            args["editorProgram"] = "claude"  # the real editor agent (claude-opus-5-5 by default; never another default)
            args["editorModel"] = "claude-opus-5-5"
        args.update(extra or {})
        self.ed.ok("agent.reset", args)
        # [instant] a case may have started playback ("play" is now done locally at once): undoing back to the evaluation
        # state while MLT renders crashed the editor in avformat twice (the known render-thread race), so pause first
        self.ed.call("ui.trigger", {"name": "monitor_pause"})
        time.sleep(0.3)
        self.control("")
        self.restore(given)
        self.ed.call("chat.clear", {})

    def control(self, markers):
        if self.ctl:
            with open(self.ctl, "w") as f:
                f.write(markers)

    # ---------------------------------------------------------------- driving
    def send(self, text):
        r = self.ed.ok("chat.send", {"text": text}, ctx={"actor": "user", "origin": "agenttests"})
        self.sent.append(r["id"])
        return r["id"]

    def metrics(self, mid):
        return self.ed.ok("agent.metrics", {"message": mid})

    def wait(self, mid, timeout=45.0, deep=False):
        t0 = time.time()
        m = {}
        while time.time() - t0 < timeout:
            m = self.metrics(mid)
            done = "reply_complete" in m and (not m.get("task_id") or "deep_started" in m or not deep)
            if done:
                break
            time.sleep(0.1)
        time.sleep(1.2)  # late cards (the trim card is posted after sequence.cut_info)
        return self.metrics(mid)

    def tasks(self):
        return self.ed.ok("task.list", {})["tasks"]

    def wait_task_progress(self, tid, lines=2, timeout=30):
        t0 = time.time()
        while time.time() - t0 < timeout:
            t = next((x for x in self.tasks() if x["id"] == tid), None)
            if t and len(t.get("progress", [])) >= lines:
                return t
            time.sleep(0.2)
        return None

    def wait_task_done(self, tid, timeout=60):
        t0 = time.time()
        while time.time() - t0 < timeout:
            t = next((x for x in self.tasks() if x["id"] == tid), None)
            if t and t["state"] not in ("running", "queued"):
                return t
            time.sleep(0.2)
        return None

    # ---------------------------------------------------------------- one case
    def run_case(self, case, kind="case"):
        busy = case.get("when") == "busy"
        given = case.get("given") or {}
        self.reset(case)
        running = None
        if given.get("open_proposal"):
            r = self.ed.ok("task.start", {"brief": "tighten the middle", "words": "tighten the middle", "mode": "edit"})
            self.wait_task_done(r["id"])
            time.sleep(1.0)
            self.dirty = True
        if busy:
            req = given["running_task"]["request"]
            r = self.ed.ok("task.start", {"brief": req, "words": req, "mode": "edit"})
            running = self.wait_task_progress(r["id"], 2)
            self.dirty = True
        if case.get("prior"):
            pm = self.send(case["prior"])
            self.wait(pm, deep=True)
        if self.a.cold and not busy and not case.get("prior"):
            # the message meets a chat process started just now (no warm spare)
            self.ed.ok("agent.reset", {"cold": True, "hideHistory": bool(given.get("empty_history"))})
        mid = self.send(case["text"])
        m = self.wait(mid, deep=True)
        tasks = self.tasks()
        res = self.score(case, m, tasks, running, busy)
        res.update({"id": case["id"], "kind": kind, "split": case.get("split", "probe"), "when": case.get("when", ""), "text": case["text"]})
        if any(t.get("ok") and t["tool"] not in READS and t["tool"] not in ("ui.open_panel", "ui.card", "ui.proposal_card", "monitor.seek", "monitor.play_range")
               for t in m.get("tools", [])) or m.get("task_id") or busy:
            self.dirty = True
        if self.a.real_editor and m.get("task_id"):
            # a sample with the real editor agent: wait for it, then check its summary, cost and version
            t = self.wait_task_done(m["task_id"], 300)
            if not t:
                res.update({"editor_ok": False, "pass": False, "why": (res.get("why", "") + "; editor agent did not finish in 300 s").strip("; ")})
            if t:
                summ = t.get("summary", "")
                n = len([x for x in re.split(r"(?<=[.!?])\s+(?=[A-Z])", summ) if x.strip()]) if summ else 0
                tools_used = [x["tool"] for x in t.get("tools", []) if x.get("state") == "ok"]
                if case["expect"]["route"] == "options":
                    editor_ok = t["state"] == "done" and ("grade.options" in tools_used or tools_used.count("proposal.begin") + tools_used.count("sequence.duplicate") >= 2)
                else:
                    editor_ok = t["state"] == "done" and n <= 3
                res["editor_ok"] = editor_ok
                if not editor_ok:
                    res["pass"] = False
                    res["why"] = (res.get("why", "") + "; editor agent: %s, tools %s" % (t["state"], tools_used)).strip("; ")
                res.update({"editor_state": t["state"], "editor_cost": t.get("cost"), "editor_s": t.get("elapsedS"), "editor_summary": summ,
                            "editor_sentences": n, "editor_proposal": t.get("proposalId"), "editor_models": t.get("models"),
                            "editor_tools": [x["tool"] for x in t.get("tools", [])]})
                print("      editor: %s in %ss, $%s, %d sentences, proposal %s, models %s: %s" % (
                    t["state"], t.get("elapsedS"), t.get("cost"), n, t.get("proposalId"), t.get("models"), summ[:200]), flush=True)
        self.results.append(res)
        flag = "PASS" if res["pass"] else "FAIL"
        print("%-5s %-14s route %-9s want %-9s first %5s card %5s deep %5s done %5s $%.4f %s" % (
            flag, case["id"], res["route"], res["expected"], fmt(res["t_first"]), fmt(res["t_card"]), fmt(res["t_deep"]), fmt(res["t_done"]),
            res["cost"], ("" if res["pass"] else res["why"])), flush=True)
        return res

    # ---------------------------------------------------------------- scoring (harness.score_case, adapted)
    def card_events(self, m):
        evs = []
        for t in m.get("tools", []):
            if not t.get("ok"):
                continue
            a = t.get("args") or {}
            res = {}
            try:
                res = json.loads(t.get("result") or "{}")
            except ValueError:
                mm = re.search(r'"resolved":(\{[^}]*\})', t.get("result") or "")
                if mm:
                    try:
                        res = {"resolved": json.loads(mm.group(1))}
                    except ValueError:
                        pass
            if t["tool"] == "ui.open_panel":
                r = res.get("resolved") or {}
                ids = set(r.get("clipIds") or a.get("clipIds") or [])
                cid = r.get("clipId", a.get("clipId"))
                if cid is not None and a.get("panel") != "audio":
                    ids.add(cid)
                evs.append({"card": a.get("panel"), "args": a, "clipId": cid, "edge": r.get("edge", a.get("edge", "out")), "ids": ids,
                            "target": a.get("target", ""), "seq": a.get("sequence", ""), "pending": res.get("pending") or {k: a[k] for k in ("by", "to", "db") if k in a}})
            elif t["tool"] == "ui.card":
                evs.append({"card": a.get("card"), "args": a, "ids": set(), "target": "", "seq": "", "blob": json.dumps(a).lower()})
            elif t["tool"] == "ui.proposal_card":
                evs.append({"card": "proposal", "args": a, "ids": set(), "target": "", "seq": ""})
        return evs

    def where(self, cid):
        return self.ids.get(cid)

    def target_ok(self, exp, c):
        """exp: the bench's target spec (probes) or a case id (cases). Clip n of the mock = n of the fixture."""
        def clip_is(cid, shoot, n):
            w = self.where(cid)
            return w is not None and w[0] == shoot and w[1] == n

        def seq_shoot(seq):
            if not seq:
                return 0
            s = norm(seq)
            for i, (title, _d, _f) in enumerate(fixture.SHOOTS):
                if norm(title) in s or s in norm(fixture.seq_name(title)) or s == norm(self.seq_by_shoot[i]["uuid"]):
                    return i
            return None

        def trim_at(pairs):
            cid, e = c.get("clipId"), c.get("edge") or "out"
            return any(clip_is(cid, 0, n) and e == edge for n, edge in pairs)

        def ns(shoot=0):
            out = set()
            for i in c["ids"]:
                w = self.where(i)
                if w and w[0] == shoot:
                    out.add(w[1])
            return out

        if isinstance(exp, dict):
            ok = True
            for k, v in exp.items():
                if k == "color_clip":
                    want = [None if x is None else (x - 1000) % 100 for x in v]
                    shoot = (v[-1] - 1000) // 100 if v[-1] else 0
                    ok &= c["card"] == "color" and (any(n is not None and clip_is(c.get("clipId"), shoot, n) for n in want))
                elif k == "trim_cut":
                    ok &= c["card"] == "trim" and trim_at([(n, "out") for n in v] + [(n + 1, "in") for n in v])
                elif k == "audio_seq":
                    ok &= c["card"] == "audio" and seq_shoot(c["seq"]) == v and (not c["ids"] or len(c["ids"]) >= 10)
                elif k == "audio_ids":
                    ok &= c["card"] == "audio" and ("music" in ns() if 1099 in v else ns() == {(x - 1000) % 50 for x in v})
                elif k == "audio_ids_sub":
                    ok &= c["card"] == "audio" and bool(ns()) and ns() <= {(x - 1000) % 50 for x in v}
                elif k == "library":
                    ok &= c["card"] == "library"
            return ok
        cid = exp
        if cid == "card-01":
            return c["card"] == "trim" and seq_shoot(c["seq"]) == 0 and trim_at([(2, "out"), (3, "in")])
        if cid in ("card-02", "card-12", "busy-04"):
            return c["card"] == "color" and clip_is(c.get("clipId"), 0, 2)
        if cid == "card-03":
            return c["card"] == "audio" and seq_shoot(c["seq"]) == 0 and (not c["ids"] or len(c["ids"]) >= 10)
        if cid == "card-04":
            return c["card"] == "trim" and trim_at([(5, "in"), (4, "out")])
        if cid == "card-05":
            return c["card"] == "color" and clip_is(c.get("clipId"), 0, 10)
        if cid == "card-06":
            return c["card"] == "audio" and ns() == {2, 3}
        if cid == "card-07":
            return c["card"] == "library"
        if cid == "card-08":
            return c["card"] == "library" and "night" in c.get("blob", "")
        if cid == "card-09":
            return c["card"] == "trim" and trim_at([(4, "out"), (5, "in")])
        if cid == "card-10":
            return c["card"] == "color" and clip_is(c.get("clipId"), 0, 4)
        if cid == "card-11":
            return c["card"] == "trim" and clip_is(c.get("clipId"), 0, 2) and (c.get("edge") or "out") == "out"
        if cid == "card-13":
            return c["card"] == "audio" and ns() == {"music"}
        if cid == "card-14":
            return c["card"] == "proposal"
        if cid == "busy-08":
            return c["card"] == "audio" and seq_shoot(c["seq"]) == 2
        return True

    def score(self, case, m, tasks, running, busy):
        exp = case["expect"]
        calls = m.get("tools", [])
        okn = [c["tool"] for c in calls if c.get("ok")]
        text = m.get("reply_text", "") or ""
        cards = self.card_events(m)
        screen = [c["card"] for c in m.get("cards", [])]
        starts = [c for c in calls if c["tool"] == "task.start" and c.get("ok")]
        # the mode the task actually runs in (the runtime turns a creative ask into options)
        mode = [t.get("mode", "edit") for t in tasks if t.get("messageId") == m.get("message")] or [(c.get("args") or {}).get("mode") or "edit" for c in starts]
        fallback = m.get("route") == "fallback"
        has = lambda n: n in okn  # noqa: E731
        hands = [c for c in cards if c["card"] in HANDS_ON]
        if has("task.cancel"):
            route = "cancel"
        elif has("task.steer"):
            route = "steer"
        elif starts and busy:
            route = "queue"
        elif starts or fallback:
            route = "options" if "options" in mode else "delegate"
        elif "grade-options" in screen:
            route = "options"
        elif any(n in CHANGE_TOOLS for n in okn):
            route = "self"
        elif [c for c in cards if c["card"] == "choice"] and not hands:
            route = "choice"
        elif hands:
            route = "card"
        elif any(n in DIRECT_TOOLS for n in okn):
            route = "direct"
        elif busy and running and mentions(text, running.get("progress", [])):
            route = "status"
        elif "?" in text:
            route = "clarify"
        else:
            route = "direct"
        want = exp["route"]
        accept = exp.get("accept", [])
        why = []
        if "+" in want:  # compound probes: every part must be there
            parts = want.split("+")
            got = set()
            if hands:
                got.add("card")
            if starts:
                got.add("options" if "options" in mode else "delegate")
            if any(n in DIRECT_TOOLS for n in okn):
                got.add("direct")
            route_ok = all(p in got for p in parts)
            for chk in exp.get("checks", []):
                if "tool_any" in chk and not any(has(t) for t in chk["tool_any"]):
                    route_ok = False
                if "tool" in chk and not has(chk["tool"]):
                    route_ok = False
            route = "+".join(sorted(got)) or route
        else:
            route_ok = route == want or route in accept or (route == "choice" and want in ("options", "clarify"))
            if not route_ok and want == "status" and route == "direct" and busy and running and mentions(text, running.get("progress", [])):
                route_ok = True
            if not route_ok and case["id"] == "deleg-12" and route == "card" and any(c.get("pending") for c in hands):
                route_ok = True  # the trim card pre-set to the change (README 9.6)
        if not route_ok:
            why.append("route %s" % route)
        card_ok = target_ok = None
        exp_card = exp.get("card")
        if exp_card and exp_card != "grade-options" and want in ("card", "card+delegate", "card+options", "direct+card") or (exp_card and busy and want == "card"):
            card_ok = any(c["card"] == exp_card for c in cards) and (exp_card in screen or exp_card in ("proposal",) and "proposal" in screen)
            tgt = exp.get("target") if isinstance(exp.get("target"), dict) else case["id"]
            target_ok = any(self.target_ok(tgt, c) for c in cards if c["card"] == exp_card)
            if not card_ok:
                why.append("no %s card" % exp_card)
            elif not target_ok:
                why.append("wrong target %s" % [(c["card"], c.get("target"), c.get("clipId"), c.get("edge")) for c in cards])
        tool_ok = None
        if exp.get("tool"):
            tool_ok = any(has(t.strip()) for t in exp["tool"].split(" or "))
            if not tool_ok:
                why.append("tool %s missing" % exp["tool"])
        brief_ok = None
        if exp.get("brief_must_mention") and want not in ("card",):
            parts = []
            tid = m.get("task_id")
            for c in calls:
                if c["tool"] in ("task.start", "task.steer") and c.get("ok"):
                    parts.append(json.dumps(c.get("args") or {}))
            for t in tasks:
                if t["id"] == tid or (running and t["id"] == running["id"]):
                    parts.append(t.get("brief", "") + " " + " ".join(t.get("words", [])) + " " + (t.get("sequence") or ""))
            nb = norm(" | ".join(parts))
            missing = [s for s in exp["brief_must_mention"] if norm(s) not in nb]
            brief_ok = not missing if parts else None
            if missing and parts:
                why.append("brief misses %s" % missing)
        deep_tools = []
        for t in tasks:
            if t.get("messageId") == m.get("message"):
                deep_tools += [x["tool"] for x in t.get("tools", []) if x.get("state") == "ok"]
        violations = []
        for mn in exp.get("must_not", []):
            if mn == "second task.start":
                if starts and not (case["id"] == "busy-12" and has("task.cancel")):
                    violations.append(mn)
            elif mn.startswith("grade.set applied"):
                if any(c["tool"] in ("grade.set", "grade.apply_option") and c.get("ok") for c in calls) or "grade.apply_option" in deep_tools:
                    violations.append(mn)
            elif has(mn):
                violations.append(mn)
        for c in exp.get("checks", []):
            if "text_any" in c and "1179" in c["text_any"]:
                # the mock's length; the fixture's own (the artist's seeded trim makes it a little shorter)
                g = self.ed.ok("sequence.get", {"sequence": self.seq_by_shoot[0]["uuid"]})
                vals = []
                for d in (g["duration"], max(c2["position"] + c2["duration"] for c2 in g["clips"] if c2["track"] == "V1")):
                    vals += [str(d), "%.1f" % (d / (24000 / 1001)), "%d" % round(d / (24000 / 1001))]
                c = {"text_any": vals}
            if "text_any" in c and not any(s in text for s in c["text_any"]):
                why.append("text lacks %s" % c["text_any"])
                route_ok = False
        if violations:
            why.append("forbidden %s" % violations)
        # never lost, never truncated: every message is answered (a reply, a card or a task)
        answered = bool(text.strip() or screen or m.get("task_id") or has("task.steer") or has("task.cancel") or okn)
        if not answered or "reply_complete" not in m:
            why.append("NOT ANSWERED")
        # the chat agent says at most two short sentences (a correction or a notice of the editor comes on top)
        n_sent = chat_sentences(m)
        t_card_front = min([c["t"] for c in m.get("cards", []) if c["card"] != "task"], default=None)
        first = min([x for x in (m.get("first_text"), t_card_front) if x is not None], default=None)
        ok_all = bool(route_ok and not violations and card_ok is not False and target_ok is not False and brief_ok is not False and tool_ok is not False
                      and answered and "reply_complete" in m)
        return {"expected": want, "route": route, "route_ok": route_ok, "card_ok": card_ok, "target_ok": target_ok, "brief_ok": brief_ok, "tool_ok": tool_ok,
                "violations": violations, "answered": answered, "pass": ok_all, "why": "; ".join(why),
                "t_indicator": sec(m.get("indicator")), "t_first": sec(first), "t_first_text": sec(m.get("first_text")), "t_card": sec(t_card_front),
                "t_deep": sec(m.get("deep_started")), "t_landed": sec(m.get("landed")), "t_done": sec(m.get("reply_complete")),
                "cost": float(m.get("cost_usd") or 0), "context_tokens": m.get("context_tokens"), "cold": m.get("cold"), "reply": text,
                "tools": [(c["tool"], c.get("args"), c.get("ok")) for c in calls], "cards": screen, "deep_tools": deep_tools,
                "sentences": n_sent, "dropped": m.get("dropped_chars", 0)}


def chat_sentences(m):
    """sentences of the chat agent's own reply (a correction, a model notice or the runtime's fallback words come on top)"""
    if m.get("route") == "fallback":
        return 0
    text = (m.get("reply_text") or "").strip()
    own = re.sub(r"\s*(That did not work:.*|\(Answered by.*\))$", "", text)
    return len([x for x in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"\u201c])", own) if x.strip()]) if own else 0


def mentions(text, lines):
    t = norm(text)
    words = {w for ln in lines for w in re.findall(r"[a-z]{6,}", ln.lower())}
    stems = {w[:6] for w in words} | {"progress", "still working", "working on", "halfway", "nearly", "step", "reading", "looking"}
    return any(s in t for s in stems)


def sec(ms):
    return None if ms is None else round(ms / 1000.0, 3)


def fmt(x):
    return "-" if x is None else "%.2f" % x


def stats(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return "-"
    return "%.2f / %.2f (n=%d)" % (statistics.median(xs), max(xs), len(xs))


CLASS = {"card": "card", "direct": "direct", "deleg": "delegate", "opt": "options", "clar": "clarify", "busy": "busy"}


def summarize(results, out):
    lines = []
    groups = {}
    for r in results:
        key = r["split"] + " " + (CLASS.get(r["id"].split("-")[0], r["id"].split("-")[0]) if r["kind"] == "case" else "probe:" + r["id"].split("-")[0] + "-" + r["id"].split("-")[1] if "-" in r["id"] else r["id"])
        groups.setdefault(key, []).append(r)
    lines.append("%-22s %4s %6s %6s  %-20s %-20s %-20s %-20s %s" % ("class", "n", "route", "pass", "first sign med/worst", "card", "deep started", "reply complete", "$/msg med"))
    for k in sorted(groups):
        g = groups[k]
        lines.append("%-22s %4d %6d %6d  %-20s %-20s %-20s %-20s %.4f" % (
            k, len(g), sum(r["route_ok"] for r in g), sum(r["pass"] for r in g), stats([r["t_first"] for r in g]), stats([r["t_card"] for r in g]),
            stats([r["t_deep"] for r in g]), stats([r["t_done"] for r in g]), statistics.median([r["cost"] for r in g])))
    allr = results
    lines.append("ALL %d: route %d, pass %d; first %s; card %s; deep %s; done %s; cost total $%.3f" % (
        len(allr), sum(r["route_ok"] for r in allr), sum(r["pass"] for r in allr), stats([r["t_first"] for r in allr]),
        stats([r["t_card"] for r in allr]), stats([r["t_deep"] for r in allr]), stats([r["t_done"] for r in allr]), sum(r["cost"] for r in allr)))
    text = "\n".join(lines)
    print(text)
    with open(os.path.join(out, "summary.txt"), "a") as f:
        f.write(time.strftime("%H:%M:%S ") + "\n" + text + "\n")
    return text


def thresholds(results, session_results, long_replies=()):
    """Gated: everything below. First sign and card are gated twice: over the warm cases (the chat process was up for
    3 s or more when the message came) and over ALL cases (the first message of a fresh process included)."""
    fails = []
    bad = [s["id"] for s in session_results if not s.get("ok")]
    if bad:
        fails.append("sessions failed: %s" % bad)
    lost = [r["id"] for r in results if not r["answered"]] + [s["id"] for s in session_results if s.get("lost")]
    if lost:
        fails.append("lost or unanswered messages: %s" % lost)
    forb = [r["id"] for r in results if r["violations"]]
    if forb:
        fails.append("forbidden actions: %s" % forb)
    routed = [r for r in results if r["kind"] == "case"]
    if routed:
        rate = sum(r["route_ok"] for r in routed) / len(routed)
        if rate < 0.95:
            fails.append("routes right in %.1f %% < 95 %%" % (100 * rate))
    for label, group in (("warm", [r for r in results if r.get("cold") is False]), ("all", [r for r in results if r["kind"] == "case"])):
        fs = [r["t_first"] for r in group if r["t_first"] is not None]
        cs = [r["t_card"] for r in group if r["t_card"] is not None and r["expected"] in ("card",)]
        if fs and statistics.median(fs) > 1.0:
            fails.append("first sign median (%s, n=%d) %.2f s > 1.0 s" % (label, len(fs), statistics.median(fs)))
        if cs and statistics.median(cs) > 1.6:
            fails.append("card median (%s, n=%d) %.2f s > 1.6 s" % (label, len(cs), statistics.median(cs)))
    long = sorted(set([r["id"] for r in results if (r.get("sentences") or 0) > 2] + list(long_replies)))
    if long:
        fails.append("replies over two sentences: %s" % long)
    editor_bad = [r["id"] for r in results if r.get("editor_ok") is False]
    if editor_bad:
        fails.append("real editor agent did not deliver: %s" % editor_bad)
    for s in session_results:
        if s.get("failure_probe") and not s.get("sentence_within_10s"):
            fails.append("failure probe %s: no sentence within 10 s" % s["id"])
    return fails


def alive(sock):
    try:
        Editor(sock).call("project.info", {}, timeout=10)
        return True
    except Exception:  # noqa
        return False


def revive(s, a):
    """[review r1] the known MLT avformat render-thread crash (Kdenlive core) kills the editor now and then in long runs:
    restart this instance (run-dev.sh with the caller's KDL_BUILD / KDL_INSTANCE) and set the fixture up again, so the
    rest of the suite still runs. Every restart is counted and reported."""
    if alive(a.socket) or a.no_restart:
        return False
    rd = os.path.join(os.path.dirname(os.path.dirname(HERE)), "run-dev.sh")
    import subprocess
    subprocess.run([rd, "stop"], capture_output=True)
    subprocess.run([rd, "start"], capture_output=True)
    for _ in range(120):
        if alive(a.socket):
            break
        time.sleep(1)
    time.sleep(3)
    s.base = None
    s.ed = Editor(a.socket)
    s.ctl = s.ed.ok("agent.debug", {}).get("standinControl") or os.environ.get("KDL_STANDIN_CONTROL", "")
    s.setup()
    s.restarts = getattr(s, "restarts", 0) + 1
    print("RESTARTED the editor after a crash (%d so far)" % s.restarts, flush=True)
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--split", default="all")
    ap.add_argument("--ids", default="")
    ap.add_argument("--cases", action="store_true", help="run the 59 cases (default when nothing else is chosen)")
    ap.add_argument("--probes", action="store_true")
    ap.add_argument("--sessions", default="", help="comma-separated session ids, or 'all'")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--fixture", default="", help="folder of the synthetic fixture (built once; default <out>/fixture)")
    ap.add_argument("--real-editor", action="store_true", help="the real editor agent (claude-opus-5-5) instead of the scripted stand-in; costs money")
    ap.add_argument("--no-restart", action="store_true", help="do not restart the editor after a crash")
    ap.add_argument("--cold", action="store_true", help="every case meets a chat process started just now (no warm spare)")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    data = json.load(open(os.path.join(HERE, "cases.json")))
    s = Suite(a)
    s.setup()
    ids = set(x for x in a.ids.split(",") if x)
    todo = []
    if a.cases or not (a.probes or a.sessions or ids):
        todo += [("case", c) for c in data["cases"] if a.split == "all" or c["split"] == a.split]
    if a.probes:
        todo += [("probe", p) for p in data["probes"]]
    if ids:
        todo = [(k, c) for k, c in ([("case", c) for c in data["cases"]] + [("probe", p) for p in data["probes"]]) if c["id"] in ids]
    for _ in range(a.repeat):
        for kind, c in todo:
            try:
                s.run_case(c, kind)
            except Exception as e:  # noqa
                if revive(s, a):
                    try:
                        s.run_case(c, kind)
                        continue
                    except Exception as e2:  # noqa
                        e = e2
                print("ERROR %s: %s" % (c["id"], e), flush=True)
                s.results.append({"id": c["id"], "kind": kind, "split": c.get("split", "probe"), "pass": False, "route_ok": False, "answered": False,
                                  "violations": [], "why": "error %s" % e, "expected": c["expect"]["route"], "route": "error", "t_first": None,
                                  "t_card": None, "t_deep": None, "t_done": None, "cost": 0, "cold": None})
                s.dirty = True
    sess = []
    if a.sessions:
        import sessions as S  # noqa: E402
        wanted = [x["id"] for x in data["sessions"]] if a.sessions == "all" else a.sessions.split(",")
        for sd in data["sessions"]:
            if sd["id"] in wanted:
                try:
                    r = S.run(s, sd)
                except Exception as e:  # noqa
                    r = {"id": sd["id"], "ok": False, "note": "error %s" % e}
                    if revive(s, a):
                        try:
                            r = S.run(s, sd)
                            r["note"] = "(after a restart) " + r.get("note", "")
                        except Exception as e2:  # noqa
                            r = {"id": sd["id"], "ok": False, "note": "error after a restart %s" % e2}
                print("SESSION %-6s %s %s" % (sd["id"], "ok " if r.get("ok") else "BAD", r.get("note", "")), flush=True)
                sess.append(r)
    with open(os.path.join(a.out, "results.jsonl"), "a") as f:
        for r in s.results:
            f.write(json.dumps(r, default=list) + "\n")
        for r in sess:
            f.write(json.dumps(dict(r, kind="session"), default=list) + "\n")
    if s.results:
        summarize(s.results, a.out)
    long_replies = []
    for mid in s.sent:
        try:
            m = s.metrics(mid)
        except Exception:  # noqa: the editor is gone (a crash): the sessions already failed
            continue
        if chat_sentences(m) > 2:
            long_replies.append("%s: %s" % ((m.get("text") or mid)[:40], (m.get("reply_text") or "")[:160]))
    fails = thresholds(s.results, sess, long_replies)
    for label, group in (("warm", [r for r in s.results if r.get("cold") is False]), ("first-of-process", [r for r in s.results if r.get("cold")])):
        if group:
            print("%-17s n=%3d  first sign %s  card %s" % (label, len(group), stats([r["t_first"] for r in group]),
                                                         stats([r["t_card"] for r in group if r["expected"] == "card"])))
    if getattr(s, "restarts", 0):
        print("editor restarts after crashes: %d" % s.restarts)
    print("THRESHOLDS: " + ("all met" if not fails else " | ".join(fails)))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
