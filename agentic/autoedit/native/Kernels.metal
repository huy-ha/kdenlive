// SPDX-FileCopyrightText: 2026 huy-ha
// SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
#include <metal_stdlib>
using namespace metal;

// Mirrors of the ffmpeg chain render.py builds (see ../RENDER.md "Fast export" and the lab notebook):
// scale(lanczos, full range BT.709) -> gbrp16 -> lut3d tetrahedral (N nodes mixed) -> glow (lutrgb bright pass,
// gblur IIR, colorchannelmixer, blend screen) -> grain (noise 8-bit, gblur, grainmerge) -> darken(max(pre, W))
// -> lutrgb knee -> swscale RGB->YUV 4:2:0 10-bit tv (bicubic chroma).

struct Params {
    uint W, H, S, nlut;
    float w[8];          // per-node LUT weights for this frame (already normalised)
    float ec[6];         // chroma upsample taps (lanczos3) for even pixels, offsets -3..+2
    float thr;           // glow threshold (0..1); <0: no glow
    float tint[3];
    float amount;        // screen opacity
    float gpost;         // glow gblur postscale
    float lim[3];        // darken limit W (16-bit), lim[0] < 0: no limiter
    float knee, top;     // headroom knee (16-bit); knee < 0: none
    float grainOn;       // 1: grain present
    float gpostGrain;    // grain gblur postscale
    float grainStrength; // ffmpeg noise c0s
    uint  frame;         // frame index (grain seed)
    float dc[8];         // chroma downsample taps (bicubic), offsets -3..+4
    uint dbg;            // 1: write the pre-YUV RGB to the debug buffer
    uint gscale;         // glow computed at 1/gscale resolution (1: exact full resolution)
    uint kOn;            // Kelvin local highlights stage (export_kelvin.py) on
    uint kW, kH;         // its quarter-resolution size
    int  kR;             // guided filter radius
    float kEps;          // guided filter eps
    float klum[3];       // colorchannelmixer row (luminance of S-Log3 code)
    float ku[16];        // bicubic 4x upsampling taps, phase-major (4 phases x 4 taps, offsets -2..+1)
    float gmul;          // [exactgain] scene-linear gain of this frame (exposure hold), applied to the camera light
    float gpin0, gpin1;  // codes whose largest channel is above gpin1 keep their light (sensor clip), ramp from gpin0
    uint  gainOn;        // 1: exact gain mode: luts[0] / luts[1] are indexed by the shaper u, not by the camera code
    float gblack[3];     // the grade's per-channel camera black (scene linear): the gain scales the light above it
    float gu0, gu1, geps;            // shaper: u = (log2(max(lin + geps, 0.05 geps)) - gu0) / (gu1 - gu0)
    float gcc, gsoft, gdesat;        // the grade's clip desaturation, weighted per pixel from the camera code
};

// [exactgain] the exposure hold as an exact per-frame gain on the S-Log3 camera code (16-bit units), in front of the
// LUT and of the Kelvin highlights stage: code -> scene linear -> x gmul -> code (Sony's S-Log3 formulas, as
// colorsci.slog3_to_linear / linear_to_slog3); the sensor clip is pinned (smoothstep gpin0..gpin1 on the largest channel)
static inline float3 slogLin(float3 c) {
    float3 x = c * 1023.0f;
    return select((x - 95.0f) * 0.01125f / (171.2102946929f - 95.0f), pow(10.0f, (x - 420.0f) / 261.5f) * 0.19f - 0.01f,
                  x >= 171.2102946929f);
}
static inline float3 linSlog(float3 lin) {
    float3 hi = (420.0f + log10(max(lin + 0.01f, 1e-12f) / 0.19f) * 261.5f) / 1023.0f;
    float3 lo = (lin * (171.2102946929f - 95.0f) / 0.01125f + 95.0f) / 1023.0f;
    return select(lo, hi, lin >= 0.01125f);
}
// the gained camera code (16-bit units, not clamped above: the shaper takes light beyond the camera's range)
static inline float3 applyGain(float3 rgb, constant Params &p) {
    if (p.gainOn == 0u) return rgb;
    float3 c = rgb * (1.0f / 65535.0f);
    float3 lin = slogLin(c);
    // the whole light is scaled: the grade's black is the lens veil measured on the take (grade.py), which the iris
    // scales with everything else (exposurehold.to_nodes scales black and flare by 2^-e for the same reason)
    float3 lg = lin * p.gmul;
    // only where the hold darkens (a burnt-out lamp would grey): brightening keeps it at least as white, and pinning
    // there would put the clip under its brightened surroundings
    float w = p.gmul < 1.0f ? smoothstep(p.gpin0, p.gpin1, max(c.x, max(c.y, c.z))) : 0.0f;
    return max(linSlog(mix(lg, lin, w)) * 65535.0f, 0.0f);
}
static inline float3 shaperU(float3 code, constant Params &p) {
    float3 blk = float3(p.gblack[0], p.gblack[1], p.gblack[2]);
    float3 lin = slogLin(code) - blk;
    return clamp((log2(max(lin + p.geps, 0.05f * p.geps)) - p.gu0) / (p.gu1 - p.gu0), 0.0f, 1.0f);
}
static inline float desatW(float3 c, constant Params &p) {    // colorsci clip_norm (p = 24) and its smoothstep
    float3 m = pow(max(c, 0.0f), 24.0f);
    float n = pow((m.x + m.y + m.z) / 3.0f, 1.0f / 24.0f);
    return p.gdesat * smoothstep(p.gcc - p.gsoft, p.gcc, n);
}

static inline float3 tetra(device const float4 *lut, uint S, float3 rgb) {
    float3 s = clamp(rgb, 0.0f, 1.0f) * float(S - 1);
    uint3 p = uint3(floor(s));
    p = min(p, uint3(S - 1));
    uint3 n = min(p + 1, uint3(S - 1));
    float3 d = s - float3(p);
#define L(r, g, b) lut[((b) * S + (g)) * S + (r)].xyz
    float3 c000 = L(p.x, p.y, p.z), c111 = L(n.x, n.y, n.z);
    float3 c;
    if (d.x > d.y) {
        if (d.y > d.z)      c = (1 - d.x) * c000 + (d.x - d.y) * L(n.x, p.y, p.z) + (d.y - d.z) * L(n.x, n.y, p.z) + d.z * c111;
        else if (d.x > d.z) c = (1 - d.x) * c000 + (d.x - d.z) * L(n.x, p.y, p.z) + (d.z - d.y) * L(n.x, p.y, n.z) + d.y * c111;
        else                c = (1 - d.z) * c000 + (d.z - d.x) * L(p.x, p.y, n.z) + (d.x - d.y) * L(n.x, p.y, n.z) + d.y * c111;
    } else {
        if (d.z > d.y)      c = (1 - d.z) * c000 + (d.z - d.y) * L(p.x, p.y, n.z) + (d.y - d.x) * L(p.x, n.y, n.z) + d.x * c111;
        else if (d.z > d.x) c = (1 - d.y) * c000 + (d.y - d.z) * L(p.x, n.y, p.z) + (d.z - d.x) * L(p.x, n.y, n.z) + d.x * c111;
        else                c = (1 - d.y) * c000 + (d.y - d.x) * L(p.x, n.y, p.z) + (d.x - d.z) * L(n.x, n.y, p.z) + d.z * c111;
    }
#undef L
    return c;
}

static inline float3 brightpass(float3 a, float thr) {
    return floor(min(max(a / 65280.0f - thr, 0.0f) / (1.0f - thr), 1.0f) * 65280.0f);
}

