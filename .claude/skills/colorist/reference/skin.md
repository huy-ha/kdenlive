<!--
SPDX-FileCopyrightText: 2026 huy-ha
SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
-->

# Skin tones: the method

Skin work here is measurement of pixel colours inside face regions. It never involves identifying a person or
inferring anything about them. Describe subjects as "adult", "baby", "dog".

## What is known

- Across complexions the **hue** of skin varies little. Melanin mainly changes lightness and chroma, and blood
  (haemoglobin) adds redness. In CIELAB the mean skin hue is about 58-62° for very different groups (large published
  surveys). On the BT.709 Cb/Cr vectorscope, skin falls at about 115-135°, centred at 122-125°.
- The **skin-tone line** that scopes draw (123° in our convention, `scopes.SKIN_TONE_LINE_DEG`) is a guide. The
  old NTSC I axis transformed into BT.709 Cb/Cr is really about 130.5°. Pulling skin there would push it toward
  orange. Import the constant and never hard-code an angle.
- A face that leans a few degrees toward red or toward yellow can be perfectly right. What signals a problem is a
  **bend** (lit and shadow skin at different hues: mixed light), a **split** (two clusters), or a face clearly
  outside the scene's other faces.
- Babies are redder (more visible blood flow) than adults. Do not push them toward yellow: it reads unhealthy. Do
  not draw any health conclusion.
- People prefer skin slightly more saturated than measured reality, but with a narrow hue tolerance (a few degrees).

## Levels (convention, medium confidence)

| Skin, lit side, evenly lit | Y' |
|---|---|
| Light complexion | 55-70 % |
| Medium | 45-60 % |
| Dark | 30-45 % |
| Shadow side | 1-2 stops under the lit side |
| Night exteriors | 30-45 % for light skin |

Use these to sanity-check exposure, not to re-expose a shot around a face. The scene's mid grey stays where the
light put it.

## Procedure

1. **Primary first.** Exposure, black, neutral balance on true neutrals. Most skin problems disappear here.
2. **Measure.** Use skin.py: Vision face boxes → landmark-refined skin mask → hue angle, chroma, Y', stops relative
   to the scene, per face and pooled per shot, on several frames across the segment. Open the mask sheet and check
   that the masks are on skin (not hair, glasses frames, a printed shirt, hands covering a face). Distrust faces under
   about 24 px and low-confidence or "unstable" faces.
3. **Compare with the scene, not with the line.** The scene reference is the median of the trusted shots in the
   edit. Flags: hue ≥ 4° from the scene, ≥ 12° from the line, ≥ 0.5 stop from the scene's skin exposure, chroma
   below 0.7x or above 1.4x the scene.
4. **Global or local?** If the surround moved the same way as the skin, the cast is global, so fix `neutral` (the
   whole frame was off). If only skin moved, the light on the face differs: use a skin secondary.
5. **Hue before saturation**, as two separate moves.
6. **Secondary.** OkLCh qualifier fitted to the shot's own skin pixels, **limited by face windows** in warm rooms
   (wood, sand and walls share skin hue). Hue shift at most about 5-10°, chroma gain 0.8-1.25. Re-measure, because
   suggestions are one step of an iteration (re-run after applying; on S3 two passes took the hue spread from 24°
   to 5°).
7. **Look check.** After a look is applied, measure again. A cool or desaturated look should move skin *less* than
   the environment. Keep skin chroma at least ~70-80 % of its base value, and keep it in the hue band.
8. **Perception check.** Put the two shots side by side as whole frames. A different background colour changes how
   the same skin looks. A small compensation is allowed; record it as a judgement call.

COMMANDS (session): `$PY colorist.py compare skin`; `$PY colorist.py secondary show 2 skin --faces`;
`$PY colorist.py secondary add 2 skin hue_shift=2 chroma_gain=0.95 --note WHY`. Lower level: `$PY skin.py report --edl EDL --grades G --out DIR --overlays`; `$PY skin.py measure --clip C --grades G
--overlays DIR [--frames 3,5]`; apply `suggestion['secondary']` by appending to `grade['secondaries']`.

## Never

- Force every face onto 123°, or make every face the same colour.
- Turn skin magenta (worst) or green (overshoot after removing magenta).
- Fix skin on one frame of a moving shot.
- Let a skin qualifier select the room. Always look at the matte.
- Smooth texture or remove all shine (not part of this pipeline; if it ever is, keep it very subtle).
- Re-expose the whole shot to hit a skin level when the scene's light says otherwise.
- Infer ethnicity, age beyond adult/baby, or health. Do not send faces anywhere.
