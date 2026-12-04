# Signposts: where to put intervals, and the code to add

`src/utils/perfsignpost.h` provides RAII and begin/end macros that emit `os_signpost` intervals on macOS and
compile to nothing elsewhere, or when the CMake option is off:

```
cmake -DKDENLIVE_PERF_SIGNPOSTS=ON ...      # default OFF; only has an effect on Apple platforms
```

The option adds `KDENLIVE_PERF_SIGNPOSTS` as a PUBLIC compile definition of `kdenliveLib` (top-level
`CMakeLists.txt` declares the option, `src/CMakeLists.txt` applies it), so the executable, tests and
benchmarks see the same setting. An instrumented build can be switched off at run time with
`KDENLIVE_PERF_SIGNPOSTS=0` to measure the cost of the instrumentation itself.

Nothing below has been added to the source yet. Each entry gives the place, the interval, and the code.
Line numbers are those of branch `mac/perf-harness` at commit 46de07121a (identical to upstream `master` for
every file listed except `src/main.cpp`, where the automation server adds 6 lines: `main` is at line 205 here
(204 upstream), `pCore->initGUI` at 607 (603), `app.exec()` at 610 (604)).

Reading the data:

- Instruments: template "Time Profiler" or "Animation Hitches" plus the instruments `os_signpost` and
  `Points of Interest` (`xctrace_record.py record --template poi ...`); intervals of the
  `PointsOfInterest` category show up in every template.
- Without Instruments (works today, verified on this Mac with a test program built against the header):
  `signpost_log.py --start '<time>'`, which reads `log show --signpost --style ndjson` and reports count,
  median, p95 and max per interval name.

Naming: interval names are short CamelCase string literals; format strings are literals too (os_signpost
requirement). Use `ID_FROM_INT` with a key both ends know (frame position, clip id), `ID_FROM_PTR` with an
object both ends see, or the `SCOPE` macros when the interval is one block.

Include once per file: `#include "utils/perfsignpost.h"`.

## 1. Frame presentation (monitor)

The path of one frame: MLT consumer thread `VideoWidget::on_frame_show` (rendered frames only) ->
queued to the `FrameRenderer` thread `FrameRenderer::showFrame` -> queued to the GUI thread
`VideoWidget::onFrameDisplayed` -> `quickWindow()->update()` -> render thread
`MetalVideoWidget::renderVideo` (connected to `QQuickWindow::beforeRenderPassRecording`, `src/monitor/monitor.cpp:153`).

| Where | What |
|---|---|
| `src/monitor/videowidget.cpp:1099` `VideoWidget::on_frame_show` | begin `FramePresent` keyed by position; event `FrameNotRendered` for frames MLT dropped |
| `src/monitor/videowidget.cpp:1005` `VideoWidget::onFrameDisplayed` | event `FrameQueuedToGui` (queue latency = this minus begin) |
| `src/monitor/metalvideowidget.mm:338` `MetalVideoWidget::renderVideo` | scope `MonitorRenderVideo`; end `FramePresent` |

```cpp
// videowidget.cpp, VideoWidget::on_frame_show (line 1099), after `auto frame = ...`
if (frame.is_valid() && frame.get_int("rendered")) {
    KDENLIVE_SIGNPOST_BEGIN_MSG(KDENLIVE_SIGNPOST_ID_FROM_INT(frame.get_position()), "FramePresent", "pos=%d", frame.get_position());
    ... existing code ...
} else if (frame.is_valid()) {
    KDENLIVE_SIGNPOST_EVENT_MSG("FrameNotRendered", "pos=%d drop_count=%d", frame.get_position(),
                                widget->consumer()->get_int("drop_count"));
}
// note: when tryAcquire() fails the frame is skipped too; emit KDENLIVE_SIGNPOST_EVENT("FrameSkippedBusy") in that branch

// videowidget.cpp, VideoWidget::onFrameDisplayed (line 1005), first line
KDENLIVE_SIGNPOST_EVENT_MSG("FrameQueuedToGui", "pos=%d", frame.get_position());

// metalvideowidget.mm, MetalVideoWidget::renderVideo (line 338)
void MetalVideoWidget::renderVideo()
{
    KDENLIVE_SIGNPOST_SCOPE("MonitorRenderVideo");
    m_mutex.lock();
    if (m_sharedFrame.is_valid()) {
        m_renderer->render(...);
        KDENLIVE_SIGNPOST_END_MSG(KDENLIVE_SIGNPOST_ID_FROM_INT(m_sharedFrame.get_position()), "FramePresent", "shown");
    }
    ...
```

