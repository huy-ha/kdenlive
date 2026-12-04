<!--
SPDX-FileCopyrightText: 2026 huy-ha
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->

# Looks and options for the artist

The look is the artist's. Your job is to make good options fast, describe them plainly, and keep them technically
sound.

## Before making options

- The base must be matched and legal. Options over an unmatched base compare noise.
- Pick 2-3 representative frames per group (the hero, a face shot, the hardest shot such as night or backlight).

## Making options

- 3-5 variants, all on the **same frames**, at final framing, labelled, in one grid together with the base ("no
  look"). Same order and labels in every grid.
- Spread them along meaningful axes, not five versions of the same thing. For example:
  - *Natural*: the matched base, a soft shoulder, nothing else.
  - *Warm / golden*: warmer highlights, mids nudged back toward neutral so skin does not go orange, neutral shadows.
  - *Cool / calm*: cooler shadows and mids, skin held in band, slightly lower saturation.
  - *Filmic soft*: gentler contrast toe, highlight roll-off, restrained saturation (`looks/filmic-soft.json`).
  - *Warm pastel family* (after the palette of "Her"; daylight, people, a park): `warm-pastel` (closest to the
    reference), `warm-pastel-gentle` (same palette, half the tone curve and tint), `sunlit-olive` (grass to a warm
    olive, more colour kept), `soft-coral` (softest). Measured facts for each are in `LOOKS.md`.
  - *Rich contrast*: more mid contrast, mid saturation up, shadow saturation rolled off.
- Offer each at two strengths (e.g. 0.5 and 1.0). `looks.options(base_grade)` gives both as grade references.

## Describing options

Use words a filmmaker uses plus one measured fact, and say what happens to faces:
"Warm: highlights golden, shadows clean; skin +3° toward yellow, chroma +8 %; whites stay under 95 %."
No jargon without a translation. Never call one option "correct": say which one keeps skin closest to the base.

## Keeping skin believable under a look

- Measure skin before and after: hue within about 5° of the base, chroma at least ~75 % of the base.
- A white-balance shift in a look should move skin less than the rest (the look's `skin` protection).
- Cold-warm contrast (warm skin against a cooler world) separates the subject. That is a creative option, not a
  default.

## After the choice

- Apply one look reference per group at one strength. Record the artist's words verbatim in the report (taste
  data).
- Re-check every match after the look, because looks reveal mismatches.
- Refining by prompt: translate the request into one or two parameters, show before/after, and report the parameter
  change.
- Glow and grain are not part of the LUT (the ffmpeg filtergraph adds them). Render with `--lut-size 65` when a look
  is active. Do not add `--grain` on top of a look that has grain.

COMMANDS (session): `$PY colorist.py look list`; option grid: `$PY colorist.py look options --shots 2,5 --rows current,look:filmic-soft@0.5,look:filmic-soft@1`;
`$PY colorist.py look attach NAME --strength S --note WHY`. Lower level: `$PY looks.py list | validate X | chart --look X --out c.png | apply IMG --look X --strength S --grades G
--clip C --out o.png`.
