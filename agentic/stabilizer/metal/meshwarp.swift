// meshwarp - forward-mesh warp of planar 4:2:0 video on the GPU (Metal).
//
//   meshwarp W H NVX NVY BORDER_Y KERNEL < stream > stream
//
// Input stream, per frame: NVY*NVX*2 float32 output positions of the mesh vertices (normalised 0..1, x right,
// y down; vertex (i,j) samples source texture coordinate (i/(NVX-1), j/(NVY-1))), then the Y plane (W*H bytes)
// and the U and V planes ((W/2)*(H/2) bytes each). Output stream: the warped Y, U, V planes.
// Each mesh cell is drawn as two triangles (split along the (i,j)-(i+1,j+1) diagonal), so the warp is
// piecewise linear: the same definition the Python CPU fallback uses. Pixels not covered by the mesh get
// BORDER_Y and neutral chroma (128). KERNEL: 0 = bilinear, 1 = Lanczos-3 (default).
import Foundation
import Metal

let shaderSrc = """
#include <metal_stdlib>
using namespace metal;
struct VIn { float2 pos; float2 tex; };
struct VOut { float4 pos [[position]]; float2 tex; };
vertex VOut vmain(const device VIn* v [[buffer(0)]], uint vid [[vertex_id]]) {
    VOut o; float2 p = v[vid].pos;
    o.pos = float4(2.0 * p.x - 1.0, 1.0 - 2.0 * p.y, 0.0, 1.0); o.tex = v[vid].tex; return o;
}
inline float lz(float x) {
    x = fabs(x); if (x < 1e-5) return 1.0; if (x >= 3.0) return 0.0;
    float px = M_PI_F * x; return 3.0 * sin(px) * sin(px / 3.0) / (px * px);
}
fragment float fmain(VOut in [[stage_in]], texture2d<float, access::read> src [[texture(0)]],
                     constant int& kernel_ [[buffer(0)]]) {
    float w = src.get_width(), h = src.get_height();
    float2 p = in.tex * float2(w, h) - 0.5;
    int2 mx = int2(w - 1, h - 1);
    if (kernel_ == 0) {
        float2 f = floor(p); float2 a = p - f; int2 i0 = int2(f);
        float s00 = src.read(uint2(clamp(i0, int2(0), mx))).r;
        float s10 = src.read(uint2(clamp(i0 + int2(1, 0), int2(0), mx))).r;
        float s01 = src.read(uint2(clamp(i0 + int2(0, 1), int2(0), mx))).r;
        float s11 = src.read(uint2(clamp(i0 + int2(1, 1), int2(0), mx))).r;
        return mix(mix(s00, s10, a.x), mix(s01, s11, a.x), a.y);
    }
    float2 f = floor(p); int2 i0 = int2(f); float2 a = p - f;
    float wx[6], wy[6]; float sx = 0, sy = 0;
    for (int k = 0; k < 6; k++) { wx[k] = lz(a.x - (k - 2)); sx += wx[k]; wy[k] = lz(a.y - (k - 2)); sy += wy[k]; }
    float acc = 0;
    for (int j = 0; j < 6; j++) {
        float row = 0;
        for (int i = 0; i < 6; i++) {
            int2 q = clamp(i0 + int2(i - 2, j - 2), int2(0), mx);
            row += wx[i] * src.read(uint2(q)).r;
        }
        acc += wy[j] * row;
    }
    return clamp(acc / (sx * sy), 0.0, 1.0);
}
"""

func fail(_ m: String) -> Never { FileHandle.standardError.write((m + "\n").data(using: .utf8)!); exit(1) }

let a = CommandLine.arguments
if a.count < 7 { fail("usage: meshwarp W H NVX NVY BORDER_Y KERNEL") }
let W = Int(a[1])!, H = Int(a[2])!, NVX = Int(a[3])!, NVY = Int(a[4])!
let borderY = Double(a[5])! / 255.0
var kern: Int32 = Int32(a[6])!
guard let dev = MTLCreateSystemDefaultDevice() else { fail("no Metal device") }
let lib: MTLLibrary
do { lib = try dev.makeLibrary(source: shaderSrc, options: nil) } catch { fail("shader: \(error)") }
let pd = MTLRenderPipelineDescriptor()
pd.vertexFunction = lib.makeFunction(name: "vmain")
pd.fragmentFunction = lib.makeFunction(name: "fmain")
pd.colorAttachments[0].pixelFormat = .r8Unorm
let pipe: MTLRenderPipelineState
do { pipe = try dev.makeRenderPipelineState(descriptor: pd) } catch { fail("pipeline: \(error)") }
guard let queue = dev.makeCommandQueue() else { fail("queue") }