// reduced-resolution glow: bright pass of the post-LUT picture averaged over gscale x gscale blocks
kernel void k_down(device const ushort4 *A [[buffer(0)]], constant Params &p [[buffer(1)]], device float *low [[buffer(2)]],
                   uint2 gid [[thread_position_in_grid]]) {
    uint f = p.gscale, wl = p.W / f, hl = p.H / f;
    if (gid.x >= wl || gid.y >= hl) return;
    float3 s = 0;
    for (uint j = 0; j < f; j++)
        for (uint i = 0; i < f; i++)
            s += brightpass(float3(A[(gid.y * f + j) * p.W + gid.x * f + i].xyz), p.thr);
    s /= float(f * f);
    uint n = wl * hl, o = gid.y * wl + gid.x;
    low[o] = s.x; low[n + o] = s.y; low[2 * n + o] = s.z;
}

static inline float3 glowAt(device const float *g, constant Params &p, uint2 pos) {
    if (p.gscale == 1) {
        uint N = p.W * p.H, idx = pos.y * p.W + pos.x;
        return float3(g[idx], g[N + idx], g[2 * N + idx]);
    }
    int wl = int(p.W / p.gscale), hl = int(p.H / p.gscale);
    float fx = (float(pos.x) + 0.5f) / float(p.gscale) - 0.5f, fy = (float(pos.y) + 0.5f) / float(p.gscale) - 0.5f;
    int x0 = int(floor(fx)), y0 = int(floor(fy));
    float tx = fx - float(x0), ty = fy - float(y0);
    int x1 = clamp(x0 + 1, 0, wl - 1), y1 = clamp(y0 + 1, 0, hl - 1);
    x0 = clamp(x0, 0, wl - 1); y0 = clamp(y0, 0, hl - 1);
    uint n = wl * hl;
    float3 r = 0;
    for (int c = 0; c < 3; c++) {
        device const float *q = g + c * n;
        float v = mix(mix(q[y0 * wl + x0], q[y0 * wl + x1], tx), mix(q[y1 * wl + x0], q[y1 * wl + x1], tx), ty);
        r[c] = v;
    }
    return r;
}

static inline float3 decodeRGB(texture2d<ushort, access::read> yT, texture2d<ushort, access::read> cT, constant Params &p, uint2 gid) {
    int cw = int(p.W / 2);
    int k = int(gid.x >> 1);
    bool odd = gid.x & 1;
    float2 c = 0;
    for (int i = 0; i < 6; i++) {
        int j = odd ? (k - 2 + i) : (k - 3 + i);
        float t = odd ? p.ec[5 - i] : p.ec[i];
        j = clamp(j, 0, cw - 1);
        c += t * float2(cT.read(uint2(j, gid.y)).rg);
    }
    float Y = float(yT.read(gid).r);
    float cb = c.x - 32768.0f, cr = c.y - 32768.0f;
    float3 rgb = float3(Y + 1.5748f * cr, Y - 0.187324273f * cb - 0.468124273f * cr, Y + 1.8556f * cb);
    return clamp(rint(rgb), 0.0f, 65535.0f);
}

// Kelvin highlights, step 1: luminance of the S-Log3 code (colorchannelmixer, per-term rounding as ffmpeg's tables),
// then 4x4 area average to quarter resolution (16-bit rounding), stored normalised
kernel void k_klum(texture2d<ushort, access::read> yT [[texture(0)]], texture2d<ushort, access::read> cT [[texture(1)]],
                   constant Params &p [[buffer(0)]], device float *I [[buffer(1)]], uint2 gid [[thread_position_in_grid]]) {
    if (gid.x >= p.kW || gid.y >= p.kH) return;
    float s = 0;
    for (uint j = 0; j < 4; j++)
        for (uint i = 0; i < 4; i++) {
            float3 c = applyGain(decodeRGB(yT, cT, p, uint2(gid.x * 4 + i, gid.y * 4 + j)), p);
            s += clamp(rint(p.klum[0] * c.x) + rint(p.klum[1] * c.y) + rint(p.klum[2] * c.z), 0.0f, 65535.0f);
        }
    // swscale 'area' 4x: a 4x4 box, but its fixed-point path rounds like floor(mean * 1.000008 + 1.375) (fit: 82 % exact, mean 0)
    I[gid.y * p.kW + gid.x] = clamp(floor(s / 16.0f * 1.000008f + 1.375f), 0.0f, 65535.0f) / 65535.0f;
}

// guided filter (ffmpeg vf_guided, basic mode, self-guided): clamped (2r+1)^2 box means, separable.
// mode 0: inputs I -> outputs (box_h(I), box_h(I*I)); mode 1: inputs (a, b) -> (box_h(a), box_h(b))
kernel void k_boxH(device const float *in0 [[buffer(0)]], device const float *in1 [[buffer(1)]], device float2 *out [[buffer(2)]],
                   constant Params &p [[buffer(3)]], constant uint &mode [[buffer(4)]], uint2 gid [[thread_position_in_grid]]) {
    if (gid.x >= p.kW || gid.y >= p.kH) return;
    float2 s = 0; int w = int(p.kW);
    for (int d = -p.kR; d <= p.kR; d++) {
        uint o = gid.y * p.kW + uint(clamp(int(gid.x) + d, 0, w - 1));
        float a = in0[o];
        s += mode == 0 ? float2(a, a * a) : float2(a, in1[o]);
    }
    out[gid.y * p.kW + gid.x] = s;
}
// vertical box; mode 0: (meanI, meanII) -> A, B ; mode 1: (meanA, meanB) -> q = meanA * I + meanB (16-bit, as ffmpeg)
kernel void k_boxV(device const float2 *in [[buffer(0)]], device const float *I [[buffer(1)]], device float *o0 [[buffer(2)]],
                   device float *o1 [[buffer(3)]], constant Params &p [[buffer(4)]], constant uint &mode [[buffer(5)]],
                   uint2 gid [[thread_position_in_grid]]) {
    if (gid.x >= p.kW || gid.y >= p.kH) return;
    float2 s = 0; int h = int(p.kH);
    for (int d = -p.kR; d <= p.kR; d++) s += in[uint(clamp(int(gid.y) + d, 0, h - 1)) * p.kW + gid.x];
    s /= float((2 * p.kR + 1) * (2 * p.kR + 1));
    uint idx = gid.y * p.kW + gid.x;
    if (mode == 0) {
        float var = s.y - s.x * s.x;
        float A = var / (var + p.kEps);          // cov(I, I) = var(I)
        o0[idx] = A; o1[idx] = s.x - A * s.x;
    } else {
        o0[idx] = clamp(floor((s.x * I[idx] + s.y) * 65535.0f), 0.0f, 65535.0f);   // ffmpeg truncates
    }
}

// bicubic 4x upsampling of the guided picture at a full-resolution pixel (16-bit rounding, as swscale)
static inline float kUp(device const float *g, constant Params &p, uint2 pos) {
    int px = pos.x & 3, py = pos.y & 3;
    int bx = int(pos.x >> 2) + (px < 2 ? -2 : -1), by = int(pos.y >> 2) + (py < 2 ? -2 : -1);
    int w = int(p.kW), h = int(p.kH);
    float s = 0;
    for (int j = 0; j < 4; j++) {
        int y = clamp(by + j, 0, h - 1);
        float r = 0;
        for (int i = 0; i < 4; i++) r += p.ku[px * 4 + i] * g[y * w + clamp(bx + i, 0, w - 1)];
        s += p.ku[py * 4 + j] * r;
    }
    return clamp(rint(s), 0.0f, 65535.0f);
}

