#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[integration] Long work on the board, the artist's word, one store for preferences (src/agent/README.md section 22),
against a fresh developer instance; fake work (fakework.py) and synthetic looks only, no footage, no model:

  KDL_BUILD=... KDL_INSTANCE=integration agentic/run-dev.sh start
  python3 agentic/dev/tooltests/integration.py --socket /tmp/kdl-<build>-integration.sock --out DIR

1. the artist's done wins: a task marked done stays done whatever is posted after it (status, a runtime update)
2. "stop" typed in the conversation stops the running long task, keeps the finished part and says which
3. "stop" typed in a long task's thread stops that task; marking a long task done stops what is still to come
4. a pipeline's own job (external): says what / how long / where before it starts, answers "how long", "is it done",
   "where will it be" from its state, ends when its parts are reported
5. "no film grain" noted as free text (key other) is kept as grain = none, the tools and the look loader honour it, and
   artistprefs.py (looks.prefer's store) reads the same preference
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
AUTOEDIT = os.path.join(ROOT, "agentic", "autoedit")
PY = os.environ.get("KDL_GRADE_PYTHON") or os.environ.get("KDL_PYTHON") or sys.executable
FAKE = os.path.join(HERE, "fakework.py")
AGENT = {"actor": "agent", "origin": "integration"}
USER = {"actor": "user", "origin": "qml:TaskThread"}


def parts(out, names, units, speed):
    return [{"name": n, "units": units,
             "argv": [PY, FAKE, "--units", str(units), "--speed", str(speed), "--out", os.path.join(out, "made-%s.txt" % n.replace(" ", "_"))]}
            for n in names]


def wait(cond, timeout, step=0.3):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = cond()
        if v:
            return v
        time.sleep(step)
    return None


def job(ed, jid):
    return ed.ok("longtask.status", {"id": jid})["jobs"][0]


def state_of(ed, jid, name):
    return next((p["state"] for p in job(ed, jid)["parts"] if p["name"] == name), None)


def task(ed, tid):
    return ed.ok("task.thread", {"id": tid})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    ed = Editor(a.socket)

    print("1. the artist's done wins")
    ed.ok("task.post", {"id": "it-a", "title": "Grading the picnic", "status": "working", "detail": "Started"})
    ed.ok("task.done", {"id": "it-a"}, ctx=USER)
    ed.ok("task.post", {"id": "it-a", "status": "working", "detail": "Still working", "message": "one more step"})
    t = task(ed, "it-a")
    check(t.get("status") == "done" and t.get("artistDone") is True, "a task the artist marked done stays done after the next update (%s)" % t.get("status"))
    check("one more step" in json.dumps(t.get("thread", [])), "the later update still reaches the thread")

    print("2. \"stop\" in the conversation")
    j = ed.ok("longtask.start", {"kind": "export", "title": "Export of the swim", "what": "export 3 shots of the swim", "unit": "shot",
                                 "where": "Movies › Swim", "parts": parts(out, ["first", "second", "third"], 2, 1.0)})
    jid = j["id"]
    check(wait(lambda: state_of(ed, jid, "first") == "done", 20) is not None, "the first part finishes")
    r = ed.ok("longtask.answer", {"text": "stop"})
    jj = job(ed, jid)
    check(r.get("intent") == "long.stop" and "Kept" in r.get("reply", "") and "first" in r.get("reply", ""),
          "a plain stop stops it and says what was kept (%s)" % r.get("reply"))
    check(jj.get("ended") is True and [p["state"] for p in jj["parts"]][0] == "done"
          and all(p["state"] == "cancelled" for p in jj["parts"][1:]), "finished parts are kept, the rest is not made")
    check(os.path.exists(os.path.join(out, "made-first.txt")), "the finished part's result is still there")
    r = ed.ok("longtask.answer", {"text": "stop"})
    check(r.get("intent") != "long.stop", "with nothing under way, stop is not about long tasks")

    print("3. \"stop\" in a task's thread; done by the artist")
    j2 = ed.ok("longtask.start", {"kind": "export", "title": "Export of the jetty", "unit": "shot", "parts": parts(out, ["one", "two"], 3, 1.0)})
    time.sleep(1.0)
    ed.ok("task.reply", {"id": j2["id"], "text": "stop"}, ctx=USER)
    j2s = wait(lambda: job(ed, j2["id"]).get("ended") and job(ed, j2["id"]), 10)
    th = json.dumps(task(ed, j2["id"]).get("thread", []))
    check(bool(j2s) and "Stopped" in th, "stop typed in the task's thread stops that task and says so there")
    j3 = ed.ok("longtask.start", {"kind": "export", "title": "Export of the dinner", "unit": "shot", "parts": parts(out, ["a1", "a2", "a3"], 2, 1.0)})
    wait(lambda: state_of(ed, j3["id"], "a1") == "done", 20)
    ed.ok("task.done", {"id": j3["id"]}, ctx=USER)
    j3s = job(ed, j3["id"])
    check(j3s.get("ended") is True and j3s["parts"][0]["state"] == "done", "a long task the artist marks done stops; its finished part is kept")
    time.sleep(1.5)
    check(task(ed, j3["id"]).get("status") == "done", "and stays done on the board")

    print("4. a pipeline's own job")
    j4 = ed.ok("longtask.start", {"kind": "exportshots", "external": True, "title": "Export of 2 shots of “Garden”", "what": "export 2 shots of “Garden”",
                                  "unit": "shot", "where": "Movies › Garden › For keeping", "seconds": 90, "review": "Ready to watch",
                                  "parts": [{"name": "C0001"}, {"name": "C0002"}]})
    said = j4.get("said", "")
    check("2 shots" in said and "Movies › Garden" in said and "about" in said, "before it starts: how many, how long, where (%s)" % said)
    ed.ok("longtask.part", {"id": j4["id"], "part": "C0001", "state": "running", "progress": 0.5})
    for q, want in (("how long", "left"), ("is it done", "Not yet"), ("where will it be", "Garden")):
        r = ed.ok("longtask.answer", {"text": q})
        check(want.lower() in r.get("reply", "").lower(), "\"%s\" is answered from the task (%s)" % (q, r.get("reply")))
    ed.ok("longtask.part", {"id": j4["id"], "part": "C0001", "state": "done", "check": "checked"})
    ed.ok("longtask.part", {"id": j4["id"], "part": "C0002", "state": "running"})
    ed.ok("longtask.part", {"id": j4["id"], "part": "C0002", "state": "done"})
    j4s = job(ed, j4["id"])
    check(j4s.get("ended") is True and task(ed, j4["id"]).get("status") == "ready", "it ends when its parts are reported; Ready for review")

    print("5. one store for the artist's preferences")
    e = ed.ok("memory.note", {"kind": "preference", "key": "other", "text": "no added film grain", "words": "please no film grain on anything",
                              "value": "no film grain"}, ctx=AGENT)["entry"]
    check(e.get("key") == "grain" and e.get("value") == "none", "free text about grain is kept as grain = none (%s=%s)" % (e.get("key"), e.get("value")))
    look = json.load(open(os.path.join(AUTOEDIT, "looks", "filmic-soft.json")))
    h = ed.ok("memory.honour", {"look": look})
    check("grain" in h["changed"], "the tools honour it")
    store = ed.ok("memory.digest", {})["artistStore"]
    env = dict(os.environ, KDL_ARTIST_MEMORY=store)
    env.pop("KDL_ARTIST_PREFS", None)
    code = ("import json,looks; l=json.load(open('looks/filmic-soft.json')); g=looks.filtergraph(l,1920,1080); print('noise' in g or 'grainmerge' in g)")
    g = subprocess.run([PY, "-c", code], cwd=AUTOEDIT, env=env, capture_output=True, text=True).stdout.strip()
    check(g == "False", "the look loader renders it without grain (%s)" % g)
    ap_ = subprocess.run([PY, "-c", "import artistprefs, json; print(json.dumps(artistprefs.load().get('no_added_grain')))"], cwd=AUTOEDIT, env=env,
                         capture_output=True, text=True).stdout.strip()
    check('"on": true' in ap_, "artistprefs (looks.prefer's side) reads the same preference (%s)" % ap_)
    subprocess.run([PY, os.path.join(AUTOEDIT, "artistprefs.py"), "set", "no_added_grain", "off", "bring the grain back"], env=env, capture_output=True)
    h = ed.ok("memory.honour", {"look": look})
    check("grain" not in h["changed"], "a preference written by artistprefs (looks.prefer) is the editor's too")
    entries = json.load(open(store)).get("entries", [])
    check(len([x for x in entries if x.get("key") == "grain" and "replacedBy" not in x]) == 1, "one grain preference in force, in one store")

    print("\n%d failure(s)" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    return len(FAILS)


if __name__ == "__main__":
    sys.exit(main())
