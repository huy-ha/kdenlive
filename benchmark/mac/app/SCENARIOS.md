# End-to-end performance scenarios (application level)

Ten repeatable scenarios for the editor on the target Mac (MacBook Pro M3 Max, 10 performance + 4 efficiency
cores, 36 GB, built-in 120 Hz ProMotion display and an external 60 Hz 3440x1440 display), with Sony a6500
UHD 23.976p H.264 8-bit 4:2:0 ~100 Mb/s S-Log3 originals as the primary footage.

Frame budgets used for the targets: 41.7 ms per frame at 23.976 fps (playback), 8.33 ms per refresh on the
built-in display at 120 Hz (Qt reports `Animation Driver: using vsync: 8.33 ms` on this Mac), 16.7 ms on the
external display. Responsiveness: Apple's "a delay of less than 100 ms in a discrete user interaction is rarely
noticeable", hangs reported from 250 ms, hitch-time ratio <= 10 ms/s "good". Targets are proposals for
"excellent on this machine"; after the first clean run, each becomes "measured baseline, must not regress"
(`../compare.py`).

Common rules

- Every run records the load average and is marked provisional above 2.1 (0.15 x 14 cores), on battery, or
  in Low Power Mode (`harness_common.py`, same rule as `../bench.py`). Never conclude from a provisional run.
- Every application run uses its own copy started by `agentic/run-dev.sh` (`KDL_INSTANCE`), with its own
  socket, log and settings file, and is stopped at the end.
- Projects are opened from a copy (opening writes a `.lock` file beside the project and may update caches).
- Run each scenario on the built-in display and, where the display matters (S6, S7), again on the external
  display; record which.
- Fixtures: `mlt_bench.py generate` builds MLT projects of any size from given media (LUT, de-squeeze, gain,
  dissolves); application projects of 30 / 200 / 1000 clips are generated the same way and opened in the
  editor (the editor imports MLT XML), or built through the automation server (`import`, `timeline_insert`).
  Real footage is passed at run time and never committed.

Status column: **runs today** = automated and executed on this Mac on 2026-12-04 under heavy load (load
average 70-300, all numbers provisional); **needs signposts** = needs a build with `-DKDENLIVE_PERF_SIGNPOSTS=ON`
and the calls of SIGNPOSTS.md; **needs Instruments access** = needs `sudo DevToolsSecurity -enable` once
(xctrace cannot record on this Mac today: "Error connecting to DTServiceHub").

## S1 Cold start to usable window

- Metric: seconds from exec (the kernel's process start time, so `run-dev.sh` is excluded and reported as
  `launcher_overhead`) to "automation socket answers" (`socket_ready`; `socket_ready_cold` / `_warm` when no
  `--warmup` launch is discarded). The main window is already shown when the server starts, so "window
  visible" is only recorded per run as `window_visible_at_socket`, not as a metric; the inner phases need the
  signposts `AppStartPreGui`, `InitGui`, `EventLoopStart`. Memory footprint after start.
- Instrument: `app_bench.py startup` (wall clock, 20 ms polling); signposts (POI channel); Instruments "App
  Launch" template for a profile.
- Target (excellent): warm launch <= 1.5 s to a usable window; first launch after reboot <= 3 s.
- Automation: `app_bench.py startup --build B --instance I --warmup 1 --repeat 5`.
- Status: **runs today**. Provisional (load 287-298): socket 9.1-10.2 s, window visible at the same moment
  (the automation server starts right after `pCore->initGUI()` returns, so both mark the end of GUI set-up).
  The welcome screen is disabled by `run-dev.sh` (`--no-welcome`). After the fix (2026-12-04, load ~57-62,
  provisional): exec to socket 10.16 s (discarded warm-up launch), then 8.44 and 8.02 s; `run-dev.sh` before
  exec 0.03-0.07 s.

## S2 Open a 200-clip project

- Metric: seconds from "open" to document loaded, every bin clip ready and the timeline populated; with
  signposts, `ProjectOpen`, `ProjectParse`, `TimelineBuild`, then the `ClipLoad` tail.
