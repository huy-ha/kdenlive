#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""A scripted stand-in for the editor agent ("claude -p --input-format stream-json ..."), for the regression suite.

The runtime starts it instead of Claude Code when KDL_DEEP_STANDIN=<this file> is set in the editor's environment. It
speaks the same stream-json protocol (system init, streamed text, tool_use / tool_result, replayed user messages,
result, control_request interrupt) and makes REAL tool calls through the editor's private socket with the token of
the editor agent (read from the --mcp-config file the runtime writes), so routing into proposals and the tool-layer
refusals are exercised for real. It costs nothing and is deterministic.

Behaviour (per task message):
  progress lines over KDL_STANDIN_SECONDS (default 20) seconds: reads the sequence, "looks" at it, and in mode edit trims
  the first clip's end by 6 frames (routed into a proposal by the editor), in mode options asks for grade options
  (a no-op stand-in step), in mode check only reads; then a three-sentence summary and a result.
  A user message written while it works (a steer) is echoed at the next step and mentioned in the summary.
  An interrupt ends the turn at once with error_during_execution.
Markers in the artist's words, or in the file named by KDL_STANDIN_CONTROL, change it (probes):
  [standin:fail]   ends with an error result (subtype error_max_budget_usd)
  [standin:crash]  exits with code 3 half-way (no result)
  [standin:look]   tries grade.set with a look on clip 1 (the editor must refuse it)
  [standin:gain]   sets a gain on clip 1's audio (the editor must route it into the proposal)
  [standin:forbidden] tries task.start, history.undo_task and grade.apply_option (all must be refused)
  [standin:slow]   doubles the duration
  [standin:normalize] FIRST edit is audio.normalize (must open the proposal, never touch the original), then tries
                   audio.normalize_document and audio.normalize scope document (both must be refused)
