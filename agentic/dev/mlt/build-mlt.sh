#!/bin/bash
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
#
# Build this fork's private copies of the MLT pieces it patches, and put them in the app bundle in front of the Craft
# ones. Run inside the Craft environment (build.sh bundle does). The Craft prefix itself is never modified.
#
#   build-mlt.sh WORK_DIR APP_CONTENTS_DIR CRAFT_PREFIX EXECUTABLE...
#
#   - libmlt-7.7.dylib (the framework) goes to APP_CONTENTS_DIR/Frameworks, and Frameworks is put first in the run path
#     of each EXECUTABLE: every @rpath/libmlt-7.7.dylib in the process (libmlt++, all Craft MLT modules) then binds to it.
#   - libmltavformat.so goes to APP_CONTENTS_DIR/PlugIns/mlt; PlugIns becomes a folder of links to the Craft plugins,
#     with PlugIns/mlt a folder of links to the Craft MLT modules except the ones built here.
#
# The patches (this folder, applied in order to MLT 7a3319fc, the commit of Craft's mlt package, MLT 7.43):
#   0001 mlt_cache: release exactly the cache item that was given out. Stock MLT releases by the item's *current* data;
#        when the producer_avformat cache evicted a producer a frame still held and the producer was put back, the old
#        frame's release took the new state's reference, and the new state was destroyed while in use: the crashes of
#        consumer threads in producer_avformat / libavformat / libavcodec. Enlarging the cache only made them rarer.
#   0002 producer_avformat: the "property-changed" listener held the producer's first state, which the cache destroys
#        on eviction (any thread) while another thread sets a property on the producer (an XML load does): use after
#        free in property_changed. The listener now holds the producer and takes a reference to its current state.
#   0003 consumer_sdl2_audio: the audio device a consumer opened was never closed by it, only by SDL_QuitSubSystem
#        when SDL audio's reference count reached zero. With both monitors' consumers alive, each stop/start of one
#        (Kdenlive's monitor switches, our parking) left a device open whose callback points at that consumer: extra
#        audio streams, and at quit a callback on the freed consumer (crash on the SDL audio thread). Now stop closes it.
#   0004 framework: a running consumer reads a tractor's graph under the tractor's service lock (mlt_service_get_frame),
#        but mlt_field plant/disconnect and mlt_tractor insert/remove/set_track changed it without that lock, so the
#        read-ahead thread could walk a transition chain half re-linked, or transitions whose track indices still pointed
#        at a removed track (crashes in transition_get_frame / tractor producer_get_frame while a sequence was edited,
#        rebuilt or closed during playback). They now take the tractor's lock, and the service mutex is recursive so a
#        caller that already holds it (Kdenlive's preview track, compositing replant) can still edit.
#
# Source: KDL_MLT_SRC (a git checkout of MLT) or a clone into WORK_DIR/src.
set -eu
WORK="${1:?work dir}"; APP="${2:?app Contents dir}"; CRAFT="${3:?Craft prefix}"; shift 3
HERE="$(cd "$(dirname "$0")" && pwd)"
COMMIT=7a3319fc6dbfa2fbf8fe90b5b94344a210ce4f8c
OURS="libmltavformat.so libmltsdl2.so"
SRC="${KDL_MLT_SRC:-$WORK/src}"
STAMP="$WORK/stamp"
want="$COMMIT $(cat "$HERE"/*.patch "$0" | shasum | cut -c1-16)"
OUT="$WORK/build/out"
if [ "$(cat "$STAMP" 2>/dev/null)" != "$want" ] || [ ! -f "$OUT/lib/libmlt-7.7.dylib" ]; then
  [ -d "$SRC/.git" ] || git clone -q --filter=blob:none --no-checkout https://github.com/mltframework/mlt.git "$SRC"
  git -C "$SRC" checkout -q -f "$COMMIT"
  for p in "$HERE"/*.patch; do git -C "$SRC" apply "$p"; done
  opts=$(grep -o 'option(\(MOD\|USE\|SWIG\)_[A-Z0-9_]*' "$SRC/CMakeLists.txt" | sed 's/option(/-D/; s/$/=OFF/')
  cmake -S "$SRC" -B "$WORK/build" -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_OSX_ARCHITECTURES=arm64 \
    -DCMAKE_OSX_DEPLOYMENT_TARGET=13.3 -DCLANG_FORMAT=OFF -DBUILD_TESTING=OFF -DCMAKE_IGNORE_PREFIX_PATH=/opt/homebrew \
    -DCMAKE_PREFIX_PATH="$CRAFT" $opts -DMOD_AVFORMAT=ON -DUSE_AVDEVICE=ON -DMOD_SDL2=ON > "$WORK/configure.log" 2>&1 \
    || { git -C "$SRC" checkout -q -f "$COMMIT"; echo "MLT CONFIGURE FAILED (see $WORK/configure.log)"; exit 1; }
  ninja -C "$WORK/build" mlt mltavformat mltsdl2 > "$WORK/build.log" 2>&1 \
    || { git -C "$SRC" checkout -q -f "$COMMIT"; echo "MLT BUILD FAILED (see $WORK/build.log)"; exit 1; }
  git -C "$SRC" checkout -q -f "$COMMIT"   # leave the checkout clean
  echo "$want" > "$STAMP"
fi
for m in $OURS; do
  [ -n "$(find "$OUT" -name "$m" | head -1)" ] || { echo "MLT BUILD: no $m in $OUT"; exit 1; }
done

install_file() { cp -f "$1" "$2.new" && codesign -f -s - "$2.new" 2>/dev/null; mv -f "$2.new" "$2"; }
mkdir -p "$APP/Frameworks"
install_file "$OUT/lib/libmlt-7.7.dylib" "$APP/Frameworks/libmlt-7.7.dylib"

# PlugIns: links to Craft's plugins, with our MLT modules in place of theirs
[ -L "$APP/PlugIns" ] && rm -f "$APP/PlugIns"
mkdir -p "$APP/PlugIns/mlt"
for d in "$CRAFT"/plugins/*; do [ "${d##*/}" = mlt ] || ln -sfn "$d" "$APP/PlugIns/${d##*/}"; done
for f in "$CRAFT"/plugins/mlt/*; do
  case " $OURS " in *" ${f##*/} "*) ;; *) ln -sfn "$f" "$APP/PlugIns/mlt/${f##*/}";; esac
done
for m in $OURS; do rm -f "$APP/PlugIns/mlt/$m"; install_file "$(find "$OUT" -name "$m" | head -1)" "$APP/PlugIns/mlt/$m"; done

# Frameworks first in each executable's run path, so @rpath/libmlt-7.7.dylib resolves to the private copy
for exe in "$@"; do
  rel="@executable_path/$(python3 -c 'import os,sys; print(os.path.relpath(sys.argv[1], os.path.dirname(os.path.realpath(sys.argv[2]))))' "$APP/Frameworks" "$exe")"
  rps=$(otool -l "$exe" | awk '/LC_RPATH/{f=1} f&&/ path /{print $2; f=0}')
  if [ "$(echo "$rps" | head -1)" = "$rel" ]; then continue; fi
  # (|| true: under set -e a path listed twice, or one the linker already dropped, must not stop the bundle silently;
  # the result is checked below)
  for r in $rps; do install_name_tool -delete_rpath "$r" "$exe" 2>/dev/null || true; done
  install_name_tool -add_rpath "$rel" "$exe" 2>/dev/null || true
  for r in $rps; do [ "$r" = "$rel" ] || install_name_tool -add_rpath "$r" "$exe" 2>/dev/null || true; done
  [ "$(otool -l "$exe" | awk '/LC_RPATH/{f=1} f&&/ path /{print $2; f=0}' | head -1)" = "$rel" ] \
    || { echo "MLT BUNDLE: the run path of $exe does not start with $rel"; exit 1; }
  # re-signed OUTSIDE the bundle: codesign on Contents/MacOS/kdenlive signs the whole bundle and fails on its unsigned
  # resource files (Kernels.metal: "code object is not signed at all"); that failure used to stop this script silently
  tmpx="$(mktemp -d)/${exe##*/}"
  cp -f "$exe" "$tmpx"
  cs=$(codesign -f -s - "$tmpx" 2>&1) || { echo "MLT BUNDLE: re-signing $exe failed: $cs"; exit 1; }
  mv -f "$tmpx" "$exe"; rmdir "$(dirname "$tmpx")"
done
echo "private MLT (${COMMIT:0:8} + $(ls "$HERE"/*.patch | wc -l | tr -d ' ') patches): libmlt in $APP/Frameworks, $OURS in $APP/PlugIns/mlt"
