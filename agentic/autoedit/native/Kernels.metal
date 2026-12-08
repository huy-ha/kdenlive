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
};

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
            float3 c = decodeRGB(yT, cT, p, uint2(gid.x * 4 + i, gid.y * 4 + j));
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
    float3 rgb = decodeRGB(yT, cT, p, gid);
    if (p.kOn) {   // Kelvin highlights: grainmerge of the offset table at the guided luminance (A + B - 32768)
        float off = ktab[uint(kUp(kg, p, gid))];
        rgb = clamp(rgb + off - 32768.0f, 0.0f, 65535.0f);
    }
    rgb *= (1.0f / 65535.0f);
    float3 o = 0;
    uint n3 = p.S * p.S * p.S;
    for (uint l = 0; l < p.nlut; l++) {
        if (p.w[l] != 0.0f) o += p.w[l] * tetra(luts + l * n3, p.S, rgb);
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
    for (int i = 0; i < 6; i++) { wx[i] = lz3(tx - (i - 2)); swx += wx[i]; wy[i] = lz3(ty - (i - 2)); swy += wy[i]; }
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
