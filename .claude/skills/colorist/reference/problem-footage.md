<!--
SPDX-FileCopyrightText: 2026 huy-ha
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->

# Problem footage

Source here: 8-bit 4:2:0 H.264 S-Log3 at ISO 800-25600. 8-bit log has few code values per stop, so grades must
avoid steep slopes in smooth areas.

## Under-exposure and noise

- Bring the key up to the group with `exposure`. Use `shadows` trims rather than lifting the floor, and keep the
  floor at 2-5 %.
- Noise grows fast above ISO 6400. The renderer's `--denoise auto` applies an ISO table. Denoise belongs on
  scene data before the grade, not at the end.
- Verify noise reduction with a difference view: if object outlines show, it is too strong (smear, "painterly"
  foliage seen in v1 S5).
- Roll off saturation in the shadows: chroma noise lives there.

## Back light and veiling flare

- Signs: p1 well above the group, low contrast, low saturation, a cast from the light source.
- Fix: `flare` (neutral, luminance-based) to bring the floor back, then contrast, then saturation (flare removal
  restores some saturation by itself), then balance.
- Do not white-balance on the flared frame first: the veil carries the light source's colour.
- A face in shadow against a bright sky: exposure for the face up to the group's skin level only if the sky
  stays acceptable. Otherwise a soft face window (needs a capability we do not have yet: see the list).

## Mixed light

- Decide which source is "white", normally the one lighting the subject. Let the other keep its tint (a window goes
  blue in a tungsten room, a lamp stays warm in daylight).
- Signs: the shadow and lit sides of a face at different hues; zone casts that disagree.
- Use zone balance for a cast confined to one zone; use a secondary with a window for a local one.

## Warm practical interiors

- Keep neutrals slightly warm (red a little above green on the wall). Full neutralisation looks wrong.
- The skin qualifier selects wood and walls here: always use face windows.

## Night

- Keep it night: median Y' about 10-25 %, faces readable, lamps warm and bright, sky dark.
- Do not lift everything by a fixed amount: v1 graded most of S5 at dusk brightness while two shots stayed at
  night, a 2-stop jump at the cuts.
- Sodium/orange street light: skin recovers better than other colours; give skin priority.
- Noise: ISO 6400-25600; denoise before grading, accept some grain.

## Clipped highlights

- Map sensor clip to near-white (90-97 %) with a soft shoulder and desaturate it (`clip_desat`, `scene_white`,
  `white_level`). A clipped sky at 80 % grey is the most visible v1 defect (S1, S3).
- One-channel clipping (red lamps) leaves a pink cast: the engine only about halves it; consider a secondary or
  accept it and note it.
- Do not push gain to brighten saturated sources: check the parade per channel.

## Banding from 8-bit sources

- Skies, walls and dark gradients. Check at 1:1 on the render, not on the 960-px cache.
- Avoid strong contrast or saturation increases on smooth areas, and hue-keyed luminance changes.
- Use 65³ LUTs (tetrahedral), 10-bit output; the renderer debands denoised segments; light grain can hide steps.
- The banding risk number is indicative only.
