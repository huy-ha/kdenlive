# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Fixtures for cards/IngestCard.qml and cards/SetupCard.qml.

    python3 make_fixtures.py                      # synthetic fixtures + pictures next to this file (committed)
    python3 make_fixtures.py --real LIBDIR EVENTS.jsonl OUTDIR
                                                  # the same states from a real ingest run (NEVER commit these)

It also holds the reference for the application side:
  fold(events, upto_t) -> the ingest card payload (C++ does the same fold, posting chat.updateCard patches)
  setup_payload(setup, library) -> the set-up card payload
Pictures here are generated (gradients with a label): no footage, no user paths.
"""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# ------------------------------------------------------------------------------------------ the ingest fold
STAGES = [  # id, label, event that counts one unit, per clip?
    ("probe", "Reading each shot", "probe", True),
    ("thumbnail", "Pictures", "thumbnail", True),
    ("groups", "Shoots and scenes", "groups", False),
    ("decode", "Frames for skimming", "strip", True),
    ("audio", "Sound levels", "audio", True),
    ("quality", "Exposure, focus, shake", "measure", True),
    ("vision", "What each shot shows", "vision", False),
    ("grade", "Natural look", "grade", True),
    ("plan", "Setting up", "plan", False),
]
TODAY_TOOLS = ["app.ping", "project.info", "project.undo_stack", "project.open", "project.new", "project.save",
               "library.import", "library.set_clip_property", "sequence.insert_clip", "sequence.add_effect", "monitor.seek",
               "ui.card", "chat.post", "chat.stream", "chat.messages", "chat.set_busy", "chat.set_library", "chat.set_status"]
TERMINAL = {"done": "done", "failed": "failed", "cancelled": "cancelled"}


def fold(events, upto_t=None, base="", name="Library"):
    """Reduce ingest events (INGEST.md) to the ingest card payload. Pure; cheap to redo on every event."""
    p = {"title": "Your footage", "phase": "running", "base": base, "library": {"name": name}, "t": 0, "files": 0,
         "stages": [], "clips": [], "facts": {}, "attention": [], "errors": [], "warnings": [], "failed": [], "missing": []}
    st = {s[0]: {"id": s[0], "label": s[1], "done": 0, "total": 0, "first_t": None, "last_t": None} for s in STAGES}
    clips, order = {}, []
    by_event = {s[2]: s[0] for s in STAGES}
    for e in events:
        if upto_t is not None and e.get("t", 0) > upto_t:
            break
        ev, t = e["event"], e.get("t", 0)
        p["t"] = round(t, 2)
        if ev == "start":
            p["files"] = e.get("files", 0)
            for s in STAGES:
                st[s[0]]["total"] = p["files"] if s[3] else 1
            p["cached"] = e.get("cached", 0)
        if ev in by_event:
            s = st[by_event[ev]]
            s["done"] += 1
            s["first_t"] = s["first_t"] if s["first_t"] is not None else round(t, 2)
            s["last_t"] = round(t, 2)
        c = e.get("clip")
        if ev == "probe":
            clips[c] = {"id": c, "name": "Shot %d" % (len(order) + 1), "file": e.get("name", c), "thumb": "", "aspect": 16 / 9, "duration": e.get("duration_s", 0),
                        "anamorphic": bool((e.get("anamorphic") or {}).get("is_anamorphic")),
                        "confidence": (e.get("anamorphic") or {}).get("confidence"), "flags": []}
            order.append(c)
            f = p["facts"]
            f.setdefault("cameras", [])
            if e.get("camera") and e["camera"] not in f["cameras"]:
                f["cameras"].append(e["camera"])
            f.setdefault("log_formats", {})
            lg = e.get("log") or "unknown"
            f["log_formats"][lg] = f["log_formats"].get(lg, 0) + 1
            f["duration_s"] = round(f.get("duration_s", 0) + e.get("duration_s", 0), 3)
            f["format"] = "%d×%d %sp" % (e.get("width", 0), e.get("height", 0), e.get("fps"))
            a = e.get("anamorphic") or {}
            if a.get("is_anamorphic"):
                an = f.setdefault("anamorphic", {"clips": 0, "confidence": 1.0, "squeeze": a.get("squeeze")})
                an["clips"] += 1
                an["confidence"] = min(an["confidence"], a.get("confidence") or 0)
        elif ev == "strip" and c in clips and e.get("path"):
            clips[c]["strip"] = {"path": e["path"], "count": e.get("count", 1), "rows": e.get("rows", 1)}
        elif ev == "thumbnail" and c in clips:
            clips[c]["thumb"] = e["path"]
            clips[c]["aspect"] = round(e["w"] / max(1, e["h"]), 4)
        elif ev == "groups":
            p["facts"]["shoots"] = [{"id": s["id"], "title": s["title"], "clips": len(s["clips"]), "scenes": len(s.get("scenes", []))}
                                    for s in e["shoots"]]
            for s in e["shoots"]:
                for cid in s["clips"]:
                    if cid in clips:
                        clips[cid]["shoot"] = s["id"]
        elif ev == "titles-changed":
            for ch in e.get("shoots", []):
                for s in p["facts"].get("shoots", []):
                    if s["id"] == ch["id"]:
                        s["title"], s["was"] = ch["new"], ch["old"]
        elif ev == "vision":
            p["facts"]["faces"], p["facts"]["animals"] = e.get("faces"), e.get("animals")
        elif ev == "tags":
            p["tags"] = e.get("collections", [])
        elif ev == "summary":
            p["attention"] = [{"clip": a["clip"], "flags": a["flags"]} for a in e.get("needs_attention", [])]
            for a in p["attention"]:
                if a["clip"] in clips:
                    clips[a["clip"]]["flags"] = a["flags"]
            p["failed"] = [dict(x, file=x.get("name", ""), name="A shot that can't be played", details=x.get("reason", "")) for x in e.get("failed", [])]
            p["missing"] = e.get("missing", [])
            p["facts"]["duration_s"] = e.get("duration_s", p["facts"].get("duration_s"))
        elif ev == "plan":
            p["documents"] = [{"id": d["id"], "file": d["file"], "profile": d["profile"], "sequences": len(d.get("sequences", []))}
                              for d in e.get("documents", [])]
        elif ev == "error":
            p["errors"].append({"clip": c, "stage": e.get("stage"), "message": "couldn't be looked at fully; it is still usable",
                                "details": e.get("message")})
        elif ev == "warning":
            p["warnings"].append({"path": os.path.basename(e.get("path", "")), "reason": e.get("reason")})
        if ev in TERMINAL:
            p["phase"] = TERMINAL[ev]
            p["seconds"] = e.get("seconds", t)
            if ev == "failed":
                p["message"] = e.get("message", "")
                p["reason"] = e.get("reason", "")
    # stages that never produce per-clip events once everything else is in
    for s in STAGES:
        if s[0] == "groups" and st["groups"]["done"]:
            st["groups"]["total"] = 1
    p["stages"] = [st[s[0]] for s in STAGES]
    p["clips"] = [clips[c] for c in sorted(order)]
    names = {c["id"]: c for c in p["clips"]}
    for a in p["attention"]:
        a["name"] = names.get(a["clip"], {}).get("name", a["clip"])
        a["thumb"] = names.get(a["clip"], {}).get("thumb", "")
    # damaged shots: one line per shot (failed and per-stage errors merged by shot, IL-10), plain words on the card,
    # the raw cause without paths in Details; never a tile, never counted as footage (IL-8)
    probed = set(clips)
    damaged, seen = [], set()
    for x in p["failed"]:
        cid = x.get("clip")
        if cid in seen:
            continue
        seen.add(cid)
        damaged.append({"clip": cid, "file": os.path.basename(x.get("file") or x.get("name") or cid or ""),
                        "words": _damage_words(x.get("reason", "")), "details": _no_paths(x.get("reason", ""))})
    for x in p["errors"]:
        cid = x.get("clip")
        if cid and cid not in probed and x.get("stage") == "probe" and cid not in seen and p["phase"] in ("done", "cancelled"):
            seen.add(cid)
            damaged.append({"clip": cid, "file": cid, "words": _damage_words(x.get("details", "")), "details": _no_paths(x.get("details", ""))})
    p["damaged"] = damaged
    p["errors"] = [dict(x, details=_no_paths(x.get("details") or "")) for x in p["errors"] if x.get("clip") not in seen]
    p["failed"] = []
    probe_done = st["probe"]["done"]
    p["arrival"] = {"done": min(probe_done, p["files"] or probe_done), "total": max(0, (p["files"] or 0) - len(damaged)) if p["phase"] == "done" else (p["files"] or 0)}
    # the shoots as pictures: each shoot's first picture and its title
    thumbs = {}
    for c in p["clips"]:
        if c.get("shoot") and c.get("thumb") and c["shoot"] not in thumbs:
            thumbs[c["shoot"]] = c["thumb"]
    p["shoots"] = [{"id": s["id"], "title": s["title"], "shots": s["clips"], "thumb": thumbs.get(s["id"], "")} for s in p["facts"].get("shoots", [])]
    if p["phase"] in ("done", "cancelled"):
        p["files"] = len(p["clips"])
    if p["phase"] == "cancelled":
        n = len(p["clips"])
        p["summary"] = "Stopped. %s in; the rest wait until you resume." % ("One shot is" if n == 1 else "%d shots are" % n)
    if p["phase"] == "done":
        n = len(p["clips"])
        # count and time the same shots: the ones that arrived now (facts.duration_s is the whole shoot's running time once
        # the summary has come, so "2 shots, 14 seconds" after a second arrival was untrue)
        secs = sum(c.get("duration") or 0 for c in p["clips"])
        if n == 0 and damaged:
            p["summary"] = ("That footage couldn't be read, so nothing was brought in; your film is unchanged. "
                            "Try again, or bring in another copy of it")
        else:
            titles = [s["title"] for s in p["shoots"]]
            shoots = ("%d shoot: %s" % (len(titles), titles[0])) if len(titles) == 1 else \
                     ("%d shoots: %s" % (len(titles), _and(titles))) if titles else ""
            p["summary"] = "Your footage is in%s. %d shot%s, %s." % (": " + shoots if shoots else "", n, "" if n == 1 else "s",
                                                                     _about(secs))
            # the card builds its sentence from the shoots' current titles and this tail (a shoot retitled later is
            # named by its new title); summary stays as the sentence at arrival time
            p["summaryTail"] = "%d shot%s, %s." % (n, "" if n == 1 else "s", _about(secs))
            if damaged:
                tail = " %s set aside." % ("One damaged shot is" if len(damaged) == 1 else "%d damaged shots are" % len(damaged))
                p["summary"] += tail
                p["summaryTail"] += tail
    return p


def _and(words):
    words = list(words)
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _about(seconds):
    s = int(round(seconds or 0))
    if s < 60:
        return "%d seconds" % s
    m = int(round(s / 60.0))
    return "about %d minute%s" % (m, "" if m == 1 else "s") if m < 90 else "about %.1f hours" % (s / 3600.0)


def _hold_sentence(n):
    # the same words as exposurehold.sentence (agentic/autoedit), kept here so the card builds without it
    return ("Kept the brightness steady in one shot where the camera changed its exposure while filming" if n == 1 else
            "Kept the brightness steady in %d shots where the camera changed its exposure while filming" % n)


def _no_paths(text):
    """A raw cause for Details: camera file names may stay, folders never (no paths of the artist on screen)."""
    import re
    return re.sub(r"(/[^\s:/]+)+/([^\s:/]+)", r"\2", str(text or ""))[:300]


def _damage_words(reason):
    r = str(reason or "").lower()
    if "permission" in r or "not permitted" in r:
        return "the Mac won't let me read it"
    if "moov atom" in r or "invalid data" in r or "end of file" in r or "truncat" in r:
        return "the file is incomplete or damaged"
    if "no such file" in r or "not found" in r:
        return "it is no longer where it was"
    return "it can't be played"


def _dur(s):
    s = int(round(s))
    return "%d:%02d" % (s // 60, s % 60) if s < 3600 else "%d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60)


# ------------------------------------------------------------------------------------------ the set-up payload
FLAG_WORDS = {"very-short": "very short", "shaky": "shaky", "silent-audio": "no sound", "overexposed": "overexposed",
              "underexposed": "underexposed", "possibly-soft": "soft"}


def _is_scope(pr):
    return pr["width"] / float(pr["height"]) > 2


def _shape(pr):
    return "widescreen 2.39" if _is_scope(pr) else "16:9"


def _has_log(pipeline):
    p = str(pipeline or "").lower()
    return "log" in p and "unknown" not in p.split(">")[0]


def _even(x):
    return int(round(x / 2.0)) * 2


def _applied_from_plan(setup):
    """Fixtures only: what a set-up of this plan applies (bin ids stand in as the shot ids)."""
    a = {"lens": [], "look": [], "levels": [], "cuts": [], "left_out": 0, "frames": []}
    for d in setup["documents"]:
        for cid, c in d["clips"].items():
            if c["placement"].get("desqueeze", 1) != 1:
                a["lens"].append({"document": d["id"], "bin": cid, "squeeze": c["placement"]["desqueeze"]})
            a["look"].append({"document": d["id"], "clip": cid, "n": 1})
            if abs(c.get("audio_gain_db", 0)) > 0.05:
                a["levels"].append({"document": d["id"], "bin": cid, "db": c["audio_gain_db"]})
        for sq in d["sequences"]:
            a["cuts"].append({"document": d["id"], "shoot": sq["shoot"], "made": True, "added": len(sq["items"])})
            a["left_out"] += len(sq.get("excluded", []))
    return a


def setup_payload(setup, library, docs=None, applied=None, notes=None):
    """The set-up card: one sentence and the list of what was taken care of ("Took care of N things"), each line with
    its own undo by a compensating operation on what it touched (rule 3); "Adjust set-up" holds the override rows in
    film words; Details holds pixels, rates, the colour pipeline and counts. Every claim is built from what was
    actually applied (`applied`, from ingest_session.apply_setup), never from the plan alone (IL-6)."""
    plan_docs = {d["id"]: d for d in setup["documents"]}
    docs = docs or [dict(d, path=d["file"]) for d in setup["documents"]]
    applied = applied if applied is not None else _applied_from_plan(setup)
    shape_of = {d["id"]: d["profile"] for d in docs}
    many = len(docs) > 1

    def where(did):
        return (" (%s scenes)" % ("widescreen" if _is_scope(shape_of[did]) else "16:9")) if many and did in shape_of else ""

    def label(did, kind):
        return ("Widescreen" if _is_scope(shape_of[did]) else "16:9") if many else kind
    items = []
    # the frame
    scope = [d for d in docs if _is_scope(d["profile"])]
    if scope:
        items.append({"id": "frame", "text": "Set the frame for your widescreen lens" + (", and 16:9 for the rest" if len(scope) < len(docs) else ""),
                      "why": "the frame is kept as it is; change it under Adjust set-up"})
    elif docs:
        items.append({"id": "frame", "text": "Set the frame to 16:9 for your camera"})
    # set up for the lens, per document (a line acts on the scenes that are open; the others say so)
    by_doc = {}
    for x in applied.get("lens", []):
        by_doc.setdefault(x["document"], []).append(x)
    for did, xs in by_doc.items():
        items.append({"id": "lens:" + did, "kind": "lens", "document": did,
                      "text": "Set up %d shot%s for your widescreen lens%s" % (len(xs), "" if len(xs) == 1 else "s", where(did)),
                      "bins": [x["bin"] for x in xs],
                      "undo": {"tool": "setup.steps", "args": {"label": "Lens set-up undone", "steps": [
                          {"tool": "library.set_desqueeze", "args": {"clip": x["bin"], "squeeze": 1, "mode": "fit"}} for x in xs]}},
                      "redo": {"tool": "setup.steps", "args": {"label": "Lens set-up", "steps": [
                          {"tool": "library.set_desqueeze", "args": {"clip": x["bin"], "squeeze": x["squeeze"],
                                                                     "mode": "fill" if _is_scope(shape_of.get(did, {"width": 16, "height": 9})) else "fit"}}
                          for x in xs]}}})
    # the natural look
    look_docs = {}
    for x in applied.get("look", []):
        look_docs[x["document"]] = look_docs.get(x["document"], 0) + 1
    for did, n in look_docs.items():
        log = _has_log((plan_docs.get(did) or {}).get("colour_pipeline"))
        items.append({"id": "look:" + did, "kind": "look", "document": did,
                      "text": ("Brought the log footage to a natural look" if log else "Gave the shots a natural base look") + where(did),
                      "undo": {"tool": "grade.remove_base", "args": {}}, "redo": {"tool": "grade.apply_base", "args": {}}})
    # levels
    lv = {}
    for x in applied.get("levels", []):
        if x.get("bin"):
            lv.setdefault(x["document"], {})[x["bin"]] = x["db"]
    for did, gains in lv.items():
        items.append({"id": "levels:" + did, "kind": "levels", "document": did,
                      "text": "Evened the levels of %d shot%s%s" % (len(gains), "" if len(gains) == 1 else "s", where(did)),
                      "undo": {"tool": "audio.set_gain_by_shot", "args": {"label": "Levels undone", "gains": {b: 0 for b in gains}, "expect": gains}},
                      "redo": {"tool": "audio.set_gain_by_shot", "args": {"label": "Levels evened", "gains": gains, "expect": {b: 0 for b in gains}}}})
    # the steady white balance (wbsteady.py): shots whose camera white balance drifted hold one, the shots of one light match
    steady_docs, steady_across = {}, {}
    for x in applied.get("steady", []):
        steady_docs[x["document"]] = steady_docs.get(x["document"], 0) + 1
        # "across" only when shots were brought together; holding each shot's own colour is "within each shot"
        steady_across[x["document"]] = steady_across.get(x["document"], False) or bool(x.get("across", True))
    for did, n in steady_docs.items():
        items.append({"id": "steady:" + did, "kind": "steady", "document": did,
                      "text": ("Kept the colour steady across the shots" if steady_across[did] else "Kept the colour steady within each shot") + where(did),
                      "undo": {"tool": "grade.steady", "args": {"on": False}}, "redo": {"tool": "grade.steady", "args": {"on": True}}})
    # the exposure hold (exposurehold.py): shots where the camera changed its exposure while filming keep one brightness
    hold_docs = {}
    for x in applied.get("hold", []):
        hold_docs[x["document"]] = hold_docs.get(x["document"], 0) + 1
    for did, n in hold_docs.items():
        items.append({"id": "hold:" + did, "kind": "hold", "document": did, "text": _hold_sentence(n) + where(did),
                      "undo": {"tool": "grade.hold", "args": {"on": False}}, "redo": {"tool": "grade.hold", "args": {"on": True}}})
    # the cuts in order (nothing is deleted to tidy up: no undo here, rule 5)
    made = [c for c in applied.get("cuts", []) if c.get("made")]
    grown = [c for c in applied.get("cuts", []) if not c.get("made") and c.get("added")]
    if made:
        items.append({"id": "cuts", "text": "Laid out %s in order" % ("one shoot" if len(made) == 1 else "%d shoots" % len(made))})
    if grown:
        n = sum(c["added"] for c in grown)
        items.append({"id": "cuts-added", "text": "Added %d new shot%s to the shoots you already had, in order" % (n, "" if n == 1 else "s")})
    if applied.get("left_out"):
        n = applied["left_out"]
        items.append({"id": "left-out", "text": "Left %s out of the in-order cuts" % ("one very short shot" if n == 1 else "%d very short shots" % n)})

    # the sentence: only what is true
    did = []
    if scope:
        did.append("set the frame for your widescreen lens")
    if any(_has_log((plan_docs.get(d) or {}).get("colour_pipeline")) for d in look_docs):
        did.append("brought the log footage to a natural look")
    elif look_docs:
        did.append("gave the shots a natural base look")
    if lv:
        did.append("evened the levels")
    sentence = "Ready to cut." + (" I " + _and(did) + "." if did else "")
    ready_line = "Ready to cut. Picture and sound are set up for your camera" + (" and lens." if by_doc or scope else ".")

    # Adjust set-up: the override rows, in film words (pixels and rates only as option values)
    groups = []
    rows = []
    for d in docs:
        pr = d["profile"]
        w = pr["width"]
        rows.append({"id": "format:" + d["id"], "label": label(d["id"], "Frame shape"), "document": d["id"], "value": _shape(pr), "by": "agent",
                     "control": {"type": "menu", "tool": "project.set_profile", "arg": "profile", "args": {"document": d["id"]},
                                 "current": "%dx%d" % (pr["width"], pr["height"]),
                                 "options": [{"text": "16:9", "value": {"width": w, "height": _even(w * 9 / 16.0)}},
                                             {"text": "Widescreen 2.39", "value": {"width": w, "height": _even(w / 2.39)}}]}})
    groups.append({"id": "documents", "title": "Frame shape", "rows": rows})
    rows = []
    for d in docs:
        pr = d["profile"]
        rows.append({"id": "fps:" + d["id"], "label": label(d["id"], "Speed of motion"), "document": d["id"], "by": "agent",
                     "value": {23.976: "film, as shot (23.98)", 24.0: "cinema (24)", 25.0: "Europe (25)", 29.97: "America (30)",
                               50.0: "smooth (50)", 59.94: "smooth (60)"}.get(round(pr["fps"], 3), "as shot"),
                     "control": {"type": "menu", "tool": "project.set_profile", "arg": "frame_rate", "args": {"document": d["id"]},
                                 "current": "%d/%d" % (pr["frame_rate_num"], pr["frame_rate_den"]),
                                 "options": [{"text": "Film, as shot (23.98)", "value": "24000/1001"}, {"text": "Cinema (24)", "value": "24/1"},
                                             {"text": "Europe (25)", "value": "25/1"}, {"text": "America (30)", "value": "30000/1001"},
                                             {"text": "Smooth (50)", "value": "50/1"}, {"text": "Smooth (60)", "value": "60000/1001"}]}})
    groups.append({"id": "rate", "title": "Speed of motion", "rows": rows})
    rows = []
    for d in docs:
        if d["id"] not in look_docs:
            continue
        rows.append({"id": "grade:" + d["id"], "label": label(d["id"], "Natural base look"), "document": d["id"], "value": "on", "by": "agent",
                     "control": {"type": "check", "checked": True, "on": {"tool": "grade.apply_base", "args": {"document": d["id"]}},
                                 "off": {"tool": "grade.remove_base", "args": {"document": d["id"]}}}})
    if rows:
        groups.append({"id": "grade", "title": "Natural base look", "rows": rows})
    # creative offers, never applied by the set-up: "lift it" for night footage kept low-key (grade.py night intent);
    # the artist switches it on (and off again) here
    offer_docs = {}
    for x in applied.get("offers", []):
        if x.get("kind") == "lift":
            offer_docs.setdefault(x["document"], []).append(x)
    rows = []
    for did, xs in offer_docs.items():
        def steps(key, lbl):
            return {"tool": "setup.steps", "args": {"label": lbl, "steps": [
                {"tool": "grade.set", "args": dict({"sequence": x["sequence"], "merge": True,
                                               "grade": {"exposure": x[key]}},
                                               # the shot's bin clip (kept in the project) rather than timeline ids,
                                               # which are renumbered when the film is reopened
                                               **({"binUses": [x["bin"]]} if x.get("bin") else {"clipIds": x["clipIds"]}))} for x in xs]}}
        rows.append({"id": "lift:" + did, "label": label(did, "Night scenes"), "document": did, "by": "offer",
                     "value": "as the camera saw them",
                     "why": "Brighter, towards how the eye adapts: the night opens up and the grain rises with it (%d shot%s)"
                            % (len(xs), "" if len(xs) == 1 else "s"),
                     "control": {"type": "check", "checked": False, "onValue": "brighter, as the eye adapts", "offValue": "as the camera saw them",
                                 # what the film is now (setup.state exposure by bin) decides the switch, also after reopening
                                 "shots": [{"bin": x["bin"], "from": x["from"], "to": x["to"]} for x in xs if x.get("bin")],
                                 "on": steps("to", "Night brighter"), "off": steps("from", "Night as shot")}})
    if rows:
        groups.append({"id": "offers", "title": "Night scenes", "rows": rows})
    groups.append({"id": "audio", "title": "Levels", "rows": [{
        "id": "loudness", "label": "Even the levels for", "value": "phones and the web", "by": "agent",
        "control": {"type": "loudness", "tool": "audio.normalize", "args": {"scope": "library"}, "target": -16,
                    "presets": [{"text": "Phones and the web", "value": -16}, {"text": "Louder, for the web", "value": -14},
                                {"text": "Television", "value": -23}]}}]})

    # Details: the technical truth, in one place, still in film words (no file names, no colour-science names, no
    # loudness units): which picture (shape) the film is, how fast, the colour, the lens, the levels
    det = []
    for d in docs:
        pr = d["profile"]
        n_lens = len(by_doc.get(d["id"], []))
        g = lv.get(d["id"], {})
        n_look = look_docs.get(d["id"], 0)
        log = _has_log((plan_docs.get(d["id"]) or {}).get("colour_pipeline"))
        if len(docs) > 1:
            det.append(label(d["id"], "The film"))
        det += ["  picture  %d × %d, %s frames a second" % (pr["width"], pr["height"], ("%.3f" % pr["fps"]).rstrip("0").rstrip(".")),
                "  colour   %s" % (("the camera's log picture, brought to a natural look on %d shot%s" % (n_look, "" if n_look == 1 else "s")) if log and n_look
                                   else ("a natural base look on %d shot%s" % (n_look, "" if n_look == 1 else "s")) if n_look else "as the camera recorded it"),
                "  lens     %s" % ("widescreen lens: the picture un-squeezed %g× on %d shot%s" % (by_doc[d["id"]][0]["squeeze"], n_lens, "" if n_lens == 1 else "s")
                                   if n_lens else "no widescreen lens"),
                "  levels   %s" % ("evened for phones and the web: %d shot%s made louder or quieter by up to %.0f dB" % (len(g), "" if len(g) == 1 else "s", max(abs(v) for v in g.values()))
                                   if g else "as recorded")]
    for n in (notes or [])[:20]:
        det.append("note: " + _no_paths(n))
    return {"title": "Ready to cut", "kind": "took-care", "sentence": sentence, "summary": sentence, "readyLine": ready_line,
            "items": items, "groups": groups, "detailsText": "\n".join(det), "documents": [d["id"] for d in docs]}


# ------------------------------------------------------------------------------------------ synthetic material
def make_pictures(n_clips, anamorphic, outdir):
    from PIL import Image, ImageDraw
    os.makedirs(os.path.join(outdir, "thumbs"), exist_ok=True)
    for i in range(n_clips):
        cid = "S%03d" % (i + 1)
        path = os.path.join(outdir, "thumbs", cid + ".jpg")
        ana = i in anamorphic
        w, h = (160, 56) if ana else (160, 90)
        shoot = (i % 48) * 5 // 48
        hue = [(70, 110, 160), (180, 120, 70), (90, 150, 110), (150, 90, 140), (60, 60, 90)][shoot]
        im = Image.new("RGB", (w, h))
        px = im.load()
        for y in range(h):
            for x in range(w):
                k = 0.45 + 0.55 * (x / w) * (1 - 0.4 * y / h) + 0.08 * math.sin((x + i * 13) / 9.0)
                px[x, y] = tuple(max(0, min(255, int(c * k))) for c in hue)
        d = ImageDraw.Draw(im)
        d.text((6, h - 14), cid, fill=(235, 235, 235))
        im.save(path, quality=80)
        if i < 48:  # a one-row skim sprite of 8 frames per clip, the light moving across (synthetic)
            os.makedirs(os.path.join(outdir, "strips"), exist_ok=True)
            fw, fh, nfr = 96, 54, 8
            sp = Image.new("RGB", (fw * nfr, fh))
            sd = ImageDraw.Draw(sp)
            for k in range(nfr):
                fr = im.resize((fw, fh))
                fd = ImageDraw.Draw(fr)
                x = int(fw * (k + 0.5) / nfr)
                fd.ellipse((x - 6, fh // 2 - 6, x + 6, fh // 2 + 6), fill=(230, 220, 190))
                fd.text((3, 2), "%d" % (k + 1), fill=(240, 240, 240))
                sp.paste(fr, (k * fw, 0))
            sp.save(os.path.join(outdir, "strips", cid + ".jpg"), quality=75)


def synthetic_events(n=48, seed=0, errors=False):
    """An event stream shaped like a real run (timings from INGEST.md's measurements), anonymous clips S001..."""
    import random
    rnd = random.Random(seed)
    ana = set(range(n - max(1, n * 15 // 48), n)) | {2, 3}
    ev = [{"event": "start", "t": 0.05, "files": n, "new": n, "cached": 0, "jobs": 8}]
    shoots = [[i for i in range(n) if i * 5 // n == s] for s in range(5)]
    for i in range(n):
        a = i in ana
        ev.append({"event": "probe", "t": 0.5 + i * 0.15, "clip": "S%03d" % (i + 1), "name": "S%03d.MP4" % (i + 1),
                   "duration_s": round(rnd.uniform(3, 70), 3), "width": 3840, "height": 2160, "fps": 23.976, "camera": "ILCE-6500",
                   "log": "S-Log3", "anamorphic": {"is_anamorphic": a, "confidence": 0.85 if a else 0.9, "squeeze": 1.6 if a else 1.0}})
        ev.append({"event": "thumbnail", "t": 1.4 + i * 0.62, "clip": "S%03d" % (i + 1), "path": "thumbs/S%03d.jpg" % (i + 1),
                   "w": 480, "h": 168 if a else 270})
    ev.append({"event": "stage", "t": 7.4, "stage": "probe", "state": "done"})
    ev.append({"event": "groups", "t": 7.5, "shoots": [
        {"id": "shoot-%02d" % (s + 1), "title": ["Sun 17 May – outside", "Sun 29 Nov – low light", "Sun 29 Nov – inside",
                                                 "Mon 30 Nov – low light", "Sat 5 Dec – low light, widescreen lens"][s],
         "clips": ["S%03d" % (i + 1) for i in shoots[s]], "scenes": [{}] * (1 + s % 3)} for s in range(5)]})
    for i in range(n):
        t = 14.2 + i * 1.23
        c = "S%03d" % (i + 1)
        ev.append({"event": "strip", "t": t, "clip": c, "path": "strips/%s.jpg" % c, "count": 8, "cols": 8, "rows": 1}
                  if n <= 48 else {"event": "strip", "t": t, "clip": c})
        ev.append({"event": "measure", "t": t + 0.01, "clip": c})
        if errors and i == 9:
            ev.append({"event": "error", "t": t + 0.5, "clip": c, "stage": "audio", "message": "no audio stream"})
        else:
            ev.append({"event": "audio", "t": t + 0.6, "clip": c})
    ev.append({"event": "vision", "t": 75.0, "clips": n, "faces": n // 3, "animals": n // 4})
    for i in range(n):
        ev.append({"event": "grade", "t": 84.0 + i * 0.02, "clip": "S%03d" % (i + 1)})
    attn = [(7 % n, ["very-short"]), (19 % n, ["overexposed"]), (min(n - 1, 35), ["silent-audio"]), (min(n - 1, 40), ["shaky"])]
    if errors:
        attn.append((9, ["silent-audio"]))
    ev.append({"event": "tags", "t": 85.1, "collections": [{"id": "tag:needs-attention", "title": "Needs attention", "count": len(attn)}]})
    total = round(sum(e["duration_s"] for e in ev if e["event"] == "probe"), 1)  # the same total the probes add up to
    ev.append({"event": "summary", "t": 85.2, "clips": n, "duration_s": total, "needs_attention":
               [{"clip": "S%03d" % (i + 1), "flags": f} for i, f in sorted(attn)], "failed": [], "missing": []})
    ev.append({"event": "plan", "t": 85.3, "documents": [
        {"id": "doc-wide", "file": "Library - 16x9.kdenlive", "profile": "UHD 16:9 3840x2160 23.976p", "sequences": ["a", "b", "c", "d"]},
        {"id": "doc-scope", "file": "Library - 2.39.kdenlive", "profile": "2.39:1 3840x1606 23.976p", "sequences": ["e"]}]})
    ev.append({"event": "done", "t": 86.1, "seconds": 86.1})
    ev.sort(key=lambda e: e["t"])
    return ev, ana


def synthetic_setup(n=48, ana=()):
    prof = lambda w, h: {"width": w, "height": h, "frame_rate_num": 24000, "frame_rate_den": 1001, "fps": 23.976,
                         "display_aspect": "16:9" if h == 2160 else "3840:1606", "name": ""}
    titles = ["Sun 17 May – outside", "Sun 29 Nov – low light", "Sun 29 Nov – inside", "Mon 30 Nov – low light",
              "Sat 5 Dec – low light, widescreen lens"]
    shoots = [[i for i in range(n) if i * 5 // n == s] for s in range(5)]
    def doc(did, file, p, ss):
        clips = {}
        for s in ss:
            for i in shoots[s]:
                a = i in ana
                clips["S%03d" % (i + 1)] = {"placement": {"desqueeze": 1.6 if a else 1, "mode": "fill" if did == "doc-scope" else "fit"},
                                            "audio_gain_db": round(((i * 37) % 23 - 6) * 0.9, 1) if i % 5 else 0.0}
        seqs = [{"name": titles[s] + " · everything in order", "shoot": "shoot-%02d" % (s + 1),
                 "items": [{"in_s": 0, "out_s": 10 + (i * 7) % 50, "trimmed": ["shaky-end"] if i % 3 == 0 else []} for i in shoots[s] if i != 7],
                 "excluded": [{"clip": "S008", "reason": "1.0 s: probably an accidental recording"}] if 7 in shoots[s] else []} for s in ss]
        return {"id": did, "file": file, "profile": p, "colour_pipeline": "S-Log3 > Rec.709", "bins": [{"name": titles[s]} for s in ss],
                "sequences": seqs, "clips": clips}
    setup = {"documents": [doc("doc-wide", "Library - 16x9.kdenlive", prof(3840, 2160), [0, 1, 2, 3]),
                           doc("doc-scope", "Library - 2.39.kdenlive", prof(3840, 1606), [4])]}
    lib = {"clips": [{"id": "S%03d" % (i + 1), "thumbnail": {"path": "thumbs/S%03d.jpg" % (i + 1)},
                      "analysis": {"anamorphic": {"is_anamorphic": i in ana, "confidence": (0.35 if i == 3 else 0.85) if i in ana else 0.9}}}
                     for i in range(n)]}
    return setup, lib


def fixture(card, payload, state="live", ui=None, tools=None, busy=False, extra=None):
    f = {"library": {"id": "demo", "name": payload.get("library", {}).get("name", "Library")},
         "messages": [{"kind": "card", "card": card, "state": state, "taskId": "ingest-1", "payload": payload, "ui": ui or {}}]}
    if tools:
        f["toolResponses"] = tools
    if busy:
        f["busy"], f["busyText"] = True, "Reading your request"
    if extra:
        f.update(extra)
    return f


def write_all(out, events, setup, lib, base, name, ana_tag="", dense=None, errors_events=None):
    os.makedirs(out, exist_ok=True)
    def w(fn, obj):
        with open(os.path.join(out, fn), "w") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=1)
    term = next(e for e in events if e["event"] == "done")["t"]
    probes = [e["t"] for e in events if e["event"] == "probe"]
    w("ingest-waiting.json", fixture("ingest", {"title": "Ingest", "phase": "waiting", "base": base, "library": {"name": name},
                                                  "items": [{"name": "videos", "kind": "folder"}]}, state="pending"))
    w("ingest-first.json", fixture("ingest", fold(events, probes[min(6, len(probes) - 1)] + 0.01, base, name), state="running"))
    grp = next(e["t"] for e in events if e["event"] == "groups")
    w("ingest-loading.json", fixture("ingest", fold(events, grp + 9, base, name), state="running",
                                     tools={"library.ingest_cancel": {"ok": True, "result": {"cancelled": True}}}))
    w("ingest-late.json", fixture("ingest", fold(events, term * 0.93, base, name), state="running", busy=True))
    done = fold(events, None, base, name)
    tools = {"ui.card": {"ok": True}}
    w("ingest-done.json", fixture("ingest", done, state="done", ui={"expanded": True}, tools=tools))
    w("ingest-done-collapsed.json", fixture("ingest", done, state="done"))
    canc = fold(events, term * 0.5, base, name)
    canc["phase"], canc["seconds"] = "cancelled", round(term * 0.5, 1)
    w("ingest-cancelled.json", fixture("ingest", canc, state="interrupted"))
    fail = fold(events, 0.2, base, name)
    fail.update({"phase": "failed", "reason": "fatal", "message": "ffprobe could not be started: the path given is not an executable"})
    w("ingest-failed.json", fixture("ingest", fail, state="error",
                                    tools={"library.ingest": {"ok": False, "error": "no running application in the preview"}}))
    if errors_events:
        e2 = fold(errors_events, None, base, name)
        e2["warnings"] = [{"path": "notes.txt", "reason": "not a video file"}, {"path": "C0200.MP4", "reason": "source has gone"}]
        e2["damaged"] = [{"clip": "S900", "file": "S900.MP4", "words": _damage_words("moov atom not found"),
                          "details": "moov atom not found"}]
        e2["summary"] += " One damaged shot is set aside."
        w("ingest-errors.json", fixture("ingest", e2, state="done", ui={"expanded": True}))
    if dense:
        w("ingest-dense.json", fixture("ingest", fold(dense, None, base, name), state="done", ui={"expanded": True}))
    sp = setup_payload(setup, lib)
    sp["base"] = base
    ok = {"project.set_profile": {"ok": True, "result": {"reapplied": True}, "delayMs": 900},
          "grade.set_pipeline": {"ok": True, "delayMs": 700}, "library.set_desqueeze": {"ok": True, "delayMs": 500},
          "audio.normalize": {"ok": True, "result": {"clips": 31}, "delayMs": 1200},
          "sequence.remove": {"ok": True}, "sequence.create_string_out": {"ok": True}, "sequence.open": {"ok": True},
          "grade.apply_base": {"ok": True}, "grade.remove_base": {"ok": True}}
    w("setup-typical.json", fixture("setup", sp, state="live", tools=ok))
    w("setup-busy.json", fixture("setup", sp, state="live", tools=ok, busy=True,
                                 ui={"rows": {"loudness": {"state": "applying", "value": -23}}}))
    w("setup-overridden.json", fixture("setup", sp, state="live", tools=ok, ui={"rows": {
        "loudness": {"state": "applied", "value": -23, "by": "user"},
        "desqueeze:%s" % ana_tag: {"state": "applied", "enabled": False, "by": "user"},
        "fps:" + setup["documents"][0]["id"]: {"state": "applied", "value": "25/1", "text": "25p", "by": "user"}}}))
    w("setup-error.json", fixture("setup", sp, state="live",
                                  tools={"project.set_profile": {"ok": False, "error": "tool not available: project.set_profile"}},
                                  ui={"rows": {"format:" + setup["documents"][0]["id"]: {"state": "failed",
                                               "error": "Could not change the frame format: the tool is not available yet. Kept UHD 16:9."}}}))
    w("setup-expanded.json", fixture("setup", sp, state="live", tools=ok, ui={"open": {"anamorphic": True}}))
    w("setup-done.json", fixture("setup", sp, state="done"))
    # the application as it is today: only the tools in README 4.4 are registered (payload.tools), so the card hides the
    # controls it cannot honour and says so; the ingest buttons without a tool are hidden too
    today = dict(sp, tools=TODAY_TOOLS)
    w("setup-today.json", fixture("setup", today, state="live"))
    w("ingest-today-running.json", fixture("ingest", dict(fold(events, grp + 9, base, name), tools=TODAY_TOOLS), state="running"))
    w("setup-unknown-tool.json", fixture("setup", sp, state="live", tools={
        "audio.normalize": {"ok": False, "error": "unknown tool 'audio.normalize'; available: ui.card, ..."}},
        ui={"rows": {"loudness": {"state": "failed", "error": "This cannot be changed here yet (audio.normalize is not available). "
                                                              "Kept −16 LUFS; ask in the chat."}},
            "missingTools": {"audio.normalize": True}}))


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--real":
        libdir, events_path, out = sys.argv[2:5]
        events = [json.loads(l) for l in open(events_path)]
        setup = json.load(open(os.path.join(libdir, "setup.json")))
        lib = json.load(open(os.path.join(libdir, "library.json")))
        ana = next((r["clip"] for g in setup_payload(setup, lib)["groups"] if g["id"] == "anamorphic" for r in g["rows"]), "")
        write_all(out, events, setup, lib, "file://" + os.path.abspath(libdir) + "/", "videos", ana)
        return
    n = 48
    events, ana = synthetic_events(n)
    make_pictures(160, ana | set(range(130, 160)), HERE)
    setup, lib = synthetic_setup(n, ana)
    dense, _ = synthetic_events(160, seed=2)
    errs, _ = synthetic_events(n, errors=True)
    write_all(HERE, events, setup, lib, "../dev/fixtures/ingest-setup/", "Library", "S004", dense=dense, errors_events=errs)


if __name__ == "__main__":
    main()
