# Application-level and MLT-level benchmarks for macOS

`../bench.py` measures the media pipeline below the editor (FFmpeg decode, seek, proxy, filters, export).
This folder measures the editor itself and MLT as the editor drives it. Everything is Python 3 standard
library plus macOS tools; every path (build directory, Craft prefix, media, projects) is an argument, and
every script stops with a clear message when a prerequisite is missing. Nothing here is part of the default
build: the only source changes are `src/utils/perfsignpost.h` and the CMake option
`KDENLIVE_PERF_SIGNPOSTS` (default OFF).

All tools write JSON in the format of `../bench.py` (schema `kdenlive-mac-media-bench`, suite `app-<tool>`),
so `../compare.py OLD.json NEW.json` compares two runs of any of them. Runs on a busy machine (1-minute load
above 2.1), on battery or in Low Power Mode are marked `provisional` with the reason; compare.py does not
fail on provisional inputs unless `--strict`. Put results in `benchmark/mac/results/` (git-ignored). Home
paths are replaced by `~` in the JSON, but media file names stay visible: never commit results of runs on
private footage.

| file | what |
|---|---|
| `mlt_bench.py` | generate MLT projects (N clips x M tracks, 3D LUT, de-squeeze, gain, dissolves) and play them: `melt` with the null consumer, or libmlt in-process with presentation paced at the frame rate (dropped frames as the monitor sees them); sweeps over threads / real_time / preview scale; `selftest` |
| `app_bench.py` | S1 start-up and S2 project open of the real application, through the automation server |
| `qsg_timing.py` | start the application with scene-graph / RHI logging, play a script of input, parse the log into frame-time histograms and a hitch count |
| `xctrace_record.py` | record Instruments templates (Time Profiler, Animation Hitches, Metal System Trace, Allocations, signposts) for a fixed time and export summaries; `sample` fallback; `doctor` |
| `signpost_log.py` | summarise the os_signpost intervals of an instrumented build from the unified log (no Instruments needed) |
| `model_bench_to_json.py`, `run_model_bench.sh` | run `timelinemodelbenchmark` on macOS and convert its CSV |
| `harness_common.py` | shared JSON / environment / load-average code |
| `scripts/*.json` | input scripts for `qsg_timing.py run --script` (kdlctl commands and sleeps) |
| `SCENARIOS.md` | the ten end-to-end scenarios, metrics, targets, automation and status |
| `SIGNPOSTS.md` | where intervals go in the source (file:line) and the code to add |

## Prerequisites

- A build: `agentic/dev/build.sh all <build dir>` (configures with `-DBUILD_TESTING=ON`, which also builds
  `timelinemodelbenchmark`). Add `-DKDENLIVE_PERF_SIGNPOSTS=ON` to the CMake command for signposts.
- The KDE Craft prefix the editor is built against (`<craft>/bin/melt`, `<craft>/lib/libmlt-7.dylib`,
  `<craft>/plugins/mlt`, `<craft>/share/mlt`), passed as `--craft-root`.
- `ffmpeg` / `ffprobe` for `mlt_bench.py generate` and `selftest`.
- For `xctrace record`: Developer Tools access. Check with `./xctrace_record.py doctor`. When
  `DevToolsSecurity -status` says "disabled" (the case on the development Mac on 2026-12-04), xctrace saves an
  empty trace and prints "Error connecting to DTServiceHub"; an administrator fixes it once with
  `sudo DevToolsSecurity -enable`. `sample`, `signpost_log.py` and everything else work without it.

## The existing model benchmark on macOS

`benchmark/timelinemodelbenchmark.cpp` exercises the timeline model (insert, move, resize, queries on
synthetic timelines of several sizes) and prints CSV: `scenario,size,sample,operations,elapsed_ns,
per_operation_ns`. It is built with the tests (`BUILD_TESTING=ON`, target `timelinemodelbenchmark`) and is not
registered with CTest; `benchmark/compare.py` compares two CSV files.

