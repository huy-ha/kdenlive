# Warp Stabilizer for the Kdenlive fork: production specification

Status: 2026-12-04. The reference implementation is in `reference/` (README.md). The measurements below were
taken on the M3 Max while other heavy jobs were running, with OpenCV limited to 4 threads. **All timings are
approximate (±50 %).** Integration facts come from `research/integration.md` (probe re-run in that study)
and library facts from `research/implementations.md`. File and line references point into
the upstream checkout (master c96e828ba9).

## 1. What the user gets

The editor gets a visible clip effect, **Warp Stabilizer**, with the same controls as Premiere's. Its panel
has an *Analyse* button and a status line. Analysis runs as a background task and can be cancelled. It
writes a side-car file into the project cache, never next to the footage (the footage is read-only). After
analysis the effect warps every frame at playback and at export. Changing Smoothness, Framing, Maximum Scale,
Crop Less <-> Smooth More, Result or Rolling Shutter only re-solves (no re-tracking). Changing Method to or
from a local method re-solves from the same analysis, because the analysis always stores both the global
and the mesh motion.

## 2. Architecture

```
 bin clip (source media, 4K S-Log3)          project cache dir (KdenliveDoc::getCacheDir, kdenlivedoc.cpp:2490)
        |                                          warpstab/<clip hash>.wsa   analysis (raw per-pair motion)
        | Analyse  -> WarpStabTask (AbstractTask) ----^                     <clip hash>-<params hash>.wsw  warp
        |            decode 960-wide luma (proxy if present), track, model
        v
 timeline clip --[filter warpstab: results=<.wsa>, params...]--> normaliser (de-squeeze, scale) --> consumer
                   get_image: map frame -> source index, look up / solve warp (cached), ONE resample
```

1. **Background analysis task.** `WarpStabTask : AbstractTask` gets a new `AbstractTask::WARPSTABJOB` enum
   value (src/jobs/abstracttask.h:24-39). Its structure follows `StabilizeTask` / `FilterTask`
   (stabilizetask.cpp:83-182, filtertask.cpp:200-333), except that it decodes **in-process**:
   - It uses libavcodec with VideoToolbox, the proxy when one exists, else the original. It produces only a
     960-wide luma (the analysis is resolution independent by design).
   - It checks `m_isCanceled` every frame and reports `m_progress` through `updateJobProgress`.
   - It runs on the `m_taskPool` (taskmanager.cpp:21-23).
   - On success it sets `results=<path>` on the effect through the asset model on the GUI thread
     (undoable), as FilterTask does at :333.
   - The button is the existing `type="filterjob"` widget (ButtonParamWidget). It is dispatched to
     WarpStabTask when `filtertag=="warpstab"`.
2. **Side-car keyed to the source clip.** The analysis file is `warpstab/<ProjectClip hash>.wsa`, using the
   container in `reference/warpstab/warpfile.py` (version 1, mmap-able, 16-byte aligned).
   - The header stores file name, size, mtime, frame count, fps, size and par. The filter compares them on
     load, and a mismatch sets the state to **Needs re-analysis**.
   - Data is stored **per source frame for the whole analysed range**, never per timeline frame.
   - The property is called `results`, so project archiving and moving pick it up automatically
     (effectstackmodel.cpp:1963-1965, archive widget).
   - The derived warp (`.wsw`) is a cache. It is rebuilt from `.wsa` + params, and its file name carries a
     hash of the parameters.
3. **Apply filter** `warpstab` in a new MLT module `libmltwarpstab.so`. It is built against
   CraftRoot `include/mlt-7`, installed into `kdenlive.app/Contents/PlugIns/mlt` and
   `share/mlt/warpstab/filter_warpstab.yml`.
   - It must be an MLT module, not an in-app registration. Kdenlive renders through `melt` subprocesses,
     and an in-app filter silently vanished there (probe R1).
   - Filter state is immutable per-clip data: the mmap'd side-car, plus the solved warp cached by params
     hash and guarded by a mutex for the lazy load. With `real_time=-4` frames arrive on 4 threads out of
     order (probe G1), so there must be no sequential state (unlike vid.stab).
   - The analysis itself is never done inside the filter.
