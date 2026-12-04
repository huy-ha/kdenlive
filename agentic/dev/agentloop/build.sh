#!/bin/bash
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
#
# Build the agent runtime standalone (no editor build needed) and optionally run the real round-trip tests.
#   agentic/dev/agentloop/build.sh BUILD_DIR            build kdenlive_agent_mcp and agentloop_test
#   agentic/dev/agentloop/build.sh BUILD_DIR test [scenarios...] [-- --model haiku]
#       starts fake_editor.py on a private socket, runs agentloop_test against the real claude program, stops it.
#       The tests cost a few cents of tokens; scenarios: prompt missing text tools followup state picture cancel limits escalate nologin
set -u
BLD="${1:?build dir}"; shift
HERE="$(cd "$(dirname "$0")" && pwd)"
CRAFT="${KDL_CRAFT_ROOT:-$HOME/CraftRoot}"
SDK="$(/usr/bin/xcrun --sdk macosx --show-sdk-path)"
mkdir -p "$BLD"; BLD="$(cd "$BLD" && pwd)"
/usr/bin/env -i HOME="$HOME" USER="$USER" PATH="/usr/bin:/bin:/usr/sbin:/sbin" SDKROOT="$SDK" HERE="$HERE" BLD="$BLD" CRAFT="$CRAFT" \
  CRAFT_PYTHON_BIN="${CRAFT_PYTHON_BIN:-/opt/homebrew/bin/python3}" /bin/bash --noprofile --norc -c '
  source "$CRAFT/craft/craftenv.sh" > /dev/null 2>&1
  [ -f "$BLD/build.ninja" ] || cmake -S "$HERE" -B "$BLD" -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DCMAKE_PREFIX_PATH="$KDEROOT" \
     -DCMAKE_OSX_ARCHITECTURES=arm64 -DCMAKE_IGNORE_PREFIX_PATH=/opt/homebrew/ > "$BLD/configure.log" 2>&1 || { tail -30 "$BLD/configure.log"; exit 1; }
  ninja -C "$BLD" 2>&1 | grep -E "error|warning: unused|FAILED|Linking" ; exit ${PIPESTATUS[0]}' || exit 1
[ "${1:-}" = test ] || exit 0
shift
SCEN=(); EXTRA=()
while [ $# -gt 0 ]; do [ "$1" = "--" ] && { shift; EXTRA=("$@"); break; }; SCEN+=("$1"); shift; done
SOCK="/tmp/kdl-al-$$.sock"; CALLS="$BLD/calls.jsonl"
python3 "$HERE/fake_editor.py" --socket "$SOCK" --log "$CALLS" > "$BLD/fake_editor.log" 2>&1 &
FAKE=$!
cleanup() { kill "$FAKE" 2>/dev/null; wait "$FAKE" 2>/dev/null; rm -f "$SOCK" "${SOCK%.sock}-card.png"; }
trap cleanup EXIT; trap 'exit 130' INT; trap 'exit 143' TERM
for i in 1 2 3 4 5 6 7 8 9 10; do [ -S "$SOCK" ] && break; sleep 0.2; done
# Craft Qt libraries are found through the rpath of the build; run with the user environment (claude needs HOME, keychain)
"$BLD/agentloop_test" --socket "$SOCK" --bridge "$BLD/kdenlive_agent_mcp" --calls "$CALLS" ${EXTRA[@]+"${EXTRA[@]}"} ${SCEN[@]+"${SCEN[@]}"}
