"""Premiere-style controls -> reference parameters (native: the effect's MLT properties).

| Premiere Warp Stabilizer      | here (CLI flag)                    | meaning in this implementation                          |
|-------------------------------|------------------------------------|---------------------------------------------------------|
| Result: Smooth Motion         | --result smooth (default)          | zero-phase low-pass camera path, cut-off by Smoothness  |
| Result: No Motion             | --result no_motion                 | path driven to a constant (0.02 Hz, lam1 = lam2) within |
|                               |                                    | the crop constraints; Maximum Scale still caps the zoom |
| Smoothness (%) 0-100+         | --smoothness 0-100 (50)            | path cut-off f_c = 2^(-s/50) Hz: 1 / 0.5 / 0.25 Hz      |
| Method: Position              | --method position                  | translation only (rotation and scale left as shot)      |
| Method: Position, Scale, Rot. | --method similarity                | global similarity path, no local warp                   |
| Method: Perspective           | --method perspective               | similarity path + one homography per frame for the     |
|                               |                                    | local residual (no per-cell freedom)                    |
| Method: Subspace Warp         | --method mesh (default)            | 16x16 mesh (MeshFlow + ASAP rigidity), the full method |
| Framing: Stabilize Only       | --framing stabilize_only           | moving black borders, no zoom                           |
| Framing: Stabilize, Crop      | --framing crop                     | common window masked, no zoom                           |
| Framing: Stabilize, Crop,     | --framing crop_autoscale (default) | one constant zoom per clip = worst frame's need          |
|   Auto-scale                  |                                    |                                                         |
| Framing: Stabilize, Synthesize| --framing synthesize_edges         | holes filled from +-12 stabilised neighbours + Telea    |
|   Edges                       |                                    | inpainting (CPU only, may ghost on moving subjects)     |
| Auto-scale: Maximum Scale     | --max-scale 1.0-1.6 (1.5)          | hard cap; corrections scaled down smoothly beyond it    |
| Advanced: Crop Less <-> Smooth| --crop-vs-smooth 0-100 (50)        | zoom-budget tolerance (see smooth.global_path)          |
|   More                        |                                    |                                                         |
| Advanced: Rolling Shutter     | --rolling-shutter auto (default)   | affine global model + mesh absorb RS shear / jello      |
|   Ripple: Automatic Reduction |                                    |                                                         |
| Rolling Shutter Ripple: off   | --rolling-shutter off              | anisotropic (shear / stretch) part of the local         |
|                               |                                    | correction removed                                      |
| (no Premiere equivalent)      | --squeeze 1.6                      | anamorphic factor; analysis in de-squeezed geometry     |
| Advanced: Detailed Analysis   | (not exposed)                      | analysis density is fixed (3 corners / 32 px cell)      |
| Synthesize Edge Feather etc.  | (not implemented)                  |                                                         |
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

RESULTS = ("smooth", "no_motion")
METHODS = ("position", "similarity", "perspective", "mesh")
FRAMINGS = ("stabilize_only", "crop", "crop_autoscale", "synthesize_edges")
ROLLING = ("auto", "off")


@dataclass
class Params:
    result: str = "smooth"
    smoothness: float = 50.0
    method: str = "mesh"
    framing: str = "crop_autoscale"
    max_scale: float = 1.5
    crop_vs_smooth: float = 50.0
    rolling_shutter: str = "auto"
    squeeze: float = 1.0
    distortion_floor: float = 0.965

    def validate(self):
        for name, allowed in (("result", RESULTS), ("method", METHODS), ("framing", FRAMINGS),
                              ("rolling_shutter", ROLLING)):
            if getattr(self, name) not in allowed:
                raise ValueError(f"{name}={getattr(self, name)!r} not in {allowed}")
        self.smoothness = float(min(max(self.smoothness, 0.0), 100.0))
        self.max_scale = float(min(max(self.max_scale, 1.0), 1.6))
        self.crop_vs_smooth = float(min(max(self.crop_vs_smooth, 0.0), 100.0))
        if not 1.0 <= self.squeeze <= 2.0:
            raise ValueError("squeeze must be in 1.0..2.0")
        return self

    def to_dict(self):
        return asdict(self)
