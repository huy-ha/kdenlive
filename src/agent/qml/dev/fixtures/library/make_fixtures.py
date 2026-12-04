# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Generate the synthetic pictures and the fixtures of the library browser (panels/LibraryPanel.qml,
cards/LibraryCard.qml). Everything is synthetic: gradients, colour bars and labels; no footage.

    python3 make_fixtures.py            # writes thumbs/, strips/ and library-*.json next to this file

Image paths in the fixtures are relative ("thumbs/S01.jpg") to library.root, which is itself relative to the QML
file that loads it ("../dev/fixtures/library"), so nothing in the repository holds an absolute path.

A real-footage fixture is made with --real LIBRARY_DIR --out FILE (kept outside the repository).
"""
import colorsys
import json
import math
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
N_PICS = 16          # distinct synthetic pictures, reused across clips
ROOT_REL = "../dev/fixtures/library"


def make_pictures():
    from PIL import Image, ImageDraw, ImageFont
    os.makedirs(os.path.join(HERE, "thumbs"), exist_ok=True)
    os.makedirs(os.path.join(HERE, "strips"), exist_ok=True)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 22)
        small = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 14)
    except OSError:
        font = small = ImageFont.load_default()

    def frame(w, h, hue, t, label):
        im = Image.new("RGB", (w, h))
        px = im.load()
        for y in range(h):
            for x in range(w):
                u, v = x / w, y / h
                hh = (hue + 0.08 * math.sin(6.28 * (u + t))) % 1.0
                r, g, b = colorsys.hsv_to_rgb(hh, 0.35 + 0.25 * v, 0.25 + 0.55 * (1 - v) * (0.6 + 0.4 * u))
                px[x, y] = (int(r * 255), int(g * 255), int(b * 255))
        d = ImageDraw.Draw(im)
        # a moving disc so skimming visibly changes the picture
        cx, cy, r = int(w * (0.15 + 0.7 * t)), int(h * 0.55), int(h * 0.18)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(230, 230, 225))
        d.text((8, 6), label, font=font, fill=(255, 255, 255))
        d.text((8, h - 20), "synthetic %d%%" % int(t * 100), font=small, fill=(220, 220, 220))
        return im

    for i in range(N_PICS):
        anam = i % 4 == 3
        aspect = 2.8444 if anam else 16 / 9
        hue = (i * 0.137) % 1.0
        label = "S%02d" % (i + 1)
        tw = 480
        frame(tw, round(tw / aspect), hue, 0.4, label).save(os.path.join(HERE, "thumbs", label + ".jpg"), quality=72)
        n = 8 + (i * 5) % 17
        fw, fh = 240, round(240 / aspect)
        sprite = Image.new("RGB", (fw * n, fh))
        for k in range(n):
            sprite.paste(frame(fw, fh, hue, k / max(1, n - 1), label), (k * fw, 0))
        sprite.save(os.path.join(HERE, "strips", label + ".jpg"), quality=70)


def pic_meta(i):
    j = i % N_PICS
    anam = j % 4 == 3
    aspect = 2.8444 if anam else 1.7778
    n = 8 + (j * 5) % 17
    label = "S%02d" % (j + 1)
    return label, anam, aspect, n


SHOOT_WORDS = ["exterior", "low light", "interior", "golden hour", "beach", "kitchen", "garden", "street"]
TAGS = ["has-faces", "has-animals", "exterior", "interior-or-night", "low-light", "motion:handheld", "motion:steady",
        "audio:ambience", "audio:activity"]


def make_library(n_clips, n_shoots, name, long_names=False, seed=1, partial=0, with_bins=True):
    rnd = random.Random(seed)
    clips, shoots, collections = [], [], {}
    per = max(1, n_clips // n_shoots)
    k = 0
    for s in range(n_shoots):
        sid = "shoot-%02d" % (s + 1)
        count = per if s < n_shoots - 1 else n_clips - k
        anam_shoot = s % 3 == 2
        word = SHOOT_WORDS[s % len(SHOOT_WORDS)]
        title = "Day %d – %s%s" % (s + 1, word, ", anamorphic" if anam_shoot else "")
        scenes, sc_clips = [], []
        n_sc = 1 + (count > 6) + (count > 14)
        ids = []
        for c in range(count):
            cid = "C%04d" % (100 + k)
            label, anam, aspect, nframes = pic_meta(k if not anam_shoot else (k // 4) * 4 + 3)
            dur = round(rnd.uniform(1.5, 95.0), 3)
            flags = []
            r = rnd.random()
            if r < 0.06: flags.append("shaky-start")
            elif r < 0.09: flags.append("overexposed")
            elif r < 0.11: flags.append("very-short"); dur = round(rnd.uniform(0.6, 1.4), 3)
            tags = ["camera:A-CAM", "log:S-Log3", "anamorphic" if anam else "spherical"] + rnd.sample(TAGS, 3)
            nm = cid + ".MP4"
            if long_names:
                nm = "%s_%s_take%02d_with_a_rather_long_descriptive_file_name.MP4" % (cid, word.replace(" ", "_"), c + 1)
            pending = partial and k >= n_clips - partial
            clip = {
                "id": cid, "name": nm,
                "source": {"path": "footage/" + nm},
                "done": ["probe"] if pending else ["probe", "thumbnail", "decode", "quality", "audio"],
                "facts": {"duration_s": dur, "video": {"width": 3840, "height": 2160, "fps": 23.976},
                          "camera": {"model": "A-CAM"},
                          "log": {"gamma": "S-Log3", "is_log": True}},
                "display": {"aspect": aspect, "squeeze_applied": 1.6 if anam else 1.0},
                "analysis": {"anamorphic": {"is_anamorphic": anam, "confidence": round(rnd.uniform(0.7, 0.97), 2) if anam else 0.05},
                             "audio": {"integrated_lufs": round(rnd.uniform(-40, -18), 1)}},
                "flags": flags,
                "tags": {"auto": tags, "model": [], "user": []},
                "shoot": sid,
                "rating": 0,
            }
            if not pending:
                clip["thumbnail"] = {"path": "thumbs/%s.jpg" % label}
                clip["strip"] = {"path": "strips/%s.jpg" % label, "count": nframes, "cols": nframes, "rows": 1,
                                 "times": [round(dur * q / nframes, 3) for q in range(nframes)]}
            if with_bins:
                clip["binId"] = str(10 + k)
            clips.append(clip)
            ids.append(cid)
            for t in tags + (["needs-attention"] if flags else []):
                collections.setdefault(t, []).append(cid)
            k += 1
        size = max(1, math.ceil(len(ids) / n_sc))
        for q in range(0, len(ids), size):
            scid = "%s/scene-%02d" % (sid, q // size + 1)
            part = ids[q:q + size]
            for cid in part:
                next(c for c in clips if c["id"] == cid)["scene"] = scid
            scenes.append({"id": scid, "title": "%02d:%02d · %s" % (9 + q // size, (q * 7) % 60, word), "clips": part})
        shoots.append({"id": sid, "title": title, "clips": ids, "scenes": scenes if len(scenes) > 1 else []})
    pretty = {"has-faces": "Has faces", "has-animals": "Has animals", "needs-attention": "Needs attention",
              "anamorphic": "Anamorphic", "low-light": "Low light", "interior-or-night": "Interior or night",
              "exterior": "Exterior", "spherical": "Spherical lens"}
    cols = [{"id": "tag:" + t, "title": pretty.get(t, t.replace(":", ": ").capitalize()), "kind": "tag", "tag": t,
             "clips": c} for t, c in collections.items()]
    order = ["needs-attention", "has-faces", "anamorphic", "has-animals", "low-light", "interior-or-night", "exterior"]
    cols.sort(key=lambda c: (order.index(c["tag"]) if c["tag"] in order else 99, c["title"]))
    wide = [s["id"] for i, s in enumerate(shoots) if i % 3 != 2]
    scope = [s["id"] for i, s in enumerate(shoots) if i % 3 == 2]
    docs = [{"id": "doc-wide", "file": name + " - 16x9.kdenlive",
             "profile": {"name": "UHD 16:9 3840x2160 23.976p", "display_aspect": "16:9", "fps": 23.976},
             "bins": [{"shoot": s} for s in wide]}]
    if scope:
        docs.append({"id": "doc-scope", "file": name + " - 2.39.kdenlive",
                     "profile": {"name": "UHD 2.39:1 3840x1606 23.976p", "display_aspect": "2.39:1", "fps": 23.976},
                     "bins": [{"shoot": s} for s in scope]})
    att = [{"clip": c["id"], "flags": c["flags"]} for c in clips if c["flags"]]
    return {
        "schema": "kdenlive-agentic/ingest-library", "version": 2,
        "library": {"name": name, "root": ROOT_REL},
        "status": {"state": "running" if partial else "done"},
        "clips": clips,
        "groups": {"shoots": shoots},
        "collections": cols,
        "plan": {"documents": docs},
        "summary": {"clips": len(clips), "duration_s": round(sum(c["facts"]["duration_s"] for c in clips), 1),
                    "needs_attention": att},
    }


def fixture(lib, ok=True, delay=150, error="", busy=False, busy_text="", card=None, extra=None):
    f = {"library": {"id": "demo", "name": lib["library"]["name"] if lib else "New library",
                     "summary": {"clips": len(lib["clips"]) if lib else 0,
                                 "shoots": len(lib["groups"]["shoots"]) if lib else 0}},
         "status": {"format": "3840x2160", "fps": "23.976", "pipeline": "S-Log3 > Rec.709"},
         "busy": busy, "busyText": busy_text,
         "messages": [],
         "toolResponses": {
             "library.get": {"ok": ok, "result": {"library": lib} if ok else {}, "error": error, "delayMs": delay},
             "library.open_clip": {"ok": True, "result": {"opened": True}},
             "library.rename_clip": {"ok": True, "result": {"name": "renamed"}},
             "library.tag_clips": {"ok": True, "result": {"count": 1}},
             "library.rate_clips": {"ok": True, "result": {"count": 1}},
             "library.reveal": {"ok": True, "result": {}},
             "library.select": {"ok": True, "result": {}},
             "sequence.insert_clip": {"ok": True, "result": {"clipId": 12}},
             "ui.end_clip_drag": {"ok": False, "error": "unknown tool ui.end_clip_drag"},
         }}
    if card:
        f["messages"].append(card)
    if extra:
        f.update(extra)
    return f


def write(name, obj, compact=False):
    with open(os.path.join(HERE, name), "w") as fh:
        if compact:
            json.dump(obj, fh, separators=(",", ":"), ensure_ascii=False)
        else:
            json.dump(obj, fh, indent=1, ensure_ascii=False)
        fh.write("\n")


def real_fixture(libdir, out):
    """Real-footage fixture: library.json of an ingest run, root made absolute (kept outside the repository)."""
    with open(os.path.join(libdir, "library.json")) as fh:
        lib = json.load(fh)
    lib["library"]["root"] = os.path.abspath(libdir)
    for i, c in enumerate(lib["clips"]):
        c.setdefault("binId", str(10 + i))
    f = fixture(lib)
    card_ids = [c["clip"] for c in lib.get("summary", {}).get("needs_attention", [])][:6] or [c["id"] for c in lib["clips"][:6]]
    f["messages"].append({"kind": "card", "card": "library", "state": "live",
                          "payload": {"title": "Clips that need attention", "subtitle": "%d clips" % len(card_ids),
                                      "clips": card_ids}})
    with open(out, "w") as fh:
        json.dump(f, fh, indent=1, ensure_ascii=False)


def main():
    if "--real" in sys.argv:
        real_fixture(sys.argv[sys.argv.index("--real") + 1], sys.argv[sys.argv.index("--out") + 1])
        return
    if "--no-pictures" not in sys.argv:
        make_pictures()
    typical = make_library(48, 5, "Family footage")
    sel = ["C0100", "C0101", "C0104", "C0109", "C0112", "C0130"]
    for c in typical["clips"]:   # the card's selection really is "close-ups with faces"
        if c["id"] in sel and "has-faces" not in c["tags"]["auto"]:
            c["tags"]["auto"].append("has-faces")
    for col in typical.get("collections", []):
        if col.get("tag") == "has-faces":
            col["clips"] = [c["id"] for c in typical["clips"] if "has-faces" in c["tags"]["auto"]]
    write("library-typical.json", fixture(typical))
    write("library-first.json", fixture(None, ok=True, extra={"toolResponses": {"library.get": {"ok": True, "result": {"library": None}}}}))
    write("library-loading.json", fixture(typical, delay=600000))
    write("library-ingesting.json", fixture(make_library(48, 5, "Family footage", partial=14, with_bins=False),
                                            busy=True, busy_text="Extracting frames 34 / 48"))
    write("library-dense.json", fixture(make_library(500, 20, "Two years of weekends, all cameras", long_names=True, seed=7)), compact=True)
    write("library-error.json", fixture(typical, ok=False, error="Could not read library.json: the library folder is not reachable"))
    write("library-busy.json", fixture(typical, busy=True, busy_text="Grading shoot 3"))
    write("library-card.json", fixture(typical, card={
        "kind": "card", "card": "library", "state": "live", "text": "",
        "payload": {"title": "Close-ups with faces", "subtitle": "6 clips · shoots 1 and 3", "clips": sel}}))
    write("library-card-done.json", fixture(typical, card={
        "kind": "card", "card": "library", "state": "done",
        "payload": {"title": "Close-ups with faces", "subtitle": "6 clips · shoots 1 and 3", "clips": sel,
                    "summary": "6 close-ups shown; you added 2 to the timeline"}}))


if __name__ == "__main__":
    main()
