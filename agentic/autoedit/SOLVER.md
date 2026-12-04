# Automatic technical grade: solver v2.2 (`grade.py`)

The grade every clip gets at ingest, before a colourist (human or agent) touches it. It decides only what is a
matter of technical correctness: log decoding, black level (flare), exposure consistency, white balance
(conservatively), highlight placement, consistency of skin and memory colours. The look stays with the artist.
Output: one colorsci version-2 grade per clip (and per segment where needed), an evidence record per parameter and
flags for a human.

```
PY=~/kdenlive-wt/_venv/bin/python; S=<scratchpad>
$PY grade.py measure $S/cache OUT --faces $S/proto/content-vision-native/raw/709_new.jsonl --squeeze $S/demo/squeeze.json
$PY grade.py solve   $S/cache OUT --edl $S/demo/edit_s1/edl.json ... --edl $S/demo/edit_s5/edl.json
$PY grade.py bake    $S/cache OUT --size 65          # 33 for previews
$PY grade.py sheets  $S/cache OUT --v1 $S/demo/grade/grades.json --squeeze $S/demo/squeeze.json
$PY grade.py all ... (all options)
```

`measure` writes `OUT/stats.json` and `OUT/samples/<clip>.npz` (3000 pixels per cached frame, of the region the
viewer sees: anamorphic clips are cropped to render.py's 2.39:1 canvas; face-box pixels from Apple Vision boxes).
`solve` reads only these, so it runs in seconds, and evaluates every candidate value through the real engine
(`colorsci.grade_stages`): what is measured is what the LUT does. With `--edl` it writes copies of the EDLs with
segment grade ids to `OUT/edl/<name>/edl.json` (the originals are not touched). The absolute EDL paths are stored in
`grades.json` under `edls`; a later `solve` without `--edl` reuses them (with a note on stderr), and if the previous
`grades.json` holds segment grades whose EDLs are unknown or gone it prints a WARNING naming the grades that will be
dropped. `solve` checks `CACHE/clips.json` like the other commands (exit 2 with a one-line message).
The solve log prints the scene white and display-black target per lighting group twice, labelled `[first pass]` and
`[FINAL, after the skin step]`; only the FINAL lines describe the written grades.

Stable API (used by `ingest/colour.py`): `measure_clip(rec, faces, samples_dir=None, squeeze=None)` returns the
JSON stats (the samples go to `samples_dir`, by default a `grade_samples` folder beside the clip's `frames_log`
folder, recorded as `samples_path`); `solve(stats, sessions, edls=None, out=None)` returns `(grades, report)`, and
`solve.last` holds `evidence`, `flags`, `flag_topics` and `timing_s`. CLI input errors are one-line messages naming the next step
(exit code 2). `TARGET_VERSION = 2`.

## grades.json

```
{ "version": 2, "solver": "grade.py solver v2.2",
  "grades":   { "C0081": {version, gamma, gamut, black, clip_code, exposure, neutral, saturation, scene_white[, secondaries]},
                "C0081@5": {...segment grade...} },
  "evidence": { "C0081": { "<parameter>": {"value", "rule", "confidence" 0..1, "measured": {...}}, ...,
                           "shoot", "lighting_group", "camera": {iso, shutter, f_number, ev100, awb, lens_data} },
                "C0081@5": {"base": "C0081", "segment": {"edl", "index"}, "rule": [...]} },
  "flags":    { "C0081": ["heavy flare/veil removed ...", ...] },
  "flag_topics": { "C0081": ["flare", ...] },        # the sheets print these in each tile header
  "sessions": [[clip ids of a shoot], ...], "report": [human-readable solve log], "timing_s": {...} }
```

Evidence parameters: `black`, `key` (the targets chosen from the scene's absolute luminance), `exposure`, `neutral`,
`scene_white`, `saturation`, `skin`. `rule` is the sentence of the rule that produced the value with its numbers;
`measured` holds every measurement it used. Confidence is a heuristic (0.2 = held to defaults, 0.85 = physics).
Flags (one per topic; a later step overwrites an earlier statement): `nd` (EV not usable: variable ND or changing
light likely), `flare` (veil > 0.06 removed: check shadows), `blacks` (display blacks > 1.5 % above the group after
the solve), `warm` (strong warm cast kept on purpose), `mixed` (two bright near-neutral clusters), `wb` (balance
weakly supported, held to the shoot), `noise` (lifted > 1 stop at ISO >= 6400), `skin_clip` (> 5 % of face pixels
at sensor clip), `white` (clipped highlights cannot reach 92 % Y' with this balance), `skin` (face boxes not skin-coloured: ignored by the skin step).

## The rules and why

Constants are at the top of grade.py, each with its justification. The order follows the colourist's order of
operations (the two textbooks' notes: black and white first, then balance, then match, then isolated corrections,
skin after the primary balance).

1. **Black / flare** (`solve_black`, `solve_blacks`). Lens flare and haze are an additive veil in linear light. Its
   level is read from the joint darkest pixels (darkest 1 % by max(R,G,B), their median min channel), not from
   per-channel percentiles (v1: tinted shadows). A real scene reaches 2^-5.5 x its median luminance in its darkest
   1 % (S-Log3 holds ~14 stops, diffuse scenes 5-7); 85 % of the excess is removed as an equal subtraction on the
   three camera channels (`black: [b, b, b]`), which removes a neutral veil without tinting and restores contrast
   **and** saturation. The engine's `flare` toe keeps channel ratios, so it cannot restore saturation; it is not used.
   Then, per lighting group, the display blacks are equalised: target = median display p1 within 2-4 % Y' (the v1
   reviewers' range); a clip above target + 1.2 % gets more veil removed; a clip below is never lifted. Two hard
   limits, both enforced in every search (v2.0 enforced only the second; the tester found the veil removal above the
   first on 8 clips): (a) physical: never more than 0.85 x the darkest 0.5 % min-channel level (median over the
   frames), so no real pixel goes below black in linear light; for a segment grade this level is measured on the
   segment's own frames (a flared segment has a higher floor of its own); (b) display: the darkest 0.5 % keep
   >= 0.8 % Y' (`uncrush`). Evidence records `physical_limit` and the share of pixels with a channel below the veil.
   Clips still above the group after both limits are flagged `blacks` (their content has no deep shadows, or the
   veil exceeds what can be removed safely). Searches run on the darkest 4 % of the samples (the low percentiles live there).
2. **Exposure** (`solve_own`, `solve_exposure`).
   - Own preference per clip: two anchors, mid-tones (35th percentile at -0.8 stop) and diffuse whites (95th
     percentile of unclipped pixels at +2.6 stop, ~78 % Y'), weight 0.5 each; diffuse whites never above +3.8 unless
     the 35th percentile would go below -1.45 (back-light and sources may clip). The white anchor is new: v1 used
     mid-tones only and left white dogs and cabinets grey.
   - Absolute luminance, night stays night: EV100 = log2(N^2/t) - log2(ISO/100); the reflected-light meter equation
     (K = 12.5) gives the luminance of the bright surfaces (95th percentile) in cd/m2. Below 30 cd/m2 the scene is
     dim (an evening room's walls 1-10, a lit pavement at night 0.3-5, daylight 300+). Per stop of dimness (max 6) the
     mid-tone target drops 0.25 stop, the white target 0.06, and the whites weigh 0.08 more (in a dim scene the 35th
     percentile is mostly darkness). Dim scenes look darker and flatter (Bartleson-Breneman; mesopic vision), so
     they are rendered darker, but their white objects stay white. Chosen per clip: `evidence.key`.
   - Lighting groups: same shoot; bright-surface luminance within 3.5 stops of the previous clip; and a new group
     after a pause > 20 min only if the scene is daylight (>= 30 cd/m2: the sun moves) or the bright-surface luminance
     also changed by > 1 stop. A lamp-lit room with unchanged settings and luminance is the same light after any pause
     (v2.0 split C0090 from C0089).
   - Physics inside a group: one mapping, `exposure = anchor + (EV100_clip - EV100_ref)` (exact for clips in the same
     light), anchor = median of (own - EV difference). EV is trusted unless the test fails: with an EV range >= 1 stop
     the own exposures must follow the EV differences with a regression slope >= 0.35 (physics: 1; a variable ND
     cancels them: S1 measured 0.16 with aperture changes of 2 stops at 1/4000 s, so an ND is likely), and the
     residual spread (MAD) must be < 1.2 stop. v2.2: the trust is graded, not a switch. Up to MAD 0.6 stop (the
     spread content alone causes within one room) physics has weight 1; between 0.6 and 1.2 the physics placement is
     blended with the set-up statistics placement with weight (1.2 - MAD) / 0.6; at 1.2 or above it is rejected. A
     slightly different frame sample therefore moves exposures slightly instead of flipping a shoot between physics
     and statistics (v2.1 used a hard 1.0 limit, and S5 passed it by 0.03). The weight is in the exposure evidence
     (`physics_weight`, confidence 0.6 + 0.25 x weight) and the log; weight < 1 adds the flag `physics`.
   - Clips without aperture data (the anamorphic lens) form a second EV population in the group with relative
     EV = log2(1/t) - log2(ISO/100), assuming the manual aperture was not touched within the group; it has its own
     anchor (its offset to the lens population is unknown) and the same trust test. Exception, `exhausted exposure`:
     when every clip of that population is at ISO >= 3200 and at or below a 180-degree shutter, the operator had no
     light left, so a lens without electronic aperture was wide open (it cannot be opened further and nobody stops down
     at ISO 3200+); then the slope test is waived (a low slope means the operator rode ISO with the scene's brightness,
     which is exactly what the mapping must keep) and only the MAD test applies. On the demo this makes S5 (ISO
     3200-25600 at 1/25 s, slope 0.26, MAD 0.97) use exact ISO differences instead of v2.0's per-set-up statistics.
   - Partial adaptation: the departure d = own - mapping is partly applied; what stays visible is
     1.1 x tanh(0.55 d / 1.1) stops (about half of a small departure, never more than 1.1 stops: an alley stays darker
     than the street, but not 2 stops; a white dog close-up is not pushed as dark as pure physics would).
   - Statistics fallback (no EV, or EV rejected): per camera set-up, each clip moves 35 % of the way to the set-up
     median of own exposures, at most 0.4 stop (equal settings only weakly imply equal light). A set-up is
     (ISO, shutter, f-number), but after an ND rejection (ISO, shutter): once an ND decouples brightness from the
     aperture the f-number no longer defines a set-up (v2.0 split S1 into one-clip set-ups). A set-up with one clip is
     effectively per-clip, and its evidence says so.
   - No brightening clamp on the consensus (v1's +0.5 pinned it). Final limits: -4 .. +2.2 stops, the lift limit
     falling with ISO (2.2 at 800 to 0.8 at 25600, noise).
3. **Highlights** (`solve_white`). The sensor clip level is measured per clip (a plateau at the top of the max-channel
   histogram, 0.878-0.894 here; the engine default is 0.875) and written as `clip_code`; scene white = median over the
   lighting group of that clip level pushed through layers A-B (`colorsci.shared_scene_white`), so clips cut together
   share one highlight curve and clipped skies, sun and lamps reach the engine's white level (bounded by its slope and
   skin limits). Exception: if a neutral at the clip's own clip level then renders below 92 % Y' (a clip exposed well
   below the group: grey ceiling), that clip's white is lowered just enough (largest value on a log grid that reaches
   92 %; the response is not monotonic after a strong balance, because a clipped camera neutral is no longer neutral).
   If no value reaches 92 %, the brightest one is used and the clip is flagged `white` (C0076: 88 %). The engine's near-clip desaturation (`clip_desat` 1) is kept on.
4. **White balance** (`neutral_estimate`, `solve_wb`).
   - Estimate per clip: mean-shift (kernel 0.25 -> 0.10 log2) on the log2 R/G, B/G of bright (-1 .. +3.2 stops),
     unclipped pixels after black removal and exposure, weighted by brightness (bright near-neutral surfaces dominate
     instead of a grey-world mean); green-dominant (foliage) and strongly coloured pixels are excluded. Run after
     flare removal, so flare-dominated frames do not drive it.
   - Shoot neutral: support-weighted median of the clip estimates; a recurring large, bright, low-chroma reference
     (white fur, walls, a railing) dominates it without being identified. Clips are balanced separately per camera WB
     setting (mode, preset code).
   - Hold: each clip keeps 0.1 (fixed preset: same preset in the same light records identical colour) or 0.6 (auto
     WB) x confidence of its deviation from the shoot neutral.
   - Removal, decomposed along the locus (CCT, in mired from D65) and across it (tint = Duv in CIE 1960 uv relative to
     the natural illuminant at that CCT: the Planckian locus below 4000 K, the D-series daylight locus, +0.0032 above
     it, from 5000 K, smoothly blended between). The Planckian locus is the Kim et al. (2002) cubic spline; CCT and Duv
     agree with colour-science's Ohno 2013 to < 1e-4 Duv (`<scratchpad>/colorist/solver_t3_locus.py`). Along the
     locus 85 % x D is removed, where D is the CIECAM02 degree of adaptation for the adapting luminance (20 % of the
     bright-surface luminance): 1.0 in daylight, 0.82 at night (incomplete adaptation); a cast warmer than 47 mired
     from D65 (~5000 K, practical light) has only 35 % of its excess removed (warm practicals stay warm); 85 % of the
     tint is removed (no natural illuminant lies off the locus). The removed white is rebuilt on the locus, so warm
     light stays on the locus: an on-locus 3000 K cast is left at about 3700 K with Duv -0.0008. v2.0 used straight
     axes tangent at D65, so a 2700 K source counted as +16 steps of "tint", and removing it pushed warm scenes green
     and cooler; on the demo the warm interiors (S2, S4, C0091) are now about 0.09 log2 R/G warmer than in v2.0.
     Evidence: `cast_cct_k`, `cast_mired_from_d65`, `cast_tint_duv`, `removed_mired`, `removed_tint_duv`. With a fixed preset only 60 % of these apply (the operator chose the
     white point; the residual is more likely sky, shade or content).
   - Mixed lighting is detected (a second bright near-neutral cluster > 0.25 log2 away with > 35 % of the first's
     pixels) and flagged; the solver does not try to fix it.
5. **Saturation** (`solve_saturation`). After flare removal, display OkLCh chroma of foliage (hue 105-160), sky
   (215-270, L > 0.5) and skin (face samples) is compared with the shoot median per class (classes present in >= 3
   clips); the area-weighted log ratio is corrected by 60 % within x0.85 .. x1.30. No memory colour: saturation 1.
6. **Skin** (`solve_skin`). Face-box centres (cheeks/forehead region of Apple Vision boxes, conf >= 0.4) through the
   engine: vectorscope hue (deg CCW from +Cb) and scene stops per clip. Scene reference = circular median of reliable
   clips (>= 2 frames, hue sd < 8 deg), pulled to within 12 deg of the 123-deg skin line. A clip > 4 deg off: a
   global neutral nudge (Jacobian of skin hue w.r.t. the neutral, through the engine; 60 % of the error, at most
   0.04 log2) when the surround agrees (the nudge points the same way as the clip's own neutral estimate, cosine >
   0.3) or is tiny; otherwise a gentle skin secondary on `QUALIFIERS['skin']` (hue shift by secant, at most 6 deg,
   strength 0.8). Skin exposure > 0.5 stop off the scene: 60 % of the departure, at most 0.5 stop. Thresholds are
   SKIN.md's. Pixel colours only; nothing about any person is inferred.
7. **Segment grades** (`solve_segments`, with `--edl`). For each EDL segment, the clip's frames inside
   [in_s - 0.5, out_s + 0.5] are re-measured: a segment whose own exposure differs by > 0.3 stop from the clip's gets
   the same partial adaptation as between clips (the framing changed: more lamp or wall); one whose display p1 is
   > 1.2 % above the clip's gets more veil removed (physical limit from the segment's own frames, same crush guard).
   Grade id `<clip>@<n>`, n = 1-based position in the EDL; if another EDL already holds a different grade under that
   id, the id becomes `<clip>@<edl name>.<n>` (no silent overwrite). The EDL copy carries `"grade"`. Segment flags
   are the clip's flag sentences (like clip flags), and `flag_topics` lists the topic keys for both.

## Results on the demo (48 clips, 5 sequences), v2.1

Output: `<scratchpad>/demo/grade_v2/` (`stats.json`, `samples/`, `grades.json` with 48 clip + 14 segment grades,
`luts/` 62 x 65³, `edl/edit_s1..5/edl.json`, `sheets/shoot1..5_v1_v2.jpg` (v1 | v2 per clip, final geometry, flag
topics in the tile header), `reports/v2e/` = shotmatch `sequence` + skin `report` on the current grades (`v2d` = the run before the skin
plausibility gate),
`reports/v2b/` = the same on v2.0, `reports/v1/` = shotmatch on the v1 grades, `reports/grades_before_round2.json` =
the v2.0 grades). `solve.log` is the solve report.

Timings on the shared machine (load average 40-104 during this round): measure 48 clips 5.1 s (4 processes); solve
6-10 s wall (7.7 s CPU) for 62 grades including segment grades; bake 62 LUTs at 65³ 8.7-12.4 s (4 processes);
sheets 4.4 s. Scene-white evaluations are memoised (the engine's highlight solve dominated the solve). The shot-match
and skin reports for all five sequences take about 3 min; they are verification, not part of ingest.

Display levels per sequence from the shot-match reports (Y' %, range over the cut's shots):

| seq | v1 p1 | v2.0 p1 | v2.1 p1 | v2.0 p50 | v2.1 p50 | v2.0 p99 | v2.1 p99 |
|---|---|---|---|---|---|---|---|
| 1 overlook | 5.1-15.4 | 1.2-7.9 | 1.9-9.6 | 17-43 | 19-45 | 65-96 | 66-97 |
| 2 evening | 1.0-8.2 | 1.8-4.2 | 1.8-5.7 | 23-50 | 23-50 | 70-93 | 69-93 |
| 3 picnic | 3.7-9.4 | 3.1-5.4 | 3.1-8.8 | 36-46 | 37-46 | 88-98 | 88-98 |
| 4 baby | 4.1-11.7 | 1.2-3.7 | 1.2-5.1 | 25-43 | 25-44 | 72-90 | 72-89 |
| 5 night | 1.6-10.2 | 0.7-6.9 | 0.7-13.2 | 17-48 | 17-55 | 71-96 | 71-97 |

- Blacks: the upper p1 values rose relative to v2.0 because the veil removal now respects the physical limit (v2.0
  went past it on 8 clips, pushing up to 2 % of the pixels below black into the 0-0.8 % toe). The outliers are flagged
  `blacks` and are content or real veil: C0058/C0059 (hazy lake through the anamorphic lens), C0097 (a uniformly lit
  concrete plaza at night, p1 13 %), C0094 (night sky glow), the back-lit S3 block. Jarring black verdicts in the
  shot-match report: v1 4/0/0/2/4, v2.0 1/0/0/0/1, v2.1 3/0/2/0/3. This is a deliberate trade: v2.0's match was
  partly bought by crushing.
- Highlights: neutral pixels at each clip's own sensor clip level render at 92-98.6 % Y' on 47 of 48 clips (tester's
  `t1_levels.py`); C0076 reaches 88 % and is flagged `white`.
- Exposure: S1 (ND likely, EV rejected) is now one (ISO, shutter) set-up instead of mostly one-clip set-ups; the
  sheet is consistent. S5 uses exact ISO differences (exhausted exposure): the ISO 12800-25600 dog shots (darker
  places) sit up to ~0.6 stop lower than in v2.0, the ISO 3200 plaza/skyline shots (lit places) higher; the night
  still reads as night on the sheet, and shot-match 'key' verdicts in S5 fell from 10 to 6. C0090 is back in one
  lighting group with C0089 (S4).
- White balance: warm interiors are a little warmer than v2.0 (see rule 4) and look natural on the S4 sheet; no
  green or magenta shift.
- Shot-match median scores (same-scene cuts) v1 / v2.0 / v2.1: S1 2.56 / 2.52 / 2.57, S2 2.28 / 2.46 / 2.56,
  S3 1.22 / 1.68 / 1.52, S4 2.24 / 2.62 / 2.78, S5 3.27 / 2.65 / 3.02. The remaining 'key' and 'contrast' verdicts are
  mostly whole-frame differences between wides and close-ups; S4's three 'balance_mids' verdicts compare different
  near-neutral content (two marked UNRELIABLE by the tool) while the four S4 clip neutrals are within 0.02 log2 of
  each other. Read the numbers as "not clearly better or worse than v2.0"; the pictures are the judge.
- Skin (skin.py report): S3 scene hue 122.8 deg, spread 14.0 deg, MAD 6.9 (per-shot hues unchanged from v2.0 to
  within 0.5 deg; C0084 at 130 deg on a small face and the low-confidence C0079 drive the spread); S2 121.2 deg,
  spread 3.0 (2 shots); S4 117.7 deg, spread 2.6. S1 and S5 have no faces.
- Skin secondaries: none written on the demo. An intermediate v2.1 run wrote one on C0075 from a face box reading
  39 deg at -2.7 stops (skin.py finds no face there); a plausibility gate now ignores face boxes more than 35 deg from
  the skin line and flags the clip `skin`. The secondary path is covered by
  `<scratchpad>/colorist/solver_test_skin_secondary_v21.py O 0.4 0.16` (C0089 pushed to 125 deg: with a disagreeing
  surround a -6 deg OkLCh secondary moves it only to 124.4 deg on the vectorscope, a weak correction; with an
  agreeing surround the global nudge reaches 120.5 deg against the 115.5-deg scene reference). The original
  0.25 push no longer leaves the 4-degree tolerance because the warmer v2.1 balance moved the S4 reference.
- LUTs: 65³ tetrahedral vs the engine on the clips' samples: p99 dE76 0.22-0.35, max 0.4-1.0 (v2.0 check; the
  bake path is unchanged).

Tests for this round: `<scratchpad>/colorist/solver_t3_locus.py` (CCT/Duv against colour-science; an on-locus
3000 K cast stays on the locus after the WB rule), `<scratchpad>/colorist/solver_t4_nolens.py` (no-lens ISO
physics, exhausted exposure, ND fallback set-ups), the tester's `test-solver/t1_levels.py` (now: no clip's veil
removal exceeds 0.85 x min_p05; result in `t1_levels_round2.txt`) and `t2_exposure.py` (its case 3 has own exposure
rising with ISO, which is physically inverted: a higher ISO records brighter, so the clip wants less exposure; the
test correctly rejects it).

## Limits

- Everything is judged from the 1-fps cache at 480x270: short segments (< 1 s) may have no frame of their own, and
  4K-only defects (noise, banding) are not seen. The skin measure is a box-centre sample, cruder than skin.py's masks;
  skin.py's report is the verifier and can disagree by a few degrees.
- The night/dim rule depends on the absolute luminance estimate. For the anamorphic lens (no aperture data) f/2.9
  (its widest) is assumed; if it was stopped down, the scene was brighter than assumed and is rendered too dark.
  ISO calibration of S-Log3 shifts all absolute values by a constant (+-1 stop), which moves the dim threshold.
- v2.2 graded physics trust, results: S5 (MAD 0.97) now has physics weight 0.38, S2 (MAD 0.65) 0.92, the others 1
  or rejected. S5 exposures moved by up to 0.4 stop towards the set-up statistics (C0095 -0.03 -> -0.43, C0103
  -0.45 -> -0.07). Shot-match S5 (v2.1 -> v2.2): median score 3.02 -> 2.52, max 7.31 -> 6.34, but 'key' verdicts
  6 -> 9 and jarring cuts 11 -> 12. S2 changed by <= 0.04 stop, S1/S3/S4 not at all. The sheet still reads as night.
  The 0.6 / 1.2 limits are engineering values anchored on the measured content spread, not fitted to observers.
- Display blacks: the goal of p1 within about 1.5 % per scene is NOT met everywhere: S1 1.2-10.8 % (C0058/C0059,
  hazy anamorphic), S5 up to 11-13 % (C0097/C0098, lit plaza and foliage). These clips are flagged `blacks`; the
  difference is real veil or content that the physical limit forbids removing (see Results above).
- EV trust test: with fewer than ~4 clips or an EV range under 1 stop it has no power; then EV is used whenever the
  residual spread is below 1.2 stop (weighted above 0.6) (a variable ND that never changed settings would go unnoticed). The exhausted-
  exposure waiver assumes nobody stopped the manual lens down at ISO 3200+; an ND on the anamorphic lens at night
  would break it (unlikely, undetectable from metadata).
- The ND fallback keeps the per-set-up statistics pull (35 %, at most 0.4 stop): in S1 every clip shares ISO 800 at
  1/4000 s, so they now share one median, but the pull is still partial: S1 exposures span -0.85 .. -2.23 stops.
- The physical black limit uses the min-channel 0.5th percentile, which noise lowers at high ISO: there it is
  conservative (less veil removed than the true veil), which shows as flagged `blacks` rather than as crushing.
- The tint reference (natural illuminant Duv) is a smooth blend between Planckian below 4000 K and the D-series
  above 5000 K; fluorescent and LED practicals with real green/magenta Duv get 85 % of it removed, like a cast.
- White balance: the per-preset kelvin offsets of the camera are not known, so clips with different presets in the
  same light are balanced independently instead of using the exact difference. With auto WB and few neutral surfaces
  (night, C0102) the clip is held to the shoot neutral, which can over-correct a clip whose AWB was already right
  (bluish white fur at night).
- Skin secondaries use the colour-only skin qualifier, which also selects warm walls and wood in warm interiors
  (GRADE_ENGINE.md); in this footage the global route was always taken, so no secondary was written.
- Mixed-lighting detection flagged nothing on the demo (nearest: C0102 0.23, C0083 0.21 log2); its thresholds are
  untested against a confirmed case. Sun plus blue skylight in daylight would read as a second cluster if relaxed.
- The skin step's box-centre measure disagrees with skin.py by up to ~10 deg on small faces (C0084) and up to
  ~0.5 stop on back-lit faces, so skin.py's report can still list exposure / hue suggestions after the solve.
- The saturation step weighs skin chroma against foliage chroma; on back-lit S3 shots they disagree (foliage asks
  x2, skin asks less), so the back-lit block remains less saturated than the sunlit wides.
- Not done: noise-aware toe, debanding (render.py's job), hue-specific memory-colour corrections, reading per-frame
  rtmd metadata for settings changed during a clip (the start settings are used).
- Saturation matching trusts that a memory-colour class is the same kind of surface across clips; back-lit pastel
  grass vs sunlit grass reads as a saturation difference.
- Display blacks: clips whose content has no deep shadows (a lit plaza at night, a hazy lake) stay above the group
  and are flagged; the physical limit and the crush guard win over the black target.
