/*
    SPDX-FileCopyrightText: 2026 Kdenlive contributors
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

#pragma once

/** @file perfsignpost.h
    @brief Performance instrumentation points (os_signpost on macOS, nothing elsewhere).

    Everything in this header compiles to nothing unless the CMake option
    KDENLIVE_PERF_SIGNPOSTS is ON (default OFF) and the target is an Apple platform.
    When it is ON, intervals and events are emitted with os_signpost(3) and can be read
    with Instruments (os_signpost and Points of Interest instruments), with
    `xctrace export`, or without Instruments through `log show --signpost`
    (see benchmark/mac/app/SIGNPOSTS.md and benchmark/mac/app/signpost_log.py).

    Two channels, both in the subsystem "org.kde.kdenlive.perf":
      - KDENLIVE_SIGNPOST_*      category "perf": fine-grained work (a frame, a repaint, one thumbnail)
      - KDENLIVE_SIGNPOST_POI_*  category "PointsOfInterest": coarse phases (start-up, project open, export);
                                 these are shown by default in the Points of Interest track of every template

    Rules imposed by os_signpost:
      - the name and the format string must be string literals;
      - an interval is matched by (channel, name, id): begin and end must use the same three, on any thread;
      - format arguments are evaluated only when signposts are enabled; guard anything expensive that is
        computed outside the macro with KDENLIVE_SIGNPOST_ENABLED().

    The scope macros declare local variables: use them as a statement of their own inside a block, like a
    QMutexLocker, never as the unbraced body of an if/for.

    @code
    void CacheTask::run()
    {
        KDENLIVE_SIGNPOST_SCOPE_MSG("ThumbnailCacheTask", "clip=%d", m_owner.itemId);
        ...
    } // interval ends here, on every return path

    // interval that starts and ends in different functions (or threads)
    KDENLIVE_SIGNPOST_BEGIN_MSG(KDENLIVE_SIGNPOST_ID_FROM_INT(pos), "Seek", "pos=%d", pos);
    ...
    KDENLIVE_SIGNPOST_END_MSG(KDENLIVE_SIGNPOST_ID_FROM_INT(pos), "Seek", "shown");

    KDENLIVE_SIGNPOST_EVENT_MSG("FrameDropped", "count=%d", dropped);
    @endcode

    Setting the environment variable KDENLIVE_PERF_SIGNPOSTS=0 switches an instrumented build off at run
    time (for measuring the overhead of the instrumentation itself).
*/

#if defined(KDENLIVE_PERF_SIGNPOSTS) && defined(__APPLE__)

#include <cstdint>
#include <cstdlib>
#include <os/log.h>
#include <os/signpost.h>
#include <utility>

namespace KdenlivePerf {

using SignpostId = os_signpost_id_t;

namespace detail {

inline bool runtimeEnabled()
{
    static const bool enabled = []() {
        const char *value = std::getenv("KDENLIVE_PERF_SIGNPOSTS");
        return !(value != nullptr && value[0] == '0' && value[1] == '\0');
    }();
    return enabled;
}

template <typename EndFunction> class ScopeGuard
{
public:
    explicit ScopeGuard(EndFunction end)
        : m_end(std::move(end))
    {
    }
    ScopeGuard(ScopeGuard &&other) noexcept
        : m_end(std::move(other.m_end))
        , m_armed(other.m_armed)
    {
        other.m_armed = false;
    }
    ScopeGuard(const ScopeGuard &) = delete;
    ScopeGuard &operator=(const ScopeGuard &) = delete;
    ScopeGuard &operator=(ScopeGuard &&) = delete;
    ~ScopeGuard()
    {
        if (m_armed) {
            m_end();
        }
    }

private:
    EndFunction m_end;
    bool m_armed{true};
};

template <typename EndFunction> ScopeGuard<EndFunction> makeScopeGuard(EndFunction end)
{
    return ScopeGuard<EndFunction>(std::move(end));
}

} // namespace detail

/** @brief Log handle of the fine-grained channel (category "perf"). */
inline os_log_t log()
{
    static const os_log_t handle = detail::runtimeEnabled() ? os_log_create("org.kde.kdenlive.perf", "perf") : OS_LOG_DISABLED;
    return handle;
}

/** @brief Log handle of the coarse channel (category "PointsOfInterest"). */
inline os_log_t poiLog()
{
    static const os_log_t handle =
        detail::runtimeEnabled() ? os_log_create("org.kde.kdenlive.perf", OS_LOG_CATEGORY_POINTS_OF_INTEREST) : OS_LOG_DISABLED;
    return handle;
}

/** @brief A new id, unique in this process. */
inline SignpostId newId()
{
    return os_signpost_id_generate(log());
}

/** @brief An id derived from an object address: the same object gives the same id on every thread. */
inline SignpostId idFromPointer(const void *pointer)
{
    return os_signpost_id_make_with_pointer(log(), pointer);
}

/** @brief An id derived from an integer key (a frame position, a clip id, a job number). */
inline SignpostId idFromInt(std::uint64_t key)
{
    // 0 and ~0 are reserved (OS_SIGNPOST_ID_NULL, OS_SIGNPOST_ID_INVALID); keep every other key distinct.
    const SignpostId id = static_cast<SignpostId>(key) + 1;
    return (id == OS_SIGNPOST_ID_NULL || id == OS_SIGNPOST_ID_INVALID) ? static_cast<SignpostId>(2) : id;
}

} // namespace KdenlivePerf

