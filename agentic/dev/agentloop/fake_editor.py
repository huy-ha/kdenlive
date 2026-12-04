#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""A fake Kdenlive automation socket with five toy tools, for testing the agent runtime without the editor.

    python3 fake_editor.py --socket /tmp/x.sock [--log calls.jsonl] [--image out.png]

Protocol (same as src/agent/automationserver.cpp): one JSON object per line.
    {"id":1,"cmd":"tools","args":{"agent":true}} -> {"id":1,"ok":true,"result":{"tools":[{name,description,inputSchema}]}}
    {"id":2,"cmd":"call","args":{"tool":..,"args":{..},"ctx":{"actor":"agent","taskId":..,"proposalId":..}}}
                                                 -> {"id":2,"ok":true,"result":{...}}  or  {"ok":false,"error":"..."}
    {"id":3,"cmd":"cancel","args":{"taskId":..,"requestId":2}}   abort that task's in-flight work (util.wait stops)
(The older shape {"cmd":"call","name":..,"args":..,"context":..} is accepted too.)
Calls run concurrently (one thread each), as a cancel must be able to overtake a running call.
Every call and cancel is appended to the log (one JSON line) so tests can check what the agent did.
"""
import argparse
import json
import os
import socket
import struct
import threading
import time
import zlib

TOOLS = [
    {"name": "sequence.list", "description": "List the clips of the active sequence (index, name, duration in seconds).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "sequence.trim", "description": "Change the duration of one clip of the active sequence.",
     "inputSchema": {"type": "object", "properties": {"index": {"type": "integer"}, "seconds": {"type": "number"}},
                     "required": ["index", "seconds"]}},
    {"name": "grade.set", "description": "Set a grade parameter of a clip (temperature in kelvin offset, exposure in stops).",
     "inputSchema": {"type": "object", "properties": {"index": {"type": "integer"},
                                                       "param": {"type": "string", "enum": ["temperature", "exposure", "saturation"]},
                                                       "value": {"type": "number"}}, "required": ["index", "param", "value"]}},
    {"name": "monitor.frame", "description": "Show a frame of the active sequence as a picture.",
     "inputSchema": {"type": "object", "properties": {"seconds": {"type": "number"}}}},
    {"name": "util.wait", "description": "Wait the given number of seconds (simulates a long analysis).",
     "inputSchema": {"type": "object", "properties": {"seconds": {"type": "number"}}, "required": ["seconds"]}},
    {"name": "ui.debug_dump", "description": "Hidden from the agent.", "agent": False,
     "inputSchema": {"type": "object", "properties": {}}},
]

STATE = {"clips": [{"name": "beach_wide", "duration": 6.0}, {"name": "beach_close", "duration": 4.0},
                   {"name": "sunset", "duration": 8.0}], "grades": {}}


def png(path, w=256, h=160):
    """Synthetic test card: left half solid red, right half solid blue, a white bar at the bottom."""
    rows = []
    for y in range(h):
        row = bytearray([0])
        for x in range(w):
            if y > h * 0.8:
                row += b"\xff\xff\xff"
            elif x < w // 2:
                row += b"\xdc\x14\x14"
            else:
                row += b"\x14\x28\xdc"
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


CANCELLED = {}  # taskId -> threading.Event
LOCK = threading.Lock()


def cancel_event(task):
    with LOCK:
        return CANCELLED.setdefault(task or "", threading.Event())


def call(name, args, image_path, task=""):
    if name == "sequence.list":
        return {"text": "\n".join(f"{i}: {c['name']} {c['duration']:.1f}s" for i, c in enumerate(STATE["clips"]))}
    if name == "sequence.trim":
        i = int(args["index"])
        if not 0 <= i < len(STATE["clips"]):
            return {"text": f"no clip {i}", "isError": True}
        STATE["clips"][i]["duration"] = float(args["seconds"])
        return {"text": f"clip {i} now {float(args['seconds']):.1f}s"}
    if name == "grade.set":
        STATE["grades"].setdefault(int(args["index"]), {})[args["param"]] = args["value"]
        return {"text": "ok", "grade": STATE["grades"][int(args["index"])]}
    if name == "monitor.frame":
        # the automation server's screenshot convention: a top-level "path" to a picture (the bridge shows it as an image);
        # the "images" array convention is covered by the bridge hand test
        if args.get("as_array"):  # used by the bridge hand test only
            return {"text": "frame at %.1fs" % float(args.get("seconds", 0)), "images": [{"path": image_path, "caption": "test card"}]}
        return {"text": "frame at %.1fs" % float(args.get("seconds", 0)), "path": image_path, "caption": "test card"}
    if name == "util.wait":
        ev = cancel_event(task)
        ev.clear()
        if ev.wait(float(args["seconds"])):
            return {"text": "cancelled", "isError": True}
        return {"text": "waited"}
    raise KeyError(f"unknown tool {name}")


def log(log_path, entry):
    if log_path:
        with LOCK, open(log_path, "a") as f:
            f.write(json.dumps(entry) + "\n")


def serve(conn, log_path, image_path):
    buf = b""
    wlock = threading.Lock()

    def reply(resp):
        with wlock:
            try:
                conn.sendall(json.dumps(resp).encode() + b"\n")
            except OSError:
                pass

    def run_call(req):
        resp = {"id": req.get("id")}
        a = req.get("args") or {}
        if "tool" in a:  # automationserver.cpp shape
            name, args, ctx = a["tool"], a.get("args") or {}, a.get("ctx") or {}
        else:
            name, args, ctx = req.get("name"), a, req.get("context") or {}
        t0 = time.time()
        try:
            resp.update(ok=True, result=call(name, args, image_path, ctx.get("taskId", "")))
        except Exception as e:  # noqa: BLE001 - reported to the client
            resp.update(ok=False, error=str(e))
        log(log_path, {"t": t0, "ms": round((time.time() - t0) * 1000, 1), "name": name, "args": args, "context": ctx})
        reply(resp)

    with conn:
        while True:
            try:
                data = conn.recv(65536)
            except OSError:
                return
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if not line.strip():
                    continue
                req = json.loads(line)
                cmd = req.get("cmd")
                if cmd == "call":
                    threading.Thread(target=run_call, args=(req,), daemon=True).start()
                elif cmd == "tools":
                    reply({"id": req.get("id"), "ok": True, "result": {"tools": TOOLS}})
                elif cmd == "cancel":
                    a = req.get("args") or {}
                    cancel_event(a.get("taskId")).set()
                    log(log_path, {"t": time.time(), "cancel": a})
                    reply({"id": req.get("id"), "ok": True, "result": {"cancelled": True}})
                elif cmd == "ping":
                    reply({"id": req.get("id"), "ok": True, "result": {"pong": True}})
                else:
                    reply({"id": req.get("id"), "ok": False, "error": f"unknown command {cmd}"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    ap.add_argument("--log")
    ap.add_argument("--image", default=None)
    a = ap.parse_args()
    image = a.image or os.path.splitext(a.socket)[0] + "-card.png"
    png(image)
    if os.path.exists(a.socket):
        os.unlink(a.socket)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(a.socket)
    s.listen(8)
    print("listening", a.socket, flush=True)
    while True:
        conn, _ = s.accept()
        threading.Thread(target=serve, args=(conn, a.log, image), daemon=True).start()


if __name__ == "__main__":
    main()
