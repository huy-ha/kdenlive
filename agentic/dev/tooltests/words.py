#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The words test: the chat speaks film (src/agent/VOCABULARY.md, DESIGN.md section 14).

It collects every user-visible string it can reach and fails on the computer words of VOCABULARY.md ("Never in a
sentence"), with an explicit allow list for Details and for a few reasoned exceptions (ALLOW below).

  python3 agentic/dev/tooltests/words.py                       # static: QML sources and the C++ texts sent to the chat
  python3 agentic/dev/tooltests/words.py --socket S --out DIR --session --provoke  # also live: launchers and slash commands, a scripted
                                                               # session's replies and cards, tool results of the
                                                               # stand-in's shots, the provoked failures (f)

Static sources:
  - QML / JS string literals of src/agent/qml (outside qml/dev/) that read as sentences (a space or a capital), minus
    identifiers, tool names, and everything inside a Details { } block;
  - the C++ string literals that the runtime, the instant layer, the ingest and the chat controller send to the chat or
    to cards (src/agent/{agentruntime,agentinstant,chatcontroller,ingestmanager,chatdock}.cpp), minus tool
    descriptions, prompt and state text for the models, log lines and Details fields.
Live (with --socket): instant.commands (labels, hints, descriptions, reasons), every message and card payload field a
card shows (title, subtitle, summary, status, outcome, error, message, text, label), and the sentences produced by
provoking each class of failure: a tool refusal from a card, a missing shot, an unavailable assistant, a damaged file.

Exit code 0 when no computer word was found outside the allow list.
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
AGENT = os.path.join(ROOT, "src", "agent")

# VOCABULARY.md section 1, "Never in a sentence" (whole words, case-insensitive), plus the patterns
WORDS = ["file", "files", "folder", "folders", "path", "paths", "document", "documents", "project", "projects", "LUT", "LUTs", "proxy",
         "proxies", "cache", "codec", "pipeline", "ingest", "ingested", "metadata", "token", "tokens", "tool", "tools", "socket", "MLT",
         "Kdenlive", "sequence", "sequences", "clip", "clips", "proposal", "proposals", "merge", "string-out", "string-outs", "library",
         "subagent", "ffprobe",
         # inflections (a whole-word match does not catch them otherwise)
         "merged", "merging", "discard", "discarded", "discarding", "saved", "saving", "imported", "importing", "import",
         "analysed", "analysing", "analyzed", "analyzing", "ingesting", "proxied", "clipname",
         # the Finder is file management (allowed only where ALLOW says why)
         "Finder",
         # [flow-footage] VOCABULARY.md: placeholders and lens / colour / levels words that never reach a sentence
         "Undated", "anamorphic", "desqueeze", "de-squeeze", "desqueezed", "de-squeezed", "normalise", "normalised", "normalize",
         "normalized"]
PATTERNS = [r"\.kdenlive\b", r"\.mp4\b", r"\.mov\b", r"\bexit code\b", r"\bLUFS\b", r"\bclaude-[a-z]", r"\b(haiku|sonnet|opus)-\d", r"\bRec\.?\s?709\b", r"\bneeds? attention\b"]  # model names live in Details
# camera file names and pixel sizes are case-sensitive patterns (so "u2018" or "x2" are not taken for them)
CASED = [r"\b[A-Z]\d{4}\b", r"\bA\d{3}_", r"\b\d{3,4}\s*[x×]\s*\d{3,4}\b"]
_NEVER = re.compile(r"(?<![\w.-])(" + "|".join(re.escape(w) for w in WORDS) + r")(?![\w-])|" + "|".join(PATTERNS), re.IGNORECASE)
_CASED = re.compile("|".join(CASED))


class _Never:
    @staticmethod
    def search(s):
        return _NEVER.search(s) or _CASED.search(s)


NEVER = _Never()

# (file suffix, substring of the string) -> reason. Keep it short; every entry is a decision.
ALLOW = {
    ("AudioCard.qml", "LUFS"): "the audio card's numbers carry their unit (VOCABULARY.md section 2.3)",
    ("AudioRow.qml", "LUFS"): "the audio card's numbers carry their unit (VOCABULARY.md section 2.3)",
    ("AudioCard.qml", "dBTP"): "unit next to a number",
    ("LoudnessRuler.qml", "LUFS"): "the audio card's ruler: a number with its unit (VOCABULARY.md section 2.3)",
    ("LibraryBrowser.qml", "Finder"): "file management in the footage browser: removed by the later group (surface.md); listed here so it stays visible",
    ("LibraryData.js", "Finder"): "same as LibraryBrowser.qml: the later group removes the Finder actions",
    ("ExportCard.qml", "Finder"): "export from the chat: the filmmaker asked for one button that shows the finished film in the Finder (the hand-over out of the app); no other file management",
    ("SetupCard.qml", "LUFS"): "the unit of the set-up's level target slider (a number); the set-up rows move into Details with the later group",
}


def allowed(where, s):
    for (suffix, sub), _why in ALLOW.items():
        if where.endswith(suffix) or ("/" + suffix + ":") in where or where.split(":")[0].endswith(suffix):
            if sub.lower() in s.lower():
                # an allowed unit must be the only computer word: strip it and look again
                rest = re.sub(re.escape(sub), "", s, flags=re.IGNORECASE)
                return not NEVER.search(rest)
    return False


# ---------------------------------------------------------------------------------------------------------- static QML
QML_LIT = re.compile(r'"((?:[^"\\]|\\.)*)"')
QML_SKIP_LINE = re.compile(r"^\s*(import |//|\*|objectName:|property (var|string|int|bool|real|alias) \w+:\s*\"[a-z_.:-]*\"\s*$)|console\.(log|warn)")
VISIBLE_HINT = re.compile(r"\b(text|title|subtitle|tooltip|placeholderText|label|summary|message|detail|busyText|hint|description|"
                          r"Accessible\.name|Accessible\.description|caption|emptyText|resultText|say|artistError|status|outcome|note|why)\b")


def sentence_like(s):
    if not s.strip() or s.startswith(("qrc:", "image:", "file:", "#", "../", "./")) or s.endswith((".qml", ".js", ".png", ".svg")):
        return False
    if re.fullmatch(r"[a-z0-9_.:/-]+", s):  # identifiers, tool names, payload kinds, keys
        return False
    return " " in s or s[:1].isupper()


def qml_strings():
    out = []
    base = os.path.join(AGENT, "qml")
    for dp, dn, fn in os.walk(base):
        if "/dev" in dp.replace(base, "") or os.path.basename(dp) == "dev":
            continue
        for f in fn:
            if not f.endswith((".qml", ".js")) or f.startswith("tst_") or "Harness" in f:
                continue  # QuickTest files and harnesses are developer-only
            path = os.path.join(dp, f)
            depth = None  # brace depth where a Details block started
            level = 0
            for n, line in enumerate(open(path, encoding="utf-8"), 1):
                code = line.split("//")[0] if "http" not in line else line
                if depth is None and re.search(r"\bDetails\s*\{", code):
                    depth = level
                opened, closed = code.count("{"), code.count("}")
                inside = depth is not None
                level += opened - closed
                if inside and level <= depth:
                    depth = None
                if inside or QML_SKIP_LINE.search(line) or "words: allow" in line:
                    continue
                for m in QML_LIT.finditer(code):
                    s = m.group(1)
                    if sentence_like(s):
                        out.append(("%s:%d" % (os.path.relpath(path, ROOT), n), s))
    return out


# ---------------------------------------------------------------------------------------------------------- static C++
CPP_FILES = ["agentruntime.cpp", "agentinstant.cpp", "chatcontroller.cpp", "ingestmanager.cpp", "chatdock.cpp", "checks.cpp"]
CPP_LIT = re.compile(r'(?:QStringLiteral|i18n|QLatin1String)\("((?:[^"\\]|\\.)*)"')
# lines whose literals are for the models, the trace, logs or Details, never shown to the artist
# TR::error / ToolRegistry::error: a tool's refusal, read by the models; it reaches the artist only through the guards
# (AgentTools::artistSafe in the chat, Tools.artistError on cards), which the live part provokes and checks.
CPP_SKIP = re.compile(r"description|TR::error\(|ToolRegistry::error\(|TR::path|TR::boolean|TR::integer|TR::array|qInfo|qWarning|qDebug|qCritical|record\(|L <<|startTask\(|"
                      r"details|errorDetails|modelNote|setAgentAvailable|TR::str|TR::obj|enumOf|systemPrompt|brief|<editor_state>|"
                      r"QStringLiteral\(\"(agentic|chat|kdenlive)[a-z_.]*\"\)|insert\(QStringLiteral\(\"[a-z]+\"\), QStringLiteral\(\"[a-z_.]+\"\)\)")


def cpp_strings():
    out = []
    for f in CPP_FILES:
        path = os.path.join(AGENT, f)
        lines = open(path, encoding="utf-8").read().split("\n")
        skip_block = False
        for n, line in enumerate(lines, 1):
            # a whole function that only talks to the models: compactState and the prompts' text
            if re.match(r"^QString AgentRuntime::compactState", line) or re.match(r"^QString plainFailure", line) is None and False:
                skip_block = True
            if skip_block and line.startswith("}"):
                skip_block = False
                continue
            if skip_block or CPP_SKIP.search(line) or line.strip().startswith("//") or "words: " in line or "(?:" in line:
                continue
            for m in CPP_LIT.finditer(line):
                s = re.sub(r"\\u([0-9a-fA-F]{4})", lambda x: chr(int(x.group(1), 16)), m.group(1))
                if sentence_like(s) and " " in s:
                    out.append(("src/agent/%s:%d" % (f, n), s))
    return out


# ---------------------------------------------------------------------------------------------------------- live
def live_strings(sock, out_dir):
    sys.path.insert(0, os.path.join(ROOT, "agentic", "dev", "agenttests"))
    from editor import Editor  # noqa: E402
    ed = Editor(sock)
    got = []
    for c in ed.ok("instant.commands", {}).get("commands", []):
        for k in ("label", "hint", "description", "why", "what"):
            if c.get(k):
                got.append(("instant.commands:%s.%s" % (c.get("name"), k), c[k]))
    shown = ("title", "subtitle", "summary", "status", "outcome", "error", "message", "text", "label", "note", "caption", "name", "why")

    def walk(prefix, v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k in ("details", "errorDetails", "modelNote", "file", "path", "src", "url", "steps", "tools", "usage", "models", "proposalId",
                         "sequence", "original", "request", "brief", "id", "kind"):
                    continue  # Details, identifiers, the artist's own words
                if isinstance(x, str) and k in shown:
                    got.append(("%s.%s" % (prefix, k), x))
                else:
                    walk("%s.%s" % (prefix, k), x)
        elif isinstance(v, list):
            for i, x in enumerate(v[:60]):
                walk("%s[%d]" % (prefix, i), x)

    # around the conversation: the header's activity line and title, the "Applies to" chips, the timeline's tab names
    v = ed.ok("chat.view", {})
    for k in ("activity", "title"):
        if v.get(k):
            got.append(("view.%s" % k, v[k]))
    for i, c in enumerate(v.get("context", [])):
        got.append(("view.context[%d]" % i, c))
    for i, t in enumerate(v.get("tabs", [])):
        got.append(("view.tabs[%d]" % i, t))
    for m in ed.ok("chat.messages", {"last": 5000}).get("messages", []):
        if m.get("kind") == "user":
            continue  # the artist's own words
        if m.get("text"):
            got.append(("message:%s:%s" % (m.get("kind"), m.get("card") or ""), m["text"]))
        walk("card:%s" % (m.get("card") or m.get("kind")), m.get("payload") or {})
    return got


SESSION = ["what's in the picnic?", "how long is the cut", "let me adjust the cut between the second and third shot myself",
           "colour for the second shot", "levels of the cut", "show me my footage", "make the picnic about 20 seconds shorter",
           "give me a few looks for the picnic", "where is the dog", "save", "what can you do"]


def open_fixture(sock, out):
    """The synthetic film of the agent suite (agenttests/fixture.py: generated media, captioned shots), opened fresh."""
    import shutil
    import time
    sys.path.insert(0, os.path.join(ROOT, "agentic", "dev", "agenttests"))
    import fixture  # noqa: E402
    from editor import Editor  # noqa: E402
    ed = Editor(sock)
    os.makedirs(out, exist_ok=True)
    doc = os.path.join(out, "Family weekend.kdenlive")
    if not os.path.exists(doc):
        doc, _ = fixture.build(ed, out)
        fixture.prepare(ed, seed_history=True)
        ed.ok("project.save", {})
    fixture.ensure_library(out)
    work = os.path.join(out, "work-words.kdenlive")
    shutil.copyfile(doc, work)
    ed.ok("project.open", {"path": work, "discard": True}, timeout=120)
    time.sleep(2.0)
    ed.ok("chat.set_library", {"id": "fixture-family-weekend", "name": fixture.LIBRARY, "path": out, "root": out})
    fixture.prepare(ed, {}, seed_history=True)


def session(sock):
    """A scripted session on a cleared chat: the launchers and slash commands, then the artist's requests to the chat
    assistant (its own model) with the scripted stand-in doing the delegated work. Everything it shows is checked."""
    import time
    sys.path.insert(0, os.path.join(ROOT, "agentic", "dev", "agenttests"))
    from editor import Editor  # noqa: E402
    ed = Editor(sock)
    user = {"actor": "user", "origin": "words"}
    ed.call("chat.clear", {})
    for c in ("trim", "colour", "levels", "looks", "footage"):
        ed.call("instant.run", {"command": c, "origin": "launcher"}, ctx=user)
        time.sleep(0.8)
    for t in ("/trim 2", "/colour last", "/levels", "/stop", "/save", "/library"):
        ed.call("instant.run", {"text": t, "origin": "slash"}, ctx=user)
        time.sleep(0.5)
    for text in SESSION:
        mid = ed.ok("chat.send", {"text": text}, ctx=user)["id"]
        t0 = time.time()
        while time.time() - t0 < 45 and "reply_complete" not in ed.ok("agent.metrics", {"message": mid}):
            time.sleep(0.2)
        time.sleep(1.0)
    t0 = time.time()  # the delegated work (the stand-in) ends with a version and its summary
    while time.time() - t0 < 90 and any(x.get("state") in ("running", "queued") for x in ed.ok("task.list", {}).get("tasks", [])):
        time.sleep(0.5)


def provoke(sock, out_dir):
    """(f) Provoke each class of failure and return the sentences the artist got (checked like every other string):
    a refused slash command, a tool failure under a launcher (raw text full of computer words), an unavailable
    assistant, an editor process that cannot start, and footage that cannot be read (a damaged file)."""
    import subprocess
    import time
    sys.path.insert(0, os.path.join(ROOT, "agentic", "dev", "agenttests"))
    from editor import Editor  # noqa: E402
    ed = Editor(sock)
    user = {"actor": "user", "origin": "words"}
    notes = []
    before = len(ed.ok("chat.messages", {"last": 5000}).get("messages", []))
    # 1. a refused command: a sentence from the instant layer
    ed.call("instant.run", {"text": "/trim 99", "origin": "slash"}, ctx=user)
    # 2. a tool that fails under a launcher, with a raw text the artist must never read
    ed.ok("agent.reset", {"chat": False, "failTools": ["ui.open_panel", "grade.options"]})
    ed.call("instant.run", {"command": "trim", "origin": "launcher"}, ctx=user)
    time.sleep(0.5)
    ed.ok("agent.reset", {"chat": False, "failTools": []})
    # 3. the assistant is not available (an installation problem): the message is kept, the sentence is plain
    ed.ok("chat.agent_status", {"connected": False, "problem": "claude program not found (setting agentic/claude); socket /tmp/x.sock not open"})
    ed.call("chat.send", {"text": "make it shorter"})
    time.sleep(0.5)
    ed.ok("chat.agent_status", {"connected": True, "problem": ""})
    # 4. the editor agent cannot start (a missing program): the task card says it in film words, raw in Details
    ed.ok("agent.reset", {"chat": False, "editorProgram": "/usr/bin/false"})
    r = ed.call("task.start", {"brief": "words probe: tighten the picnic", "mode": "edit"}, ctx={"actor": "agent", "role": "chat", "origin": "words"})
    for _ in range(40):
        time.sleep(0.5)
        tasks = (ed.ok("task.list", {}) or {}).get("tasks", [])
        if tasks and tasks[-1].get("state") not in ("running", "queued"):
            break
    notes.append("task.start: %s" % (r.get("ok"),))
    ed.ok("agent.reset", {"chat": False, "editorProgram": ""})
    # 5. footage that cannot be read: a damaged file next to a good one (synthetic, in the scratch folder)
    if out_dir:
        d = os.path.join(out_dir, "damaged")
        os.makedirs(d, exist_ok=True)
        bad = os.path.join(d, "C9999.MP4")
        with open(bad, "wb") as f:
            f.write(b"\x00\x00\x00\x18ftypmp42" + os.urandom(4096))
        lib = os.path.join(out_dir, "damaged-lib")
        r = ed.call("library.ingest", {"paths": [bad], "library": lib}, ctx=user)
        notes.append("ingest: %s" % (r.get("ok"),))
        for _ in range(120):
            time.sleep(1)
            st = ed.ok("chat.messages", {"last": 5000}).get("messages", [])
            ing = [m for m in st if m.get("card") == "ingest"]
            if ing and (ing[-1].get("payload") or {}).get("phase") in ("done", "failed", "cancelled"):
                break
    msgs = ed.ok("chat.messages", {"last": 5000}).get("messages", [])[before:]
    return msgs, notes


def old_names(sock):
    """A film made before the film words ("String-out – X", "X (proposal: …)") is renamed when it opens (rule 7: words
    fixed at the source). Returns the cut names after a save and a reopen, checked like every other string."""
    import time
    sys.path.insert(0, os.path.join(ROOT, "agentic", "dev", "agenttests"))
    from editor import Editor  # noqa: E402
    ed = Editor(sock)
    ed.ok("sequence.create", {"name": "String-out \u2013 Old shoot", "videoTracks": 1, "audioTracks": 1})
    ed.ok("sequence.create", {"name": "String-out \u2013 Old shoot (proposal: make it shorter)", "videoTracks": 1, "audioTracks": 1})
    path = ed.ok("project.info", {}).get("path") or ed.ok("project.info", {}).get("url")
    ed.ok("project.save", {})
    ed.ok("project.open", {"path": path, "discard": True}, timeout=120)
    time.sleep(2.0)
    ed.ok("project.info", {})  # any call: the chat notices the new film and renames its old cut names
    time.sleep(0.5)
    names = [s.get("name", "") for s in ed.ok("sequence.list", {}).get("sequences", [])]
    want = {"Old shoot \u00b7 everything in order", "Old shoot \u00b7 everything in order \u00b7 version 2"}
    missing = want - set(names)
    return [("sequence.list(reopened)", n) for n in names], (["old cut names not renamed: %s (have %s)" % (sorted(missing), names)] if missing else [])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket")
    ap.add_argument("--out")
    ap.add_argument("--list", action="store_true", help="print every string checked")
    ap.add_argument("--provoke", action="store_true", help="with --socket: provoke each class of failure first (f)")
    ap.add_argument("--fixture", default="", help="folder of the agent suite's synthetic film (built when missing; default <out>/fixture)")
    ap.add_argument("--session", action="store_true", help="with --socket: clear the chat and run a scripted session first (costs a few cents)")
    a = ap.parse_args()
    strings = qml_strings() + cpp_strings()
    old_problems = []
    if a.socket and a.session:
        open_fixture(a.socket, a.fixture or os.path.join(a.out or ".", "fixture"))
        session(a.socket)
        got, problems = old_names(a.socket)
        strings += got
        old_problems = problems
    if a.socket and a.provoke:
        msgs, notes = provoke(a.socket, a.out)
        print("provoked: %s" % "; ".join(notes))
        for m in msgs:
            if m.get("kind") != "user":
                print("  %-8s %-10s %s" % (m.get("kind"), m.get("card") or "", (m.get("text") or (m.get("payload") or {}).get("error")
                                                                           or (m.get("payload") or {}).get("message") or (m.get("payload") or {}).get("summary") or "")[:150]))
    if a.socket:
        strings += live_strings(a.socket, a.out)
    bad = []
    for where, s in strings:
        m = NEVER.search(s)
        if a.list:
            print("%-60s %s" % (where, s))
        if m and not allowed(where, s):
            bad.append((where, m.group(0), s))
    print("words: %d strings checked, %d with a computer word" % (len(strings), len(bad)))
    for p in old_problems:
        print("  " + p)
        bad.append(("old_names", "", p))
    for where, w, s in bad:
        print("  %-58s [%s] %s" % (where, w, s[:140]))
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "words.json"), "w") as f:
            json.dump({"checked": len(strings), "bad": bad}, f, indent=1)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
