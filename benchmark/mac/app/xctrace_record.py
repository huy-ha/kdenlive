#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Kdenlive contributors
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Record an Instruments trace of a process for a fixed time and export a machine-readable summary.

  record   launch a command (--launch -- CMD ...), attach to a pid / process name (--attach), or attach to a
           Kdenlive started with agentic/run-dev.sh (--kdl-run-dir /tmp/kdl-<build>-<instance>), with one of
           the templates below, for --seconds; then run "summarize" on the result.
  summarize  export the tables of a .trace (xctrace export --toc, then --xpath per table) and reduce them:
             time-profile / cpu-profile -> heaviest leaf functions and samples per thread
             potential-hangs, hitches* -> count, total and longest duration
             os-signpost / region-of-interest -> interval count / median / p95 / max per signpost name
             metal-gpu-intervals, displayed-surfaces-interval -> GPU busy time, frame count, cpu-to-display latency
             any other table -> row count
  sample   fallback that needs no Instruments: /usr/bin/sample for --seconds, heaviest stacks as JSON.
  doctor   check that recording can work on this Mac (xctrace present, Developer Mode for tools enabled).

Templates (--template accepts these short names or any name from "xcrun xctrace list templates"):
  time = "Time Profiler", hitches = "Animation Hitches", metal = "Metal System Trace",
  alloc = "Allocations", system = "System Trace", poi = "Time Profiler" plus the os_signpost and
  Points of Interest instruments (the signposts of src/utils/perfsignpost.h).

Exact syntax used (verified against xctrace 16.0 on macOS 27.2):
  xcrun xctrace record --template 'Time Profiler' --output OUT.trace --time-limit 10s --no-prompt
                       [--instrument os_signpost] (--launch -- CMD ARGS | --attach PID)
  xcrun xctrace export --input OUT.trace --toc
  xcrun xctrace export --input OUT.trace --xpath '/trace-toc/run[@number="1"]/data/table[@schema="time-profile"]'