On macOS the target is an `.app` bundle and Kdenlive looks for MLT's modules inside the bundle. Run in place,
it prints `mlt_repository_init: no plugins found in .../timelinemodelbenchmark.app/Contents/PlugIns/mlt` and
crashes with exit 139 (the same problem as the unit tests). `run_model_bench.sh` works around it without
touching the build directory: it copies the bundle to a temporary directory, links the Craft prefix's
`plugins/` and `share/*` into it as `agentic/dev/build.sh` does for `kdenlive.app`, runs it with
`QT_QPA_PLATFORM=offscreen`, and converts the CSV:

```sh
ninja -C <build dir> timelinemodelbenchmark          # or agentic/dev/build.sh all <build dir>
benchmark/mac/app/run_model_bench.sh <build dir> <craft prefix> benchmark/mac/results/model-$(date +%Y%m%d)
python3 benchmark/mac/compare.py benchmark/mac/results/model-OLD.json benchmark/mac/results/model-NEW.json
# the original CSV comparison still works:
python3 benchmark/compare.py OLD.csv NEW.csv
```

Each `(scenario, size)` becomes result `"<scenario>/size=<size>"`, metric `per_operation` (ns, lower is
better), one sample per CSV row. Ran on 2026-12-04: 158 scenario/size pairs, about 10 minutes, exit 0
(provisional: load average ~325 at start).

## MLT level: `mlt_bench.py`

```sh
P=<craft prefix>
# self-test with a synthetic 10 s UHD 23.976p H.264 Long-GOP clip and an identity 33^3 LUT
# (--ffmpeg / --ffprobe default to $P/bin/ffmpeg and $P/bin/ffprobe; Homebrew's ffmpeg may lack libx264,
#  in which case the clip is encoded with h264_videotoolbox)
./mlt_bench.py selftest --craft-root $P --workdir /tmp/mltb -o ../results/mlt-selftest.json

# a project from real clips: 20 clips on 2 tracks, the look LUT, 1.6x anamorphic de-squeeze, -3 dB, 12-frame dissolves
./mlt_bench.py generate --ffprobe ffprobe --media /path/to/clips --clips 20 --tracks 2 --clip-frames 120 \
    --lut /path/to/look.cube --desqueeze 1.6 --gain-db -3 --dissolve 12 -o /tmp/mltb/real.mlt

# playback as the monitor does it: real_time=1, paced at the frame rate, half preview resolution
./mlt_bench.py run --craft-root $P --engine libmlt --pace --scale 2 --source-kind real /tmp/mltb/real.mlt \
    -o ../results/mlt-play-half.json

# render headroom: N render threads without dropping (real_time=-N), full and half resolution, through melt
./mlt_bench.py sweep --craft-root $P --engine melt --threads 1,2,4,8 --real-time 1 --scale 1,2 \
    /tmp/mltb/real.mlt -o ../results/mlt-sweep.json
```

