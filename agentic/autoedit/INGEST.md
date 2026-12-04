# Ingest

What runs the moment footage is dropped into the chat: the agent starts analysing the files and prepares the
technical set-up while the filmmaker describes what they want.

```
ingest.py PATHS... --library DIR [--jobs N] [--ffmpeg PATH] [--ffprobe PATH]
          [--squeeze 1.6] [--manual-lens-spherical] [--target-lufs -16]
          [--no-vision] [--no-grade] [--no-hw] [--debug]
```

* `PATHS` are files or folders (searched recursively for `.mp4 .mov .mxf .m4v .mts .avi .mkv`).
* stdout: progress as JSON lines, one event per finished unit of work. stderr: diagnostics only.
* `DIR/library.json`: the single description of the library for the interface (schema:
  `ingest/library.schema.json`). `DIR/setup.json`: the set-up plan.
* Dependencies: Python 3.9+, numpy, Pillow, ffmpeg / ffprobe (the application passes its own with `--ffmpeg` /
  `--ffprobe`, or `KDL_FFMPEG` / `KDL_FFPROBE`). Optional: the Apple Vision helper `vision/build/vision_scan`
  (built by `skin.py`), the colour solver `grade.py` + `colorsci.py`.
* Code: `ingest.py` (orchestrator) and `ingest/` (`probe`, `media`, `analyze`, `group`, `colour`, `vision`, `plan`,
  `proc` = every child process: tracked, timed out, killed on cancel).

## Running it from the application

* Start it as a child process (QProcess) and read stdout line by line; never wait for it on the GUI thread.
* **Exit status / terminal event.** Every run ends with exactly one terminal event:
  `done` (exit 0), `failed` (exit 1, `fatal: true`, `reason` `fatal` | `internal`, `message`), `failed` with
  `reason: busy` (exit 3: another ingest holds the library), or `cancelled` (exit 4). `library.json` `status.state`
  says the same (`running` | `done` | `failed` | `cancelled`); earlier runs are kept in `status.history`.
* **Cancel** with `QProcess::terminate()` (SIGTERM; SIGINT works too). Running ffmpeg children are killed at once
  (they run in their own process groups), finished work is saved (thumbnails included), `cancelled` is emitted. A
  later run on the same library resumes: only unfinished work is done. A hard kill (SIGKILL) leaves `state: running`
  with no lock holder: treat that as interrupted and re-run.
* **One run per library.** `DIR/.lock` is held with `flock` for the whole run; a second ingest on the same library
  exits at once with `failed` / `busy` (it would otherwise delete frames the first one is writing). Queue new drops and
  run them when the current run ends (it is incremental, so the re-run only does the new files).
* **Tools.** `--ffmpeg` / `--ffprobe` (or `KDL_FFMPEG` / `KDL_FFPROBE`) must name executables: a wrong path is a
  `failed` event, never a silent fall-back to another ffmpeg. Fall-backs (`/opt/homebrew/bin`, `/usr/local/bin`,
  `PATH`) are used only when nothing was given.
* **Inputs.** Missing paths, files that are not video, and folders without video give `warning` events; no video at
  all is `failed`. A clip whose source file has gone since an earlier run is marked `missing: true`, reported in a
  `warning` and in `summary.missing`, and left out of groups, tags and the plan.
* **Timeouts.** Every child process has one (probe 60 s, thumbnail 60 s, decode 1x (keyframes) or 3x (full) the clip
  duration + 120 s, loudness 2x + 120 s, rtmd 1x + 120 s, vision 120 s + 3 s per frame): a hung file becomes a per-clip
  `error`, the run goes on.
* **Any path works.** The library folder and source files may contain spaces, non-ASCII, `, ' [ ] ; %`: ffmpeg never
  sees the library path inside a filter graph or an image pattern (outputs are written relative to the library
  folder under plain clip ids; LUTs with odd paths are copied to a private temporary folder; the colour solver gets a
  plain-named link to the frames). Clip ids are the file stem with other characters than `A-Za-z0-9_.-` replaced by `_`.

## Stages