4. **Frame mapping (trimming, speed).**
   `src_index = round(mlt_frame_original_position(frame) / producer_fps(parent) * source_fps) - frame0`.
   This was verified for cut in/out (X1, the position is in the parent) and for `timewarp` 2.0 (X4: 20, 22,
   24).
   - Trimming, moving, splitting and constant speed changes need no re-analysis.
   - Reverse works because the index is direct.
   - Smoothing stays on the source timeline, because the camera path is physical.
   - For a time-remap (`timeremap` link) the index comes from the frame's source time. This is **not
     verified yet** (integration.md §5), so it is milestone M5 work.
   - Indices outside the analysed range (the clip was extended past the analysed out point) use the
     identity warp, and the state becomes Needs re-analysis.
5. **Proxies and preview scaling.**
   - The warp is in normalised coordinates of the stored frame, so a 540p proxy, a 1/2 or 1/4 preview scale
     and the 4K export use the same file.
   - Analysis may run on the proxy. Kdenlive proxies keep the geometry (`bin-project.md`), and the
     reference analyses at 960 wide from any input. The test suite shows a warp re-applied at half
     resolution matches at 40 dB. The 1080p-vs-540p analysis equivalence has **not** been re-verified by
     a judge (see §9).
   - Pixel-space limits such as the 1.2 %-of-width residual cap are relative already.
6. **De-squeeze order (anamorphic 1.6x).**
   - Analysis runs on the stored, squeezed pixels, and every model is fitted in de-squeezed display metric
     (x times par). Otherwise rotations would shear.
   - The warp is stored in normalised coordinates of the stored frame. A horizontal scale commutes with
     normalised coordinates, so the warp is valid before or after de-squeeze.
   - In the filter, fetch the native picture with `distort=1` (probe fetch=2) and do de-squeeze + warp +
     auto-scale + letterbox in **one** resample. With fetch=0 the frame is resampled twice, and the warp
     loses the pixels outside the letterbox.
   - par comes from the producer's `force_aspect_ratio` / `meta.media.sample_aspect_*`.
7. **Colour pipeline.** The warp is geometric only. It runs on the clip's native Y'CbCr planes, before any LUT,
   with border Y=0 and chroma at 128 (Y=16 for limited range in the native version). Because it changes no
   levels, its place relative to the S-Log3 LUT does not matter for colour. Place it first in the stack
   anyway, so that the analysis, which sees untransformed log, and the apply see the same geometry.

## 3. Native implementation plan, stage by stage

