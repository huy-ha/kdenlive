<!--
SPDX-FileCopyrightText: 2026 huy-ha
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->

# Reading the instruments

Everything is measured on the graded display picture (`scopes.graded_frame`: cached S-Log3 frame → grade LUT →
de-squeeze/crop). Full details are in `agentic/autoedit/SCOPES.md`.

| Instrument | Answers | Look for |
|---|---|---|
| Luma waveform | where the tones sit, and where in the frame | floor (p0.5), ceiling (p99.5); flat tops = clipping; the bottom piled at 0 = crushing; per-third numbers locate a bright window |
| RGB parade / overlay | casts per tonal zone | tops, bottoms and the neutral object's trace equal height = neutral. Offsets R-G and B-G at floor, median and ceiling |
| Vectorscope | hue and saturation | the near-neutral cluster centred = no cast (a scene dominated by one colour also moves the centre of mass, so check the picture); skin along the skin line; how far each hue reaches. `zoom` changes the apparent saturation: read the zoom factor |
| Vectorscope by band / mask | where a cast lives; skin alone | a bend between shadow and lit skin = mixed light |
| Tonal-zone balance | the parade as numbers | cast per band with a name; "cast exceeds neutral radius" = a strong cast OR no greys in that band: look at the picture |
| tint_vs_luma | split tones | teal shadows, warm highlights |
| False colour | levels at a glance | purple crushed, blue black detail, green mid grey, pink skin key, orange/red near clip |
| Histograms | clipped and crushed shares per channel | single-channel clipping hidden from luma |
| Levels | percentiles, noise, banding | banding `risk` is a heuristic that over-reports: confirm by looking at 1:1 |

Habits:
- Read scopes together with the picture. Locate every odd feature in the frame before acting on it.
- Zoom the waveform to 0-20 % for black balance.
- Do not read saturation off a zoomed vectorscope without the zoom factor.
- For neutral balance, measure regions that should be grey, not the frame average.
- The CLI takes about 3 s per call; for many frames use the in-process API (`scope_sheet`, `measure_all`).

COMMANDS (session): `$PY colorist.py view 2 --scopes [sheet|wave|vector|parade|hist|hue|false]`; `$PY colorist.py measure 2 [--rect x,y,w,h]`
(the rectangle form is the neutral probe: zone, spread, `neutral_delta`, `neutral+=` step). Lower level: `$PY scopes.py CLIP --time T --grade G --cache CACHE [--clip ID] [--squeeze SQ] --out PREFIX`;
`$PY scopes.py IMAGE --out PREFIX` for a rendered still.