`FramePresent` then measures consumer-to-render-pass latency per frame; the spacing of its end points is the
presentation cadence (jitter = deviation from 41.7 ms at 23.976 fps). A frame rendered twice (a repaint
without a new frame) ends an interval that is already closed; os_signpost ignores an unmatched end.

## 2. Seek to first frame (scrub latency)

| Where | What |
|---|---|
| `src/monitor/monitor.cpp:1694` `Monitor::slotSeek(int pos)` | event `SeekRequested` (UI entry point) |
| `src/monitor/videowidget.cpp:352` `VideoWidget::requestSeek(int position, bool)` | begin `Seek` keyed by position |
| `src/monitor/metalvideowidget.mm:338` `MetalVideoWidget::renderVideo` | end `Seek` for the frame shown |

```cpp
// videowidget.cpp, VideoWidget::requestSeek (line 352), first line
KDENLIVE_SIGNPOST_BEGIN_MSG(KDENLIVE_SIGNPOST_ID_FROM_INT(position), "Seek", "pos=%d speed=%f", position, m_producer->get_speed());

// metalvideowidget.mm, in renderVideo next to the FramePresent end
KDENLIVE_SIGNPOST_END(KDENLIVE_SIGNPOST_ID_FROM_INT(m_sharedFrame.get_position()), "Seek");
```

While scrubbing, seeks that are overtaken by newer ones never end; `signpost_log.py` reports them as
`unmatched` (that count is itself the number of abandoned seeks). Scenario S4 compares the request rate with
the number of `Seek` intervals that end.

## 3. Timeline repaint

The timeline is a `QQuickWidget` (`src/timeline2/view/timelinewidget.cpp:39`). Hot spots identified in the
research notes are the `QQuickPaintedItem`s, which rasterise on the CPU into a QImage in Qt 6:

| Where | What |
|---|---|
| `src/timeline2/view/timelinewidget.cpp:39` constructor | connect `beforeRendering` / `afterRendering` of `quickWindow()` to a `TimelineFrame` interval |
| `src/timeline2/view/qml/timelinewaveform.cpp:164` `TimelineWaveform::paint` | scope `WaveformPaint` with width and whether peaks were recomputed |
| `src/timeline2/view/qml/timelinetriangle.cpp:18`, `timelineplayhead.cpp:18` | scope `TrianglePaint`, `PlayheadPaint` |
| `src/timeline2/view/qmltypes/thumbnailprovider.cpp:35` `ThumbnailProvider::requestImage` | scope `TimelineThumbRequest` |
| `src/timeline2/view/timelinecontroller.cpp:502` `TimelineController::setScrollPos` | event `TimelineScroll` (input marker) |

```cpp
// timelinewidget.cpp, end of the constructor (the quick window exists once the widget is constructed)
#if KDENLIVE_PERF_SIGNPOSTS_ACTIVE
connect(quickWindow(), &QQuickWindow::beforeRendering, this, [this]() {
    KDENLIVE_SIGNPOST_BEGIN(KDENLIVE_SIGNPOST_ID_FROM_PTR(this), "TimelineFrame");
}, Qt::DirectConnection);
connect(quickWindow(), &QQuickWindow::afterRendering, this, [this]() {
    KDENLIVE_SIGNPOST_END(KDENLIVE_SIGNPOST_ID_FROM_PTR(this), "TimelineFrame");
}, Qt::DirectConnection);
#endif

// timelinewaveform.cpp, TimelineWaveform::paint (line 164), first line
KDENLIVE_SIGNPOST_SCOPE_MSG("WaveformPaint", "w=%d recompute=%d", int(width()), int(m_needRecompute));
```

