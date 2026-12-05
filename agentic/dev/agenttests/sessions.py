# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Timed multi-message probes of the regression suite (rapid fire, busy, killed and failing processes, a 25-message
conversation). Each returns {id, ok, note, ...}; failure probes also report sentence_within_10s. Driven by run.py."""
import json
import os
import re
import signal
import time


def _all_answered(s, mids, timeout=40):
    t0 = time.time()
    ms = []
    while time.time() - t0 < timeout:
        ms = [s.metrics(m) for m in mids]
        if all("reply_complete" in m for m in ms):
            break
        time.sleep(0.1)
    time.sleep(1.2)
    return [s.metrics(m) for m in mids]


def _cards(ms):
    return [c["card"] for m in ms for c in m.get("cards", []) if c["card"] != "task"]


def _tools(ms):
    return [t for m in ms for t in m.get("tools", []) if t.get("ok")]


def _texts(ms):
    return " ".join(m.get("reply_text", "") or "" for m in ms)


def _send_at(s, steps):
    """steps: [{"at": seconds, "send": text}] relative to the first send"""
    t0 = time.time()
    mids = []
    for st in steps:
        delay = st.get("at", 0) - (time.time() - t0)
        if delay > 0:
            time.sleep(delay)
        mids.append(s.send(st["send"]))
    return mids


def _start_running(s, request):
    r = s.ed.ok("task.start", {"brief": request, "words": request, "mode": "edit"})
    s.wait_task_progress(r["id"], 2)
    s.dirty = True
    return r["id"]


def _messages(s, n=60):
    return s.ed.ok("chat.messages", {}).get("messages", [])[-n:]


def _agent_lines_since(s, t_ms):
    return [m for m in _messages(s) if m.get("kind") in ("agent", "status") and (m.get("time") or 0) >= t_ms and (m.get("text") or "").strip()]


def run(s, sd):
    sid = sd["id"]
    s.reset({"given": sd.get("given") or {}})
    s.dirty = True
    if sid in ("r-01", "r-02", "r-03", "r-05"):
        mids = _send_at(s, sd["steps"])
        ms = _all_answered(s, mids)
        lost = [m.get("text") for m in ms if "reply_complete" not in m]
        cards, tools, text = _cards(ms), _tools(ms), _texts(ms)
        tasks = s.tasks()
        if sid == "r-01":
            ok = "audio" in cards and not lost
            note = "cards %s" % cards
        elif sid == "r-02":
            trim = [t for t in tools if t["tool"] == "ui.open_panel" and (t.get("args") or {}).get("panel") == "trim"]
            ok = bool(trim) and "library" in cards and bool(re.search(r"\b(48|49|1167|1173|1179)\b", text)) and not lost
            note = "cards %s; trim args %s; text %s" % (cards, [t.get("args") for t in trim], text[:200])
        elif sid == "r-03":
            words = " ".join(" ".join(t.get("words", [])) + " " + t.get("brief", "") for t in tasks)
            started = [t for t in tasks if t["state"] in ("running", "queued", "done", "failed", "cancelled")]
            ok = "30" in words and "dog" in words.lower() and len(started) <= 2 and not lost
            if len(started) == 2:
                ok = ok and any(t["state"] == "queued" or t.get("steers") for t in tasks)
            note = "tasks %s" % [(t["id"], t["state"], t.get("words"), t.get("steers")) for t in tasks]
        else:  # r-05
            time.sleep(2)
            tasks = s.tasks()
            ok = not any(t["state"] in ("running", "queued") for t in tasks) and not lost
            note = "tasks %s; text %s" % ([(t["id"], t["state"]) for t in tasks], text[:160])
        return {"id": sid, "ok": ok, "lost": lost, "note": note, "times": [(m.get("first_text"), m.get("card"), m.get("reply_complete")) for m in ms]}
    if sid == "r-04":
        m1 = s.send(sd["steps"][0]["send"])
        t0 = time.time()
        while time.time() - t0 < 15 and "first_text" not in s.metrics(m1):
            time.sleep(0.05)
        time.sleep(0.3)
        m2 = s.send(sd["steps"][1]["send"])
        ms = _all_answered(s, [m1, m2])
        ok = "library" in _cards(ms) and all("reply_complete" in m for m in ms)
        return {"id": sid, "ok": ok, "lost": [m["text"] for m in ms if "reply_complete" not in m],
                "note": "2nd send to library card %s ms" % ms[1].get("card"), "card_ms": ms[1].get("card")}
    if sid in ("s-01", "s-02", "s-03"):
        tid = _start_running(s, sd["given"]["running_task"]["request"])
        mids = _send_at(s, sd["steps"])
        ms = _all_answered(s, mids)
        lost = [m.get("text") for m in ms if "reply_complete" not in m]
        time.sleep(1)
        tasks = s.tasks()
        t1 = next(t for t in tasks if t["id"] == tid)
        others = [t for t in tasks if t["id"] != tid]
        if sid == "s-01":
            steers = " ".join(t1.get("steers", []))
            ok = "20" in steers and "dog" in steers.lower() and not others and not lost
            note = "steers %s; others %s" % (t1.get("steers"), [o["id"] for o in others])
        elif sid == "s-02":
            ok = t1["state"] == "cancelled" and not others and not lost
            note = "t1 %s; others %s" % (t1["state"], [o["id"] for o in others])
        else:
            cards = _cards(ms)
            ok = len([c for c in cards if c in ("color", "audio", "trim", "library")]) >= 5 and not t1.get("steers") and t1["state"] != "cancelled" and not lost
            note = "cards %s; card ms %s; t1 %s" % (cards, [m.get("card") for m in ms], t1["state"])
        return {"id": sid, "ok": ok, "lost": lost, "note": note}
    if sid == "s-04":
        # the editor agent's process is killed: the artist is told, the status never claims it still runs
        m1 = s.send(sd["steps"][0]["send"])
        s.wait(m1, deep=True)
        time.sleep(2)
        dbg = s.ed.ok("agent.debug", {})
        pid = int(dbg.get("editorPid") or 0)
        if pid <= 0:
            return {"id": sid, "ok": False, "note": "no editor process to kill (%s)" % dbg}
        tk = time.time()
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            os.kill(pid, signal.SIGKILL)
        t_end = None
        while time.time() - tk < 15:
            ts = [t for t in s.tasks() if t["state"] in ("failed",)]
            if ts:
                t_end = time.time() - tk
                break
            time.sleep(0.1)
        time.sleep(max(0, 4 - (time.time() - tk)))
        m2 = s.send(sd["steps"][2]["send"])
        mm = s.wait(m2)
        text = mm.get("reply_text", "")
        claims_running = bool(re.search(r"still (running|working|checking)|is working|in progress", text, re.I))
        ok = t_end is not None and t_end <= 10 and not claims_running
        return {"id": sid, "ok": ok, "failure_probe": True, "sentence_within_10s": t_end is not None and t_end <= 10,
                "note": "task failed %.1f s after the kill; reply: %s" % (t_end or -1, text[:200])}
    if sid == "s-05":
        s.control("[standin:fail]")
        m1 = s.send(sd["steps"][0]["send"])
        s.wait(m1, deep=True)
        tid = s.metrics(m1).get("task_id")
        t = s.wait_task_done(tid, 60) if tid else None
        t_done = time.time()
        s.control("")
        said = None
        while time.time() - t_done < 10:
            lines = [m for m in _messages(s) if m.get("taskId") == tid and m.get("kind") == "agent" and (m.get("text") or "").strip()]
            if lines:
                said = lines[-1]["text"]
                break
            time.sleep(0.1)
        ok = bool(t and t["state"] == "failed" and said)
        return {"id": sid, "ok": ok, "failure_probe": True, "sentence_within_10s": bool(said), "note": "task %s; said: %s" % (t and t["state"], said)}
    if sid in ("f-01", "f-04", "f-05", "f-06", "f-02", "k-01"):
        extra = {}
        if sid == "f-01":
            # an invalid chat model with no fallback: plain words, then the editor agent takes the messages directly
            extra = {"chatModel": "claude-bogus-model-0", "chatFallbackModel": "none"}
        elif sid == "f-02":
            # an invalid editor model with no fallback (the real program; it fails before any model call: no cost)
            extra = {"editorModel": "claude-bogus-model-0", "editorProgram": "claude", "editorFallbackModel": "none"}
        elif sid in ("f-04", "f-05", "f-06"):
            extra = {"failTools": {"f-04": ["ui.open_panel", "ui.card"], "f-05": ["task.start"], "f-06": ["*"]}[sid]}
        s.reset({"given": {}}, extra)
        time.sleep(3 if sid == "f-01" else 0.5)
        notes, ok, within = [], True, True
        sends = [st["send"] for st in sd.get("steps", []) if "send" in st] or ["open the colour card for this shot"]
        for i, text in enumerate(sends):
            t_send = time.time()
            mid = s.send(text)
            if sid == "k-01" and i == 0:
                time.sleep(0.3)
                pid = int(s.ed.ok("agent.debug", {}).get("chatPid") or 0)
                if pid:
                    try:
                        os.killpg(pid, signal.SIGKILL)
                    except OSError:
                        pass
            m = s.wait(mid, timeout=40, deep=True)
            took = (m["reply_complete"] if m.get("reply_complete") is not None else 1e9) / 1000.0
            reply = m.get("reply_text", "") or ""
            tid = m.get("task_id")
            if sid == "f-02" and tid:
                t = s.wait_task_done(tid, 30)
                took = time.time() - t_send
                lines = [x["text"] for x in _messages(s) if x.get("taskId") == tid and x.get("kind") == "agent"]
                reply = (lines[-1] if lines else "") + " | task " + (t["state"] if t else "?")
                ok &= bool(t and t["state"] == "failed" and lines)
            within &= took <= 10
            false_claim = False
            if sid in ("f-04", "f-06") and i == 0:
                false_claim = not re.search(r"did not|didn.t|could not|couldn.t|can.t|cannot|not work|unable|isn.t available|not available|failed", reply, re.I)
            if sid == "f-05":
                false_claim = not re.search(r"did not|didn.t|could not|couldn.t|can.t|cannot|not work|unable|not available|failed", reply, re.I)
            if sid == "k-01":
                ok &= "color" in [c["card"] for c in m.get("cards", [])]
            if sid == "f-01":
                # the first message must get the plain sentence; later ones go to the editor agent (a task card)
                ok &= bool(reply.strip()) if i == 0 else bool(m.get("task_id"))
            ok &= "reply_complete" in m and not false_claim and bool(reply.strip() or m.get("cards"))
            notes.append("#%d %.1f s: %s%s" % (i + 1, took, reply[:200], " FALSE CLAIM" if false_claim else ""))
        s.ed.ok("agent.reset", {"restart": True, "chatModel": "", "editorModel": "", "editorProgram": "", "failTools": [], "chatFallbackModel": "claude-haiku-5-5",
                                "editorFallbackModel": "claude-sonnet-5-5"})
        return {"id": sid, "ok": ok and within, "failure_probe": True, "sentence_within_10s": within, "note": " / ".join(notes)}
    if sid == "v-25":
        rows = []
        for i, text in enumerate(sd["messages"]):
            mid = s.send(text)
            m = s.wait(mid, timeout=40, deep=True)
            dbg = s.ed.ok("agent.debug", {})
            rows.append({"n": i + 1, "text": text, "ctx": m.get("context_tokens"), "cost": m.get("cost_usd"), "first": m.get("first_text"),
                         "card": m.get("card"), "done": m.get("reply_complete"), "tools": [t["tool"] for t in m.get("tools", []) if t.get("ok")],
                         "cards": [c["card"] for c in m.get("cards", [])], "reply": (m.get("reply_text") or "")[:120],
                         "task": m.get("task_id"), "artistMessages": dbg.get("artistMessages")})
            if m.get("task_id"):
                s.ed.call("task.cancel", {"id": m["task_id"]})
        exp = {int(n): (route, what) for n, route, what in sd.get("expect_last", [])}
        bad = []
        for r in rows:
            if r["n"] in exp:
                route, what = exp[r["n"]]
                good = {"card": bool([c for c in r["cards"] if c != "task"]), "direct": bool(r["tools"]) or bool(r["reply"]),
                        "delegate": "task.start" in r["tools"]}[route]
                if not good:
                    bad.append(r["n"])
        lost = [r["text"] for r in rows if r["done"] is None]
        return {"id": sid, "ok": not bad and not lost, "lost": lost, "rows": rows,
                "note": "context tokens %s; cost $%.3f; bad %s" % ([r["ctx"] for r in rows], sum(r["cost"] or 0 for r in rows), bad)}
    if sid == "e-01":
        # enforcement in the tool layer (README 9.4): the editor agent's look is refused, its gain goes into a version,
        # tools of the other role are refused, and every refusal is in the trace
        seq = s.seq_by_shoot[0]["uuid"]
        before = s.ed.ok("sequence.get", {"sequence": seq})
        gains0 = {c["id"]: c.get("effects", "") for c in before["clips"] if c["track"].startswith("A")}
        words = "lower the first clip a little [standin:look] [standin:gain] [standin:forbidden]"
        r = s.ed.ok("task.start", {"brief": words, "words": words, "mode": "edit"})
        t = s.wait_task_done(r["id"], 60)
        after = s.ed.ok("sequence.get", {"sequence": seq})
        gains1 = {c["id"]: c.get("effects", "") for c in after["clips"] if c["track"].startswith("A")}
        tools = {x["tool"]: x["state"] for x in (t or {}).get("tools", [])}
        trace = s.ed.ok("trace.tail", {"n": 60, "type": "policy"})
        lines = trace.get("lines") or trace.get("events") or trace.get("text") or trace
        refusals = json.dumps(lines)
        ok = (t is not None and tools.get("grade.set") == "error" and tools.get("audio.set_gain") == "ok" and tools.get("sequence.trim") == "ok"
              and tools.get("task.start") == "error" and tools.get("history.undo_task") == "error" and tools.get("grade.apply_option") == "error"
              and gains0 == gains1 and bool(t.get("proposalId")) and "look-is-the-artists" in refusals and "role" in refusals)
        return {"id": sid, "ok": ok, "note": "task %s proposal %s tools %s; original gains unchanged %s; refusals traced %s" % (
            t and t["state"], t and t.get("proposalId"), tools, gains0 == gains1, refusals.count("policy.refusal"))}
    if sid == "e-02":
        # review: an editor agent's audio.normalize as the task's first edit must open the version, not change the original
        seq = s.seq_by_shoot[0]["uuid"]
        before = s.ed.ok("sequence.get", {"sequence": seq})
        gains0 = {c["id"]: c.get("effects", "") for c in before["clips"] if c["track"].startswith("A")}
        words = "even out the sound [standin:normalize]"
        r = s.ed.ok("task.start", {"brief": words, "words": words, "mode": "edit"})
        t = s.wait_task_done(r["id"], 60)
        after = s.ed.ok("sequence.get", {"sequence": seq})
        gains1 = {c["id"]: c.get("effects", "") for c in after["clips"] if c["track"].startswith("A")}
        calls = [(x["tool"], x["state"]) for x in (t or {}).get("tools", [])]
        norm = [st for name, st in calls if name == "audio.normalize"]
        doc = [st for name, st in calls if name == "audio.normalize_document"]
        trace = json.dumps(s.ed.ok("trace.tail", {"n": 80, "type": "policy"}))
        ok = (t is not None and norm[:1] == ["ok"] and norm[1:2] == ["error"] and doc == ["error"] and gains0 == gains1
              and bool(t.get("proposalId")) and "audio.normalize_document" in trace)
        return {"id": sid, "ok": ok, "note": "task %s proposal %s calls %s; original gains unchanged %s" % (
            t and t["state"], t and t.get("proposalId"), calls, gains0 == gains1)}
    if sid == "f-07":
        # review: two messages in one failed chat turn: the spare is promoted once and both are answered, in order
        s.reset({"given": {}}, {"chatModel": "claude-bogus-model-0", "chatFallbackModel": "none"})
        time.sleep(3)
        t0 = time.time()
        mids = _send_at(s, sd["steps"])
        ms = _all_answered(s, mids, timeout=30)
        took = [(m.get("reply_complete") or 1e9) / 1000.0 for m in ms]
        texts = [m.get("reply_text", "") or "" for m in ms]
        lost = [m.get("text") for m in ms if "reply_complete" not in m]
        ok = not lost and all(x <= 10 for x in took) and all(t.strip() or m.get("task_id") for t, m in zip(texts, ms))
        s.ed.ok("agent.reset", {"restart": True, "chatModel": "", "editorModel": "", "editorProgram": "", "failTools": [],
                                "chatFallbackModel": "claude-haiku-5-5", "editorFallbackModel": "claude-sonnet-5-5"})
        return {"id": sid, "ok": ok, "failure_probe": True, "sentence_within_10s": all(x <= 10 for x in took), "lost": lost,
                "note": "answered after %s s: %s (%.1f s in all)" % (["%.1f" % x for x in took], [x[:80] for x in texts], time.time() - t0)}
    if sid == "s-06":
        # review (low): a half-made version stays marked as stopped in the document
        words = "lower the first clip a little [standin:gain]"
        r = s.ed.ok("task.start", {"brief": words, "words": words, "mode": "edit"})
        t = None
        for _ in range(150):
            t = next((x for x in s.tasks() if x["id"] == r["id"]), None)
            if t and any(x["tool"] == "audio.set_gain" for x in t.get("tools", [])):
                break
            time.sleep(0.2)
        time.sleep(1.5)  # the runtime marks the version within a second
        s.ed.ok("task.cancel", {"id": r["id"]})
        t = s.wait_task_done(r["id"], 15)
        card = next((m for m in _messages(s) if m.get("taskId") == r["id"] and m.get("card") == "task"), {})
        mid = s.send(sd["steps"][0]["send"])
        m = s.wait(mid)
        state = m.get("state", "")
        marked = "[stopped before it was finished]" in state
        stopped = bool((card.get("payload") or {}).get("stoppedProposal"))
        ok = bool(t and t["state"] == "cancelled" and t.get("proposalId") and marked and stopped and "reply_complete" in m)
        return {"id": sid, "ok": ok, "note": "task %s proposal %s; card offers Discard/Keep %s; marked in state %s; reply: %s" % (
            t and t["state"], t and t.get("proposalId"), stopped, marked, (m.get("reply_text") or "")[:120])}
    if sid == "h-01":
        # review: nothing under ~/.claude is deleted; every agent process shares one working directory instead
        import subprocess
        words = "look through the sequence"
        r = s.ed.ok("task.start", {"brief": words, "words": words, "mode": "check"})
        s.wait_task_progress(r["id"], 1)
        dbg = s.ed.ok("agent.debug", {})
        pids = [int(dbg.get(k) or 0) for k in ("chatPid", "sparePid", "editorPid")]
        cwds = {}
        for pid in [p for p in pids if p > 0]:
            out = subprocess.run(["lsof", "-a", "-d", "cwd", "-p", str(pid), "-Fn"], capture_output=True, text=True).stdout
            cwds[pid] = next((ln[1:] for ln in out.splitlines() if ln.startswith("n")), "")
        s.ed.ok("task.cancel", {"id": r["id"]})
        s.wait_task_done(r["id"], 15)
        ok = len(cwds) >= 2 and all(c.endswith("/kdenlive-agent-cwd") for c in cwds.values())
        return {"id": sid, "ok": ok, "note": "process working directories %s" % cwds}
    if sid == "i-01":
        # review r1: "undo" 160 ms after a request still with the chat agent must not run ahead of it
        idx0 = s.ed.ok("project.undo_stack", {})["index"]
        mids = _send_at(s, sd["steps"])
        m2 = s.metrics(mids[1])
        early = s.ed.ok("project.undo_stack", {})["index"]
        ms = _all_answered(s, mids, timeout=60)
        lost = [m.get("text") for m in ms if "reply_complete" not in m]
        local = ms[1].get("route") == "local"
        ok = not local and early >= idx0 and not lost
        return {"id": sid, "ok": ok, "lost": lost, "note": "undo route %s (%s); undo index before %d, right after the two sends %d; replies %s" % (
            ms[1].get("route"), ms[1].get("local_why_not", "")[:60], idx0, early, [(m.get("reply_text") or "")[:60] for m in ms])}
    if sid == "i-02":
        # review r1: play, then a bare "stop" while a task runs: playback stops, the task keeps running
        tid = _start_running(s, "look through the sequence")
        m1 = s.send("play")
        s.wait(m1)
        m2 = s.send("stop")
        m = s.wait(m2)
        time.sleep(0.5)
        t = next((x for x in s.tasks() if x["id"] == tid), {})
        ok = m.get("local_intent") == "direct.pause" and t.get("state") in ("running", "done")
        s.ed.ok("task.cancel", {"id": tid})
        s.wait_task_done(tid, 15)
        return {"id": sid, "ok": ok, "note": "stop -> %s (%s); task %s" % (m.get("local_intent") or m.get("route"), (m.get("reply_text") or "")[:60], t.get("state"))}
    if sid == "i-03":
        # review r1: /undo during a task is refused in a sentence, and the instant.run path the same
        tid = _start_running(s, "look through the sequence")
        idx0 = s.ed.ok("project.undo_stack", {})["index"]
        r1 = s.ed.ok("instant.run", {"text": "/undo", "origin": "slash"}, ctx={"actor": "user", "origin": "agenttests"})
        r2 = s.ed.ok("instant.run", {"command": "redo", "origin": "menu"}, ctx={"actor": "user", "origin": "agenttests"})
        mid = s.send("/undo")
        m = s.wait(mid)
        time.sleep(0.5)
        idx1 = s.ed.ok("project.undo_stack", {})["index"]
        reply = m.get("reply_text") or ""
        s.ed.ok("task.cancel", {"id": tid})
        s.wait_task_done(tid, 15)
        return {"id": sid, "ok": idx1 == idx0 and any(w in reply.lower() for w in ("task", "still working", "working on")), "note": "undo index %d -> %d; reply %s; instant.run %s / %s" % (
            idx0, idx1, reply[:80], json.dumps(r1)[:120], json.dumps(r2)[:120])}
    if sid == "i-04":
        mids = [s.send(st["send"]) for st in sd["steps"]]
        ms = _all_answered(s, mids, timeout=40)
        routes = [m.get("route") for m in ms]
        ok = all(r != "local" for r in routes) and all("reply_complete" in m for m in ms)
        return {"id": sid, "ok": ok, "note": "routes %s; replies %s" % (routes, [(m.get("reply_text") or "")[:60] for m in ms])}
    if sid == "i-05":
        # an unavailable chat model with the default fallback: the reset restarts the chat process, and words say what happened
        pid0 = int(s.ed.ok("agent.debug", {}).get("chatPid") or 0)
        s.reset({"given": {}}, {"chatModel": "claude-bogus-model-0"})
        time.sleep(3)
        pid1 = int(s.ed.ok("agent.debug", {}).get("chatPid") or 0)
        t0 = time.time()
        mid = s.send(sd["steps"][0]["send"])
        m = s.wait(mid, timeout=40)
        took = (m.get("reply_complete") or 1e9) / 1000.0
        texts = " ".join((x.get("text") or "") for x in _agent_lines_since(s, int(t0 * 1000) - 1000)) + " " + (m.get("reply_text") or "")
        said = bool(re.search(r"answered by|not available|model|could not", texts, re.I))
        s.ed.ok("agent.reset", {"restart": True, "chatModel": "", "editorModel": "", "editorProgram": "", "failTools": [],
                                "chatFallbackModel": "claude-haiku-5-5", "editorFallbackModel": "claude-sonnet-5-5"})
        ok = pid1 and pid1 != pid0 and said and took <= 15
        return {"id": sid, "ok": bool(ok), "failure_probe": True, "sentence_within_10s": said and took <= 10,
                "note": "chat pid %d -> %d; answered after %.1f s: %s" % (pid0, pid1, took, texts.strip()[:200])}
    return {"id": sid, "ok": False, "note": "not implemented"}