// decode -> RGB16 -> LUT(s) -> A (post-LUT picture) and the glow bright pass
kernel void k_main(texture2d<ushort, access::read> yT [[texture(0)]],
                   texture2d<ushort, access::read> cT [[texture(1)]],
                   device const float4 *luts [[buffer(0)]],
                   constant Params &p [[buffer(1)]],
                   device ushort4 *A [[buffer(2)]],
                   device float *glow [[buffer(3)]],
                   device const float *kg [[buffer(4)]],
                   device const float *ktab [[buffer(5)]],
                   uint2 gid [[thread_position_in_grid]]) {
    if (gid.x >= p.W || gid.y >= p.H) return;
    float3 cam0 = decodeRGB(yT, cT, p, gid);
    float3 cam = cam0 * (1.0f / 65535.0f);     // the camera code before the gain (clip desaturation)
    float3 rgb = applyGain(cam0, p);
    if (p.kOn) {   // Kelvin highlights: grainmerge of the offset table at the guided luminance (A + B - 32768)
        float off = ktab[uint(kUp(kg, p, gid))];
        rgb = clamp(rgb + off - 32768.0f, 0.0f, 65535.0f);
    }
    rgb *= (1.0f / 65535.0f);
    float3 o = 0;
    uint n3 = p.S * p.S * p.S;
    if (p.gainOn != 0u) {
        float3 u = shaperU(rgb, p);
        float wd = desatW(cam, p);
        o = (1.0f - wd) * tetra(luts, p.S, u) + (wd != 0.0f ? wd * tetra(luts + n3, p.S, u) : float3(0.0f));
    } else {
    for (uint l = 0; l < p.nlut; l++) {
        if (p.w[l] != 0.0f) o += p.w[l] * tetra(luts + l * n3, p.S, rgb);
    }
    }
    float3 a = clamp(floor(o * 65535.0f), 0.0f, 65535.0f);
    uint idx = gid.y * p.W + gid.x;
    A[idx] = ushort4(ushort3(a), 0);
    if (p.thr >= 0.0f) {
        // lutrgb's maxval is 65280 (255 * 256) for 16-bit formats, not 65535
        float3 bp = brightpass(a, p.thr);
        uint N = p.W * p.H;
        if (p.gscale == 1) { glow[idx] = bp.x; glow[N + idx] = bp.y; glow[2 * N + idx] = bp.z; }
    }
}

struct BlurP { uint W, H, steps; float nu, bscale; };

// ffmpeg vf_gblur horizontal pass (Alvarez-Mazorra recursive filter), one thread per (row, plane), in place
kernel void k_blurH(device float *buf [[buffer(0)]], constant BlurP &b [[buffer(1)]], uint gid [[thread_position_in_grid]]) {
    uint plane = gid / b.H, row = gid % b.H;
    device float *ptr = buf + (size_t)plane * b.W * b.H + (size_t)row * b.W;
    for (uint s = 0; s < b.steps; s++) {
        ptr[0] *= b.bscale;
        float prev = ptr[0];
        for (uint x = 1; x < b.W; x++) { prev = ptr[x] + b.nu * prev; ptr[x] = prev; }
        ptr[b.W - 1] *= b.bscale;
        prev = ptr[b.W - 1];
        for (int x = int(b.W) - 1; x > 0; x--) { prev = ptr[x - 1] + b.nu * prev; ptr[x - 1] = prev; }
    }
}

// vertical pass, one thread per (column, plane): neighbouring threads touch neighbouring addresses
kernel void k_blurV(device float *buf [[buffer(0)]], constant BlurP &b [[buffer(1)]], uint gid [[thread_position_in_grid]]) {
    uint plane = gid / b.W, col = gid % b.W;
    device float *ptr = buf + (size_t)plane * b.W * b.H + col;
    size_t st = b.W;
    for (uint s = 0; s < b.steps; s++) {
        ptr[0] *= b.bscale;
        float prev = ptr[0];
        for (uint y = 1; y < b.H; y++) { prev = ptr[y * st] + b.nu * prev; ptr[y * st] = prev; }
        ptr[(b.H - 1) * st] *= b.bscale;
        prev = ptr[(b.H - 1) * st];
        for (int y = int(b.H) - 1; y > 0; y--) { prev = ptr[(y - 1) * st] + b.nu * prev; ptr[(y - 1) * st] = prev; }
    }
}

static inline uint pcg(uint v) {
    uint state = v * 747796405u + 2891336453u;
    uint word = ((state >> ((state >> 28u) + 4u)) ^ state) * 277803737u;
    return (word >> 22u) ^ word;
}

// ffmpeg vf_noise (gaussian table, c0f=t) on a grey 128 8-bit plane: n = trunc(N(0,1) * s / sqrt(3)), clipped
kernel void k_grain(device float *g [[buffer(0)]], constant Params &p [[buffer(1)]], uint2 gid [[thread_position_in_grid]]) {
    if (gid.x >= p.W || gid.y >= p.H) return;
    uint h = pcg(gid.x + pcg(gid.y + pcg(p.frame * 2654435761u + 12345u)));
    uint h2 = pcg(h ^ 0x9e3779b9u);
    float u1 = (float(h >> 8) + 0.5f) * (1.0f / 16777216.0f);
    float u2 = float(h2 >> 8) * (1.0f / 16777216.0f);
    float z = sqrt(-2.0f * log(u1)) * cos(6.28318530718f * u2);
    float n = trunc(z * p.grainStrength / 1.7320508f);
    g[gid.y * p.W + gid.x] = clamp(128.0f + n, 0.0f, 255.0f);
}

kernel void k_final(device const ushort4 *A [[buffer(0)]], device const float *glow [[buffer(1)]],
                    device const float *grain [[buffer(2)]], constant Params &p [[buffer(3)]],
                    device float2 *cbcr [[buffer(4)]],
                    texture2d<ushort, access::write> yOut [[texture(0)]],
                    device ushort4 *dbgX [[buffer(5)]],
                    uint2 gid [[thread_position_in_grid]]) {
    if (gid.x >= p.W || gid.y >= p.H) return;
    uint idx = gid.y * p.W + gid.x, N = p.W * p.H;
    float3 a = float3(A[idx].xyz);
    float3 x = a;
    if (p.thr >= 0.0f) {
        float3 g = floor(clamp(glowAt(glow, p, gid) * p.gpost, 0.0f, 65535.0f));
        float3 t = min(rint(g * float3(p.tint[0], p.tint[1], p.tint[2])), 65535.0f);
        float3 scr = 65535.0f - floor((65535.0f - x) * (65535.0f - t) / 65535.0f);
        x = floor(x + (scr - x) * p.amount);
    }
    if (p.grainOn > 0.0f) {
        // gblur rounds to 8 bit; ffmpeg's noise table has a mean of +0.103 (measured on flat grey, 3 frames)
        float g8 = floor(clamp(grain[idx] * p.gpostGrain + 0.603f, 0.0f, 255.0f));
        // swscale maps gray8 to 16 bit as v << 8 (not v * 257)
        x = clamp(x + g8 * 256.0f - 32768.0f, 0.0f, 65535.0f);
    }
    if (p.lim[0] >= 0.0f) x = min(x, max(a, float3(p.lim[0], p.lim[1], p.lim[2])));
    if (p.knee >= 0.0f) {
        float r = p.top - p.knee;
        float3 kx = p.knee + r * tanh((x - p.knee) / r);
        x = select(x, floor(kx), x >= p.knee);
    }
    if (p.dbg) dbgX[idx] = ushort4(ushort3(x), 0);
    float Yv = 0.2126f * x.x + 0.7152f * x.y + 0.0722f * x.z;
    float Y10 = clamp(rint(64.0f + Yv * (876.0f / 65280.0f)), 0.0f, 1023.0f);
    yOut.write(ushort4(ushort(Y10) << 6), gid);
    float cb = (x.z - Yv) / 1.8556f, cr = (x.x - Yv) / 1.5748f;
    cbcr[idx] = float2(cb, cr) * (896.0f / 65280.0f);
}

