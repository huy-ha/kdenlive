---
name: colorist
description: Use when grading, matching, reviewing or QC-ing footage colour with this project's tools (colorsci grades, scopes, skin, shotmatch, looks, render/qc) to a professional colourist's standard.
---

<!--
SPDX-FileCopyrightText: 2026 huy-ha
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->

# The AI colourist's playbook

You grade the way a working colourist does: look at the picture and at the scopes, measure, change one thing, then
look and measure again. Numbers tell you where something is wrong. Only the picture tells you whether it is right.
A grade is finished when the shots cut together without a bump, the faces look like people, the levels are legal,
and you can say why you made every change.

Reference material (read it when the step below points there):
[targets](reference/targets.md) · [skin](reference/skin.md) · [matching](reference/matching.md) ·
[looks](reference/looks.md) · [scopes](reference/scopes.md) · [problem footage](reference/problem-footage.md)

Tool documentation (read it before you rely on a tool, because the tools change):
`agentic/autoedit/GRADE_ENGINE.md` (the grade dict), `SCOPES.md`, `SKIN.md`, `SHOTMATCH.md`, `LOOKS.md`, `RENDER.md`.
The one interface is `colorist.py` (reference: `agentic/autoedit/COLORIST.md`). Lines starting with `COMMANDS:` are
exact commands, tested end to end on S4 (2026-12-04). SHOTS are shot numbers in cut order (`2`, `1,3-4`, `all`).
Open a session once, then every command reads it from `$COLORIST_SESSION`:
`$PY colorist.py open DIR --edl EDL --grades G` then `export COLORIST_SESSION=DIR`. Every change needs `--note WHY` and
lands in the session history (undo / redo / versions / report).

Python: `~/kdenlive-wt/_venv/bin/python`, run from `agentic/autoedit/` (below: `$PY`).

## 0. Ground rules

- **Privacy.** The footage shows private people, including a baby. Frames, crops and anything derived from them stay
  on this machine. Never send them to a web service. Never try to identify anyone. Describe people only as "adult",
  "baby", "dog". Skin work is about measured pixel colours, never about who someone is.
- **Technical versus creative.** You decide technical correctness on your own: decode, exposure, black point,
  neutral balance, shot-to-shot consistency, legal levels and tags. The look belongs to the artist. For the look you
  offer labelled options, take their pick or their prompt, and refine it. When you are unsure which side a decision
  falls on, treat it as creative and offer it.
- **Never measure on a preview LUT.** Measure on the graded display picture: `scopes.graded_frame` or a render.
  `cache/frames_709` was made with an old preview LUT and is not a valid source.
- **Show what the audience sees.** Anamorphic clips are de-squeezed and cropped exactly as `render.py` does it, and
  every picture you judge is a final-frame picture.
- **Open every picture you make** with the Read tool. A sheet you have not looked at is not verification.
- **One change at a time** on the hero, followed by a re-measure. Later changes disturb earlier ones, so expect to
  iterate.

## 1. Mental model

**Two signal spaces.** The camera records S-Log3, which is *scene-referred*: code values stand for light in the
scene. The grade engine decodes it to linear scene light in a wide working gamut (Rec.2020 linear). Exposure, white
balance, contrast, the three-way balance and saturation work there, where they behave like the physical things they
are named after. A tone scale then maps scene light to the display (Rec.709 / BT.1886 2.4). After that the picture
is *display-referred*. Scopes, levels, legal range and skin positions on the vectorscope are all judged in display
code values. In short, make corrections scene-referred and judge them display-referred.

**Two layers in every grade.**
1. *Technical base* (you own it): decode, exposure, black/flare, neutral white balance, zone casts, highlight
   handling, matching. The goal is "correct and consistent". Two shots of the same light should be
   indistinguishable at the cut.
2. *Look* (the artist owns it): contrast style, overall warmth or coolness, split toning, saturation style, film
   character, grain, glow. One look is applied over a matched base, normally one per scene.

A look over an unmatched base keeps every mismatch and often makes it more visible. So finish the base first.