- Instrument: `app_bench.py open` (wall clock); signposts; Time Profiler for a profile.
- Target: 30-clip project <= 1.0 s, 200-clip project <= 2.0 s, 1000-clip project <= 5 s (warm file cache);
  no main-thread stall > 250 ms during the open.
- Automation: `app_bench.py open --build B --project COPY.kdenlive --repeat 3`; projects generated from the
  real clips.
- Status: **runs today** for the 10-clip real project (20 timeline items, 10 bin clips with 3D LUTs):
  provisional 1.09-1.18 s (load ~300). The 200-clip fixture still has to be generated.

## S3 Import 50 4K clips

- Metric: seconds from the import request to all 50 clips ready (producer loaded), to all bin thumbnails, and
  to all audio levels; per-clip `ClipLoad`, `BinThumbnail`, `AudioLevels` intervals; peak footprint.
- Instrument: automation `import` command plus polling `project` (bin clip `ready`); signposts.
- Target: clips usable (ready) <= 2 s for 50 clips; thumbnails <= 3 s; audio levels of 50 x 60 s clips <= 10 s
  (>= 300x realtime per clip); UI never stalls > 100 ms meanwhile (Animation Hitches / potential-hangs).
- Automation: scripted (`kdlctl import` with a list of paths, then poll); add to `app_bench.py` as `import`.
- Status: needs the 50-clip set (real clips are 1-90 s; synthetic UHD clips from `mlt_bench.py selftest`
  work too); otherwise runnable today without signposts for the "ready" milestone.

## S4 Scrub a 4K Long-GOP clip

- Metric: seek latency request -> frame shown (p50, p95, max), and the share of seeks abandoned while
  scrubbing; random seeks and a continuous 10 s scrub backwards and forwards.
- Instrument: signposts `Seek` (SIGNPOSTS.md section 2); MLT-level lower bound from `../bench.py --bench seek`
  (decoder only) and `mlt_bench.py` (pipeline); `kdlctl seek` for random seeks, `kdlctl drag` on the ruler for
  continuous scrubbing.
- Target: originals (UHD H.264 Long-GOP, GOP 12): p50 <= 60 ms, p95 <= 150 ms, none > 250 ms; 1080p
  ProRes proxy: p50 <= 10 ms, p95 <= 16.7 ms.
- Automation: scripted input via the automation server plus signposts; analysis with `signpost_log.py`.
- Status: **needs signposts**. The seek commands themselves run today.

## S5 Play a timeline with LUT + de-squeeze at full and half preview resolution

- Metric: rendered fps and real-time factor, dropped frames (`drop_count`, as `VideoWidget::droppedFrames()`
  reads it), presentation interval p95 / p99 and hitches (interval > 1.5 frames).
- Instruments: (a) MLT level, today: `mlt_bench.py run --engine libmlt --pace` drives the same MLT consumer
  settings as the monitor (`real_time=1`, `buffer=max(25,fps)`, `prefill=6`, `drop_max=fps/4`, `yuv422`,
  width/height/scale from the preview scaling) and paces presentation at the project frame rate, so MLT drops
  frames exactly as for the monitor; (b) application level: `qsg_timing.py run --script scripts/play-10s.json`
  plus signposts `FramePresent`; (c) Metal System Trace / Animation Hitches for the display side.
- Target: half-size preview: 0 dropped frames, presentation jitter p95 <= 4 ms; full UHD: <= 0.5 % dropped
  and never two in a row; MLT throughput >= 2x realtime at full and >= 2.5x at half resolution with
  `real_time=-N` (render headroom).
- Automation: `mlt_bench.py sweep` (threads x real_time x scale) on a generated project with the real LUTs
  and `--desqueeze 1.6`; application run through the automation server.
- Status: **runs today** at MLT level (synthetic UHD 23.976p clip, identity 33^3 LUT, half scale, paced: 6
  dropped of 96 frames, 2 hitches, interval p99 82 ms, under load ~225; numbers provisional). Application-level frame timing needs signposts.

## S6 Zoom and scroll a long timeline

- Metric: per-frame scene-graph render time of the timeline (`qt.scenegraph.time.renderer`), frames over one
  refresh period (8.33 ms built-in / 16.7 ms external), hitch-time ratio (ms/s), main-thread hangs; with
  signposts `TimelineFrame`, `WaveformPaint`, `TimelineThumbRequest`.
