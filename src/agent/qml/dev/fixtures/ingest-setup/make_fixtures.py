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
    if p["phase"] == "done":
        f = p["facts"]
        n = len(p["clips"])
        if n == 0 and p["failed"]:
            p["summary"] = "That footage couldn't be played, so nothing was brought in; your film is unchanged. Try another copy of it"
        else:
            p["summary"] = "%d shots in %d shoots, %s%s" % (n, len(f.get("shoots", [])), _dur(f.get("duration_s", 0)),
                                                            (" · %d need attention" % len(p["attention"])) if p["attention"] else "")
    return p


def _dur(s):
    s = int(round(s))
    return "%d:%02d" % (s // 60, s % 60) if s < 3600 else "%d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60)


# ------------------------------------------------------------------------------------------ the set-up payload
FLAG_WORDS = {"very-short": "very short", "shaky": "shaky", "silent-audio": "no sound", "overexposed": "overexposed",
              "underexposed": "underexposed", "possibly-soft": "soft"}


def setup_payload(setup, library):
    """Group the plan into the set-up card's rows. Every row: what was decided, why, and how to override."""
    lib_clips = {c["id"]: c for c in library.get("clips", [])}
    docs = setup["documents"]
    many = len(docs) > 1

    def short(d):  # the document's short name, used as the row label when there are several documents
        pr = d["profile"]
        return ("Widescreen" if pr["width"] / pr["height"] > 2 else "16:9") + ("" if all(
            x["profile"]["fps"] == pr["fps"] for x in docs) else " %sp" % pr["fps"])
    groups = []
    # documents and frame format
    rows = []
    for d in docs:
        pr = d["profile"]
        shoots = [b["name"] for b in d["bins"]]
        rows.append({"id": "format:" + d["id"], "label": short(d) if many else "Frame format", "document": d["id"],
                     "value": "widescreen 2.39" if pr["width"] / pr["height"] > 2 else "16:9",
                     "detail": d["file"],
                     "why": ("%d shoot%s, mostly through the widescreen lens: widescreen 2.39" if pr["width"] / pr["height"] > 2 else "%d shoot%s in 16:9")
                     % (len(shoots), "" if len(shoots) == 1 else "s"),
                     "by": "agent",
                     "control": {"type": "menu", "tool": "project.set_profile", "arg": "profile",
                                 "args": {"document": d["id"]}, "current": "%dx%d" % (pr["width"], pr["height"]),
                                 "options": [{"text": "UHD 16:9  3840×2160", "value": {"width": 3840, "height": 2160}},
                                             {"text": "HD 16:9  1920×1080", "value": {"width": 1920, "height": 1080}},
                                             {"text": "Scope 2.39:1  3840×1606", "value": {"width": 3840, "height": 1606}},
                                             {"text": "Scope 2.39:1  1920×804", "value": {"width": 1920, "height": 804}},
                                             {"text": "DCI 4K  4096×2160", "value": {"width": 4096, "height": 2160}}]}})
    groups.append({"id": "documents", "title": "Frame shape", "rows": rows})
    # frame rate
    rows = []
    for d in docs:
        pr = d["profile"]
        rows.append({"id": "fps:" + d["id"], "label": short(d) if many else "Frame rate", "document": d["id"], "value": "%sp" % pr["fps"],
                     "detail": d["file"], "why": "every shot recorded at this rate", "by": "agent",
                     "control": {"type": "menu", "tool": "project.set_profile", "arg": "frame_rate", "args": {"document": d["id"]},
                                 "current": "%d/%d" % (pr["frame_rate_num"], pr["frame_rate_den"]),
                                 "options": [{"text": "23.976p", "value": "24000/1001"}, {"text": "24p", "value": "24/1"},
                                             {"text": "25p", "value": "25/1"}, {"text": "29.97p", "value": "30000/1001"},
                                             {"text": "50p", "value": "50/1"}, {"text": "59.94p", "value": "60000/1001"}]}})
    groups.append({"id": "rate", "title": "Frame rate", "rows": rows})
    # colour pipeline
    rows = []
    for d in docs:
        n = len(d["clips"])
        rows.append({"id": "pipeline:" + d["id"], "label": short(d) if many else "Colour", "document": d["id"], "value": "the natural look" if d["colour_pipeline"] != "none" else "as recorded",
                     "detail": d["file"], "why": "all %d shots, as the camera recorded them" % n, "by": "agent",
                     "control": {"type": "menu", "tool": "grade.set_pipeline", "arg": "pipeline", "args": {"document": d["id"]},
                                 "current": d["colour_pipeline"],
                                 "options": [{"text": "S-Log3 > Rec.709", "value": "S-Log3 > Rec.709"},
                                             {"text": "S-Log3 > Rec.709 (ACES)", "value": "S-Log3 > Rec.709 ACES"},
                                             {"text": "None: as recorded", "value": "none"}]}})
    groups.append({"id": "pipeline", "title": "Colour from the camera", "rows": rows})
    # anamorphic, per clip
    rows = []
    for d in docs:
        for cid, c in d["clips"].items():
            pl = c["placement"]
            an = ((lib_clips.get(cid) or {}).get("analysis") or {}).get("anamorphic") or {}
            if pl.get("desqueeze", 1) == 1 and not an.get("is_anamorphic"):
                continue
            conf = an.get("confidence")
            rows.append({"id": "desqueeze:" + cid, "clip": cid, "label": (lib_clips.get(cid) or {}).get("caption") or "A widescreen-lens shot", "file": cid, "value": "%g×  %s" % (pl["desqueeze"], pl["mode"]),
                         "thumb": (lib_clips.get(cid) or {}).get("thumbnail", {}).get("path", ""),
                         "why": ("the lens reports no aperture: a widescreen lens" if conf and conf >= 0.8 else "uncertain: check the picture"),
                         "confidence": conf, "by": "agent",
                         "control": {"type": "squeeze", "tool": "library.set_desqueeze", "args": {"clip": cid},
                                     "enabled": pl["desqueeze"] != 1, "factor": pl["desqueeze"] if pl["desqueeze"] != 1 else 1.6,
                                     "mode": pl["mode"]}})
    groups.append({"id": "anamorphic", "title": "Widescreen-lens shots", "rows": rows,
                   "detail": "%d shots" % len(rows), "collapsedRows": 4})
    # bins and string-outs
    rows = []
    for d in docs:
        for s in d["sequences"]:
            ex = s.get("excluded", [])
            trimmed = sum(1 for it in s["items"] if it.get("trimmed"))
            secs = sum(it["out_s"] - it["in_s"] for it in s["items"])
            tot = len(s["items"]) + len(ex)
            why = ("%d shots, %s" % (tot, _dur(secs)) if not ex else
                   "%d of %d shots, %s; %d left out (%s)" % (len(s["items"]), tot, _dur(secs), len(ex),
                                                          "%d too short" % sum(1 for x in ex if "s:" in x["reason"]) if all("s:" in x["reason"] for x in ex) else "too short or unreadable"))
            if trimmed:
                why += "; shaky starts left out on %d" % trimmed
            rows.append({"id": "seq:" + d["id"] + ":" + s["shoot"], "label": short(d) if many else "In order", "document": d["id"],
                         "value": s["name"].replace("String-out – ", "").replace("String-out \u2013 ", ""), "why": why, "by": "agent",
                         "control": {"type": "check", "checked": True,
                                     "on": {"tool": "sequence.create_string_out", "args": {"document": d["id"], "shoot": s["shoot"]}},
                                     "off": {"tool": "sequence.remove", "args": {"document": d["id"], "shoot": s["shoot"]}},
                                     "open": {"tool": "sequence.open", "args": {"document": d["id"], "shoot": s["shoot"]}}}})
    groups.append({"id": "sequences", "title": "Everything in order", "rows": rows,
                   "detail": "%d shoots, %d cuts" % (sum(len(d["bins"]) for d in docs), len(rows))})
    # base grade
    rows = []
    for d in docs:
        rows.append({"id": "grade:" + d["id"], "label": short(d) if many else "Natural look", "document": d["id"],
                     "value": "per shot", "detail": d["file"],
                     "why": "exposure and balance matched within each shoot (%d shots)" % len(d["clips"]), "by": "agent",
                     "control": {"type": "check", "checked": True,
                                 "on": {"tool": "grade.apply_base", "args": {"document": d["id"]}},
                                 "off": {"tool": "grade.remove_base", "args": {"document": d["id"]}}}})
    groups.append({"id": "grade", "title": "Natural look", "rows": rows})
    # audio
    gains = [c["audio_gain_db"] for d in docs for c in d["clips"].values()]
    changed = [g for g in gains if abs(g) > 0.05]
    rows = [{"id": "loudness", "label": "Levels", "value": "−16 LUFS", "by": "agent",
             "why": "evened out %d of %d shots (%+.1f to %+.1f dB); silent ones left"
             % (len(changed), len(gains), min(changed or [0]), max(changed or [0])),
             "control": {"type": "loudness", "tool": "audio.normalize", "args": {"scope": "library"}, "target": -16,
                         "presets": [{"text": "−14", "value": -14}, {"text": "−16", "value": -16}, {"text": "−23", "value": -23},
                                     {"text": "−24", "value": -24}]}}]
    groups.append({"id": "audio", "title": "Levels", "rows": rows})
    details = []
    for d in docs:
        pr = d["profile"]
        details += [{"key": "film", "value": d["file"]},
                    {"key": "  frame", "value": "%d×%d  %s  %sp (%d/%d)" % (pr["width"], pr["height"], pr["display_aspect"], pr["fps"],
                                                                         pr["frame_rate_num"], pr["frame_rate_den"])},
                    {"key": "  colour", "value": "%s  (%d shots)" % (d["colour_pipeline"], len(d["clips"]))}]
    return {"title": "Set up for your footage", "details": details, "subtitle": "%s · done; change any row" % ("%d frame shapes" % len(docs) if len(docs) != 1 else "one frame shape"),
            "summary": "Set up %s, everything in order for %d shoots, a natural look and even levels" % ("%d frame shapes" % len(docs) if len(docs) != 1 else "one frame shape", sum(len(d["sequences"]) for d in docs)),
            "groups": groups}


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
        {"id": "shoot-%02d" % (s + 1), "title": ["Sun 17 May – exterior, 2 anamorphic", "Sun 29 Nov – low light", "Sun 29 Nov – interior",
                                                 "Mon 30 Nov – low light", "Sat 5 Dec – low light, anamorphic"][s],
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
    titles = ["Sun 17 May – exterior, 2 anamorphic", "Sun 29 Nov – low light", "Sun 29 Nov – interior", "Mon 30 Nov – low light",
              "Sat 5 Dec – low light, anamorphic"]
    shoots = [[i for i in range(n) if i * 5 // n == s] for s in range(5)]
    def doc(did, file, p, ss):
        clips = {}
        for s in ss:
            for i in shoots[s]:
                a = i in ana
                clips["S%03d" % (i + 1)] = {"placement": {"desqueeze": 1.6 if a else 1, "mode": "fill" if did == "doc-scope" else "fit"},
                                            "audio_gain_db": round(((i * 37) % 23 - 6) * 0.9, 1) if i % 5 else 0.0}
        seqs = [{"name": "String-out – " + titles[s], "shoot": "shoot-%02d" % (s + 1),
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
        e2["failed"] = [{"clip": "S900", "name": "S900.MP4", "reason": "moov atom not found"}]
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
