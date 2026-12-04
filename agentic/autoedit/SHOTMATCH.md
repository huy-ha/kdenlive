# shotmatch.py: the shot-matching instrument

A colourist matches shots by putting them side by side, on the picture and on the scopes, zone by zone (blacks, key,
highlights, neutrals in each zone, saturation, memory colours), and then makes small primary moves on the shot that
is off. `shotmatch.py` gives an agent the same instrument: numbers with perceptual units and verdicts, ranked moves
in the grade engine's own parameters, and pictures to look at. It never changes a grades file by itself: it measures,
suggests, and (with `refine`) proposes a refined grade dict.

Dependencies: standard library, numpy, PIL, and `colorsci.py` (the grade engine; all grading goes through
`colorsci.grade_transform`, so a measurement is the exact engine output, within about 0.015 stop of the renderer's
65-point tetrahedral LUT on a grey ramp).

## Command line

    PY=~/kdenlive-wt/_venv/bin/python
    cd ~/kdenlive-wt/agentic/agentic/autoedit
    $PY shotmatch.py selftest
    $PY shotmatch.py signature C0084@5-9 --grades G.json [--masks masks.png] [--out sig.json] [--exact]
    $PY shotmatch.py compare  C0086@6.5-14 C0078@8.6-12 --grades G.json [--grade-a ID --grade-b ID] [--refine 4] \
                              [--picture side_by_side.png] [--out cmp.json]
    $PY shotmatch.py sequence EDL.json --grades G.json --out DIR [--scenes override.json] [--pictures] [--exact]
    $PY shotmatch.py splitscreen A B --grades G.json --split 0.4 --out split.png
    $PY shotmatch.py cutstrip EDL.json --grades G.json --out strip.png [--cached] [--report DIR/report.json]
    $PY shotmatch.py sheet    EDL.json --grades G.json --out sheet.png [--cols 4]

Shot syntax: `C0077` (whole clip), `C0077@6` (one cached frame, t = 6 s), `C0077@6.3` (a non-integer time is
decoded from the camera original), `C0077@4.5-9` (up to 5 cached frames inside the range). `--exact` decodes every
sample from the camera original with ffmpeg instead of the 1 fps cache. Defaults for `--cache`, `--squeeze`,
`--vision` point at the scratchpad (environment overrides: AUTOEDIT_CACHE, AUTOEDIT_SQUEEZE, AUTOEDIT_VISION).
Grades files are read with `colorsci.load_grades` (validated); v1 dicts (no "version") render with v1 semantics.
A segment's `"grade": "<id>"` selects a segment-specific grade.

Python API (for agents): `Footage`, `measure_shot`, `signature`, `compare`, `suggest_moves`, `apply_moves`,
`refine`, `analyse_sequence`, `report_markdown`, `splitscreen`, `side_by_side`, `waveform`, `vectorscope`,
`cut_strip`, `contact_sheet`, `class_masks`, `mask_picture`.

## Frames and geometry

Cached frames are 960 x 540 S-Log3 JPEGs (frame N at t = N - 1 s, nearest frame used); originals are decoded by
ffmpeg at 960 x 540, 16-bit RGB, full range, BT.709 matrix (as render.py scales them). Then render.py's crop is
applied (`crop_box`, same arithmetic): the canvas is 2.388:1 (3840 x 1608) when the shot or the sequence contains an
anamorphic clip, otherwise 16:9; anamorphic clips are de-squeezed by 1.6 and cropped at the sides, 16:9 clips on a
scope canvas are cropped top and bottom. Analysis pictures are 640 px wide; viewing pictures use their own width.
Face boxes from Apple Vision (stored-frame coordinates) are mapped through the same crop.

## 1. Signature (per shot, pooled over its sampled frames)

