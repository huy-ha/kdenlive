#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Kdenlive contributors
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Summarise the os_signpost intervals of src/utils/perfsignpost.h without Instruments.

Reads the unified log ("log show --signpost --style ndjson", subsystem org.kde.kdenlive.perf), pairs
begin / end by (process, category, name, signpost id) and reports count, median, p95 and max per name.
Works without Developer Tools access (unlike xctrace record).

  signpost_log.py --last 5m [--pid PID] [--json out.json]
  signpost_log.py --start '2026-12-04 10:00:00' --end '2026-12-04 10:05:00'
  signpost_log.py --ndjson saved.ndjson            # from a file written by: log show ... --style ndjson
  signpost_log.py --show-intervals --name Seek ...  # also list every interval

Typical use: note the time, run a scenario against an instrumented build (-DKDENLIVE_PERF_SIGNPOSTS=ON),
then call this with --start set to the noted time. Requires the log to be readable by this user (it is
for an admin user; otherwise run "log show" with sudo and pass the file with --ndjson).
"""
import argparse
import datetime
import json
import os
import statistics
import subprocess
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness_common as hc  # noqa: E402

SUBSYSTEM = "org.kde.kdenlive.perf"


def read_events(args):
    if args.ndjson:
        lines = open(args.ndjson).read().splitlines()
    else:
        predicate = 'subsystem == "%s"' % SUBSYSTEM
        if args.pid:
            predicate += " AND processID == %d" % args.pid
        cmd = ["/usr/bin/log", "show", "--signpost", "--style", "ndjson", "--predicate", predicate]
        if args.start:
            cmd += ["--start", args.start]
            if args.end:
                cmd += ["--end", args.end]
        else:
            cmd += ["--last", args.last]
        out = subprocess.run(cmd, capture_output=True, text=True)
        if out.returncode != 0:
            hc.die("log show failed: %s" % out.stderr.strip()[:300])
        lines = out.stdout.splitlines()
    events = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("eventType") == "signpostEvent" and e.get("subsystem") == SUBSYSTEM:
            events.append(e)
    return events


def when(event):
    # "2026-12-04 01:22:15.774297-0800"
    return datetime.datetime.strptime(event["timestamp"], "%Y-%m-%d %H:%M:%S.%f%z").timestamp()


def pair(events):
    open_ = {}
    intervals = defaultdict(list)
    points = defaultdict(int)
    unmatched = 0
    for e in sorted(events, key=when):
        key = (e.get("processID"), e.get("category"), e.get("signpostName"), e.get("signpostID"))
        kind = e.get("signpostType")
        if kind == "begin":
            open_[key] = e
        elif kind == "end":
            begin = open_.pop(key, None)
            if begin is None:
                unmatched += 1
                continue
            intervals[e.get("signpostName")].append({
                "ms": (when(e) - when(begin)) * 1000.0, "start": begin["timestamp"],
                "begin_message": begin.get("eventMessage", ""), "end_message": e.get("eventMessage", ""),
                "category": e.get("category"), "pid": e.get("processID")})
        elif kind == "event":
            points[e.get("signpostName")] += 1
    return intervals, points, unmatched + len(open_)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--last", default="5m")
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--pid", type=int)
    p.add_argument("--ndjson")
    p.add_argument("--name", action="append", default=[], help="only these signpost names")
    p.add_argument("--show-intervals", action="store_true")
    p.add_argument("--json", default="-")
    p.add_argument("--provisional", action="store_true")
    args = p.parse_args(argv)

    events = read_events(args)
    if not events:
        hc.die("no signposts from %s found (instrumented build? -DKDENLIVE_PERF_SIGNPOSTS=ON, and "
               "KDENLIVE_PERF_SIGNPOSTS not set to 0)" % SUBSYSTEM, 1)
    intervals, points, unmatched = pair(events)
    report = hc.Report("signpost_log", {k: v for k, v in vars(args).items()})
    for name in sorted(intervals):
        if args.name and name not in args.name:
            continue
        values = [i["ms"] for i in intervals[name]]
        ordered = sorted(values)
        extra = {"count": len(values), "p95": ordered[int(0.95 * (len(ordered) - 1) + 0.5)], "max": ordered[-1],
                 "mean": statistics.mean(values)}
        if args.show_intervals:
            extra["intervals"] = intervals[name]
        report.add(hc.result("signpost/" + name, "duration", "ms", values, "lower", extra))
    report.doc["events"] = dict(points)
    report.doc["unmatched"] = unmatched
    report.finish(args.json, args.provisional)


if __name__ == "__main__":
    main()