kernel void k_chroma(device const float2 *cbcr [[buffer(0)]], constant Params &p [[buffer(1)]],
                     texture2d<ushort, access::write> cOut [[texture(0)]], uint2 gid [[thread_position_in_grid]]) {
    uint cw = p.W / 2, chh = p.H / 2;
    if (gid.x >= cw || gid.y >= chh) return;
    float2 acc = 0;
    for (int i = 0; i < 8; i++) {
        int y = clamp(int(gid.y) * 2 - 3 + i, 0, int(p.H) - 1);
        float2 racc = 0;
        for (int j = 0; j < 8; j++) {
            int xx = clamp(int(gid.x) * 2 - 3 + j, 0, int(p.W) - 1);
            racc += p.dc[j] * cbcr[y * p.W + xx];
        }
        acc += p.dc[i] * racc;
    }
    float2 c10 = clamp(rint(512.0f + acc), 0.0f, 1023.0f);
    cOut.write(ushort4(ushort(c10.x) << 6, ushort(c10.y) << 6, 0, 0), gid);
}


// [exportspeed2] direct smaller deliverable in the same pass: the finished 10-bit picture (Y and CbCr planes of the
// 4:2:0 output, values << 6) resampled to another size with a lanczos3 filter widened by the ratio (antialiased,
// as swscale's lanczos when downscaling). Both planes keep centre siting. One thread per output sample.
struct DownP { uint sw, sh, dw, dh, planes; float rx, ry; };
static inline float lz3(float x) {
    x = fabs(x);
    if (x < 1e-5f) return 1.0f;
    if (x >= 3.0f) return 0.0f;
    float px = M_PI_F * x;
    return 3.0f * sin(px) * sin(px / 3.0f) / (px * px);
}
// separable: horizontal into a float buffer (dw x sh), then vertical into the output plane (a 2-D loop over all
// taps cost 5 ms per 4K->1080p frame and made the GPU the limit; this form ~1.4 ms).
kernel void k_resizeH(texture2d<ushort, access::read> src [[texture(0)]], device float2 *tmp [[buffer(1)]],
                      constant DownP &q [[buffer(0)]], uint2 gid [[thread_position_in_grid]]) {
    if (gid.x >= q.dw || gid.y >= q.sh) return;
    float cx = (gid.x + 0.5f) * q.rx - 0.5f, sx = max(q.rx, 1.0f);
    int x0 = int(ceil(cx - 3.0f * sx)), x1 = int(floor(cx + 3.0f * sx));
    float2 acc = 0; float ws = 0;
    for (int x = x0; x <= x1; x++) {
        float w = lz3((x - cx) / sx);
        ushort4 v = src.read(uint2(clamp(x, 0, int(q.sw) - 1), gid.y));
        acc += w * float2(v.x >> 6, v.y >> 6); ws += w;
    }
    tmp[gid.y * q.dw + gid.x] = acc / ws;
}
kernel void k_resizeV(device const float2 *tmp [[buffer(1)]], texture2d<ushort, access::write> dst [[texture(1)]],
                      constant DownP &q [[buffer(0)]], uint2 gid [[thread_position_in_grid]]) {
    if (gid.x >= q.dw || gid.y >= q.dh) return;
    float cy = (gid.y + 0.5f) * q.ry - 0.5f, sy = max(q.ry, 1.0f);
    int y0 = int(ceil(cy - 3.0f * sy)), y1 = int(floor(cy + 3.0f * sy));
    float2 acc = 0; float ws = 0;
    for (int y = y0; y <= y1; y++) {
        float w = lz3((y - cy) / sy);
        acc += w * tmp[clamp(y, 0, int(q.sh) - 1) * q.dw + gid.x]; ws += w;
    }
    float2 o = clamp(rint(acc / ws), 0.0f, 1023.0f);
    if (q.planes == 1) dst.write(ushort4(ushort(o.x) << 6, 0, 0, 0), gid);
    else dst.write(ushort4(ushort(o.x) << 6, ushort(o.y) << 6, 0, 0), gid);
}

// [steadyrender] the steadying transform track (steady.py, ".kdsteady.json") applied to the camera's own 10-bit 4:2:2
// code BEFORE the grade, in the same command buffer as the grade (no extra decode or encode). Output sample (u, v) in
// [0, 1]^2 takes the source at (cx W, cy H) + R(angle) ((u - 0.5) k W, (v - 0.5) k H) (pixel units, y down),
// plus rs (y_src / H - 0.5) W on x (rolling-shutter shear, an optional fifth track field).
// Resampler: lanczos3 (6 x 6 taps) with an anti-ringing clamp to the 2 x 2 source neighbours, in the camera's log code
// (S-Log3 is close to perceptually even, so no gamma-space darkening of fine detail). Chosen by measurement
// (tooltests/steadyrender.py "resampler", against an analytic band-limited scene with a hard edge, 0.95 zoom + sub-pixel
// shift + roll): bilinear 4.96 codes rms, -0.57 % mean light; Catmull-Rom 2.49, 7.3 % overshoot on a step; lanczos3
// 1.08 but 11.7 % overshoot (ringing); lanczos3 + clamp 1.52 codes rms, 0 overshoot, -0.05 % mean light.
// Chroma (W/2 x H, centre sited between its two luma pixels) is resampled at its own resolution with the same mapping.
// The result keeps 16-bit precision (the 10-bit code << 6 plus fraction), so no extra quantisation step.
struct WarpP { uint W, H; float cx, cy, ca, sa, k, rs; uint plane; };
kernel void k_warp(texture2d<ushort, access::read> src [[texture(0)]], texture2d<ushort, access::write> dst [[texture(1)]],
                   constant WarpP &q [[buffer(0)]], uint2 gid [[thread_position_in_grid]]) {
    int pw = q.plane ? int(q.W / 2) : int(q.W), ph = int(q.H);
    if (int(gid.x) >= pw || int(gid.y) >= ph) return;
    float X = q.plane ? (2.0f * gid.x + 1.0f) : (gid.x + 0.5f), Y = gid.y + 0.5f;
    float dx = (X / q.W - 0.5f) * q.k * q.W, dy = (Y / q.H - 0.5f) * q.k * q.H;
    float sx = q.cx * q.W + q.ca * dx - q.sa * dy, sy = q.cy * q.H + q.sa * dx + q.ca * dy;
    sx += q.rs * (sy / q.H - 0.5f) * q.W;    // rolling shutter: later rows saw the camera later (0 when not corrected)
    float fx = q.plane ? (sx * 0.5f - 0.5f) : (sx - 0.5f), fy = sy - 0.5f;
    int x0 = int(floor(fx)), y0 = int(floor(fy));
    float tx = fx - x0, ty = fy - y0;
    float wx[6], wy[6], swx = 0, swy = 0;
#ifdef PERF_WARP_SINCOS   // research option (kdefines): NOT default, 4 codes max on a real frame (journal K2)
    // [perf] the 12 lanczos taps from two sin/cos pairs per axis: sin(pi (t + k)) = (-1)^k sin(pi t) and
    // sin(pi (t + k) / 3) by angle addition (same function as lz3, fewer transcendentals)
    {
        const float C3[6] = {-0.5f, 0.5f, 1.0f, 0.5f, -0.5f, -1.0f};               // cos(pi (2 - i) / 3)
        const float S3[6] = {0.8660254f, 0.8660254f, 0.0f, -0.8660254f, -0.8660254f, 0.0f}; // sin(pi (2 - i) / 3)
        float sx1 = sinpi(tx), sx3 = sinpi(tx / 3.0f), cx3 = cospi(tx / 3.0f);
        float sy1 = sinpi(ty), sy3 = sinpi(ty / 3.0f), cy3 = cospi(ty / 3.0f);
        for (int i = 0; i < 6; i++) {
            float sg = (i & 1) ? -1.0f : 1.0f;
            float xa = tx - (i - 2), ya = ty - (i - 2);
            float ax = fabs(xa), ay = fabs(ya);
            wx[i] = ax < 1e-5f ? 1.0f : (ax >= 3.0f ? 0.0f : 3.0f * (sg * sx1) * (sx3 * C3[i] + cx3 * S3[i]) / (M_PI_F * M_PI_F * xa * xa));
            wy[i] = ay < 1e-5f ? 1.0f : (ay >= 3.0f ? 0.0f : 3.0f * (sg * sy1) * (sy3 * C3[i] + cy3 * S3[i]) / (M_PI_F * M_PI_F * ya * ya));
            swx += wx[i]; swy += wy[i];
        }
    }
#else
    for (int i = 0; i < 6; i++) { wx[i] = lz3(tx - (i - 2)); swx += wx[i]; wy[i] = lz3(ty - (i - 2)); swy += wy[i]; }
#endif
    float2 acc = 0, lo = 65535.0f, hi = 0.0f;
    for (int j = 0; j < 6; j++) {
        int yy = clamp(y0 - 2 + j, 0, ph - 1);
        float2 row = 0;
        for (int i = 0; i < 6; i++) {
            float2 v = float2(src.read(uint2(clamp(x0 - 2 + i, 0, pw - 1), yy)).rg);
            row += wx[i] * v;
            if ((i == 2 || i == 3) && (j == 2 || j == 3)) { lo = min(lo, v); hi = max(hi, v); }
        }
        acc += wy[j] * row;
    }
    float2 o = clamp(acc / (swx * swy), lo, hi);
    o = clamp(rint(o), 0.0f, 65535.0f);
    dst.write(ushort4(ushort(o.x), ushort(o.y), 0, 0), gid);
}