| stage | what | per | cost |
|---|---|---|---|
| a probe | ffprobe facts; Sony NonRealTimeMeta XML (model, local capture time with UTC offset, capture fps, timecode); first `rtmd` packet (gamma/gamut, ISO, gain, shutter, iris, WB mode and kelvin) | clip | ~0.1 s |
| d anamorphic | from stage a (see below) | clip | 0 |
| b thumbnail | keyframe seek to the middle, 480 px, display transform, de-squeezed | clip | ~0.3 s |
| c groups | shoots and scenes from capture times; emitted as soon as every clip is probed | library | ms |
| b decode | ONE decode with three outputs: log frames 960 px at 1 fps (1 per ceil(d/300) s for clips over 5 min) for the colour solver; the skim strip (N = clamp(ceil(d/1.5), 8, 48) frames, 240 px, display transform, de-squeezed, one sprite JPEG); motion samples 128 px grey (to a temporary file read back as a uint8 memory map). **Keyframes only** (`-skip_frame nokey`) when the clip has a keyframe at least every second and is >= 12 s (Sony XAVC S: every 12 frames), with an extra 4 fps motion pass over the first and last 4 s; otherwise every frame. VideoToolbox first, software fallback. `strip.decoder` says which was used | clip | ~5 s per minute of 4K (was ~21 s) |
| e audio | EBU R128 integrated, range, true peak, momentary series (audio only); full rtmd series to `rtmd/<id>.json` | clip | ~1 s |
| f quality | exposure (scene stops from S-Log3 frames), sharpness, shake (phase correlation on the motion samples) | clip | ~0.3 s |
| h grade | `grade.measure_clip` per clip in the pool, `grade.solve` once per library (shoots = our shoots), one 33^3 `.cube` per clip | clip + library | ~2 s / clip |
| g vision | `vision_scan --requests face,animals` on 8 frames per clip | library | ~6 s |
| g tags | factual tags and tag collections | library | ms |
| i plan | documents, profiles, bins, string-outs, placement, LUT and gain per clip -> `setup.json` | library | ms |

Order of work: probes run in the main pool (`--jobs` workers); as soon as a clip is probed its thumbnail is queued in
a second, smaller pool (`jobs/2`), so the first pictures arrive within a second or two without delaying the other
probes. When every probe is in, the grouping is computed and emitted; then decode and audio are queued shoot by shoot
(whole shoots complete early). Grade measurement runs at most 2 at a time (grade.py peaks at ~620 MB per clip). Every
per-clip job is guarded: an exception becomes an `error` event for that clip, never the end of the run.

Clips without `facts` failed at the probe (their `errors` say why, and `summary.failed` lists them): nothing else is
known about them, so the interface should show them as failed files, not as clips. `missing: true` clips are kept for
reference only.

**Incremental.** Each clip keeps `done: [stage, ...]`. A clip is identified by its absolute path; if its size or
modification time changed, all its stages are redone. Re-running with new files does only the new work (library-level
steps -- groups, tags, grade solve, plan -- are always recomputed; they are cheap except the LUT bake, ~10 s for 48
clips). Language-model tags (`tags.model`) are preserved across runs.

### Decisions and their evidence

* **Grouping** (`ingest/group.py`). The prototype evaluation under `scratchpad/proto/group-*` compared capture-time,
  camera-settings, colour/audio and visual-embedding groupings; capture time alone (idle gap > 2 h between the end of
  a clip and the start of the next, per camera body) recovers the five shoots exactly over a wide threshold plateau and
  only needs stage a. Scenes: idle gap > 5 min, lens change (anamorphic / spherical) or WB setting jump > 1500 K.
  Clips without a clock fall back to file mtime - duration. Visual similarity is not used yet (would only refine
  scenes).
* **Titles** are factual: local date, time of day, exterior / interior / low light (from EV100 = log2(N^2/t) -
  log2(ISO/100) when the lens reports its aperture; >= 11 exterior, <= 8 interior, <= 6 low light), WB kelvin class,
  anamorphic count. The camera clock can be in the wrong time zone (this test library: "03:20" on clearly sunlit
  footage): the time of day is shown only for a camera body whose clock is trusted (see Clock verdicts).
  Nobody is ever named or described.
