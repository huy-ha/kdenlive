# colorist.py: the colourist harness

One command-line tool (and the Python API beneath it) through which an agent grades a cut the way a colourist
does: look at the picture and the scopes, measure, adjust, compare shots, verify. Every command prints a few lines
of numbers, and a picture path when it makes one. Pictures go to `<session>/views/NNN-*.jpg`.

Python: `~/kdenlive-wt/_venv/bin/python`. Engine: colorsci.py (GRADE_ENGINE.md). Instruments: scopes.py
(SCOPES.md). Matching: shotmatch.py (SHOTMATCH.md). Looks: looks.py (LOOKS.md). Renderer: render.py (RENDER.md).

## Quick start

```sh
cd ~/kdenlive-wt/agentic/agentic/autoedit
c() { ~/kdenlive-wt/_venv/bin/python colorist.py "$@"; }
S=$AUTOEDIT_SCRATCH
c open $S/colorist/colorist/s3 --edl $S/demo/edit_s3/edl.json --grades $S/demo/grade/grades.json
export COLORIST_SESSION=$S/colorist/colorist/s3      # or pass -s DIR before the command
c status                      # the shots
c view all                    # survey: one grid of every shot
c check                       # QC table, worst first
c view 3 --scopes sheet       # picture + waveform + vectorscope + parade + numbers
c set 4 exposure=-0.2 --note "brighter than its neighbours"
c match 6 5 --refine 2        # suggestion + picture A | B now | B matched
c match 6 5 --refine 2 --apply --note "blacks lifted against #6"
c secondary add 5,6 skin hue_shift=12 chroma_gain=0.95 --note "faces red of the skin line"
c secondary show 5 skin --faces
c look options --shots 1,3,5,9 --rows current,start,look:filmic-soft@0.5,look:filmic-soft@1
c version save graded1 --note "after the first pass"
c undo / c redo
c bake --preview 5            # LUTs + grades for render.py, half-resolution preview of segment 5
c report                      # REPORT.md + report.json with before / after pictures
```

## Session

A directory containing:

| file | contents |
|---|---|
| session.json | cache, squeeze and Vision paths; the sources; the session look; the undo / redo stacks |
| edl.json | copy of the cut. `split` / `set --split` add segment `grade` ids here |
| start.json | the starting grades, copied at `open`. They are never edited |
| grades.json | the grades being edited, in the format `{"version": 2, "grades": {id: grade}}` |
| history.jsonl | every change: seq, time, cmd, target, note, `grades: {id: [before, after]}`, plus undo / redo records |
| versions/NAME.json | saved versions |
| views/ | every picture, numbered in creation order |
| cache/ | preview LUTs (`luts/*.npy`, 33^3, keyed by a hash of the grade and of the content of the look it names, so an edited look file is picked up at once), exact decodes (`frames/*.npy`, float16), key numbers (`keynums.json`) |

## Shot targets

Shot targets are comma-separated, and they can be combined:

- `3` or `#3`: segment number (1-based)
- `2-5`: a range of segments
- `all`
- `C0077`: every segment of that clip
- `C0087@2`: a grade id
- `scene1` or `scene:1`: a scene group (shotmatch.group_scenes: recording time, white-balance mode, exposure jumps)

A change applies to grade ids. Two segments of the same clip share a grade unless you `--split`. The before / after
numbers are printed for the first segment of each grade.

## Pictures and numbers

- Pictures show the final frame. They come from the cached 960x540 log frames (one per second; the nearest cached
  frame is used), are de-squeezed and cropped like render.py, then go through the grade as a 33^3 LUT. `--exact`
  decodes the camera original at the exact time instead (about 1 s the first time, then cached).
- Harness vs renderer: on segment 5 of S3, the mean absolute difference between the harness picture and the
  render.py preview frame is 1.2 8-bit codes. Y' p1/p50/p99 is 8.5/36.1/74.6 in the harness and 8.6/36.2/74.9 in the
  render.