"""
import json
import os
import socket
import sys
import threading
import time
import uuid

ARGS = sys.argv[1:]
MODEL = ARGS[ARGS.index("--model") + 1] if "--model" in ARGS else "standin"
LOCK = threading.Lock()


def out(obj):
    with LOCK:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def mcp_env():
    try:
        path = ARGS[ARGS.index("--mcp-config") + 1]
        cfg = json.load(open(path))
        return next(iter(cfg["mcpServers"].values()))["env"]
    except Exception:
        return {}


ENV = mcp_env()


def ctx():
    c = {}
    try:
        c = json.load(open(ENV.get("KDL_AGENT_CONTEXT", "")))
    except Exception:
        pass
    return {"actor": "agent", "taskId": c.get("taskId", ENV.get("KDL_AGENT_TASK_ID", "")), "proposalId": c.get("proposalId", ""), "origin": "mcp"}


def call(tool, args):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(60)
    try:
        s.connect(ENV["KDL_AGENT_SOCKET"])
        req = {"id": 1, "cmd": "call", "token": ENV.get("KDL_AGENT_TOKEN", ""), "args": {"tool": tool, "args": args, "ctx": ctx()}}
        s.sendall((json.dumps(req) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(1 << 16)
            if not chunk:
                break
            buf += chunk
        r = json.loads(buf.decode() or "{}")
        return bool(r.get("ok")), r.get("result") if r.get("ok") else r.get("error")
    except Exception as e:  # noqa
        return False, "stand-in could not reach the editor: %s" % e
    finally:
        s.close()


class Task:
    def __init__(self):
        self.steers = []
        self.pending_echo = []
        self.interrupted = threading.Event()
        self.running = False


T = Task()
INIT_SENT = [False]
SESSION = str(uuid.uuid4())


def text_block(text):
    out({"type": "stream_event", "event": {"type": "message_start", "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": 0}}}})
    out({"type": "stream_event", "event": {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}})
    for i in range(0, len(text), 40):
        out({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text[i:i + 40]}}})
    out({"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}})
    out({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})


def tool(name, args, real=True):
    tid = "toolu_" + uuid.uuid4().hex[:16]
    mname = "mcp__kdenlive__" + name.replace(".", "_")
    out({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": mname, "input": args}]}})
    ok, res = call(name, args) if real else (True, {"note": "stand-in step"})
    text = json.dumps(res)[:2000] if ok else str(res)
    out({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "is_error": not ok,
                                                                 "content": [{"type": "text", "text": text}]}]}})
    return ok, res


def boundary():
    # messages written while we work are taken here (echoed), as Claude Code does at a tool boundary
    while T.pending_echo:
        m = T.pending_echo.pop(0)
        out({"type": "user", "message": m["message"], "isReplay": True})
        T.steers.append(user_text(m))


def user_text(m):
    c = m.get("message", {}).get("content", "")
    if isinstance(c, str):
        return c
    return " ".join(b.get("text", "") for b in c if b.get("type") == "text")


def result(ok=True, subtype="success", text=""):
    out({"type": "result", "subtype": subtype, "is_error": not ok, "result": text, "total_cost_usd": 0.0, "num_turns": 3,
         "duration_ms": 1, "duration_api_ms": 1, "usage": {"input_tokens": 0, "output_tokens": 0},
         "modelUsage": {MODEL: {"inputTokens": 0, "outputTokens": 0, "costUSD": 0.0}}})


def run(first):
    T.running = True
    T.steers = []
    words = user_text(first)
    # tests can add markers for the next task through a control file (KDL_STANDIN_CONTROL), without changing the artist's words
    ctl = os.environ.get("KDL_STANDIN_CONTROL", "")
    if ctl and os.path.exists(ctl):
        try:
            words += " " + open(ctl).read()
        except OSError:
            pass
    mode = "edit"
    for m in ("options", "check", "setup"):
        if "mode %s]" % m in words:
            mode = m
    seconds = float(os.environ.get("KDL_STANDIN_SECONDS", "20")) * (2 if "[standin:slow]" in words else 1)
    step = seconds / 6.0

    def wait():
        end = time.time() + step
        while time.time() < end:
            if T.interrupted.is_set():
                return False
            time.sleep(0.05)
        boundary()
        return not T.interrupted.is_set()

    def stop_if_interrupted():
        if T.interrupted.is_set():
            result(False, "error_during_execution", "")
            T.running = False
            return True
        return False

    ok, seq = tool("sequence.get", {})
    clips = [c for c in (seq.get("clips", []) if ok and isinstance(seq, dict) else []) if str(c.get("track", "")).startswith("V")]
    if not wait() or stop_if_interrupted():
        return stop_if_interrupted()
    tool("monitor.contact_sheet", {"at": "middles"}, real=False)
    if not wait():
        return stop_if_interrupted()
    if "[standin:crash]" in words:
        sys.stdout.flush()
        os._exit(3)
    did = []
    if "[standin:normalize]" in words:
        ok, res = tool("audio.normalize", {})
        did.append("normalised the sound" if ok else "could not normalise: %s" % res)
        for name, args in (("audio.normalize_document", {}), ("audio.normalize", {"scope": "document"})):
            ok, res = tool(name, args)
            did.append("%s%s %s" % (name, " (document)" if args else "", "ran" if ok else "was refused"))
    if "[standin:look]" in words and clips:
        ok, res = tool("grade.set", {"clipId": clips[0]["id"], "grade": {"look": {"name": "teal-orange"}}})
        did.append("tried a look: " + ("applied" if ok else "refused"))
    if mode == "edit" and clips:
        ok, res = tool("sequence.trim", {"clipId": clips[0]["id"], "edge": "out", "by": -6, "mode": "ripple"})
        did.append("ended the first shot a moment earlier" if ok else "could not trim: %s" % res)
    if "[standin:gain]" in words and clips:
        ok, res = tool("audio.set_gain", {"clipId": clips[0]["id"], "db": -2})
        did.append("lowered the first shot's sound a little" if ok else "could not change the gain: %s" % res)
    if "[standin:forbidden]" in words:
        for name, args in (("task.start", {"brief": "x"}), ("history.undo_task", {}), ("grade.apply_option", {"option": 1})):
            ok, res = tool(name, args)
            did.append("%s %s" % (name, "ran" if ok else "was refused"))
    if mode == "options":
        tool("grade.options", {}, real=False)
        did.append("prepared options to choose from")
    if not wait():
        return stop_if_interrupted()
    tool("sequence.get", {})
    for _ in range(3):
        if not wait():
            return stop_if_interrupted()
    boundary()
    if "[standin:fail]" in words:
        result(False, "error_max_budget_usd", "")
        T.running = False
        return
    summary = "In a new version, I %s." % (" and ".join(did) or "looked through the cut")
    if T.steers:
        summary += " I also took your note into account: %s." % T.steers[-1].replace("[The artist adds, while you work:]", "").strip()[:80]
    summary += " Have a look; your cut stays as it is until you keep it."  # words: the scripted stand-in speaks film too
    text_block(summary)
    result(True, "success", summary)
    T.running = False


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("type") == "control_request":
            out({"type": "control_response", "response": {"subtype": "success", "request_id": m.get("request_id")}})
            if m.get("request", {}).get("subtype") == "interrupt" and T.running:
                T.interrupted.set()
            continue
        if m.get("type") != "user":
            continue
        if not INIT_SENT[0]:
            INIT_SENT[0] = True
            out({"type": "system", "subtype": "init", "session_id": SESSION, "model": MODEL, "tools": [],
                 "mcp_servers": [{"name": "kdenlive", "status": "connected"}]})
        if T.running:
            T.pending_echo.append(m)
            continue
        out({"type": "user", "message": m["message"], "isReplay": True})
        T.interrupted.clear()
        threading.Thread(target=run, args=(m,), daemon=True).start()


if __name__ == "__main__":
    main()
