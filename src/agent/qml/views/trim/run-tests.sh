#!/bin/bash
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
# Run the trim card's QuickTest suite in the Craft environment (no application build needed).
HERE="$(cd "$(dirname "$0")" && pwd)"
CRAFT="${KDL_CRAFT_ROOT:-$HOME/CraftRoot}"
exec /usr/bin/env -i HOME="$HOME" USER="$USER" LANG=en_US.UTF-8 PATH="/usr/bin:/bin:/usr/sbin:/sbin" \
  SDKROOT="$(/usr/bin/xcrun --sdk macosx --show-sdk-path 2>/dev/null)" CRAFT_PYTHON_BIN="${CRAFT_PYTHON_BIN:-/opt/homebrew/bin/python3}" QML_XHR_ALLOW_FILE_READ=1 CRAFT="$CRAFT" HERE="$HERE" \
  /bin/bash --noprofile --norc -c 'source "$CRAFT/craft/craftenv.sh" > /dev/null 2>&1
    "$CRAFT/bin/qmltestrunner" -input "$HERE/tst_trimcard.qml" "$@" 2>&1 | grep -v -E "^qt\.qpa\.|propagateSizeHints"; exit ${PIPESTATUS[0]}' -- "$@"
