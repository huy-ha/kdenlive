#!/bin/bash
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
#
# Build the native exporter (gradeexport: VideoToolbox decode -> Metal -> VideoToolbox HEVC Main10) into OUTDIR.
#
#   agentic/autoedit/native/build.sh OUTDIR
#
# Writes OUTDIR/gradeexport and OUTDIR/Kernels.metal (compiled by the tool at start), and OUTDIR/voiceisolate (Apple's
# on-device voice isolation for the sound of a take: soundclean.py finds it like fastexport.py finds gradeexport). Rebuilds only when a source is
# newer than the binary. Without a Swift toolchain it prints one clear line and exits 0: fastexport.py then uses the
# ffmpeg chain for every export (slower, same picture). agentic/dev/build.sh bundle calls this with the app's MacOS
# directory, where fastexport.py looks for the tool.
set -u
OUT="${1:?usage: native/build.sh OUTDIR}"
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$OUT"
# through xcrun so that the compiler gets its SDK (SDKROOT, when set by agentic/dev/build.sh, wins)
if ! /usr/bin/xcrun --sdk macosx --find swiftc > /dev/null 2>&1; then
  echo "native exporter: no Swift compiler found (install Xcode or the Command Line Tools); exports will use the slower ffmpeg chain"
  exit 0
fi
cp -f "$HERE/Kernels.metal" "$OUT/Kernels.metal"
# the voice isolation tool (small, independent of the exporter): a failure is reported, never fatal to the exporter
if [ -x "$OUT/voiceisolate" ] && [ "$OUT/voiceisolate" -nt "$HERE/voiceisolate.swift" ]; then
  echo "voice isolation: up to date ($OUT/voiceisolate)"
elif /usr/bin/xcrun --sdk macosx swiftc -O -swift-version 5 -suppress-warnings "$HERE/voiceisolate.swift" -o "$OUT/voiceisolate.tmp" > "$OUT/voiceisolate.build.log" 2>&1; then
  mv -f "$OUT/voiceisolate.tmp" "$OUT/voiceisolate"; rm -f "$OUT/voiceisolate.build.log"
  echo "voice isolation: built $OUT/voiceisolate"
else
  rm -f "$OUT/voiceisolate.tmp"
  echo "voice isolation: BUILD FAILED (see $OUT/voiceisolate.build.log); cleaning a voice uses the ffmpeg fallback"
fi
if [ -x "$OUT/gradeexport" ] && [ "$OUT/gradeexport" -nt "$HERE/gradeexport.swift" ]; then
  echo "native exporter: up to date ($OUT/gradeexport)"
  exit 0
fi
if ! /usr/bin/xcrun --sdk macosx swiftc -O -swift-version 5 -suppress-warnings "$HERE/gradeexport.swift" -o "$OUT/gradeexport.tmp" > "$OUT/gradeexport.build.log" 2>&1; then
  rm -f "$OUT/gradeexport.tmp"
  echo "native exporter: BUILD FAILED (see $OUT/gradeexport.build.log); exports will use the slower ffmpeg chain"
  grep -m 10 "error:" "$OUT/gradeexport.build.log"
  exit 1
fi
mv -f "$OUT/gradeexport.tmp" "$OUT/gradeexport"
rm -f "$OUT/gradeexport.build.log"
echo "native exporter: built $OUT/gradeexport"
