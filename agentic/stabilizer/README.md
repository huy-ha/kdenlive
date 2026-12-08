# Warp stabiliser: reference implementation

This is the project's reference for the native Kdenlive feature. It is a cleaned copy of `refined-v2`, the
best prototype, which the round-1 judge confirmed. The algorithm is unchanged: on DEV clip d4 the warp
matches refined-v2 to 1e-9. The changes are:

- the code is split into modules that mirror the planned C++ classes;
- every stage has a docstring that states its mathematics;
- the side-car files use a versioned binary format;
- the CLI has a stable interface with subcommands;
- the Premiere-style controls are mapped to parameters, and the Result = No Motion, Method = Position and
  Perspective, and Rolling Shutter = off modes are new;
- tests were added.

`refined-v3` was not adopted because it was never shown to be an improvement (its judging did not finish).

## Command line

    ./warpstab.sh run     INPUT --out DIR [controls] [--analysis CLIP.wsa] [--renderer metal|cpu] [--no-render]
    ./warpstab.sh analyse INPUT --out CLIP.wsa [--squeeze 1.6]          # expensive pass, once per clip
    ./warpstab.sh solve   CLIP.wsa --out CLIP.wsw [controls]            # cheap, re-run on every control change
    ./warpstab.sh render  INPUT CLIP.wsw OUT.mp4 [--renderer metal|cpu]  # any resolution of the same clip

    controls: --result smooth|no_motion --smoothness 0-100 (50)
              --method position|similarity|perspective|mesh (mesh)
              --framing stabilize_only|crop|crop_autoscale|synthesize_edges (crop_autoscale)
              --max-scale 1.0-1.6 (1.5) --crop-vs-smooth 0-100 (50) --rolling-shutter auto|off
              --squeeze 1.0-2.0 (1.6 for the Sirui clips) --distortion-floor (0.965)

`warpstab.sh` runs Python 3.13 through `uv` with pinned packages: opencv-python-headless 4.12.0.88 (the
same OpenCV version as CraftRoot), numpy 2.2.6, scipy 1.16.3 and highspy 1.11.0. Nothing is installed
globally. The Metal renderer `metal/meshwarp.swift` is compiled with `swiftc` the first time it is used.
If that fails, the renderer falls back to the CPU.

`./run_tests.sh` runs the tests. The current result is 16 passed in about 25 s.

## Modules (`warpstab/`) and the native classes they mirror

| module | stage | native counterpart |
|---|---|---|
| `videoio.py` | ffprobe / ffmpeg decode. The analysis luma is always 960 px wide. The renderer gets untouched 4:2:0 planes | `AVDecoder` (VideoToolbox) |
| `track.py` | Applies an S-Log3 contrast stretch, denoises according to the measured noise, then applies CLAHE. Detects Shi-Tomasi corners (3 per 32 px cell) and tracks them with forward-backward pyramidal LK. Also computes blur weights and vertex saliency | `FeatureTracker` |
| `model.py` | Fits a global affine with two-hypothesis MAGSAC, choosing the background by spatial coverage, and a MeshFlow vertex residual. Each frame pair gets a model level (mesh, affine, similarity, translation or none), with an Occam test, 25-frame hysteresis and gap filling | `MotionModel` |
| `paths.py` | Chains the motion into cumulative vertex profiles, then splits them into a similarity camera path and a local residual | `PathModel` |
| `smooth.py` | Smooths the camera path with a zero-phase QP with hard crop constraints (HiGHS), and chooses the zoom budget from Crop Less <-> Smooth More. Smooths the residual at a fixed 1 Hz with spatial coherence (banded solve) | `PathSmoother` |
| `warpsolve.py` | Applies ASAP rigidity (one sparse LU for all frames) and the distortion floor | `MeshWarpSolver` |
| `framing.py` | Computes the zoom each frame needs, applies the Maximum Scale clamp, and chooses the clip zoom for each Framing mode | `Framing` |
| `render.py`, `metal/meshwarp.swift` | Forward-mesh warp of Y, U and V: 512 textured triangles per plane, Lanczos-3. The CPU fallback is exact per-triangle inverse affine + remap | `filter_warpstab` (MLT) + Metal |
| `warpfile.py` | Reads and writes the versioned side-car container (`.wsa` analysis, `.wsw` warp) | `WarpFile` |
| `params.py` | Maps the Premiere controls to parameters (table in the module docstring) | effect XML |
| `pipeline.py`, `cli.py` | Orchestration and the command line | `WarpStabTask`, effect |

## Warp file format (version 1)

The format is specified in the `warpfile.py` docstring. It is a 16-byte prefix (`KDWSTAB\0`, container
version, header length), a JSON header, and then 16-byte-aligned little-endian float32 / int32 arrays.

The warp file holds:

- `U[T,17,17,2]`: displacement of each input vertex (i/16, j/16), normalised as x/width and y/height of
  the stored (squeezed) frame;
- `scale[T]`;
- `level[T-1]`;
- `required[T]`.

Its header keys the warp to the source (file, size, mtime, frames, fps, size, par) and records `frame0`,
the framing mode and the parameters. The mapping is `output = c + scale[t] (p + U[t](p) - c)`,
c = (0.5, 0.5), piecewise linear on two triangles per cell. Because the coordinates are normalised, one
file serves the 540p proxy, a 1080p preview and the 4K export. The test suite checks this.

## Tests (`tests/`)

- `test_synthetic.py` uses a synthetic textured scene with a known camera path: a pan plus 2.5-6 Hz jitter.
  - Injected jitter is removed. Measured translation jitter goes from 6.58 to 0.33 px, and rotation from
    0.261 to 0.014 deg.
  - The pan is kept. Measured speed is 3.133 px/frame against an expected 3.125 (3 px/frame x zoom).
  - Maximum Scale is respected. With 40 px / 1.5 deg shake and max 1.1, the clip zoom is 1.100 and there
    are 0 undefined pixels in crop and auto-scale.
  - The warp file round trip is exact, and re-applying the warp at half resolution gives 40.0 dB PSNR
    against the downscaled full-resolution render.
  - A corrupt file is rejected.
  - Every control combination gives a finite, valid warp, and Method = Position gives a pure translation.
  - Result = No Motion locks off a slow pan: path speed is 0.000 px/frame, against 0.99 for Smooth Motion.
- `test_golden.py` runs on two 5 s real segments (d1 shake, d4 subject), cut on the fly from the harness
  clips. Only the metrics are stored, in `tests/golden/golden.json`: zoom, required zoom, mesh pairs,
  raw / smoothed 2-8 Hz path jitter and |U| statistics, with a 3 % tolerance, plus absolute quality floors.

## Final evaluation (`eval/`)

`eval/run_clip.sh` runs the reference at smoothness 50 and scores the result with the harness's own
`evaluate.py`. The full table is in `eval/FINAL_TABLE.md`, made by `eval/table.py`. The vid.stab numbers
are for Kdenlive's default settings, taken from the judges' baseline runs.

Means at s50:

| set | version | stability | jitter px | crop | distortion | wobble px | LF dev px |
|---|---|---:|---:|---:|---:|---:|---:|
| DEV (8) | input | 0.831 | 4.89 | 1.000 | 1.000 | 1.70 | 0 |
| DEV | vid.stab default | 0.819 | 1.54 | 0.939 | 0.995 | 1.72 | 2.0 |
| DEV | **reference** | **0.949** | **0.57** | 0.900 | 0.976 | **1.10** | 6.1 |
| HELD-OUT (4) | input | 0.802 | 2.88 | 1.000 | 1.000 | 2.26 | 0 |
| HELD-OUT | vid.stab default | 0.710 | 1.99 | 0.959 | 0.998 | 2.39 | 1.5 |
| HELD-OUT | **reference** | **0.927** | **0.96** | 0.930 | 0.971 | **2.22** | 3.2 |

Harness repeatability: d2 now measures 1.94 px jitter and 0.816 stability, where refined-v2 measured
1.34 and 0.858. The warp is identical to 4e-9. The two renders differ by less than 1 LSB (PSNR 52 dB,
from the Metal build), and `evaluate.py` is deterministic on the same file. So the harness jitter metric
on d2 (1/30 s shutter, heavy motion blur) moves by about 0.6 px on invisible differences. Treat
differences below that size on d2 as noise.

Demo videos in `demo/` (`<clip>_3up.mp4`) are made by `demo/make_demo.sh`. Each shows original | vid.stab
(Kdenlive default) | reference, labelled, through the S-Log3 preview LUT, with anamorphic clips
de-squeezed. There is one per DEV and HELD-OUT clip.

## Next: the exporter consumes the chat's transform track

The chat's steadying (`agentic/autoedit/steady.py`, src/agent/README.md section 22) plans a global camera correction
(shift and roll) for the crop the artist allows and writes `<film>/steady/<key>.kdsteady.json` (format
`kdenlive-steady-track` v1: per original frame `[cx, cy, angle, k]`; output pixel (u, v) in [0, 1]^2 samples the source
at `(cx W, cy H) + R(angle) ((u - 0.5) k W, (v - 0.5) k H)`; every rectangle inside the source). Still to do (next
stream): apply it in the fast exporter at full quality, 10-bit, as one resample per frame on the GPU (the Metal
renderer here already warps Y / U / V planes with Lanczos-3; a single quad per frame is enough for this track), keyed by
the source's size and mtime, and refuse a track whose source no longer matches. The mesh warp of this reference (local
residual, rolling shutter) can later be planned under the same crop budget.
