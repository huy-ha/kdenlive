#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""[longtasks] A fake exporter with a known speed, for the long-task checks (longtasks.py).

  fakework.py --units 4 --speed 1.0 --out FILE [--control FILE] [--fail]

Works for units / speed seconds, printing "progress 0.xx" lines (the protocol of LongTasks parts), then writes FILE
(a few bytes), prints "result FILE", "check plays through", "check sound kept" and exits 0. --control: a file whose
number (when present) divides the speed while it runs (2 = twice as slow), read at every step. --fail: exits 1 halfway.
"""
import argparse
import os
import sys
import time

ap = argparse.ArgumentParser()
ap.add_argument("--units", type=float, default=4)
ap.add_argument("--speed", type=float, default=1.0)
ap.add_argument("--out", required=True)
ap.add_argument("--control")
ap.add_argument("--fail", action="store_true")
a = ap.parse_args()

done = 0.0
step = 0.2
while done < a.units:
    slow = 1.0
    if a.control and os.path.exists(a.control):
        try:
            slow = max(0.1, float(open(a.control).read().strip() or 1))
        except ValueError:
            pass
    time.sleep(step)
    done += a.speed * step / slow
    print("progress %.3f" % min(1.0, done / a.units), flush=True)
    if a.fail and done >= a.units / 2:
        print("it broke", file=sys.stderr)
        sys.exit(1)
with open(a.out, "w") as f:
    f.write("made\n")
print("result " + a.out, flush=True)
print("check plays through", flush=True)
print("check sound kept", flush=True)
