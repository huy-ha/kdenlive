#!/bin/bash
# warpstab.sh SUBCOMMAND ...   reference warp stabiliser with pinned dependencies through uv (nothing installed
# globally). OpenCV 4.12 = the version in the editor's CraftRoot. See warpstab/cli.py and README.md.
D=$(cd "$(dirname "$0")" && pwd)
PYTHONPATH="$D${PYTHONPATH:+:$PYTHONPATH}" exec uv run --quiet --no-project --python 3.13 --with opencv-python-headless==4.12.0.88 --with scipy==1.16.3 \
    --with numpy==2.2.6 --with highspy==1.11.0 python -m warpstab.cli "$@"