| stage | reference | C++ plan | libraries | measured reference cost (960-wide analysis) | native target |
|---|---|---|---|---|---|
| decode for analysis | ffmpeg, area scale to 960 | libavcodec + VideoToolbox, then a vImage/GPU downscale of the luma | FFmpeg 8.1 (CraftRoot), VideoToolbox, Accelerate | 1.2 ms/frame from a 540p proxy; **17 ms/frame from 4K** (software decode + scale) | ≤5 ms/frame from 4K with VT |
| prep (stretch, denoise, CLAHE, sharpness) | `track.prep_frames` | the same OpenCV calls | OpenCV 4.12 imgproc | 1.9-2.2 ms | 2 ms |
| tracking | GFTT bucketed + LK fwd-bwd | `cornerMinEigenVal` + `buildOpticalFlowPyramid` once per frame, reused for fwd and bwd | OpenCV video | 10.6-12.2 ms | 6-8 ms |
| motion model | MAGSAC affine x2, local RANSAC 4x4, MeshFlow ellipse median | the same calls; vertex medians with nth_element | OpenCV calib3d | 4.9-8.1 ms | 3-5 ms |
| **analysis total** | | runs as a background task, 4 threads | | **~21 ms/frame (≈47 fps) on a proxy; ~37 ms/frame from 4K** | ≥2x real time on 4K |
| paths | similarity LS fit per frame | Eigen 3x3 / 4x4 normal equations | Eigen (MPL-2, header-only, vendor) | 0.1 ms | <0.1 ms |
| residual smoothing | banded block-Jacobi | the same: pentadiagonal LDLᵀ per vertex | Eigen or a hand-written banded solver | 0.5-0.7 ms | 0.3 ms |
| camera path QP + zoom-budget ladder | HiGHS QP, active set, ~5 budget solves | OSQP (Apache-2) or HiGHS (MIT) with warm starts between budgets; banded unconstrained solve first | OSQP / HiGHS | **3.6-34 ms/frame, i.e. 1-12 s per 15 s clip** (the slowest stage) | <1 s per minute of footage: warm start, solve once at the cap, then bisect on a cheaper proxy |
| ASAP + distortion floor | one sparse LU, bisection per frame | Accelerate `SparseFactor` + `SparseRefactor`, or Eigen `SimplicialLDLT` | Accelerate | 0.8-1.0 ms | 0.3 ms |
| framing | required zoom, clamp | the same | | <0.5 ms | |
| apply (playback / export) | Metal forward mesh, Lanczos-3 | the MLT filter gets the frame, uploads to an `MTLTexture` (or wraps a VT `CVPixelBuffer` through `CVMetalTextureCache`), draws 2x16x16 triangles per plane, reads back | Metal, MetalKit | 960x540: 7-13 ms/frame including pipe decode/encode; **3840x2160 Lanczos-3: 24.5 ms/frame, bilinear 21.6 ms/frame, both including 12 MB pipe I/O and upload/readback** (the kernel time is not separated) | ≤8 ms/frame at 4K in-process (estimate, not measured) |
| CPU fallback apply | per-triangle inverse affine + remap Lanczos-4 | `cv::remap` linear with fixed-point maps, built per frame from the mesh in 1.5 ms (implementations.md §1.4) | OpenCV | | ~12 ms/frame at UHD 8-bit (implementations.md, measured) |
| synthesise edges | ±12 neighbours + Telea | M6 only: offline "bake" render, not real-time | OpenCV photo | slow (CPU) | offline |

Notes:
- The global model and the solve are deterministic for a given input. `cv::setRNGSeed(12345)` must be kept
  so that re-analysis gives the same file.
- The apply stage must be **re-entrant** and do no solving per frame. It solves the whole clip once when the
  parameters change (worker thread, "Stabilizing…" state) and caches U[t]. A preview with an unsolved
  change shows the previous warp, or none.
- Precision: keep U in float32 normalised units. At 4K, float32 vertex positions are accurate to better
  than 0.001 px.
- Metal's `MTLDevice` is obtained independently of the monitor. The monitor's device comes from
  `QSGRendererInterface` (metalvideowidget.mm), but the filter also runs in `melt` for export, where no Qt
  window exists, so it uses `MTLCreateSystemDefaultDevice()`. If Metal is unavailable it falls back to the
  CPU path. Movit/OpenGL is not available on the macOS path (mac-perf.md §3.1).

## 4. Effect parameters (data/effects/warpstab.xml)

| group | name (MLT property) | type | default | maps to |
|---|---|---|---|---|
| | `results` | hidden | "" | analysis side-car path |
| | `analysis_hash` | hidden | "" | source key at analysis time |
| | `filterjob` | filterjob button | "Analyse" / "Re-analyse" | WarpStabTask |
| Stabilization | `result` | list | Smooth Motion | `--result smooth|no_motion` |
| | `smoothness` | int % 0-100 | 50 | path cut-off 2^(-s/50) Hz |
| | `method` | list | Subspace Warp | position / similarity / perspective / mesh |
| Borders | `framing` | list | Stabilize, Crop, Auto-scale | stabilize_only / crop / crop_autoscale / synthesize_edges |
| | `max_scale` | int % 100-160 | 150 | `--max-scale` |
| Advanced | `crop_vs_smooth` | int % 0-100 | 50 | zoom-budget tolerance |
| | `rolling_shutter` | list | Automatic | auto / off |
| | `squeeze` | read-only | from the clip's par | anamorphic factor |
| | `analyse_on_proxy` | bool | on | analysis source |
| | `distortion_floor` | hidden (expert) | 0.965 | warp-solve floor |