Generated projects follow Kdenlive's layout: one `<chain>` per timeline clip with its filters inside
(`avfilter.lut3d` with `av.interp=tetrahedral`, `volume` with `level` in dB), `force_aspect_ratio` on the chain
for de-squeeze, a black background track, `mix` (audio) and `qtblend` (video) transitions per track, and for
dissolves two overlapping lanes per track with `luma` and `mix` transitions. Producers are written before
their users (MLT's XML loader needs that; otherwise every frame is black).

Consumer settings copied from `VideoWidget` (`src/monitor/videowidget.cpp`): `real_time` (1 = drop frames,
the default; -N = N threads without dropping), `buffer = max(25, fps)`, `prefill = 6`, `drop_max = fps/4`,
`mlt_image_format = yuv422`, `rescale = bilinear`, and preview scaling as `width`/`height` divided by the
scale with `scale = 1/scale`.

Reported per configuration: `fps` (steady state, after the first 10 % for melt; between first and last shown
frame for libmlt), `realtime_factor` (fps / project fps), `first_frame` (s), `project_load` (s, libmlt), and
with `real_time=1` `dropped_frames` / `dropped_fraction`; with `--pace` also `hitches` (presentation interval
> 1.5 frames) and `interval_p99`. The libmlt engine checks that the first frame is not uniformly black and
warns otherwise. Note that the null consumer renders no image with `real_time=0`, so use `-1` or `-N` for
throughput.

## Application level

```sh
B=<build dir>
# S1: start-up, five fresh launches
./app_bench.py startup --build $B --instance bench --repeat 5 -o ../results/s1.json
# S2: project open (pass a copy of the project)
./app_bench.py open --build $B --instance bench --project /tmp/copy/project.kdenlive --repeat 3 -o ../results/s2.json
# S6: timeline scroll and zoom with scene-graph timing
./qsg_timing.py run --build $B --instance bench --open /tmp/copy/project.kdenlive --settle 20 \
    --script scripts/timeline-scroll-zoom.json --name scroll -o ../results/s6.json
# any launcher: print the logging environment, or parse an existing log
./qsg_timing.py env --shell
./qsg_timing.py parse /tmp/kdl-<build>-<instance>/app.log
```

Each run starts its own copy with `agentic/run-dev.sh` (`KDL_INSTANCE`: own socket, log and settings) and
stops it at the end. `qsg_timing.py` sets `QT_LOGGING_RULES` for `qt.scenegraph.general`,
`qt.scenegraph.time.{renderloop,renderer,texture,compilation,glyph}` and `qt.rhi.general`, `QSG_INFO=1`, and
`QT_MESSAGE_PATTERN="%{time process}|%{threadid}|%{category}|%{message}"`. Observed on this Mac: backend
`Metal device: Apple M3 Max`, `Animation Driver: using vsync: 8.33 ms`, one `threaded render loop` window,
and one `time in renderer: total=Nms, ...` line per frame of each `QQuickWidget` (timeline, monitors). Timings
have 1 ms resolution; the hitch count is the number of frames whose render time exceeds one refresh period,
and the hitch ratio is the excess per second of activity (Apple: <= 10 ms/s good).

## Instruments

```sh
./xctrace_record.py doctor
# attach to a running copy for 15 s with Time Profiler, summary to JSON
./xctrace_record.py record --template time --seconds 15 --kdl-run-dir /tmp/kdl-<build>-<instance> \
    --output /tmp/t.trace --json ../results/tp.json
# templates: time, hitches, metal, alloc, system, poi (Time Profiler + os_signpost + Points of Interest)
./xctrace_record.py record --template hitches --seconds 10 --output /tmp/h.trace -- /path/to/command args
./xctrace_record.py summarize /tmp/t.trace
# without Instruments access
./xctrace_record.py sample --seconds 5 --kdl-run-dir /tmp/kdl-<build>-<instance> --output /tmp/s.txt
```

Syntax verified against `xctrace version 16.0 (17F113)` (Xcode 26.6) on 2026-12-04:
`xcrun xctrace record --template 'Time Profiler' --output X.trace --time-limit 5s --no-prompt
--target-stdout /dev/null --launch -- ffmpeg ...` is accepted, and `xcrun xctrace export --input X.trace --toc`
works on the result, but recording itself failed with "Error connecting to DTServiceHub" because Developer
Tools access is disabled on this Mac, so the table reducers (time-profile, hitches, potential-hangs,
os-signpost intervals, Metal intervals, displayed surfaces) have not yet been run on real exported data.
The `sample` path was run end to end against an ffmpeg encode (top-of-stack functions and threads as JSON).

## Signposts

`src/utils/perfsignpost.h` (header only) and the CMake option `KDENLIVE_PERF_SIGNPOSTS` (default OFF). The
header was compiled with `-Wall -Wextra -Werror` in C++17 and C++20 with the option on and off; a test
program emitted intervals that `signpost_log.py` paired and timed correctly (20 ms of work measured as
22.3 ms). `SIGNPOSTS.md` lists where the calls go; none are in the source yet.

```sh
cmake -DKDENLIVE_PERF_SIGNPOSTS=ON <build dir>   # then rebuild
date '+%Y-%m-%d %H:%M:%S'                         # note the time, run a scenario, then:
./signpost_log.py --start '2026-12-04 10:00:00' --json ../results/signposts.json
```