// ------------------------------------------------------------------------------------------------------------------
// [denoise] motion-compensated temporal + spatial denoise of the camera's 10-bit log picture, BEFORE the grade and the
// steadying, in the same command buffer. A window of 2R+1 = 5 decoded frames is kept on the GPU (a ring of private
// textures, filled as the frames are decoded); for the centre frame:
//   1. pyramid: half (2x2) and quarter (4x4) resolution luma of every frame, once, when it arrives
//   2. motion, per neighbour, coarse to fine: quarter resolution 8x8 blocks with a full search of +-8 (+-32 px; the far
//      neighbours search around twice the near one's vector); half resolution 8x8 blocks (16x16 px) +-2 around the
//      parent and its two nearest parent blocks; full resolution +-1 (integer pixel vectors)
//   3'. a full-resolution 4x3 patch test on top of the half-resolution one (fine texture the block vector misses)
//   3. fusion: each neighbour pixel enters with a weight from its 3x3 half-resolution patch distance measured against
//      the camera noise at that level (the clip's own sigma table): misaligned or moving content gets weight 0 (no
//      ghosting), aligned noise is averaged; a per-pixel guard keeps fine detail that the block vector misses.
//      Chroma (4:2:2) takes the same vectors and weights.
//   4. spatial: edge-preserving (bilateral 5x5) of what the temporal step left, the range from the remaining noise
// Output: 16-bit code textures (10-bit << 6 plus fraction: the log picture is not re-quantised) read by the grade.
// Nothing recursive: a frame depends only on its window, so the result is the same whatever segment it is rendered in.
struct DnP {
    uint W, H, hW, hH, qW, qH;      // full, half, quarter sizes
    uint bqW, bqH, bhW, bhH;        // block grids: quarter level (8x8 quarter px = 32 px), half level (16 px)
    uint nmask;                     // bit k: neighbour k (0..3 = -2, -1, +1, +2) present
    float sig[16];                  // luma noise sigma (10-bit codes) at luma levels 32 + 64 i
    float csig[16];                 // chroma noise sigma at the same luma levels
    float ts, ss, cs;               // strengths: temporal (patch test), spatial luma, spatial chroma
    float hcorr;                    // noise at half resolution / full resolution (the camera's noise is correlated: ~0.8)
    float lambda;                   // motion: cost per pixel of distance from the predicted vector (SAD units)
    float wk;                       // weight fall-off of the patch test
    uint spatial;                   // 0: none, 1: bilateral
};

static inline float dnSigma(constant float *t, float level) {    // level: 10-bit code
    float f = clamp(level / 64.0f - 0.5f, 0.0f, 15.0f);
    int i = min(int(f), 14);
    return mix(t[i], t[i + 1], f - float(i));
}

// 1. pyramid: one thread per quarter pixel (reads its 4x4 full-resolution codes); values: 10-bit code / 1024
kernel void k_dn_pyr(texture2d<ushort, access::read> y [[texture(0)]], texture2d<half, access::write> hT [[texture(1)]],
                     texture2d<half, access::write> qT [[texture(2)]], constant DnP &p [[buffer(0)]], uint2 g [[thread_position_in_grid]]) {
    if (g.x >= p.qW || g.y >= p.qH) return;
    float s4 = 0;
    for (uint j = 0; j < 2; j++)
        for (uint i = 0; i < 2; i++) {
            uint2 b = uint2(g.x * 4 + i * 2, g.y * 4 + j * 2);
            float s = float(y.read(b).r) + float(y.read(b + uint2(1, 0)).r) + float(y.read(b + uint2(0, 1)).r) + float(y.read(b + uint2(1, 1)).r);
            s *= (1.0f / (4.0f * 64.0f * 1024.0f));
            hT.write(half4(half(s)), uint2(g.x * 2 + i, g.y * 2 + j));
            s4 += s;
        }
    qT.write(half4(half(s4 * 0.25f)), g);
}

// 2a. quarter level: one threadgroup per block, 17 x 17 threads = the candidates; block and window cached
kernel void k_dn_meq(texture2d<half, access::read> qc [[texture(0)]], texture2d<half, access::read> qn [[texture(1)]],
                     constant DnP &p [[buffer(0)]], device short2 *mv [[buffer(1)]], device const short2 *pred [[buffer(2)]],
                     constant uint &usePred [[buffer(3)]],
                     uint2 tg [[threadgroup_position_in_grid]], uint2 lt [[thread_position_in_threadgroup]], uint li [[thread_index_in_threadgroup]]) {
    threadgroup float cblk[64];
    threadgroup float win[24 * 24];
    threadgroup float best[289];
    uint bx = tg.x, by = tg.y;
    int2 c0 = int2(bx * 8, by * 8);
    int2 pv = usePred ? int2(pred[by * p.bqW + bx]) * 2 : int2(0);
    pv = clamp(pv, int2(-48), int2(48));
    int2 w0 = c0 + pv - 8;
    int2 mx = int2(int(p.qW) - 1, int(p.qH) - 1);
    for (uint i = li; i < 64; i += 289) cblk[i] = float(qc.read(uint2(clamp(c0 + int2(i % 8, i / 8), int2(0), mx))).r);
    for (uint i = li; i < 576; i += 289) win[i] = float(qn.read(uint2(clamp(w0 + int2(i % 24, i / 24), int2(0), mx))).r);
    threadgroup_barrier(mem_flags::mem_threadgroup);
    int dx = int(lt.x), dy = int(lt.y);
    float s = 0;
    for (int j = 0; j < 8; j++)
        for (int i = 0; i < 8; i++) s += fabs(cblk[j * 8 + i] - win[(dy + j) * 24 + dx + i]);
    s += p.lambda * float(abs(dx - 8) + abs(dy - 8));
    best[li] = s;
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (li == 0) {
        float b = best[144]; uint bi = 144;
        for (uint i = 0; i < 289; i++) if (best[i] < b) { b = best[i]; bi = i; }
        mv[by * p.bqW + bx] = short2(pv + int2(int(bi % 17) - 8, int(bi / 17) - 8));
    }
}

