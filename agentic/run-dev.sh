#!/bin/bash
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
#
# Start / stop a development build of the application with the automation server enabled.
#   KDL_BUILD=/path/to/build-dir agentic/run-dev.sh start [extra kdenlive arguments]
#   KDL_BUILD=/path/to/build-dir agentic/run-dev.sh stop | status | restart | front | env
# State lives in /tmp/kdl-<build dir name>[-<KDL_INSTANCE>]/ (pid, logs); the socket is the same path with .sock appended.
# Use agentic/kdlctl.py --socket <socket> ... (or export KDENLIVE_AUTOMATION_SOCKET) to drive the app.
set -u
BLD="${KDL_BUILD:?set KDL_BUILD to the CMake build directory}"
# KDL_INSTANCE gives one build several independent copies (own socket, log and settings file), e.g. for parallel test agents
NAME="$(basename "$BLD")${KDL_INSTANCE:+-$KDL_INSTANCE}"
SOCK="/tmp/kdl-$NAME.sock"
RUN="/tmp/kdl-$NAME"
APP="$BLD/bin/kdenlive.app/Contents/MacOS/kdenlive"
CONFIG="${KDL_CONFIG:-kdenlive-fork${KDL_INSTANCE:+-$KDL_INSTANCE}rc}"
mkdir -p "$RUN"

running() { [ -f "$RUN/pid" ] && kill -0 "$(cat "$RUN/pid")" 2>/dev/null; }

