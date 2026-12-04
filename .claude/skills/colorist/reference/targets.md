<!--
SPDX-FileCopyrightText: 2026 huy-ha
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->

# Targets, with reasons

Units: display Rec.709 / BT.1886 2.4 code values. Y' % = BT.709 luma x 100. 10-bit video code = 64 + 876 x Y'.
"Law" means a delivery requirement. "Convention" means a good default from practice that a scene may override, as
long as the report records the departure.

## Levels

| Quantity | Target | Kind | Reasoning |
|---|---|---|---|
| Darkest meaningful detail (p1 Y') | 2-5 % | convention | The eye is most sensitive to contrast in the shadows. A floor of 0 % throws away texture, and a floor above 6-8 % reads as haze or a milky picture (the v1 reviewers' most common complaint: p1 7-14 %). |
| p1 spread within a lighting group | ±1.5 % | convention (shotmatch "matches" < 1.5, "jarring" ≥ 4) | In a dark room a 3-4 point lift of the floor is clearly visible at a cut. |
| Mid grey (scene 0.18) | about 38 % Y' through the colorsci tone scale (10 % display light) | engine property | The ACES 2.0 tone scale puts grey at 10 nits of 100. Use it as an exposure anchor, not as a rule for every frame. |
| Diffuse white | 80-90 % | convention | Leaves headroom so that speculars can be brighter than paper. |
| Speculars, practicals, sun, clipped sky | 90-98 % | convention; the renderer's headroom knee compresses above 94 % towards 98.5 % | Highlights that stop at 80-85 % read as a grey ceiling (v1 S1/S3 complaint). |
| Single channel at ceiling | none visible in skin or sky | convention | Luma can look fine while red clips in a sunset or a lamp: check the parade. |

## Legal range and tags (law for delivery)

| Check | Requirement | Where it is checked |
|---|---|---|
| Y' and R'G'B' | 64-940 nominal; at most 1 % of the picture outside 20-984 after the EBU R 103 low-pass; no Y' outside 4-1019 | qc.py `levels` |
| Chroma / gamut | R'G'B' inside 0..1 apart from a reported small share | qc.py `gamut` |
| Tags | primaries, transfer and matrix BT.709; range tv; 24000/1001; square pixels | qc.py `tags` |
| Variant | the master is encoded for 2.4; an `apple` variant (1.961) is for QuickTime/Safari viewing only | RENDER.md |

The encoder can overshoot the levels the filter graph produced (seen in v1). Always QC the written file, not the
filter output.

## Saturation

| Quantity | Target | Kind |
|---|---|---|
| Within a lighting group | mean chroma within ±10 % ("matches"), jarring from about 28 % | convention (shotmatch) |
| Basis | compare memory colours both shots share (skin, foliage, sky). Use the whole frame only when there are none | practice |
| Shadows (< ~25 % Y') | lower saturation than the mids; roll it off smoothly, do not cut it to zero | convention: saturated shadows look cheap and show chroma noise |
| Highlights (> ~75 %) | slightly reduced | convention |
| One hue band | its vectorscope extent should not stand clearly beyond every other band | convention: the most saturated region reads as oversaturated even when legal |
| Daylight skin chroma | in this footage the median face OkLCh C is about 0.03-0.05; CIELAB C*ab about 15-25 | measured / literature; v1 S3 skin at C 7-10 was "pale and grey" |

## Colour balance

| Quantity | Target | Kind |
|---|---|---|
| Neutral objects | parade channels equal (a*, b* within ±2 of 0) | convention for neutral light |
| Warm practical interiors | neutrals stay slightly warm (b* about +3 to +6): red slightly above green on the wall | convention: viewers expect lamp light to look warm; full neutralisation looks like daylight |
| Night streets | lamps keep their colour; the scene can sit slightly cool in the shadows | convention |
| Zone balances | as small as possible; the global move first | practice: independent shadow and highlight casts look "video" and oversaturate the extremes |
| Green / magenta | very small moves; the eye punishes magenta in faces most | practice |

## Contrast

- Pivot at scene grey (0.18) so that the subject's key does not move.
- The p10-p90 range should match within a group (shotmatch: dL* < 3 matches, ≥ 8 jarring). Content changes it
  (sky in frame or not), so judge against shared objects.
