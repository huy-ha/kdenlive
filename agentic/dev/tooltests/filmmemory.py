#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[filmmemory] The film memory (src/agent/README.md section 21), against a running developer instance:

  KDL_BUILD=... KDL_INSTANCE=filmmemory [KDL_DEEP_STANDIN=... KDL_STANDIN_SECONDS=20 KDL_STANDIN_CONTROL=...] \
      KDL_CHAT_MODEL=claude-sonnet-5-5 KDL_EDITOR_MODEL=claude-opus-5-5 agentic/run-dev.sh start
  python3 agentic/dev/tooltests/filmmemory.py --socket /tmp/kdl-flow-filmmemory.sock --out DIR [--restart] [--ask] [--shots]

1. two synthetic films (their own folders); each keeps its memory WITH the film (<folder>/film-memory.json), the
   preferences in one global file; both plain JSON with schema and version;
2. a scripted session: the artist states preferences (no grain, fast encode, whole shots with the camera's sound), names
   a shoot, tries two looks with verdicts, chooses one (the artist's grade.set-equivalent hook: memory.note look inUse),
   decides, leaves a question open, measures an export speed; things are made (synthetic files: two exports of the same
   shot, the first replaced by the second; two samples);
3. tools honour the preferences: memory.honour drops the grain of a look with grain; looks.filtergraph() of the colour
   engine (with the same preference file) has no grain; memory.read gives the export defaults;
4. correct and forget; the digest is bounded (1600 characters with 200 entries), most relevant first (preferences
   before facts), and never mixes the other film's lines; memory.carry brings one look over on request;
5. made things: memory.made lists sizes and the replaced one; memory.tidy dryRun moves nothing; tidy superseded moves
   only the replaced export to the Trash and says what it freed; a sample changed since it was made is left alone;
   memory.space warns in one line for a task that would not fit;
6. --restart: stops and starts the instance with the same environment (agentic/run-dev.sh), reopens film A: the memory
   is still there and the digest has the answers to "use the look we chose for the baby clips", "export it like last
   time", "what did we decide about the grain?";
7. --ask: a NEW chat (agent.reset cold, history hidden) is asked the three questions; the chat agent's input carries the
   <film_memory> digest (hard check) and its replies / briefs use it (reported; gated with --gate-answers);
8. --shots: the memory card (memory.show) in the window.
Synthetic data only. Exit code 0 when every check passed.
"""
import argparse
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from scenario import Editor, check, FAILS  # noqa: E402

ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
AUTOEDIT = os.path.join(ROOT, "agentic", "autoedit")
USER = {"actor": "user", "origin": "filmmemory"}
AGENT = {"actor": "agent", "origin": "filmmemory"}


def _venv_python():
    """the repo's usual discovery (as agentic/run-dev.sh): the _venv next to the worktree, else this interpreter"""
    cand = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "..", "_venv", "bin", "python"))
    return cand if os.access(cand, os.X_OK) else sys.executable


def blob(path, kb):
    with open(path, "wb") as f:
        f.write(os.urandom(kb * 1024))
    return path


def set_film(ed, fid, title, folder):
    ed.ok("chat.set_library", {"id": fid, "name": title, "title": title, "path": folder, "root": folder})
    time.sleep(0.3)


def note(ed, **kw):
    return ed.ok("memory.note", kw, ctx=AGENT)["entry"]