// 3. fusion: one thread per chroma sample (= the luma pair 2x, 2x+1 of its row); centre = slot 2
constant sampler dnLin(coord::pixel, address::clamp_to_edge, filter::linear);
static inline float hsamp(texture2d<half, access::sample> t, float2 c) { return float(t.sample(dnLin, c).r); }
kernel void k_dn_fuse(array<texture2d<ushort, access::read>, 5> Y [[texture(0)]],
                      array<texture2d<ushort, access::read>, 5> C [[texture(5)]],
                      array<texture2d<half, access::sample>, 5> Hh [[texture(10)]],
                      constant DnP &p [[buffer(0)]], device const short2 *mv [[buffer(1)]],
                      device float2 *T [[buffer(2)]], device float2 *Tc [[buffer(3)]], device half *R [[buffer(4)]],
                      uint2 g [[thread_position_in_grid]]) {
    uint cw = p.W / 2;
    if (g.x >= cw || g.y >= p.H) return;
    int2 pc = int2(g.x * 2, g.y);
    float2 hpos = float2(float(g.x) + 0.5f, float(g.y) * 0.5f + 0.25f);       // the pair's centre in the half image
    float hc[9];
    for (int j = 0; j < 3; j++) for (int i = 0; i < 3; i++) hc[j * 3 + i] = hsamp(Hh[2], hpos + float2(i - 1, j - 1));
    float level = hc[4] * 1024.0f;
    float sg = dnSigma(p.sig, level);
    float sh = sg * p.hcorr / 1024.0f;
    float inv = 1.0f / max(2.0f * sh * sh * p.ts * p.ts * 9.0f, 1e-12f);
    float2 ya = float2(Y[2].read(uint2(pc)).r, Y[2].read(uint2(pc + int2(1, 0))).r) * (1.0f / 64.0f);
    float2 ca = float2(C[2].read(uint2(g)).rg) * (1.0f / 64.0f);
    float2 ys = ya, wy = 1.0f;
    float2 cs = ca; float wc = 1.0f, w2 = 1.0f;
    uint bi = min(g.y / 16, p.bhH - 1) * p.bhW + min(g.x / 8, p.bhW - 1);
    int2 fm = int2(int(p.W) - 2, int(p.H) - 1);
    fm = int2(int(p.W) - 1, int(p.H) - 1);
    float lim = 3.0f * sg * p.ts;
    for (int k = 0; k < 4; k++) {
        if (!(p.nmask & (1u << k))) continue;
        int s = k < 2 ? k : k + 1;
        float2 vf = float2(mv[k * p.bhW * p.bhH + bi]) * 0.5f;      // pixels (half-pixel steps)
        float2 hq = hpos + vf * 0.5f;
        float d = 0;
        for (int j = 0; j < 3; j++) for (int i = 0; i < 3; i++) { float e = hsamp(Hh[s], hq + float2(i - 1, j - 1)) - hc[j * 3 + i]; d += e * e; }
        float w = exp(-max(d * inv - 1.0f, 0.0f) * p.wk);
        if (w < 0.02f) continue;
#ifndef DN_NOFULLTEST
        {   // full-resolution 4x3 patch around the pair (nearest vector): fine detail the half-resolution test cannot see
            int2 o = int2(rint(vf));
            float df = 0;
            for (int j = -1; j <= 1; j++) for (int i = -1; i <= 2; i++) {
                int2 a0 = clamp(pc + int2(i, j), int2(0), fm), a1 = clamp(pc + o + int2(i, j), int2(0), fm);
                float e = (float(Y[2].read(uint2(a0)).r) - float(Y[s].read(uint2(a1)).r)) * (1.0f / 64.0f);
                df += e * e;
            }
            float zf = df / (12.0f * 2.0f * sg * sg * p.ts * p.ts);
            w *= exp(-max(zf - 1.0f, 0.0f) * p.wk);
            if (w < 0.02f) continue;
        }
#endif
        float2 qf = float2(pc) + vf;
        int2 q = int2(floor(qf)); float2 a = qf - float2(q);
        int2 qa = clamp(q, int2(0), fm + int2(-2, 0)), qb = clamp(q + int2(0, 1), int2(0), fm + int2(-2, 0));
        float r0 = Y[s].read(uint2(qa)).r, r1 = Y[s].read(uint2(qa + int2(1, 0))).r, r2 = Y[s].read(uint2(qa + int2(2, 0))).r;
        float s0 = Y[s].read(uint2(qb)).r, s1 = Y[s].read(uint2(qb + int2(1, 0))).r, s2 = Y[s].read(uint2(qb + int2(2, 0))).r;
        float2 yn = mix(float2(mix(r0, r1, a.x), mix(r1, r2, a.x)), float2(mix(s0, s1, a.x), mix(s1, s2, a.x)), a.y) * (1.0f / 64.0f);
        float cxf = float(g.x) + vf.x * 0.5f;
        int cx0 = int(floor(cxf)); float ac = cxf - cx0;
        int cxa = clamp(cx0, 0, int(cw) - 1), cxb = clamp(cx0 + 1, 0, int(cw) - 1);
        float2 c00 = float2(C[s].read(uint2(cxa, qa.y)).rg), c01 = float2(C[s].read(uint2(cxb, qa.y)).rg);
        float2 c10 = float2(C[s].read(uint2(cxa, qb.y)).rg), c11 = float2(C[s].read(uint2(cxb, qb.y)).rg);
        float2 cn = mix(mix(c00, c01, ac), mix(c10, c11, ac), a.y) * (1.0f / 64.0f);
        // pixel guard: a pixel far outside the centre's noise is not averaged (fine detail the block vector misses)
        float2 wp = w * clamp(2.0f - fabs(yn - ya) / lim, 0.0f, 1.0f);
        ys += wp * yn; wy += wp;
        float wm = min(wp.x, wp.y);
        cs += wm * cn; wc += wm; w2 += wm * wm;
    }
    T[g.y * cw + g.x] = ys / wy;
    Tc[g.y * cw + g.x] = cs / wc;
    R[g.y * cw + g.x] = half(sqrt(w2) / wc);                // remaining noise / camera noise
}

// 4. spatial, luma: bilateral 5x5 on the temporal result; writes the 16-bit code
kernel void k_dn_spl(device const float *T [[buffer(2)]], device const half *R [[buffer(4)]], constant DnP &p [[buffer(0)]],
                     texture2d<ushort, access::write> yo [[texture(0)]], uint2 g [[thread_position_in_grid]]) {
    if (g.x >= p.W || g.y >= p.H) return;
    int W = int(p.W), H = int(p.H);
    float c = T[g.y * p.W + g.x];
    float o = c;
    if (p.spatial == 1 && p.ss > 0) {
        float r = float(R[g.y * (p.W / 2) + g.x / 2]);
        float sr = max(p.ss * dnSigma(p.sig, c) * r, 1e-3f);
        float ir = 1.0f / (2.0f * sr * sr);
        float s = 0, ws = 0;
        for (int j = -2; j <= 2; j++)
            for (int i = -2; i <= 2; i++) {
                float v = T[clamp(int(g.y) + j, 0, H - 1) * W + clamp(int(g.x) + i, 0, W - 1)];
                float w = exp(-float(i * i + j * j) * (1.0f / (2.0f * 1.5f * 1.5f)) - (v - c) * (v - c) * ir);
                s += w * v; ws += w;
            }
        o = s / ws;
    }
    yo.write(ushort4(ushort(clamp(rint(o * 64.0f), 0.0f, 65535.0f))), g);
}

// 4. spatial, chroma (4:2:2 samples): bilateral 5x5 in chroma samples (10 x 5 pixels), range from the chroma noise
kernel void k_dn_spc(device const float2 *Tc [[buffer(3)]], device const half *R [[buffer(4)]], device const float *T [[buffer(2)]],
                     constant DnP &p [[buffer(0)]], texture2d<ushort, access::write> co [[texture(0)]], uint2 g [[thread_position_in_grid]]) {
    uint cw = p.W / 2;
    if (g.x >= cw || g.y >= p.H) return;
    float2 c = Tc[g.y * cw + g.x];
    float2 o = c;
    if (p.cs > 0) {
        float lv = T[g.y * p.W + g.x * 2];
        float r = float(R[g.y * cw + g.x]);
        float sr = max(p.cs * dnSigma(p.csig, lv) * r, 1e-3f);
        float ir = 1.0f / (2.0f * sr * sr);
        float2 s = 0; float ws = 0;
        for (int j = -2; j <= 2; j++)
            for (int i = -2; i <= 2; i++) {
                float2 v = Tc[clamp(int(g.y) + j, 0, int(p.H) - 1) * cw + clamp(int(g.x) + i, 0, int(cw) - 1)];
                float2 e = v - c;
                float w = exp(-float(i * i + j * j) * (1.0f / (2.0f * 1.6f * 1.6f)) - dot(e, e) * 0.5f * ir);
                s += w * v; ws += w;
            }
        o = s / ws;
    }
    co.write(ushort4(ushort(clamp(rint(o.x * 64.0f), 0.0f, 65535.0f)), ushort(clamp(rint(o.y * 64.0f), 0.0f, 65535.0f)), 0, 0), g);
}