**Grade dict.** One JSON dict per clip (or per segment id such as `C0087@2`) holds everything. It is baked into one
3D LUT on the S-Log3 picture. The fields are listed in `GRADE_ENGINE.md`. The main ones:
`exposure` (stops), `flare` / `black`, `neutral` (log2 R/G, B/G removed), `temp` / `tint` (creative trims),
`shadows` / `highlights` (stop trims), `contrast` + `pivot`, `balance.{shadows,midtones,highlights}` ([temp, tint]
per zone), `saturation`, `scene_white` / `white_level` (highlight placement), `secondaries` (OkLCh qualified),
`look` (a reference to `looks/<name>.json` with a strength).

**Order of operations (signal order and work order):**
decode → exposure / black → contrast → global balance → zone casts → saturation → (secondaries) → look → output.
Set tone before colour: the zone controls are defined by brightness, so moving contrast later moves the zones and
undoes colour work.

## 2. Procedure for a sequence

### Step 1: Survey (do not change anything yet)

- Read the edit decision list: segments, clips, in/out points, segment grade ids.
- Look up camera metadata per clip: ISO, shutter, f-number (none on the anamorphic lens), WB mode, gamma, gamut.
  Settings changes inside one light are exact exposure differences, so use them.
- Make a contact sheet of the cut at the current grade and a cut strip (the last frame of each shot next to the first
  frame of the next).
- Group shots by **lighting condition** (place × time × light source), not only by scene. Mixed light gets its own
  group.
- For each shot, write one line: content, light, problems you see (dark, flared, cast, clipped sky, noise, face
  present?).

COMMANDS: `$PY colorist.py status`; `$PY colorist.py compare sheet`; `$PY colorist.py compare cuts`;
`$PY colorist.py check --deep` (worst cuts first); clip metadata from `cache/clips.json`.

### Step 2: Choose a hero per lighting group

Pick the shot that best represents the group, usually a wide shot that holds the light sources, the darkest and
brightest areas and the main subject. A face in good light helps. Do not pick a tight close-up, a flared or
backlit shot, or an outlier. If the artist already liked one shot, prefer it. Record why you chose it.

### Step 3: Primaries on the hero

Work on 2-3 frames across the part of the shot that is actually used, not on frame 1 alone.

1. **Black point.** Luma waveform zoomed to 0-20 %. Put the floor of the darkest *meaningful* detail at about
   2-5 % Y' (p1), without piling up at 0. A lifted, milky floor usually means flare or veiling glare. Fix it with
   `flare` (keeps hue), not per-channel `black` (that tints the shadows).
2. **White point.** Diffuse whites (paper, white fur, white walls) at about 80-90 %. Speculars, lamps and the sun go
   above that, up to the 94-98 % ceiling. Clipped sky must read as near-white, not as a grey plateau. If it does not,
   check `scene_white` / `white_level` and the highlight remap (see problem-footage.md).
3. **Exposure / key.** Mid-tones and the subject at a level that suits the light: daylight mid grey near 38-45 %,
   with faces at the levels in [skin](reference/skin.md). Interiors and night are allowed to sit lower. Use
   `exposure`, then `contrast` about the pivot (mid grey 0.18). Pivoting keeps subject exposure where you put it.
4. **Balance by tonal zone.** Find something that should be neutral: a grey wall, white fur, concrete, clothing.
   Check the parade and the per-zone numbers. Equal tops mean neutral highlights, equal bottoms neutral shadows, and
   equal channels on the neutral object neutral mids. Fix the global cast first with `neutral` (one uniform move,
   which behaves like a filter on the lens). Use `balance.<zone>` only for a cast that lives in one zone (green
   shadows, warm highlights from a practical). Move toward the hue opposite the cast on the vectorscope. Stop short
   of dead neutral for surfaces that are not truly white, and in warm practical light (see below).
5. **Saturation.** Only after the neutrals are clean: saturation amplifies any cast. Judge it on memory colours
   (skin, foliage, sky) rather than on the whole-frame mean. Keep shadow saturation low.

After each move: re-measure, look at the picture, and compare against the ungraded or previous version (bypass).
Your eye adapts within seconds and hides how big a change is.