Not implemented: Preserve Scale, Action-Safe Margin, Additional Scale, Detailed Analysis, Synthesis Edge
Feather / Cropping, Show Track Points. They are candidates for M6.

**UI states** (status line, also shown as a badge on the timeline clip):

- **Not analysed**: the frame passes through unchanged and the panel shows "Click Analyse".
- **Analysing nn %**: progress from the task, with a Cancel button. The clip plays unstabilised meanwhile.
- **Stabilizing…**: the solve runs after a control change, typically under 1 s native. The previous warp
  stays visible meanwhile.
- **Analysed**: shows the solved zoom ("Scale 112 %") and any warning, for example "Max Scale limited
  frames 120-160" or "Tracking lost: frames …".
- **Needs re-analysis**: the source key does not match (file replaced, frame count changed), or the clip
  was extended beyond the analysed range. The frame passes through unchanged.

## 5. Failure handling

All of these exist in the reference unless marked "native".

- Too few features or a failed fit on a pair: the model ladder falls to similarity, translation or none.
  Gaps of up to 8 pairs are interpolated, and longer ones are treated as still. The log lists the frame
  ranges, and they show in the panel warning.
- A large subject filling the frame (dog, baby, people close to the lens): a two-hypothesis global fit
  keeps the background by coverage. The camera path is fitted to the background-model profiles only.
- Motion blur (1/30 s at night): frames get a blur weight. They are smoothed through, and the mesh weight is
  reduced on them.
- A model that flickers between levels: 25-frame hysteresis, and an 8-frame cross-fade of the mesh weight.
- Extreme shake: the crop constraints have slack, so the solve is never infeasible. The Maximum Scale clamp
  reduces the correction smoothly and logs which frames are limited. Crop-and-auto-scale never shows
  undefined pixels (tested).
- Distortion: a floor of 0.965 globally and 0.90 per quad. The shear part is reduced first, in a way that is
  smooth in time.
- Clips shorter than 8 frames (C0074 is 1 s, which is enough): identity warp plus a warning.
- A non-finite warp: identity plus a warning.
- Native: a corrupt or truncated side-car (the reader raises; tested) or a version newer than the reader
  sets the state to Needs re-analysis. A failed Metal set-up falls back to the CPU apply. A cancelled task
  deletes its temp file, and writes are atomic (temp + rename).

## 6. Test plan

1. **Unit, ported from `reference/tests`:**
   - synthetic jitter removal (≤15 % of the injected translation jitter, ≤30 % of the rotation jitter);
   - pan preserved (±5 %);
   - Maximum Scale and no undefined pixels;
   - warp-file round trip, plus a half-resolution re-application at ≥30 dB;
   - corrupt-file rejection;
   - every control combination valid;
   - No Motion locks off.
2. **Golden-metric regression:** the same two real segments (d1 shake, d4 subject), with the stored metrics in
   `tests/golden/golden.json`. The native analysis must match the reference within 3 % on scale, required
   zoom, path jitter and |U|. This is the C++-versus-Python equivalence test.
3. **Cross-implementation warp test:** the native filter renders `reference` `.wsw` files. The result must
   be at ≥45 dB PSNR against `warpstab.sh render --renderer cpu`.
4. **MLT integration:**
   - in/out trims, `timewarp` 0.5/2.0/-1, and a time-remap chain;
   - an anamorphic clip with `force_aspect_ratio=1.6`;
   - preview scale 1/2 and 1/4, proxy on and off;
   - `real_time=-4` out-of-order rendering, compared frame-exact to `real_time=1`;
   - `melt` export of a saved project, to check the filter survives the subprocess.
5. **Harness:** `harness/evaluate.py` on all DEV and HELD-OUT clips at s50. The release gate is "not worse
   than `reference/eval/FINAL_TABLE.md`" on the DEV and HELD-OUT means, with each metric allowed its
   measured noise. d2 jitter moves by about 0.6 px on sub-LSB render differences.
6. **Performance (xctrace / os_signpost, mac-perf.md §4):**
   - analysis ≥2x real time on 4K 23.976;
   - apply ≤8 ms/frame at 4K;
   - the solve after a control change under 1 s for a 1-minute clip;
   - no frame drops in 4K playback with the effect on.

