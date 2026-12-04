#!/bin/bash
# SPDX-FileCopyrightText: 2026 Kdenlive contributors
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
#
# Run benchmark/timelinemodelbenchmark on macOS and convert its CSV to the JSON of ../bench.py.
#   run_model_bench.sh BUILD_DIR CRAFT_ROOT OUT_PREFIX [WORKDIR]
# writes OUT_PREFIX.csv and OUT_PREFIX.json.
#
# Why the copy: on macOS the executable is an .app bundle and Kdenlive looks for MLT's modules and data inside
# the bundle (Contents/PlugIns/mlt, Contents/Resources/mlt), not in MLT_REPOSITORY / MLT_DATA. Run in place it
# prints 'mlt_repository_init: no plugins found in .../timelinemodelbenchmark.app/Contents/PlugIns/mlt' and
# crashes (exit 139). This script copies the bundle to WORKDIR (default: a new temporary directory; the build
# directory is not touched), links the Craft prefix's plugins/ and share/* into it the way
# agentic/dev/build.sh does for kdenlive.app, runs it with the offscreen platform and removes the copy.
set -u
BLD="${1:?usage: run_model_bench.sh BUILD_DIR CRAFT_ROOT OUT_PREFIX [WORKDIR]}"
CRAFT="${2:?CRAFT_ROOT (the KDE Craft prefix with plugins/mlt and share/mlt)}"
OUT="${3:?OUT_PREFIX}"
WORK="${4:-$(mktemp -d -t kdl-model-bench)}"
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$BLD/bin/timelinemodelbenchmark.app"
[ -d "$APP" ] || { echo "no $APP: configure with -DBUILD_TESTING=ON and build the target timelinemodelbenchmark" >&2; exit 2; }
[ -d "$CRAFT/plugins/mlt" ] || { echo "no $CRAFT/plugins/mlt: pass the Craft prefix" >&2; exit 2; }
mkdir -p "$WORK"
COPY="$WORK/timelinemodelbenchmark.app"
rm -rf "$COPY"
cp -R "$APP" "$COPY"
C="$COPY/Contents"
ln -sfn "$CRAFT/plugins" "$C/PlugIns"
mkdir -p "$C/Resources"
for d in "$CRAFT"/share/*; do ln -sfn "$d" "$C/Resources/${d##*/}"; done
[ -x "$CRAFT/bin/melt" ] && ln -sfn "$CRAFT/bin/melt" "$C/MacOS/melt"
LOAD="$(sysctl -n vm.loadavg | tr -d '{}' | xargs)"
echo "load average at start: $LOAD" >&2
start=$(date +%s)
QT_QPA_PLATFORM=offscreen LANG=en_US.UTF-8 "$C/MacOS/timelinemodelbenchmark" > "$OUT.csv" 2> "$OUT.log"
rc=$?
echo "timelinemodelbenchmark: exit $rc after $(( $(date +%s) - start )) s (stderr: $OUT.log)" >&2
rm -rf "$COPY"
rmdir "$WORK" 2>/dev/null
[ $rc -eq 0 ] || exit $rc
python3 "$HERE/model_bench_to_json.py" "$OUT.csv" -o "$OUT.json" --load-start "$LOAD"
