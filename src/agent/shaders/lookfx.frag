// SPDX-FileCopyrightText: 2026 huy-ha
// SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
//
// The spatial part of a look (LOOKS.md "spatial": glow / halation and grain) on an already graded picture, for the
// look-compare card (README 16). It follows looks.filtergraph, the render's version, as closely as one pass allows:
//  - glow: bright pass (v - threshold) / (1 - threshold) of the picture, blurred (sigma = radius at 1080 lines), tinted
//    and screen-blended with opacity `glowAmount`. The blur reads the mipmapped picture at the level whose texel is
//    about one sigma and sums a 5 x 5 Gaussian of taps one sigma apart; the bright pass is taken on those taps (the
//    render takes it before the blur: around small bright points the preview's glow is a little weaker).
//  - grain: monochrome, identical in R, G and B, std about 0.6 x amount (the render's noise after its blur), cells of
//    `grainCell` screen pixels (the grain size at the picture's shown height). Static (one seed), not temporal.
//  - ceiling guard: out = min(result, max(before, ceiling)) per channel, as the render's.
#version 440

layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float glowAmount;    // 0 = no glow
    float glowThreshold;
    float glowSigma;     // blur sigma in texture coordinates (vertical)
    float aspect;        // picture width / height (horizontal taps are divided by it)
    float lod;           // mip level whose texel is about one sigma
    float grainAmount;   // 0 = no grain
    float grainCell;     // grain cell in screen pixels
    float ceiling;       // the look's white (code value); 1 = none
    vec4 tint;
};

layout(binding = 1) uniform sampler2D source;

float hash(vec2 p)
{
    return fract(sin(dot(p, vec2(12.9898, 78.233))) * 43758.5453);
}

void main()
{
    vec2 uv = qt_TexCoord0;
    vec3 c = texture(source, uv).rgb;
    vec3 o = c;
    if (glowAmount > 0.0) {
        vec3 acc = vec3(0.0);
        float w = 0.0;
        for (int i = -2; i <= 2; ++i) {
            for (int j = -2; j <= 2; ++j) {
                vec2 d = vec2(float(i) / aspect, float(j)) * glowSigma;
                float wt = exp(-float(i * i + j * j) / 2.0);
                vec3 s = textureLod(source, uv + d, lod).rgb;
                acc += clamp((s - glowThreshold) / max(1.0 - glowThreshold, 1e-3), 0.0, 1.0) * wt;
                w += wt;
            }
        }
        vec3 g = clamp(acc / w * tint.rgb, 0.0, 1.0);
        vec3 screen = 1.0 - (1.0 - o) * (1.0 - g);
        o = mix(o, screen, clamp(glowAmount, 0.0, 1.0));
    }
    if (grainAmount > 0.0) {
        vec2 cell = floor(gl_FragCoord.xy / max(grainCell, 1.0));
        // sum of three uniforms: close to Gaussian, std 1 after the factor 2
        float n = (hash(cell) + hash(cell + 17.31) + hash(cell + 41.7) - 1.5) * 2.0;
        o += vec3(n * grainAmount * 0.6);
    }
    o = min(o, max(c, vec3(ceiling)));
    fragColor = vec4(clamp(o, 0.0, 1.0), 1.0) * qt_Opacity;
}
