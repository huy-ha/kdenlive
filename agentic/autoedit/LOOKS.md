<!--
SPDX-FileCopyrightText: 2026 huy-ha
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->
# Looks: creative grades as data

A *look* is the creative layer. It runs **after** the technical grade (decode, balance, exposure, black, tone scale)
has made every shot correct and consistent, and it is the artist's decision: the agent offers looks and strengths, the
artist picks, refines or adjusts. A look never fixes a technical problem; if a shot needs a look to "work", its grade
is wrong.

Code: `looks.py`. Looks: `looks/*.json`. Shipped: `neutral` (identity), `filmic-soft` (restrained, general purpose) and
a family of four warm looks made for daylight footage of people in a park, after the palette of the film "Her" (one
warm family from red to yellow, cool hues drained, a cream white ceiling, deep blacks):

| look | what it is | measured on the picnic test cut (10 shots) |
|---|---|---|
| `warm-pastel` | closest to the reference | white ceiling 85-87 % and cream; cool colours 1-5 % of all colour (16 % where a pale blue suit fills the frame); grass at 0.6 of its colour strength, hue 2 deg towards yellow |
| `warm-pastel-gentle` | the same palette with half of the tone curve, tint and glow | ceiling 89-93 %; grass as in warm-pastel |
| `sunlit-olive` | sunnier: grass turns to a warm olive and keeps more colour | ceiling 88-91 %; grass at 0.8 of its colour strength, hue 7-8 deg towards yellow |
| `soft-coral` | softest: pastel greens, almost colourless sky | ceiling 86-89 %; grass at 0.63, hue 5 deg towards yellow |

Skin under all four (masked skin instrument): sunlit faces stay within 3 deg of the skin-tone line (120-125 deg),
shaded faces sit 3-10 deg towards yellow (1-4 deg more than in the technical grade; sunlit-olive moves them the most),
and the spread across shots drops from 14 to 11-12 deg. The skin protection of these looks is wide on purpose (OkLCh
hue 38 +- 64, limit 0.004-0.006): it has to cover lips as well as skin. With the usual 52 +- 28 the red boost that makes
strong reds coral raised a baby's lips by 30 % in colour and 9 deg towards coral (seen at 1:1 in the 4K render, flagged
by no instrument); now 10 % and 5 deg, and reds above a chroma of about 0.19 are as coral as before.
The numbers are from 2026-12-04, after an independent review asked for quieter greens (warm-pastel), deep blacks
(soft-coral) and less lime in the grass (sunlit-olive).

When you author a look with a red or orange boost, check lips at 1:1 on a close-up before anything else (see
`skin` below: the qualifier is a raised cosine, so only its centre is fully protected).

## Interface

```python
import looks
lk = looks.load_look('filmic-soft')          # name in looks/ or a path; validated, raises looks.LookError
out = looks.apply_look(rgb, lk, strength=None)  # LINEAR Rec.709 display light in and out (1.0 = display white)
out = looks.apply_look(rgb, {'name': 'filmic-soft', 'strength': 0.6})   # a grade's look REFERENCE works too
looks.list_looks(); looks.validate(dict); looks.lint(dict)   # lint: non-fatal warnings
looks.resolve_look(look_or_reference)        # -> (full look dict, overall strength)
looks.options(base_grade)                    # artist options: each look at 0.5 and 1.0 as grade references
looks.filtergraph(lk_or_reference, width, height)   # ffmpeg snippet for glow / grain ('' if none)
looks.bake_look_lut(lk, 65)                   # array (size^3 x 3, red fastest) of the look alone, code in -> code out
```

