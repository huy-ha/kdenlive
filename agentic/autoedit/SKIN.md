<!--
SPDX-FileCopyrightText: 2026 huy-ha
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->
# skin.py: the skin-tone instrument

The colourist's skin tool: where the skin is, what colour it is after a grade (and before the display rendering), how
consistent it is across the shots of a scene, and what the grade could change. Everything runs on this Mac (Apple Vision
on-device, numpy). No face is matched or clustered by identity and no personal attribute is inferred: only the
distributions of measured pixel colours are compared.

## Commands

```
PY=~/kdenlive-wt/_venv/bin/python
$PY skin.py selftest                                     # synthetic patches, mask refinement, end-to-end through the grade
$PY skin.py scan --all                                   # Vision over every cached frame (~100 s for 1187 frames)
$PY skin.py scan --clips C0087,C0088 [--out DIR] [--force] [--tiles]
$PY skin.py measure --clip C0087 --grades GRADES.json [--grade-id C0087@2] [--allow-default] [--frames 3,5] [--body] [--overlays DIR] [--full]
$PY skin.py report --edl EDL.json --grades GRADES.json --out DIR [--overlays] [--allow-default]
```

Grades are never guessed. A missing or invalid grades file (validated by `colorsci.load_grades`), an explicit grade id
(EDL `grade` field or `--grade-id`) that is not in the file, or a clip without a grade is an error; the engine's
`DEFAULT_GRADE` is used only with `--allow-default`. Every report row and `measure` output records `grade_source`.
User errors (unknown clip, missing EDL / grades, bad grade id) end with one line `skin.py: error: ...` and exit code 2,
before any work is done (nothing is created in the scan directory).

The scan cache defaults to `scratchpad/colorist/skin/scan` (env `SKIN_SCAN`): `<clip>.json` with one record per cached
frame, plus `masks/<clip>/NNNNN.png` (person mattes, 240 px wide). `report` and `measure` scan any clip that is missing.

