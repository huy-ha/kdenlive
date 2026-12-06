<!--
SPDX-FileCopyrightText: 2026 huy-ha
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->
# Rendering and QC

`render.py` turns an edit decision list (EDL) and a grades file into a finished file, built from the camera originals.
`qc.py` measures any rendered file against the technical criteria below. The renderer runs QC on every file it writes.

All commands use `~/kdenlive-wt/_venv/bin/python`. Experiment scripts and raw results are in
`scratchpad/colorist/render-qc/` (`tools/lv.py` levels, `tools/bd.py` banding, `tools/dn.py` noise, `apple/` Apple decode).

## Pipeline (per segment, then concatenated)

```
camera original (8-bit 4:2:0 S-Log3, full range)
 -> [denoise: format=yuv444p16le,hqdn3d (ISO >= 3200), 16-bit]
 -> crop / anamorphic de-squeeze to the canvas aspect
 -> scale to the canvas (lanczos, accurate_rnd), full range in, BT.709 matrix -> gbrp16le
 -> [deband, 16-bit, only where denoised by default]
 -> lut3d tetrahedral: ONE 65^3 LUT = colorsci grade (+ the look's colour part, layer E) + display gamma of the variant
                       + render headroom (soft ceiling, see Levels)
 -> [look spatial snippet from looks.filtergraph(look, W, H): glow / grain, on gbrp16le display code values]
 -> [with a snippet and --headroom on: lutrgb per-channel tanh knee 94 % -> 98.5 % (the look's glow knows nothing of
     the render headroom; see "Round 2")]
 -> BT.709 matrix, video range, yuv420p10le  -> [--grain]
 -> setsar=1, fps=24000/1001, trim to exactly N = round((out_s - in_s) x 24000/1001) frames
concat -> setparams 1-1-1 tv -> HEVC Main10 (VideoToolbox, hvc1) or ProRes 422 HQ
audio: per-clip gain from the measured loudness, apad + atrim to the exact video length, 30 ms fades, limiter -1 dBFS
then: programme loudness pass (--loudness, default -16 LUFS): one master gain, at most +12 dB, alimiter -2 dBFS,
      video stream copied (tags kept, hvc1 re-asserted), audio re-encoded AAC 256k
```

Canvas: 3840x2160, or 3840x1608 (2.39:1) when any anamorphic clip is in the cut (decided over the WHOLE cut, also when
only some segments are rendered, so a partial render matches the full one).

### Frame accuracy (fixed in v2)

v1 cut each segment with `-t duration` and let `fps` round, so every segment gained or lost up to one frame and the
`start_s` values in render.json drifted (a reviewer saw the previous shot at `start_s + 1.5 frames`). v2 counts frames:
each segment is exactly N frames, audio is padded / trimmed to N / fps, render.json carries `start_frame` and `frames`
per segment and `frames` for the file, and QC checks the decoded frame count against it.
Measured: 2-segment test renders give 240 and 204 frames exactly as planned; audio-video difference 0.041-0.042 s
(AAC priming / last packet, below the 0.1 s limit).

## Options