* **Anamorphic.** The squeeze cannot be read from the file; it is a setting (`--squeeze`, default 1.6). Evidence in
  order: container SAR != 1 (0.97, no de-squeeze needed); Sony rtmd without an iris value = lens without electronic
  contacts (0.85 when `manual lens = anamorphic`, the default for this kit; 0.35 otherwise); Sony with iris = spherical
  (0.9); other cameras: `null` with a reason, never a guess. Image evidence (oval highlights) is not implemented:
  the prototype needs OpenCV.
* **Log format** from rtmd gamma; otherwise from stream transfer tags (HLG, PQ); a `bt709` tag alone is reported as
  `known: false` and flagged `unknown-log-format` (log cameras often tag bt709).
* **Audio.** Suggested gain = target (-16 LUFS) - integrated, limited so true peak stays <= -1 dBTP, clamped +-20 dB;
  below -50 LUFS no gain (`near-silent`). The class (speech or activity / loud events / ambience) is a rough estimate
  from the momentary series (share of 400 ms windows 10 LU above the floor, and their modulation).
* **Quality flags.** `very-short` (< 2 s, high: excluded from string-outs); `underexposed` (median < -3 stops and p95
  < -0.5); `overexposed` (median > +3 stops or > 25 % at sensor clip); `possibly-soft` (< 55 % of the shoot's median
  sharpness -- relative, cheap, low severity); `shaky` (most of a clip of >= 2 s); `audio-clipping`; `silent-audio`;
  `unknown-log-format`; `lens-unknown`; `shaky-start` / `shaky-end` only when longer than 2.5 s. Tag
  `needs-attention` = any flag of medium or high severity.
