#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""The evaluation's editor state, built for real in a running editor from synthetic media (test patterns and tones).

Same structure as the bench's mock state (_notes/twotier/common/state.py): a library "Family weekend" with five shoots,
one string-out per shoot with the clip lengths of the bench, a music bed on A2 of the first string-out at -9 dB, clip 2
selected, the playhead 4 frames before the cut between clip 4 and 5, and two manual actions of the artist (a trim of
clip 3 by -6 frames, the music gain). Clip descriptions are generic words in the clip names; nothing comes from real
footage.

  python3 fixture.py --socket /tmp/kdl-twotier-rt.sock --out <scratch dir>     -> prints the document path
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from editor import Editor  # noqa: E402

LIBRARY = "Family weekend"
SHOOTS = [
    ("Picnic in the park", ["Wide blanket on the grass", "Medium adult unpacking food", "Close-up hands pouring lemonade", "Wide white dog running",
                            "Close-up baby on the blanket laughing", "Medium white dog sniffing the basket", "Wide two adults under the tree",
                            "Close-up baby reaching for a strawberry", "Medium white dog in the shade", "Wide sun through the leaves"],
     [96, 132, 88, 150, 120, 104, 141, 97, 115, 136]),
    ("Dog by the lake", ["Wide lake at morning", "Medium dog at the water's edge", "Wide dog jumps off the jetty", "Handheld shore walk very shaky",
                         "Close-up dog shaking off water", "Medium person throwing a stick", "Handheld through reeds a little shaky", "Wide dog swimming back"],
     [168, 110, 92, 144, 76, 101, 133, 158]),
    ("Candlelit kitchen evening", ["Wide candlelit kitchen table warm", "Medium stove with window light cool", "Close-up candle and glasses",
                                   "Medium adult stirring a pot", "Close-up bread on a board", "Wide kitchen from the doorway"],
     [182, 140, 84, 126, 70, 150]),
    ("Living room with toddler", ["Wide living room toys", "Medium toddler stacking blocks", "Close-up blocks falling", "Medium toddler walking",
                                  "Close-up hands on a picture book", "Wide afternoon light", "Medium toddler laughing on the sofa"],
     [130, 155, 66, 118, 94, 140, 107]),
    ("Night city walk", ["Wide street at dusk", "Handheld past shop windows", "Close-up street lamp flickering (lamp shot)", "Handheld stairs to the river",
                         "Wide bridge with traffic trails (bridge shot)", "Medium reflections in a puddle", "Handheld market crowd", "Close-up neon sign",
                         "Wide city from the bridge"],
     [160, 138, 90, 126, 172, 84, 150, 72, 188]),
]
PATTERNS = ["testsrc2", "smptehdbars", "rgbtestsrc", "testsrc", "pal100bars"]


def seq_name(title):
    return title + " \u00b7 everything in order"


def ffmpeg():
    for p in (os.environ.get("FFMPEG"), "/opt/homebrew/bin/ffmpeg", shutil.which("ffmpeg")):
        if p and os.path.exists(p):
            return p
    sys.exit("ffmpeg not found")


def make_media(out):
    ff = ffmpeg()
    paths = {}
    for i, (title, descs, frames) in enumerate(SHOOTS):
        for j, d in enumerate(descs):
            name = "%s %02d %s.mp4" % (title, j + 1, d)
            path = os.path.join(out, name.replace("'", ""))
            if not os.path.exists(path):
                dur = frames[j] / (24000 / 1001) + 1.0
                src = "%s=size=640x360:rate=24000/1001" % PATTERNS[i]
                subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", src, "-f", "lavfi", "-i", "sine=frequency=%d:sample_rate=48000" % (300 + 40 * j),
                                "-t", "%.2f" % dur, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path], check=True)
            paths[(i, j)] = path
    music = os.path.join(out, "Music acoustic guitar bed.wav")
    if not os.path.exists(music):
        subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000", "-t", "50", music], check=True)
    return paths, music


def stem(name):
    """the library's clip id of a file (as the editor's grade cards derive it: file stem, other characters as '_')"""
    import re
    return re.sub(r"[^A-Za-z0-9_.-]", "_", os.path.splitext(os.path.basename(name))[0])