def session(ed, out):
    A = os.path.join(out, "film-a")
    B = os.path.join(out, "film-b")
    os.makedirs(A, exist_ok=True)
    os.makedirs(B, exist_ok=True)
    print("1. stores")
    set_film(ed, "memtest-b", "Test film B", B)
    for i in range(200):  # a long memory for the bound
        note(ed, kind="fact", topic="speed", text="test export speed sample %d at 4.2x real time" % i, value=4.2, unit="x")
    note(ed, kind="look", look="night-teal", shoot="city walk", verdict="too cold", text="Night teal")
    set_film(ed, "memtest-a", "Test film A", A)
    print("2. a scripted session")
    p1 = ed.ok("memory.note", {"kind": "preference", "key": "grain", "value": False, "words": "can you remove the added film grain entirely"}, ctx=AGENT)
    check(p1["line"].startswith("Noted:") and "grain" in p1["line"].lower(), "a stated preference is noted with one line (%s)" % p1["line"])
    note(ed, kind="preference", key="encode", value="fast", words="fast encode looks very very similar to me", text="Fast encode is fine")
    note(ed, kind="preference", key="export_scope", value="whole", text="Exports are whole shots")
    note(ed, kind="preference", key="sound", value="untouched", text="The camera's sound stays untouched")
    note(ed, kind="shoot", shoot="baby clips", text="the baby clips: warm and fuzzy and soft", cameras=["test camera"], formats=["test 10-bit"])
    note(ed, kind="look", look="honey", shoot="baby clips", version="1", verdict="i like honey")
    chosen = note(ed, kind="look", look="photo recipe soft glow", shoot="baby clips", version="2", verdict="i like photo recipe with soft glow")
    ed.ok("memory.note", {"kind": "look", "look": "photo recipe soft glow", "shoot": "baby clips", "version": "2", "inUse": True}, ctx=USER)
    note(ed, kind="decision", text="no added grain on any shot", why="the artist asked to remove it from all shots")
    q = note(ed, kind="open", text="which look for the picnic", options=["golden", "pastel"])
    note(ed, kind="base", shoot="baby clips", text="white balance held steady per shot", why="both shot in auto white balance")
    note(ed, kind="fact", topic="speed", text="export of the photo recipe look runs at 5x real time", value=5, unit="x", look="photo recipe soft glow")
    MADE = os.path.join(A, "made")
    os.makedirs(MADE, exist_ok=True)
    e1 = blob(os.path.join(MADE, "export-shot1-v1.bin"), 600)
    e2 = blob(os.path.join(MADE, "export-shot1-v2.bin"), 500)
    s1 = blob(os.path.join(MADE, "sample-1.bin"), 100)
    s2 = blob(os.path.join(MADE, "sample-2.bin"), 100)
    m1 = note(ed, kind="made", what="export", path=e1, subject="shot 1", look="honey", settings={"encode": "fast"}, checks=["length", "sound"])
    m2 = note(ed, kind="made", what="export", path=e2, subject="shot 1", look="photo recipe soft glow", settings={"encode": "fast", "scope": "whole"}, checks=["length", "sound"])
    note(ed, kind="made", what="sample", path=s1, subject="frame 1")
    note(ed, kind="made", what="sample", path=s2, subject="frame 2")
    r = ed.ok("memory.read", {})
    check(any(x["id"] == m1["id"] and x.get("supersededBy") == m2["id"] for x in r["made"]), "the newer export of the same shot replaces the older one")
    looks = {x["look"]: x for x in r["look"]}
    check(looks["photo recipe soft glow"].get("inUse") is True and looks["photo recipe soft glow"].get("verdict", "").startswith("i like photo"),
          "the chosen look is in use and keeps the artist's verdict")
    check(not any(x["id"] == chosen["id"] for x in r["look"]), "noting the same look again keeps one line")
    dg = ed.ok("memory.digest", {})
    fs, ast = dg["filmStore"], dg["artistStore"]
    check(fs == os.path.join(os.path.realpath(A), "film-memory.json") or fs == os.path.join(A, "film-memory.json"), "the film's memory is kept with the film (%s)" % fs)
    fj = json.load(open(fs))
    aj = json.load(open(ast))
    check(fj.get("schema") == "dailies.film-memory" and fj.get("version") == 1, "the film store has its schema and version")
    check(aj.get("schema") == "dailies.artist-memory" and aj.get("version") == 1 and all(e["kind"] == "preference" for e in aj["entries"]),
          "the preferences are global, with their schema, and hold only preferences")
    check(all(e.get("at") for e in aj["entries"]) and any(e.get("words") == "can you remove the added film grain entirely" for e in aj["entries"]),
          "each preference keeps where it came from (date and the artist's words)")

    print("3. preferences honoured by the tools")
    look = json.load(open(os.path.join(AUTOEDIT, "looks", "filmic-soft.json")))
    h = ed.ok("memory.honour", {"look": look})
    check("grain" in h["changed"] and "grain" not in (h["look"].get("spatial") or {}), "memory.honour drops the grain of a look with grain")
    check(h["exportDefaults"] == {"encode": "fast", "export_scope": "whole", "sound": "untouched"}, "the export defaults come from the preferences (%s)" % h["exportDefaults"])
    py = os.environ.get("KDL_GRADE_PYTHON") or os.environ.get("KDL_PYTHON") or _venv_python()
    code = ("import json,looks; l=json.load(open('looks/filmic-soft.json')); g=looks.filtergraph(l,1920,1080); print('noise' in g or 'grainmerge' in g)")
    with_pref = subprocess.run([py, "-c", code], cwd=AUTOEDIT, env=dict(os.environ, KDL_ARTIST_MEMORY=ast), capture_output=True, text=True).stdout.strip()
    without = subprocess.run([py, "-c", code], cwd=AUTOEDIT, env=dict(os.environ, KDL_ARTIST_MEMORY="/nonexistent"), capture_output=True, text=True).stdout.strip()
    check(with_pref == "False" and without == "True", "the colour engine renders the look without grain only when the artist said so (%s / %s)" % (with_pref, without))

    print("4. correct, forget, digest, films, carry")
    c = ed.ok("memory.correct", {"id": q["id"], "options": ["golden", "pastel", "natural"]}, ctx=USER)
    check(c["entry"]["options"] == ["golden", "pastel", "natural"] and c["entry"].get("corrected"), "Change corrects a line")
    tmp = note(ed, kind="decision", text="a decision to forget")
    ed.ok("memory.forget", {"id": tmp["id"]}, ctx=USER)
    check(not any(x["id"] == tmp["id"] for x in ed.ok("memory.read", {"about": "decision"})["decision"]), "Forget removes a line")
    d = ed.ok("memory.digest", {"maxChars": 1600})["digest"]
    db = ed.ok("memory.digest", {"film": "memtest-b", "maxChars": 1600})["digest"]
    check(len(d) <= 1600 and len(db) <= 1600, "the digest is bounded (%d and %d characters; film B has 201 entries)" % (len(d), len(db)))
    check("more: memory.read" in db, "a digest that does not fit says how many lines were left out")
    check(db.find("grain") != -1 and db.find("grain") < db.find("speed sample"), "preferences come before measured facts")
    check("night teal" not in d.lower() and "honey" not in db.lower() and "speed sample" not in d, "a digest never mixes the other film's lines")
    for needle in ["photo recipe soft glow", "i like photo recipe", "grain", "Fast encode", "whole", "export-shot1-v2.bin", "picnic"]:
        check(needle.lower() in d.lower(), "film A's digest has \"%s\"" % needle)
    check("export-shot1-v1.bin" not in d, "a replaced export is not in the digest")
    films = ed.ok("memory.films", {})["films"]
    ids = [f.get("id") for f in films]
    check("memtest-a" in ids and "memtest-b" in ids, "memory.films lists both films (%s)" % ids)
    fa = next(f for f in films if f.get("id") == "memtest-a")
    check("photo recipe soft glow" in fa.get("memory", ""), "a film's line names its look in use (%s)" % fa.get("memory"))
    bl = ed.ok("memory.read", {"film": "memtest-b", "about": "look"})["look"]
    cr = ed.ok("memory.carry", {"from": "memtest-b", "id": bl[0]["id"]}, ctx=AGENT)
    check(cr["entry"].get("carriedFrom", {}).get("film") == "memtest-b" and "night teal" in ed.ok("memory.digest", {})["digest"].lower(),
          "memory.carry brings one look from the other film, marked where it came from")

    print("5. made things")
    made = ed.ok("memory.made", {})
    check(abs(made["supersededBytes"] - 600 * 1024) < 1 and len(made["made"]) == 4, "memory.made: four things, the replaced one's size (%s)" % made["line"])
    dry = ed.ok("memory.tidy", {"superseded": True, "dryRun": True}, ctx=USER)
    check(os.path.exists(e1) and len(dry["removed"]) == 1, "a dry run moves nothing")
    blob(s2, 120)  # the artist changed sample 2 since it was made
    t = ed.ok("memory.tidy", {"superseded": True}, ctx=USER)
    check(not os.path.exists(e1) and os.path.exists(e2) and os.path.exists(s1) and abs(t["freedBytes"] - 600 * 1024) < 1,
          "tidy of the replaced things moves only the old export to the Trash (%s)" % t["line"])
    check("Trash" in t["line"] and "freed" in t["line"], "it says where they went and what it freed")
    t2 = ed.ok("memory.tidy", {"what": "samples"}, ctx=USER)
    check(not os.path.exists(s1) and os.path.exists(s2) and len(t2["kept"]) == 1 and "changed" in t2["kept"][0]["why"],
          "a sample changed since it was made is left alone (%s)" % t2["line"])
    foot = blob(os.path.join(A, "not-made.bin"), 10)
    r = ed.call("memory.tidy", {"ids": ["f99999"]}, ctx=USER)
    check(r.get("ok") and not r["result"]["removed"] and os.path.exists(foot), "nothing the editor did not record is ever removed")
    print("5b. the film's own files are never something made")
    proj = os.path.join(A, "film.kdenlive")
    with open(proj, "w") as f:
        f.write("<mlt/>")
    lib = os.path.join(A, "library.json")
    if not os.path.exists(lib):
        with open(lib, "w") as f:
            f.write('{"clips": []}')
    loose = blob(os.path.join(A, "loose.bin"), 1)
    inmade_proj = os.path.join(MADE, "copy.kdenlive")
    with open(inmade_proj, "w") as f:
        f.write("<mlt/>")
    for p, why in ((proj, "the project file"), (lib, "library.json"), (fs, "the film's memory"), (loose, "a file outside the made folder"),
                   (inmade_proj, "a project file even inside the made folder")):
        for ctx in (AGENT, USER):
            r = ed.call("memory.note", {"kind": "made", "what": "export", "path": p, "subject": "probe"}, ctx=ctx)
            check(not r.get("ok"), "recording %s as made is refused (%s)" % (why, ctx["actor"]))
    # an old record pointing at the project (written before this guard) is still never trashed
    st = json.load(open(fs))
    pst = os.stat(proj)
    st["entries"].append({"id": "f9000", "kind": "made", "what": "export", "path": os.path.realpath(proj), "bytes": pst.st_size,
                          "mtime": int(pst.st_mtime), "text": "export planted", "at": "2026-12-06T00:00:00"})
    with open(fs, "w") as f:
        json.dump(st, f)
    probe = ed.ok("memory.note", {"kind": "decision", "text": "reload probe"}, ctx=AGENT)["entry"]
    t3 = ed.ok("memory.tidy", {"ids": ["f9000"]}, ctx=USER)
    check(os.path.exists(proj) and os.path.exists(lib) and os.path.exists(fs) and not t3["removed"] and any(k["id"] == "f9000" for k in t3["kept"]),
          "tidy never moves the project, the library or the memory to the Trash (%s)" % t3["line"])
    for i in ("f9000", probe["id"]):
        ed.ok("memory.forget", {"id": i}, ctx=USER)
    tiny = blob(os.path.join(MADE, "tiny.bin"), 0)
    with open(tiny, "wb") as f:
        f.write(b"12345678")
    note(ed, kind="made", what="still", path=tiny, subject="tiny")
    t4 = ed.ok("memory.tidy", {"what": "still"}, ctx=USER)
    check("almost nothing" in t4["line"] and "1 KB" not in t4["line"], "a few bytes are not called 1 KB (%s)" % t4["line"])
    check(all("gone" not in x["line"] and "Trash" in x["line"] for x in t4["removed"]), "a removed line says it went to the Trash (%s)" % t4["removed"])
    for p in (proj, inmade_proj, loose):
        os.remove(p)
    sp = ed.ok("memory.space", {"bytes": 1e15})
    check(sp["fits"] is False and sp["warning"].startswith("This needs about") and sp["warning"].count(".") <= 3, "a task that would not fit gets ONE warning line (%s)" % sp["warning"])
    check(ed.ok("memory.space", {"bytes": 1000})["fits"] is True, "a small task fits without a warning")
    for p in (e1, s1, tiny):  # what the test put in the Trash: take it out again (small synthetic files)
        tp = os.path.expanduser("~/.Trash/" + os.path.basename(p))
        if os.path.exists(tp):
            os.remove(tp)
    return A, B


