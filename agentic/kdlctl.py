#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Command-line client for the in-app automation server (src/agent/automationserver.*).

usage: kdlctl.py [--socket PATH] COMMAND [key=value ...] [JSON]
  kdlctl.py ping
  kdlctl.py windows
  kdlctl.py tree target=main depth=6 filter=Button
  kdlctl.py screenshot target=main path=/tmp/main.png
  kdlctl.py actions filter=render
  kdlctl.py trigger name=file_new
  kdlctl.py click target=123 x=10 y=10
  kdlctl.py drag target=timeline 'from=[300,120]' 'to=[500,120]'
  kdlctl.py qml 'expr=root.timeScale'
  kdlctl.py project
  kdlctl.py tools brief=true                      every tool (family.verb) with its effect; old names still work
  kdlctl.py call tool=chat.post 'args={"kind": "agent", "text": "hi"}' 'ctx={"actor": "agent", "taskId": "t1"}'
  kdlctl.py chat.load_fixture path=/abs/fixture.json
  kdlctl.py trace.tail n=20 type=undo.
Values are parsed as JSON when possible (numbers, true/false, lists), otherwise taken as strings.
The socket defaults to $KDENLIVE_AUTOMATION_SOCKET or /tmp/kdl-dev.sock. Results with a "text" field are printed as text.
"""
import json
import os
import socket
import sys


def call(sock_path, cmd, args, timeout=30.0):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(sock_path)
    req = {"id": 1, "cmd": cmd, "args": args}
    if os.environ.get("KDL_SOCKET_TOKEN"):  # only for the private (token-gated) socket; the developer socket needs none
        req["token"] = os.environ["KDL_SOCKET_TOKEN"]
    s.sendall((json.dumps(req) + "\n").encode())
    buf = b""
    while not buf.endswith(b"\n"):
        chunk = s.recv(1 << 16)
        if not chunk:
            break
        buf += chunk
    s.close()
    return json.loads(buf.decode())


def main(argv):
    sock_path = os.environ.get("KDENLIVE_AUTOMATION_SOCKET", "/tmp/kdl-dev.sock")
    if argv and argv[0] == "--socket":
        sock_path = argv[1]
        argv = argv[2:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, args = argv[0], {}
    for a in argv[1:]:
        if a.startswith("{"):
            args.update(json.loads(a))
            continue
        k, _, v = a.partition("=")
        try:
            args[k] = json.loads(v)
        except ValueError:
            args[k] = v
    try:
        res = call(sock_path, cmd, args)
    except (OSError, ValueError) as e:
        print("ERROR: cannot talk to %s: %s" % (sock_path, e), file=sys.stderr)
        return 2
    if not res.get("ok"):
        print("ERROR: " + str(res.get("error")), file=sys.stderr)
        return 1
    result = res.get("result", {})
    if isinstance(result, dict) and isinstance(result.get("text"), str):
        print(result["text"])
        extra = {k: v for k, v in result.items() if k != "text"}
        if extra:
            print("-- " + json.dumps(extra))
    else:
        print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