Recording needs Developer Tools access: if "DevToolsSecurity -status" says it is disabled, xctrace records
nothing and reports "Error connecting to DTServiceHub". An administrator enables it once with
"sudo DevToolsSecurity -enable" (or by adding the user to the _developer group).
"""
import argparse
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness_common as hc  # noqa: E402

TEMPLATES = {"time": "Time Profiler", "hitches": "Animation Hitches", "metal": "Metal System Trace",
             "alloc": "Allocations", "system": "System Trace", "poi": "Time Profiler"}
EXTRA_INSTRUMENTS = {"poi": ["os_signpost", "Points of Interest"]}


def xcrun():
    return hc.require_tool("xcrun", "install Xcode or the command line tools")


def doctor(verbose=True):
    problems = []
    out = subprocess.run([xcrun(), "xctrace", "version"], capture_output=True, text=True)
    if out.returncode != 0:
        problems.append("xctrace not available: " + out.stderr.strip())
    elif verbose:
        print(out.stdout.strip() or out.stderr.strip())
    status = subprocess.run(["DevToolsSecurity", "-status"], capture_output=True, text=True)
    text = (status.stdout + status.stderr).strip()
    if verbose:
        print("DevToolsSecurity: " + text)
    if "disabled" in text.lower():
        problems.append("Developer Tools access is disabled, so xctrace cannot record (DTServiceHub error). "
                        "An administrator must run: sudo DevToolsSecurity -enable")
    for p in problems:
        print("PROBLEM: " + p, file=sys.stderr)
    return problems


# ----------------------------------------------------------------------------------------------------------------
# export and reduce


def export(trace, xpath=None):
    cmd = [xcrun(), "xctrace", "export", "--input", trace] + (["--xpath", xpath] if xpath else ["--toc"])
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0:
        hc.die("xctrace export failed: %s" % out.stderr.strip()[:500], 1)
    return out.stdout


class Rows:
    """Decode the rows of an xctrace table export.

    Values are elements like <sample-time id="3" fmt="00:01.234.567">1234567</sample-time>; a repeated value is
    written once with id="N" and afterwards as <tag ref="N"/>. Columns are named by <schema><col><mnemonic>.
    """

    def __init__(self, xml_text):
        self.root = ET.fromstring(xml_text)
        self.by_id = {}
        for element in self.root.iter():
            if "id" in element.attrib:
                self.by_id[element.get("id")] = element

    def resolve(self, element):
        while element is not None and "ref" in element.attrib:
            element = self.by_id.get(element.get("ref"))
        return element

    def tables(self):
        for node in self.root.iter("node"):
            schema = node.find("schema")
            if schema is None:
                continue
            columns = [c.findtext("mnemonic") for c in schema.findall("col")]
            rows = []
            for row in node.findall("row"):
                values = {}
                for name, cell in zip(columns, list(row)):
                    values[name] = self.resolve(cell)
                rows.append(values)
            yield schema.get("name"), columns, rows

    @staticmethod
    def number(element):
        if element is None:
            return None
        try:
            return float(element.text)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def label(element):
        if element is None:
            return None
        return element.get("fmt") or element.text

    def leaf(self, backtrace):
        backtrace = self.resolve(backtrace)
        if backtrace is None:
            return None
        frame = backtrace.find("frame")
        frame = self.resolve(frame)
        return frame.get("name") if frame is not None else None


def summarize_trace(trace, top=25):
    toc = ET.fromstring(export(trace))
    schemas = sorted({t.get("schema") for t in toc.iter("table") if t.get("schema")})
    summary = {"trace": os.path.abspath(trace), "tables": {}}
    runs = [r.get("number") for r in toc.iter("run")] or ["1"]
    run = runs[-1]
    duration = toc.findtext(".//summary/duration")
    summary["duration_s"] = float(duration) if duration else None
    for schema in schemas:
        xpath = '/trace-toc/run[@number="%s"]/data/table[@schema="%s"]' % (run, schema)
        try:
            rows_doc = Rows(export(trace, xpath))
        except ET.ParseError as e:
            summary["tables"][schema] = {"error": str(e)}
            continue
        for name, columns, rows in rows_doc.tables():
            summary["tables"][name] = reduce_table(rows_doc, name, columns, rows, top)
    return summary


def _durations_ms(doc, rows, column="duration"):
    values = [doc.number(r.get(column)) for r in rows]
    return [v / 1e6 for v in values if v is not None]  # xctrace durations are in nanoseconds


def _stats(values):
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    return {"count": len(values), "total": sum(values), "median": statistics.median(values),
            "p95": ordered[min(len(ordered) - 1, int(0.95 * (len(ordered) - 1) + 0.5))], "max": ordered[-1]}


def reduce_table(doc, name, columns, rows, top):
    out = {"rows": len(rows), "columns": columns}
    if name in ("time-profile", "cpu-profile", "time-sample"):
        leaves, threads = Counter(), Counter()
        weight_col = "weight" if "weight" in columns else None
        for r in rows:
            w = doc.number(r.get(weight_col)) if weight_col else 1.0
            w = w or 1.0
            leaves[doc.leaf(r.get("stack") or r.get("backtrace")) or "?"] += w
            threads[doc.label(r.get("thread")) or "?"] += w
        total = sum(leaves.values()) or 1.0
        out["top_leaf_functions"] = [{"function": f, "share": v / total} for f, v in leaves.most_common(top)]
        out["threads"] = [{"thread": t, "share": v / total} for t, v in threads.most_common(top)]
    elif name.startswith("hitches") or name in ("potential-hangs", "hangs"):
        out["duration_ms"] = _stats(_durations_ms(doc, rows))
    elif name in ("os-signpost-interval", "region-of-interest", "os-signpost-intervals"):
        by_name = defaultdict(list)
        for r in rows:
            d = doc.number(r.get("duration"))
            if d is not None:
                by_name[doc.label(r.get("name")) or "?"].append(d / 1e6)
        out["intervals_ms"] = {k: _stats(v) for k, v in sorted(by_name.items())}
    elif name == "os-signpost":
        out["events"] = dict(Counter(doc.label(r.get("name")) or "?" for r in rows).most_common(top))
    elif name in ("metal-gpu-intervals", "metal-application-intervals"):
        out["duration_ms"] = _stats(_durations_ms(doc, rows))
    elif name == "displayed-surfaces-interval":
        out["duration_ms"] = _stats(_durations_ms(doc, rows))
        lat = [doc.number(r.get("cpu-to-display-latency")) for r in rows]
        out["cpu_to_display_latency_ms"] = _stats([v / 1e6 for v in lat if v is not None])
    return out


# ----------------------------------------------------------------------------------------------------------------
# sample fallback


def run_sample(pid, seconds, out_txt, top=25):
    sample = hc.require_tool("/usr/bin/sample", "part of macOS")
    proc = subprocess.run([sample, str(pid), str(seconds), "1", "-file", out_txt], capture_output=True, text=True)
    if proc.returncode != 0 or not os.path.exists(out_txt):
        hc.die("sample failed: %s" % (proc.stderr.strip() or proc.stdout.strip())[:400], 1)
    text = open(out_txt, errors="replace").read()
    section = text.split("Sort by top of stack, same collapsed", 1)
    tops = []
    if len(section) == 2:
        for line in section[1].splitlines()[1:]:
            m = re.match(r"\s+(.+?)\s+\(in (.+?)\).*?\s(\d+)\s*$", line)
            if not m:
                if line.strip() == "":
                    break
                continue
            tops.append({"function": m.group(1), "image": m.group(2), "samples": int(m.group(3))})
    idle = {"__psynch_cvwait", "mach_msg2_trap", "__workq_kernreturn", "__semwait_signal", "kevent64",
            "__select", "__psynch_mutexwait", "__ulock_wait2", "semaphore_wait_trap"}
    busy = [t for t in tops if t["function"] not in idle]
    total_busy = sum(t["samples"] for t in busy) or 1
    threads = re.findall(r"^\s+(\d+) (Thread_\d+.*)$", text.split("Call graph:", 1)[-1], re.M)
    return {"sample_file": out_txt, "top_of_stack": tops[:top],
            "busy_top_of_stack": [dict(t, share=t["samples"] / total_busy) for t in busy[:top]],
            "threads": [{"samples": int(n), "thread": rest.strip()} for n, rest in threads[:40]]}


# ----------------------------------------------------------------------------------------------------------------


def target_pid(args):
    if args.kdl_run_dir:
        pid_file = os.path.join(args.kdl_run_dir, "pid")
        if not os.path.exists(pid_file):
            hc.die("%s not found: start the application with agentic/run-dev.sh first" % pid_file)
        return int(open(pid_file).read().strip())
    if args.attach:
        if args.attach.isdigit():
            return int(args.attach)
        out = subprocess.run(["pgrep", "-n", "-x", args.attach], capture_output=True, text=True).stdout.strip()
        if not out:
            hc.die("no process named %s" % args.attach)
        return int(out)
    return None


def cmd_record(args):
    problems = doctor(verbose=False)
    if problems and not args.force:
        hc.die("cannot record (see above); use the 'sample' sub-command meanwhile, or --force to try anyway")
    template = TEMPLATES.get(args.template, args.template)
    out = os.path.abspath(args.output)
    if os.path.exists(out):
        hc.die("%s exists; choose a new --output" % out)
    cmd = [xcrun(), "xctrace", "record", "--template", template, "--output", out,
           "--time-limit", "%ds" % args.seconds, "--no-prompt"]
    for instrument in EXTRA_INSTRUMENTS.get(args.template, []) + args.instrument:
        cmd += ["--instrument", instrument]
    pid = target_pid(args)
    if pid:
        cmd += ["--attach", str(pid)]
    elif args.command:
        launch = args.command[1:] if args.command[0] == "--" else args.command
        for e in args.env:
            cmd += ["--env", e]
        cmd += ["--target-stdout", "/dev/null", "--launch", "--"] + launch
    else:
        hc.die("give --attach, --kdl-run-dir or -- COMMAND")
    report = hc.Report("xctrace_record", {"template": template, "seconds": args.seconds, "command": cmd})
    print("+ " + " ".join(cmd), file=sys.stderr)
    t0 = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True)
    sys.stderr.write(proc.stdout[-2000:] + proc.stderr[-2000:])
    if "Error connecting to DTServiceHub" in proc.stdout + proc.stderr:
        print("HINT: enable Developer Tools access (sudo DevToolsSecurity -enable)", file=sys.stderr)
    if not os.path.exists(out):
        hc.die("no trace written (exit %d)" % proc.returncode, 1)
    summary = summarize_trace(out, args.top)
    summary["record_exit"] = proc.returncode
    summary["record_wall_s"] = time.monotonic() - t0
    report.doc["summary"] = summary
    add_metrics(report, args.name or args.template, summary)
    report.finish(args.json, args.provisional)


def add_metrics(report, prefix, summary):
    tables = summary.get("tables", {})
    for name, table in tables.items():
        stats = table.get("duration_ms")
        if stats and stats.get("count"):
            report.add(hc.result("%s/%s" % (prefix, name), "count", "event", [stats["count"]], "lower"))
            report.add(hc.result("%s/%s" % (prefix, name), "total_duration", "ms", [stats["total"]], "lower"))
        for sname, s in (table.get("intervals_ms") or {}).items():
            if s.get("count"):
                report.add(hc.result("%s/signpost/%s" % (prefix, sname), "median", "ms", [s["median"]], "lower",
                                     {"count": s["count"], "p95": s["p95"], "max": s["max"]}))


def cmd_summarize(args):
    report = hc.Report("xctrace_summarize", {"trace": args.trace})
    summary = summarize_trace(args.trace, args.top)
    report.doc["summary"] = summary
    add_metrics(report, args.name or os.path.splitext(os.path.basename(args.trace))[0], summary)
    report.finish(args.json, args.provisional)


def cmd_sample(args):
    pid = target_pid(args)
    launched = None
    if not pid:
        if not args.command:
            hc.die("give --attach, --kdl-run-dir or -- COMMAND")
        launch = args.command[1:] if args.command[0] == "--" else args.command
        launched = subprocess.Popen(launch, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL)
        pid = launched.pid
        time.sleep(args.warmup)
    report = hc.Report("xctrace_sample", {"pid": pid, "seconds": args.seconds})
    out_txt = os.path.abspath(args.output)
    try:
        summary = run_sample(pid, args.seconds, out_txt, args.top)
    finally:
        if launched:
            launched.terminate()
            launched.wait()
    report.doc["summary"] = summary
    report.finish(args.json, args.provisional)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subs = parser.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--attach", help="pid or exact process name")
        p.add_argument("--kdl-run-dir", help="run directory of agentic/run-dev.sh (contains pid)")
        p.add_argument("--seconds", type=int, default=10)
        p.add_argument("--top", type=int, default=25)
        p.add_argument("--name", default="")
        p.add_argument("--json", default="-", help="summary JSON path (default stdout)")
        p.add_argument("--provisional", action="store_true")
        p.add_argument("command", nargs=argparse.REMAINDER, help="-- COMMAND ARGS to launch")

    r = subs.add_parser("record")
    r.add_argument("--template", default="time")
    r.add_argument("--instrument", action="append", default=[])
    r.add_argument("--env", action="append", default=[], help="VAR=value for a launched process")
    r.add_argument("--output", required=True, help="new .trace path")
    r.add_argument("--force", action="store_true")
    common(r)
    r.set_defaults(func=cmd_record)

    s = subs.add_parser("summarize")
    s.add_argument("trace")
    s.add_argument("--top", type=int, default=25)
    s.add_argument("--name", default="")
    s.add_argument("--json", default="-")
    s.add_argument("--provisional", action="store_true")
    s.set_defaults(func=cmd_summarize)

    p = subs.add_parser("sample")
    p.add_argument("--output", required=True, help="text output of sample(1)")
    p.add_argument("--warmup", type=float, default=1.0, help="seconds before sampling a launched command")
    common(p)
    p.set_defaults(func=cmd_sample)

    d = subs.add_parser("doctor")
    d.set_defaults(func=lambda a: sys.exit(1 if doctor() else 0))

    args = parser.parse_args(argv)
    if shutil.which("xcrun") is None and args.cmd != "sample":
        hc.die("xcrun not found: install Xcode")
    args.func(args)


if __name__ == "__main__":
    main()
