#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Kdenlive contributors
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Shared helpers for the application-level and MLT-level Mac benchmarks (stdlib only).

Every tool in this folder writes one JSON document in the format of ../bench.py, so that ../compare.py
compares two runs of any of them:

    {
      "schema": "kdenlive-mac-media-bench", "schema_version": 1,
      "suite": "app-mlt_bench",            # "app-" + the tool that produced it
      "source_kind": "synthetic" | "real",
      "label": "...", "started_utc": "...", "duration_s": 12.3,
      "env": {hw_model, chip, cores_*, memory_gb, macos, python, power_source, low_power_mode,
              loadavg_start, loadavg_end, busy_threshold},
      "provisional": true, "provisional_reasons": ["load average 143.8 above 2.1", ...],
      "args": {...},
      "results": [
        {"id": "selftest/melt/rt=-4/scale=1", "group": "mlt_bench", "metric": "fps", "unit": "frame/s",
         "better": "higher", "stats": {"n", "median", "min", "max", "mean", "q1", "q3", "iqr", "p90", "samples"},
         "loadavg_1m": 3.1, "extra": {...}}
      ]
    }

Home-directory paths are replaced by "~" in "args" and "extra" so result files can be kept; media paths
are still visible there, so do not commit results of runs on private footage.
"""
import datetime
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import time

SCHEMA = "kdenlive-mac-media-bench"
SCHEMA_VERSION = 1


def die(message, code=2):
    print("ERROR: " + message, file=sys.stderr)
    sys.exit(code)


def sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def sysctl(name):
    return sh(["sysctl", "-n", name])


def env_info():
    ps = sh(["pmset", "-g", "ps"])
    source = "AC Power" if "AC Power" in ps else ("Battery Power" if "Battery Power" in ps else "unknown")
    lpm = sysctl("kern.lowpowermode")
    return {
        "hw_model": sysctl("hw.model"),
        "chip": sysctl("machdep.cpu.brand_string"),
        "cores_physical": int(sysctl("hw.physicalcpu") or 0),
        "cores_logical": int(sysctl("hw.ncpu") or 0),
        "cores_performance": int(sysctl("hw.perflevel0.physicalcpu") or 0),
        "cores_efficiency": int(sysctl("hw.perflevel1.physicalcpu") or 0),
        "memory_gb": round(int(sysctl("hw.memsize") or 0) / 2 ** 30, 1),
        "macos": sh(["sw_vers", "-productVersion"]) + " (" + sh(["sw_vers", "-buildVersion"]) + ")",
        "python": platform.python_version(),
        "power_source": source,
        "low_power_mode": lpm or "unknown",
        "low_power_active": lpm == "1",
    }


def loadavg():
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except OSError:
        return [0.0, 0.0, 0.0]


def busy_threshold(ncpu):
    # same rule as ../bench.py: a quiet Mac idles well below 1.0
    return max(2.0, 0.15 * ncpu)


def percentile(sorted_values, q):
    pos = (len(sorted_values) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def stats(values):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    q1, q3 = percentile(v, 0.25), percentile(v, 0.75)
    return {"n": len(v), "median": statistics.median(v), "min": v[0], "max": v[-1], "mean": statistics.fmean(v),
            "q1": q1, "q3": q3, "iqr": q3 - q1, "p90": percentile(v, 0.90),
            "samples": [round(x, 4) for x in values if x is not None]}


def scrub(obj):
    home = os.path.expanduser("~")
    return json.loads(json.dumps(obj, default=str).replace(home, "~"))


def result(rid, metric, unit, samples, better, extra=None, group=None):
    rec = {"id": rid, "group": group, "metric": metric, "unit": unit, "better": better,
           "stats": stats(samples), "loadavg_1m": loadavg()[0]}
    if extra:
        rec["extra"] = scrub(extra)
    if rec["stats"] is None:
        rec["skipped"] = True
    return rec


class Report:
    def __init__(self, tool, args=None, source_kind="synthetic", label=""):
        self.tool = tool
        self.t0 = time.monotonic()
        self.doc = {"schema": SCHEMA, "schema_version": SCHEMA_VERSION, "suite": "app-" + tool,
                    "source_kind": source_kind, "label": label,
                    "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                    "env": dict(env_info(), loadavg_start=loadavg()), "args": scrub(args or {}), "results": []}

    def add(self, rec):
        if rec.get("group") is None:
            rec["group"] = self.tool
        self.doc["results"].append(rec)
        return rec

    def finish(self, path=None, force_provisional=False):
        env = self.doc["env"]
        env["loadavg_end"] = loadavg()
        env["busy_threshold"] = threshold = busy_threshold(env.get("cores_logical") or os.cpu_count() or 1)
        reasons = []
        worst = max(env["loadavg_start"][0], env["loadavg_end"][0],
                    max((r.get("loadavg_1m") or 0) for r in self.doc["results"]) if self.doc["results"] else 0)
        if worst > threshold:
            reasons.append("1-minute load average reached %.1f (threshold %.1f): machine busy" % (worst, threshold))
        if env.get("power_source") == "Battery Power":
            reasons.append("on battery")
        if env.get("low_power_active"):
            reasons.append("low power mode")
        if force_provisional:
            reasons.append("marked provisional by the caller")
        self.doc["duration_s"] = round(time.monotonic() - self.t0, 1)
        self.doc["provisional"] = bool(reasons)
        self.doc["provisional_reasons"] = reasons
        text = json.dumps(self.doc, indent=1)
        if path and path != "-":
            with open(path, "w") as out:
                out.write(text + "\n")
            print("wrote " + path, file=sys.stderr)
        else:
            print(text)
        if reasons:
            print("NOTE: results are PROVISIONAL: " + "; ".join(reasons), file=sys.stderr)
        return self.doc


def craft_env(craft_root):
    """Environment for running binaries of a KDE Craft prefix (melt needs MLT_* paths; dyld finds lib/ via rpath)."""
    if not craft_root or not os.path.isdir(craft_root):
        die("Craft prefix not found: %r (pass --craft-root, the directory that contains bin/melt)" % craft_root)
    env = dict(os.environ)
    env["MLT_REPOSITORY"] = os.path.join(craft_root, "plugins", "mlt")
    env["MLT_DATA"] = os.path.join(craft_root, "share", "mlt")
    env["MLT_PROFILES_PATH"] = os.path.join(craft_root, "share", "mlt", "profiles")
    env["MLT_PRESETS_PATH"] = os.path.join(craft_root, "share", "mlt", "presets")
    env["LANG"] = env.get("LANG") or "en_US.UTF-8"
    env["LC_NUMERIC"] = "C"
    return env


def require_tool(path_or_name, hint):
    found = path_or_name if os.path.sep in path_or_name else shutil.which(path_or_name)
    if not found or not os.path.exists(found):
        die("%s not found (%s)" % (path_or_name, hint))
    return found