| field | content |
|---|---|
| `luma_pct` | Y' (BT.709 weights) x 100 at p0.5, p1, p10, p35, p50, p90, p99, p99.9 and the mean |
| `L` | CIELAB L* of a grey at p1, p10, p50, p90, p99 |
| `stops` | the same percentiles as scene-linear stops about 0.18, through a fixed reference rendering (v2 engine, standard tone scale): comparable across shots whatever their grades |
| `contrast` | p10-p90 range in %, in L*, in stops; local contrast = mean abs(Y' - box-blurred Y') x 100, radius width/120 |
| `neutral.{shadows,mids,highlights}` | median a*, b* (CIELAB, D65) and Cb, Cr of the near-neutral pixels in L* 8-35 / 35-70 / 70-95, with their L* and support; `null` when support < 0.5 % |
| `saturation` | mean C*ab (L* 5-97), p95 C*ab, mean Cb/Cr radius |
| `memory.{foliage,sky,skin}` | OkLCh L, C, hue (circular median) and CIELAB L*, a*, b* of the class, pixels, support |
| `scene_facts` | EV100 from ISO / shutter / f-number (and without the aperture term when the lens reports none), exposure applied, median scene-linear key as recorded (after black / flare) and after layer B, relative scene luminance (key + EV100), ISO, shutter, f-number, white-balance mode |

Near-neutral selection, round 2: the pixel set is chosen on the shot rendered through `selection_grade(grade)`, which is
the grade with `neutral`, `temp`, `tint` and `balance` reset, and then measured on the shot as graded (`signature(pics,
boxes, scene, select=...)`; `signature_of(codes, grade)` and `measure_shot` do this for you). So the set of measured
pixels cannot depend on the white-balance controls that the balance moves change: a cast that the grade adds is
measured at its full size, and refine keeps measuring the same surfaces while it corrects. Round 1 selected on the
graded picture itself. A cool cast then pushed light-blue clothing on C0084 into the sky exclusion, and the measurement
jumped to other surfaces: a wrong-sign move with a false "match" after refine. Calling `signature(pics)` without
`select` keeps that old behaviour and is not recommended. Between DIFFERENT clips the selection still depends on
content (each shot is selected on its own balance-free rendering). When the two near-neutral sets are probably different surfaces (their L* differ by more than
10 or their supports by more than 3x) the attribute's detail says `UNRELIABLE: ...` and carries `reliable: false`; `compare()` lists them under
`warnings`; balance moves built on them are advisory (refine does not apply them), and the cut strip greys them out.

Within a zone (`neutral_cluster`): seed = median (a*, b*) of the least chromatic 20 % of the
zone; then up to five median-shift steps over pixels within 5 a*b* units of the centre, the centre never moving more
than 4 units from its seed. Pixels in the foliage hue range (OkLCh 90-175 deg, C >= 0.015) or the sky hue range
(200-275 deg, C >= 0.02) are never neutral candidates. Why: a chroma gate around the origin hides a cast (it keeps
selecting whatever is least chromatic, which changes with the cast), while an unconstrained cluster walks onto dark
grass (seen on C0084: the "shadow neutral" was dull foliage until the exclusion was added). Blue-lit white clothing is
excluded too, which matches the v1 reviewer's advice not to neutralise skylight on clothing. On C0084@6 the
balance-free selection lands on tree trunks and the bright background, not on the pale clothing (mask picture under
test-shotmatch/round2/): consistent between A and B, which is what matching needs, but the ABSOLUTE neutral of that frame
should not be trusted.

Relation to scopes.py: `scopes.measure_tonal_balance` is the general instrument: smooth luminance bands, Cb/Cr mean shift
with a preference for the origin, no memory-colour exclusions. shotmatch keeps its own estimator for three reasons. Its
zones are L* bands that match the moves' Jacobian patches. It excludes foliage and sky, because matching shots across
a grass-heavy scene needs that. And it needs the balance-free selection above, which scopes cannot do (it never sees the
grade). The self-test checks that the two instruments agree in sign on a C0084 cast in all four directions. In size
they agreed within 0.5 a*b* (scopes +3.00 / -3.10 / -4.19 / +3.95 against shotmatch +3.09 / -3.61 / -4.21 / +4.09).

