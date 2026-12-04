# scopes.py: the colourist's measuring instruments

Input: a display-referred picture, a float array H x W x 3 of Rec.709 code values in the range 0..1 (BT.1886, gamma 2.4).
Each instrument has a `render_*` function that returns an RGB uint8 image and a `measure_*` function that returns a JSON dict.
An optional `mask` (H x W, bool or weights) applies everywhere (false colour darkens the picture outside it; `mask_from_boxes` builds one from normalised Vision boxes; an all-zero mask raises ValueError). A rectangular region of interest is applied by cropping first (`crop_roi(img, roi, frac=True/False)`, or `--roi` pixels / `--roi-frac` fractions), so the waveform stays column-accurate.

**Entry sanitising** (`prepare`, used by `scope_sheet` and `measure_all`): NaN / inf values are set to 0 and counted (`analysis.nonfinite_pixels` in the JSON); pictures wider than the limit are box-averaged by an integer factor (`analysis.decimation`): `scope_sheet` analyses at <= 960 px wide (`SHEET_MAX_WIDTH`), `measure_all` at <= 1920 px (`MAX_ANALYSIS_WIDTH`); pass `max_width=None` for full size. Decimation averages noise down and softens single-pixel clipping, so measure noise / clipping at full size when it matters.

## Conventions and units
- Y' = 0.2126 R' + 0.7152 G' + 0.0722 B' (BT.709 weights on code values). "%" means Y' x 100. 10-bit video-range code = 64 + 876 Y'.
- Cb = (B'-Y')/1.8556 and Cr = (R'-Y')/1.5748, each in -0.5..0.5. Chroma radius = sqrt(Cb² + Cr²).
- Vectorscope angles are in degrees, counter-clockwise from +Cb (Cb to the right, Cr up). Bar angles: R 102.9, Mg 49.7, B 354.8, Cy 282.9, G 229.7, Yl 174.8.
- Perceptual hue is the OkLCh hue of the linear display colour (Ottosson OkLab).
- Lab means CIELAB D65 of the decoded (gamma 2.4) BT.709 colour.

## Loading
- `load_image(path)`: reads PNG or JPEG.
- `grab_frame(video, t, width)`: one frame via ffmpeg, BT.709 matrix, 16-bit.
- `graded_frame(cache, clip, t, grade, squeeze)`: takes the cached S-Log3 frame nearest to t (frame N is at t = N-1 s) and runs it through `colorsci.bake_lut(grade, 33)` and `apply_lut` (trilinear interpolation; render.py uses tetrahedral). Anamorphic clips are then de-squeezed and side-cropped to 3840:1608, as render.py does.

## Instruments
1. **Waveform** (`render_waveform`, `measure_waveform`)
   - The scope's x is the picture column. Pictures wider than 1280 px are binned by an integer factor, which the title states.
   - Graticule: 0-100 % on the left, 10-bit codes on the right, and dashed red lines at 2 % and 98 %.
   - Brightness shows pixel density with gamma 0.45. Any occupied bin is at least 20 % bright.
   - Option: `rgb_overlay=True`.
   - Numbers: floor (p0.5), median and ceiling (p99.5) for Y', R, G and B; the same for Y' per third of the picture (left / centre / right); parade offsets R-G and B-G at the floor, median and ceiling (a cast shows here).