def restart(out):
    run = os.path.join(ROOT, "agentic", "run-dev.sh")
    subprocess.run([run, "stop"], check=False, capture_output=True)
    r = subprocess.run([run, "start"], capture_output=True, text=True)
    print("  " + r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "  (no output)")
    time.sleep(4)


def ask(ed, gate):
    print("7. a NEW chat asks")
    ed.ok("agent.reset", {"cold": True, "hideHistory": True, "chatModel": "", "editorModel": ""})
    ed.call("chat.clear", {})
    time.sleep(3)
    qs = [("use the look we chose for the baby clips", ["recipe", "glow"]),
          ("what did we decide about the grain?", ["grain"]),
          ("export it like last time", ["fast", "whole", "recipe", "glow", "same", "last"])]
    answers = []
    for i, (text, words) in enumerate(qs):
        mid = ed.ok("chat.send", {"text": text}, ctx={"actor": "user", "origin": "filmmemory"})["id"]
        m = {}
        for _ in range(120):
            m = ed.ok("agent.metrics", {"message": mid})
            if m.get("reply_complete") is not None or m.get("state") in ("failed",):
                break
            time.sleep(0.5)
        state = m.get("state") if isinstance(m.get("state"), str) else ""
        msgs = ed.ok("chat.messages", {}) if ed.call("chat.messages", {}).get("ok") else {}
        reply = ""
        for x in (msgs.get("messages") or [])[::-1]:
            if x.get("kind") == "agent":
                reply = x.get("text", "")
                break
        briefs = " ".join(str(t.get("args", {}).get("brief", "")) for t in (m.get("tools") or []) if isinstance(t, dict))
        if i == 0:
            check("<film_memory" in json.dumps(m), "the new chat's first message carries the film memory digest")
        said = (reply + " " + briefs).lower()
        hit = any(w in said for w in words)
        answers.append({"q": text, "reply": reply, "briefs": briefs, "hit": hit})
        print("  %s  \"%s\" -> %s %s" % ("ok  " if hit else "MISS", text, reply[:160], ("| brief: " + briefs[:160]) if briefs else ""))
        if gate:
            check(hit, "the answer to \"%s\" uses the memory" % text)
        ed.call("task.cancel", {}, ctx={"actor": "user"})
        time.sleep(1)
    return answers


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--restart", action="store_true")
    ap.add_argument("--ask", action="store_true")
    ap.add_argument("--gate-answers", action="store_true")
    ap.add_argument("--shots", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)
    A, B = session(ed, a.out)
    if a.restart:
        print("6. restart")
        restart(a.out)
        ed = Editor(a.socket)
        set_film(ed, "memtest-a", "Test film A", A)
        d = ed.ok("memory.digest", {})["digest"]
        for needle in ["photo recipe soft glow", "grain", "Fast encode", "export-shot1-v2.bin"]:
            check(needle.lower() in d.lower(), "after the restart the digest still has \"%s\"" % needle)
    answers = ask(ed, a.gate_answers) if a.ask else []
    if a.shots:
        print("8. the card")
        r = ed.ok("memory.show", {}, ctx={"actor": "agent"})
        time.sleep(1.5)
        msg = ed.ok("chat.message", {"id": r["cardId"]}) if ed.call("chat.message", {"id": r["cardId"]}).get("ok") else {}
        check(bool(r.get("cardId")), "memory.show posts the card")
        ed.ok("ui.screenshot", {"target": "main", "path": os.path.join(a.out, "memory-card.png")})
        ed.ok("ui.screenshot", {"target": "name:chatView", "path": os.path.join(a.out, "memory-card-chat.png")})
        _ = msg
    json.dump({"fails": FAILS, "answers": answers}, open(os.path.join(a.out, "filmmemory.json"), "w"), indent=1)
    print("\n%d failed" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
