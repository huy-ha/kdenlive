#!/bin/bash
# run_tests.sh [pytest args]  - synthetic + golden-metric tests in the pinned environment (temp files under tests/_tmp).
D=$(cd "$(dirname "$0")" && pwd)
rm -rf "$D/tests/_tmp"
PYTHONPATH="$D" uv run --quiet --no-project --python 3.13 --with opencv-python-headless==4.12.0.88 --with scipy==1.16.3 \
    --with numpy==2.2.6 --with highspy==1.11.0 --with pytest python -m pytest "$D/tests" -s -q -p no:cacheprovider \
    --basetemp="$D/tests/_tmp" "$@"
rc=$?; rm -rf "$D/tests/_tmp"; exit $rc