`report` writes `skin_report.json`, `skin_report.md`, `skin_strip.jpg` (graded face crops in cut order, the picture to
judge consistency by), `skin_vectorscope.png` (skin pixels only, zoom 1..6 chosen so the 99th-percentile radius fits,
off-scale pixel count printed, the brown line is the skin-tone line; shot numbers sit on an arc outside the skin cloud,
spread so they never overlap, with a leader line to each shot's median, and a legend lists shot / hue / radius) and with
`--overlays` `masks_NN.jpg` (fixed-size tiles: graded crop | candidate region blue, sampled skin magenta; a second label
line gives the reasons when confidence was lowered).
`measure --body --overlays` also writes `<clip>_body_NNNNN.jpg` (person matte blue, other exposed skin cyan).

## Pipeline

1. **Detection** (`vision/vision_scan.swift`, built into `vision/build/vision_scan`; skin.py rebuilds it when the source
   is newer). Run with `--requests face,quality,lmpoints,personseg` on the cached preview frames *after* the anamorphic
   de-squeeze and crop that render.py applies, so all boxes and points are in final-frame coordinates (960 x 540).
   Per face: box, roll / yaw / pitch, capture quality, the landmark constellation (contour, eyes, brows, nose, lips,
   pupils). Per frame: a person matte. Detection uses the preview-LUT frames (contrast helps the detector); measurement
   never does.
   *Fix in the helper:* on macOS 27 the newest landmark revision (revision4) returned a collapsed constellation (every
   point at one spot outside the face) for 354 of 795 faces, mostly small or turned ones. Those faces are re-run with
   the previous revision (revision3); `landmarks.lm_rev` records which one was used. After the fix: 441 faces rev4,
   354 rev3, 0 degenerate. skin.py also checks the constellation itself (`landmarks_valid`).
2. **Geometric mask** (`geometric_mask`): convex hull of face contour + brows + a forehead band (brows moved 45 % of the
   brow-to-mouth distance upwards), eroded by 4 % of the face width (keeps off hairline and background); minus eyes
   (dilated 2 x 12 % of the interocular distance), brows, outer lips, and the lower half of the nose (nostrils).
   Faces under 28 px wide or without valid landmarks get a cheek / nose patch (ellipse in the box) instead.
3. **Pixel refinement on the graded picture** (`refine_mask`): drop clipped pixels, speculars (above the 98.5th luma
   percentile of the face), shadow terminators (below 45 % of the median luma), then keep the dominant (Cb, Cr) cluster:
   seed = mode of a smoothed 2-D histogram, preferring bins inside the plausible skin wedge (60..200 deg, radius >= 0.008)
   so that sleeves, glasses or hair that outnumber skin inside the outline do not win; then three trimmed-median
   iterations with radius 2.5 x the median distance (at least 0.012). Deterministic.
4. **Jitter consensus** (`JITTERS`): every face is measured on 5 outlines (as detected, and shifted by 3 % of the box
   left / right / up / down) on the same graded crop; the reported numbers and mask are those of the variant closest to
   the median of the variants (hue / 3 deg + stops / 0.3). `info.jitter` gives the range over the variants.
5. **Confidence** per face: high (landmarks, face >= 60 px, |yaw| <= 35, >= 200 skin pixels, cluster >= 50 % of the
   candidates), medium (>= 60 pixels and face >= 30 px), low otherwise, and always low when the detector confidence is
   below 0.35 or the cluster centre is outside the skin wedge. Caps to medium (reasons in `info.conf_notes`, printed on
   the mask sheet): detector confidence < 0.45 (occluded or blurred faces score low; the 25th percentile on this
   footage is 0.50), Vision capture quality < 0.12, less than 35 % of the outline kept, jitter variants disagreeing by
   > 3 deg or > 0.3 stops ('unstable'; > 8 deg or > 0.8 stops -> low), and a face sample whose hue is > max(6 deg,
   3 MAD) from the median of the clip's other trusted face samples (hue only, no identity: skin hue varies little
   between people, saturation and exposure do). Clip summaries use high / medium faces and fall back to
   low ones only when nothing else exists (and say so); the scene reference uses only shots with high / medium skin.

## Measurements (per face, after the grade)

Display-referred (Rec.709 / BT.1886 code values, BT.709 luma weights): hue = vectorscope angle of the median (Cb, Cr)
(counter-clockwise from +Cb), its IQR, signed deviation from the skin-tone line (`line_dev_deg`, + = towards yellow,
- = towards red / magenta) and signed perpendicular distance (`line_dist`, Cb/Cr units), vectorscope radius, CIELAB
L* a* b* and chroma, OkLCh chroma and hue, luma % median and 10th / 90th percentiles (shadow side / lit side).
Scene-referred (working space after the scene grade, before the display rendering): `stops` = log2(median skin
luminance / 0.18), and log2(R/G), log2(B/G). The same numbers for the **surround** (ring between 1.25 x and 2.2 x the
face box, minus all faces). Per clip: medians over the sampled frames and temporal stability (robust sd and range of
the per-frame hue and stops).

The skin-tone line is taken from scopes.py (`SKIN_TONE_LINE_DEG`, 123 deg) when present; skin.py's fallback is the same
value with the same reasoning as scopes.py: 123 deg is the graticule convention, and measured skin lands at about
123-125 deg. (The NTSC I axis transformed into BT.709 Cb/Cr is about 130.5 deg; scopes.py keeps it for reference only.)

## Which frames a segment uses

`report` measures only scan frames (1 per second, frame N at t = N-1 s) inside the segment's [in_s, out_s], or at most
0.5 s outside it; such frames are listed in `frame_offsets_s` and the strip tile says "(+x.xs out)". Frames from
elsewhere in the clip are never used. A segment without face frames is reported as "no face detected in N sampled
frames (t=a..b s); look at the shot itself" (`sampled_frames` lists them; a blank strip tile says the same): it means the
detector found nothing at 1 frame/s, not that the shot has no face. A segment with faces in only one frame has no stability numbers (`stability_note`). Short segments (< 1 s) may
contain no sampled frame at all even if a face is on screen. Strip tiles show frame, face width in px and
"small" for faces under 60 px (those tiles are upscaled from the 960-px frame and look soft).

