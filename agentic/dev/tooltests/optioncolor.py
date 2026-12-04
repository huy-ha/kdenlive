#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The colour card opened by Adjust on a grade option shows exactly that option's picture.

  python3 agentic/dev/tooltests/optioncolor.py --socket /tmp/kdl-agentic-<instance>.sock --out /some/scratch/dir

A grade-options card with synthetic frames (gradients) and one grade PER SHOT (different exposures and balances, v1
and v2 dicts) is loaded; Adjust is pressed on every row in turn. For each colour card the grade every frame is drawn
with (frameGrades, the dicts handed to the grade service) must equal the option's grade of that shot: equal dicts bake
the same LUT, so the option cell and the colour card frame are the same picture. Then an edit (+4 temperature) must
move every shot by the same offset and keep each shot's own exposure. Exit code 0 when every check passed.
"""
import argparse
import json
import os
import socket
import sys
import time

FAILS = []


def raw(sock, cmd, args, timeout=60.0):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(sock)
    s.sendall((json.dumps({"id": 1, "cmd": cmd, "args": args}) + "\n").encode())
    buf = b""
    while not buf.endswith(b"\n"):
        chunk = s.recv(1 << 16)
        if not chunk:
            break
        buf += chunk
    s.close()
    return json.loads(buf.decode())


def check(cond, what):
    print(("  ok    " if cond else "  FAIL  ") + what)
    if not cond:
        FAILS.append(what)
    return cond


def frames(out):
    from PIL import Image
    paths = []
    for i, (a, b) in enumerate([((40, 60, 90), (200, 170, 140)), ((90, 80, 60), (230, 220, 200)), ((30, 30, 30), (120, 140, 90))]):
        p = os.path.join(out, 'grad%d.jpg' % i)
        im = Image.new('RGB', (320, 180))
        px = im.load()
        for x in range(320):
            t = x / 319.0
            c = tuple(int(a[k] + (b[k] - a[k]) * t) for k in range(3))
            for y in range(180):
                px[x, y] = c
        im.save(p, quality=92)
        paths.append(p)
    return paths


def fixture(out, seq="{00000000-0000-0000-0000-000000000000}"):
    fr = frames(out)
    clips = [{"id": "S%d" % i, "name": "S%d.MP4" % i, "frame": "file://" + p, "pixelAspect": 1, "clipIds": [100 + i]}
             for i, p in enumerate(fr)]
    base = {"S0": {"exposure": -3.2, "neutral": [-0.11, 0.1], "black": [0.03, 0.03, 0.03], "saturation": 1.06},
            "S1": {"exposure": -2.3, "neutral": [-0.15, 0.2], "black": [0.02, 0.02, 0.02], "saturation": 0.93},
            "S2": {"exposure": -1.1, "neutral": [0.05, -0.02], "saturation": 0.85}}
    opts = [{"id": "neutral", "letter": "A", "name": "Neutral technical", "kind": "technical", "grades": base}]
    v2 = {k: dict(g, version=2, look={"name": "filmic-soft", "strength": 1}) for k, g in base.items()}
    opts.append({"id": "look:x", "letter": "B", "name": "A look", "kind": "look", "grades": v2})
    ref = {k: dict(g, temp=3, highlights=-0.3) for k, g in v2.items()}
    opts.append({"id": "r1", "letter": "C", "name": "B refined", "kind": "look", "grades": ref})
    card = {"kind": "card", "id": "optcolor-go", "card": "grade-options",
            "payload": {"title": "Test - grade options", "scene": "test", "clips": clips, "options": opts,
                        "target": {"kind": "sequence", "id": seq}}}
    path = os.path.join(out, 'optioncolor-fixture.json')
    with open(path, 'w') as f:
        json.dump({"messages": [card]}, f)
    return path, opts, clips


def find(sock, filt):
    r = raw(sock, "qmltree", {"target": "name:chatView", "filter": filt, "depth": 60, "max": 4000})
    text = r.get("result", {}).get("text", "") if isinstance(r.get("result"), dict) else ""
    ids = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('#') and filt in line:
            ids.append(int(line[1:].split()[0]))
    return ids


def qml(sock, item, expr):
    r = raw(sock, "qml", {"target": "name:chatView", "item": item, "expr": expr})
    if not r.get("ok"):
        raise RuntimeError("qml failed: %s" % r.get("error"))
    res = r["result"]
    v = res.get("value", res) if isinstance(res, dict) else res
    return v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--socket', required=True)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    # the card targets the open document's sequence: a card whose sequence is not open is a read-only record (README 2.9)
    seqs = raw(a.socket, "call", {"tool": "sequence.list", "args": {}}).get("result", {}).get("sequences", [])
    path, opts, clips = fixture(a.out, *([seqs[0]["uuid"]] if seqs else []))
    r = raw(a.socket, "call", {"tool": "chat.load_fixture", "args": {"path": path}})
    check(r.get("ok"), "fixture loaded")
    time.sleep(1.5)
    go = find(a.socket, "GradeOptionsCard_QMLTYPE")
    if not check(len(go) == 1, "one grade-options card"):
        return 1
    for row, o in enumerate(opts):
        qml(a.socket, go[0], "adjust(%d), true" % row)
        time.sleep(1.0)
        # the conversation does not follow while the pointer rests on it (README 2.9, I / J): show the new card
        raw(a.socket, "qml", {"target": "name:chatView", "expr": "revealCard(msgAt(count - 1).id), true"})
        time.sleep(0.8)
        cc = find(a.socket, "ColorCard_QMLTYPE")
        if not check(len(cc) >= 1, "Adjust on %s opened a colour card" % o["letter"]):
            continue
        # the card of this option (the list recycles delegates, so the order of the tree is not the order of posting)
        mine = [c for c in cc if qml(a.socket, c, "String(payload.letter)") == o["letter"]]
        if not check(len(mine) >= 1, "%s: its colour card is shown" % o["letter"]):
            continue
        card = mine[-1]
        got = json.loads(qml(a.socket, card, "JSON.stringify(frameGrades)") or "null")
        want = [o["grades"][c["id"]] for c in clips]
        check(got is not None and len(got) == len(want), "%s: one grade per frame" % o["letter"])
        for i, (g, w) in enumerate(zip(got or [], want)):
            check(json.dumps(g, sort_keys=True) == json.dumps(w, sort_keys=True),
                  "%s frame %d drawn with the option's own grade of %s" % (o["letter"], i, clips[i]["id"]))
        big = json.loads(qml(a.socket, card, "JSON.stringify(frameGrade(frame))"))
        check(json.dumps(big, sort_keys=True) == json.dumps(want[0], sort_keys=True), "%s: the large frame too" % o["letter"])
        # an edit moves every shot by the same offset and keeps each shot's exposure
        qml(a.socket, card, "preview({temp: (grade.temp || 0) + 4}), true")
        got2 = json.loads(qml(a.socket, card, "JSON.stringify(frameGrades)"))
        for i, w in enumerate(want):
            check(abs(got2[i].get("temp", 0) - (w.get("temp", 0) + 4)) < 1e-9 and got2[i]["exposure"] == w["exposure"],
                  "%s frame %d: +4 temperature on its own grade" % (o["letter"], i))
    raw(a.socket, "call", {"tool": "chat.load_fixture", "args": {"path": path}})
    print("%d failure(s)" % len(FAILS))
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