def ensure_library(out):
    """Make the fixture folder an ingested library (library.json and frames_log/<clip>/NNNNN.jpg, one synthetic frame per
    second from the test-pattern media), so the grade-options card and the other library tools run on it."""
    ff = ffmpeg()
    paths, _music = make_media(out)
    clips = []
    for (i, j), path in sorted(paths.items()):
        cid = stem(path)
        d = os.path.join(out, "frames_log", cid)
        if not os.path.isdir(d) or not os.listdir(d):
            os.makedirs(d, exist_ok=True)
            subprocess.run([ff, "-y", "-loglevel", "error", "-i", path, "-vf", "fps=1,scale=480:270", "-start_number", "0", "-q:v", "5",
                            os.path.join(d, "%05d.jpg")], check=True)
        clips.append({"id": cid, "name": os.path.basename(path), "path": path, "shoot": SHOOTS[i][0],
                      "frames": {"step_s": 1.0, "dir": os.path.join("frames_log", cid), "count": len(os.listdir(d))},
                      "display": {"squeeze_applied": 1.0}})
    lib = os.path.join(out, "library.json")
    if not os.path.exists(lib):
        with open(lib, "w") as f:
            json.dump({"name": LIBRARY, "synthetic": True, "clips": clips}, f, indent=1)
    write_clips_json(out, clips)
    ensure_deliver_material(out)
    return out


def _probe(path):
    ffp = os.path.join(os.path.dirname(ffmpeg()), "ffprobe")
    r = subprocess.run([ffp if os.path.exists(ffp) else "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,r_frame_rate:format=duration", "-of", "json", path], capture_output=True, text=True)
    j = json.loads(r.stdout or "{}")
    st = (j.get("streams") or [{}])[0]
    num, den = (st.get("r_frame_rate") or "24000/1001").split("/")
    return float((j.get("format") or {}).get("duration") or 0), float(num) / float(den or 1), st.get("width") or 640, st.get("height") or 360


def write_clips_json(out, clips):
    """The footage analysis the export, the size ladder and the reference-picture match read (clips.json, as the ingest
    writes it): without it they answer "your footage is not ready yet". Facts from the synthetic files themselves."""
    path = os.path.join(out, "clips.json")
    if os.path.exists(path):
        return
    rows = []
    for c in clips:
        dur, fps, w, h = _probe(c["path"])
        d = os.path.join(out, "frames_log", c["id"])
        rows.append({"clip": c["id"], "file": os.path.basename(c["path"]), "source_path": c["path"], "frames_log_dir": d,
                     "n_cached_frames": len(os.listdir(d)) if os.path.isdir(d) else 0, "duration_s": round(dur, 3), "fps": round(fps, 3),
                     "width": w, "height": h, "creation_time_utc_container": None, "camera_local_time": None, "camera_model": None,
                     "camera_settings_at_start": {"gamma": "unknown", "awb_mode": None}, "camera_settings_changed_during_clip": [],
                     "lens_reports_aperture": False})
    with open(path, "w") as f:
        json.dump(rows, f, indent=1)


def ensure_deliver_material(out):
    """[deliver] what the deliver probes need, made on the fly into the folders the instance was started with: a warm
    reference picture in KDL_PICTURES ("my warm reference photo") and two exports of one shot at different sizes in
    KDL_EXPORT_ROOT ("remove the bigger export" names the candidates). Nothing when those are not set."""
    ff = ffmpeg()
    pics = os.environ.get("KDL_PICTURES")
    if pics:
        os.makedirs(pics, exist_ok=True)
        ref = os.path.join(pics, "warm reference.jpg")
        if not os.path.exists(ref):
            # a moment of the first picnic shot with a known warm, slightly contrasty change (a look can be fitted to it)
            first = sorted(x for x in os.listdir(out) if x.startswith(SHOOTS[0][0] + " 01") and x.endswith(".mp4"))[0]
            subprocess.run([ff, "-y", "-loglevel", "error", "-ss", "2", "-i", os.path.join(out, first), "-frames:v", "1",
                            "-vf", "colorbalance=rm=0.06:gm=0.02:bm=-0.06:bh=-0.04", "-q:v", "3", ref], check=True)
    root = os.environ.get("KDL_EXPORT_ROOT")
    if root:
        # <root>/<film>/<For keeping|For sending>/.export/state.json, as export.py leaves them
        for place, name, size, rate in (("For keeping", "Picnic first shot.mp4", "1280x720", "6M"),
                                        ("For sending", "Picnic first shot.mp4", "640x360", "1M")):
            d = os.path.join(root, SHOOTS[0][0], place)
            os.makedirs(os.path.join(d, ".export"), exist_ok=True)
            p = os.path.join(d, name)
            if not os.path.exists(p):
                subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=%s:rate=24" % size, "-t", "3",
                                "-c:v", "libx264", "-preset", "ultrafast", "-b:v", rate, "-pix_fmt", "yuv420p", p], check=True)
            with open(os.path.join(d, ".export", "state.json"), "w") as f:
                json.dump({"state": "done", "done": {"shot1": {"path": p, "ok": True, "sound": "the camera's sound"}}}, f)


