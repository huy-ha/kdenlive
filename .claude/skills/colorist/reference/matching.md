<!--
SPDX-FileCopyrightText: 2026 huy-ha
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->

# Shot matching

## Principles

- Match within a **lighting group** to one hero. Correct outliers toward the majority rather than moving everything.
- Use metadata first. Exposure differences from ISO, shutter and aperture inside one light are exact. Apply them
  and then trim by measurement. (v1 ignored this: a 1.64 EV shutter change got 0.73 stop.)
- Match **relationships, not traces**: floor, key, white of shared objects, spread, neutral balance, memory-colour
  chroma. Content changes the waveform's shape, and that is not a mismatch.
- Measure over the part of the shot that is used.
- A pure brightness difference is one exposure move. Do not split it over lift, gamma and gain.
- After exposure and contrast moves, re-check the balance: they bring casts with them, especially in warm and night
  scenes where the "neutrals" carry real colour.

## Order and thresholds (shotmatch.py, CIELAB on the display picture)

| # | Attribute | Move | Matches below | Jarring from |
|---|---|---|---|---|
| 1 | key (median L*) | `exposure` | dL* 2 | 5 (≈ 1/3 stop) |
| 2 | black (p1 Y' %) | `flare` (down) / `black` (up) | 1.5 | 4 |
| 3 | white (p99 L*) / contrast (p10-p90) | `contrast`, highlight placement | 3 | 8 |
| 4 | mid-tone balance (near-neutral a*b*) | `neutral` | dE 2 | 5 |
| 5 | shadow / highlight balance | `balance.shadows/highlights` | dE 3 / 2 | 8 / 5 |
| 6 | saturation (ln ratio of mean C*) | `saturation` | 0.10 | 0.25 |
| 7 | skin (a*b*) | secondary or neutral (see skin.md) | dE 2.5 | 6 |
| - | foliage, sky (advisory) | secondary | dE 3 | 7 |

The thresholds come from image-level just-noticeable differences (about dE*ab 2.2 for whole-image shifts) and
acceptability (about twice that). They are engineering choices that have not been measured with observers on this
footage. A sequential cut is less sensitive than a split screen.

## Procedure per shot

1. Compare hero and shot (wipe or side by side, both through their grades, same framing pipeline) and read the
   attribute table.
2. Apply the top non-advisory move only, or let `--refine` iterate. Moves marked `deferred` wait until exposure,
   neutral and saturation have been applied. A `choice` is a decision for you or the artist, made by looking at the
   picture.
3. Re-measure and repeat. Stop when every core attribute is below "matches" or a remaining difference is explained by
   content. Never accept a low score that comes with warnings.
4. Look at the pair, then at the cut in sequence order (cut strip).
5. Transitional shots (light really changes inside the scene): match each to its neighbours and blend the bridge
   shot's grade at partial strength (about 0.6) rather than forcing it equal.
6. Perceptual size effect: a close-up can look more colourful than the wide at equal measured saturation. A small
   trim is acceptable when recorded.

COMMANDS (session): `$PY colorist.py match A B [--refine 4]`, then `--apply --note WHY`; `$PY colorist.py view A --vs B --mode side`;
`$PY colorist.py copy A B --params look --note WHY`. Lower level: `$PY shotmatch.py compare A@t0-t1 B@t0-t1 --grades G --refine 4 --picture cmp.png --out cmp.json`;
`$PY shotmatch.py splitscreen A B --grades G --split 0.5 --out split.png`; `$PY shotmatch.py sequence EDL --grades G --out DIR`.

## Grade management

- Keep the per-shot base (match) and the shared look separate. Copy only the look reference between shots, never a
  whole grade (the source's balance comes along).
- A segment-specific grade id (`C0087@2`) is right when one clip is cut into shots with different framing or light.
- Pool segments that share a grade before deciding a correction, so that it is applied once.