- Instrument: `qsg_timing.py run --script scripts/timeline-scroll-zoom.json` (30 horizontal pixel-scroll
  steps, 6 zoom-in and 6 zoom-out wheel steps with Ctrl through the automation server; checked visually on
  2026-12-04 with timeline screenshots before and after: Ctrl+wheel zooms in, pixel scroll moves the view); Animation Hitches.
- Target: GUI-thread frame work p50 <= 4 ms, p95 <= 8.3 ms, p99 <= 16.7 ms; hitch time <= 5 ms/s; no
  stall > 100 ms; 1000 clips: p95 <= 16.7 ms.
- Automation: scripted input (automation server) + Qt logging; signposts for attribution.
- Status: **runs today** on the 10-clip project: 135 renderer frames, p95 1 ms, max 9 ms, 2 frames over
  8.33 ms, hitch ratio 0.56 ms/s (load ~250, provisional). Long-timeline fixtures (200 / 1000 clips) to do.
  Note: Qt timings have 1 ms resolution, and synthetic wheel events are delivered faster than a trackpad
  would; repeat with real trackpad input (manual, with signposts) before trusting the hitch count.

## S7 Trim-drag a clip edge

- Metric: latency from pointer move to timeline repaint and to the monitor showing the new edge frame,
  during a 2 s drag; dropped repaints.
- Instrument: automation `drag` on the timeline with many steps (`steps=120`) plus `qsg_timing.py`;
  signposts `TimelineFrame` and `Seek` (the monitor follows the trim point).
- Target: repaint for every pointer event within one refresh period (8.33 ms), monitor frame of the trim point
  p95 <= 100 ms with proxies, <= 150 ms with UHD originals.
- Automation: scripted input; needs clip-edge coordinates from `kdlctl qml` / `items`.
- Status: input path runs today; edge coordinates and signposts to do.

## S8 Effect parameter change to frame shown

- Metric: latency from `AssetParameterModel::setParameter` to the first frame shown with the change
  (signpost `ParamToFrame`), while dragging a slider of a LUT / lift-gamma-gain effect, paused.
- Instrument: signposts; automation `effect_add` and `setprop` / `drag` on the parameter widget.
- Target: p50 <= 50 ms, p95 <= 100 ms at half preview resolution (refresh timer 10 ms + one frame render).
- Automation: scripted input plus signposts.
- Status: **needs signposts**.

## S9 Export 60 s to HEVC

- Metric: real-time factor (seconds of timeline per second of wall time), CPU time, energy (`powermetrics` or
  `proc_pid_rusage` energy), peak footprint; for the graded 4K project.
- Instrument: `melt` / `kdenlive_render` with the editor's render presets (`hevc_videotoolbox` 10-bit), wall
  clock and `/usr/bin/time -l`; encoder-only numbers from `../bench.py --bench export`.
- Target: `hevc_videotoolbox` 10-bit >= 2.0x realtime (60 s in <= 30 s); libx265 medium >= 0.5x.
- Automation: test executable (command line, no GUI); add an `export` sub-command to `mlt_bench.py` using
  `-consumer avformat:` with the preset's properties.
- Status: runnable today at MLT level with `melt` (preset properties to be copied from the editor's
  render profiles); application render dialog path needs the automation server.

## S10 Export 60 s to ProRes

- Metric and instrument as S9, with `prores_videotoolbox` 422 HQ and `prores_ks`.
- Target: `prores_videotoolbox` 422 HQ >= 2.5x realtime; files play back in QuickTime Player.
- Automation and status as S9.

## Instruments that apply to every scenario

- `xctrace_record.py record --template time|hitches|metal|alloc|poi --kdl-run-dir /tmp/kdl-<build>-<instance>`
  attaches to a running copy for a fixed time and exports tables to JSON (needs Instruments access).
- `xctrace_record.py sample --kdl-run-dir ...` uses `/usr/bin/sample` instead (works today, no special access).
- `signpost_log.py` summarises signposts from the unified log (works today).
- `qsg_timing.py parse` turns any log written with `qsg_timing.py env` into frame-time histograms.