`TimelineFrame` covers the scene-graph render of the timeline only; the polish / sync work on the GUI thread
is visible as `qt.scenegraph.time.renderer` lines (`qsg_timing.py`) and as the main-thread samples in Time
Profiler.

## 4. Thumbnail and waveform generation

| Where | What |
|---|---|
| `src/jobs/cachetask.cpp:118` `CacheTask::run` | POI-free scope `ThumbnailCacheTask` (clip id) |
| `src/jobs/cliploadtask.cpp:223` `ClipLoadTask::generateThumbnail` | scope `BinThumbnail` |
| `src/jobs/audiolevels/audiolevelstask.cpp:109` `AudioLevelsTask::run` | scope `AudioLevels` (clip id, and frames processed in the end message) |
| `src/utils/thumbnailcache.cpp:217` `ThumbnailCache::storeThumbnail` | event `ThumbStored` |
| `src/jobs/proxytask.cpp:43` `ProxyTask::run` | scope `ProxyTask` |

```cpp
// cachetask.cpp, CacheTask::run (line 118), first line (before AbstractTaskDone so it covers the whole task)
KDENLIVE_SIGNPOST_SCOPE_MSG("ThumbnailCacheTask", "clip=%d", m_owner.itemId);

// audiolevelstask.cpp, AudioLevelsTask::run (line 109)
KDENLIVE_SIGNPOST_SCOPE_MSG("AudioLevels", "clip=%d", m_owner.itemId);
```

## 5. Clip load

| Where | What |
|---|---|
| `src/jobs/cliploadtask.cpp:301` `ClipLoadTask::run` | scope `ClipLoad` (clip id); the end of the scope is "producer ready" |

```cpp
// cliploadtask.cpp, ClipLoadTask::run (line 301), first line
KDENLIVE_SIGNPOST_SCOPE_MSG("ClipLoad", "clip=%d", m_owner.itemId);
```

Import of N clips (scenario S3) = first `ClipLoad` begin to last `ClipLoad` / `BinThumbnail` / `AudioLevels`
end; the per-clip intervals show the parallelism of the task pool (`m_taskPool` of at most 4 threads).

## 6. Start-up and project open phases (Points of Interest channel)

| Where | Interval |
|---|---|
| `src/main.cpp:205` `main` (first statement) to `src/main.cpp:607` `pCore->initGUI(...)` (upstream 204 / 603) | `AppStartPreGui` (QApplication, KAboutData, `Core::build`) |
| `src/core.cpp:385` `Core::initGUI` | `InitGui` (MainWindow construction, `m_mainWindow->init()` at line 439, layout restore) |
| `src/main.cpp:610` just before `app.exec()` (upstream 604) | event `EventLoopStart` |
| `src/project/projectmanager.cpp:815` `ProjectManager::openFile` | begin `ProjectOpen` (keyed by the ProjectManager pointer) |
| `src/project/projectmanager.cpp:938` `KdenliveDoc::Open(...)` in `doOpenFile` | scope `ProjectParse` around the call |
| `src/project/projectmanager.cpp:1046` `pCore->bin()->setDocument(doc)` | scope `BinSetDocument` |
| `src/project/projectmanager.cpp:1065` `updateTimeline(...)` | scope `TimelineBuild` (inside it, `constructTimelineFromTractor` at line 1774) |
| `src/project/projectmanager.cpp:1108` `openTimeline(...)` per sequence | scope `OpenSequence` |
| `src/project/projectmanager.cpp:1195` `Q_EMIT pCore->loadingMessageHide()` at the end of `doOpenFile` | end `ProjectOpen` |

