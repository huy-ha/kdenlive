// SPDX-FileCopyrightText: 2026 huy-ha
// SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
//
// Applies a 3D LUT (camera log code values -> display code values) to the source picture.
// The LUT is a 2D half-float RGBA texture of size*size x size texels: texel (r + b*size, g) holds the output for the
// grid point (r, g, b) / (size - 1). Lookups use texelFetch (no sampler filtering), so the interpolation is computed in
// full float precision here and there are no texel-centre or edge-addressing subtleties: grid points are integers.
// Interpolation is tetrahedral when `tetra` > 0.5 (matches ffmpeg's lut3d used for renders), else trilinear (matches
// colorsci.apply_lut).
#version 440

layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float lutSize;   // > 1: a LUT is bound (its grid size is read from the texture); 0 = show the source as is
    float wipe;      // 0..1: graded left of this x, original log right of it; >= 1 = all graded
    float overlay;   // 0 none, 1 clipping (zebra on clipped highlights, blue on crushed blacks), 2 false colour
    float readout;   // test only: 0 normal; 1, 2, 3 = output channel R, G or B as 16-bit (hi byte in R, lo byte in G)
    float tetra;     // 1 = tetrahedral interpolation, 0 = trilinear
    float lineWidth; // wipe line width in texture coordinates
    float steadyR;   // the steady white balance (wbsteady.py) at this frame's time: code offsets on the log R and B
    float steadyB;   // channels in front of the LUT, as the application's colorlevels effect does (0 = none)
    // [recipe] the photo recipe's local Highlights (agentic/autoedit/recipe.py), on the log picture BEFORE the LUT:
    // an EV gain 2 hi gauss(ym, 0, 1.5) [ym >= -4] added as a log-code offset, ym = the edge-aware local mean of the
    // code luminance (a self-guided filter: mean and variance of 5 x 5 taps over the radius, read from the mipmaps)
    float khK;       // 0 = off; else 2 x highlights x 0.07695 (code per unit of the band weight)
    float khConst;   // log2 luminance offset (Kelvin's exposed domain from the S-Log3 code)
    float khRadiusX; // the guided filter's radius in texture coordinates
    float khRadiusY;
    float khEps;
    float khLod;     // mip level whose texel is about half the tap spacing
    // [steadyrender] the steadied picture (steady.py TRANSFORM TRACK, the export's own mapping, gradeexport k_warp):
    // output (u, v) shows the source at (cx, cy) + R(angle) ((u - .5) k, (v - .5) k) in pixel-true units, plus the
    // rolling-shutter shear rs (v_src - .5) on x. stabOn 0: the picture as shot.
    float stabOn;
    float stabCx;
    float stabCy;
    float stabAngle;
    float stabK;
    float stabRs;
    float stabAspect; // source width / height in pixels (the rotation is in pixels, not texture units)
    float holdG;      // the exposure hold (exposurehold.py) at this frame: one code offset on log R, G and B (0 = none)
};

layout(binding = 1) uniform sampler2D source;
layout(binding = 2) uniform sampler2D lut;

vec3 at(ivec3 p, int n)
{
    return texelFetch(lut, ivec2(p.r + p.b * n, p.g), 0).rgb;
}

vec3 applyLut(vec3 c)
{
    // the grid size comes from the texture itself, so that a size change (17 -> 33 on release) can never pair a new
    // lutSize uniform with the previous texture for a frame; lutSize only says whether there is a LUT at all
    int n = textureSize(lut, 0).y;
    vec3 p = clamp(c, 0.0, 1.0) * float(n - 1);
    ivec3 i0 = min(ivec3(floor(p)), ivec3(n - 2));
    vec3 f = p - vec3(i0);
    vec3 c000 = at(i0, n);
    vec3 c111 = at(i0 + ivec3(1, 1, 1), n);
    if (tetra > 0.5) {
        // tetrahedral: 4 fetches, the tetrahedron is chosen by the order of the fractions
        vec3 a, b;
        float w1, w2, w3;
        if (f.r > f.g) {
            if (f.g > f.b) {        // r > g > b
                a = at(i0 + ivec3(1, 0, 0), n); b = at(i0 + ivec3(1, 1, 0), n); w1 = f.r; w2 = f.g; w3 = f.b;
            } else if (f.r > f.b) { // r > b > g
                a = at(i0 + ivec3(1, 0, 0), n); b = at(i0 + ivec3(1, 0, 1), n); w1 = f.r; w2 = f.b; w3 = f.g;
            } else {                // b > r > g
                a = at(i0 + ivec3(0, 0, 1), n); b = at(i0 + ivec3(1, 0, 1), n); w1 = f.b; w2 = f.r; w3 = f.g;
            }
        } else {
            if (f.b > f.g) {        // b > g > r
                a = at(i0 + ivec3(0, 0, 1), n); b = at(i0 + ivec3(0, 1, 1), n); w1 = f.b; w2 = f.g; w3 = f.r;
            } else if (f.b > f.r) { // g > b > r
                a = at(i0 + ivec3(0, 1, 0), n); b = at(i0 + ivec3(0, 1, 1), n); w1 = f.g; w2 = f.b; w3 = f.r;
            } else {                // g > r > b
                a = at(i0 + ivec3(0, 1, 0), n); b = at(i0 + ivec3(1, 1, 0), n); w1 = f.g; w2 = f.r; w3 = f.b;
            }
        }
        return c000 * (1.0 - w1) + a * (w1 - w2) + b * (w2 - w3) + c111 * w3;
    }
    vec3 c100 = at(i0 + ivec3(1, 0, 0), n);
    vec3 c010 = at(i0 + ivec3(0, 1, 0), n);
    vec3 c110 = at(i0 + ivec3(1, 1, 0), n);
    vec3 c001 = at(i0 + ivec3(0, 0, 1), n);
    vec3 c101 = at(i0 + ivec3(1, 0, 1), n);
    vec3 c011 = at(i0 + ivec3(0, 1, 1), n);
    vec3 x00 = mix(c000, c100, f.r);
    vec3 x10 = mix(c010, c110, f.r);
    vec3 x01 = mix(c001, c101, f.r);
    vec3 x11 = mix(c011, c111, f.r);
    return mix(mix(x00, x10, f.g), mix(x01, x11, f.g), f.b);
}