#define KDENLIVE_PERF_SIGNPOSTS_ACTIVE 1

#define KDENLIVE_PERF_CONCAT_IMPL(a, b) a##b
#define KDENLIVE_PERF_CONCAT(a, b) KDENLIVE_PERF_CONCAT_IMPL(a, b)
#define KDENLIVE_PERF_LOCAL(prefix) KDENLIVE_PERF_CONCAT(prefix, __LINE__)

#define KDENLIVE_PERF_SCOPE_IMPL(logHandle, name, ...)                                                                                                         \
    const os_log_t KDENLIVE_PERF_LOCAL(kdenlivePerfLog_) = (logHandle);                                                                                        \
    const os_signpost_id_t KDENLIVE_PERF_LOCAL(kdenlivePerfId_) = os_signpost_id_generate(KDENLIVE_PERF_LOCAL(kdenlivePerfLog_));                              \
    os_signpost_interval_begin(KDENLIVE_PERF_LOCAL(kdenlivePerfLog_), KDENLIVE_PERF_LOCAL(kdenlivePerfId_), name, __VA_ARGS__);                                \
    const auto KDENLIVE_PERF_LOCAL(kdenlivePerfGuard_) =                                                                                                       \
        ::KdenlivePerf::detail::makeScopeGuard([KDENLIVE_PERF_LOCAL(kdenlivePerfLog_), KDENLIVE_PERF_LOCAL(kdenlivePerfId_)]() {                               \
            os_signpost_interval_end(KDENLIVE_PERF_LOCAL(kdenlivePerfLog_), KDENLIVE_PERF_LOCAL(kdenlivePerfId_), name, "");                                   \
        })

/** True when signposts are compiled in and currently enabled for the fine-grained channel. */
#define KDENLIVE_SIGNPOST_ENABLED() (os_signpost_enabled(::KdenlivePerf::log()))

#define KDENLIVE_SIGNPOST_ID_NEW() (::KdenlivePerf::newId())
#define KDENLIVE_SIGNPOST_ID_FROM_PTR(pointer) (::KdenlivePerf::idFromPointer(pointer))
#define KDENLIVE_SIGNPOST_ID_FROM_INT(key) (::KdenlivePerf::idFromInt(static_cast<std::uint64_t>(key)))

// Fine-grained channel
#define KDENLIVE_SIGNPOST_SCOPE(name) KDENLIVE_PERF_SCOPE_IMPL(::KdenlivePerf::log(), name, "")
#define KDENLIVE_SIGNPOST_SCOPE_MSG(name, ...) KDENLIVE_PERF_SCOPE_IMPL(::KdenlivePerf::log(), name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_BEGIN(id, name) os_signpost_interval_begin(::KdenlivePerf::log(), (id), name, "")
#define KDENLIVE_SIGNPOST_BEGIN_MSG(id, name, ...) os_signpost_interval_begin(::KdenlivePerf::log(), (id), name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_END(id, name) os_signpost_interval_end(::KdenlivePerf::log(), (id), name, "")
#define KDENLIVE_SIGNPOST_END_MSG(id, name, ...) os_signpost_interval_end(::KdenlivePerf::log(), (id), name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_EVENT(name) os_signpost_event_emit(::KdenlivePerf::log(), OS_SIGNPOST_ID_EXCLUSIVE, name, "")
#define KDENLIVE_SIGNPOST_EVENT_MSG(name, ...) os_signpost_event_emit(::KdenlivePerf::log(), OS_SIGNPOST_ID_EXCLUSIVE, name, __VA_ARGS__)

