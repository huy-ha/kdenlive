"""Golden-metric regression tests on two short real segments (5 s of harness clips d1 and d4).

Only metrics are stored (tests/golden/golden.json), never footage. The segments are cut from the harness'
960x540 clips on the fly into the pytest temp dir. Regenerate after an intended change with
    WS_UPDATE_GOLDEN=1 ../run_tests.sh -k golden
"""
from __future__ import annotations

import json
import os
import subprocess

import numpy as np
import pytest

from warpstab import pipeline
from warpstab.params import Params
from warpstab.smooth import path_jitter_px
from warpstab.videoio import probe

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.path.normpath(os.path.join(HERE, "..", "..", "harness", "clips", "dev"))
GOLDEN = os.path.join(HERE, "golden", "golden.json")
SEGMENTS = {"d1_shake": ("d1_C0077_shake.mp4", 60, 120), "d4_subject": ("d4_C0068_subject.mp4", 0, 120)}
TOL = 0.03          # relative; the pipeline is deterministic, this only absorbs library rounding


def metrics(path):
    info = probe(path)
    A = pipeline.analyse(path, info, 1.0, {})
    R = pipeline.solve(A, Params().validate(), {})
    Hd = A["ah"]
    return dict(frames=int(len(R["Un"])), scale=float(R["S"]), required_max=float(R["required"].max()),
                mesh_pairs=int((A["level"] == 4).sum()),
                raw_path_jitter_px=path_jitter_px(R["sim_raw"], Hd, A["fps"], A["aw"] / Hd),
                smooth_path_jitter_px=path_jitter_px(R["sim_smooth"], Hd, A["fps"], A["aw"] / Hd),
                mean_abs_U=float(np.abs(R["Un"]).mean()), max_abs_U=float(np.abs(R["Un"]).max()))


@pytest.mark.parametrize("name", sorted(SEGMENTS))
def test_golden(name, tmp_path):
    fn, start, n = SEGMENTS[name]
    src = os.path.join(HARNESS, fn)
    if not os.path.exists(src):
        pytest.skip("harness clips not available")
    seg = str(tmp_path / f"{name}.mp4")
    subprocess.run(["/opt/homebrew/bin/ffmpeg", "-v", "error", "-y", "-i", src, "-vf",
                    f"select=between(n\\,{start}\\,{start + n - 1}),setpts=N/FRAME_RATE/TB", "-an", "-c:v",
                    "libx264", "-crf", "10", "-g", "12", "-bf", "0", seg], check=True)
    m = metrics(seg)
    print(name, json.dumps(m))
    gold = json.load(open(GOLDEN)) if os.path.exists(GOLDEN) else {}
    if os.environ.get("WS_UPDATE_GOLDEN") or name not in gold:
        gold[name] = m
        json.dump(gold, open(GOLDEN, "w"), indent=1, sort_keys=True)
        pytest.skip("golden written")
    g = gold[name]
    assert m["frames"] == g["frames"] and abs(m["mesh_pairs"] - g["mesh_pairs"]) <= 3
    for k in ("scale", "required_max", "raw_path_jitter_px", "smooth_path_jitter_px", "mean_abs_U", "max_abs_U"):
        assert m[k] == pytest.approx(g[k], rel=TOL, abs=0.01), k
    # absolute quality floors, independent of the stored numbers
    assert m["smooth_path_jitter_px"] < 0.35 * m["raw_path_jitter_px"] + 0.05
    assert m["scale"] <= 1.5 + 1e-6