case "${1:-}" in
start)
    shift
    if running; then echo "already running: pid $(cat "$RUN/pid") socket $SOCK"; exit 0; fi
    [ -x "$APP" ] || { echo "no executable at $APP"; exit 1; }
    rm -f "$SOCK"
    LOG="$RUN/app-$(date +%Y%m%d-%H%M%S).log"
    ln -sfn "$LOG" "$RUN/app.log"
    HERE="$(cd "$(dirname "$0")" && pwd)"   # before cd /: $0 may be a relative path
    cd / || exit 1
    # no wrapper subshell: $! must be the application itself, and nothing may keep our stdout open
    # the colour engine for grade.set (tools_grade.cpp bakes LUTs with agentic/autoedit/colorsci.py)
    # a named instance keeps its own conversation (a fresh instance never shows lines of another one)
    [ -n "${KDL_INSTANCE:-}" ] && export KDENLIVE_CHAT_STORE="${KDENLIVE_CHAT_STORE:-$RUN/chat}"
    export KDL_AUTOEDIT_DIR="${KDL_AUTOEDIT_DIR:-$HERE/autoedit}"
    # Every instance started here is a development / test instance: it never writes export jobs, deliverables, trash,
    # pictures, pre-renders or scratch into the filmmaker's own folders (Application Support, ~/Movies, the Trash,
    # ~/Library/Caches, ~/Downloads). Roots the caller did not set go under the run folder (KDL_TEST_ROOTS=DIR moves
    # them; KDL_REAL_ROOTS=1 keeps the real folders, for a developer who means it). Checked by tooltests/testroots.py.
    if [ "${KDL_REAL_ROOTS:-0}" != "1" ]; then
        TR="${KDL_TEST_ROOTS:-$RUN/roots}"
        export KDL_EXPORT_JOBS="${KDL_EXPORT_JOBS:-$TR/exportjobs}" KDL_EXPORT_ROOT="${KDL_EXPORT_ROOT:-$TR/movies}" \
               KDL_EXPORT_WORK="${KDL_EXPORT_WORK:-$TR/exportwork}" KDL_TRASH_DIR="${KDL_TRASH_DIR:-$TR/trash}" \
               KDL_PICTURES="${KDL_PICTURES:-$TR/pictures}" KDL_PRERENDER="${KDL_PRERENDER:-$TR/prerender}" \
               KDL_FILTER_CACHE="${KDL_FILTER_CACHE:-$TR/filterfiles}" KDL_SCRUB_CACHE="${KDL_SCRUB_CACHE:-$TR/scrub}" \
               KDL_STEADY_CACHE="${KDL_STEADY_CACHE:-$TR/steady}" KDL_DOWNLOADS="${KDL_DOWNLOADS:-$TR/downloads}" \
               KDL_EXPORT_NO_OPEN="${KDL_EXPORT_NO_OPEN:-$TR/opened.txt}"
        mkdir -p "$KDL_EXPORT_JOBS" "$KDL_EXPORT_ROOT" "$KDL_EXPORT_WORK" "$KDL_TRASH_DIR" "$KDL_PICTURES" "$KDL_PRERENDER" \
                 "$KDL_FILTER_CACHE" "$KDL_SCRUB_CACHE" "$KDL_STEADY_CACHE" "$KDL_DOWNLOADS"
        # The whole profile is isolated too: macOS resolves ~/Library (Application Support: conversations, films,
        # task board, film memory, traces, backups; Preferences; Caches) and ~/Movies through CFFIXED_USER_HOME, so a
        # test instance never reads or writes the filmmaker's stores, whichever store a future feature adds.
        # KDL_PROFILE_HOME=DIR picks the folder (an empty one = a true first run). The settings file named by
        # --config stays where tests seed it (~/Library/Preferences/kdenlive-fork-*rc, never the real kdenliverc).
        export CFFIXED_USER_HOME="${KDL_PROFILE_HOME:-$TR/home}"
        mkdir -p "$CFFIXED_USER_HOME/Library/Preferences" "$CFFIXED_USER_HOME/Library/Application Support" \
                 "$CFFIXED_USER_HOME/Library/Caches" "$CFFIXED_USER_HOME/Movies"
        case "$CONFIG" in /*) ;; *) CONFIG="$HOME/Library/Preferences/$CONFIG" ;; esac
        [ "$(basename "$CONFIG")" = "kdenliverc" ] && [ "$(dirname "$CONFIG")" = "$HOME/Library/Preferences" ] \
            && { echo "refusing: a test instance may not use the filmmaker's own settings file"; exit 1; }
    fi
    [ -n "${KDL_GRADE_PYTHON:-}" ] || { [ -x "$HERE/../../_venv/bin/python" ] && export KDL_GRADE_PYTHON="$(cd "$HERE/../../_venv/bin" && pwd)/python"; }
    # a hidden instance is never activated, so its window would keep a small default size: give it the size of a
    # maximised window on the built-in display (override with KDL_WINDOW_SIZE=WxH)
    [ "${KDL_VISIBLE:-0}" = "1" ] || export KDL_WINDOW_SIZE="${KDL_WINDOW_SIZE:-1720x1080}"
    LANG=en_US.UTF-8 KDENLIVE_AUTOMATION_SOCKET="$SOCK" nohup "$APP" --no-welcome --config "$CONFIG" "$@" > "$LOG" 2>&1 < /dev/null &
    echo $! > "$RUN/pid"
    # Test instances stay out of sight: the filmmaker works on this machine while agents run many instances. Unless
    # KDL_VISIBLE=1, the application is hidden (as with Cmd+H) as soon as the window server knows it, and again while it
    # starts up (Qt brings a freshly launched application to the front). In-process screenshots and synthetic input do
    # not need the window on screen; "front" shows it again.
    if [ "${KDL_VISIBLE:-0}" != "1" ]; then
        ( hp="$(cat "$RUN/pid")"; n=0
          while [ $n -lt 80 ] && kill -0 "$hp" 2>/dev/null; do
              osascript -e "tell application \"System Events\" to set visible of (first process whose unix id is $hp) to false" > /dev/null 2>&1
              [ -S "$SOCK" ] && n=$((n + 12))
              n=$((n + 1)); /bin/sleep 0.3
          done ) > /dev/null 2>&1 < /dev/null &
    fi
    # keep the system from idle-sleeping while the app is alive (the display may still sleep)
    ( nohup caffeinate -i -w "$(cat "$RUN/pid")" > /dev/null 2>&1 & )
    for _ in $(seq 1 120); do
        [ -S "$SOCK" ] && break
        running || { echo "application exited during start-up; last log lines:"; tail -25 "$LOG"; exit 1; }
        /bin/sleep 0.5
    done
    [ -S "$SOCK" ] || { echo "automation socket did not appear within 60 s (log: $LOG)"; exit 1; }
    echo "started: pid $(cat "$RUN/pid") socket $SOCK log $LOG"
    ;;
stop)
    if running; then
        pid="$(cat "$RUN/pid")"
        python3 "$(dirname "$0")/kdlctl.py" --socket "$SOCK" quit force=true > /dev/null 2>&1
        for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; /bin/sleep 0.25; done
        kill -0 "$pid" 2>/dev/null && kill "$pid" 2>/dev/null
        /bin/sleep 0.5
        kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null
        echo "stopped pid $pid"
    else
        echo "not running"
    fi
    rm -f "$RUN/pid" "$SOCK"
    ;;
restart)
    shift
    "$0" stop
    "$0" start "$@"
    ;;
status)
    if running; then
        echo "running: pid $(cat "$RUN/pid") socket $SOCK log $(readlink "$RUN/app.log")"
        ps -o pid,rss,%cpu,etime -p "$(cat "$RUN/pid")" | tail -1
    else
        echo "not running"
        ls -t "$HOME/Library/Logs/DiagnosticReports" 2>/dev/null | grep -i kdenlive | head -3
    fi
    ;;
front)
    running && osascript -e "tell application \"System Events\" to set frontmost of (first process whose unix id is $(cat "$RUN/pid")) to true"
    ;;
env)
    echo "export KDENLIVE_AUTOMATION_SOCKET=$SOCK"
    ;;
*)
    sed -n '4,10p' "$0"
    exit 2
    ;;
esac