- Every picture, view and set prints the same key numbers, `_kn`:
  `Y' p1/p50/p99 (%)  clip% (any channel >= 98 %)  crush% (Y' < 2 %)  mid Cb/Cr (the low-saturation mid-tones,
  scopes.measure_tonal_balance)  chroma (mean Cb/Cr radius)  skin~ angle(deviation from the 123° line) Y'`. The `~` marks it as approximate.
  Skin is measured inside the Apple Vision face boxes (central 70 %), with a wide gate (OkLCh hue 0-90, C 0.012-0.2,
  L 0.25-0.95). That gate does not depend on the skin qualifier preset. It is NOT skin.py's validated face mask:
  on small, turned or occluded faces it can read 15-20° off (S3 #3, a baby face that looks natural, reads 104°).
  Use it for comparisons between shots, and confirm with `skin.py measure` before you correct skin.

## Command reference

Global options: `-s DIR` (or `$COLORIST_SESSION`). The time a command took goes to stderr. Errors are one line on
stderr, with exit code 2.

### open DIR --edl EDL --grades GRADES [--cache] [--squeeze] [--vision] [--force]
Creates the session. The grades are validated, and every segment must have a grade.

### status
One line per shot: `#n clip in-out scene grade-id [*=touched] summary [! flags]`. Flags are engine warnings from
`prepare_grade` and solver notes containing flag / warn.

### view SHOTS [options]
Writes one picture file (a grid when several shots are given) and prints the key numbers.

| option | meaning |
|---|---|
| `--at mid\|first\|last\|S` | the frame to show; `S` is seconds into the segment |
| `--version V` | `current` (default), `start`, or a saved version |
| `--scopes [sheet\|wave\|vector\|parade\|hist\|hue\|false]` | the scopes.py sheet (bare `--scopes` = sheet), or one instrument beside the picture. Default width 1000 |
| `--ab V` | split screen against version V: left is the shown version, right is V |
| `--vs SHOT` | compare with another shot |
| `--mode split\|side` | layout for `--ab` / `--vs` (default split) |
| `--overlay false` | false colour: <2 % purple, 2-10 blue, 10-20 teal, 41-48 green (mid grey), 60-70 pink (light skin), 90-98 yellow, >98 red |
| `--overlay clip` | dimmed picture: red where a channel is >= 98 %, blue where Y' < 2 %, magenta at the gamut edge |
| `--overlay matte:NAME[:faces]` | the matte of a secondary or of a qualifier preset (skin / sky / foliage), optionally inside the face boxes |
| `--size W`, `--cols N` | picture width and grid columns |
| `--exact` | use the camera original |

With scopes, the scopes are of the shown shot; the picture panel shows the comparison or the overlay.

### measure SHOTS [--at] [--version] [--rect x,y,w,h] [--exact] [--json]
Prints numbers only, five lines per shot:

- the key numbers
- levels: Y' percentiles; clip, any-channel and crush shares; noise in 10-bit codes; banding risk
- zones: the shadows / mids / highlights neutral as Cb, Cr, a*, b* and the cast name
- vector: centre, mean and p99 chroma, share on the skin line
- memory colours: sky and foliage qualifier share, OkLCh hue, chroma and L

`--rect` samples a patch instead. Values all <= 1 are fractions of the picture; otherwise they are pixels of the
960-px picture. For the patch it prints RGB %, Y' ± sd, Cb/Cr, vector angle, chroma, CIELAB, OkLCh and 10-bit codes.
It is also the neutral probe: a second line gives the zone (shadows < 25 % < mids < 70 % < highlights), the per-channel
spread, `neutral_delta` (display-linear log2 R/G, B/G of the patch) and a step `neutral+=` at 0.45 x that residual.
The step is damped because one unit of `neutral` moves display ratios by about 2-2.5 units (tone-scale slope,
Rec.709 vs the Rec.2020 working space; measured on C0087). Apply it, re-measure, repeat: on a test wall patch two
steps took the patch chroma from 0.055 to 0.011. Only use it on something that really is neutral.
`--json` works for both forms (the patch form crashed on numpy arrays before 2026-12-04).

### set SHOTS k=v ... --note WHY [--split]
Value syntax:

- `k=+0.2`, `k=-0.2`, `k+=0.2`, `k-=0.2`: relative
- `k=x1.1`, `k*=1.1`: factor
- `k=1.1`: absolute. A leading sign means relative, so write an absolute negative value as `k:=-3`

Watch out: `exposure=-0.2` is a relative change (-0.2 stop), while `exposure=0.2` sets the exposure to +0.2 EV.
v1 grades sit near -2.7 EV, so this difference is large. The printout always shows before -> after, and an absolute
change of more than 1 stop of exposure (or 10 of temp / tint) prints a `warning:` line saying how to write a
relative change.

Parameters: exposure (exp), temp, tint, shadows (sh), highlights (hl), contrast (con), pivot, saturation (sat),
flare, white_level, hl_knee, shoulder_desat, peak_knee, clip_desat, clip_code, clip_soft, scene_white
(number / auto / none), display_gamma.

Vector parameters take comma-separated values: neutral (wb) = R/G, B/G in log2; black (lift) = 3 values, or one for
all three; balance.shadows / balance.midtones / balance.highlights = temp, tint steps.

After the change the grade is validated (colorsci.validate_grade), and the command prints the parameter changes and
the before / after key numbers. `--split` first gives every targeted segment its own grade id `<clip>@<n>`.

### secondary add|edit|remove|show SHOTS NAME [params] [--qualifier skin|sky|foliage] --note WHY
Params: hue_shift (OkLCh degrees; 12 moved the vectorscope angle by about 3°), chroma_gain, lightness_gain,
lightness_offset, strength, and `q.<field>=v` to override a qualifier field (`q.hue=36`, `q.hue_width=24`).

`show` writes the picture next to its matte and prints the matte share. The matte is computed on the picture
graded without this secondary and the ones after it. `--faces` multiplies the matte by the face boxes; `--exact` uses
the camera original. Secondaries are per-pixel colour operations stored in the grade. A face window cannot be
stored in a grade: `--faces` is for looking only.

### copy SRC DST --note WHY [--params a,b]
Sets DST's parameters to SRC's absolute values: all engine parameters, or `--params`.

### ripple SRC DST --note WHY [--params a,b] [--base start|VERSION]
Applies SRC's change since `--base` to DST as a relative change: added, or multiplied for contrast and saturation.
Without `--params` it uses every parameter that changed.

### match A B [--refine N] [--apply --note WHY] [--force]
Runs shotmatch: signatures over 3 cached frames per segment, `compare`, then the first-order moves or `refine` (N
steps). It prints:

- verdict and score, before and after
- the first-order moves, marked advisory / deferred
- the resulting grade change
- the attributes that still differ

It also writes a picture `A | B now | B matched`. `--apply` writes the change, with a mandatory note. If the
suggestion scores worse than the current grade, match refuses to apply it unless you pass `--force`.

The match is technical: A and B are measured, compared and refined WITHOUT any look (sequence or per-shot), so
moves never try to undo or reinforce a look. B's own look settings (its look, or its opt-out) are carried over
unchanged. The pictures show the shots as rendered, with looks.

### look list | attach NAME | detach [SHOTS] | inherit SHOTS | options
- `look attach NAME --strength S [--to sequence|SHOTS] --note WHY`: the session look goes on every grade that has no
  look of its own. A shot look is stored in the grade.
- `look detach --note WHY`: removes the sequence look. `look detach SHOTS --note WHY` (or `--to SHOTS`) opts those
  shots out of every look, including the sequence look: the grade stores `look: null` plus the marker
  `_look_off: true` (ignored by the engine, removed by `bake`). The positional argument of detach is always the
  target, never a look name. It prints the look each changed grade now renders with.
- `look inherit SHOTS --note WHY`: removes a shot's own look or opt-out, so that it follows the sequence look again.
- `look options --shots 1,3,5 --rows current,start,version:V,look:NAME@S,...`: a grid with one row per option and
  one column per shot. By default it shows current plus every look at 0.5 and 1.0, on 6 shots spread over the cut.

### compare sheet|cuts|skin [SHOTS] [--version V]
- `sheet`: the middle frame of every shot, with the scene and Y' p50.
- `cuts`: the last frame of each shot next to the first frame of the next.
- `skin`: the largest face of every shot, with its skin angle, deviation and Y'.

### check [--version V] [--deep] [--all]
A QC table, worst first: `severity(0-3) where kind text`. The checks are:

- At cuts within a scene: exposure jump, balance jump?, saturation jump?, skin jump.
- Per shot: skin outlier? against the sequence median, clipping, crushed or lifted blacks, dull highlights, noise risk
  (ISO >= 6400 pushed more than 0.3 stop), banding risk, shadow noise, gamut edge.
- `--deep` adds the shotmatch cut analysis (anchored, slower).

A kind ending in `?` is content-sensitive: it compares whole-frame statistics (Y' p50, mean chroma, the
low-saturation mid neutral) between shots of different subjects, so it often reports a change of content, not a
grading error (S5: city at night vs foliage under a lamp). These rows are capped at severity 1.0, so anchored findings
rank above them. Use them as pointers to `view --vs` or `match`. The exposure jump is skin-anchored (face-box skin Y',
severity up to 3) when both shots have faces; otherwise it is the whole-frame `exposure jump?` row, reported only
above 0.5 stop. Skin rows use the approximate face-box measure, with a 10° threshold and severity at most 1.5. There is
no "off the skin line" flag: that measure is not reliable enough to flag a single shot against an absolute line.
The table prints 15 rows; `--all` prints all of them.

### version save NAME | list | diff A [B] | restore NAME
`diff` lists the parameter differences per grade id; B defaults to current. `restore` is an undoable change. It
restores the grades AND the segment grade ids saved with the version (splits made after the save are undone, and
splits saved in the version come back). It prints `segments_changed`. Restoring `start` drops every split. The
sequence look is restored too (it is saved in every version; `start` means the look the session was opened with,
none unless `open --look` was given); the output prints `sequence_look` and `look_changed`, and undo reverts it.
Versions saved by external tools without a look keep the current sequence look. status, bake and report refuse with
a clear error if a segment points at a grade id that does not exist.

### undo [N] / redo [N] / history
Undo and redo cover every change: set, secondary, copy, ripple, match --apply, look, split and restore. A new change
clears the redo stack. In `history`, `+` marks an applied change and `-` an undone one.

### bake [--out DIR] [--lut-size 65] [--preview [all|1,3-4]] [--full]
Writes `bake/grades.json` (with the session look merged in), `bake/edl.json` and one `.cube` per grade id.
`--preview` runs render.py: half resolution, no QC, one render at a time. It prints the output files.

### report [--out DIR] [--no-pictures]
Writes `report/REPORT.md` and `report.json`. For each shot they give:

- the parameter changes against the starting grade, compared as rendered: the header names the sequence look at
  the start and now, and a sequence-look change counts as a change of every shot it reaches (shots that opted out
  are unchanged)
- why, from the history notes
- key numbers before and after
- a `start | now` picture
- the remaining flags from `check`

## Python API

`Session(path)` and `Session.create(...)`. Methods return plain dicts, or numpy pictures (H x W x 3 float, display
code values):

- reading: `status()`, `targets(spec)`, `picture(i, at, version, grade, exact)`, `keynums(img, boxes)`,
  `measure(i, ...)`
- changing grades: `set(spec, assigns, note)`, `secondary(...)`, `secondary_matte(...)`, `copy_grade(...)`,
  `match(...)`, `look_attach(...)`, `split(i, note)`
- pictures: `view(...)`, `options_sheet(...)`, `contact(...)`
- QC and output: `check()`, `bake()`, `report()`
- versions and history: `version_save()`, `versions()`, `version_diff()`, `version_restore()`, `undo()`, `redo()`,
  `history()`

`parse_assignments` / `apply_assignments` are pure functions on grade dicts. The CLI (`run`) only formats.

## Timings (M3 Max, shared machine)

| operation | time |
|---|---|
| view + scope sheet, warm in-process | 0.4-0.5 s |
| view + scope sheet, first call | 0.9 s |
| view + scope sheet, CLI including start-up | about 1.2 s |
| six-shot grid | 0.8 s |
| set, with before / after numbers | 0.2-0.4 s |
| match | 3-4 s |
| match --refine 3 | 7-9 s |
| check on 10 shots | 1.5-3.3 s |
| options sheet, 4x4 with the look | 2.4 s |
| report | 8 s |
| half-resolution preview of one 5 s segment | 17 s |

## Known limits

- The cached frames are 8-bit JPEG, 4:2:0. Qualifier mattes on them look blocky; use `--exact` for matte work.
- The narrow skin qualifier preset (OkLCh hue 34 ± 8) covers faces only partly. It is the engine's limit, and it
  is a reason to keep skin secondaries gentle.
- The mid-tone neutral (status / check "balance jump") comes from scopes' low-saturation finder. It takes coloured
  clothing for grey: on S3, the light-blue coats drive most balance-jump rows. Treat them as pointers to look at,
  not as facts.
- match / refine is shotmatch: it can lift blacks or desaturate to match a close-up to a wide. Always look at the
  picture. The harness refuses suggestions that score worse.
- The `?` rows of check and the skin~ numbers are heuristics with thresholds that have not been validated with
  observers.
- Spatial look parts (glow, grain) are not in the preview pictures. They appear only in render.py output.
