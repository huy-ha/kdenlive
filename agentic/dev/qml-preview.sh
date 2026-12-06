#!/bin/bash
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
#
# Render a chat QML file (ChatView.qml, or a single card) without building or running the application.
#   agentic/dev/qml-preview.sh FILE.qml [--fixture FILE.json] [--size WxH] [--out PNG] [--delay MS] [--scale N] [--appearance dark|light] [--live]
# Runs Qt's qml runtime from the Craft prefix (real platform plugin, default Metal backend, so ShaderEffect works) with
# agentic/dev/preview/MockChat.qml standing in for the application's "chat" object, fed from the fixture (canned tool
# answers included). Writes a PNG at 2x device pixel ratio and exits; --live keeps the window open instead.
# A card file (…Card.qml) is shown alone, with the first card message of the fixture as its payload.
set -u
[ $# -ge 1 ] || { sed -n '4,10p' "$0"; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"
TARGET="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"; shift
FIXTURE=""; SIZE="520x900"; OUT="$PWD/qml-preview.png"; DELAY=700; SCALE=2; LIVE=""; APPEARANCE="dark"
while [ $# -gt 0 ]; do
  case "$1" in
    --fixture) FIXTURE="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"; shift 2 ;;
    --size) SIZE="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --delay) DELAY="$2"; shift 2 ;;
    --scale) SCALE="$2"; shift 2 ;;
    --live) LIVE="--live"; shift ;;
    --appearance) APPEARANCE="$2"; shift 2 ;;
    *) echo "unknown option $1"; exit 2 ;;
  esac
done
case "$OUT" in /*) ;; *) OUT="$PWD/$OUT" ;; esac
[ -f "$TARGET" ] || { echo "no such file: $TARGET"; exit 2; }
CRAFT="${KDL_CRAFT_ROOT:-$HOME/CraftRoot}"
exec /usr/bin/env -i HOME="$HOME" USER="$USER" LANG=en_US.UTF-8 PATH="/usr/bin:/bin:/usr/sbin:/sbin" \
  SDKROOT="$(/usr/bin/xcrun --sdk macosx --show-sdk-path 2>/dev/null)" CRAFT_PYTHON_BIN="${CRAFT_PYTHON_BIN:-/opt/homebrew/bin/python3}" \
  QML_XHR_ALLOW_FILE_READ=1 CRAFT="$CRAFT" HERE="$HERE" TARGET="$TARGET" FIXTURE="$FIXTURE" SIZE="$SIZE" OUT="$OUT" DELAY="$DELAY" SCALE="$SCALE" LIVE="$LIVE" APPEARANCE="$APPEARANCE" \
  /bin/bash --noprofile --norc -c '
    source "$CRAFT/craft/craftenv.sh" > /dev/null 2>&1
    "$CRAFT/bin/qml" "$HERE/preview/PreviewHost.qml" -- --target "file://$TARGET" --fixture "$FIXTURE" --size "$SIZE" \
        --out "$OUT" --delay "$DELAY" --scale "$SCALE" --appearance "$APPEARANCE" $LIVE 2>&1 | grep -v -E "^qt\.qpa\.|propagateSizeHints" 
    exit ${PIPESTATUS[0]}
  '