## 7. Milestones

| M | content | exit criterion |
|---|---|---|
| M1 | `libmltwarpstab` apply filter: reads `.wsw` v1, CPU remap path, frame mapping, de-squeeze in one resample | test 3 passes on the CPU; trims, speed and proxy tests (4) pass |
| M2 | Metal apply path in the filter | 4K playback in real time; ≥45 dB against the CPU |
| M3 | Native analysis library (`FeatureTracker`, `MotionModel`), `.wsa` writer | golden tests (2) within 3 % |
| M4 | Native solver (`PathModel`, `PathSmoother` with OSQP/HiGHS, `MeshWarpSolver`, `Framing`) | golden tests plus harness means at the reference level; solve under 1 s per minute |
| M5 | Kdenlive UI: effect XML, WarpStabTask, states, cache dir, re-analysis detection, time-remap mapping | end-to-end in the app; export in `melt` |
| M6 | Extras: Synthesize Edges as an offline bake, per-frame adaptive zoom, Preserve Scale / Additional Scale, gyro import (§8) | separate |

## 8. Limitations (honest)

- **No gyro data in the a6500 files**, so everything is vision based. It is limited by texture, noise and
  moving subjects. Use gyro-based stabilisation (Gyroflow core, GPL-3, or telemetry-parser + our own
  rotation warp) for any camera that records it: the a7S III, FX3 and FX30 write Sony RTMD
  gyro/accelerometer data and the readout time. Gyro-based stabilisation handles what vision cannot:
  frames filled by a moving subject, night noise, blur, low texture, and an exact rolling-shutter
  correction from the readout time. The user's original a7S (Mark I) is assumed to have no gyro; check the
  model. The Sirui anamorphic reports no focal length, so gyro mode needs a lens profile calibrated with
  the squeeze. Integration: a frei0r or MLT-module wrapper of gyroflow-core, M6 or later.
- **Rolling shutter is handled implicitly.** The per-pair affine and the mesh absorb shear and jello. There
  is no readout-time model, and the a6500 readout time is not in the files.
- **Crop.**
  - One constant zoom per clip, set by the worst frame.
  - Strong-shake clips crop 0.79-0.84 (zoom about 1.2-1.26) at the default settings, against 0.88-0.91 for
    vid.stab's default. The DEV mean is 0.900 against 0.939.
  - vid.stab achieves its higher crop by leaving far more shake: DEV jitter is 1.54 px against our 0.57.
  - Per-frame adaptive zoom is not implemented (M6).
  - The low-frequency deviation from the original path (DEV 6.1 px, against 2.0 for vid.stab) is the price
    of the stronger smoothing. move_gain is 0.92-0.99 on clips with intended moves.
- **Parallax.** On h1 (grass parallax, follow-pan) the mesh adds local wobble: 5.23 px against 4.56 in the
  input, the only clip where it gets worse. h2 is level (2.88 against 2.90). On such shots, Method =
  Perspective or Position, Scale, Rotation avoids the effect.
- **Residual jitter** on the hardest clips: d2 is 1.94 px (blur at 1/30 s, a subject close to the lens), d8
  is 0.84 px and d1 is 0.98 px. These are better than vid.stab (2.62 / 2.64 / 2.26) but visible on careful
  viewing. A 2-3° horizon tilt is held on d8 from 3 s on.
- **Synthesize Edges** is CPU only, has no consistency check (moving subjects can ghost), and is not
  real-time. It is an offline mode.
- No neural full-frame synthesis (hybrid neural fusion, DIFRINT and similar). It is out of scope for real
  time on this machine.
- Not verified:
  - time-remap mapping;
  - Kdenlive's own render path (as opposed to `melt`);
  - the MLT_APPDIR of the macOS bundle;
  - native timings (the targets above are estimates);
  - analysis from 1080p/4K decodes against the proxy (the module is designed resolution-independent; only
    the author's 1080p test exists).
- The evaluation is on 12 clips of 5.5-15 s at 540p from one camera. The quality on full-length 4K clips is
  assumed to carry over, but has not been measured, apart from one 5 s 4K timing run.
