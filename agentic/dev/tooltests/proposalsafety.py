#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Socket-level regression test: proposals and "undo that" never lose or silently change the artist's work.

  KDL_BUILD=... KDL_INSTANCE=pp agentic/run-dev.sh start        (developer mode: needs debug.qml and debug.end_task)
  python3 agentic/dev/tooltests/proposalsafety.py --socket /tmp/kdl-agentic-pp.sock --out /some/scratch/dir

Synthetic media only (scenario.make_media). Walks through:
  1. two proposals of one sequence, merged in both orders: the second merge stops (the first one's work would be lost),
     "Merge anyway" archives the first merge as the next version and files the result where the original was;
  2. merge, undo, redo, undo, an edit in the original, merge again: the lost-work check still stops the merge;
  3. save, reopen, an edit in the original, merge: the check survives the reload (the proposal keeps its base);
  4. a sequence nested in another, with an effect, a gain, speed 200 % and a user group with another clip: merging a
     proposal of the nested sequence switches the instances in place (same ids, effects, speed, group); when the merged
     version is too short for an instance, the instance is left alone and reported;
  5. history.undo_task: undoes the task's own steps, and refuses when the artist undid a step and made an edit of their
     own (the undo index is back where the task left it), or edited on top;
  6. library.title_shoot with two shoots of the same title: only the retitled shoot's folder (the one holding its
     clips) and its string-out change, the title is replaced only at the end of a name, an ambiguous bins list is kept.
Exit code 0 when every check passed.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scenario import Editor, check, make_media, FAILS  # noqa: E402

USER = {"actor": "user", "origin": "proposalsafety"}


def seqs(ed):
    return {s["name"]: s for s in ed.ok("sequence.list")["sequences"]}


def clips(ed, seq):
    return ed.ok("sequence.get", {"sequence": seq})["clips"]


def plist(ed):
    return {p["id"]: p for p in ed.ok("proposal.list")["proposals"]}


def folder_names(ed, folder):
    return sorted(c["name"] for c in ed.ok("library.list", {"folder": folder, "limit": 1000})["clips"])


def undo(ed, n=1):
    for _ in range(n):
        ed.ok("project.undo_stack", {"do": "undo"}, USER)


def redo(ed, n=1):
    for _ in range(n):
        ed.ok("project.undo_stack", {"do": "redo"}, USER)


CHAT = {"actor": "agent", "role": "chat", "origin": "proposalsafety"}   # the chat agent: it is the one that asks "undo that"


def agent(task, proposal=None):
    c = {"actor": "agent", "role": "editor", "taskId": task, "origin": "proposalsafety"}
    if proposal:
        c["proposalId"] = proposal
    return c


def v1(ed, seq):
    return [c for c in clips(ed, seq) if c["track"] == "V1"]


