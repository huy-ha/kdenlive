# Grade engine v2 (`colorsci.py`)

One pure, per-pixel function `grade_transform(code, grade)` from S-Log3 camera code values (full range R'G'B', 0..1)
to Rec.709 / BT.1886 display code values, described completely by a JSON grade dict. It bakes into a 3D LUT
(`bake_lut(grade, 33|65)`, `write_cube(path, table, size, title, comments=describe_grade(grade))`).
Every parameter (unit, neutral value, range) is listed in the module docstring; this file explains the model.

Self-test: `~/kdenlive-wt/_venv/bin/python colorsci.py` (68 checks, about 2 s).

Round 3: skin preset narrowed for selectivity, `window_matte` / `qualifier_matte(window=)`, warnings for no-op or select-everything secondaries.

Round 2 (after an independent test) changed: the highlight remap is now bounded (slope and skin limits, knee
may rise), `shared_scene_white()`, clip desaturation on a 24-norm with a brightness floor, the skin preset fitted
to faces in this footage, misspelt keys are errors, `prepare_grade` returns a `PreparedGrade`. See the sections below.

## Order of operations

| Layer | Step | Parameters | Technical / creative |
|---|---|---|---|
| A | S-Log3 decode | `gamma` | technical |
| A | per-channel black (v1) | `black` | technical (avoid it: it tints the shadows) |
| A | neutral flare offset: `rgb *= Y/(Y+flare)` | `flare` | technical |
| A | camera gamut to linear Rec.2020 | `gamut` | technical |
| A | blend towards the white-balance neutral near sensor clip | `clip_code`, `clip_soft`, `clip_desat` | technical |
| B | white balance (CAT16 von Kries), white trims, exposure: one matrix | `neutral`, `temp`, `tint`, `exposure` | WB/exposure technical, temp/tint creative |
| B | shadow / highlight exposure trims | `shadows`, `highlights` | either |
| B | contrast about a pivot | `contrast`, `pivot` | creative |
| B | three-way balance, zone masks sum to one | `balance` | technical (remove zone casts) or creative |
| B | saturation | `saturation` | creative |
| C | gamut compression (ACES RGC) | none | technical |
| C | highlight remap, then ACES 2.0 tone scale (grey at 10 %) | `scene_white`, `white_level`, `hl_knee`, `tone_mode`, `shoulder_desat` | technical |
| C | to linear Rec.709 display light | none | |
| D | qualified secondaries in OkLCh | `secondaries` | creative (skin protection can be technical) |
| E | `looks.apply_look(rgb, look)` | `look` | creative |
| F | gamut compression into Rec.709, soft peak, encode | `peak_knee`, `display_gamma` | technical |

Per-grade constants come from `prepare_grade()`, which returns a `PreparedGrade`: a dict subclass whose items are the
complete validated grade (so `json.dumps` works and gives every default) and whose attributes hold the constants
(`m_main`, `m_zone`, `n_wb`, `m_cam`, `scene_white`, `remap = (knee, ramp, k)`). A plain dict is never taken as
prepared (a `_prepared` key in input means nothing). A port uploads the attributes as uniforms and runs the per-pixel
code. `grade_stages()` returns `scene` (after B), `display_linear` (after C) and `code`.

## v1 compatibility

A dict without `"version"` (or with version 1) is a v1 dict. For it, `clip_desat=0`, `scene_white=None`,
`peak_knee=None` (hard clip) and `tone_mode='channel'` are used. The self-test compares it with a frozen copy of the
committed v1 transform on 40 000 colours: the maximum difference is 0.0. A v2 dict (`"version": 2`) gets the new
technical defaults. Metadata keys (`session`, `notes`, `own_exposure`, ...) and keys starting with `_` are ignored. An
unknown key that is close to a parameter name (`expsure`) is an error ("did you mean 'exposure'?"); other unknown keys
are reported with `warnings.warn` (once per key) and in `PreparedGrade.warnings`, or are errors with `strict=True`. `hl_gain`/`hl_end` (from the removed sketch) are errors unless they are neutral.

## Decisions and their evidence

All scripts and outputs are in `scratchpad/colorist/grade-engine/`: `eval/`, `plots/` and `frames/`.

**Sensor clip** (`eval/measure_clip_level.py`, `clip_level.json`): across all 48 clips, the max-channel histogram of
the cached log frames has a plateau at 8-bit 224/255 (code 0.878) at every ISO from 800 to 25600. Some high-ISO clips
show 225-226, which is noise. A few pixels go above it, from chroma subsampling. Default `clip_code` = 0.875, which is
scene-linear 12.5 (about 6.1 stops over grey).

**Scene white / highlights** (`eval/ts_eval.py`, `eval/ts_eval_c.py`, `plots/tonescale_W2.2.png`). The task gave
these criteria: grey and everything below stay where they are; monotonic and C1; the upper mid-tone code slope rises
by at most about 1.5x; skin (0.2-0.5) moves by less than 0.1 stop; clipped white reaches 95-100 %.
- (a) Re-deriving the ACES constants with r_hit = W and re-solving `c_d` to hold grey at 10 %. It moves the shadows
  by 0.10-0.40 stop for W of 2-8, and it does not lift white. At W = 2 it reaches only 82 % code; the curve is almost
  v1 (see the plot). Rejected.
- (b) The post-tone-scale display stretch (the earlier sketch). Grey and skin stay exactly in place. The slope ratio is
  2.39 at W = 2, 1.81 at W = 3 and 1.57 at W = 4. The output goes past 1 (up to 1.56), so a hard clip is needed and
  the clip leaves a kink. Removed.
- (c) Chosen: a scene-domain log remap before the tone scale. It is the identity up to the knee (`hl_knee`, 1 stop
  over grey), then rises by `k * h(u)`, where h is a quadratic ramp turning linear; the asymptote stays at 1 (no clip).
  Round 1 solved `k` only so that `scene_white` reaches `white_level`. The tester showed that with `scene_white: 'auto'`
  8 of 11 picnic (S3) clips have W 1.4-2.6, where that broke the criteria (C0076, W 1.36: skin +0.18 stop, slope 2.2x)
  and differed clip to clip.
- Round 2, bounded remap: `solve_highlight_remap` now caps `k` so that the code slope over 0.18 .. 1.5 W never exceeds
  `HL_MAX_SLOPE` = 1.5x the standard curve's and scene 0.5 (`HL_SKIN`) moves at most `HL_SKIN_SHIFT` = 0.05 stop. It
  may raise the knee in 1/8-stop steps (at most 12 tries) when that lets the curve reach further within the limits. When
  white_level cannot be reached, clipped white stops below it, but always above the standard curve. Measured
  (`eval/scene_white_s3.py`, `scene_white_s3.json`, all 48 demo grades as v2): worst slope 1.500x, worst skin shift
  0.050 stop. S3 with auto W: clipped white 85.0 % (C0076, W 1.36; v1 77 %), 88-95 % for W 1.6-2.6, 95.7 % from W 3.
  Self-test at W 1.36 / 1.6 / 2.2 / 3 / 4 / 12: white 85.0 / 88.4 / 93.7 / 95.7 / 95.7 / 96.4 % signal.
- Price: below W of about 3, white is not reached (85-95 %): that is what an 8-bit source can take without the
  slope limit being exceeded. Plot with stop ticks and the slope-ratio panel: `plots/tonescale_W2.2.png`.
- `scene_white: 'auto'` pushes a camera pixel at clip on all channels through layers A-B. Because exposure differs per
  clip, auto W differs per clip, and so does the highlight curve. **Recommended: one scene white per shoot or scene:**
  `w = colorsci.shared_scene_white(grades_of_the_scene)` (median of the auto values; `'min'`/`'max'` available), then
  write `"scene_white": w` into each grade. With the bound the skin difference between auto curves is at most 0.02
  stop anyway; sharing makes the highlight rendering identical across a scene.

**Per channel vs. norm tone scale** (`eval/tone_mode_eval.py`, `tone_mode_eval.json`, `frames/tone_mode_sheet.jpg`).
Seven real frames were used: skin in daylight and in the evening, bright sky, foliage, two night-practical frames and
a warm practical. Each was graded with its v1 exposure, neutral and black.
- Per channel: saturation changes by **-15 to -32 % per stop** of exposure. Shots that differ only in exposure
  therefore differ in saturation, which works against matching. Hue error is 0.5-2 deg on skin, but 8 deg
  (p95 12-14 deg) on the brightest 10 % of the night frames, where orange lamps drift towards yellow.
- Norm (max RGB) with `shoulder_desat` 0.6: about 0 % saturation change per stop (worst case -4.8 %), and 0.0-0.4 deg
  hue error on skin. (The round-1 script labelled norm as 'v2 channel' because version 2 now defaults to norm; fixed
  in round 2 with `tone_mode='channel'` set explicitly, and the json and sheet were regenerated. Numbers above are from
  the corrected run.) The shoulder blend gives a path to white of 0.5-2 deg in the brightest areas.
- Visually the difference is modest. Norm looks slightly richer, especially in foliage. With `shoulder_desat` 0,
  lamp-lit leaves turn neon, so 0.6 is the default.
- Chosen: `norm` is the v2 default, and `channel` stays available.

**Neutral flare** keeps every pixel's channel ratios (test: 2e-16), so it adds no shadow tint. It is a soft toe:
`flare = 0.01` takes 0.18 to 0.1705.

**Temp / tint unit**: one step is 0.002 in u'v' at the D65 white. That is about 2 MacAdam steps and about 3.9 mired.
The step runs along the CIE daylight-locus tangent, with +temp warmer and +tint magenta. It is applied as a CAT16
von Kries shift that keeps luminance, so it is the same size in every shot. The test is exact in scene-linear (5.000
steps). On the display the per-pixel tone curve's mid-tone contrast enlarges it to about 1.2x (5.99 steps for +5).

**Secondaries** are in OkLab/OkLCh of linear Rec.709 display light, following the convention and matching
`looks.py`. The qualifier is the product of a soft hue window, a chroma band and a lightness band (smoothstep edges).
The adjustments are hue rotation, chroma gain, lightness gain and offset, and strength. Corrections are applied in
sequence. `qualifier_matte(image, q, window=None)` shows the matte; `window` (a list of normalised
[x, y, w, h] boxes, e.g. face boxes) multiplies it by `window_matte()`, a soft rectangle. Windows are spatial, so they
are a tool for analysis and masks, not part of the grade dict. Validation warns when a secondary has no adjustment or
its qualifier selects every colour (e.g. `{'qualifier': {}}`).

Presets in `QUALIFIERS`:
- skin (round 3): hue 34 deg, flat top ±8 (26-42), soft 15; chroma 0.016-0.12 (soft 0.012); lightness 0.35-0.92
- sky: hue 250 ±20 deg (reference reflectances)
- foliage: hue 130 ±25 deg (reference reflectances)

Skin was fitted in round 2 (`eval/skin_fit.py`, `skin_fit.json`) to the central regions of Apple Vision face boxes on
17 non-anamorphic clips (57 000 pixels; demo grades rendered as v2): face hue median 36 deg (clip medians 14-38),
chroma median 0.030 (daylight 0.02-0.04, warm interiors 0.05-0.07), lightness median 0.48. Mean face matte: 0.46
with the round-1 preset (hue 55, chroma from 0.03), 0.74 now; 14 of 17 clips at 0.67-1.00. Misses: C0075 (a face in
near darkness, lightness 0.17, correctly not skin-like), C0078 0.14 and C0083 0.40 (faces pushed towards magenta,
hue -13 deg, by the v1 white balance: a white-balance problem, not a qualifier one). Price: the matte also selects
23 % (was 16 %) of non-face pixels in these warm scenes (wood, tan clothing, warm walls), so combine a skin secondary
with a window or keep its adjustments small. Pixel colours only; no attribute of any person is inferred.

Round 3 (selectivity; the tester found the round-2 matte covered about 80 % of a warm interior frame at neutral WB).
`eval3/skin_fit3.py` grid-searched hue, width, softness, chroma and lightness on face vs non-face pixels under the
balanced demo grades and under neutral v2 WB (gamut + exposure only), maximising face - 2 x non-face coverage:

| preset | balanced: face / non-face | no WB: face / non-face |
|---|---|---|
| round 2 (hue 37 ±17) | 0.79 / 0.22 | 0.71 / 0.30 |
| round 3 (hue 34 ±8) | 0.65 / 0.10 | 0.60 / 0.20 |

On the tester's frames (`eval3/matte_sheet.jpg`, frame coverage no-WB / balanced): C0060 0.15/0.15 -> 0.11/0.10,
C0069 0.82/0.70 -> 0.64/0.48, C0081 0.12/0.16 -> 0.07/0.10, C0095 0.09/0.06 -> 0.06/0.03. The warm interior C0069 is
still largely selected: its walls and wood have the same hue and chroma as the faces, and raising the chroma floor
would drop daylight faces (median chroma 0.033). No colour-only qualifier can separate them; apply skin secondaries
after the primary balance and use a face window for anything strong. Self-test: under 3 % of a uniform Rec.709 code
cube is selected (2.2 %). Hue edges were kept at 15 deg soft because a 10 deg edge pushed the 65³ LUT over its bound.

## LUT accuracy

Measured as CIELAB dE76 with tetrahedral lookup on 20 000 realistic camera colours (channels within ±0.12 code):

| Grade | 33³ max / p99 | 65³ max / p99 |
|---|---|---|
| v1 dict | 1.27 / 0.70 | 0.60 / 0.21 |
| v2 defaults, exposure -2.2 | 4.7 / 1.39 | 2.9 / 0.41 |
| v2, all layers + 3 secondaries | 15.2 / 3.45 | 4.6 / 1.48 (mean 0.13) |
| real frames, v2 (tester's t2, 5 frames) | | max 0.36-1.46, p99 0.20-0.33 |

Round 2 changes: the clip ramp now runs on a 24-norm (catches one-channel clips) and the skin preset is wider.
At 65³ the maximum dropped (5.7 to 4.6) and p99 rose (1.10 to 1.33); at 33³ one colour near a skin matte edge inside the
clip ramp reaches 15. Thresholds in the self-test: 65³ max < 5, p99 < 1.5; 33³ max < 16, p99 < 3.5. Error sources:
- The near-clip desaturation ramp (`clip_soft` 0.12 wide) on a 24-norm.
- Secondary matte edges at low chroma, where hue changes quickly.

**Use 65³ for finals.** 33³ is preview only.

## Clip desaturation (round 2)

The ramp is driven by `clip_norm`, a smooth maximum (mean(c^24))^(1/24) (`CLIP_NORM_P`): exact for a neutral and within
4.5 % of the top channel when one channel alone is high (the round-1 8-norm was 13 % low). Tester's red-clipped lamp
`[0.875, 0.70, 0.45]` with a warm WB: display code [0.995, 0.768, 0.738] in round 1, [0.981, 0.870, 0.856] now
(spread 0.26 -> 0.125); neutral clip unchanged at 0.965. It stays partly tinted because G and B still carry
real information below clip. The neutral target's brightness is max(luminance, 0.3 x largest working channel)
(`CLIP_TARGET_MIN`). Before, a saturated blue above clip was blended towards its near-zero luminance and went darker
as it got brighter (tester t4: luma code 0.194 -> 0.131). Now t4 shows no negative step. The self-test checks six
saturated directions to code 1.0 under three grades: the largest dip in display-linear luminance is 1.8e-4 (at
exposure -2 with a warm WB, norm mode) and the lowest value is -1.2e-5.

## Limitations

- Only S-Log3 input is implemented.
- Highlight remap: below a scene white of about 3, clipped white reaches only 85-95 % signal, because of the 1.5x
  slope and 0.05-stop skin limits. That was chosen over banding and moving skin.
- Clip desaturation: clips that are high in one channel only are about halved in tint, not neutral.
- The 33³ LUT is visibly inaccurate in a few near-clip colours when a grade has secondaries. Use 65³ for finals.
- Temp/tint appear about 1.2x larger on the display than in their scene-referred unit.
- The skin preset still selects warm walls/wood in warm interiors (C0069 about half the frame) and covers about 65 %
  of face pixels; combine with a face window. Refit with `eval3/skin_fit3.py` once the v2 solver's white balance exists. Sky and foliage have not been fitted.
- Secondaries use OkLab on possibly negative linear values (cbrt keeps the sign), which is fine after gamut
  compression.
- The colour-science cross-check (S-Log3, S-Gamut3 matrices, CAT16, OkLab, temp in mired) was done by the tester's
  `t1.py` and re-run in round 2 with unchanged results.

## Porting notes

Everything per pixel uses only these operations: 3x3 matrices, `pow`, `log2`, `exp2`, `cbrt`, `atan2`, `sin`, `cos`,
`clamp`, smoothstep, max/min of 3, and a 3-way branch (the remap's piecewise `h`, the S-Log3 split).

- `gamut_compress` loops over channels, and `np.where` stands for per-pixel selects.
- The only iterative steps run once per grade on the CPU: the bounded remap solve (knee search and bisections on `k`,
  about 0.15 s uncached, cached per (W, white_level, knee)) and `'auto'` scene white. The shader receives
  `remap = (knee, ramp, k)`.
- `white_shift_matrix`, `white_balance_matrix` and the three zone matrices are 3x3 constants.
- The three-way balance is a per-pixel weighted sum of three matrices.
- The look hook (`looks.apply_look`) must be ported separately.

## Recipe looks (README 20)

When a grade's `look` is a recipe look (`"type": "recipe"`, by reference or inline), `grade_stages` develops the
technical base's scene stage (the grade with saturation, contrast, shadows and highlights trims neutral) with
`recipe.develop` instead of layers C-E; `strength` mixes the result with the technical base's display code.
`recipe_look(look)` tells. A 65-point LUT of it is less exact than of an ordinary grade (mean 1.2, p99 10 ten-bit codes
on camera colours): the recipe has kinks (black anchor clamp, hard display white, the display gamma near black).
