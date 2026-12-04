# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""A small client of the editor's developer socket (KDENLIVE_AUTOMATION_SOCKET) for the agent tests."""
import json
import socket


class Editor:
    def __init__(self, sock):
        self.sock = sock

    def call(self, tool, args=None, ctx=None, timeout=180.0):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(self.sock)
        req = {"id": 1, "cmd": "call", "args": {"tool": tool, "args": args or {}, "ctx": ctx or {"actor": "automation", "origin": "agenttests"}}}
        s.sendall((json.dumps(req) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(1 << 20)
            if not chunk:
                break
            buf += chunk
        s.close()
        return json.loads(buf.decode())

    def ok(self, tool, args=None, ctx=None, timeout=180.0):
        r = self.call(tool, args, ctx, timeout)
        if not r.get("ok"):
            raise RuntimeError("%s failed: %s" % (tool, r.get("error")))
        return r["result"]
