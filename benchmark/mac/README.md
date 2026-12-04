# Media-pipeline benchmarks for macOS

`bench.py` measures what bounds editing performance *below* the editor: decoding,
seeking (scrubbing), proxy / intermediate formats, the cost of the filters on the
preview and grade path, and export encoders. It needs only an FFmpeg build and
Python 3 (standard library), so it runs without a Kdenlive build, and keeps
working as a regression check once the application exists.

Files:

| file | purpose |
| --- | --- |
| `bench.py` | runner: suites `smoke` (harness check, 1 repetition, ~2 min), `quick` and `full` (see "Duration") |
| `seekprobe.c` | in-process seek-latency probe, built on demand against FFmpeg's libraries |
| `compare.py` | compares a result with a baseline; non-zero exit on regression |
| `baselines/<hw.model>/<suite>-synthetic.json` | reference results per hardware model (synthetic sources only) |
| `results/baselines/<hw.model>/<suite>-real.json` (git-ignored) | local baselines from real footage: they describe private clips and are never committed |
| `.cache/` (git-ignored) | synthetic sources, still frames, LUT, the seekprobe binary |
| `results/` (git-ignored) | result files of local runs |

## Running

```sh
# check that the harness works (one source, one repetition; results are provisional)
python3 benchmark/mac/bench.py --suite smoke

# synthetic sources (generated once and cached, ~1 GB for the quick suite)
python3 benchmark/mac/bench.py --suite quick
python3 benchmark/mac/bench.py --suite full

# real clips: pass the directory at run time, never commit it
python3 benchmark/mac/bench.py --suite quick --source /path/to/clips --max-sources 3
python3 benchmark/mac/bench.py --source /path/to/clips --source-files A.MP4,B.MP4 --bench decode,seek

# only some benchmarks / sources
python3 benchmark/mac/bench.py --bench decode,seek --synthetic h264-8bit-420-lgop

# compare with the baseline for this Mac
python3 benchmark/mac/compare.py "$(python3 benchmark/mac/compare.py --baseline-for results/NEW.json)" results/NEW.json
```

FFmpeg is looked up in this order: `--ffmpeg`, `$BENCH_FFMPEG`, `$CRAFTROOT/bin`,
`~/CraftRoot/bin` (the KDE Craft tree the editor is built against, with libx264,
libx265 and VideoToolbox), then `PATH`. A path given with `--ffmpeg` /
`--ffprobe` or the environment that is not an executable stops the run with an
error. If no case produces a measurement, no result file is written and the exit
status is 1. Encoders, filters or hardware accelerations
the build lacks are recorded as skipped, not as failures (Homebrew's FFmpeg, for
example, may lack libx264). `seekprobe` is compiled with
`xcrun --sdk macosx clang` against `--ffmpeg-prefix` (default: the directory
above the ffmpeg binary); without a compiler seeks fall back to a coarser
per-process method, which is flagged in the result.

Real clips appear in results only as `real-1`, `real-2`, ... with their technical
properties (codec, profile, size, frame rate, bitrate). Every recorded command
line has the cache, source, temporary and home directories replaced by `$CACHE`,
`$SOURCE`, `$TMP` and `~`.

## What is measured

All timings: `warmup` discarded runs, then N repetitions; results store
median, min, max, mean, first and third quartile, IQR, 90th percentile, every
sample and the exact command line.

Timings taken with `ffmpeg -benchmark` use its `rtime`. In FFmpeg 7 and 8
(`fftools/ffmpeg.c`) the start timestamp is taken after option parsing, and
option parsing already opens and probes the inputs and opens the decoders
(`ist_use` -> `dec_init` -> `avcodec_open2`, which also creates the hardware
device). So `rtime` **excludes** process start-up, container probing and decoder
open, and **includes** the VideoToolbox decode session (created on the first
packet), filter graph set-up, encoder open (lazy, on the first frame) and the
first frame. Runs shorter than about 1 s quantise, so short work is looped
until a run lasts at least 1 s (proxy decode: `-stream_loop`; filters: more
looped frames).