**Grades refer to looks by reference.** A grade's `look` entry is `{"name": "<look in looks/>" or "file": "<path>",
"strength": 0..1.5}`; colorsci's engine hook passes it unchanged to `apply_look`, which loads the look (cached by path
and modification time) and applies it at the reference's strength. A `strength` argument (0..1.5, range-checked)
overrides both. A dict with operation keys is treated as a full look.

**LUT size.** Baked at 33^3 a look differs from direct evaluation by up to about 6-7.5 ten-bit codes at saturated
extremes (p99 1.3); at 65^3 by max 3.2, p99 0.4. Render with `--lut-size 65` whenever a look is active.

`apply_look` is pure, per pixel and vectorised (numpy, float64): it can be folded into the grade's single 3D LUT. Input
may slightly exceed 0..1 or the gamut; output may too: the engine compresses into Rec.709 afterwards (the CLI preview
uses `colorsci.gamut_compress(.., REC709_THRESHOLD, REC709_LIMIT)` then BT.1886).

Command line (`~/kdenlive-wt/_venv/bin/python looks.py ...`):

    list                                  looks with descriptions
    validate LOOK...                      ok, or a clear error
    apply IMAGE --look X [--strength S] --out Y [--side-by-side]
          [--grades grades.json --clip C0077 [--squeeze 1.6]]   IMAGE is then an S-Log3 frame: graded, de-squeezed
    chart --look X [--strength S] --out PNG                      what the look does (see "Judging a look")
    filtergraph --look X [--width W --height H]                  print the ffmpeg snippet

## The model

All colour operations run in **OkLab / OkLCh** of the linear display light (perceptual lightness L, chroma C, hue h in
degrees; OkLCh skin is about h = 45..60). "Code" below means the neutral-equivalent display code value
`v = (L^3)^(1/2.4)` (what a grey of that lightness reads on a waveform, 0..1).

Operations run in this fixed order; each has its own `strength` (0 = exactly no change, 1 = as authored, up to 1.5):

| # | key | what |
|---|-----|------|
| 1 | `tone` | tone curve on lightness; chroma follows lightness down (never boosted by lifted blacks) |
| 2 | `tint` | OkLab (a, b) offset as a function of code |
| 3 | `hue_curves` | hue-vs-hue, hue-vs-saturation, hue-vs-luminance |
| 4 | `convergence` | pull hue zones towards a target hue |
| 5 | `saturation` | chroma gain vs lightness and vs chroma |
| 6 | `skin` | limit how far 1-5 moved colours inside the skin qualifier; optional ease to a target hue |
| - | `strength` (top level) | result = input + s x (look - input), in OkLab: smooth from no change (0) to full (1) |
| - | `spatial` | glow / halation and grain: not in `apply_look` (not LUT-able); see `filtergraph` |

Guarantees (tested, see "Verification"): only `tint` moves the neutral axis (without tint a grey ramp stays within 3e-8
of neutral); all operations are continuous across the hue circle and through the neutral axis (hue-dependent operations
fade in between C = 0 and 0.02, so near-neutral noise does not pick up hue-dependent moves); all curves use monotone
cubic interpolation (PCHIP, periodic for hue), which never overshoots the control points; any strength 0 is an exact
no-op; hue maps that would fold the hue circle are rejected by the validator.

### 1 tone
`{"strength", "contrast" 0.5..2, "pivot" 0.2..0.7 (code), "mid_lift" -0.15..0.15, "black" 0..0.12, "ceiling" 0.7..1,
"softness" 0..1}` applied to the code value in this order:
- contrast: `p (v/p)^contrast` (0 stays 0, the pivot stays put);
- mid_lift: `+ 4 v (1 - v) mid_lift` (zero at black and white);
- black: `black + (1 - black) v` (lifted / milky blacks: 0.012 is a hint, 0.05 is obviously matte);
- shoulder: `ceiling` is **exactly where display white (input code 1.0) lands** on neutrals. If contrast / lift /
  black put white above `ceiling`, the curve rolls off above the knee `k = ceiling (1 - softness / 2)` with an
  exponential shoulder `k + D (1 - exp(-(v - k) / D))` (slope 1 at the knee, C1), D solved so that white maps to
  `ceiling`; super-whites keep rising slowly (towards k + D). **The guarantee holds up to input code 1.0**: inputs
  above display white (the interface allows slight excess) can land a little higher, e.g. filmic-soft maps linear 1.2
  (code ~1.08) to luma ~0.95 against 0.93 for white. The engine's tone scale delivers white at 1.0, so this only
  matters for out-of-gamut super-whites; the spatial snippet never raises anything above white (see spatial). If white is already at or below `ceiling` (e.g. contrast
  < 1), no shoulder is applied. `"ceiling": 0.88, "softness": 0.6` = "highlights roll into a cream ceiling at 88 %"
  (white -> 88 % luma on neutrals; a warm top tint makes the R channel slightly higher, e.g. filmic-soft 0.93 ->
  luma 93 %, R 94 %). softness 0 is a near-hard clip at `ceiling`: avoid. The chart prints `display white -> X %`.
The engine's tone scale already has a filmic shoulder: keep look contrast modest (1.0-1.15).

### 2 tint
`{"strength", "points": [{"at": code 0..1, "hue": OkLCh deg, "chroma": 0..0.05}, ...]}` sorted by `at`. The (a, b)
offsets of the points are interpolated (monotone cubic, flat beyond the ends) and added to every pixel of that code.
Scale: 0.005 is a just-visible tint on a grey card, 0.01 obvious, 0.02 heavy. Hues: warm/amber ~70-80, yellow ~105,
olive/green ~120-140, teal ~200, blue ~250, magenta ~330, red ~30. Example "neutral shadows, warming highlights":
`[{at 0, chroma 0}, {at 0.45, chroma 0}, {at 0.9, hue 75, chroma 0.008}]`.

### 3 hue_curves
`{"strength", "hue_hue": [[hue, shift_deg -45..45]], "hue_sat": [[hue, gain 0..2]], "hue_lum": [[hue, dL -0.1..0.1]]}`.
Control points are over the OkLCh hue of the input, periodic (360 wraps to 0), unsorted is fine. Unlisted ranges follow
the interpolation between neighbours, so put explicit neutral points (shift 0 / gain 1 / dL 0) around a range you change.
hue_lum is in OkLab L (0.01 is about 1 % lightness). All three are weighted by the chroma ramp.

### 4 convergence
List of zones `{"name"?, "center", "width" 5..120 (half width, deg), "target" (within the zone), "strength" 0..1}`.
Hue moves `strength x w(h) x (target - h)` with a raised-cosine window `w` over `center +- width`. Strength 0.3 tightens
a family gently; 0.8 makes it nearly one hue. Example "skin, orange and yellow into one peach family": center 65,
width 45, target 55, strength 0.4 (and lower `skin.limit` consequences: see 6).

### 5 saturation
`{"strength", "vs_lum": [[code, gain]], "vs_sat": [[chroma 0..0.4, gain]]}` (sorted). Gains multiply chroma. vs_lum
classically drops saturation in deep shadows and near white (film); vs_sat > 1 at low chroma and < 1 at high chroma is
vibrance (OkLCh chroma: 0.03 muted, 0.1 clearly coloured, 0.2+ vivid). The validator rejects curves that fold
chroma: output chroma `C (1 + K (g m(C) - 1))` must rise strictly with C for every vs_lum gain g, at K = 1.5 x
saturation.strength (the largest allowed overall strength). `lint` warns about vs_lum gains below 0.2 (near
monochrome).

### 6 skin
`{"strength", "hue" 52, "width" 28, "chroma_min" 0.025, "chroma_max" 0.16, "limit" 0.015, "limit_l" 0.08,
"target_hue", "ease" 0..1}`. The soft qualifier is a raised cosine in hue times a soft band in chroma. Inside it the
displacement produced by 2-5 (everything AFTER the tone curve) is limited smoothly: the (a, b) move to about `limit`,
the lightness move to about `limit_l` (factor `(1 + (d/limit)^4)^-1/4`: small moves pass, big ones saturate at the
limit). **Skin always follows the tone curve exactly**, like every other colour of the same lightness (otherwise a
strong curve would make skin highlights stand out from their surroundings); the qualifier is measured on the
tone-mapped colour. `ease` then pulls skin hue towards `target_hue` (a
creative choice, default 0). Measure skin first (OkLCh of real skin patches on graded frames) before moving the
qualifier: hues of 45-60 and chroma 0.04-0.10 are typical for well-balanced skin in this footage's light.
Lips sit at hue 19-28 with a chroma of about 0.06: a qualifier of 52 +- 28 gives them a weight under 0.1, so a look
with a red or orange boost needs a wider one (38 +- 64 in the warm family). Inside a wide qualifier `ease` acts on lips
too (it pulls them towards `target_hue`, away from their own red), so keep it at 0.1 or below there.

### spatial (not LUT-able)
`{"glow": {"amount" 0..1, "threshold" 0.3..1 (code), "radius" px at 1080 lines, "tint": [r, g, b] 0..2},
"grain": {"amount" 0..0.2, "size" 0.5..4 (px at 1080 lines)}}`. `apply_look` ignores them. `filtergraph(look, w, h)`
returns a snippet that begins and ends with `,` and **belongs in render.py's per-segment chain directly after
`lut3d=file=...:interp=tetrahedral` and before `scale=out_color_matrix=bt709:out_range=tv`**, i.e. on the graded,
display-referred gbrp16le frame (full range, BT.1886 code values), at output size:

    ...format=gbrp16le,lut3d=file=X.cube:interp=tetrahedral<SNIPPET>scale=out_color_matrix=bt709:out_range=tv,...

- glow: bright pass `(v - threshold) / (1 - threshold)` per channel, Gaussian blur (sigma = radius x h / 1080), tint
  by channel gains, `screen`-blended at `amount`. It works in code values (not linear light): an approximation of
  halation.
- grain: monochrome (one noise plane on a grey layer, identical in R, G, B), temporal, `grainmerge` (A + B - 0.5, zero
  mean); size > 1 softens it with a Gaussian blur (sigma = size x h / 1080 / 2). The amplitude is compensated with a
  table measured on ffmpeg 7.1's gblur (`GRAIN_BLUR_TABLE`), so the grain's strength does not depend on resolution:
  `amount` 0.02, size 1.2 gives a per-pixel standard deviation of 2.9/255 at 1080p and 2.85/255 at 2160p, and the
  same std over the same screen footprint (0.59 / 0.57 / 0.49 at 1080 / 2160 / 540 lines). Below 1 px grain size
  (previews under 1080 lines) the grain cannot be finer than a pixel and is weakened by sqrt(size) instead; 540p
  previews show slightly (about 15 %) less grain than the render.
- **ceiling guard** (both): the snippet ends with `out = min(spatial result, max(pre-spatial picture, W))` per
  channel, where W is the code at which the look's colour part puts display white (filmic-soft: R .939, G .928,
  B .915). Glow and grain may reach but never pass the look's white, so "a cream ceiling at 88 %" holds with glow and
  grain on, and a warm white keeps its colour; pixels the LUT already put above W (a saturated lamp) are never raised.
  Implemented with `lutrgb` + `blend=all_mode=darken` (a per-pixel blend expression was about 10x slower).
  Cost: about +25 % on the spatial step (4K, 24 frames, 4 threads: 47.6 s vs 38.8 s without the guard, 2.5 s with no
  snippet). It is a hard limit, so a strong glow flattens at W rather than easing into it.
Labels are unique per call (`lk1..`), so every segment can carry its own snippet.
**Do not stack grain**: render.py's own `--grain` adds a second noise layer after the snippet (and is not ceiling-safe).
When the look has `spatial.grain.amount > 0`, leave `--grain` off.

## Authoring a look

1. Start from `neutral.json` (copy, rename, set `name`, `description`). Add one operation at a time.
2. Decide the intent in words first ("cream highlights at 88 %, olive shadows, greens quiet, skin untouched").
3. `looks.py validate` after every edit; `looks.py chart` to see the curves; `looks.py apply` on real graded frames of
   **every** shoot (daylight, tungsten interior, night) with `--side-by-side`, at strength 0.5 and 1.
4. Keep skin protection on unless the look is explicitly about skin; never use a look to correct balance or exposure.
5. Prefer small moves: the shipped `filmic-soft` changes a mean |dLab| of 0.04 on random colours; a strong stylised
   look may reach 0.1.

## Judging a look

Read the chart (`looks.py chart`): (1) neutral ramp curve: monotone, black and white where intended; (2) OkLab a/b of a
grey ramp: only where the tint says; (3) grey ramp swatches before/after; (4) hue shift / chroma ratio / L shift vs hue
at L 0.7 C 0.11 (axes scale to the curve, min and max with their hues are printed in each title): smooth, no
spikes, skin range (white ticks) quiet; (5) hue-by-lightness chart before/after: no bands,
no seams, no hue reversals, no blocked shadows. Then on pictures: skin still reads as healthy skin under every light, the
look feels the same across the five shoots, nothing clips or posterises, and strength 0.5 is a sensible "half".

## Verification (filmic-soft, 2026-12-04)

Script: `scratchpad/colorist/looks/test_looks.py` (outside the product tree). OkLab round trip 8e-15; `neutral` and
every operation at strength 0: max error 8e-15; without tint a grey ramp stays within 3e-8 of neutral (max chroma with
tint 0.0058 = the authored 0.007 x interpolation); 4097-step grey ramp monotone (min step 8e-5), white -> 0.93 code,
black -> 0.012; hue sweeps at L .3-.9, C .005-.12: worst output/input step 1.2; neutral-axis crossings: worst 0.98; mean
|dLab| linear in strength (0.004 per 0.1); 33^3 baked look vs direct: mean 0.2, p99 1.5, max 7.5 ten-bit codes (max at
saturated extremes); skin swatches: (a, b) move <= 0.0041, hue <= 2.3 deg. Validator rejects out-of-range values,
unsorted points, a target outside its zone, unknown keys, a folding hue map and a folding chroma curve.
Round 2 (after an independent test): a grade reference `{'name': 'filmic-soft', 'strength': 1}` equals the full look
(difference 0) and through `colorsci.grade_transform` changes the picture (max 0.22, was a silent no-op); `ceiling`
c lands white at exactly c for (0.97, 0.4), (0.88, 0.6), (0.9, 1.0); under a strong tone curve skin-hue pixels get the
same lightness change as other hues (-0.1027 at L .97 for hues 10 / 52 / 100, was -0.095 on skin); strength 9 is
rejected; grain std measured at 540 / 1080 / 2160 lines (above). Viewed: chart, C0077 (park), C0069 (warm interior).
Spatial: snippet run with ffmpeg 7.1 on a graded 960x540 night frame (glow visible around the lamp, +5 codes nearby
at amount 0.7, grain R/G/B correlation 1.00, mean -0.1 codes) and spliced into a 2 s 4K render after the v1 LUT
(works; costs about 17 s extra per 2 s of 4K with 4 threads: 42 s vs 8.6 s).
Round 3 (after a second independent test): the tester's glow-past-ceiling case (C0095 frame 4: max luma 0.922 ->
0.959) came mostly from grain, partly from the screen blend; with the ceiling guard the same frame
(`scratchpad/colorist/looks/r3/spatial_ceiling.py`) gives max luma 0.9295 = the look's white luma, no pixel raised
above max(before, white) beyond 3/65535 (rounding of W in the check), mean bias +0.0004, grain std unchanged
(grain_cal: 2.93 / 2.85 / 1.98 per pixel at 1080 / 2160 / 540 lines). Glow alone at amount 0.6: max luma 0.9295.
Glow and grain below the ceiling are unchanged (same blends as before). Hue-curve chart panels now autoscale.
Known, left as is: OkLab uses Ottosson's published sRGB matrices (10 digits); colour-science's XYZ route differs by up to
1.2e-4 (its own D65 / XYZ matrices), invisible.

## Recipe looks (the artist's photo edits)

A look with `"type": "recipe"` (recipe.py, README 17) is not an OkLab layer on display light: it replaces the engine's
creative layers with a port of the artist's photo editor's develop pass (controls under `recipe`, the camera profile under
`profile`). `apply_look` refuses it; use it as a grade's look (colorsci routes it). Its `spatial` may hold
`local_highlights` (applied BEFORE the LUT: `looks.prefilter(look, grade, w, h)` returns the ffmpeg piece, spliced with
`render.picture_chain(pre=...)`) besides `glow` and `grain` (after the LUT, as above; the ceiling guard uses display
white). `spatial.grain.asked: true` marks grain the artist asked for: with the preference "no added grain" on
(artistprefs.py) `load_look` and `filtergraph` leave every other look's grain out.