vec3 falseColour(float y)
{
    // restrained exposure map: crushed / low / mid grey band / skin band / high / clipped
    if (y < 0.02) return vec3(0.35, 0.0, 0.55);
    if (y < 0.10) return vec3(0.10, 0.25, 0.85);
    if (y < 0.38) return vec3(y * 0.7);
    if (y < 0.46) return vec3(0.35, 0.65, 0.35);
    if (y < 0.62) return vec3(y * 0.8);
    if (y < 0.72) return vec3(0.95, 0.65, 0.70);
    if (y < 0.97) return vec3(y * 0.85);
    if (y < 0.995) return vec3(1.0, 0.85, 0.1);
    return vec3(1.0, 0.1, 0.1);
}

const vec3 KH_LUM = vec3(0.2880711, 0.7118733, 0.0000556);   // ProPhoto luminance, as the export's colorchannelmixer

vec3 localHighlights(vec2 uv, vec3 src)
{
    float m = 0.0;
    float m2 = 0.0;
    for (int i = -2; i <= 2; ++i) {
        for (int j = -2; j <= 2; ++j) {
            float y = dot(textureLod(source, uv + vec2(float(i) * khRadiusX, float(j) * khRadiusY) * 0.5, khLod).rgb, KH_LUM);
            m += y;
            m2 += y * y;
        }
    }
    m /= 25.0;
    float v = max(m2 / 25.0 - m * m, 0.0);
    float a = v / (v + khEps);
    float q = a * dot(src, KH_LUM) + (1.0 - a) * m;
    float ym = 3.321928 * (1023.0 * q - 420.0) / 261.5 + khConst;
    float off = khK * exp(-0.5 * (ym / 1.5) * (ym / 1.5)) * step(-4.0, ym);
    return clamp(src + vec3(off), 0.0, 1.0);
}

vec2 steadied(vec2 uv)
{
    float dx = (uv.x - 0.5) * stabK * stabAspect, dy = (uv.y - 0.5) * stabK;
    float c = cos(stabAngle), s = sin(stabAngle);
    float sy = stabCy + s * dx + c * dy;
    float sx = stabCx * stabAspect + c * dx - s * dy + stabRs * (sy - 0.5) * stabAspect;
    return vec2(sx / stabAspect, sy);
}

void main()
{
    vec2 uv = stabOn > 0.5 ? steadied(qt_TexCoord0) : qt_TexCoord0;
    vec3 src = texture(source, uv).rgb;
    bool graded = lutSize > 1.5 && qt_TexCoord0.x <= wipe;
    if (graded)
        src = clamp(src + vec3(steadyR + holdG, holdG, steadyB + holdG), 0.0, 1.0);   // the steady white balance first (as the export chain)
    if (graded && khK != 0.0)
        src = localHighlights(uv, src);
    vec3 col = graded ? applyLut(src) : src;

    if (readout > 0.5) {
        float v = readout < 1.5 ? col.r : (readout < 2.5 ? col.g : col.b);
        float q = floor(clamp(v, 0.0, 1.0) * 65535.0 + 0.5);
        float hi = floor(q / 256.0);
        fragColor = vec4(hi / 255.0, (q - hi * 256.0) / 255.0, 0.0, 1.0);
        return;
    }

    if (graded && overlay > 0.5) {
        float y = dot(col, vec3(0.2126, 0.7152, 0.0722));
        if (overlay < 1.5) {
            float stripe = step(0.5, fract((gl_FragCoord.x + gl_FragCoord.y) / 8.0));
            if (max(col.r, max(col.g, col.b)) >= 0.995)
                col = mix(col, vec3(1.0, 0.15, 0.1), 0.75 * stripe);
            else if (min(col.r, min(col.g, col.b)) <= 0.004)
                col = mix(col, vec3(0.1, 0.3, 1.0), 0.6);
        } else {
            col = falseColour(y);
        }
    }
    if (wipe < 1.0 && abs(qt_TexCoord0.x - wipe) < lineWidth * 0.5)
        col = vec3(0.92);
    fragColor = vec4(col, 1.0) * qt_Opacity;
}