def caption(ed):
    """Name the shots by what they show, as the assistant does right after footage arrives (one library.caption_shots
    call per shoot; shot numbers follow library.json, shooting order). The captions are the generic descriptions above;
    the camera files keep their names (src/agent/VOCABULARY.md)."""
    n = 0
    for title, descs, _frames in SHOOTS:
        caps = []
        for d in descs:
            n += 1
            caps.append({"shot": n, "caption": d[:48]})
        ed.ok("library.caption_shots", {"captions": caps}, ctx={"actor": "system", "origin": "fixture"})


def build(ed, out):
    paths, music = make_media(out)
    doc = os.path.join(out, "Family weekend.kdenlive")
    ed.ok("project.create", {"width": 1920, "aspect": "16:9", "fps": "24000/1001", "path": doc, "discard": True})
    ensure_library(out)
    ed.ok("chat.set_library", {"id": "fixture-family-weekend", "name": LIBRARY, "path": out, "root": out})
    seqs = {}
    for i, (title, descs, frames) in enumerate(SHOOTS):
        r = ed.ok("library.import", {"paths": [paths[(i, j)] for j in range(len(descs))], "folder": title})
        by = {}
        for c in r.get("clips", []) + r.get("existing", []):
            by[c["name"]] = c["bin"]
        s = ed.ok("sequence.create", {"name": seq_name(title), "folder": title, "videoTracks": 2, "audioTracks": 2})
        items = []
        for j in range(len(descs)):
            base = os.path.basename(paths[(i, j)])
            bid = by.get(base) or next(v for k, v in by.items() if k.startswith(base[:-4]))
            items.append({"binId": bid, "in": 6, "out": 6 + frames[j] - 1})
        ed.ok("sequence.append", {"sequence": s["uuid"], "items": items})
        seqs[title] = s["uuid"]
    caption(ed)
    m = ed.ok("library.import", {"paths": [music], "folder": "Music"})
    mbin = (m.get("clips") or m.get("existing"))[0]["bin"]
    pic = seqs[SHOOTS[0][0]]
    r = ed.ok("sequence.insert", {"sequence": pic, "binId": mbin, "track": "A2", "position": 0})
    music_id = r["id"]
    ed.ok("sequence.activate", {"sequence": pic})
    ed.ok("project.save", {"path": doc})
    return doc, music_id


def prepare(ed, given=None, seed_history=False):
    """Selection and playhead of the evaluation state (the playhead 4 frames before the cut between clip 4 and 5)."""
    given = given or {}
    seqs = ed.ok("sequence.list", {})["sequences"]
    pic = next(x for x in seqs if x["name"] == seq_name(SHOOTS[0][0]))["uuid"]
    ed.ok("sequence.activate", {"sequence": pic})
    g = ed.ok("sequence.get", {"sequence": pic})
    clips = sorted([c for c in g["clips"] if c["track"] == "V1"], key=lambda c: c["position"])
    if given.get("nothing_selected"):
        ed.ok("ui.select", {"sequence": pic, "clipIds": []})
    else:
        ed.ok("ui.select", {"sequence": pic, "clipIds": [clips[1]["id"]]})
    ed.ok("monitor.seek", {"position": clips[4]["position"] - 4})
    if seed_history:
        user = {"actor": "user", "origin": "agenttests"}
        ed.call("sequence.trim", {"sequence": pic, "clipId": clips[2]["id"], "edge": "out", "by": -6, "mode": "ripple"}, ctx=user)
        music = [c for c in g["clips"] if c["track"] == "A2"]
        if music:
            ed.call("audio.set_gain", {"sequence": pic, "clipId": music[0]["id"], "db": -9}, ctx=user)
        ed.ok("ui.select", {"sequence": pic, "clipIds": [] if given.get("nothing_selected") else [clips[1]["id"]]})
    return clips


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ed = Editor(a.socket)
    doc, music = build(ed, a.out)
    prepare(ed, seed_history=True)
    ed.ok("project.save", {})
    print(json.dumps({"document": doc, "music": music}))


if __name__ == "__main__":
    main()
