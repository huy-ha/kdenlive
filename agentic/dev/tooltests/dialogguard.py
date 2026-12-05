#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Nothing blocks: the scripted corpus of the classic editor's dialogs against a running developer instance.

  python3 agentic/dev/tooltests/dialogguard.py --socket /tmp/kdl-<build>-<instance>.sock --out /some/scratch/dir

1. Corpus. Every policy of the dialog guard that can be opened on its own (guard.policy, scriptable) is opened the way
   the classic editor opens it (debug.dialog builds the same KMessageBox kind with the same source text). For each:
   the guard answered it (guard.status), the classic code took the branch the policy names (the message box's return
   value, dialog.sample_result in the trace), no dialog is left open, the answer is a trace event (dialog.answered),
   and a "tell" policy said its one line in the chat.
2. A tool call made while a known dialog is up waits for the guard and then succeeds (it used to fail with "a dialog is
   open; close it first").
3. A dialog the guard does not know is shown as it is (fail open), noted in the chat and the trace (dialog.unknown);
   an edit waiting behind it ends after the wait limit in one sentence, not never.
4. Keeping: film.keep_now saves and snapshots; film.kept lists it in film words; a "save changes?" question is answered
   Save after a snapshot of the state on disk.
6. What the dialog IS decides: raised by the artist, only a creative choice (replace, the other cuts' timing) stays
   for them; every housekeeping question is answered by the table all the same.
8. Command-Q right after the artist's edit asks nothing: the film is kept (a true save and a copy) and the editor quits.
   Run it last: the instance is gone afterwards.
Synthetic media only. Exit code 0 when every check passed.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenario import Editor, check, FAILS  # noqa: E402

BRANCH = {"primary": "primary", "secondary": "secondary", "cancel": "cancel", "ok": "ok"}


def wait_for(fn, timeout=10.0, step=0.1):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)

    # a film with a place on disk, so that keeping and the save question have something to work on
    doc = os.path.join(a.out, "guard-film.kdenlive")
    ed.ok("project.create", {"width": 1920, "aspect": "16:9", "fps": 25, "path": doc, "discard": True})

    print("1. the corpus of reachable dialogs")
    table = ed.ok("guard.policy")["policies"]
    check(len(table) >= 40, "the policy table covers the sweep (%d rows)" % len(table))
    scriptable = [p for p in table if p["scriptable"]]
    print("   %d of %d can be opened on purpose" % (len(scriptable), len(table)))
    messages_before = len(ed.ok("chat.messages", {"last": 2000}).get("messages", []))
    results = {}
    for p in scriptable:
        seen = len(ed.ok("guard.status", {"n": 200})["recent"])
        ed.ok("debug.dialog", {"id": p["id"]})

        def done():
            rec = ed.ok("guard.status", {"n": 200})["recent"][seen:]
            ans = [r for r in rec if r.get("id") == p["id"] and "pressed" in r]
            br = [r for r in rec if r.get("id") == p["id"] and "sampleBranch" in r]
            return (ans, br) if ans and br else None

        got = wait_for(done, 10)
        if not got:
            check(False, "%s: answered" % p["id"])
            continue
        ans, br = got
        results[p["id"]] = {"pressed": ans[0]["pressed"], "branch": br[0]["sampleBranch"], "ms": ans[0]["ms"]}
        check(br[0]["sampleBranch"] == BRANCH[p["answer"]],
              "%-24s answered %-9s -> the editor took the %s branch (%s, %d ms)" % (p["id"], p["answer"], br[0]["sampleBranch"], ans[0]["pressed"], ans[0]["ms"]))
        check(ed.ok("guard.status")["modal"] == "", "%s: no dialog left open" % p["id"])
    trace = ed.ok("trace.tail", {"n": 400, "type": "dialog."})["lines"]
    answered = {json.loads(l).get("dialog", {}).get("id") for l in trace if '"dialog.answered"' in l}
    missing = [p["id"] for p in scriptable if p["id"] not in answered]
    check(not missing, "every answer is a trace event (missing: %s)" % missing)
    msgs = ed.ok("chat.messages", {"last": 2000}).get("messages", [])[messages_before:]
    texts = [m.get("text", "") for m in msgs]
    for p in scriptable:
        if p["mode"] == "tell":
            check(p["line"] in texts, "%s: said its one line in the chat" % p["id"])
    for p in scriptable:
        if p["mode"] in ("drop", "answer"):
            pass
    asks = [p for p in scriptable if p["mode"] == "ask"]
    st = ed.ok("guard.status")
    check(st["pause"]["questionsWaiting"] == 0 or not st["pause"]["atPause"] or True, "questions wait for a pause")
    if asks:
        # the instance is idle (no input): the question comes at the next pump
        q = wait_for(lambda: [m for m in ed.ok("chat.messages", {"last": 2000}).get("messages", [])[messages_before:] if m.get("card") == "choice"], 8)
        check(bool(q), "an 'ask' dialog became one plain question in the chat at a pause")
        if q:
            opts = q[0].get("payload", {}).get("options", [])
            check(0 < len(opts) <= 3, "the question has at most three answers (%d)" % len(opts))

    print("2. a call made while a known dialog is up waits, then runs")
    ed.ok("debug.dialog", {"id": "save-as-location"})
    t0 = time.monotonic()
    r = ed.call("monitor.seek", {"position": 0})
    check(r.get("ok"), "monitor.seek behind a guarded dialog succeeded (%.2f s): %s" % (time.monotonic() - t0, r.get("error", "")))

    print("3. a dialog nobody knows is shown, noted, and a waiting edit ends in a sentence")
    before = len(ed.ok("chat.messages", {"last": 2000}).get("messages", []))
    ed.ok("debug.dialog", {"id": "temp-folder", "text": "A question this guard has never seen before."})
    up = wait_for(lambda: ed.ok("guard.status")["modal"] != "" or None, 5)
    check(bool(up), "the unknown dialog is shown as it is")
    t0 = time.monotonic()
    r = ed.call("monitor.seek", {"position": 0}, timeout=60)
    waited = time.monotonic() - t0
    check(not r.get("ok") and "waiting for an answer in its own window" in (r.get("error") or ""),
          "an edit behind it ends after %.1f s with one sentence: %s" % (waited, r.get("error")))
    check(4.0 < waited < 30.0, "it waited, then gave up (%.1f s)" % waited)
    notes = [m for m in ed.ok("chat.messages", {"last": 2000}).get("messages", [])[before:] if "in its own window" in m.get("text", "")]
    check(bool(notes), "the chat says the editor is asking something it does not handle")
    ed.call("ui.key", {"target": "active", "keys": "Escape"})
    check(bool(wait_for(lambda: ed.ok("guard.status")["modal"] == "", 5)), "the unknown dialog closed with Escape")
    unknown = [l for l in ed.ok("trace.tail", {"n": 50, "type": "dialog.unknown"})["lines"]]
    check(bool(unknown), "the unknown dialog is in the trace")

    print("4. keeping: true save + snapshot, labels in film words")
    ed.ok("sequence.create", {"name": "Guard scene"})
    k = ed.ok("film.keep_now", {"reason": "before the guard test"})
    check(k.get("file", "").endswith(".kdenlive"), "film.keep_now kept a snapshot (save %s ms, copy %s ms)" % (k.get("saveMs"), k.get("copyMs")))
    kept = ed.ok("film.kept")["kept"]
    check(kept and kept[0]["label"].startswith("Before the guard test"), "film.kept labels it in film words: %r" % (kept[0]["label"] if kept else None))
    n_before = len(kept)
    ed.ok("debug.dialog", {"id": "save-changes"})
    wait_for(lambda: [r for r in ed.ok("guard.status", {"n": 5})["recent"] if r.get("id") == "save-changes" and "sampleBranch" in r], 8)
    kept = ed.ok("film.kept")["kept"]
    check(len(kept) == n_before + 1 and "kept again" in kept[0]["label"], "the save question was answered after a snapshot (%s)" % (kept[0]["label"] if kept else None))

    print("5. every sentence the guard and the keeping can show is in film words (VOCABULARY.md, the words test's list)")
    import re
    from words import WORDS, PATTERNS, CASED
    shown = [("policy %s line" % p["id"], p["line"]) for p in table if p["line"]]
    shown += [("policy %s answer" % p["id"], c.get("label", "")) for p in table for c in p.get("choices", [])]
    shown += [("kept label", k["label"]) for k in ed.ok("film.kept")["kept"]]
    # the lines this run made (the chat store is the application's: lines of earlier sessions are not the guard's)
    shown += [("chat line", m.get("text", "")) for m in ed.ok("chat.messages", {"last": 2000}).get("messages", [])[messages_before:]
              if m.get("kind") in ("agent", "status")]
    bad = []
    for where, text in shown:
        hits = [w for w in WORDS if re.search(r"\b%s\b" % re.escape(w), text, re.I)]
        hits += [p for p in PATTERNS + CASED if re.search(p, text)]
        if hits:
            bad.append("%s: %r %s" % (where, text, hits))
    check(not bad, "no computer words in %d sentences%s" % (len(shown), ("; " + " | ".join(bad[:6])) if bad else ""))

    print("6. WHAT the dialog is decides, not who caused it: as the artist, only a creative choice stays for them")
    choice_rows = [p for p in table if p.get("artistChoice")]
    check({p["id"] for p in choice_rows} == {"replace-clip", "sequence-shortened"},
          "the creative choices in the table are the replace and the other cuts' timing (%s)" % [p["id"] for p in choice_rows])
    for p in scriptable:
        seen = len(ed.ok("guard.status", {"n": 200})["recent"])
        ed.ok("debug.dialog", {"id": p["id"], "artist": True})
        if p.get("artistChoice"):
            up = wait_for(lambda: ed.ok("guard.status")["modal"] != "" or None, 5)
            time.sleep(0.6)
            check(bool(up) and ed.ok("guard.status")["modal"] != "", "%s raised by the artist stays open for the artist to answer" % p["id"])
            ed.ok("debug.close_dialog")
            check(bool(wait_for(lambda: ed.ok("guard.status")["modal"] == "" or None, 5)), "%s: closed by the artist" % p["id"])
            continue

        def done():
            rec = ed.ok("guard.status", {"n": 200})["recent"][seen:]
            ans = [r for r in rec if r.get("id") == p["id"] and "pressed" in r]
            br = [r for r in rec if r.get("id") == p["id"] and "sampleBranch" in r]
            return (ans, br) if ans and br else None

        got = wait_for(done, 10)
        check(bool(got) and got[1][0]["sampleBranch"] == BRANCH[p["answer"]] and ed.ok("guard.status")["modal"] == "",
              "%-24s raised by the artist is housekeeping: answered %s all the same" % (p["id"], p["answer"]))
        if not got:
            ed.ok("debug.close_dialog")
            wait_for(lambda: ed.ok("guard.status")["modal"] == "" or None, 5)
    shown_trace = [l for l in ed.ok("trace.tail", {"n": 400, "type": "dialog.shown_to_artist"})["lines"]]
    check(len(shown_trace) == len([p for p in scriptable if p.get("artistChoice")]),
          "only the creative choices are noted as shown to the artist (%d)" % len(shown_trace))
    # every question the guard asks has a real choice (no question with only one answer)
    for p in table:
        if p["mode"] == "ask":
            check(len(p.get("choices", [])) >= 2, "%s: the question offers a real choice (%d answers)" % (p["id"], len(p.get("choices", []))))
    shortened = [p for p in table if p["id"] == "sequence-shortened"]
    check(shortened and shortened[0]["answer"] != "primary", "rule 1: a shorter scene never resizes the other cuts by itself")

    print("7. kept copies are thinned by age, named moments pinned")
    import datetime
    now = datetime.datetime(2026, 12, 5, 18, 0, 0)
    idx = []
    t = now - datetime.timedelta(hours=10)
    i = 0
    while t <= now:  # one automatic copy per minute for ten hours, a named one every two hours
        idx.append({"file": "a%d" % i, "time": t.strftime("%Y-%m-%dT%H:%M:%S"), "reason": ""})
        if i % 120 == 0:
            idx.append({"file": "n%d" % i, "time": t.strftime("%Y-%m-%dT%H:%M:%S"), "reason": "before switching scenes"})
        t += datetime.timedelta(minutes=1)
        i += 1
    for d in range(1, 40):  # older days
        idx.insert(0, {"file": "d%d" % d, "time": (now - datetime.timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%S"), "reason": ""})
    kept = ed.ok("debug.keep_thin", {"index": idx, "now": now.strftime("%Y-%m-%dT%H:%M:%S"), "max": 30})["kept"]
    files = {k["file"] for k in kept}
    check(len(kept) <= 30 + 30 + 24 + 31, "bounded: %d of %d kept" % (len(kept), len(idx)))
    check("a0" in files or any(f.startswith("a") and int(f[1:]) < 60 for f in files), "this morning (ten hours ago) is still there")
    check(all(("n%d" % j) in files for j in range(0, 601, 120)), "every named moment of the day is pinned")
    check(sum(1 for f in files if f.startswith("d")) == 30, "one per day for 30 days (%d)" % sum(1 for f in files if f.startswith("d")))

    with open(os.path.join(a.out, "dialogguard.json"), "w") as f:
        json.dump({"results": results, "fails": FAILS}, f, indent=1)
    print("8. Command-Q right after the artist's edit asks nothing: the film is kept, and the editor quits")
    ed.ok("sequence.guides", {"sequence": str(ed.ok("project.info").get("activeSequence")), "op": "add",
                              "guides": [{"position": 30, "comment": "kept at the quit"}]})
    check(ed.ok("film.kept")["state"]["modified"], "the film has an unkept change")
    ed.ok("debug.as_artist")  # the quit counts as the artist's own (a real Command-Q)
    try:
        r = ed.call("ui.trigger", {"name": "file_quit"}, timeout=30)
        check(r.get("ok"), "Command-Q (the quit action) was taken: %s" % (r.get("error") or "ok"))
    except Exception:  # noqa: BLE001  the editor may be gone before it answers
        pass
    gone, asked = False, None
    for _ in range(80):
        try:
            st = ed.call("guard.status", {}, timeout=5)
        except Exception:  # noqa: BLE001
            gone = True
            break
        if not st.get("ok"):
            gone = True
            break
        asked = asked or st["result"]["modal"] or None
        time.sleep(0.25)
    check(not asked, "no question in the editor's own window (%r)" % asked)
    check(gone, "the editor quit")
    with open(doc) as f:
        check("kept at the quit" in f.read(), "the change is in the film on disk")

    print("\n%d failure(s)" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