Memory-colour classes (OkLCh of linear Rec.709 display light; colorsci's QUALIFIERS use the same space):

| class | hue (deg) | chroma | lightness | other | minimum support |
|---|---|---|---|---|---|
| foliage / grass | 100-160 | 0.035-0.40 | 0.25-0.85 | | 1 % of pixels |
| sky | 215-265 | 0.025-0.40 | 0.55-0.98 | top 60 % of the frame | 1 % |
| skin | 20-95 | 0.02-0.20 | 0.30-0.92 | inside the central 60 % of a supplied face box | 150 pixels |

Skin is only measured when a face box is supplied (Apple Vision `faces` boxes with confidence >= 0.4 from the jsonl;
for exact-time frames the boxes of the nearest cached frame are used if it is within 0.5 s). Only pixel colours are
measured; no attribute of any person is used or inferred. `signature --masks out.png` shows the graded frame next to
the masks (neutral magenta, foliage green, sky blue, skin orange).

## 2. Comparison, thresholds, moves

`compare(A, B, gradeB)` gives per attribute the difference B - A, a verdict and the ratio to the jarring threshold;
the cut score is the worst ratio over the core attributes (>= 1 is jarring).

| attribute | unit | matches below | jarring from |
|---|---|---|---|
| key | dL* of the median | 2 | 5 |
| black | d Y' % at p1 | 1.5 | 4 |
| white | dL* at p99 | 3 | 8 |
| contrast | dL* of the p10-p90 range | 3 | 8 |
| balance mids / highlights | dE*ab in (a*, b*) of the near-neutrals | 2 | 5 |
| balance shadows | dE*ab in (a*, b*) | 3 | 8 |
| saturation | abs(ln ratio) of mean C*ab | 0.10 (10 %) | 0.25 (28 %) |
| skin | dE*ab in (a*, b*) | 2.5 | 6 |
| foliage, sky (advisory) | dE*ab in (a*, b*) | 3 | 7 |
| local contrast (advisory) | abs(ln ratio) | 0.15 | 0.4 |

Justification. The CIELAB just-noticeable difference is usually given as dE*ab about 2.3 (Mahy, Van Eycken and
Oosterlinck 1994; Sharma 2003, Digital Color Imaging Handbook). For complex pictures rather than patches, Stokes,
Fairchild and Berns (1992, "Precision requirements for digital color reproduction", ACM TOG) found a mean
perceptibility tolerance of about dE*ab 2.2 for global shifts of a whole image; acceptability tolerances in the
image-reproduction literature are typically about twice that, dE*ab 4-6. Hence "matches" < 2 and "jarring" >= 5 for
neutral balance and for lightness of the key (a dL* of 2 at mid grey is about 0.1-0.15 stop through the ACES tone
scale, 5 is about 1/3 stop: a third of a stop between two shots of one scene is what a colourist would call a jump).
Shadows get wider limits because chromatic discrimination falls at low luminance and the zone carries little chroma.
White level and the 10-90 range are content-dependent (how much sky, lamp or wall is in frame), so their limits are
wider. Saturation is a ratio: 10 % of a typical mean C* of 15-20 is dE about 1.5-2, at the patch JND. Skin is tighter
than other memory colours: viewers notice colour errors on faces first (handbook notes, section 4, PDF 28). Black
level in Y' % rather than L*: L* compresses the bottom of the range, but in a dark viewing surround a 3-4 point lift
of the floor is clearly visible; the limits were set so that the v1 reviewers' "lifted blacks" complaints (p1
differences of 3-8 points) are visible-to-jarring. These are engineering choices anchored in the literature, not
measured with observers on this footage; a sequential cut is less sensitive than a side-by-side split, so the same
numbers are slightly strict for cuts.

Moves (`suggest_moves`), each with the attribute it addresses, its verdict and severity, ranked worst first, advisory
moves last:

- exposure: the camera-linear grey that B's grade renders at B's median must render at A's median; solved by
  bisection through B's actual grade (so the tone scale and the v2 highlight remap are included).
- contrast: factor = (A's p10-p90 spread) / (B's), both in camera-linear stops through B's grade.
- black: the camera-linear grey at B's p1 must render at A's p1 after the exposure move; lowering uses `flare`
  (v2 grades: luminance-based, keeps hue), raising or v1 grades use the neutral `black` offset; range-limited.
- white balance, mid-tones: `neutral` delta from the 2 x 2 Jacobian d(a*, b*)/d(neutral) of a grey patch at B's
  mid-tone level (warmer / cooler along b*, magenta / green along a*).
- shadows / highlights: what remains after the mid-tone move, on `balance.shadows` / `balance.highlights`
  ([temp, tint] steps of 0.002 u'v'), via the same Jacobian method; `[at the step limit]` marks a clamped move.
- saturation: a colourist matches saturation on something both shots share. When both shots carry a memory class
  (skin, foliage, sky) that is well measured (median OkLCh C at least 1.8x the class's chroma gate, and for foliage and
  sky at least 3 % of each frame), the factor is the geometric mean of those classes' chroma ratios. Otherwise it is
  the ratio of whole-frame mean C*ab. The text names the basis and gives the whole-frame figure. If the shared
  classes already match, the move becomes an advisory "content difference" note; when the whole-frame verdict is
  jarring it becomes an advisory `saturation: CHOOSE` move with a `choice` list (class factor and whole-frame factor)
  for the agent or the artist to decide on the picture (round 3; REPORT.md shows it). When both shots carry a measured
  face, skin alone is the basis. The saturation VERDICT stays whole-frame (that is what the viewer sees), so verdict and
  move can use different bases.
- order of operations (round 3): zone-balance moves (shadows / highlights) are `deferred` (advisory, with the reason)
  while an exposure move > 0.05 stop, a technical neutral move > 0.02 or a saturation move > 5 % is pending: the
  shadow / highlight 'neutrals' of warm and night scenes carry real chroma, so exposure and saturation move their
  a*b* (round 2 gave balance.shadows -20 / -20 for a pure -0.5 stop offset on C0070). The technical neutral is deferred
  while exposure is pending. A zone balance at its step limit is advisory. A black move of size < 1e-4 (the exposure
  move already explains the p1 difference) becomes an advisory "re-measure" note. If the mid-tone balance is
  UNRELIABLE, its neutral move is advisory and the zone balances are solved without it.
- white level, skin, foliage, sky: advisory text only (content or secondary decisions).