// Coarse channel (Points of Interest)
#define KDENLIVE_SIGNPOST_POI_SCOPE(name) KDENLIVE_PERF_SCOPE_IMPL(::KdenlivePerf::poiLog(), name, "")
#define KDENLIVE_SIGNPOST_POI_SCOPE_MSG(name, ...) KDENLIVE_PERF_SCOPE_IMPL(::KdenlivePerf::poiLog(), name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_POI_BEGIN(id, name) os_signpost_interval_begin(::KdenlivePerf::poiLog(), (id), name, "")
#define KDENLIVE_SIGNPOST_POI_BEGIN_MSG(id, name, ...) os_signpost_interval_begin(::KdenlivePerf::poiLog(), (id), name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_POI_END(id, name) os_signpost_interval_end(::KdenlivePerf::poiLog(), (id), name, "")
#define KDENLIVE_SIGNPOST_POI_END_MSG(id, name, ...) os_signpost_interval_end(::KdenlivePerf::poiLog(), (id), name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_POI_EVENT(name) os_signpost_event_emit(::KdenlivePerf::poiLog(), OS_SIGNPOST_ID_EXCLUSIVE, name, "")
#define KDENLIVE_SIGNPOST_POI_EVENT_MSG(name, ...) os_signpost_event_emit(::KdenlivePerf::poiLog(), OS_SIGNPOST_ID_EXCLUSIVE, name, __VA_ARGS__)

#else // signposts compiled out

#include <cstdint>

namespace KdenlivePerf {

using SignpostId = std::uint64_t;

namespace detail {
// Swallows the arguments of a compiled-out macro so that variables used only for instrumentation do not
// trigger unused-variable warnings. It is only ever named inside `if (false)`, so nothing is evaluated.
template <typename... Arguments> inline void unused(const Arguments &...) {}
} // namespace detail

} // namespace KdenlivePerf

#define KDENLIVE_PERF_SIGNPOSTS_ACTIVE 0

#define KDENLIVE_PERF_NOOP(...)                                                                                                                                \
    do {                                                                                                                                                       \
        if (false) {                                                                                                                                           \
            ::KdenlivePerf::detail::unused(__VA_ARGS__);                                                                                                       \
        }                                                                                                                                                      \
    } while (false)

#define KDENLIVE_SIGNPOST_ENABLED() (false)

#define KDENLIVE_SIGNPOST_ID_NEW() (static_cast<::KdenlivePerf::SignpostId>(0))
#define KDENLIVE_SIGNPOST_ID_FROM_PTR(pointer) (static_cast<::KdenlivePerf::SignpostId>(0))
#define KDENLIVE_SIGNPOST_ID_FROM_INT(key) (static_cast<::KdenlivePerf::SignpostId>(0))

#define KDENLIVE_SIGNPOST_SCOPE(name) KDENLIVE_PERF_NOOP(name)
#define KDENLIVE_SIGNPOST_SCOPE_MSG(name, ...) KDENLIVE_PERF_NOOP(name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_BEGIN(id, name) KDENLIVE_PERF_NOOP(id, name)
#define KDENLIVE_SIGNPOST_BEGIN_MSG(id, name, ...) KDENLIVE_PERF_NOOP(id, name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_END(id, name) KDENLIVE_PERF_NOOP(id, name)
#define KDENLIVE_SIGNPOST_END_MSG(id, name, ...) KDENLIVE_PERF_NOOP(id, name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_EVENT(name) KDENLIVE_PERF_NOOP(name)
#define KDENLIVE_SIGNPOST_EVENT_MSG(name, ...) KDENLIVE_PERF_NOOP(name, __VA_ARGS__)

#define KDENLIVE_SIGNPOST_POI_SCOPE(name) KDENLIVE_PERF_NOOP(name)
#define KDENLIVE_SIGNPOST_POI_SCOPE_MSG(name, ...) KDENLIVE_PERF_NOOP(name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_POI_BEGIN(id, name) KDENLIVE_PERF_NOOP(id, name)
#define KDENLIVE_SIGNPOST_POI_BEGIN_MSG(id, name, ...) KDENLIVE_PERF_NOOP(id, name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_POI_END(id, name) KDENLIVE_PERF_NOOP(id, name)
#define KDENLIVE_SIGNPOST_POI_END_MSG(id, name, ...) KDENLIVE_PERF_NOOP(id, name, __VA_ARGS__)
#define KDENLIVE_SIGNPOST_POI_EVENT(name) KDENLIVE_PERF_NOOP(name)
#define KDENLIVE_SIGNPOST_POI_EVENT_MSG(name, ...) KDENLIVE_PERF_NOOP(name, __VA_ARGS__)

#endif
