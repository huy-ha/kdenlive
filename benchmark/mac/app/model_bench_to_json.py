#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Kdenlive contributors
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Convert the CSV of benchmark/timelinemodelbenchmark into the JSON of ../bench.py (compare with ../compare.py).

  model_bench_to_json.py RESULTS.csv [-o out.json] [--label TEXT] [--load-start "a b c"]

The CSV columns are scenario,size,sample,operations,elapsed_ns,per_operation_ns (lines starting with # are
ignored). Every (scenario, size) becomes one result with id "<scenario>/size=<size>", metric
"per_operation", unit "ns", better "lower", one sample per CSV row. The load average is read at conversion
time unless --load-start gives the values seen when the benchmark started (see README.md for a wrapper).
"""
import argparse
import csv
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness_common as hc  # noqa: E402


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("csv")
    p.add_argument("-o", "--output", default="-")
    p.add_argument("--label", default="")
    p.add_argument("--load-start", help="three numbers: load average when the benchmark started")
    p.add_argument("--provisional", action="store_true")
    args = p.parse_args(argv)
    if not os.path.exists(args.csv):
        hc.die("no such file: %s" % args.csv)
    samples = defaultdict(list)
    ops = {}
    with open(args.csv, newline="") as source:
        rows = csv.DictReader(line for line in source if line.strip() and not line.startswith("#"))
        needed = {"scenario", "size", "per_operation_ns"}
        if not rows.fieldnames or not needed.issubset(rows.fieldnames):
            hc.die("%s is not timelinemodelbenchmark output (columns %s)" % (args.csv, rows.fieldnames))
        for row in rows:
            try:
                value = float(row["per_operation_ns"])
            except (TypeError, ValueError):
                continue
            key = (row["scenario"], row["size"])
            samples[key].append(value)
            ops[key] = row.get("operations")
    if not samples:
        hc.die("no rows in %s" % args.csv)
    report = hc.Report("timelinemodelbenchmark", {"csv": os.path.abspath(args.csv)}, label=args.label)
    if args.load_start:
        report.doc["env"]["loadavg_start"] = [float(x) for x in args.load_start.split()]
    for (scenario, size), values in sorted(samples.items()):
        rec = hc.result("%s/size=%s" % (scenario, size), "per_operation", "ns", values, "lower",
                        {"operations_per_sample": ops[(scenario, size)]})
        rec["loadavg_1m"] = report.doc["env"]["loadavg_start"][0]
        report.add(rec)
    report.finish(args.output, args.provisional)


if __name__ == "__main__":
    main()