## Scene comparison, flags, suggestions

Per edit (scene): ONE entry per grade id (segments of the same grade, e.g. a clip cut twice, are pooled first, so they
do not get double weight), built from trusted (high / medium) shots; the scene is the median of those entries, and the
hue spread is across entries. `scene.grades_in_reference` gives their number; under 3 the report adds a NOTE that the
flags are weak (S2 currently rests on 2). Flags per shot
(thresholds printed in every report): hue >= 4 deg from the scene median, >= 12 deg from the skin-tone line,
>= 0.5 stops from the scene's skin exposure, chroma <= 0.7 x or >= 1.4 x the scene median, hue unstable within the shot
(sd >= 4 deg). Every flag of a low-confidence shot carries "(low-confidence mask)"; those shots get no suggestions.
Direction words: "towards yellow" / "towards red", but "towards magenta" when the hue has gone past red (angle < 90 or
> 300 deg) and "towards green" past yellow (190..300 deg).
The surround hue is the angle of the median surround (Cb, Cr) (never a median of angles); a surround with radius < 0.01
is shown as "- (neutral)".

Global or local cast: the skin's departure from the scene median in (Cb, Cr) is compared with the surround's departure
from the scene's median surround (`surround_shares_cast` = projection ratio). >= 0.5 means the cast is shared.

