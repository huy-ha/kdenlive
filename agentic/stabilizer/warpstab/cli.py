"""Command line (stable interface; run through ./warpstab.sh which pins the dependencies).

    warpstab.sh analyse INPUT --out CLIP.wsa [--squeeze 1.6]
    warpstab.sh solve   CLIP.wsa --out CLIP.wsw [controls]
    warpstab.sh render  INPUT CLIP.wsw OUT.mp4 [--renderer metal|cpu]
    warpstab.sh run     INPUT --out DIR [controls] [--analysis CLIP.wsa] [--renderer ...] [--no-render]

controls: --result smooth|no_motion  --smoothness 0-100  --method position|similarity|perspective|mesh
          --framing stabilize_only|crop|crop_autoscale|synthesize_edges  --max-scale 1.0-1.6
          --crop-vs-smooth 0-100  --rolling-shutter auto|off  --squeeze 1.0-2.0  --distortion-floor 0.965

run writes DIR/analysis.wsa, DIR/warp.wsw, DIR/stabilized.mp4, DIR/warp.json (harness format: per-frame
scale), DIR/timings.json and DIR/log.txt. Exit status 0 on success, 2 on bad arguments, 1 on failure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np

from . import pipeline, render as rnd, warpfile
from .common import LEVEL_NAMES, LOG, log
from .params import FRAMINGS, METHODS, RESULTS, ROLLING, Params
from .videoio import probe


def _controls(ap):
    ap.add_argument("--result", choices=RESULTS, default="smooth")
    ap.add_argument("--smoothness", type=float, default=50)
    ap.add_argument("--method", choices=METHODS, default="mesh")
    ap.add_argument("--framing", choices=FRAMINGS, default="crop_autoscale")
    ap.add_argument("--max-scale", type=float, default=1.5)
    ap.add_argument("--crop-vs-smooth", type=float, default=50)
    ap.add_argument("--rolling-shutter", choices=ROLLING, default="auto")
    ap.add_argument("--squeeze", type=float, default=1.0)
    ap.add_argument("--distortion-floor", type=float, default=0.965)


def _params(a):
    return Params(result=a.result, smoothness=a.smoothness, method=a.method, framing=a.framing,
                  max_scale=a.max_scale, crop_vs_smooth=a.crop_vs_smooth, rolling_shutter=a.rolling_shutter,
                  squeeze=a.squeeze, distortion_floor=a.distortion_floor).validate()


def do_analyse(inp, out, squeeze, timers):
    info = probe(inp)
    A = pipeline.analyse(inp, info, squeeze, timers)
    warpfile.write_analysis(out, A, warpfile.source_key(inp, info))
    return A, info


def do_solve(A, p, out, src_key, timers):
    R = pipeline.solve(A, p, timers)
    warpfile.write_warp(out, R, A, p.to_dict(), src_key, p.framing)
    return R


def do_render(inp, warp, outp, renderer, timers):
    h, a = warpfile.read_warp(warp)
    info = probe(inp)
    nh = rnd.neighbour_h(a["P"].astype(np.float64), 12) if h["framing"] == "synthesize_edges" else None
    rnd.render(inp, outp, info, a["U"].astype(np.float64), float(a["scale"][0]), h["framing"], float(h["crop_k"]),
               timers, renderer=renderer, neigh_h=nh)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="warpstab", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("analyse"); s.add_argument("input"); s.add_argument("--out", required=True)
    s.add_argument("--squeeze", type=float, default=1.0)
    s = sub.add_parser("solve"); s.add_argument("analysis"); s.add_argument("--out", required=True); _controls(s)
    s = sub.add_parser("render"); s.add_argument("input"); s.add_argument("warp"); s.add_argument("output")
    s.add_argument("--renderer", choices=["metal", "cpu"], default="metal")
    s = sub.add_parser("run"); s.add_argument("input"); s.add_argument("--out", required=True); _controls(s)
    s.add_argument("--analysis", default=None); s.add_argument("--renderer", choices=["metal", "cpu"], default="metal")
    s.add_argument("--no-render", action="store_true")
    a = ap.parse_args(argv)
    timers = {}
    t0 = time.perf_counter()
    try:
        if a.cmd == "analyse":
            do_analyse(a.input, a.out, a.squeeze, timers)
        elif a.cmd == "solve":
            A = warpfile.read_analysis(a.analysis)
            do_solve(A, _params(a), a.out, A.get("source") or {}, timers)
        elif a.cmd == "render":
            do_render(a.input, a.warp, a.output, a.renderer, timers)
        else:
            p = _params(a)
            os.makedirs(a.out, exist_ok=True)
            info = probe(a.input)
            if a.analysis:
                A = warpfile.read_analysis(a.analysis)
                if abs(A["squeeze"] - p.squeeze) > 1e-6:
                    log(f"warning: analysis squeeze {A['squeeze']} differs from --squeeze {p.squeeze}; using the analysis")
            else:
                A = pipeline.analyse(a.input, info, p.squeeze, timers)
                warpfile.write_analysis(os.path.join(a.out, "analysis.wsa"), A, warpfile.source_key(a.input, info))
            wf = os.path.join(a.out, "warp.wsw")
            R = do_solve(A, p, wf, warpfile.source_key(a.input, info), timers)
            T = len(R["Un"])
            json.dump(dict(scale=[R["S"]] * T, params=p.to_dict(), levels=[LEVEL_NAMES[int(x)] for x in A["level"]],
                           required_scale=[round(float(x), 4) for x in R["required"]], warp_file="warp.wsw"),
                      open(os.path.join(a.out, "warp.json"), "w"))
            if not a.no_render:
                do_render(a.input, wf, os.path.join(a.out, "stabilized.mp4"), a.renderer, timers)
            timers["total"] = time.perf_counter() - t0
            json.dump(dict(stages_s={k: (round(v, 3) if isinstance(v, float) else v) for k, v in timers.items()},
                           frames=T, width=info["w"], height=info["h"], analysis=[A["aw"], A["ah"]],
                           per_frame_ms={k: round(1000 * v / max(T, 1), 2) for k, v in timers.items() if isinstance(v, float)},
                           note="wall-clock on a shared, busy machine (approximate); OpenCV 4 threads"),
                      open(os.path.join(a.out, "timings.json"), "w"), indent=1)
            with open(os.path.join(a.out, "log.txt"), "w") as f:
                f.write("\n".join(LOG) + "\n")
    except (ValueError, FileNotFoundError) as e:
        print(f"warpstab: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