* **decode** (`decode/<source>/<mode>`, fps): whole-clip decode to the null muxer
  through `ffmpeg -benchmark` (`rtime`, see above). Modes:
  `sw` (libavcodec, automatic threads, as MLT uses it), `vt-readback`
  (VideoToolbox, frames copied to system memory, what MLT does today),
  `vt-noreadback` (frames stay in IOSurfaces, the ceiling for a zero-copy path).
  ffmpeg falls back to software decoding silently, so before the `vt-*` cases
  `seekprobe` decodes one frame with VideoToolbox (or, without seekprobe, an
  explicit `hwdownload` run); the result is stored as `extra.hw_active`, and the
  `vt-*` cases are skipped when VideoToolbox does not decode the source.
* **seek** (`seek/<source>/<pattern>/<sw|vt>`, ms): `seekprobe` opens the file
  once and keeps one decoder (and one VideoToolbox session) like MLT's avformat
  producer; each seek is `av_seek_frame(BACKWARD)` + flush + decode forward to
  the requested frame (+ read-back for `vt`). Like MLT (`seek_video()` in
  `producer_avformat.c`), the seek goes to 2 s before the target when the codec
  has B frames (`--preseek auto`); without it, open-GOP sources land on the next
  I frame instead of the target. Every delivered frame's time is checked: seeks
  that deliver the wrong frame are excluded and counted (`extra.bad_seeks`), and
  a case with more than 5 % of them is skipped. Process start, probing and decoder
  creation are excluded and reported separately as `open/<mode>`
  (`open_to_first_frame_ms`, one sample per seekprobe process, at least
  `reps` samples). Patterns: `random` (seeded uniform positions) and
  `backward-1f` (one frame back at a time, scrubbing backwards: the worst case for
  Long-GOP). Look at median and p90 / max, not the mean.
* **proxy** (`proxy/<source>/<format>/<size>`): transcode of the first seconds of
  the first source into ProRes 422 Proxy / LT (`prores_videotoolbox`,
  `prores_ks`), all-intra H.264 (`libx264`, `h264_videotoolbox`), DNxHR LB and
  MJPEG at 960x540 (quick) or 960x540, 1280x720, 1920x1080 (full). Metrics:
  `encode_fps` (includes decoding the 4K source and scaling, as proxy generation
  does), `bytes_per_s_of_footage` (MB per second of footage, `better: info`),
  `decode_fps_sw` (the proxy is looped so a run lasts >= 1 s) and
  `seek_random_ms_sw` (and `_vt` in the full suite).
* **filter** (`filter/<size>/<case>`, ms per frame): one raw frame in the
  required pixel format is looped in memory (`loop` filter); runs without and
  with the filter alternate and each pair is differenced, so neither decoding
  nor start-up is counted and load changes hit both halves alike. The frame
  count grows until the filtered run lasts at least 1 s. Cases:
  pixel-format conversions on the grade path (including full-range `yuvj420p`,
  as the a6500 records), 33-point 3D LUT (tetrahedral and
  trilinear, 8- and 16-bit RGB), 4K-to-preview scaling (swscale and zscale) and
  1.6x anamorphic de-squeeze, at 4K and preview sizes.
* **export** (`export/<source>/<preset>`): `h264_videotoolbox`, `hevc_videotoolbox`
  8- and 10-bit, `prores_videotoolbox` 422 / HQ, `libx264` and `libx265` medium
  at 4K, one warm-up run. Metrics: `fps` (including source decode) and
  `bitrate_mbps` (`better: info`: a property of the encoder settings).

Synthetic sources (3840x2160, 23.976p, moving `testsrc2` plus temporal noise so
that the bitrate and entropy match camera footage):