// 2b. half level (+-2 around the parent and its two nearest parent blocks), then full level (+-1): one threadgroup of
// 80 threads per 16x16 pixel block, windows cached in threadgroup memory. Vectors are stored in half pixels (integer
// pixel vectors by default; DN_HALFPEL adds a half-pixel step: +4 ms per 4K frame for little gain, NOTEBOOK D4).
// DN_NOFULLTEST leaves out the full-resolution patch test in the fusion (more noise removed, more fine texture lost).
kernel void k_dn_meh2(texture2d<half, access::read> hc [[texture(0)]], texture2d<half, access::read> hn [[texture(1)]],
                      texture2d<ushort, access::read> yc [[texture(2)]], texture2d<ushort, access::read> yn [[texture(3)]],
                      constant DnP &p [[buffer(0)]], device const short2 *mvq [[buffer(1)]], device short2 *mvf [[buffer(2)]],
                      uint2 tg [[threadgroup_position_in_grid]], uint t [[thread_index_in_threadgroup]]) {
    threadgroup float cb[64];
    threadgroup float win[3][144];
    threadgroup float best[80];
    threadgroup int2 cand[3];
    threadgroup int2 hv;
    threadgroup float fc[256];
    threadgroup float fw[324];
    uint gx = tg.x, gy = tg.y;
    int2 hm = int2(int(p.hW) - 1, int(p.hH) - 1);
    int2 c0 = int2(gx * 8, gy * 8);
    if (t == 0) {
        uint qx = min(gx / 2, p.bqW - 1), qy = min(gy / 2, p.bqH - 1);
        uint qx2 = (gx & 1) ? min(qx + 1, p.bqW - 1) : (qx > 0 ? qx - 1 : 0);
        uint qy2 = (gy & 1) ? min(qy + 1, p.bqH - 1) : (qy > 0 ? qy - 1 : 0);
        cand[0] = int2(mvq[qy * p.bqW + qx]) * 2; cand[1] = int2(mvq[qy * p.bqW + qx2]) * 2; cand[2] = int2(mvq[qy2 * p.bqW + qx]) * 2;
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    for (uint i = t; i < 64; i += 80) cb[i] = float(hc.read(uint2(clamp(c0 + int2(i % 8, i / 8), int2(0), hm))).r);
    for (uint i = t; i < 432; i += 80) {
        uint c = i / 144, j = i % 144;
        win[c][j] = float(hn.read(uint2(clamp(c0 + cand[c] - 2 + int2(j % 12, j / 12), int2(0), hm))).r);
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (t < 75) {
        uint c = t / 25, d = t % 25;
        int dx = int(d % 5), dy = int(d / 5);
        bool dup = (c == 1 && all(cand[1] == cand[0])) || (c == 2 && (all(cand[2] == cand[0]) || all(cand[2] == cand[1])));
#ifdef DN_ONECAND
        dup = dup || c > 0;
#endif
        float s = 0;
        for (int j = 0; j < 8; j++) for (int i = 0; i < 8; i++) s += fabs(cb[j * 8 + i] - win[c][(dy + j) * 12 + dx + i]);
        best[t] = dup ? 1e30f : s + p.lambda * float(abs(dx - 2) + abs(dy - 2));
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (t == 0) {
        float b = 1e30f; uint bi = 12;
        for (uint i = 0; i < 75; i++) if (best[i] < b) { b = best[i]; bi = i; }
        uint c = bi / 25, d = bi % 25;
        hv = cand[c] + int2(int(d % 5) - 2, int(d / 5) - 2);
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
#ifdef DN_NOFULL
    if (t == 0) mvf[gy * p.bhW + gx] = short2(hv * 2);
    return;
#endif
    int2 fm = int2(int(p.W) - 1, int(p.H) - 1);
    int2 f0 = int2(gx * 16, gy * 16);
    int2 w0 = f0 + hv * 2 - 1;
    for (uint i = t; i < 256; i += 80) fc[i] = float(yc.read(uint2(clamp(f0 + int2(i % 16, i / 16), int2(0), fm))).r);
    for (uint i = t; i < 324; i += 80) fw[i] = float(yn.read(uint2(clamp(w0 + int2(i % 18, i / 18), int2(0), fm))).r);
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (t < 72) {
        uint c = t / 8, r = t % 8;
        int dx = int(c % 3), dy = int(c / 3);
        float s = 0;
        for (int j = int(r) * 2; j < int(r) * 2 + 2; j++) for (int i = 0; i < 16; i++) s += fabs(fc[j * 16 + i] - fw[(dy + j) * 18 + dx + i]);
        best[t] = s;
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    threadgroup int2 fvi;
    if (t == 0) {
        float b = 1e30f; int2 fv = hv * 2;
        for (int c = 0; c < 9; c++) {
            float s = 0;
            for (int r = 0; r < 8; r++) s += best[c * 8 + r];
            int dx = c % 3 - 1, dy = c / 3 - 1;
            s = s * (1.0f / (64.0f * 1024.0f * 4.0f)) + p.lambda * 0.5f * float(abs(dx) + abs(dy));
            if (s < b) { b = s; fv = hv * 2 + int2(dx, dy); }
        }
        fvi = fv;
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
#ifndef DN_HALFPEL
    if (t == 0) mvf[gy * p.bhW + gx] = short2(fvi * 2);
    return;
#endif
    // half-pixel refinement around the integer vector (bilinear), vectors stored in half pixels
    int2 w1 = f0 + fvi - 1;
    for (uint i = t; i < 324; i += 80) fw[i] = float(yn.read(uint2(clamp(w1 + int2(i % 18, i / 18), int2(0), fm))).r);
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (t < 72) {
        uint c = t / 8, r = t % 8;
        float ox = 0.5f * float(int(c % 3) - 1), oy = 0.5f * float(int(c / 3) - 1);
        float s = 0;
        for (int j = int(r) * 2; j < int(r) * 2 + 2; j++) for (int i = 0; i < 16; i++) {
            float x = float(i) + 1.0f + ox, y = float(j) + 1.0f + oy;
            int x0 = int(floor(x)), y0 = int(floor(y)); float ax = x - x0, ay = y - y0;
            float v = mix(mix(fw[y0 * 18 + x0], fw[y0 * 18 + x0 + 1], ax), mix(fw[(y0 + 1) * 18 + x0], fw[(y0 + 1) * 18 + x0 + 1], ax), ay);
            s += fabs(fc[j * 16 + i] - v);
        }
        best[t] = s;
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (t == 0) {
        float b = 1e30f; int2 hv2 = fvi * 2;
        for (int c = 0; c < 9; c++) {
            float s = 0;
            for (int r = 0; r < 8; r++) s += best[c * 8 + r];
            int dx = c % 3 - 1, dy = c / 3 - 1;
            // bilinear interpolation lowers the noise of the candidate (a bias towards half positions): compensate
            float k = (dx != 0 ? 0.88f : 1.0f) * (dy != 0 ? 0.88f : 1.0f);
            s = s / k;
            if (s < b) { b = s; hv2 = fvi * 2 + int2(dx, dy); }
        }
        mvf[gy * p.bhW + gx] = short2(hv2);
    }
}

// [perf] the same ffmpeg gblur passes (k_blurH / k_blurV) with one 32-thread threadgroup per line instead of one thread:
// the line is held in threadgroup memory, each thread scans its chunk from zero, thread 0 chains the 32 chunk ends, each
// thread adds its carry times nu^(i+1). Mathematically the same recursion (only float summation order differs); depth per
// pass ~ len/32 + 32 + len/32 instead of len. axis 0: rows, axis 1: columns. len <= 8000.
kernel void k_gblurTG(device float *buf [[buffer(0)]], constant BlurP &b [[buffer(1)]], constant uint &axis [[buffer(2)]],
                      uint line [[threadgroup_position_in_grid]], uint t [[thread_index_in_threadgroup]],
                      uint tn [[threads_per_threadgroup]], threadgroup float *row [[threadgroup(0)]]) {
    threadgroup float ends[64];
    uint len = axis == 0 ? b.W : b.H;
    uint nl = axis == 0 ? b.H : b.W;
    uint plane = line / nl, l = line % nl;
    size_t base = (size_t)plane * b.W * b.H + (axis == 0 ? (size_t)l * b.W : (size_t)l);
    size_t st = axis == 0 ? 1 : b.W;
    for (uint x = t; x < len; x += tn) row[x] = buf[base + x * st];
    uint ch = (len + tn - 1) / tn, x0 = min(t * ch, len), x1 = min(x0 + ch, len);
    float P = pow(b.nu, float(ch));
    threadgroup_barrier(mem_flags::mem_threadgroup);
    for (uint s = 0; s < b.steps; s++) {
        if (t == 0) row[0] *= b.bscale;
        threadgroup_barrier(mem_flags::mem_threadgroup);
        // forward
        float prev = 0.0f;
        for (uint x = x0; x < x1; x++) { prev = row[x] + b.nu * prev; row[x] = prev; }
        ends[t] = prev;
        threadgroup_barrier(mem_flags::mem_threadgroup);
        if (t == 0) {
            float c = 0.0f;
            for (uint k = 0; k < tn; k++) {
                uint a0 = min(k * ch, len), a1 = min(a0 + ch, len);
                float e = ends[k] + (a1 - a0 == ch ? P : pow(b.nu, float(a1 - a0))) * c;
                ends[k] = c; c = e;
            }
        }
        threadgroup_barrier(mem_flags::mem_threadgroup);
        float m = b.nu * ends[t];
        for (uint x = x0; x < x1; x++) { row[x] += m; m *= b.nu; }
        threadgroup_barrier(mem_flags::mem_threadgroup);
        if (t == 0) row[len - 1] *= b.bscale;
        threadgroup_barrier(mem_flags::mem_threadgroup);
        // backward
        prev = 0.0f;
        for (uint x = x1; x > x0; x--) { prev = row[x - 1] + b.nu * prev; row[x - 1] = prev; }
        ends[t] = prev;
        threadgroup_barrier(mem_flags::mem_threadgroup);
        if (t == 0) {
            float c = 0.0f;
            for (int k = int(tn) - 1; k >= 0; k--) {
                uint a0 = min(uint(k) * ch, len), a1 = min(a0 + ch, len);
                float e = ends[k] + (a1 - a0 == ch ? P : pow(b.nu, float(a1 - a0))) * c;
                ends[k] = c; c = e;
            }
        }
        threadgroup_barrier(mem_flags::mem_threadgroup);
        m = b.nu * ends[t];
        for (uint x = x1; x > x0; x--) { row[x - 1] += m; m *= b.nu; }
        threadgroup_barrier(mem_flags::mem_threadgroup);
    }
    for (uint x = t; x < len; x += tn) buf[base + x * st] = row[x];
}

// [perf] k_gblurTG with the chunk carries found by a parallel scan of affine maps (x -> A x + B; A = nu^chunk, B = the
// chunk's end from zero) over the threads (simd shuffles, then across the simdgroups), instead of thread 0 chaining
// them one by one. threads_per_threadgroup: a multiple of 32, at most 256.
static inline float2 scanAffineUp(float2 v, uint lane) {      // inclusive, in lane order; v = (A, B)
    for (ushort d = 1; d < 32; d <<= 1) {
        float2 o = simd_shuffle_up(v, d);
        if (lane >= d) v = float2(v.x * o.x, v.x * o.y + v.y);
    }
    return v;
}
static inline float2 scanAffineDown(float2 v, uint lane) {    // inclusive, in reverse lane order
    for (ushort d = 1; d < 32; d <<= 1) {
        float2 o = simd_shuffle_down(v, d);
        if (lane + d < 32) v = float2(v.x * o.x, v.x * o.y + v.y);
    }
    return v;
}
kernel void k_gblurTG2(device float *buf [[buffer(0)]], constant BlurP &b [[buffer(1)]], constant uint &axis [[buffer(2)]],
                       uint line [[threadgroup_position_in_grid]], uint t [[thread_index_in_threadgroup]],
                       uint tn [[threads_per_threadgroup]], uint lane [[thread_index_in_simdgroup]],
                       uint sg [[simdgroup_index_in_threadgroup]], threadgroup float *row [[threadgroup(0)]]) {
    threadgroup float2 gtot[8];
    uint G = tn / 32;
    uint len = axis == 0 ? b.W : b.H;
    uint nl = axis == 0 ? b.H : b.W;
    uint plane = line / nl, l = line % nl;
    size_t base = (size_t)plane * b.W * b.H + (axis == 0 ? (size_t)l * b.W : (size_t)l);
    size_t st = axis == 0 ? 1 : b.W;
    for (uint x = t; x < len; x += tn) row[x] = buf[base + x * st];
    uint ch = (len + tn - 1) / tn, x0 = min(t * ch, len), x1 = min(x0 + ch, len);
    float A = (x1 - x0 == ch) ? pow(b.nu, float(ch)) : pow(b.nu, float(x1 - x0));
    threadgroup_barrier(mem_flags::mem_threadgroup);
    for (uint s = 0; s < b.steps; s++) {
        if (t == 0) row[0] *= b.bscale;
        threadgroup_barrier(mem_flags::mem_threadgroup);
        float prev = 0.0f;
        for (uint x = x0; x < x1; x++) { prev = row[x] + b.nu * prev; row[x] = prev; }
        float2 v = scanAffineUp(float2(A, prev), lane);
        if (lane == 31) gtot[sg] = v;
        threadgroup_barrier(mem_flags::mem_threadgroup);
        float E = v.y;                                   // true end of this chunk = v applied to the previous groups' end
        float pe = 0.0f;
        for (uint g = 0; g < sg; g++) pe = gtot[g].x * pe + gtot[g].y;
        E = v.x * pe + v.y;
        float cin = simd_shuffle_up(E, (ushort)1);
        if (lane == 0) cin = pe;
        float m = b.nu * cin;
        for (uint x = x0; x < x1; x++) { row[x] += m; m *= b.nu; }
        threadgroup_barrier(mem_flags::mem_threadgroup);
        if (t == 0) row[len - 1] *= b.bscale;
        threadgroup_barrier(mem_flags::mem_threadgroup);
        prev = 0.0f;
        for (uint x = x1; x > x0; x--) { prev = row[x - 1] + b.nu * prev; row[x - 1] = prev; }
        v = scanAffineDown(float2(A, prev), lane);
        if (lane == 0) gtot[sg] = v;
        threadgroup_barrier(mem_flags::mem_threadgroup);
        pe = 0.0f;
        for (int g = int(G) - 1; g > int(sg); g--) pe = gtot[g].x * pe + gtot[g].y;
        E = v.x * pe + v.y;
        cin = simd_shuffle_down(E, (ushort)1);
        if (lane == 31) cin = pe;
        m = b.nu * cin;
        for (uint x = x1; x > x0; x--) { row[x - 1] += m; m *= b.nu; }
        threadgroup_barrier(mem_flags::mem_threadgroup);
    }
    for (uint x = t; x < len; x += tn) buf[base + x * st] = row[x];
}