def gain_of(ed, seq, clip_id):
    for c in clips(ed, seq):
        if c["id"] == clip_id:
            fx = c.get("effects", "")
            if "gain" in fx:
                return float(fx.split("gain", 1)[1].split("dB")[0])
            return 0.0
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)
    bars_m, pattern_m = make_media(a.out)[:2]
    doc = os.path.join(a.out, "proposalsafety.kdenlive")
    ed.ok("project.create", {"width": 1920, "height": 1080, "fps": "25", "path": doc, "discard": True})
    r = ed.ok("library.import", {"paths": [bars_m, pattern_m], "folder": "Shoot"})
    bins = {c["name"].split(".")[0]: c["bin"] for c in r["clips"]}
    bars, pattern = bins["bars"], bins["pattern"]

    def sequence(name, items):
        s = ed.ok("sequence.create", {"name": name, "folder": "Shoot"})
        ed.ok("sequence.append", {"sequence": s["uuid"], "items": items})
        return s

    two = [{"binId": bars, "in": 0, "out": 47}, {"binId": pattern, "in": 0, "out": 47}]

    print("1. two proposals of one sequence, merged in both orders")
    edit = sequence("Edit", two)
    p1 = ed.ok("proposal.begin", {"sequence": edit["uuid"], "request": "tighter"})["proposalId"]
    p2 = ed.ok("proposal.begin", {"sequence": edit["uuid"], "request": "louder"})["proposalId"]
    c1 = v1(ed, plist(ed)[p1]["copy"])
    ed.ok("sequence.trim", {"clipId": c1[0]["id"], "edge": "out", "by": -12, "mode": "ripple"}, agent("t-p1", p1))
    c2 = v1(ed, plist(ed)[p2]["copy"])
    ed.ok("audio.set_gain", {"clipId": c2[1]["id"], "db": -5}, agent("t-p2", p2))
    m1 = ed.ok("proposal.merge", {"id": p1}, USER)
    check(m1["current"]["name"] == "Edit" and m1["archived"]["name"] == "Edit v1", "p1 merged: 'Edit' current, 'Edit v1' archived")
    check(m1.get("rebasedProposals") == [p2], "p2 now starts from the merged version (%s)" % m1.get("rebasedProposals"))
    check(plist(ed)[p2]["originalName"] == "Edit", "p2's original is the current 'Edit' (%s)" % plist(ed)[p2]["originalName"])
    r = ed.call("proposal.merge", {"id": p2}, USER)
    check(not r["ok"] and r.get("error", "").startswith("The original changed"),
          "merging p2 stops: p1's trim would be lost (%s)" % (r.get("error") or r.get("result", {}).get("archived")))
    if r["ok"]:
        undo(ed)  # keep going from a known state
    r = ed.ok("proposal.merge", {"id": p2, "force": True}, USER)
    check(r["archived"]["name"] == "Edit v2" and r["current"]["name"] == "Edit", "Merge anyway: p1's result archived as 'Edit v2', p2 is 'Edit'")
    check(folder_names(ed, "Versions") == ["Edit v1", "Edit v2"], "Versions holds 'Edit v1' and 'Edit v2' only (%s)" % folder_names(ed, "Versions"))
    check("Edit" in folder_names(ed, "Shoot"), "the current 'Edit' stays in the original's folder")
    check(seqs(ed)["Edit"]["uuid"] == plist(ed)[p2]["copy"] and seqs(ed)["Edit"]["active"], "p2's copy is current and active")
    undo(ed, 2)
    pl = plist(ed)
    check(pl[p1]["state"] == "open" and pl[p2]["state"] == "open" and pl[p2]["originalName"] == "Edit",
          "undoing both merges restores both proposals of 'Edit'")
    check(seqs(ed)["Edit"]["uuid"] == edit["uuid"], "the original 'Edit' is back")
    # the other order
    m2 = ed.ok("proposal.merge", {"id": p2}, USER)
    check(m2["archived"]["name"] == "Edit v1" and m2.get("rebasedProposals") == [p1], "p2 merged first; p1 moves onto it")
    r = ed.call("proposal.merge", {"id": p1}, USER)
    check(not r["ok"] and "The original changed" in r.get("error", ""), "merging p1 now stops: p2's gain would be lost")
    if r["ok"]:
        undo(ed)
    r = ed.ok("proposal.merge", {"id": p1, "force": True}, USER)
    check(r["archived"]["name"] == "Edit v2" and r["current"]["name"] == "Edit" and "Edit" in folder_names(ed, "Shoot"),
          "Merge anyway: 'Edit v2' archived, p1 is 'Edit' in its folder")

    print("2. merge, undo, redo, undo, an edit in the original, merge again")
    cut = sequence("Cut", two)
    p3 = ed.ok("proposal.begin", {"sequence": cut["uuid"], "request": "quieter"})["proposalId"]
    ed.ok("audio.set_gain", {"clipId": v1(ed, plist(ed)[p3]["copy"])[0]["id"], "db": -3}, agent("t-p3", p3))
    ed.ok("proposal.merge", {"id": p3}, USER)
    undo(ed)
    check(plist(ed)[p3]["state"] == "open", "undo: p3 open again")
    redo(ed)
    check(plist(ed)[p3]["state"] == "merged" and seqs(ed)["Cut"]["uuid"] == plist(ed)[p3]["copy"], "redo: p3 merged again")
    undo(ed)
    orig = v1(ed, cut["uuid"])
    ed.ok("sequence.trim", {"sequence": cut["uuid"], "clipId": orig[1]["id"], "edge": "out", "by": -6}, USER)
    r = ed.call("proposal.merge", {"id": p3}, USER)
    check(not r["ok"] and "The original changed" in r.get("error", ""), "merging again after undo stops: the original was trimmed (%s)" % r.get("error"))
    if r["ok"]:
        undo(ed)

    print("3. save, reopen, an edit in the original, merge")
    reel = sequence("Reel", two)
    p4 = ed.ok("proposal.begin", {"sequence": reel["uuid"], "request": "warmer"})["proposalId"]
    ed.ok("audio.set_gain", {"clipId": v1(ed, plist(ed)[p4]["copy"])[0]["id"], "db": -2}, agent("t-p4", p4))
    ed.ok("project.save")
    ed.ok("project.open", {"path": doc, "discard": True})
    ed.ok("app.ping")
    check(plist(ed)[p4]["state"] == "open", "p4 open after reopening")
    reel_now = seqs(ed)["Reel"]["uuid"]
    ed.ok("sequence.trim", {"sequence": reel_now, "clipId": v1(ed, reel_now)[0]["id"], "edge": "out", "by": -4}, USER)
    r = ed.call("proposal.merge", {"id": p4}, USER)
    check(not r["ok"] and "The original changed" in r.get("error", ""), "after reopening, the merge still stops on the original's trim (%s)" % r.get("error"))
    if r["ok"]:
        undo(ed)
    undo(ed)  # the trim
    # a regrade-free reload where nothing changed in the original merges without a question
    r = ed.call("proposal.merge", {"id": p4}, USER)
    check(r["ok"] and "lostFromOriginal" not in r.get("result", {}), "with the original unchanged, it merges after reopening (%s)" % r.get("error"))

    print("4. a nested sequence with an effect, a gain, speed and a group")
    inner = sequence("Inner", [{"binId": bars, "in": 0, "out": 47}])
    master = ed.ok("sequence.create", {"name": "Master", "folder": "Shoot"})
    nv = ed.ok("sequence.insert", {"sequence": master["uuid"], "binId": inner["bin"], "track": "V1", "position": 0})
    na = nv["partner"]
    other = ed.ok("sequence.insert", {"sequence": master["uuid"], "binId": pattern, "track": "V2", "position": 150, "in": 0, "out": 23})
    ed.ok("sequence.activate", {"sequence": master["uuid"]})
    ed.ok("sequence.add_effect", {"clipId": nv["id"], "effect": "brightness"})
    ed.ok("audio.set_gain", {"sequence": master["uuid"], "clipId": na, "db": -4})

    def qml(expr):
        return ed.ok("debug.qml", {"target": "timeline", "expr": expr})

    # 200 %: a slowed-down nested instance makes the application ask "the sequence was shortened, resize instances?" (a
    # modal question) whenever the nested sequence's tab is left; that is the application's own behaviour (it measures
    # instances in timeline frames), not the merge's, and a modal question would stall this test
    qml("timeline.changeItemSpeed(%d, 200)" % nv["id"])
    qml("timeline.selectItems([%d, %d])" % (nv["id"], other["id"]))
    qml("timeline.groupSelection()")

    def group_of(cid):
        ed.ok("sequence.activate", {"sequence": master["uuid"]})  # the timeline controller of 'Master'
        qml("timeline.selectItems([%d])" % cid)
        return sorted(int(x) for x in (qml("Array.from(timeline.selection).join(',')")["value"] or "").split(",") if x)

    before = {c["id"]: c for c in clips(ed, master["uuid"])}
    group_before = group_of(other["id"])
    check(before[nv["id"]].get("speed") == 2 and "brightness" in before[nv["id"]].get("effects", "").lower(), "set up: speed 200 %, brightness on the nested clip")
    check(nv["id"] in group_before and na in group_before, "set up: the nested clip, its audio and another clip grouped (%s)" % group_before)
    p5 = ed.ok("proposal.begin", {"sequence": inner["uuid"], "request": "brighter"})["proposalId"]
    ed.ok("audio.set_gain", {"clipId": v1(ed, plist(ed)[p5]["copy"])[0]["id"], "db": -1}, agent("t-p5", p5))
    copy_bin = plist(ed)[p5]["copyBin"]
    r = ed.ok("proposal.merge", {"id": p5}, USER)
    check(sorted(x["clipId"] for x in r.get("repointed", [])) == sorted([nv["id"], na]) and not r.get("notRepointed"),
          "both nested instances re-pointed in place (%s)" % r.get("repointed"))
    after = {c["id"]: c for c in clips(ed, master["uuid"])}
    check(set(after) == set(before), "same clip ids in 'Master' (%s > %s)" % (sorted(before), sorted(after)))
    for cid in (nv["id"], na):
        b, x = before.get(cid, {}), after.get(cid, {})
        check(x.get("bin") == copy_bin, "clip %d now uses the merged version" % cid)
        check((b.get("effects"), b.get("speed"), b.get("position"), b.get("in"), b.get("out"), b.get("partner"))
              == (x.get("effects"), x.get("speed"), x.get("position"), x.get("in"), x.get("out"), x.get("partner")),
              "clip %d keeps effects, speed, place, range and partner (%s / %s)" % (cid, b.get("effects"), x.get("effects")))
    check(group_of(other["id"]) == group_before, "the user group is intact")
    undo(ed)
    back = {c["id"]: c for c in clips(ed, master["uuid"])}
    check(all(back[c]["bin"] == inner["bin"] for c in (nv["id"], na)) and set(back) == set(before), "undo: the instances use the original again")
    redo(ed)
    # a merged version too short for the instance (at 200 % it reads all 48 frames): left alone and said
    cur_inner = seqs(ed)["Inner"]
    p6 = ed.ok("proposal.begin", {"sequence": cur_inner["uuid"], "request": "shorter"})["proposalId"]
    ed.ok("sequence.trim", {"clipId": v1(ed, plist(ed)[p6]["copy"])[0]["id"], "edge": "out", "by": -24, "mode": "ripple"}, agent("t-p6", p6))
    r = ed.ok("proposal.merge", {"id": p6}, USER)
    nr = r.get("notRepointed", [])
    check(sorted(x["clipId"] for x in nr) == sorted([nv["id"], na]) and "previous version" in r.get("note", ""),
          "a too-short merged version leaves the instances alone and says so (%s)" % r.get("note"))
    kept = {c["id"]: c for c in clips(ed, master["uuid"])}
    check(set(kept) == set(before) and all(kept[c]["bin"] == cur_inner["bin"] for c in (nv["id"], na)), "those instances are untouched")

    print("5. history.undo_task: the task's own steps only")
    # An editor agent changes a sequence only inside a version, and "undo that" is asked by the chat agent. So the
    # task under test CONTINUES an open version (its steps are undone one by one; a task that created the version
    # would have it discarded instead).
    s5 = sequence("Undo", two)
    pu = ed.ok("proposal.begin", {"sequence": s5["uuid"], "request": "a version to continue"})["proposalId"]
    cp = plist(ed)[pu]["copy"]
    ids = [c["id"] for c in v1(ed, cp)]
    r = ed.call("audio.set_gain", {"sequence": s5["uuid"], "clipId": v1(ed, s5["uuid"])[0]["id"], "db": -7}, agent("t-direct"))
    check(not r["ok"] and "version" in (r.get("error") or ""), "an agent edit of the original outside any version is refused (%s)" % (r.get("error") or "")[:70])

    def gains():
        return [gain_of(ed, cp, c["partner"]) for c in v1(ed, cp)]

    ed.ok("audio.set_gain", {"clipId": ids[0], "db": -7}, agent("t-u1", pu))
    ed.ok("audio.set_gain", {"clipId": ids[1], "db": -8}, agent("t-u1", pu))
    e = ed.ok("debug.end_task", {"taskId": "t-u1"})
    check(e["lastTask"] == "t-u1" and e["steps"] == 2, "the task's two steps are recorded (%s)" % e)
    r = ed.ok("history.undo_task", {}, CHAT)
    check(r.get("undoneSteps") == 2, "undo that: both steps undone")
    check(gains() == [0.0, 0.0], "gains back to 0 (%s)" % gains())
    # the reviewers' case: the artist undoes one step of the task and makes an edit of their own
    ed.ok("audio.set_gain", {"clipId": ids[0], "db": -7}, agent("t-u3", pu))
    ed.ok("audio.set_gain", {"clipId": ids[1], "db": -8}, agent("t-u3", pu))
    ed.ok("debug.end_task", {"taskId": "t-u3"})
    undo(ed)
    ed.ok("audio.set_gain", {"sequence": cp, "clipId": ids[1], "db": -2}, USER)
    r = ed.call("history.undo_task", {}, CHAT)
    check(not r["ok"], "undo that after the artist's own undo and edit is refused (%s)" % (r.get("error") or r.get("result")))
    check(gains() == [-7.0, -2.0], "the artist's edit and the task's first step are still there (%s)" % gains())
    # an edit on top of the task's steps
    ed.ok("audio.set_gain", {"clipId": ids[0], "db": -9}, agent("t-u5", pu))
    ed.ok("debug.end_task", {"taskId": "t-u5"})
    ed.ok("audio.set_gain", {"sequence": cp, "clipId": ids[1], "db": -3}, USER)
    r = ed.call("history.undo_task", {}, CHAT)
    check(not r["ok"], "undo that with an edit of the artist's on top is refused")
    check(gains() == [-9.0, -3.0], "nothing was undone")

    print("6. retitling one of two shoots of the same title")
    lib = os.path.join(a.out, "lib")
    os.makedirs(lib, exist_ok=True)
    doc6 = os.path.join(lib, "doc.kdenlive")
    ed.ok("project.create", {"width": 1920, "height": 1080, "fps": "25", "path": doc6, "discard": True})
    ed.ok("library.import", {"paths": [bars_m], "folder": "A"})
    ed.ok("library.import", {"paths": [pattern_m], "folder": "Other/A"})
    so = ed.ok("sequence.create", {"name": "String-out \u2013 A", "folder": "A"})
    arc = ed.ok("sequence.create", {"name": "Arcade A", "folder": "A"})
    ed.ok("project.save")
    with open(os.path.join(lib, "library.json"), "w") as f:
        json.dump({"clips": [{"id": "c1", "name": "bars.mp4"}, {"id": "c2", "name": "pattern.mp4"}],
                   "groups": {"shoots": [{"id": "shoot-01", "clips": ["c1"]}, {"id": "shoot-02", "clips": ["c2"]}]},
                   "summary": {"shoots": [{"id": "shoot-01", "title": "A"}, {"id": "shoot-02", "title": "A"}]}}, f)
    with open(os.path.join(lib, "documents.json"), "w") as f:
        json.dump({"documents": [{"path": doc6, "file": "doc.kdenlive", "bins": ["A", "A"],
                                  "sequences": [{"name": "String-out \u2013 A", "shoot": "shoot-01", "uuid": so["uuid"]},
                                                {"name": "Arcade A", "shoot": "shoot-02", "uuid": arc["uuid"]}]}]}, f)
    ed.ok("chat.set_library", {"id": "proposalsafety-lib", "name": "probe", "path": lib, "root": lib})
    r = ed.ok("library.title_shoot", {"shoot": "shoot-01", "title": "Beach"})
    folders = sorted(f["path"] for f in ed.ok("library.folders", {"op": "list"})["folders"] if f["path"])
    names = {s["name"] for s in ed.ok("sequence.list")["sequences"]}
    # a cut named before the film words ("String-out – A") is renamed when the film opens, so it ends as "Beach · everything in order"
    check(("String-out \u2013 Beach" in names or "Beach \u00b7 everything in order" in names) and "Arcade A" in names, "only the shoot's string-out is renamed, at its end (%s)" % sorted(names))
    check("Beach" in folders and "Other/A" in folders and "A" not in folders,
          "only the folder holding the shoot's clips is renamed (%s)" % folders)
    with open(os.path.join(lib, "documents.json")) as f:
        d = json.load(f)["documents"][0]
    check(d["bins"] == ["A", "A"] and "ambiguous" in r, "an ambiguous bins list is left as it was and said (%s)" % r.get("ambiguous"))
    check([q["name"] for q in d["sequences"]] == ["String-out \u2013 Beach", "Arcade A"], "documents.json: the other shoot's sequence keeps its name")
    ed.ok("chat.set_library", {"id": "", "name": "", "root": ""})

    print("\n%d failures" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