* **Record-button shake is a trim, not a flag.** Direction-changing global motion above 1.2 % of the width per 1/4 s
  for >= 0.5 s at either end of a clip is expected on almost every hand-held clip (37 of 48 here). It is cut from
  `usable_s` silently and listed in `trims` (and in the string-out items' `trimmed`); the set-up card can show it as a
  fact. On the test library 9 clips carry flags (was 36). Calibration: against the motion-stability prototype's
  start / end disturbances the summed error over 48 clips is 52 s (the earlier whole-clip 4 fps analysis: 57 s); at the
  keyframe rate alone (2 fps) it was 74-89 s, hence the 4 fps ends pass.
* **Clock verdicts** are per camera body and kept across runs in `library.json` `clocks`
  (`{"<device>": {"state": "trusted"|"doubtful"|"unknown", "evidence": "..."}}`). `doubtful`: some clip says night by
  the clock while its exposure says bright light; it is sticky. `trusted` needs positive evidence: a bright exterior
  clip (EV100 >= 11) at a clock hour of 08:00-17:59. Time of day appears in titles and tags only for `trusted` bodies,
  so a first small drop never shows a time of day that a later drop would take back (a single C0074 drop used to say
  "early morning"; it now says "Sun 29 Nov – low light"). On the test library the body is `doubtful` (date only).
  Titles never say "night" twice: low light is "low light". If a shoot title the user may already have seen does
  change (matched by clip membership, since shoot ids are renumbered when earlier shoots arrive), a `titles-changed`
  event is emitted before the next `groups` event.
* **Tags** for camera movement are `motion:steady` / `motion:handheld` (`camera:` is only the camera model).
* **Grade.** `ingest/colour.py` is the only place that touches the colour team's code: it writes `DIR/clips.json`
  in the analysis-cache layout (so `grade.py all DIR OUT` also works by hand), detects which modules exist
  (`tools.colour` in library.json; `colorist.py` is detected and reported, `grade.py` is still the solver), and
  never lets an import error stop ingest.

## Events (stdout, JSON lines)

Every event has `event`, `t` (seconds since start), `seq`. Paths are relative to DIR unless noted.

| event | fields |
|---|---|
| `start` | `library` (abs), `files`, `new`, `cached`, `jobs`, `warnings` |
| `probe` | `clip`, `name`, `duration_s`, `width`, `height`, `fps`, `camera`, `log`, `iso`, `capture_local`, `anamorphic{is_anamorphic, confidence, squeeze, reason}` |
| `thumbnail` | `clip`, `path`, `w`, `h`, `at_s`, `look` |
| `stage` | `stage`, `state: done` |
| `groups` | `shoots[{id, title, clips, scenes[{id, title, clips, split}]}]`; sent again at the end with `final: true` |
| `titles-changed` | `shoots[{id, old, new}]`: a shoot title shown in an earlier run or event changed |
| `strip` | `clip`, `path`, `count`, `cols`, `rows`, `frame_w`, `frame_h`, `times` |
| `frames` | `clip`, `dir`, `count`, `step_s` |
| `measure` | `clip`, `exposure_p50_stops`, `sharpness`, `shaky_start_s`, `shaky_end_s` |
| `audio` | `clip`, `integrated_lufs`, `true_peak_dbtp`, `range_lu`, `class`, `suggested_gain_db` |
| `vision` | `clips`, `faces`, `animals` (counts) |
| `grade` | `clip`, `lut`, `exposure`, `neutral`, `notes`, `cached` (true when the solve was skipped) |
| `tags` | `collections[{id, title, count}]` |
| `summary` | `clips` (analysed), `duration_s`, `shoots[]`, `cameras`, `log_formats`, `anamorphic[{clip, confidence}]`, `needs_attention[{clip, flags}]`, `errors`, `failed[{clip, name, reason}]` (no facts: not even probed), `missing` -- the ingest card's closing summary |
| `plan` | `path` (abs), `documents[{id, file, profile, sequences}]` |
| `done` | `seconds`, `library`, `timing{stage: {busy_s, first_t, last_t, units}}`, `load` -- terminal, exit 0 |
| `cancelled` | `seconds`, `reason` (`SIGTERM`/`SIGINT`), `library`, `done{stage: units}` -- terminal, exit 4 |
| `failed` | `fatal: true`, `reason` (`fatal` / `internal` / `busy`), `message` -- terminal, exit 1 (busy: 3) |
| `error` | `clip?`, `stage`, `message` -- the clip keeps going with its other stages |
| `warning` | `path`, `reason`, `clip?` -- missing / unsupported inputs, sources that have gone |

## library.json

```jsonc
{
 "schema": "kdenlive-agentic/ingest-library", "version": 2,
 "library": {"name": "library", "root": "/abs/DIR", "sources": ["/abs/footage"],
             "settings": {"squeeze": 1.6, "manual_lens_is_anamorphic": true, "target_lufs": -16, "jobs": 8}},
 "status": {"state": "done", "seconds": 86.1, "files": 48, "new": 48, "jobs": 8, "load": [140.4, 128.2, 135.7],
            "timing": {"decode": {"busy_s": 325.3, "first_t": 13.9, "last_t": 73.3, "units": 48}},
            "history": [{"state": "cancelled", "reason": "SIGTERM", "seconds": 4.0}]},
 "tools": {"ffmpeg": "...", "ffprobe": "...", "colour": {"solver": "grade.py measure_clip/solve", "colorist": false}, "vision": "..."},
 "clips": [{
   "id": "C0091", "name": "C0091.MP4",
   "source": {"path": "/abs/footage/C0091.MP4", "size": 159000000, "mtime_ns": 0},
   "done": ["probe", "thumbnail", "decode", "quality", "audio", "rtmd", "grade-measure", "vision"],
   "facts": {"duration_s": 12.512, "video": {"codec": "h264", "width": 3840, "height": 2160, "fps": 23.976, "fps_rational": "24000/1001", "sar": 1.0},
             "audio": {"codec": "pcm_s16be", "channels": 2, "sample_rate": 48000},
             "creation_time_utc": "...", "capture_local": "2026-01-01T10:00:00+00:00", "timecode": "...",
             "camera": {"make": "Sony", "model": "ILCE-6500", "source": "sony-rtmd",
                        "settings": {"gamma": "S-Gamut3.Cine/S-Log3", "iso": 3200, "shutter": "1/50", "wb_mode": "preset", "wb_kelvin": 3200}},
             "log": {"gamma": "S-Log3", "gamut": "S-Gamut3.Cine", "known": true, "is_log": true}, "ev100": null},
   "display": {"aspect": 2.8444, "squeeze_applied": 1.6},
   "thumbnail": {"path": "thumbs/C0091.jpg", "w": 480, "h": 168, "at_s": 6.256, "look": "display transform"},
   "strip": {"path": "strips/C0091.jpg", "count": 9, "cols": 9, "rows": 1, "frame_w": 240, "frame_h": 84, "times": [0, 1.39, "..."], "decoder": "videotoolbox keyframes"},
   "frames": {"dir": "frames_log/C0091", "count": 12, "step_s": 1, "w": 960, "h": 540, "look": "camera (as recorded)"},
   "analysis": {"anamorphic": {"is_anamorphic": true, "confidence": 0.85, "squeeze": 1.6, "needs_desqueeze": true, "reason": "the lens reports no aperture: ..."},
                "audio": {"integrated_lufs": -54.6, "class": "near-silent", "suggested_gain_db": 0.0},
                "image": {"stops_p50": 0.85, "sharpness": 0.19}, "motion": {"fps": 2.0, "ends_from": "ends pass 4/s", "shaky_start_s": 0, "shaky_end_s": 0.75},
                "rtmd": {"path": "rtmd/C0091.json", "changed": []}, "vision": {"faces_frac": 0, "animals_frac": 0}},
   "grade": {"kind": "technical-base", "lut": "grade/luts/C0091.cube", "params": {"exposure": -1.17, "neutral": [0.01, -0.02]}},
   "flags": [],
   "usable_s": [0.0, 11.76],
   "trims": [{"what": "shaky-end", "span_s": [11.76, 12.512]}],
   "tags": {"auto": ["camera:ILCE-6500", "anamorphic", "lens:manual", "log:S-Log3", "iso:mid", "low-light", "motion:steady"], "model": []},
   "shoot": "shoot-05", "scene": "shoot-05/scene-01"}],
 "groups": {"shoots": [{"id": "shoot-05", "title": "Thu 1 Jan – low light, anamorphic",
                        "clips": ["C0091", "..."], "scenes": [{"id": "shoot-05/scene-01", "title": "10:00 · anamorphic", "clips": ["C0091"], "split_reason": "first clip"}],
                        "facts": {"local_date": "2026-01-01", "time_of_day": null, "clock_doubt": true}}]},
 "collections": [{"id": "tag:anamorphic", "title": "Anamorphic", "kind": "tag", "tag": "anamorphic", "source": "ingest", "clips": ["C0058", "..."]}],
 "summary": {"clips": 48, "shoots": ["..."], "anamorphic": ["..."], "needs_attention": ["..."], "errors": [], "failed": [], "missing": []},
 "plan": "same object as setup.json"
}
```

Strip geometry: frame `i` of a strip is the rectangle `(i % cols * frame_w, i // cols * frame_h, frame_w, frame_h)` of
the sprite and shows source time `times[i]`. For skimming map the pointer's x fraction `f` to `i = floor(f * count)`.
Thumbnails and strips are already de-squeezed and display-transformed; log frames are not (they are the solver's input).

## setup.json (the plan)

Not executed by ingest. One document per frame format (all sequences of a Kdenlive document share one profile):
`wide` (16:9, e.g. 3840x2160 23.976p) and `scope` (2.39:1, 3840x1606) when a shoot is mostly anamorphic; a shoot goes
to one document as a whole. Per document: `profile`, `colour_pipeline`, `bins` (one per shoot, sub-folders per scene
when there are several), `sequences` (one string-out per shoot: usable clips in shooting order, `in_frame` /
`out_frame` inclusive at the document rate, shaky ends trimmed, `excluded` with reasons), and `clips{id: {source,
placement{source_display_aspect, desqueeze, mode fit|fill, crop sides|top-bottom, letterbox}, lut, audio_gain_db}}`.
Document file names are `<library> - 16x9.kdenlive` / `<library> - 2.39.kdenlive`; when two documents share a frame
shape (e.g. a 23.976p and a 29.97p shoot) the rate is added (`<library> - 16x9 29.97p.kdenlive`), and names are
de-duplicated. `steps` lists the intended tool calls in order (`project.create`, `library.bin_create`, `grade.apply_base`,
`audio.set_gain`, `sequence.create_string_out`): names to be aligned with the application's tool registry.
Anamorphic clips inside a 16:9 shoot are letterboxed (`fit`), overridable in the set-up card.

## Verification on the test library (48 clips, 20 min, 3840x2160 23.976p, 13 GB)

All checked against the known facts: five shoots C0056-C0066, C0067-C0075, C0076-C0086, C0087-C0090, C0091-C0103
(exact); anamorphic = C0058, C0059, C0091-C0103 (exact, 15 clips, confidence 0.85, no false positives); C0074 flagged
`very-short` and excluded from its string-out; all 48 S-Log3. Shaky-end spans agree with the motion-stability
prototype's tail disturbances (typically 0.5-1.5 s, the record button). Documents planned: 16:9 UHD with four
string-outs, 2.39:1 with one (shoot 5). Thumbnails and strips were inspected by eye.

## Speed

Measured on the M3 Max (48 clips, 20 min, 13 GB of 4K S-Log3) from an empty library. The machine was shared with
other agents the whole time (load average ~115-120 on 16 cores), so these are pessimistic.

| | jobs 8 | jobs 4 | before (jobs 8, load 130-230) |
|---|---|---|---|
| first probe event | 0.5 s | 1.2 s | 1.1 s |
| first thumbnail | 1.4 s | 2.8 s | 10.6 s |
| 10th / all 48 thumbnails | 6.3 s / 31 s | 11.6 s / 46 s | - / 32 s |
| grouping known | 7.5 s | 14.8 s | 10.5 s |
| first strip + log frames | 14.2 s | 21.0 s | 33.9 s |
| all decodes done | 73 s | 123 s | ~150 s |
| total | **86 s** (91 s in a second run) | 134 s | 180 s |
| busy (worker s): decode / thumbnail / probe+rtmd / grade measure / audio | 325 / 115 / 81 / 97 / 55 | 280 / 88 / 80 / 74 / 46 | 665 / 160 / 124 / 97 / 94 |
| peak memory (ingest process) | 1.95 GB | 2.0 GB | 1.7 GB |

Load average 132-140 during the final jobs 8 run, 117-120 during the jobs 4 run. Peak memory did not drop when grade
measurement was limited to 2 at a time (one `grade.measure_clip` alone peaks at ~620 MB): the rest is numpy / Pillow
working memory that the allocator keeps. It no longer grows with clip length (motion and rtmd are streamed through
files). Not investigated further.
Re-run with nothing new: 0.2-0.3 s (load 148-205). The library-level solve is cached under `grade_key` (a fingerprint
of the measured stats files, shoot membership and solver) and skipped when unchanged; `grade` events are then
re-emitted with `cached: true`. Three clips: ~14 s (was 50-59 s).

What changed: the decode reads only keyframes for clips with short GOPs (2 per second on this camera), a tenth of the
decoding (all 48 keyframe passes alone take 17 s at 8 in parallel); thumbnails follow their own probe in a separate
pool.

What bounds it now (in this order): (1) under this load, CPU contention: the 325 worker-seconds of decode are mostly
waiting, a single keyframe pass takes ~5 s alone for a minute of 4K; (2) the grade measurement (`grade.measure_clip`
re-reads the log frames through ffmpeg and works in float64: 84 worker-s, ~620 MB per clip; colour team's code), then
the vision scan and the solve + bake (~13 s at the end, after the last decode); (3) 14 clips under 12 s still get a full decode (cheap). On an idle machine the
total should be well under a minute, but that was not measured: the machine was never idle today. Not done: GPU
scaling (`scale_vt`; measured no gain, the hardware decoder is the bound for full decodes), sharing frames with the
solver in memory (needs a grade.py API change), lazy LUT bake.