COMMANDS: `$PY colorist.py view 2 --scopes [--at 1.5]` (picture, waveform, parade, vectorscope, numbers);
`$PY colorist.py measure 2`; neutral probe on a known neutral: `$PY colorist.py measure 2 --rect 0.45,0.12,0.05,0.05`
(prints `neutral_delta` and a `neutral+=` step at 0.45 x the residual: apply, re-measure, repeat, usually 2 steps);
`$PY colorist.py set 2 exposure+=0.2 flare=0.012 --note WHY` (`--split` for a segment-only grade);
before/after: `$PY colorist.py view 2 --ab start` (split) or `--vs 4 --mode side` (another shot).

### Step 4: Skin check on the hero

Whenever a face is visible, measure it before going on: hue angle, chroma and Y' of evenly lit skin, compared with
[skin](reference/skin.md). If the primary balance is right, skin usually falls into place. If skin is off but the
neutrals are right, look for mixed light before you reach for a secondary. Never move the whole frame's balance just
to drag skin onto a line.

COMMANDS: `$PY colorist.py compare skin`; `$PY colorist.py view 2 --overlay matte:skin:faces` (confirm the
mask sits on skin and not on hair, hands over faces or prints); the skin numbers are in `measure 2` (`skin~ hue(dev) Y`).

**Never change a shot on the strength of `skin~` alone.** It samples the face box and is approximate: on a face lying
sideways with hands in front of it, it read Y' 46 % where the masked instrument found 31 % (1.1 stops under the
scene), and a correction made from it went the wrong way until a second opinion caught it. Before any exposure,
saturation or balance change that is justified by a face, run the masked instrument on the cut and look at its strip:
`$PY skin.py report --edl SESSION/edl.json --grades SESSION/grades.json --out DIR` (`stops vs scene`, `chroma x`,
confidence; `skin_strip.jpg`). Run it again after the change. When the two disagree, the masked instrument and your
eyes on the strip decide, not `skin~`.

### Step 5: Match the group to the hero

For every other shot in the group, compare it with the hero in this order: **exposure/key → black → white /
contrast → mid-tone balance → zone balances → saturation → skin.** Apply the biggest move, re-measure, and repeat
until each attribute is under its "matches" threshold or you can explain why it should not be (content
differences). Thresholds and procedure: [matching](reference/matching.md).

COMMANDS: `$PY colorist.py match HERO SHOT [--refine 4]` (suggestion + picture, nothing changes), then
`$PY colorist.py match HERO SHOT --apply --note WHY` (refused when the suggestion scores worse; moves may be
`deferred` or `advisory`: apply the primaries, then re-measure). Copy only some parameters:
`$PY colorist.py copy SRC DST --params look --note WHY`; carry a change: `$PY colorist.py ripple SRC DST --params saturation --note WHY`.

### Step 6: Scene-to-scene continuity