2. **Parade** (`render_parade`): R | G | B waveforms, each compressed to a third of the width.
3. **Vectorscope** (`render_vectorscope`, `measure_vectorscope`)
   - Graticule: Cb/Cr chroma-radius rings at 0.1-0.5, labelled 'r=0.10' etc. on the 320° diagonal (clear of the edge arrows; they are NOT the 75 % targets); target boxes for the 75 % bars (±3°, ±5 % of the radius); crosses for the 100 % bars; the skin-tone line.
   - Options:
     - `zoom` 1, 2, 4 (8 by hand) or `'auto'`: the largest of 1/2/4x at which the p99 chroma radius fits in 90 % of the plot. The sheet uses auto (its JSON says `vectorscope.sheet_zoom`). Targets that fall off the plot are drawn as labelled arrows (`R>`) on the edge in their direction;
     - `hue_colour` (each trace point gets the mean colour of the pixels in it);
     - `band` = shadows / mids / highlights (smooth bands: shadows fade out from 15 % to 40 %, highlights fade in from 55 % to 80 %, mids are the rest);
     - `mask`.
   - The trace is dilated 3x3 so that flat colours stay visible.
   - Numbers:
     - `centre_of_mass`: mean (Cb, Cr). A cast moves it off the origin.
     - `chroma_weighted_mean`: Σ|c|c / Σ|c|, the direction the saturated content leans.
     - `mean_chroma`, radius percentiles (p50/90/99/99.9), `max_radius`.
     - `sector_energy`: share of Σ|c| per bar colour, each pixel going to the NEAREST bar angle. The sectors are unequal (the bars are not 60° apart in BT.709 Cb/Cr); the R/Yl border is at 138.8°, so a 150° orange counts entirely as Yl. Use `skin_line_energy_pm10deg` or the OkLCh hue sectors for orange / skin.
     - `skin_line_energy_pm10deg`.
   - **Skin-tone line.** The target constant is `SKIN_TONE_ANGLE_DEG = 123.0` (alias `SKIN_TONE_LINE_DEG`, the name skin.py imports). It is the line drawn and measured against, project-wide.
     - Why 123° in BT.709 Cb/Cr: measured skin colours land there (sRGB 0.80/0.60/0.50 at 124.9°, 0.55/0.38/0.30 at 123.9°, 0.35/0.22/0.16 at 123.5°), and component vectorscopes draw the line there.
     - Origin: the traditional line is the NTSC I axis (FCC YIQ, I = 0.596R'-0.274G'-0.322B'), which sits at 123° on a composite U/V scope (U/V rotated by 33°). Converted colorimetrically into BT.709 Cb/Cr the pure +I direction is at 130.45° (BT.601: 132.4°), 6-7° toward yellow of real skin. It is exported as `SKIN_TONE_I_AXIS_DEG` for reference only; pulling skin toward it would push skin orange/yellow. (Round 1 used 130.45 as the target; changed in round 2.)
     - Import the constant (`from scopes import SKIN_TONE_LINE_DEG`) rather than hard-coding an angle.
4. **Histograms** (`render_histograms`, `measure_histograms`)
   - Y', R, G and B, with a sqrt vertical scale.
   - Each has a clipped share (≥ 254.5/255), a crushed share (≤ 0.5/255) and a mean.
5. **Tonal-zone balance** (`measure_tonal_balance`)
   - For each band (shadows / mids / highlights), it averages the low-saturation pixels only (Y' > 2 %, no channel at or above 99.5 %). "Low saturation" is within 0.05 of the band's OWN neutral centre, found by mean shift (`neutral_selection`) from two seeds, the origin and the band's median (Cb, Cr) among pixels with radius < 0.15. The origin cluster wins unless the median cluster is 5x heavier (`ORIGIN_PREFERENCE`). So a strong cast (greys pushed beyond 0.05) is measured, not dropped (round 1 read a (-0.06, +0.055) cast as "neutral").
   - Flags per band: `cast exceeds neutral radius` (centre > 0.05 from the origin: either a strong cast, or the band holds no greys and this is its dominant low-chroma colour, e.g. foliage in a night street frame: look at the picture); `few neutral pixels`. `share_of_band` says how much of the band was used. The sheet prints `[strong cast or no greys: check picture]`.
   - The bands are smooth weights. A cast confined to a narrow Y' range reads as its band-weighted mean: a cast only in 30-70 % Y' reads about 87 % of its size in "mids" (this is the band definition, verified exactly against the band-weighted expectation). When the cast cluster has separated from the band's neutral pixels (strong cast), the reading is the cast cluster itself.
   - Outputs per band: mean Cb, Cr, CIELAB a*, b*, mean Y' and a named cast. The named directions are red, orange (near the skin line), yellow, … and the name also says warm or cool.
   - Neutral = 0. A cast in one zone shows only in that zone. This is the bottom / middle / top of the parade, as numbers.
   - Computed on every second pixel in each direction.
6. **False colour** (`render_false_colour`, `measure_false_colour`)
   - Scale (`FALSE_COLOUR_SCALE`, % Y'):

     | Range (% Y') | Colour | Meaning |
     |---|---|---|
     | < 2 | purple | crushed |
     | 2-10 | blue | black detail |
     | 10-20 | light blue | deep shadow |
     | 35-42 | green | mid grey (18 % card ≈ 38 % with the colorsci tone scale) |
     | 52-62 | pink | typical skin key |
     | 80-92 | yellow | bright |
     | 92-98 | orange | near clip |
     | ≥ 98 | red | clipping |
     | other ranges | grey | picture luma |

   - Overlays:
     - white zebra: any channel ≥ 99.5 %;
     - purple zebra: Y' < 1 %;
     - magenta hatching: "gamut edge", meaning a channel pinned at 0 or 1 while Y' is 5-95 %, or any value outside 0..1 in unclipped float input.
   - A key is drawn under the picture.
   - Numbers: share of the picture per zone, clipped share, crushed share, gamut-edge share.
7. **Hue distribution** (`measure_hue`, `render_hue`)
   - Chroma-weighted OkLCh hue histogram (72 bins of 5°) and the share of chroma per sector:

     | Sector | Starts at |
     |---|---|
     | red | 350° (wraps past 0°) |
     | orange | 45° |
     | yellow | 85° |
     | green | 125° |
     | cyan | 170° |
     | blue | 230° |
     | purple | 280° |
     | magenta | 312° |

   - `tint_vs_luma`: the mean Cb and Cr (x1000) of near-neutral pixels (within 0.05 of each band's own neutral centre, as in tonal balance) in ten Y' bands. This shows things like "teal shadows, warm highlights".
   - The render exaggerates the tint strip x4.
   - Computed on a quarter of the pixels.
8. **Level statistics** (`measure_levels`)
   - Y' percentiles 0.1 … 99.9 in % and in 10-bit codes. They come from an 8192-bin histogram, so resolution is about 0.012 %.
   - Share of pixels below 2 % and above 98 %; mean Y'; saturation (chroma radius) mean, p50, p95 and p99.
   - **Noise**: Immerkær's Laplacian estimator on the flattest 50 % of pixels (flatness judged on a smoothed picture). Bands: shadows 5-25 %, mids 30-70 %. Reported in % and in 10-bit codes.
   - **Banding**: where the picture is a smooth gradient, it reports:
     - the share of the frame (of the masked area, with a mask) that is smooth gradient;
     - the noise there, in 8-bit steps;
     - the share of exactly flat neighbour pairs;
     - the median nonzero step in 10-bit codes;
     - `mean_plateau_px` = 1 / (1 - flat share): the mean width of runs of identical values along a row;
     - a risk rating (indicative heuristic) based on EVIDENCE OF STEPS, not on smoothness alone: high if smooth area > 10 %, flat share >= 0.85 (plateaus of about 7 px or more) and median step >= 2 10-bit codes; medium if smooth > 5 %, flat >= 0.75, step >= 1.5; otherwise low. `smooth_gradient_share` is reported separately and is not a defect by itself. A clean float ramp reads low; an undithered 8-bit shallow ramp (bands about 15 px wide) reads high; the same ramp with 1.5-code noise reads low (plateaus about 1 px). The ten real graded cached frames read low (plateaus 1-3.5 px: noise flickers between codes, no visible contours).
9. **Scope sheet** (`scope_sheet(img, mask=None, title=…, only=…, vs_zoom='auto', max_width=960)`)
   - About 1500 px wide: title, then picture + hue-coloured vectorscope, then waveform + key numbers, then parade.
   - `only` can add falsecolour, histograms and hue.
   - Returns the image and `measure_all()` numbers.

## Command line
```
python scopes.py IMAGE_OR_VIDEO [--time S] [--width 960 (default; 0 = native)] --out PREFIX
python scopes.py C0077 --time 8 --grade grades.json --cache CACHE [--clip C0077@2] [--squeeze squeeze.json] --out PREFIX
  [--roi x,y,w,h (pixels) | --roi-frac x,y,w,h (fractions)] [--mask MASK.png | --mask boxes:x,y,w,h;...]
  [--only waveform,waveform_rgb,parade,vectorscope,vectorscope2x,vectorscope4x,vectorscope_auto,
   vectorscope_shadows,vectorscope_mids,vectorscope_highlights,histograms,falsecolour,hue,picture,numbers]
```
It writes PREFIX.png and PREFIX.json. The JSON holds every measure plus timings and `analysis` (non-finite count, decimation). Errors are explicit: `--grade` without `--cache`, an unknown grade id (lists the available ids), a clip without cached frames, a missing input file, an unknown instrument.

## Speed
Round 1 (moderate load): 960x540 sheet 0.19-0.87 s, median about 0.5 s. Round 2 was measured while the shared machine had a load average of 230-280, so every number was inflated: 960x540 real frames 0.25-2.2 s; a 3840x2160 input now 1.3-2.2 s (decimated x4; it was 9.5 s), of which the entry box-average and NaN check take about 0.4 s. The per-instrument costs at that load were levels 0.28 s, vectorscope 0.33 s, hue 0.28 s, tonal 0.12 s, waveform 0.10 s. The CLI grabs video at 960 px by default. Python start-up adds about 0.3 s, and a graded cached frame takes 0.15-1.4 s to load (the LUT bake is cached per grade within a process). Round 3 (load average about 225): the CLI on a cached graded frame took 2.6-2.8 s wall but only 0.5 s user CPU, so the wall time is the machine load, not the code; sub-second at normal load is still unconfirmed this round. Agents making many calls should import the module rather than run the CLI.

## Limitations
- The vectorscope and the parade read code values. Out-of-range float values are only flagged by false colour.
- The banding rating is an indicative heuristic (round 3: it now needs plateaus and steps, not just smooth area). Round 2 reported "high" on almost every real frame because it rated smoothness alone. Plateau width is measured horizontally only, and the thresholds were set on synthetic ramps, not validated against viewer judgements on real 4K renders; check the picture before adding deband or grain.
- Lab (`_lab`) is within 0.011 of colour-science (float32 arithmetic), not 0.003 as round 1 stated; OkLab within 1e-4.
- The neutral finder can still take a dominant low-chroma colour for the greys when the frame has almost none (foliage at night, a blue sky field). It flags this; check the picture.
- Noise is measured on 960 px JPEG frames, so compression smoothing makes it lower than in the camera originals.