Suggestions (never applied) are made ONCE PER GRADE ID: segments that share a grade (the same clip cut twice, or an
explicit `grade` id) are pooled (median skin Cb/Cr and stops, pooled skin samples) and get a single suggestion with
`segments: [...]`; the other segments carry `{"op": "see", "see_segment": n}`. So applying every suggestion never stacks
two corrections on one grade. Verified on S3: the pooled C0077 secondary (segments #1 and #10) brings both from
109.4 / 110.4 deg to 117.6 / 117.7 deg (scene 117.3).
- `exposure`: new grade exposure = old - (shot stops - scene stops), when the shot's faces are >= 0.5 stops off.
- `balance`: when the cast is shared, a new `neutral` (log2 R/G, B/G) fitted by Gauss-Newton through the real
  `grade_transform` so that the skin's vectorscope hue reaches the scene median (`skin_hue_after_deg` = verified result).
- `skin_secondary`: otherwise, a colorsci layer-D secondary (`qualifier` in OkLCh fitted to the shot's own skin pixels,
  `hue_shift` in OkLCh degrees fitted by secant through the real transform, `chroma_gain`), limited to +-12 deg and
  0.75..1.33. Append `suggestion['secondary']` to `grade['secondaries']` to try it.

Suggestions are one Gauss-Seidel step against the current scene reference: exposure and balance changes move that
reference, and the 12-deg limit can stop a secondary short, so re-run the report after applying them. Measured on S3
(round 4): pass 1 hue spread 24.0 -> 14.5 deg (C0077 and C0083 limited at +-12 deg; the scene exposure moved +0.15 st
and C0084 picked up a new 0.6-stop flag); pass 2 -> 4.9 deg, every trusted shot within 4 deg of the scene and no
exposure flag left.

## Verification (December 2026, v1 grades of the demo)

- Round 3 (after the tester's second round, outputs in `scratchpad/colorist/test-skin/round4/`): the tester's
  jitter study (`round3/t_jitter.py`, 57 measurements on C0067 / C0087 / C0082, box shifted 4 %, half resolution) went
  from max 16.8 deg / 1.87 stops to max 3.5 deg / 0.33 stops (median 0.08 deg / 0.03 st, p90 2.0 deg / 0.12 st).
  Over 176 faces of 6 clips, 24 (14 %) are marked unstable and capped. The occluded face (C0090 f4, hands in front,
  detector 0.37) is now 'medium' with the reason printed; its numbers did not change much because the hands are skin
  too (hue 118.5 vs 119.7 for the clip). Error paths (missing grades / EDL, unknown clip, unknown grade id) give
  one-line errors. Reports: S1 0.2 s, S2 3 s, S3 25 s, S4 64 s, S5 0.2 s (drawing masks on the face crop only and
  measuring 5 outlines is faster than the old single full-frame outline).

- Round 2 (after the tester's findings): S2 shot #9 (C0075, segment 26-33.5 s, faces only at 7-10 s) is now "no face in
  segment" with no flags; S2 has 2 shots with skin (C0067, C0069), the other 7 segments have no face in their span.
  Earlier S2 numbers that included faces from outside the segments are obsolete.

- Self-test: BT.709 red 102.9 deg, yellow 174.8 deg; a synthetic patch built on the skin line measures 123.12 deg,
  luma 60.0 %; mid grey 0.000 stops; white L* 100, Oklab L 1; refinement rejects a hair band and a specular; a
  synthetic S-Log3 face through the default grade measures exactly the expected stops / hue / luma.
  Lab matches colour-science to 1e-13, Oklab to 1.1e-4 (matrix rounding), YCbCr exactly.
- Masks looked at (mask sheets of S2, S3, S4: about 120 faces): adults frontal and three-quarter are good (glasses
  frames partly kept at small sizes). Babies in S3 / S4 are covered well when the face is >= 40 px, including profiles
  (yaw 50-65). Failures seen and how they end up: a cat face printed on a baby's shirt was detected as a face (low
  confidence: detector score < 0.35); a face hidden behind a bowl / a raised sleeve (C0079) picked hair or sleeve
  (flagged low: outside the skin wedge or low detector score); a night face (C0075, luma 9 %) has no measurable hue
  (low); faces of 24-30 px in the S3 wide (C0077) use the cheek patch, which includes the nose and sometimes a glasses
  bridge (medium / low). Shadowed parts of a face are often excluded by the chroma cluster, so the 10 % luma figure is
  the shadow side of the *sampled* skin, not of the whole face.
- S1 (lake) and S5 (night walk) contain no detected faces (confirmed by an independent earlier Vision scan): no skin
  numbers there.
- Stability (69 high/medium faces from C0067, C0077, C0081, C0082, C0087, C0089, C0090; geometry shifted by 3-6 % of the
  box, and frames at 480 x 270): jitter median / p90 change hue 0.12 / 0.91 deg, luma 0.5 / 1.9 %, stops 0.03 / 0.14,
  chroma p90 2.7 %; half resolution hue 0.08 / 2.6 deg, luma 0.2 / 2.1 %, stops 0.02 / 0.18, chroma p90 6 %. A few
  faces switch cluster (max 18.6 deg / 1.9 stops): single-face numbers are noisy, which is why clips use medians over frames.

## Limitations

- Faces smaller than ~24 px (960-wide frames) are not detected; `--tiles` exists but on 960 px frames it gains little.
  Measuring on 4K frames would help the wide shots.
- Other exposed skin (`--body`): person matte x a Mahalanobis colour model seeded from the face. It finds hands and arms,
  but also skin-coloured objects (a beige bag in C0081): experimental, reported separately, never used for flags.
- The global-vs-local cast test assumes that the surrounds of a scene share the light; with very different backgrounds
  (sky vs foliage) the ratio is noisy.
- Secondary suggestions often hit the 12 deg limit when the scene median itself is pulled by a few shots; a colourist
  should look at the strip before applying them.
- Occlusion is detected only indirectly (detector confidence, kept share, jitter, clip hue outlier). A hand or other
  skin-coloured occluder with a confident detection still passes; a sharpness test was tried and did not separate the
  occluded face from soft-focus ones, so it is not used.
- The unstable cap triggers mostly on stops (lit / shadow side entering or leaving the outline), so large, contrasty
  faces in side light can be 'medium' although their hue is solid.
- A full report with overlays takes 0.2-65 s per sequence on the shared machine.