| option | default | what |
|---|---|---|
| `--grades FILE` | required | grades file, version 1 or 2 (`colorsci.load_grades`, validated) |
| segment `"grade": "C0087@2"` | clip id | a segment-specific grade id |
| `--look NAME|FILE`, `--look-strength S` | none / look's own | look for the whole cut; segment keys `look` (name, file or `"none"`) and `look_strength` override |
| `--variant master|apple` | master | `apple` = encode gamma 1.961 for QuickTime / Safari, see below. Output `cut_apple.mp4` |
| `--display-gamma G` | - | any other encode gamma (`cut_g<G>.mp4`), e.g. 2.2 |
| `--half` | off | half resolution (1920x804 / 1920x1080), suffix `_half` |
| `--stills` | off | no video: first and last frame of every selected segment as 16-bit PNG (exact final picture, de-squeezed) in `OUT/stills/` with `stills.json`. On denoised segments the `out` still is decoded from up to 1 s earlier so that hqdn3d's temporal state matches the video; the `in` still is cold, as the video's first frame of a segment is |
| `--only 2,5,7-9` | all | render only these segments (1-based), suffix `_seg...` |
| `--codec hevc|prores` | hevc | `prores` = ProRes 422 HQ (VideoToolbox) `.mov` master, about 530 Mb/s at 4K |
| `--quality Q` | 70 | VideoToolbox HEVC constant quality |
| `--denoise auto|off` | auto | ISO table below |
| `--deband auto|on|off` | auto | auto = on for denoised segments only |
| `--grain N` | 0 | temporal luma noise after the grade (ffmpeg `noise c0s=N`); not needed, see Banding |
| `--headroom on|off` | on | soft ceiling: max(R,G,B) above 94 % compressed towards 98.5 % (code 1.0 lands at 97.9 %, Y' about 922) |
| `--loudness LUFS|off` | -16 | programme loudness target: one master gain (max +12 dB, limiter -2 dBFS); QC checks against the same target |
| `--lut-size` | 65 | |
| `--no-qc` | QC on | skip the verification of the written file |

Output: `OUT/cut.mp4` + `render.json` + `sheet.jpg` (variants: `<stem>.mp4`, `<stem>.render.json`, `<stem>_sheet.jpg`),
LUTs in `OUT/luts/<grade id>[__<look>-<strength>][__g<gamma>]__<8-hex hash of the full grade>.cube` (the hash
keeps two different grades from ever sharing a file). Exit status 3 when QC fails.

Timings (machine shared with other heavy jobs, so these are upper bounds): 4K 2-segment tests of 8.5-10 s took 35-120 s
to render (0.08-0.25x realtime; night clips with denoise are the slow ones) plus QC; `--half` 2.5 s took 6-9 s;
`--stills --half` 2 segments 28 s.

## Video levels (task 1)

**Standard applied: EBU R 103 v3.0 (2020).** For 10-bit narrow-range signals R'G'B' and Y' should stay inside the
"preferred" range **20..984** (8-bit 5..246), measured after the recommended low-pass filter (horizontal
1,2,3,4,3,2,1 / 16, vertical 1,2,1 / 4); out-of-range is flagged only when it covers **more than 1 % of the picture**.
Values outside the nominal 64..940 but inside 20..984 are permitted (overshoot of real signals and filters).
Sources: EBU R 103 v3.0 and its changelog (tech.ebu.ch/publications/r103); the PDF itself refused automated download,
so the table values were taken from the v2.0 (2016) text and the v3.0 summary, which agree that v2 and v3 use the same
digital ranges. Additional house limits: no Y' code in the reserved range outside 4..1019; nominal-range excursions are
reported (ppm of samples) but are not a failure.

So the reviewer's "Y 45..962 outside 64..940 = fails legal range" is a fail against the nominal range only; against
R 103 the v1 files pass (see the v1 QC table). It was still worth fixing, and the cause was not what the review assumed.

**Cause, by experiment** (`tools/lv.py`: the exact v1 filter output of C0092 1.0-3.0 s, the worst night shot, written as
raw 10-bit and then encoded many ways):

| encode of the same legal filter output (Y' 64..939) | Mb/s | Y' min..max | ppm < 64 | ppm > 940 | PSNR-Y dB |
|---|---|---|---|---|---|
| VT HEVC q50 | 9 | 0..1023 | 7.7 | 184 | 37.6 |
| VT HEVC q62 (v1) | 73 | 27..979 | 77 | 49 | 41.1 |
| VT HEVC q75 | 197 | 46..951 | 264 | 4.4 | 45.7 |
| VT HEVC q85 | 433 | 54..945 | 291 | 0.7 | 52.3 |
| VT HEVC q95 | 971 | 61..941 | 44 | 0.01 | 64.7 |
| VT HEVC -b:v 60M | 66 | 3..1021 | 214 | 110 | 39.4 |
| x265 crf 22 / 18 / 14 | 25 / 66 / 129 | 1..1021 / 13..1001 / 23..979 | 39 / 185 / 283 | 127 / 64 / 25 | 38.7 / 40.7 / 43.5 |
| ProRes 422 HQ (VT / ffmpeg ks) | 530 / 568 | 53..947 / 52..964 | 876 / 71 | 1.1 / 1.7 | 52.9 / 51.4 |
| v1 chain without the denoiser, VT q62 / q70 | 82 / 170 | 25..981 / 37..956 | 100 / 252 | 48 / 8.3 | 40.8 / 44.1 |

Findings: (1) every lossy encoder does it, x265 and ProRes included, and the amplitude falls with quality: it is
quantisation error / ringing, not a VideoToolbox defect. (2) Above 940 the excursions sit on edges of bright lights
(only 2-6 % of them were on pixels that were >= 936 before encoding): ringing around hard-clipped highlights.
(3) Below 64 they sit on pixels that were exactly at 64 (61-100 % of them): 0.08 % of the picture is hard-clipped black,
and ANY coding error, even PSNR 65 dB at q95, puts half of those pixels below 64. This count grows with quality because
the error gets small but stays symmetric. These pixels are blacker than black by a few codes and are invisible.
(4) The denoiser does not matter (rows with / without hqdn3d are alike).

**Fix chosen:** a soft ceiling in the LUT (`--headroom`, default on): max(R,G,B) above 94 % code is compressed
(tanh, hue kept) towards 98.5 % (Y' <= 927), which gives the codec 13 codes of room for highlight ringing; plus HEVC
quality 70 instead of 62 (PSNR +3 dB). No hard limiter after the encoder (impossible without another lossy pass) and no
lift of black (it would change the grade; the sub-64 black excursions are within R 103 and invisible). The colorsci v2
grade already has its own soft peak (`peak_knee`, display light 0.95, never reaching 1); the headroom adds the
codec margin for v1 grades (hard clip) and v2 grades alike.
Measured on the two worst sequences (2-segment test renders, full QC):

| | v1 settings (q62, no headroom) | v2 default (q70 + headroom) |
|---|---|---|
| S5 segments 1 + 10 (C0092, C0103) | Y' 29..974, 99 ppm < 64, 4.9 ppm > 940, 91 MB | Y' 38..942, 224 ppm < 64, 0 ppm > 940, 201 MB |
| S1 segments 2 + 12 (C0061, C0057 sun) | Y' 31..954, 1.7 ppm | Y' 44..931, 1.5 ppm |
| R 103 (filtered, area) | 0 % out | 0 % out |

Cost: about 2.2x the file size of v1 (night 4K about 160 Mb/s, daylight about 100 Mb/s). For smaller delivery copies
use `--quality 62`: the headroom alone keeps highlights below 964 at q62 (C0092 test: 25..964, 7.9 ppm > 940).

## Banding (task 2)

The grade stretches the 8-bit log signal by about 5-7 10-bit codes per input code. Experiment (`tools/bd.py`): one
4K frame through the chain with variants, measured in a smooth area (share of pixels whose 3x3 neighbourhood is
perfectly flat = staircase plateaus; noise in the area) and on texture (high-pass energy), and viewed as magnified,
contrast-stretched crops (`banding/cmp_C0088.png`; sky crops `banding/C0057_*_sky.png`).

| C0088 wall (ISO 1600), C0057 sky (ISO 800) | flat 3x3 % wall / sky | noise wall | texture kept |
|---|---|---|---|
| A: v1 chain, nothing | 3.0 / 4.6 | 3.5 | 1.00 |
| B: deband before the LUT (16-bit, thr 0.006, range 12) | 0.01 / 0.03 | 2.6 | 0.96 |
| C: grain after the LUT (noise c0s=3) | 0.0 / 0.0 | 6.4 | 1.40 (adds noise) |
| E: hqdn3d 3:3:6:6 (v1 night setting) | 3.1 | 1.7 | 0.60 |
| F: E + deband + grain | 0.0 | 5.6 | 1.17 |

What the pictures show: with no denoising there is no visible banding at ISO 800-1600: the sensor noise (3.5-7.7 codes)
dithers the 8-bit steps, and the "flat" pixels are isolated, not plateaus. The visible contouring appears only after
strong denoising (E: streaks and contours on the wall). v1 also ran hqdn3d on the 8-bit input, re-quantising the log
picture to 8 bit after the noise had been removed, which is the worst order.
**Chosen:** denoise in 16 bit and lighter (below), deband in 16 bit before the LUT on every denoised segment
(`--deband auto`), no added grain by default (`--grain N` exists; c0s=3 doubled the noise, too strong to be a default).
Limitation: banding was judged on single frames and two scenes; dark night skies after denoise deserve a check by eye
on the final renders.

## Noise (task 3)

Experiment (`tools/dn.py`): 9 frames through the chain at half resolution after settle, on S5 clips C0099 (ISO 12800)
and C0103 (ISO 25600). Noise = std of the fine high-pass in flat areas; detail = std of the band-pass in the most
textured 15 % of the picture (temporal differences were unusable: the shots are not perfectly static).

| | C0099 noise / detail | C0103 noise / detail |
|---|---|---|
| none | 1.00 / 1.00 | 1.00 / 1.00 |
| v1 hqdn3d 3:3:6:6 (8-bit) | 0.90 / 0.990 | 0.82 / 0.990 |
| hqdn3d 3:3:6:6 in 16-bit | 0.90 / 0.990 | 0.82 / 0.989 |
| temporal only 0:0:6:6 | 0.88 / 0.987 | 0.78 / 0.987 |
| 1:1:4:4 (16-bit) | 0.96 / 0.997 | 0.93 / 0.997 |
| 0.5:0.5:5:5 | 0.95 / 0.996 | 0.90 / 0.995 |
| atadenoise s=9 | 0.96 / 0.999 | 0.92 / 0.999 |

At delivery scale the differences are small; spatial strength costs detail and temporal strength risks ghosting on
moving foliage and the dog (which this static metric does not see). **Chosen, conservative:** 16-bit hqdn3d with luma
/ chroma spatial 1 and temporal 3 / 4 / 5 for ISO 3200 / 6400 / >= 12800 (v1: spatial 1.5-3, temporal 3-6, 8-bit), so
about 7-10 % noise reduction at 0.3 % detail loss instead of 10-18 % at 1 %. The motion-compensated and non-local
filters in this ffmpeg (nlmeans, bm3d, mcdeint is a deinterlacer) were too slow at 4K on a shared machine to evaluate.
Limitation: ghosting was not measured; look at the dog in motion in S5 on the final render.

## Apple viewing (task 6)

What macOS does, verified on this Mac (macOS 27.2.1) rather than from memory: `apple/avdecode.swift` decodes test files
(grey patches at 0, 10, ... 100 % signal, HEVC 10-bit) with AVFoundation and lets Core Image convert them to linear
light with the system's colour management:

| tag in the file | linear light Apple decodes for 10 / 50 / 90 % signal | matches |
|---|---|---|
| transfer 1 (BT.709), and transfer 2 (unspecified) | 0.0110 / 0.2569 / 0.8125 | pure power 1.961 (0.0109 / 0.2569 / 0.8133) |
| transfer 13 (sRGB) | 0.0101 / 0.2140 / 0.7865 | sRGB curve |
| what a BT.1886 2.4 display shows | 0.0040 / 0.1895 / 0.7766 | |

So Apple's frameworks (AV Foundation, used by QuickTime Player and Safari, and Core Image / ColorSync) still treat
BT.709-tagged video as gamma 1.961 (Apple TN2257: "approximately 1.96 ... the gamma value without the boost required
for classic dim surround viewing environments", then converted to the display's own curve). A 2.4 master is therefore
shown about 2.7x brighter at 10 % signal and visibly flatter. Untagged transfer is treated the same way, so changing
tags does not help; tagging sRGB is honoured but gives a different curve, not 2.4.

**The apple variant** (`--variant apple`) encodes the same grade with gamma 1.961 instead of 2.4 (code' =
code^(2.4/1.961) in display terms) and keeps the standard 1-1-1 tags. Measured on a test render: the apple file differs
from master^(2.4/1.961) by 0.004 code on average; the light a Mac shows from it differs from what a 2.4 display shows
of the master by 0.003 (code units of linear light), against 0.046 when the Mac shows the master.

When to use which:
- **master (default, cut.mp4)**: the reference. Grading decisions, a calibrated BT.1886 monitor, a TV, YouTube /
  Vimeo upload, VLC / mpv / Chrome / Firefox, or any further editing. Never grade from the apple file.
- **apple (cut_apple.mp4)**: only for watching or sending to someone who will watch in QuickTime Player, Safari, Photos
  or iOS / iPadOS / macOS apps that use AV Foundation. On any other player it looks darker and more contrasty than
  intended.
Caveats: verified through the Core Image decode path, not by measuring the screen; Apple's display pipeline with
reference modes (Pro Display XDR / MacBook Pro "HDTV Video (BT.1886)" preset) decodes BT.709 as BT.1886 2.4, where the
master is right and the apple variant is wrong. Re-check this table after every macOS update (`apple/avdecode`).

## QC criteria (`qc.py FILE... [--render-json J]... [--json OUT] [--step N] [--loudness-target -16] [--strict-loudness]`)

| check | fail when |
|---|---|
| tags | range not tv, primaries / transfer / matrix not bt709, frame rate not 24000/1001, non-square pixels, display aspect differing from width:height, wrong codec / size (renderer) |
| size | odd width or height (not supported: the 4:2:0 reader needs even sizes; the renderer always writes even sizes) |
| levels | any frame with more than 1 % of the picture outside 20..984 in Y' or R'G'B' after the R 103 low-pass filter; any Y' outside 4..1019 |
| gamut | reported: share of pixels with R'G'B' outside 0..1 (decoded at chroma resolution) |
| shots (render.json) | reported: clipped (Y' >= 99 %) and crushed (Y' <= 0.5 %) area per shot, mean and max |
| black | a frame whose 99.9th percentile is below 3 % that is not in the first / last 3 frames |
| freeze | duplicated frame (mean abs. difference < 0.02 codes) within 2 frames of a cut; frame count differing from render.json |
| audio | true peak above -1 dBTP; integrated loudness outside target +- 2 LU is a warning (fail with --strict-loudness). Default target -16 LUFS = the renderer's `--loudness` default; the renderer passes its own target and adds a note when the +12 dB cap was hit. No audio stream: warning, A-V column `-` |
| length | audio and video durations differ by more than 0.1 s |

Speed: about 0.2 s per 4K frame on the shared machine (decode + numpy), i.e. 3-4 minutes per minute of 4K video;
`--step N` only skips the level maths, not the decode: every frame is still decoded at full size for the freeze
check, so the saving is about 1.5-2x at best (the tester measured 122 s for the v1 S2 file with `--step 6`).

### v1 files (the five in ~/Movies/kdenlive-agentic-demo)

All frames measured (`render-qc/tests/qc_v1.json`), 13m52s for 5 files on the shared machine:

| file | Y' min..max | ppm outside 64..940 (< 64 / > 940) | R 103 out (max % of a frame, Y' / RGB) | gamut out (mean / max %) | LUFS | dBTP | A-V s | result |
|---|---|---|---|---|---|---|---|---|
| 1-overlook | 22..957 | 1.0 / 0.0 | 0 / 0 | 0.001 / 0.012 | -28.3 | -2.4 | 0.000 | PASS |
| 2-candlelight-evening | 25..944 | 172 / 0.0 | 0 / 0 | 0.022 / 0.41 | -21.6 | -7.4 | 0.034 | PASS |
| 3-picnic-in-the-park | 51..885 | 0.1 / 0.0 | 0 / 0 | 0.008 / 0.10 | -22.9 | -2.3 | 0.038 | PASS |
| 4-evening-with-the-baby | 62..927 | 0 / 0 | 0 / 0 | 0.000 / 0.002 | -23.0 | -2.3 | 0.005 | PASS |
| 5-night-walk-with-the-collie | 17..969 | 79 / 2.3 | 0 / 0 | 0.032 / 0.35 | -24.4 | -3.0 | 0.037 | PASS |

No black frames, no duplicated frames, no frozen frames at cuts. All five are R 103 compliant; the nominal-range
excursions are few-ppm specks (S2 and S5 below 64: black-clipped pixels, see Levels). Loudness: all five are below the
-16 LUFS web target (warning only); S1 at -28.3 LUFS is very quiet (v1 never normalised; v2 renders do, see Round 2). The v1 render.json has no frame counts, so the frame-count check was not possible.
A negative test (`tests/neg/`: full-range-tagged file with Y' 1000 over half the picture, audio 1 s longer) fails
on tags, R 103, reserved codes and length as intended.

## Round 2 (fixes after the independent test)

Reproductions in `scratchpad/colorist/test-render/r2_*` (smoke test `r2_smoke.py`: both `--help`, LUT naming, QC row).

- `render.py --help` crashed (a `%` in a help string that argparse formats again). Fixed; the smoke test runs both `--help`.
- Programme loudness is now normalised (`--loudness`, default -16 LUFS: the common laptop / phone / web playback level;
  QC's default target is the same number). Gain is capped at +12 dB so that ambience-only cuts are not pumped into hiss;
  then QC still warns, with a note that the cap was hit. Measured: S3 segments 1-4 (half res) -26.7 -> -16.5 LUFS,
  true peak -1.7 dBTP, no warning. S1 segments 2+12 -38.9 -> -26.9 (capped), TP -4.4. S5 segment 1 -40.1 -> -28.1
  (capped), TP -17.0. The picture is untouched by the pass (video copy; QC levels identical to the pre-pass render).
- Glow vs headroom: a test look with tone ceiling 1.0 and a strong glow (amount 0.35, threshold 0.6) on S5 segment 1
  (4K): headroom off: Y' max 965, 114 ppm above 940; hard per-channel clamp at 98.5 %: 956, 1.6 ppm; the tanh knee
  now in the chain: 948, 0.0 ppm (all pass R 103). filmic-soft is unaffected (its own ceiling 0.93 is below the knee).
  The knee is per channel, so it can shift hue slightly in glow pixels above 94 %, nowhere else.
- Stills of denoised segments: the `out` still is now decoded with up to 1 s of warm-up. On S5 segment 1 (ISO band
  hqdn3d 1:1:3:3, no look) the warm still is 5 % less noisy than the cold one and 11 % closer to the rendered frame
  (mean abs. difference 0.0117 vs 0.0132; the rest is codec smoothing). The cold decode also landed on a visibly
  different frame (framing shifted); the warm-up path selects the frame by number and matches the video
  (`r2_stills_warmup_cmp.png`: cold / warm / video).
- LUT file names carry a hash of the full grade (strength 0.80 vs 0.801, or two looks with the same name, no longer collide).
- qc.py: `-` instead of a fake A-V difference without audio; odd frame sizes are rejected with a message; DAR checked.
  The tester's 322x182 file is actually EVEN (161x91 chroma = w*h/4 exactly) and was read correctly: qc's Y' 50..914
  equals ffmpeg signalstats' YMIN/YMAX on that file. Its R 103 failure is real content: testsrc2's colour bars put
  45 % of the R'G'B' picture outside 20..984 (the even 320x180 file fails the same way).

## Round 3 (fixes after the second test)

- `--loudness` is validated by argparse (a number in LUFS between -40 and -5, or `off`) before any work starts;
  `--loudness=-16LUFS` now fails in 0.1 s with a clear message (it used to crash after the encode). Negative values
  must be written with `=` (`--loudness=-16`) or as `--loudness -16` (argparse accepts a negative number as a value).
  render.json stores `settings.loudness_target` as a number (-16.0), or the string "off".
- No orphan outputs: the encode goes to `<stem>.partial.mp4`; it is renamed to the final name only after the encode
  AND the loudness pass succeed. An old cut / render.json / sheet with the same stem is removed when a run starts,
  and the partial file is deleted on an ffmpeg failure, an exception, Ctrl-C or SIGTERM (tested: SIGTERM 6 s into
  a 4K render of S2 segments 1-3 left no file and no ffmpeg process). A file that fails QC is kept, WITH its
  render.json recording the failure, and the exit status is 3.
- The glow limiter comment and this document now say what it is: the same tanh knee curve as headroom(), applied
  per channel (lutrgb), so saturated glow pixels above 94 % can shift hue slightly; headroom() itself scales by max(R,G,B).
- qc.py `--step` cost is documented (above and in `--help`); the decode itself was not made cheaper.

## Fast export (`fastexport.py` + `native/`, 2026-12-06)

The export of whole graded clips ("export from the chat") runs through `fastexport.py`; API, design and the interface
for the export feature: `src/agent/README.md` section 16 and the module's docstring. Two engines, one picture:

```
metal:  AVAssetReader (VideoToolbox decode, 4:2:2 10-bit full range, zero copy into Metal textures)
        -> k_main: chroma upsampling + BT.709 to RGB16 exactly as swscale (lanczos3, phase 1/4) -> tetrahedral LUT(s),
           N white-balance nodes mixed per frame (sendcmd's rule) -> glow bright pass
        -> glow blur (ffmpeg gblur's recursive filter, at 1/f resolution) -> grain (vf_noise statistics) -> screen,
           grain-merge, the look's white limiter, the headroom knee -> RGB16 to 4:2:0 10-bit video range (swscale's
           bicubic chroma) written into the encoder's own buffers
        -> AVAssetWriter HEVC Main10 hvc1 (gop 12, no reordering, quality q/100, fast mode unless "best")
        -> ffmpeg remux: camera sound stream-copied, metadata copied, BT.709 tags
ffmpeg: the render.py chain (render.picture_chain + looks.filtergraph) with -c:a copy, when the source is not 10-bit
        4:2:2 full range at canvas size, or the chain has a step the kernels lack (denoise, deband, crop, curves ...),
        or the tool is not built.
```

Pieces of at least 20 s are cut on the 12-frame GOP grid and encoded by two sessions at once, joined by stream copy
(same frames as one session; the hardware encoder itself is not bit-deterministic: two identical runs can differ by codec noise on some frames, so compare pictures, not bytes). The native tool: `native/build.sh OUTDIR` (swiftc, 2 s), run by
`agentic/dev/build.sh bundle` into the app's `Contents/MacOS`; Kernels.metal is compiled at start (0.4 s).

Exactness (`agentic/dev/tooltests/exportspeed.py`, synthetic 1080p 10-bit 4:2:2, Metal output dumped before the encoder
against ffmpeg's uncompressed output of the same graph, grain off; the lab notebook measured the same on the
filmmaker's 4K clips: Y identical on 98.9 % of pixels, max 1 code):

| case | Y mean / p99.9 | Cb, Cr p99.9 |
|---|---|---|
| strong glow (threshold 0.45), full-resolution glow | 0.079 / 1 | 1 / 1 |
| three white-balance nodes mixed | 0.015 / 1 | 1 / 1 |
| wide glow (honey-like: 0.55, radius 28), full resolution | 0.009 / 1 | 1 / 1 |
| same, glow at 1/2 (automatic), away from the border | 0.010 / 1 | 1 / 1 |
| same, glow at 1/2, whole frame | 0.018 / 4 | 1 / 1 |

The glow is the one place where speed and exactness trade. ffmpeg's recursive blur treats the picture border
differently at each resolution (simulated in 1D: a bright area touching the border differs by 0.8 % of the glow's peak
at 1/4, 0.05 % away from the border), so a reduced-resolution glow departs by a few codes within two blur widths of the
border when bright light touches it; elsewhere it is exact. `glow_scale='auto'` (default) keeps the blur at least 12
pixels wide at the reduced size (4K honey glow, sigma 56: 1/4; 4K warm-pastel, 36: 1/2; 1080p: mostly full);
`glow_scale=1` is exact everywhere and costs about half the speed at 4K with a glow look (synthetic 4K 10 s, honey-like
glow, fast encode: 2.6 to 2.8x against 5.7x realtime).

Speed (M3 Max, load 4 to 10, wall time from start to the checked file, including LUT bake, sound remux and checks):

| piece | Metal | ffmpeg chain |
|---|---|---|
| FX3 6 s 4K, warm-pastel (glow + grain), fast encode | 1.6 to 2.3 s (2.6 to 3.7x) | 14.2 to 16.3 s (0.37 to 0.42x) |
| same, glow at full resolution | 2.7 s (2.2x) | |
| same, best encode | 1.9 to 2.0 s (3.0x) | |
| synthetic 10 s 4K, honey-like glow, fast encode | 1.7 s (5.7x) | |
| synthetic 6 s 1080p, glow | 0.7 to 1.0 s (6 to 9x) | 2.9 to 3.3 s (1.8 to 2.1x) |

Short clips are dominated by about 1 s of fixed cost; long ones approach the encoder's ceiling (lab notebook: 4 to 6x
realtime on 30 s pieces, ~150 frames/s of 4K Main10 in fast mode).

Size: grain dominates (noise does not compress). FX3 6 s 4K, video bit rate: no grain 15.5 to 17 Mb/s at q70, 56 at
q82; warm-pastel grain 80 at q70, 227 at q82. The fast encoder mode is 0.5 % smaller at -0.05 dB.

Estimates before an export (`fastexport.estimate`, the speed book): seeded from the notebook and these numbers (with a
wider range), then from this Mac's own exports. On the 6 s clip: first export, lab estimate 1.5 to 3.1 s / 31 to 91 MB,
took 2.3 s / 60 MB; then measured estimates 1.6 to 3.1 s / 46 to 77 MB, took 1.7 s / 60 MB; ffmpeg lab 11.8 to 33 s,
took 16.3 s. Exports shorter than 2 s are left out of the rates (one 1-frame sample once stretched a 3 s estimate to
0.5 to 30 s).

Safety: `out` equal to the source is refused; a file that fails its checks is deleted, never named; sources without
sound go through both engines; temp files live in `~/Library/Caches/kdenlive/agentic/fastexport`, except the hidden
`.<name>.partial.<ext>` beside the output, cleared by the next run of the same output if the app was killed.

## Notes for engineers building on this

- Grade integration: `cs.load_grades`, `cs.validate_grade`, `cs.bake_lut(grade, size)`, `cs.write_cube`,
  `cs.load_look_module()`; looks: `looks.load_look(name_or_path)`, `looks.filtergraph(look, width, height)`.
  The render folds the look into the grade as `grade['look'] = <the full loaded look dict, strength set>`;
  colorsci passes `grade['look']` unchanged to `looks.apply_look(rgb, look)`, and apply_look needs the operations
  (`tone`, `tint`, ...), so a bare `{'name': ...}` reference would silently do nothing there: render.py expands
  references stored in a grade before baking. Re-check if colorsci starts resolving names itself.
- The display gamma of a variant is passed as the grade's `display_gamma` (colorsci layer F). If colorsci renames or
  re-ranges it (now 1.8..2.8), the apple variant breaks loudly (validation error), not silently.
- The headroom is applied to the baked table after colorsci (`render.headroom`). Previews made by other tools from
  `cs.bake_lut` alone lack it: the difference is only above 94 % code.
- The look's spatial snippet runs at the canvas resolution (radii scaled by height), after the LUT, before the matrix
  conversion. `--stills` include it.
- render.json v2 per segment: `grade`, `frames`, `start_frame`, `start_s` (exact), `look`, `look_spatial`, `lut`,
  `denoise`, `deband`, `levels` (from QC); top level `frames`, `settings`, `qc`.