```cpp
// projectmanager.cpp, ProjectManager::openFile (line 815), first line
KDENLIVE_SIGNPOST_POI_BEGIN_MSG(KDENLIVE_SIGNPOST_ID_FROM_PTR(this), "ProjectOpen", "%{public}s", qPrintable(url.fileName()));
// ... and on every early return of openFile / doOpenFile:
KDENLIVE_SIGNPOST_POI_END_MSG(KDENLIVE_SIGNPOST_ID_FROM_PTR(this), "ProjectOpen", "aborted");

// projectmanager.cpp, doOpenFile line 1065
{
    KDENLIVE_SIGNPOST_POI_SCOPE("TimelineBuild");
    timelineResult = updateTimeline(...);   // keep the existing statement, declared outside the block
}

// projectmanager.cpp, doOpenFile line 1195, before Q_EMIT pCore->loadingMessageHide();
KDENLIVE_SIGNPOST_POI_END(KDENLIVE_SIGNPOST_ID_FROM_PTR(this), "ProjectOpen");
```

`ProjectOpen` ends when the document model is built; clips still load afterwards (`ClipLoad` intervals), and
`app_bench.py open` waits for every bin clip to be ready, so both numbers are reported.

Measured today without signposts (wall clock through the automation server; see SCENARIOS.md S1/S2): the
automation server starts after `pCore->initGUI()` returns (`src/main.cpp`, just before `app.exec()`), so
"socket answers" and "main window visible" coincide; that is also the end of `InitGui`.

## 7. Effect parameter change to frame shown

The edit path: `AssetParameterModel::setParameter(const QString &, const QString &, bool, QModelIndex, bool)`
(`src/assets/model/assetparametermodel.cpp:669`) -> `Q_EMIT dataChanged / modelChanged` (lines 706-717) -> the
owner refreshes the monitor (`Monitor::refreshMonitor`, `src/monitor/monitor.cpp:1882`) -> `VideoWidget::requestRefresh`
(10 ms timer) -> consumer renders -> `renderVideo`.

A parameter change does not know which frame will carry it, so key the interval with a process-wide counter
and end it at the next frame shown:

```cpp
// a small helper, e.g. at the end of perfsignpost.h users' .cpp, or in utils/perfsignpost.cpp if one is added
namespace KdenlivePerf { inline std::atomic<std::uint64_t> pendingParamChange{0}; }

// assetparametermodel.cpp, setParameter (line 669), first line
#if KDENLIVE_PERF_SIGNPOSTS_ACTIVE
{
    const std::uint64_t key = ++KdenlivePerf::pendingParamChange;
    KDENLIVE_SIGNPOST_BEGIN_MSG(KDENLIVE_SIGNPOST_ID_FROM_INT(key), "ParamToFrame", "%{public}s", qPrintable(name));
}
#endif

// metalvideowidget.mm, renderVideo, after m_renderer->render(...)
#if KDENLIVE_PERF_SIGNPOSTS_ACTIVE
if (const std::uint64_t key = KdenlivePerf::pendingParamChange.exchange(0)) {
    KDENLIVE_SIGNPOST_END(KDENLIVE_SIGNPOST_ID_FROM_INT(key), "ParamToFrame");
}
#endif
```

Intermediate changes while dragging a slider are superseded (their intervals stay unmatched); the interval
that ends is "last edit to first frame that can show it". It over-reports when a frame already in flight is
shown first; compare its p50 with the monitor refresh timer (10 ms) plus one frame render.

## 8. Export (render)

Rendering runs in the separate `kdenlive_render` process (or melt); measure it with `mlt_bench.py` style wall
clock and `/usr/bin/time -l`, not with signposts. A POI event in
`RenderWidget::startRendering` (`src/dialogs/renderwidget.cpp:1224`) and when the job finishes is enough to correlate it with the GUI in a trace.