| key | stands in for |
| --- | --- |
| `h264-8bit-420-lgop` | XAVC S 4K (a6500): H.264 High L5.1, open GOP 12, M=3 (`IBBPBBP...`), 100 Mb/s, 8-bit 4:2:0 full range (`yuvj420p`), as measured on a6500 clips |
| `h264-10bit-422-lgop` | XAVC S 4:2:2 10-bit (a7S III, FX3), 140 Mb/s (full suite) |
| `h264-10bit-422-intra` | XAVC S-I: H.264 High 4:2:2 Intra, 10-bit, ~300 Mb/s |
| `hevc-10bit-420-lgop` | XAVC HS: HEVC Main10, 100 Mb/s (encoded with VideoToolbox) |

Every source record carries `info.gop` (picture types of the first 2 s,
GOP lengths, open or closed GOP) and `info.color_range`, so real and synthetic
runs can be compared.

## Duration

Measured on an M3 Max (Mac15,10) under heavy unrelated load, so an idle Mac
will be faster (not yet timed idle): the quick suite took 16 min 40 s wall at
load average 44-68 (14 min 42 s at load 115-120 with the earlier version), of
which generating the three synthetic sources (~1 GB, once, then cached in
`.cache/`) is about 1-2 minutes. The `smoke` suite took about 2 min 15 s at
load ~65.

## Reading results

Each result file (`schema: kdenlive-mac-media-bench`, `schema_version`) holds
`env` (hardware model, chip, P/E core counts, memory, macOS, FFmpeg version and
libraries, power source, low-power mode, thermal state, load average at start and
end), `provisional` with `provisional_reasons`, and `results`: one record per
`(id, metric)` with `unit`, `better` (`higher` / `lower`, or `info` for
properties such as bitrate that are not performance), `stats`, `cmd`,
`loadavg_1m` when it was taken and `extra` (method, output properties, whether
VideoToolbox was really active: `extra.hw_active` for decode,
`extra.open.hw_active` for seeks). Skipped cases carry a `reason` (for failed
ffmpeg runs: exit status or signal and the error lines). Records may carry
`suspect` with a reason; `compare.py` gives no verdict on them.

A result is **provisional** when the 1- or 5-minute load average at start exceeds
max(2, 15 % of the logical cores), when the Mac runs on battery, in low-power
mode, or is thermally limited. Provisional results are fine for spotting large
effects and for relative comparisons inside one run; they must not be used to
conclude a small regression. `compare.py` does not fail on provisional inputs
unless `--strict` is given.

`compare.py` flags a change as a regression when it is worse than both
`--threshold` (default 5 %) and `--noise` (default 2) times the sum of the two
relative IQRs. It gives no regression verdict for `better: info` metrics, for
metrics with fewer than `--min-n` (default 3) samples on either side
(`few-samples`), or when the noise limit exceeds `--max-noise` (default 25 %)
(`inconclusive`: re-run on a quiet machine).

## Methodology

* Quiet machine: quit other applications, wait for Spotlight / Time Machine /
  builds to finish; the load average should be below 1.
* Mains power, low-power mode off, lid open, display awake (use `caffeinate -dis`).
* Run the suite twice and keep the second result (file cache and thermal steady
  state); for a baseline prefer the `full` suite.
* Repetitions: `--reps` overrides the suite default (quick 3, full 5).
* To replace a baseline: copy the result to the path printed by
  `compare.py --baseline-for RESULT.json` and commit it with the reason. That
  path is under the git-ignored `results/baselines/` for real footage: never
  commit results of runs on private footage (even scrubbed, they describe the
  clips).
* The committed `baselines/Mac15,10/quick-synthetic.json` was taken under heavy
  load and is marked provisional: regenerate it on an idle Mac on mains power.

## Adding a benchmark

1. Write a `bench_<name>(ctx, ...)` function in `bench.py` that runs the work
   through `repeat(ctx, fn)` and records every metric with
   `ctx.add(id, group, metric, unit, better, samples, cmd, extra)`; use
   `ctx.skip(id, group, reason)` when a tool is missing.
2. Give ids a stable, hierarchical form (`group/source/variant/...`): compare.py
   matches on `(id, metric)`.
3. Add it to `ALL_BENCHES`, call it from `main()`, and add its parameters to both
   suites. Bump `SCHEMA_VERSION` only when the meaning of existing ids changes.
