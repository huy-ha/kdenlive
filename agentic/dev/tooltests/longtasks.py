#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[longtasks] Long tasks that answer for themselves, and notifications across films, against a running instance.

  SINK=$SCRATCH/notify.jsonl
  KDL_BUILD=... KDL_INSTANCE=longtasks KDL_NOTIFY_SINK=$SINK KDL_NOTIFY_SHORT=1 \\
      [KDL_CHAT_MODEL=claude-sonnet-5-5 KDL_EDITOR_MODEL=claude-opus-5-5] agentic/run-dev.sh start
  KDL_BUILD=... KDL_INSTANCE=longtasks KDL_NOTIFY_SINK=$SINK KDL_NOTIFY_SHORT=1 \\
      python3 agentic/dev/tooltests/longtasks.py --socket /tmp/kdl-flow-longtasks.sock --out DIR --sink $SINK [--restart] [--ask] [--shots]

Scripted long tasks run a fake exporter with a known speed (fakework.py). The native notification request is checked
through the test hook KDL_NOTIFY_SINK (each request a JSON line; the notification centre is not asked from a test
instance), "in front" / "not in front" through notify.debug, the click through notify.click (the same path as the click).
KDL_NOTIFY_SHORT=1 lets a short scripted task count as a long run. Checks:
 1. before it starts: what, how many, how long (from the stored speed), where; a board task with a child per part;
 2. while it runs: the instant answers ("how long will it take", "how's it going", "is it done", "where will christina's
    export be") from its state, also typed into the chat (route local, no model);
 3. re-scoping: "do the piano clips first" (the next part is a piano one), "pause everything" (no work while paused),
    "continue", "skip christina 2" (left out, finished kept), "just the piano clips", "stop after this one";
 4. the end line: result, where, checks, time taken against time said; board status;
 5. the estimate corrects itself (stored speed 4x too fast): a plain "slower than I said" line with a reason, time left
    within 35 % of the truth after 10 s of work;
 6. --restart: the app restarts in the middle: finished parts kept, the rest made, the thread says so;
 7. notifications: in front on that film -> in the app only; not in front -> one native request (title the film, one
    sentence, no paths); two films landing together -> one grouped request; "only tell me when something needs me" and
    "don't notify me tonight" hold routine news but a failure still notifies; "what did I miss"; the Everything line;
    the click opens that task's thread and clears the count;
 9. a name that is also in the task's title names that person's parts; with two tasks under way both are described;
    "undo" / "put X back" / "do X after all" put a left-out part back (also just after the end); a failure leads a
    grouped notification; news waits while the artist types in that thread (notify.debug busyS); Done after a short
    run is not news (notify.debug longS; 60 s by default);
 8. --ask: the real chat agent answers a question the instant layer leaves to it, from longtask.status.
Exit code 0 when every check passed.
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
PY = os.environ.get("KDL_GRADE_PYTHON") or sys.executable
FAKE = os.path.join(HERE, "fakework.py")
COMPUTER = ["/", ".mov", ".mp4", "json", "process", "file", "error", "pid", "units"]


def parts(out, names, units, speed, control=None, fail=False):
    ps = []
    for i, n in enumerate(names):
        argv = [PY, FAKE, "--units", str(units), "--speed", str(speed), "--out", os.path.join(out, "made-%s-%d.txt" % (n.replace(" ", "_"), i))]
        if control:
            argv += ["--control", control]
        if fail:
            argv += ["--fail"]
        ps.append({"name": n, "units": units, "argv": argv})
    return ps


def job(ed, jid):
    return ed.ok("longtask.status", {"id": jid})["jobs"][0]


def wait(cond, timeout, step=0.3):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = cond()
        if v:
            return v
        time.sleep(step)
    return None


def ask(ed, text):
    return ed.ok("longtask.answer", {"text": text})


def sink_lines(sink):
    if not sink or not os.path.exists(sink):
        return []
    return [json.loads(l) for l in open(sink) if l.strip()]


def restart():
    run = os.path.join(ROOT, "agentic", "run-dev.sh")
    subprocess.run([run, "stop"], check=False, capture_output=True)
    r = subprocess.run([run, "start"], capture_output=True, text=True)
    print("  " + (r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "(no output)"))
    time.sleep(4)


def last_agent(ed):
    msgs = ed.ok("chat.messages", {})
    for x in (msgs.get("messages") or [])[::-1]:
        if x.get("kind") == "agent":
            return x.get("text", "")
    return ""


def thread_text(ed, jid):
    return " ".join(m.get("text", "") for m in ed.ok("task.thread", {"id": jid}).get("thread", []))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--sink", default=os.environ.get("KDL_NOTIFY_SINK"))
    ap.add_argument("--restart", action="store_true")
    ap.add_argument("--ask", action="store_true")
    ap.add_argument("--shots", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)
    metrics = {}
    if not a.sink:
        sys.exit("set KDL_NOTIFY_SINK (also for the instance) or --sink")
    if os.path.exists(a.sink):
        os.remove(a.sink)
    ed.ok("notify.settings", {"level": "all", "quietHours": 0})
    ed.ok("notify.debug", {"front": 1})

    print("1. before it starts")
    ed.ok("longtask.estimate", {"kind": "export", "set": 1.0})
    est = ed.ok("longtask.estimate", {"kind": "export", "units": 18})
    check(abs(est["seconds"] - 18) < 0.01 and est["source"] == "measured", "the estimate comes from the stored speed (18 s for 18 s of footage)")
    names = ["Kiro 1", "Kiro 2", "Christina 1", "Christina 2", "Piano 1", "Piano 2"]
    plan = ed.ok("longtask.plan", {"kind": "export", "title": "Kiro's clips", "what": "export Kiro's clips", "unit": "clip",
                                   "where": "Movies › Kiro exports", "sizeBytes": 2.1e9, "parts": [{"name": n, "units": 3} for n in names]})
    t0 = time.time()
    A = ed.ok("longtask.start", {"kind": "export", "title": "Kiro's clips", "what": "export Kiro's clips", "unit": "clip",
                                 "where": "Movies › Kiro exports", "sizeBytes": 2.1e9, "parts": parts(a.out, names, 3, 1.0)})
    metrics["start_ms"] = round((time.time() - t0) * 1000, 1)
    said = A["said"]
    print("  said: " + said)
    check(said == plan["said"], "longtask.plan says the same line without starting")
    check("6 clips" in said and "about 2.1 GB" in said and "about 20 seconds" in said and "Movies › Kiro exports" in said,
          "it says what, how many, how big, how long and where")
    check(said in last_agent(ed), "the line is in the conversation")
    jid = A["id"]
    t = ed.ok("task.thread", {"id": jid})
    check(len(t.get("childTasks", [])) == 6 and t["status"] == "working", "a board task with a child per clip, working")

    print("2. while it runs: instant answers")
    wait(lambda: job(ed, jid)["activeS"] >= 2, 10)
    for q, want in [("how long will it take?", "left"), ("how's it going?", "working on"), ("is it done?", "Not yet"),
                    ("where will christina's export be?", "will be in Movies › Kiro exports"), ("how's the export coming along?", "of 6")]:
        t1 = time.perf_counter()
        r = ask(ed, q)
        metrics.setdefault("answer_ms", []).append(round((time.perf_counter() - t1) * 1000, 1))
        print("  \"%s\" -> %s" % (q, r["reply"]))
        check(want in r["reply"], "\"%s\" is answered from the state (%s)" % (q, r["intent"]))
        check(not any(w in r["reply"].lower() for w in COMPUTER if w != "/") and "/" not in r["reply"].replace("›", ""), "no computer words in \"%s\"" % r["reply"])
    check(ask(ed, "make the sky warmer")["reply"] == "", "a message about something else is left to the agents")
    mid = ed.ok("chat.send", {"text": "how long will it take?"}, ctx={"actor": "user", "origin": "longtasks"})["id"]
    m = wait(lambda: (lambda x: x if x.get("reply_complete") is not None else None)(ed.ok("agent.metrics", {"message": mid})), 10)
    check(bool(m) and m.get("route") == "local", "typed into the chat: answered locally without a model (route %s)" % (m or {}).get("route"))
    check("left" in last_agent(ed), "the reply is in the conversation: " + last_agent(ed))

    print("3. re-scoping")
    r = ask(ed, "do the piano clips first")
    print("  -> " + r["reply"])
    check(r["intent"] == "long.first" and "Piano 1" in r["reply"], "\"do the piano clips first\" says what it did")
    order = [p["name"] for p in job(ed, jid)["parts"] if p["state"] == "queued"]
    check(order[:2] == ["Piano 1", "Piano 2"], "the piano clips are next in the queue (%s)" % order)
    running = wait(lambda: next((p["name"] for p in job(ed, jid)["parts"] if p["state"] == "running" and p["name"].startswith("Piano")), None), 15)
    check(bool(running), "the next part in work is a piano clip (%s)" % running)
    r = ask(ed, "pause everything")
    print("  -> " + r["reply"])
    j1 = job(ed, jid)
    time.sleep(3)
    j2 = job(ed, jid)
    check(j2["paused"] and j2["activeS"] == j1["activeS"] and [p["progress"] for p in j2["parts"]] == [p["progress"] for p in j1["parts"]],
          "paused: no work and no time counted for 3 s")
    r2 = ask(ed, "how's it going")
    check("Paused" in r2["reply"], "while paused the answer says so: " + r2["reply"])
    if a.shots:
        ed.ok("task.open", {"id": jid}, ctx={"actor": "user"})
        time.sleep(1)
        ed.ok("ui.screenshot", {"target": "main", "path": os.path.join(a.out, "longtask-paused.png")})
    r = ask(ed, "continue")
    print("  -> " + r["reply"])
    check(r["intent"] == "long.resume" and not job(ed, jid)["paused"], "\"continue\" carries on")
    wait(lambda: job(ed, jid)["activeS"] > j2["activeS"] + 1, 5)
    r = ask(ed, "skip christina 2")
    print("  -> " + r["reply"])
    st = {p["name"]: p["state"] for p in job(ed, jid)["parts"]}
    check(st["Christina 2"] == "cancelled", "\"skip christina 2\" leaves that one out")
    done_before = [n for n, s in st.items() if s == "done"]
    if a.shots:
        ed.ok("ui.screenshot", {"target": "main", "path": os.path.join(a.out, "longtask-running.png")})

    print("4. the end")
    j = wait(lambda: (lambda x: x if x["ended"] else None)(job(ed, jid)), 60)
    check(bool(j), "the task ended")
    if j:
        st = {p["name"]: p["state"] for p in j["parts"]}
        check(all(st[n] == "done" for n in done_before), "parts finished before re-scoping are kept")
        line = j["line"]
        print("  end: " + line)
        check("5 clips" in line and "Movies › Kiro exports" in line and "Checked: plays through, sound kept" in line and "It took" in line and "I said" in line
              and "1 clip left out" in line, "the end line: result, where, checks, time taken against time said, what was left out")
        check(line in last_agent(ed) or line in thread_text(ed, jid), "the end line is said")
        b = ed.ok("task.thread", {"id": jid})
        check(b["status"] == "done", "the board task is done")
        r = ask(ed, "is it done")
        check("finished" in r["reply"], "\"is it done\" after the end: " + r["reply"])
        time.sleep(2)
        n = [x for x in ed.ok("notify.list", {})["notices"] if x["task"] == jid]
        check(len(n) == 1 and n[0]["channel"] == "inapp", "in front on that film: told in the app only (%s)" % [x["channel"] for x in n])
        check(not any(x.get("task") == jid for x in sink_lines(a.sink)), "no native request while in front on that film")

    print("5. the estimate corrects itself")
    ed.ok("notify.debug", {"front": 0})
    ed.ok("longtask.estimate", {"kind": "export", "set": 4.0})
    B = ed.ok("longtask.start", {"kind": "export", "title": "The piano clips", "unit": "clip", "where": "Movies › Piano", "film": "filmB",
                                 "filmTitle": "Piano film", "parts": parts(a.out, ["Piano A", "Piano B", "Piano C", "Piano D"], 4, 1.0)})
    bid = B["id"]
    print("  said: " + B["said"])
    check("about 4 seconds" in B["said"], "said from the (wrong) stored speed: about 4 seconds")
    wait(lambda: job(ed, bid)["activeS"] >= 10, 20)
    jb = job(ed, bid)
    truth = 16 - jb["activeS"]
    err = abs(jb["leftS"] - truth) / max(1, truth)
    metrics["eta_error_after_10s"] = round(err, 3)
    print("  after %.0f s: %.1f s left said, %.1f s true" % (jb["activeS"], jb["leftS"], truth))
    check(err < 0.35, "time left within 35 %% of the truth after 10 s (%.0f %%)" % (err * 100))
    tt = thread_text(ed, bid)
    check(jb["slowSaid"] and "slower than I said" in tt and ("busy" in tt or "longer than most" in tt), "a plain line: slower than said, and why")
    if a.restart:
        print("6. restart in the middle")
        wait(lambda: sum(p["state"] == "done" for p in job(ed, bid)["parts"]) >= 2, 20)
        restart()
        ed = Editor(a.socket)
        ed.ok("notify.debug", {"front": 0})
        jb = job(ed, bid)
        kept = sum(p["state"] == "done" for p in jb["parts"])
        check(kept >= 2, "after the restart %d finished parts are kept" % kept)
        r = ask(ed, "how is the piano export going")
        print("  new session: " + r["reply"])
        check("of 4" in r["reply"] or "finished" in r["reply"], "a new session answers from the kept state")
        time.sleep(2)
        check("The app closed while this was under way" in thread_text(ed, bid), "the thread says the app closed and what was kept")
    jb = wait(lambda: (lambda x: x if x["ended"] else None)(job(ed, bid)), 60)
    check(bool(jb) and all(p["state"] == "done" for p in jb["parts"]), "every part made")
    time.sleep(2.5)
    lines = [x for x in sink_lines(a.sink) if x.get("task") == bid]
    check(len(lines) == 1, "not in front: one native request (%d)" % len(lines))
    if lines:
        print("  notification: %s | %s" % (lines[0]["title"], lines[0]["body"]))
        check(lines[0]["title"] == "Piano film" and "finished" in lines[0]["body"] and "/" not in lines[0]["body"], "title the film, one plain sentence")

    print("7. notifications")
    before = len(sink_lines(a.sink))
    C = ed.ok("longtask.start", {"title": "Kiro's looks", "kind": "looks", "unit": "look", "review": "are ready to compare", "film": "filmC",
                                 "filmTitle": "Kiro", "parts": parts(a.out, ["Honey"], 1, 1.0), "quiet": True})
    D = ed.ok("longtask.start", {"title": "The baby clips", "unit": "clip", "film": "filmD", "filmTitle": "Baby film",
                                 "parts": parts(a.out, ["Baby 1"], 1, 1.0), "quiet": True})
    wait(lambda: job(ed, C["id"])["ended"] and job(ed, D["id"])["ended"], 20)
    time.sleep(2.5)
    new = sink_lines(a.sink)[before:]
    print("  grouped: %s" % [(x["title"], x["body"], x["grouped"]) for x in new])
    check(len(new) == 1 and new[0]["grouped"] == 2 and new[0]["title"] == "2 films have news", "two films landing together: one grouped notification")
    check(ed.ok("task.thread", {"id": C["id"]})["status"] == "ready", "a task for review ends Ready for review")
    r = ed.ok("notify.answer", {"text": "only tell me when something needs me"})
    check(r["intent"] == "notify.needs", "\"only tell me when something needs me\": " + r["reply"])
    before = len(sink_lines(a.sink))
    E = ed.ok("longtask.start", {"title": "Routine", "unit": "clip", "film": "filmB", "parts": parts(a.out, ["E 1"], 1, 1.0), "quiet": True})
    F = ed.ok("longtask.start", {"title": "The failing clips", "unit": "clip", "film": "filmB", "filmTitle": "Piano film",
                                 "parts": parts(a.out, ["F 1"], 2, 1.0, fail=True), "quiet": True})
    wait(lambda: job(ed, E["id"])["ended"] and job(ed, F["id"])["ended"], 20)
    time.sleep(2.5)
    new = sink_lines(a.sink)[before:]
    held = [x for x in ed.ok("notify.list", {})["notices"] if x["task"] == E["id"]]
    check(held and held[0]["channel"] == "held", "routine news is held when only needs are wanted")
    check(len(new) == 1 and new[0]["task"] == F["id"] and "stopped" in new[0]["body"], "a failure still notifies: %s" % [x["body"] for x in new])
    check(ed.ok("task.thread", {"id": F["id"]})["status"] == "needs-you", "a failed task needs the artist")
    r = ed.ok("notify.answer", {"text": "don't notify me tonight"})
    check(r["intent"] == "notify.tonight", "\"don't notify me tonight\": " + r["reply"])
    ed.ok("notify.answer", {"text": "notify me again"})
    check(ed.ok("notify.list", {})["settings"].get("level") == "all", "\"notify me again\" turns them back on")
    r = ed.ok("notify.answer", {"text": "what did I miss?"})
    print("  missed: " + r["reply"])
    check(r["intent"] == "notify.missed" and ("Piano film" in r["reply"] or "Kiro" in r["reply"]), "\"what did I miss\" lists what happened")
    nl = ed.ok("notify.list", {})
    films = ed.ok("films.list", {})["films"]
    check(films[0]["state"] == nl["everything"] and nl["everything"], "Everything shows the latest line: " + films[0]["state"])
    badge = nl["badge"]
    ed.ok("notify.click", {"film": "filmB", "task": F["id"]})
    time.sleep(1)
    nl2 = ed.ok("notify.list", {})
    check(ed.ok("task.board", {"film": "*"})["open"] == F["id"], "the click opens that task's thread")
    check(nl2["badge"] < badge, "the Dock count goes down (%s -> %s)" % (badge, nl2["badge"]))

    print("9. names in the title, several tasks, putting back, what leads a group, quiet while typing, the long-run rule")
    K = ed.ok("longtask.start", {"title": "Kiro and Mara's clips", "unit": "clip", "where": "Movies › Mara", "quiet": True,
                                 "parts": parts(a.out, ["Kiro 1", "Kiro 2", "Mara 1", "Mara 2"], 3, 1.0)})
    kid = K["id"]
    wait(lambda: job(ed, kid)["activeS"] >= 1, 10)
    r = ask(ed, "is mara's done?")
    print("  -> " + r["reply"])
    check(r["intent"] == "long.parts" and "Mara clips" in r["reply"] and "0 of 2" in r["reply"],
          "a name that is also in the title answers about that person's clips")
    r = ask(ed, "is kiro 2 done?")
    check("Kiro 2" in r["reply"] and r["intent"] == "long.part", "a name with a number answers about that one: " + r["reply"])
    L = ed.ok("longtask.start", {"title": "Piano looks", "kind": "looks", "unit": "look", "quiet": True,
                                 "parts": parts(a.out, ["Warm", "Cool"], 2, 1.0)})
    r = ask(ed, "how's it going?")
    print("  -> " + r["reply"])
    check("Kiro and Mara's clips" in r["reply"] and "Piano looks" in r["reply"], "two tasks under way: both are described")
    r = ask(ed, "is it done")
    check(r["reply"].startswith("Not yet") and "Piano looks" in r["reply"] and "Kiro and" in r["reply"], "\"is it done\" with two: " + r["reply"])
    r = ask(ed, "how are the piano looks coming along")
    check("Piano looks" not in r["reply"] or "Kiro" not in r["reply"], "a task named by its title is the one answered: " + r["reply"])
    r = ask(ed, "skip mara 2")
    check(job(ed, kid)["parts"][3]["state"] == "cancelled", "skip mara 2")
    r = ask(ed, "undo")
    print("  undo -> " + r["reply"])
    check(r["intent"] == "long.restore" and job(ed, kid)["parts"][3]["state"] == "queued", "\"undo\" right after a skip puts it back")
    ask(ed, "skip kiro 2")
    r = ask(ed, "put kiro 2 back")
    print("  -> " + r["reply"])
    check(r["intent"] == "long.restore" and "Kiro 2" in r["reply"] and job(ed, kid)["parts"][1]["state"] in ("queued", "running", "done"),
          "\"put kiro 2 back\" puts it back and says so")
    check(ask(ed, "put the sky back")["reply"] == "", "\"put X back\" about something else is left to the agents")
    jk = wait(lambda: (lambda x: x if x["ended"] else None)(job(ed, kid)), 60)
    check(bool(jk) and all(p["state"] == "done" for p in jk["parts"]), "every part put back was made")
    wait(lambda: job(ed, L["id"])["ended"], 20)
    # a part left out at the very end, put back after the task ended: the task opens again
    M = ed.ok("longtask.start", {"title": "Two takes", "unit": "clip", "quiet": True, "parts": parts(a.out, ["Take 1", "Take 2"], 3, 1.0)})
    wait(lambda: any(p["state"] == "running" for p in job(ed, M["id"])["parts"]), 10)
    ask(ed, "skip take 2")
    wait(lambda: job(ed, M["id"])["ended"], 20)
    r = ask(ed, "do take 2 after all")
    print("  -> " + r["reply"])
    check(r["intent"] == "long.restore" and not job(ed, M["id"])["ended"], "a part put back after the end opens the task again")
    jm = wait(lambda: (lambda x: x if x["ended"] else None)(job(ed, M["id"])), 30)
    check(bool(jm) and all(p["state"] == "done" for p in jm["parts"]), "and it is made")

    # a failure leads a grouped notification, and the click goes to it
    ed.ok("notify.debug", {"front": 0})
    before = len(sink_lines(a.sink))
    P = ed.ok("longtask.start", {"title": "The piano looks", "kind": "looks", "unit": "look", "review": "are ready to compare", "film": "filmP",
                                 "filmTitle": "Piano", "parts": parts(a.out, ["Honey"], 1, 1.0), "quiet": True})
    Q = ed.ok("longtask.start", {"title": "Broken", "unit": "clip", "film": "filmQ", "filmTitle": "Broken film",
                                 "parts": parts(a.out, ["B 1"], 1, 1.0, fail=True), "quiet": True})
    wait(lambda: job(ed, P["id"])["ended"] and job(ed, Q["id"])["ended"], 20)
    time.sleep(2.5)
    new = sink_lines(a.sink)[before:]
    print("  grouped: %s" % [(x["title"], x["body"]) for x in new])
    check(len(new) == 1 and new[0]["body"].startswith("Broken stopped") and new[0]["task"] == Q["id"],
          "a failure leads the grouped notification and is what the click opens")

    # quiet while the artist is typing in that same thread
    before = len(sink_lines(a.sink))
    R = ed.ok("longtask.start", {"title": "Typing test", "unit": "clip", "quiet": True, "parts": parts(a.out, ["T 1"], 1, 1.0)})
    ed.ok("task.open", {"id": R["id"]}, ctx={"actor": "user"})
    ed.ok("notify.debug", {"busyS": 8, "longS": 0})
    wait(lambda: job(ed, R["id"])["ended"], 15)
    time.sleep(2.5)
    early = [x for x in ed.ok("notify.list", {})["notices"] if x["task"] == R["id"]]
    check(not early and not any(x.get("task") == R["id"] for x in sink_lines(a.sink)[before:]),
          "while the artist is typing in that thread the news waits")
    late = wait(lambda: [x for x in ed.ok("notify.list", {})["notices"] if x["task"] == R["id"]], 12)
    check(bool(late) and len(late) == 1, "when the hands stop it lands once (%s)" % [x.get("channel") for x in (late or [])])
    # the long-run rule: Done is news only after a long run (60 s by default; 10 s here)
    ed.ok("notify.debug", {"longS": 10})
    S = ed.ok("longtask.start", {"title": "Short one", "unit": "clip", "film": "filmS", "filmTitle": "Short", "quiet": True,
                                 "parts": parts(a.out, ["S 1"], 1, 1.0)})
    wait(lambda: job(ed, S["id"])["ended"], 15)
    time.sleep(2.5)
    check(not [x for x in ed.ok("notify.list", {})["notices"] if x["task"] == S["id"]], "a short task ending Done is not news")
    ed.ok("notify.debug", {"longS": -1, "busyS": 0})

    print("3b. just these, stop after this one")
    H = ed.ok("longtask.start", {"title": "Mixed clips", "unit": "clip", "film": "filmB",
                                 "parts": parts(a.out, ["Baby 1", "Baby 2", "Piano 1", "Piano 2", "Piano 3"], 2, 1.0), "quiet": True})
    hid = H["id"]
    wait(lambda: job(ed, hid)["activeS"] >= 1, 10)
    r = ask(ed, "just the piano clips")
    print("  -> " + r["reply"])
    st = {p["name"]: p["state"] for p in job(ed, hid)["parts"]}
    check(st["Baby 2"] == "cancelled" and st["Piano 1"] in ("queued", "running"), "\"just the piano clips\" leaves the others out")
    wait(lambda: any(p["state"] == "running" and p["name"].startswith("Piano") for p in job(ed, hid)["parts"]), 15)
    r = ask(ed, "stop after this one")
    print("  -> " + r["reply"])
    jh = wait(lambda: (lambda x: x if x["ended"] else None)(job(ed, hid)), 20)
    st = {p["name"]: p["state"] for p in jh["parts"]} if jh else {}
    check(jh and sum(s == "done" for s in st.values()) == 1 and st.get("Piano 3") == "cancelled", "\"stop after this one\" finishes the one in work only (%s)" % st)

    if a.ask:
        print("8. the real chat agent")
        ed.ok("longtask.estimate", {"kind": "export", "set": 1.0})
        I = ed.ok("longtask.start", {"title": "Christina's clips", "unit": "clip", "where": "Movies › Christina",
                                     "parts": parts(a.out, ["Christina 1", "Christina 2", "Christina 3"], 20, 1.0)})
        running = wait(lambda: any(p["state"] == "running" for p in job(ed, I["id"])["parts"]), 15)
        check(bool(running), "Christina's clips are under way before the question")
        mid = ed.ok("chat.send", {"text": "roughly when can I watch all of christina's clips?"}, ctx={"actor": "user", "origin": "longtasks"})["id"]
        m = wait(lambda: (lambda x: x if x.get("reply_complete") is not None or x.get("state") == "failed" else None)(ed.ok("agent.metrics", {"message": mid})), 120, 0.5)
        reply = last_agent(ed)
        tools = json.dumps((m or {}).get("tools") or [])
        print("  agent: " + reply)
        check(bool(m) and m.get("route") != "local", "the question went to the chat agent")
        check("longtask" in tools, "it read the task's state (%s)" % tools[:200])
        check(any(w in reply.lower() for w in ("minute", "second")), "it answers with a time")
        ask(ed, "stop after this one")
        ed.ok("longtask.control", {"id": I["id"], "action": "cancel", "match": "christina"})

    with open(os.path.join(a.out, "metrics.json"), "w") as f:
        json.dump(metrics, f, indent=1)
    print("metrics: %s" % json.dumps(metrics))
    print("\n%d failed" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