`refine(A, codesB, gradeB)` applies the moves, re-measures, repeats (default 4 steps, "tight" mode that also moves on
sub-threshold differences), and returns the best step and the history. Best = lowest dead-zoned score, ties broken
by the number of non-advisory moves still pending and then by the residual without dead zone (sum of |difference| /
match threshold); round 2 returned the FIRST step with score 0, which on C0095 saturation x1.3 still carried a spurious
neutral and balance.shadows +20 / +6.6 (fixed: it now returns the converged step, shadows median 0.1 a*b* from the
truth). Refine stops when no non-advisory move is left. A balance attribute that was UNRELIABLE at any step stays
advisory for the rest of the run (round 2 applied the C0078 B/G +0.27 move once the exposure change had brought the
two sets to similar L*; now the refined grade keeps v1's neutral). When the saturation difference dominates (its
ratio to the jarring threshold more than twice the mid-tone balance's), saturation is applied first and the neutral
re-measured; otherwise, while a technical `neutral` move larger than 0.02 is pending, saturation is held back (at
most two steps in a row). The 'neutrals' of
warm interiors carry real chroma, so a saturation change moves their a*b* too. Applying both moves at once made the
balance oscillate (C0070, R/G -0.15: residual -0.082 after 4 steps; with the hold-back it converges in 2-3 steps). Each
history step has `warnings`: never take a low score with warnings as a match. Black moves are flagged `[at the step
limit]` against the actual solve bounds (which depend on the current black). A zero move at the bound becomes an
advisory note.

## 3. Sequence analysis

`sequence EDL --grades G --out DIR` writes `report.json` and `REPORT.md`:

- a signature per segment from up to 5 cached frames inside the segment's own [in, out). If no whole second lies inside, the
  cached frame at floor(midpoint) is used, and the segment gets a `warning` in the report (use `--exact`). Signatures carry `times_sampled`
  (the cached frame times actually read);
- every cut compared (incoming shot B vs outgoing shot A), with moves for the incoming shot;
- scenes: clips ordered by recording time, split on a gap > 45 min, a change of white-balance mode / preset, or an
  exposure-setting jump > 2.5 stops between consecutive recordings (EV100 when both report an aperture, otherwise
  ISO and shutter only). Override with `--scenes`: `{"segments": {"3": "kitchen"}}` or `{"C0077": "picnic"}`;
- a hero per scene: the shot with the smallest median (over the other shots) of the mean attribute ratio, with
  penalties for p1 > 6 % and p99.9 > 99 % and a small bonus for establishing / long shots; every other shot of the
  scene is compared with the hero and gets its moves;
- cuts ranked worst first by score alone (round 3; before, scene-change cuts always came last); the `same scene`
  column flags scene changes.

With `--pictures` it also writes `cutstrip.png` and `sheet.png` (cached frames unless `--exact`).

## 4. Pictures

- `splitscreen`: A on the left, B on the right of a movable split line, labelled.
- `compare --picture`: A and B side by side. Under each picture are scopes.py's waveform (`render_waveform`: % and
  10-bit scales, crush and clip lines) and vectorscope (`render_vectorscope`). Both vectorscopes use the SAME zoom: the
  largest of 1x / 2x / 4x at which both traces fit (`scopes.auto_zoom`). Below them come the verdict lines and the
  moves, word-wrapped to the picture width. If scopes.py cannot be imported, the minimal built-in scopes are used.
- `cutstrip`: exact frames from the originals by default, `--cached` for the 1 fps cache (`--exact` is accepted and
  changes nothing; both together are an error). Per cut, the last frame of the outgoing shot (out - 1 frame, from the original) next to the first frame
  of the incoming shot (in), with the verdict and the failing attributes when a report is given.
- `sheet`: one frame per segment (segment midpoint, cached), labelled with segment number, clip and in-out.

Errors: unknown clips, unknown grade ids, times outside the clip, empty ranges, missing files and EDL segments that
fail these checks give a one-line `shotmatch <cmd>: error: ...` message and exit code 2. Times are not clamped any
more. In REPORT.md, EV100 for clips without an f-number (the anamorphic lens) is the aperture-free value marked `*`.

## Verification (see `selftest` and the reports under the scratchpad colorist/shotmatch/ and colorist/test-shotmatch/round2/)

Round 2 (after the independent test): the self-test has 32 cases. They cover all four cast directions on the chart,
the four directions on the foliage-heavy C0084@6, two on the night frame C0095@4 and two on the warm interior C0070@4,
each asserting the first-order sign, a size within 25 % and a refined residual within 0.03 log2. They also include
C0077 B/G +0.20 (first-order -0.193; it was -0.100 in round 1) and the cross-check against scopes.py.
`test-shotmatch/round2/t_casts_v2.py` repeats the tester's 20 cases (chart plus C0060 / C0070 / C0084 / C0095 x 4
directions): 20/20 have the right first-order sign and size within 0.017 of 0.15, and all refine to within 0.017.

Synthetic: a grey-ramp-plus-patches chart and a real cached frame (C0077) graded with known offsets; the first-order
move must have the right sign and size, and refine must bring the residual to "matches". Real: the v1 grades of
sequences 3 and 5 (and 2), compared with the cuts the v1 reviewers complained about.