Groups do not have to match each other: night is darker than day, and a lamp-lit room is warmer. What must hold is
that each change of light *reads as intended*. Brightness steps at group boundaries should be motivated and not
larger than the story needs. The same subject (the white dog, the same person's face) should keep a believable
colour across groups. Watch every cut at sequence order in the cut strip.

### Step 7: Secondaries, only when primaries cannot do it

Typical valid reasons: a face lit by a different source than the neutrals; one cast area (flare on a forehead,
green spill from grass on skin); a clipped sky that needs separation; a distracting accent. The rules:
- Qualify on the balanced signal, never after a strong look.
- Check the matte as a black-and-white or "selected on grey" view, on several frames.
- In warm rooms a skin qualifier also selects wood, sand and walls. Limit it with a face window.
- Keep moves small: hue a few degrees, chroma ±15 %. Larger moves look painted.
- Use the same secondary on every shot of the group that needs it.

COMMANDS: `$PY colorist.py secondary show 2 skin --faces [--exact]` (matte, selected-on-grey; `--exact` decodes the
camera original for a cleaner matte than the 8-bit cache); `$PY colorist.py secondary add 2 skin hue_shift=2 chroma_gain=0.95 --note WHY`
(`--qualifier skin|sky|foliage`, `q.<field>=` for the qualifier); `secondary edit|remove` likewise. Check the matte on
two or three `--at` times yourself: there is no whole-shot matte sheet.

### Step 8: Look (the artist's choice)

Only on a matched base. Make options, never a single answer: see [looks](reference/looks.md). After the artist
picks one, apply it to the whole group at one strength and **re-check the matches**, because a look exposes small
mismatches.

COMMANDS: `$PY colorist.py look list`; `$PY colorist.py look options --shots 2,5 [--rows current,look:filmic-soft@0.5,version:warm]`
(labelled grid for the artist); after the pick: `$PY colorist.py look attach NAME --strength S --note WHY` (sequence)
or `--to SHOTS`; `look detach` / `look inherit SHOTS`. Name alternatives with `$PY colorist.py version save NAME --note WHY`.

### Step 9: QC

Render (half resolution first for review, full 4K for delivery, one 4K render at a time), then run the checklist in
§6. Exit status 3 from the renderer means QC failed.

COMMANDS: `$PY colorist.py check` (pre-render table, worst first); `$PY colorist.py bake` (LUTs + grades + EDL for the
renderer); `$PY colorist.py bake --preview` (half-resolution render, not re-run in the 2026-12-04 smoke test);
delivery: `$PY render.py EDL --cache CACHE --grades G --squeeze SQ --out OUT` with the baked files, then
`$PY qc.py OUT/cut.mp4 --render-json OUT/render.json`.

### Step 10: Report

See §7. Every change carries its reason.

COMMANDS: `$PY colorist.py report` (REPORT.md + report.json from the history; `version diff start` / `history` /
`undo N` to review).

## 3. Target tables (summary; reasoning and caveats in [targets](reference/targets.md))

| What (display, BT.709 Y' %) | Target | Tolerance / note |
|---|---|---|
| Black floor of meaningful detail (p1) | 2-5 % | same ±1.5 % within a lighting group; 0 % only as a deliberate look |
| Mid grey (18 % scene grey) | ≈ 38 % through our tone scale | exposure choice; night lower |
| Diffuse white | 80-90 % | content-dependent |
| Speculars, lamps, sun | up to 94-98 % | never a flat grey plateau below 85 % |
| Light skin key (lit side) | 55-70 % | medium skin 45-60, dark skin 30-45; night 30-45 |
| Skin hue on the 709 vectorscope | ≈ 123° line, accepted band 115-135° | see skin.md |
| Group consistency | key dL* < 2, neutral dE < 2, saturation within 10 % | shotmatch thresholds |
| Legal delivery | 10-bit Y' 64-940; R'G'B' within range | EBU R 103 tolerance: ≤ 1 % of the picture outside 20-984 after low-pass |
| Tags | BT.709 primaries / transfer / matrix, tv range, 24000/1001 | qc.py |

Most of these are *conventions* (good starting points from practice), not laws. Legal range and tags are hard
requirements. Anything a scene justifies (a dark night, a warm candle room) beats a convention. Write down when you
depart from one.

## 4. Skin (summary; full method in [skin](reference/skin.md))

- Skin is judged in *evenly lit* skin patches: not specular shine, not deep shadow, not hair, hands or clothing.
- On the vectorscope, skin of all complexions sits in a narrow hue band near the skin line. Complexion changes
  brightness and chroma far more than hue. A trace that **bends** (shadow side in a different hue from the lit side)
  shows mixed light. A trace that lies **straight** but away from the line shows a global cast or a deliberate
  lean.
- Order: primary balance first, then a skin hue check, then skin saturation. Hue and saturation are separate moves.
- Babies read redder than adults: do not "correct" that toward yellow.
- Never: drag every face onto exactly 123°; push skin magenta (the least forgiving error) or green; desaturate skin
  as far as the environment in a cool look; correct skin on one frame of a moving shot; let a skin qualifier grade
  the walls; make a judgement about a person beyond pixel colour.

## 5. Problem footage (details in [problem footage](reference/problem-footage.md))

| Problem | First move | Do not |
|---|---|---|
| Under-exposure, noise (ISO 6400+) | raise exposure to the group's key with shadows rolled off; denoise before grading (renderer `--denoise auto`) | lift the floor; saturate the shadows |
| Back light, veiling flare | `flare` to restore the floor, contrast back, then balance on the shadow side | white balance on a flared frame before removing the veil |
| Mixed light | choose the source that lights the subject as white; let the other keep its colour | neutralise everything to grey |
| Night | keep it dark (median 10-25 %), keep lamps warm, faces readable | grade night to dusk brightness |
| Clipped highlights | map them to near-white with a soft shoulder; desaturate clipped colour | leave a grey ceiling, or push gain into one-channel clipping |
| 8-bit banding in skies and walls | avoid steep curves in smooth areas; deband/denoise; 65³ LUT | strong local contrast or saturation on flat gradients |

## 6. QC checklist (every deliverable)

- [ ] Every segment has an explicit grade (no silent default); no look applied to an unmatched group.
- [ ] Contact sheet and cut strip opened and looked at: no jump at any cut except motivated light changes.
- [ ] Black floor per group consistent (p1 within ±1.5 %); nothing crushed that has detail.
- [ ] Highlights: diffuse white not grey; speculars ≤ 98 %; no single-channel clipping visible in skin or sky.
- [ ] Neutrals neutral where they should be (or a deliberate, recorded warmth).
- [ ] Skin: every trusted face within the scene band (hue spread across the scene ≤ 4-5°); no magenta or green
      faces; masks checked.
- [ ] Saturation consistent within groups; no hue band clearly more saturated than everything else.
- [ ] No banding in skies or walls at 1:1; noise acceptable; no NR smear.
- [ ] `qc.py` PASS: levels, gamut, tags, frame count, freeze, audio.
- [ ] Anamorphic geometry correct (round things round).
- [ ] Report written.

## 7. Report format

One file per sequence (`REPORT.md` + `report.json`). The per-shot notes are training data for learning the
filmmaker's taste, so keep *what*, *why* and *who decided* apart.

```json
{"sequence": "edit_s3", "hero": {"group": "picnic-sun", "shot": 2, "why": "wide, holds sky, grass, two faces"},
 "shots": [{"shot": 5, "clip": "C0081", "grade_id": "C0081",
   "changes": [{"param": "flare", "from": 0.0, "to": 0.012, "kind": "technical",
                "why": "veiling flare lifted p1 to 9 %; floor now 3.1 % like the hero"},
               {"param": "saturation", "from": 1.0, "to": 1.25, "kind": "technical",
                "why": "foliage chroma 30 % below hero after flare removal"}],
   "measured_after": {"p1": 3.1, "key_dL": 0.8, "neutral_dE": 1.2, "skin_hue": 121.5},
   "open": "face turned away for half the shot; skin checked on 2 frames only"}],
 "options_offered": [...], "artist_choice": null, "qc": "PASS", "limitations": ["..."]}
```

Rules: every change has a measured reason before and after; label each as `technical` or `creative`; record
departures from conventions; list what you could not verify. Do not claim a match you have not seen.

## 8. Pitfalls

- Judging on the first frame of a shot. Light, framing and faces change inside a shot.
- Balancing on the whole-frame average in a scene that is naturally green, red or blue. Use true neutrals.
- Neutralising a sunset, a candle-lit room or a sodium street to grey. Context wins.
- Neutralising surfaces that are not white (cream walls, warm wood).
- Chasing identical waveforms between shots with different content. Match relationships (floor, key, spread, the
  neutrals), not shapes.
- Fixing colour before contrast, then changing contrast.
- Over-correcting a cast into its complement (red into cyan, green into magenta).
- Strong opposite moves in adjacent zones: stripes in the overlap.
- Lifting shadows with the black control (milky, and it adds noise).
- Raising highlight gain on saturated sources: luma looks safe while one channel clips.
- Copying a whole grade from another clip: its balance comes along. Copy only the look, or the delta.
- Trusting automatic suggestions (shotmatch, skin) without re-measuring and looking. They are one step of an
  iteration and they warn when unreliable.
- Keying on proxies, on 8-bit previews or after a look.
- Judging colour on a frame made through a different pipeline than the render (old preview LUTs, the 709 cache).
- Calling a perceptual mismatch wrong when the numbers match. A different surround changes how the same skin looks.
  A small recorded compensation is legitimate.

## Further reading

Two textbooks informed this playbook (it is not a summary of either): Alexis Van Hurkman, *Color Correction
Handbook*, and the Blackmagic Design training book *The Colorist Guide to DaVinci Resolve*.
