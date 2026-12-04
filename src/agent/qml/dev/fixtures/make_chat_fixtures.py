#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Writes the chat shell fixtures (ChatView states) next to this script. Synthetic content only: no footage, no
user paths. Run: python3 make_chat_fixtures.py. Preview: agentic/dev/qml-preview.sh src/agent/qml/ChatView.qml --fixture
src/agent/qml/dev/fixtures/chat-typical.json --size 560x900 --out /tmp/x.png"""
import json, os, random

HERE = os.path.dirname(os.path.abspath(__file__))
T0 = 1796380200000  # a fixed time so the shots are stable

LIB = {"id": "demo", "name": "Summer at the lake", "summary": {"clips": 48, "shoots": 5, "duration": "20 min", "attention": 3}}
STATUS = {"format": "3840x2160", "fps": "23.976", "pipeline": "S-Log3 > Rec.709"}
CTX = [{"kind": "sequence", "label": "Shoot 2 string-out", "id": "seq2"},
       {"kind": "selection", "label": "3 clips", "ids": [11, 12, 13]},
       {"kind": "range", "label": "00:42–01:10", "range": [1007, 1678]}]


def t(n):
    return T0 + n * 41000


def user(text, n, atts=None):
    return {"kind": "user", "text": text, "time": t(n), "attachments": atts or []}


def agent(text, n, tools=None, state="done", task="t1"):
    m = {"kind": "agent", "text": text, "time": t(n), "state": state, "taskId": task}
    if tools:
        m["payload"] = {"tools": tools}
    return m


def card(kind, n, payload, state="live", cid=None, ui=None, text="", task="t1"):
    m = {"kind": "card", "card": kind, "time": t(n), "state": state, "payload": payload, "taskId": task, "text": text}
    if cid:
        m["id"] = cid
    if ui:
        m["ui"] = ui
    return m


def status(text, n, state=""):
    return {"kind": "status", "text": text, "time": t(n), "state": state}


def tool(name, args, ms, status="ok", cid="", title="", kind=""):
    return {"tool": name, "args": args, "ms": ms, "status": status, "cardId": cid, "cardTitle": title, "cardKind": kind}


DROP = [{"name": "Lake weekend", "kind": "folder"}, {"name": "Card B dump", "kind": "folder"}]

INGEST_DONE = card("ingest", 2, {"title": "Ingest", "phase": "done", "files": 48,
                                 "summary": "48 clips in 5 shoots · Sony a6500, S-Log3 · 15 anamorphic 1.6× · 3 need attention"},
                   state="done", cid="c-ingest")
SETUP_DONE = card("setup", 3, {"title": "Project set-up", "subtitle": "2 projects · 5 string-outs",
                               "summary": "UHD 23.976 and 2.39:1 anamorphic · S-Log3 > Rec.709 · audio at −23 LUFS"},
                  state="done", cid="c-setup")
SETUP_TOOLS = [tool("library.ingest", "2 folders", 41200, cid="c-ingest", title="Ingest", kind="ingest"),
               tool("project.new", "3840x2160 23.976", 820),
               tool("project.new", "2.39:1 anamorphic", 790),
               tool("sequence.create_stringout", "5 shoots", 2300),
               tool("grade.apply_base", "S-Log3 > Rec.709, 48 clips", 3100),
               tool("audio.normalize", "−23 LUFS, 48 clips", 1900, cid="c-setup", title="Project set-up", kind="setup")]


def borrow(name):
    """The payload and tool responses of another team's card fixture (synthetic pictures only), so every card in the
    chat fixtures is in the state its surrounding text describes."""
    with open(os.path.join(HERE, name + ".json")) as f:
        d = json.load(f)
    return dict(d["messages"][0]["payload"]), d.get("toolResponses", {})


RESPONSES = {}


def pay(name, **over):
    p, r = borrow(name)
    if name.startswith("audio"):
        # AudioCard resolves pictures against chat.qmlBase (the qml root here, cards/ in its own fixtures)
        p = json.loads(json.dumps(p).replace('"../dev/fixtures/', '"dev/fixtures/'))
    RESPONSES.update(r)
    p.update(over)
    return {k: v for k, v in p.items() if v is not None}


def write(name, fx):
    fx.setdefault("toolResponses", RESPONSES)
    with open(os.path.join(HERE, name), "w") as f:
        json.dump(fx, f, indent=1, ensure_ascii=False)
        f.write("\n")


# 1. first run: nothing yet
write("chat-first-run.json", {"library": {}, "status": {}, "context": [], "messages": []})

# 2. loading: footage just dropped, ingest running, the artist already typing
write("chat-loading.json", {
    "library": {"id": "new", "name": "Lake weekend", "summary": {"clips": 48}},
    "status": {"format": "3840x2160", "fps": "23.976"},
    "busy": True, "busyText": "Making thumbnails 31/48",
    "messages": [
        user("", 0, DROP),
        card("ingest", 1, {"title": "Ingest", "phase": "running", "files": 48, "t": 38, "seconds": 38,
                              "library": {"name": "Lake weekend"},
                              "stages": [{"id": "probe", "label": "Metadata", "done": 48, "total": 48},
                                         {"id": "thumbs", "label": "Thumbnails", "done": 31, "total": 48},
                                         {"id": "frames", "label": "Frames", "done": 12, "total": 48},
                                         {"id": "group", "label": "Grouping", "done": 0, "total": 1},
                                         {"id": "colour", "label": "Colour", "done": 0, "total": 48},
                                         {"id": "audio", "label": "Audio", "done": 0, "total": 48}]},
             state="running", cid="c-ingest"),
        status("Reading metadata: Sony a6500, S-Log3, 23.976p", 1, "done"),
        status("Making thumbnails and skim strips", 1, "running"),
    ],
    "preview": {"composerText": "It's a short film about our weekend at the lake, around three minutes, calm"}})

# 3. typical: set-up done, a question answered with grade options
typical = [
    user("", 0, DROP),
    INGEST_DONE,
    agent("I found **5 shoots** (Friday evening, the jetty, the swim, dinner, the morning after). 15 clips were shot "
          "with the 1.6× anamorphic lens; I de-squeezed them into their own 2.39:1 project. Three clips need your "
          "attention: two are badly underexposed and one has no audio.", 2, SETUP_TOOLS),
    SETUP_DONE,
    user("Show me a few looks for the jetty scene. Warm, but not orange.", 4,
         [{"kind": "context", "contextKind": "sequence", "label": "Shoot 2 string-out"}]),
    agent("Here are the options across four shots of the jetty. **A** is the neutral technical grade; B to D are "
          "looks. Pick one, refine it with a prompt, or adjust it by hand.", 5,
          [tool("grade.options", "scene 2, 4 shots, 4 looks", 2600, cid="c-grade", title="Grade options", kind="grade-options")]),
    card("grade-options", 5, pay("grade-options-typical", title="Grade options · the jetty", subtitle="Shoot 2 string-out"),
         cid="c-grade"),
]
write("chat-typical.json", {"library": LIB, "status": STATUS, "context": CTX[:2], "messages": typical,
                            "agentReplies": ["Applied option B to the jetty string-out. The original grade is kept in Versions."]})

# 4. busy: agent streaming, a task running, tool lines live
busy = typical[:4] + [
    user("Tighten the jetty scene to about a minute. Keep the long shot of the water.", 6,
         [{"kind": "context", "contextKind": "sequence", "label": "Shoot 2 string-out"}]),
    agent("I'll work in a proposal, so the string-out stays as it is. Looking at the 14 clips of the jetty: the long "
          "water shot stays whole; I'm dropping the two shaky", 7,
          [tool("proposal.create", "Shoot 2 string-out", 140, cid="c-task", title="Task", kind="task"),
           tool("library.contact_sheet", "14 clips", 1800),
           tool("sequence.remove_clips", "C0213, C0214", -1, status="running")], state="streaming", task="t2"),
    card("task", 7, pay("task-running", title="Tighten the jetty", subtitle="in ‘Shoot 2 (proposal: tighten)’",
                        request="Tighten the jetty scene to about a minute. Keep the long shot of the water.",
                        status="Removing the two shaky takes (C0213, C0214)",
                        startedAt=None,   # a fixed fixture has no "now": an absolute start time shows a silly elapsed time
                        steps=[{"text": "Made a proposal of Shoot 2 string-out", "tool": "proposal.create", "state": "ok", "ms": 140},
                               {"text": "Looked at a contact sheet of the 14 clips", "tool": "library.contact_sheet", "state": "ok", "ms": 1800},
                               {"text": "Removing the two shaky takes", "tool": "sequence.remove_clips", "state": "running"}]),
         state="running", cid="c-task", task="t2"),
]
write("chat-busy.json", {"library": LIB, "status": dict(STATUS, activity="busy"), "context": CTX, "busy": True,
                         "busyText": "Tightening the jetty", "messages": busy,
                         "preview": {"composerText": "Also try a version without the dog"}})

# 5. error: an agent tool failed, a card failed, offline runtime
err = typical[:4] + [
    user("Normalise the dinner audio, the kids are too loud.", 6),
    agent("I measured the dinner string-out. Two clips have no audio stream, so I could not set their gain; the "
          "other four are ready in the card below.", 7,
          [tool("audio.get_levels", "Shoot 4 string-out, 6 clips", 2100),
           tool("audio.set_gain", "clip 41, −6 dB", 30, status="error"),
           tool("audio.set_gain", "clip 42, −4 dB", 28, status="error", cid="c-audio", title="Audio levels", kind="audio")]),
    card("audio", 7, pay("audio-error", sequenceName="Shoot 4 string-out (dinner)"), state="live", cid="c-audio"),
    status("The agent stopped: the connection to the editor's tools was lost.", 8, "error"),
]
write("chat-error.json", {"library": LIB, "status": STATUS, "context": CTX[:1], "messages": err, "agentConnected": False})

# 6. after a successful action: proposal merged, two cards pinned
done = typical[:4] + [
    user("Use B on the whole jetty scene.", 6),
    agent("Applied **B** to the jetty. The previous grade is kept in the Versions bin.", 7,
          [tool("grade.apply_option", "option B → scene 2", 640, cid="c-grade", title="Grade options", kind="grade-options")]),
    card("grade-options", 5, pay("grade-options-applied", title="Grade options · the jetty", subtitle="Shoot 2 string-out",
                                 summary="Chose B (warm, soft blacks) for the jetty"), state="done", cid="c-grade"),
    user("Tighten it to about a minute and a half.", 9),
    agent("Done in a proposal: the jetty now runs 1:32 instead of 4:10. Preview it, then merge or discard.", 10,
          [tool("proposal.create", "Shoot 2 string-out", 140),
           tool("sequence.remove_clips", "5 clips", 420),
           tool("sequence.trim", "7 cuts", 910),
           tool("proposal.summary", "", 80, cid="c-prop", title="Proposal", kind="proposal")]),
    card("proposal", 10, pay("proposal-merged", title="Tighten the jetty", subtitle="in ‘Shoot 2 (proposal: tighten)’",
                             summary="I kept the long water shot and dropped the shaky takes. The jetty now runs 1:32.",
                             sequence="Jetty (proposal: tighten)", original="Jetty", archivedAs="Jetty v1",
                             request="Tighten it to about a minute and a half."),
         state="done", cid="c-prop"),
    card("color", 11, pay("color-typical"), cid="c-color",
         ui={"pinned": True, "pinnedAt": 1}),
    card("trim", 12, pay("trim-typical"), cid="c-trim", ui={"pinned": True, "pinnedAt": 2}),
    status("Merged the proposal. Undo with Cmd+Z, or open Versions.", 12, "done"),
]
write("chat-after-success.json", {"library": LIB, "status": STATUS, "context": CTX[:1], "messages": done})

# 7. dense: a long session (300 rows) for scrolling and virtualisation
random.seed(7)
rows = typical[:4]
asks = ["Show me looks for the swim", "Trim the cut after the dive by a few frames", "Make the morning cooler",
        "Normalise the dinner audio", "Which clips have the dog?", "Tighten the evening to 40 seconds",
        "Try a black and white version of the jetty", "Put the sunset shots in shooting order"]
kinds = ["grade-options", "trim", "color", "audio", "library", "proposal", "choice"]
LIVE = {"grade-options": "grade-options-typical", "trim": "trim-typical", "color": "color-typical", "audio": "audio-typical",
        "proposal": "proposal-typical", "choice": "choice-first"}
n = 5
while len(rows) < 300:
    a = random.choice(asks)
    k = random.choice(kinds)
    cid = "c%03d" % n
    rows.append(user(a, n))
    words = " ".join(random.choice(["the", "shot", "warmer", "cut", "frames", "jetty", "two", "keeps", "light",
                                    "water", "clip", "earlier", "level"]) for _ in range(random.randint(12, 60)))
    rows.append(agent(words.capitalize() + ".", n + 1, [tool("grade.options" if k == "grade-options" else k.replace("-", "_") + ".run",
                                                              "scene %d" % random.randint(1, 5), random.randint(40, 3000),
                                                              cid=cid, title=k.capitalize(), kind=k)]))
    st = "done" if len(rows) < 280 else "live"
    p = {"title": k.replace("-", " ").capitalize(), "subtitle": "scene %d" % random.randint(1, 5), "summary": "Outcome of request %d" % n}
    if st == "live" and k in LIVE:
        p = dict(pay(LIVE[k]), summary=p["summary"])
    rows.append(card(k, n + 1, p, state=st, cid=cid))
    if random.random() < 0.3:
        rows.append(status("Saved", n + 2, "done"))
    n += 3
write("chat-dense.json", {"library": LIB, "status": STATUS, "context": CTX[:2], "messages": rows})

# 8. drop: the overlay while a drag hovers (preview only flag)
write("chat-drop.json", {"library": LIB, "status": STATUS, "messages": typical, "preview": {"drop": True, "dropCount": 3}})
write("chat-drop-attach.json", {"library": LIB, "status": STATUS, "messages": typical,
                                "preview": {"drop": True, "dropCount": 1, "dropAttach": True}})
print("fixtures written to", HERE)