func tex(_ w: Int, _ h: Int, _ rt: Bool) -> MTLTexture {
    let d = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .r8Unorm, width: w, height: h, mipmapped: false)
    d.usage = rt ? [.renderTarget, .shaderRead] : [.shaderRead]
    d.storageMode = .shared
    return dev.makeTexture(descriptor: d)!
}
let planes = [(W, H), (W / 2, H / 2), (W / 2, H / 2)]
let srcT = planes.map { tex($0.0, $0.1, false) }
let dstT = planes.map { tex($0.0, $0.1, true) }

// index buffer: two triangles per cell
var idx = [UInt32]()
for j in 0..<(NVY - 1) { for i in 0..<(NVX - 1) {
    let v00 = UInt32(j * NVX + i), v10 = v00 + 1, v01 = UInt32((j + 1) * NVX + i), v11 = v01 + 1
    idx += [v00, v10, v11, v00, v11, v01]
} }
let ibuf = dev.makeBuffer(bytes: idx, length: idx.count * 4, options: .storageModeShared)!
let nv = NVX * NVY
let vbuf = dev.makeBuffer(length: nv * 16, options: .storageModeShared)!
let vp = vbuf.contents().bindMemory(to: Float.self, capacity: nv * 4)
for j in 0..<NVY { for i in 0..<NVX {
    let k = (j * NVX + i) * 4
    vp[k + 2] = Float(i) / Float(NVX - 1); vp[k + 3] = Float(j) / Float(NVY - 1)
} }

let inH = FileHandle.standardInput, outH = FileHandle.standardOutput
func readExactly(_ n: Int) -> Data? {
    var d = Data(capacity: n)
    while d.count < n {
        let c = inH.readData(ofLength: n - d.count)
        if c.isEmpty { return nil }
        d.append(c)
    }
    return d
}
let posBytes = nv * 2 * 4
var frames = 0
while true {
    guard let pos = readExactly(posBytes) else { break }
    pos.withUnsafeBytes { (b: UnsafeRawBufferPointer) in
        let f = b.bindMemory(to: Float.self)
        for k in 0..<nv { vp[k * 4] = f[k * 2]; vp[k * 4 + 1] = f[k * 2 + 1] }
    }
    guard let cb = queue.makeCommandBuffer() else { fail("cb") }
    for p in 0..<3 {
        let (w, h) = planes[p]
        guard let d = readExactly(w * h) else { fail("short frame") }
        d.withUnsafeBytes { b in
            srcT[p].replace(region: MTLRegionMake2D(0, 0, w, h), mipmapLevel: 0, withBytes: b.baseAddress!, bytesPerRow: w)
        }
        let rp = MTLRenderPassDescriptor()
        rp.colorAttachments[0].texture = dstT[p]
        rp.colorAttachments[0].loadAction = .clear
        rp.colorAttachments[0].storeAction = .store
        rp.colorAttachments[0].clearColor = MTLClearColor(red: p == 0 ? borderY : 128.0 / 255.0, green: 0, blue: 0, alpha: 1)
        let enc = cb.makeRenderCommandEncoder(descriptor: rp)!
        enc.setRenderPipelineState(pipe)
        enc.setVertexBuffer(vbuf, offset: 0, index: 0)
        enc.setFragmentTexture(srcT[p], index: 0)
        enc.setFragmentBytes(&kern, length: 4, index: 0)
        enc.drawIndexedPrimitives(type: .triangle, indexCount: idx.count, indexType: .uint32, indexBuffer: ibuf, indexBufferOffset: 0)
        enc.endEncoding()
    }
    cb.commit()
    cb.waitUntilCompleted()
    var out = Data(count: W * H * 3 / 2)
    out.withUnsafeMutableBytes { (b: UnsafeMutableRawBufferPointer) in
        var o = 0
        for p in 0..<3 {
            let (w, h) = planes[p]
            dstT[p].getBytes(b.baseAddress! + o, bytesPerRow: w, from: MTLRegionMake2D(0, 0, w, h), mipmapLevel: 0)
            o += w * h
        }
    }
    outH.write(out)
    frames += 1
}
FileHandle.standardError.write("meshwarp: \(frames) frames\n".data(using: .utf8)!)
