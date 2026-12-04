#!/bin/bash
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
#
#   agentic/dev/gradepreview/build.sh BUILD_DIR            configure + build the standalone grade preview bench
#   agentic/dev/gradepreview/build.sh BUILD_DIR run ARGS   ... then run it (see main.cpp for arguments)
# Uses the same scrubbed Craft environment as agentic/dev/build.sh.
set -u
BLD="${1:?build directory}"; shift
SRC="$(cd "$(dirname "$0")" && pwd)"
CRAFT="${KDL_CRAFT_ROOT:-$HOME/CraftRoot}"
mkdir -p "$BLD"; BLD="$(cd "$BLD" && pwd)"
SDK="$(/usr/bin/xcrun --sdk macosx --show-sdk-path)"
exec /usr/bin/env -i HOME="$HOME" USER="$USER" LOGNAME="$LOGNAME" TERM="${TERM:-xterm-256color}" LANG=en_US.UTF-8 \
  PATH="/usr/bin:/bin:/usr/sbin:/sbin" SDKROOT="$SDK" CRAFT_PYTHON_BIN="${CRAFT_PYTHON_BIN:-/opt/homebrew/bin/python3}" \
  SRC="$SRC" BLD="$BLD" CRAFT="$CRAFT" KDL_GRADE_PYTHON="${KDL_GRADE_PYTHON:-}" KDL_GRADE_CACHE="${KDL_GRADE_CACHE:-}" \
  /bin/bash --noprofile --norc -c '
    source "$CRAFT/craft/craftenv.sh" > /dev/null 2>&1
    [ -n "${KDEROOT:-}" ] || { echo "could not load the Craft environment from $CRAFT"; exit 2; }
    if [ ! -f "$BLD/build.ninja" ]; then
      cmake -S "$SRC" -B "$BLD" -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_PREFIX_PATH="$KDEROOT" \
        -DCMAKE_OSX_ARCHITECTURES=arm64 -DCMAKE_IGNORE_PREFIX_PATH=/opt/homebrew/ > "$BLD/configure.log" 2>&1 \
        || { tail -30 "$BLD/configure.log"; exit 1; }
    fi
    ninja -C "$BLD" > "$BLD/build.log" 2>&1 || { grep -E "error|FAILED" -A3 "$BLD/build.log" | head -40; exit 1; }
    echo "built $BLD/gradepreview"
    if [ "${1:-}" = run ]; then shift; exec "$BLD/gradepreview" "$@"; fi
  ' bash "$@"