Round 3 (second independent test): self-test 32/32 (92 s); t_casts_v2 20/20; the tester's t3 / t4 / t5 and the new
`test-shotmatch/round4/t6.py` (pure saturation x1.3 and x0.77 on C0060 / C0070 / C0095 and an exposure offset on
C0070): every refine returns the true neutral exactly, saturation within 1.5 %, no zone balance, and a residual
against the truth of at most 0.13 a*b* (median) in every L* band. First-order moves for pure exposure / saturation
offsets carry no non-advisory zone-balance move any more. Sequence 3 and 5 rankings are unchanged.

## Limitations

- The first-order mid-tone neutral cannot tell a cast along the neutral set's own chroma direction from a saturation
  change (on one coloured set they look the same): a pure saturation x1.3 on C0095 still suggests a small neutral
  move (R/G +0.033) at first order; refine applies it, then undoes it after the saturation move. Compensating the
  neutral for the pending saturation was tried and broke cast recovery on C0070, so it is not done.

- The near-neutral estimate is a heuristic on content. Within one clip it is now invariant to the grade's balance
  controls (see above). Between different clips it still depends on what each frame contains: it can land on dull
  coloured surfaces, and it reads intended light colour (warm practicals, blue night) as a cast. Read the
  `UNRELIABLE` warnings, use the mask picture, and keep the scene's intent above the numbers. (C0078 against C0086
  no longer refines to a large warm neutral: the unreliable mid-tone balance stays advisory for the whole run.)
- The saturation basis has a gap. A class only counts when it is well above its chroma gate, so very pastel grass
  (shot 5 of sequence 3, foliage C 0.045) drops out, and the move falls back to the whole-frame ratio (x2.5, clamped).
  Moderately pastel grass stays in and gives a small factor (shot 6 vs the hero: x1.25 by foliage, x2.43 by the whole
  frame). The truth for these v1 shots probably lies in between (the reviewer said about x1.6). On real frame C0077 a
  saturation x1.3 offset is recovered as x0.81 by foliage (exact would be 0.769), because foliage chroma does not
  scale linearly through gamut compression and the tone scale.
- Exposure is first-order exact on a grey median (+0.50 for a -0.5 offset on a pure grey ramp) but the median pixel of
  real content is not grey, and the v2 auto highlight remap moves with exposure: first-order moves came out at
  80-95 % of the offset; refine converges in 2-3 steps.
- Refine matches the measured statistics, not the parameters: with black, contrast and exposure all free, the same
  statistics can be reached by different combinations (combined test: exposure ended 0.09 off while every attribute
  matched).
- Matching to a hero with a defect copies the defect (for example lifted blacks): the hero rule penalises p1 > 6 %,
  but a scene where every shot is lifted still has a lifted hero.
- Grading runs through the exact engine in numpy, and the balance-free selection adds one more rendering per frame
  when the grade has balance settings. Round-2 timings on the shared machine: sequence 2 33 s, sequence 3 26-54 s,
  sequence 5 with pictures about 2 min, compare --refine 4 11-14 s, self-test 70-108 s.
- colorsci.py was being rewritten (v1 -> v2) while this was written; shotmatch uses only grade_transform,
  grade_stages, prepare_grade, camera_to_working, load_grades, linear_to_slog3, rec709_code_to_lab, DEFAULT_GRADE and
  GradeError.
- Statistics are whole-frame: a change of framing (more sky, a lamp in frame) moves the key, the white level and the
  contrast without any grading difference. The moves are first-order and assume the same content; between different
  shots they are suggestions to check on the picture, not answers.
- Skin needs face boxes; the Vision boxes exist only for cached frames, so shots without a detected face have no skin
  class. Back-lit or profile faces are often not detected.
- Scene grouping uses metadata only; it put all of shoot 3 and all of shoot 5 in one scene each (which matches the
  reviewers' expectation), but a location change within a shoot needs the override file.
- Thresholds are literature-anchored engineering values, not calibrated with observers on this footage.
