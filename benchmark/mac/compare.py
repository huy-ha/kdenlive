#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Kdenlive contributors
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Compare a bench.py result with a baseline.

Usage: compare.py BASELINE.json NEW.json [--threshold PCT] [--noise K] [--all]
       compare.py --baseline-for NEW.json      (print the matching baselines/ path)

For every (id, metric) present in both files it prints the change of the
median in the "better" direction (positive = improvement). A change counts as a
regression only when it is worse than BOTH the fixed threshold (default 5 %) and
K times the combined relative spread (IQR / median) of the two measurements, so
noisy metrics need a larger move to be flagged.

Verdicts that are never regressions:
  info          metrics with better="info" (bitrate, file size: properties of the
                encoder settings, not of performance); shown with --all only
  few-samples   fewer than --min-n samples (default 3) on either side
  inconclusive  worse than --threshold, but the noise limit is above --max-noise
                (default 25 %): the measurements are too noisy to decide
  suspect       a record bench.py flagged as suspect (e.g. VT use not verified)

Exit status: 0 no regression, 1 regression, 2 usage or input error. Provisional
inputs are reported, and their regressions are shown but do not fail the run
unless --strict is given.
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load(path):
    with open(path) as f:
        data = json.load(f)
    if data.get("schema") != "kdenlive-mac-media-bench":
        sys.exit(f"{path}: not a bench.py result")
    out = {}
    for r in data.get("results", []):
        st = r.get("stats")
        if st and r.get("metric"):
            out[(r["id"], r["metric"])] = r
    return data, out


def baseline_path(data):
    """Synthetic baselines are tracked (baselines/); baselines from real footage stay
    on the machine (results/baselines/, git-ignored) because they describe private clips."""
    model = data["env"].get("hw_model", "unknown").replace("/", "_")
    root = os.path.join(HERE, "results") if data["source_kind"] == "real" else HERE
    return os.path.join(root, "baselines", model, f"{data['suite']}-{data['source_kind']}.json")


def rel_spread(st):
    return (st["iqr"] / st["median"]) if st["median"] else 0.0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+")
    ap.add_argument("--threshold", type=float, default=5.0, help="minimum change in percent (default 5)")
    ap.add_argument("--noise", type=float, default=2.0, help="multiple of relative IQR that a change must exceed (default 2)")
    ap.add_argument("--min-n", type=int, default=3, help="samples needed on both sides for a verdict (default 3)")
    ap.add_argument("--max-noise", type=float, default=25.0,
                    help="noise limit in percent above which a worse change is 'inconclusive' (default 25)")
    ap.add_argument("--all", action="store_true", help="print unchanged metrics too")
    ap.add_argument("--strict", action="store_true", help="fail on regressions even when an input is provisional")
    ap.add_argument("--baseline-for", action="store_true", help="print the baseline path for the given result and exit")
    a = ap.parse_args()

    if a.baseline_for:
        try:
            with open(a.files[0]) as f:
                data = json.load(f)
            print(baseline_path(data))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            print(f"{a.files[0]}: cannot read a bench.py result ({e})", file=sys.stderr)
            return 2
        return 0
    if len(a.files) != 2:
        ap.error("need BASELINE.json NEW.json")
    try:
        old_data, old = load(a.files[0])
        new_data, new = load(a.files[1])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(e, file=sys.stderr)
        return 2

    for name, d in (("baseline", old_data), ("new", new_data)):
        e = d["env"]
        flag = " PROVISIONAL (" + "; ".join(d.get("provisional_reasons", [])) + ")" if d.get("provisional") else ""
        print(f"# {name}: {d['started_utc']} {e.get('hw_model')} {e.get('chip')} macOS {e.get('macos')} "
              f"{e.get('ffmpeg_version', '').split(' Copyright')[0]} suite={d['suite']} label={d.get('label', '')}{flag}")
    if old_data["env"].get("hw_model") != new_data["env"].get("hw_model"):
        print("# WARNING: different hardware models; changes are not regressions", file=sys.stderr)

    rows, regressions, counts = [], 0, {}
    for key in sorted(old.keys() | new.keys()):
        if key not in old or key not in new:
            print(f"# only in {'baseline' if key in old else 'new'}: {key[0]} {key[1]}", file=sys.stderr)
            continue
        o, n = old[key]["stats"], new[key]["stats"]
        if o["median"] <= 0 or n["median"] <= 0:
            continue
        change = (n["median"] - o["median"]) / o["median"] * 100.0
        if old[key].get("better") == "lower":
            change = -change
        noise = a.noise * (rel_spread(o) + rel_spread(n)) * 100.0
        limit = max(a.threshold, noise)
        verdict = "ok"
        if old[key].get("better") == "info" or new[key].get("better") == "info":
            verdict = "info"
        elif min(o.get("n", 1), n.get("n", 1)) < a.min_n:
            verdict = "few-samples" if abs(change) > a.threshold else "ok"
        elif old[key].get("suspect") or new[key].get("suspect"):
            verdict = "suspect" if abs(change) > a.threshold else "ok"
        elif change < -limit:
            if limit > a.max_noise:
                verdict = "inconclusive"
            else:
                verdict = "REGRESSION"
                regressions += 1
        elif change < -a.threshold and limit > a.max_noise:
            verdict = "inconclusive"
        elif change > limit:
            verdict = "improved"
        counts[verdict] = counts.get(verdict, 0) + 1
        if verdict not in ("ok", "info") or a.all:
            rows.append((change, key, o["median"], n["median"], old[key].get("unit", ""), limit, verdict))

    print("CHANGE%\tLIMIT%\tBASELINE\tNEW\tUNIT\tVERDICT\tMETRIC")
    for change, key, om, nm, unit, limit, verdict in sorted(rows, key=lambda r: r[0]):
        print(f"{change:+.1f}\t{limit:.1f}\t{om:.3f}\t{nm:.3f}\t{unit}\t{verdict}\t{key[0]} {key[1]}")
    provisional = old_data.get("provisional") or new_data.get("provisional")
    print("# " + ", ".join(f"{counts.get(v, 0)} {v}" for v in
                           ("REGRESSION", "improved", "inconclusive", "few-samples", "suspect", "ok", "info")))
    if regressions and provisional and not a.strict:
        print("# an input is provisional: not failing (use --strict to fail)")
        return 0
    return 1 if regressions else 0


if __name__ == "__main__":
    sys.exit(main())
