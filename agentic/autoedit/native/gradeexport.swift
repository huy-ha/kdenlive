// SPDX-FileCopyrightText: 2026 huy-ha
// SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
//
// gradeexport: the native (Metal) version of render.py's per-clip ffmpeg picture chain. See ../RENDER.md "Fast export".
// VideoToolbox decode (AVAssetReader) -> Metal kernels (Kernels.metal) -> VideoToolbox HEVC Main10 (AVAssetWriter).
// Video only: the caller (fastexport.py) remuxes the camera audio (stream copy) and metadata with ffmpeg.
// Build: native/build.sh OUTDIR   (swiftc -O; Kernels.metal is copied next to the binary and compiled at start, 0.4 s)
// Run:   gradeexport config.json   (the config is written by fastexport.py; keys are read below)
// Output: one JSON line {"progress": n} every 12 frames, then one JSON summary line; errors on stderr, exit 1.
import Foundation
import AVFoundation
import Metal
import CoreVideo
import VideoToolbox

func die(_ s: String) -> Never { FileHandle.standardError.write((s + "\n").data(using: .utf8)!); exit(1) }

struct Params {
    var W: UInt32 = 0, H: UInt32 = 0, S: UInt32 = 0, nlut: UInt32 = 0
    var w: (Float, Float, Float, Float, Float, Float, Float, Float) = (0, 0, 0, 0, 0, 0, 0, 0)
    var ec: (Float, Float, Float, Float, Float, Float) = (0, 0, 0, 0, 0, 0)
    var thr: Float = -1
    var tint: (Float, Float, Float) = (1, 1, 1)
    var amount: Float = 0
    var gpost: Float = 1
    var lim: (Float, Float, Float) = (-1, -1, -1)
    var knee: Float = -1, top: Float = 0
    var grainOn: Float = 0, gpostGrain: Float = 1, grainStrength: Float = 0
    var frame: UInt32 = 0
    var dc: (Float, Float, Float, Float, Float, Float, Float, Float) = (0, 0, 0, 0, 0, 0, 0, 0)
    var dbg: UInt32 = 0
    var gscale: UInt32 = 1
    var kOn: UInt32 = 0, kW: UInt32 = 0, kH: UInt32 = 0
    var kR: Int32 = 0
    var kEps: Float = 0
    var klum: (Float, Float, Float) = (0, 0, 0)
    var ku: (Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float) = (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
}
struct BlurP { var W: UInt32, H: UInt32, steps: UInt32; var nu: Float, bscale: Float }

func gblurParams(_ sigma: Double, _ steps: Int) -> (nu: Float, bscale: Float, post: Double) {
    let lambda = sigma * sigma / (2.0 * Double(steps))
    let dnu = (1.0 + 2.0 * lambda - (1.0 + 4.0 * lambda).squareRoot()) / (2.0 * lambda)
    var post = pow(dnu / lambda, Double(steps))
    if !post.isNormal { post = 1 }
    return (Float(dnu), Float(1.0 / (1.0 - dnu)), post)
}
func sinc(_ x: Double) -> Double { x == 0 ? 1 : sin(Double.pi * x) / (Double.pi * x) }
func lanczos3(_ x: Double) -> Double { abs(x) >= 3 ? 0 : sinc(x) * sinc(x / 3) }
func cubic(_ x0: Double, B: Double = 0, C: Double = 0.6) -> Double {
    let x = abs(x0)
    if x < 1 { return ((12 - 9 * B - 6 * C) * x * x * x + (-18 + 12 * B + 6 * C) * x * x + (6 - 2 * B)) / 6 }
    if x < 2 { return ((-B - 6 * C) * x * x * x + (6 * B + 30 * C) * x * x + (-12 * B - 48 * C) * x + (8 * B + 24 * C)) / 6 }
    return 0
}

func loadCube(_ path: String) -> (Int, [SIMD4<Float>]) {
    // byte-level parser with strtof (Swift String splitting took ~0.6 s per 65^3 cube)
    guard var data = FileManager.default.contents(atPath: path) else { die("cannot read \(path)") }
    data.append(0)
    var size = 0; var v: [SIMD4<Float>] = []
    data.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
        let base = raw.baseAddress!.assumingMemoryBound(to: CChar.self)
        var p = base
        let end = base + raw.count - 1
        while p < end {
            let c = UInt8(bitPattern: p.pointee)
            if c == 10 || c == 13 || c == 32 || c == 9 { p += 1; continue }
            if (c >= 48 && c <= 57) || c == 45 || c == 46 || c == 43 {      // a data line: three numbers
                var f = [Float](repeating: 0, count: 3); var q = p
                for i in 0..<3 { var e: UnsafeMutablePointer<CChar>? = nil; f[i] = strtof(q, &e); q = UnsafePointer(e!) }
                v.append(SIMD4<Float>(f[0], f[1], f[2], 0)); p = q; continue
            }
            // keyword line
            var e = p; while e < end && e.pointee != 10 { e += 1 }
            let line = String(decoding: UnsafeRawBufferPointer(start: p, count: e - p), as: UTF8.self)
            if line.hasPrefix("LUT_3D_SIZE") { size = Int(line.split(separator: " ").last!.trimmingCharacters(in: .whitespaces))!; v.reserveCapacity(size * size * size) }
            p = e
        }
    }
    if size == 0 || v.count != size * size * size { die("bad cube \(path)") }
    return (size, v)
}

// ---------------------------------------------------------------- config
let args = CommandLine.arguments
if args.count < 2 { die("usage: gradeexport config.json") }
guard let cdata = FileManager.default.contents(atPath: args[1]),
      let cfg = try? JSONSerialization.jsonObject(with: cdata) as? [String: Any] else { die("bad config") }
let src = cfg["src"] as! String, outPath = cfg["out"] as! String
let ss = (cfg["ss"] as? Double) ?? 0, dur = (cfg["t"] as? Double) ?? -1
let lutPaths = cfg["luts"] as! [String]
let weights = cfg["weights"] as? [[Double]]          // per output frame (sendcmd rule applied by the caller) or nil
let quality = (cfg["quality"] as? Double) ?? 0.82
let glowC = cfg["glow"] as? [String: Any], grainC = cfg["grain"] as? [String: Any]
let limC = cfg["lim"] as? [Double], kneeC = cfg["knee"] as? [Double]
let dumpFrame = (cfg["dump_frame"] as? Int) ?? -1, dumpDir = cfg["dump_dir"] as? String
let inflightMax = (cfg["inflight"] as? Int) ?? 3
// optional segment of the piece [seg0, seg1) in source seconds (for splitting one clip over several encoders); frame
// numbering (grain seed, white-balance weights) stays relative to ss
let seg = cfg["seg"] as? [Double]

// ---------------------------------------------------------------- metal
guard let dev = MTLCreateSystemDefaultDevice(), let queue = dev.makeCommandQueue() else { die("no Metal") }
let kpath = (cfg["kernels"] as? String) ?? (URL(fileURLWithPath: args[0]).resolvingSymlinksInPath().deletingLastPathComponent().appendingPathComponent("Kernels.metal").path)
guard let ksrc = try? String(contentsOfFile: kpath, encoding: .utf8) else { die("cannot read \(kpath)") }
let tStart = Date()
let lib: MTLLibrary
do { lib = try dev.makeLibrary(source: ksrc, options: nil) } catch { die("metal compile: \(error)") }
func pso(_ n: String) -> MTLComputePipelineState { try! dev.makeComputePipelineState(function: lib.makeFunction(name: n)!) }
let pMain = pso("k_main"), pBH = pso("k_blurH"), pBV = pso("k_blurV"), pGrain = pso("k_grain"), pFinal = pso("k_final"), pChroma = pso("k_chroma"), pDown = pso("k_down"), pKlum = pso("k_klum"), pKbH = pso("k_boxH"), pKbV = pso("k_boxV")

var S = 0; var lutData: [SIMD4<Float>] = []
for lp in lutPaths { let (s, v) = loadCube(lp); if S != 0 && s != S { die("LUT sizes differ") }; S = s; lutData += v }
let tCompiled = Date().timeIntervalSince(tStart)
let lutBuf = dev.makeBuffer(bytes: lutData, length: lutData.count * 16, options: .storageModeShared)!

// ---------------------------------------------------------------- reader
let asset = AVURLAsset(url: URL(fileURLWithPath: src))
guard let vtrack = asset.tracks(withMediaType: .video).first else { die("no video track") }
let reader = try! AVAssetReader(asset: asset)
let ts = vtrack.naturalTimeScale
let ssT = CMTime(seconds: ss, preferredTimescale: ts)
let rd0 = seg?[0] ?? ss, rd1 = seg?[1] ?? (dur > 0 ? ss + dur : -1)
reader.timeRange = CMTimeRange(start: CMTime(seconds: max(rd0 - 0.5, 0), preferredTimescale: ts),
                               duration: rd1 > 0 ? CMTime(seconds: rd1 - max(rd0 - 0.5, 0) + 0.5, preferredTimescale: ts) : .positiveInfinity)
let rout = AVAssetReaderTrackOutput(track: vtrack, outputSettings: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_422YpCbCr10BiPlanarFullRange,
    kCVPixelBufferMetalCompatibilityKey as String: true,
    kCVPixelBufferIOSurfacePropertiesKey as String: [:]])
rout.alwaysCopiesSampleData = false
reader.add(rout)
let sz = vtrack.naturalSize
let W = Int(sz.width), H = Int(sz.height)
// frame rate: from the config (fastexport.py passes the stream's exact rate), else the track's nominal rate. Frame
// numbers (grain seed, white-balance weights) are counted at this rate from ss.
let fps: Double = (cfg["fps"] as? Double) ?? Double(vtrack.nominalFrameRate > 0 ? vtrack.nominalFrameRate : 24000.0 / 1001.0)
func progress(_ n: Int) { FileHandle.standardOutput.write("{\"progress\": \(n)}\n".data(using: .utf8)!) }

// ---------------------------------------------------------------- writer
let outURL = URL(fileURLWithPath: outPath)
try? FileManager.default.removeItem(at: outURL)
let writer = try! AVAssetWriter(outputURL: outURL, fileType: .mov)
var compProps: [String: Any] = [AVVideoQualityKey: quality,
    AVVideoProfileLevelKey: kVTProfileLevel_HEVC_Main10_AutoLevel as String,
    AVVideoAllowFrameReorderingKey: false,
    AVVideoMaxKeyFrameIntervalKey: (cfg["gop"] as? Int) ?? 12,   // ffmpeg's default gop_size
    AVVideoExpectedSourceFrameRateKey: Int(fps.rounded())]
for (k, v) in (cfg["vt_props"] as? [String: Any]) ?? [:] { compProps[k] = v }   // experiments
let vin = AVAssetWriterInput(mediaType: .video, outputSettings: [
    AVVideoCodecKey: AVVideoCodecType.hevc, AVVideoWidthKey: W, AVVideoHeightKey: H,
    AVVideoColorPropertiesKey: [AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2,
                                AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_709_2,
                                AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2],
    AVVideoCompressionPropertiesKey: compProps])
vin.expectsMediaDataInRealTime = false
vin.mediaTimeScale = ts
let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: vin, sourcePixelBufferAttributes: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange,
    kCVPixelBufferWidthKey as String: W, kCVPixelBufferHeightKey as String: H,
    kCVPixelBufferMetalCompatibilityKey as String: true, kCVPixelBufferIOSurfacePropertiesKey as String: [:]])
writer.add(vin)
if !writer.startWriting() { die("writer: \(String(describing: writer.error))") }
writer.startSession(atSourceTime: .zero)
if !reader.startReading() { die("reader: \(String(describing: reader.error))") }

var tcache: CVMetalTextureCache?
CVMetalTextureCacheCreate(nil, nil, dev, nil, &tcache)
func tex(_ pb: CVPixelBuffer, _ plane: Int, _ fmt: MTLPixelFormat) -> (MTLTexture, CVMetalTexture) {
    var t: CVMetalTexture?
    let r = CVMetalTextureCacheCreateTextureFromImage(nil, tcache!, pb, nil, fmt, CVPixelBufferGetWidthOfPlane(pb, plane), CVPixelBufferGetHeightOfPlane(pb, plane), plane, &t)
    if r != kCVReturnSuccess { die("texture \(r)") }
    return (CVMetalTextureGetTexture(t!)!, t!)
}

// ---------------------------------------------------------------- per-run parameters
var P = Params()
P.W = UInt32(W); P.H = UInt32(H); P.S = UInt32(S); P.nlut = UInt32(lutPaths.count)
do {   // chroma taps
    let de: [Double] = [2.75, 1.75, 0.75, 0.25, 1.25, 2.25].map { lanczos3($0) }; let se = de.reduce(0, +)
    let e = de.map { Float($0 / se) }; P.ec = (e[0], e[1], e[2], e[3], e[4], e[5])
    let dd: [Double] = [3.5, 2.5, 1.5, 0.5, 0.5, 1.5, 2.5, 3.5].map { cubic($0 / 2) }; let sd = dd.reduce(0, +)
    let d = dd.map { Float($0 / sd) }; P.dc = (d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7])
}
var glowBlur: BlurP? = nil
if let g = glowC {
    P.thr = Float(g["threshold"] as! Double)
    let t = g["tint"] as! [Double]; P.tint = (Float(t[0]), Float(t[1]), Float(t[2]))
    P.amount = Float(g["amount"] as! Double)
    let f = (cfg["glow_scale"] as? Int) ?? 1
    P.gscale = UInt32(f)
    let gp = gblurParams((g["sigma"] as! Double) / Double(f), (g["steps"] as? Int) ?? 3)
    P.gpost = Float(gp.post * gp.post)
    glowBlur = BlurP(W: UInt32(W / f), H: UInt32(H / f), steps: UInt32((g["steps"] as? Int) ?? 3), nu: gp.nu, bscale: gp.bscale)
}
var grainBlur: BlurP? = nil
if let g = grainC {
    P.grainOn = 1; P.grainStrength = Float(g["strength"] as! Double)
    let sg = (g["sigma"] as? Double) ?? 0
    if sg > 0 {
        let gp = gblurParams(sg, 1); P.gpostGrain = Float(gp.post * gp.post)
        grainBlur = BlurP(W: UInt32(W), H: UInt32(H), steps: 1, nu: gp.nu, bscale: gp.bscale)
    }
}
// Kelvin local highlights (export_kelvin.py / kelvin_look.highlights_prefilter)
let kelC = cfg["kelvin"] as? [String: Any]
var ktab = [Float](repeating: 32768, count: 65536)
if let k = kelC {
    P.kOn = 1; P.kW = UInt32(W / 4); P.kH = UInt32(H / 4); P.kR = Int32(k["radius"] as! Int); P.kEps = Float(k["eps"] as! Double)
    let l = k["lum"] as! [Double]; P.klum = (Float(l[0]), Float(l[1]), Float(l[2]))
    var u = [Float]()
    for d in [[1.625, 0.625, 0.375, 1.375], [1.875, 0.875, 0.125, 1.125], [1.125, 0.125, 0.875, 1.875], [1.375, 0.375, 0.625, 1.625]] {
        let w = d.map { cubic($0) }; let sw = w.reduce(0, +); u += w.map { Float($0 / sw) }
    }
    P.ku = (u[0], u[1], u[2], u[3], u[4], u[5], u[6], u[7], u[8], u[9], u[10], u[11], u[12], u[13], u[14], u[15])
    // lutrgb: clip(32767.5 + 65535*K*exp(-0.5*(ym/1.5)^2)*(ym >= -4), 0, 65535), ym = 3.321928*(1023*val/65535-420)/261.5 + C; truncated
    let K = k["k"] as! Double, C = k["const"] as! Double
    for v in 0..<65536 {
        let ym = 3.321928 * (1023.0 * Double(v) / 65535.0 - 420.0) / 261.5 + C
        let o = 32767.5 + 65535.0 * K * exp(-0.5 * pow(ym / 1.5, 2)) * (ym >= -4 ? 1 : 0)
        ktab[v] = Float(Int(min(max(o, 0), 65535)))
    }
}
if let l = limC { P.lim = (Float(l[0]), Float(l[1]), Float(l[2])) }
if let k = kneeC { P.knee = Float(k[0]); P.top = Float(k[1]) }

let N = W * H
let bufA = dev.makeBuffer(length: N * 8, options: dumpFrame >= 0 ? .storageModeShared : .storageModePrivate)!
let bufX = dev.makeBuffer(length: dumpFrame >= 0 ? N * 8 : 16, options: .storageModeShared)!
let bufGlow = dev.makeBuffer(length: glowBlur != nil ? N * 12 : 16, options: dumpFrame >= 0 ? .storageModeShared : .storageModePrivate)!
let bufGrain = dev.makeBuffer(length: P.grainOn > 0 ? N * 4 : 16, options: .storageModePrivate)!
let kN = kelC != nil ? (W / 4) * (H / 4) : 1
let kI = dev.makeBuffer(length: kN * 4, options: .storageModePrivate)!, kT = dev.makeBuffer(length: kN * 8, options: .storageModePrivate)!
let kA = dev.makeBuffer(length: kN * 4, options: .storageModePrivate)!, kB = dev.makeBuffer(length: kN * 4, options: .storageModePrivate)!
let kG = dev.makeBuffer(length: kN * 4, options: dumpFrame >= 0 ? .storageModeShared : .storageModePrivate)!
let kTab = dev.makeBuffer(bytes: ktab, length: 65536 * 4, options: .storageModeShared)!
let bufC = dev.makeBuffer(length: N * 8, options: .storageModePrivate)!

func setW(_ p: inout Params, _ ws: [Double]) {
    var a = [Float](repeating: 0, count: 8)
    let s = ws.reduce(0, +)
    for (i, x) in ws.enumerated() where i < 8 { a[i] = Float(s > 0 ? x / s : x) }
    p.w = (a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7])
}
setW(&P, [1] + [Double](repeating: 0, count: max(lutPaths.count - 1, 0)))

struct Flight { let cb: MTLCommandBuffer; let out: CVPixelBuffer; let pts: CMTime; let keep: [Any] }
var inflight: [Flight] = []
var tGpu = 0.0, tGpuWait = 0.0, tEncWait = 0.0, tRead = 0.0
func appendDone(_ f: Flight) {
    let a0 = Date()
    f.cb.waitUntilCompleted()
    let a1 = Date(); tGpuWait += a1.timeIntervalSince(a0); tGpu += f.cb.gpuEndTime - f.cb.gpuStartTime
    if let e = f.cb.error { die("gpu: \(e)") }
    while !vin.isReadyForMoreMediaData { usleep(300) }
    tEncWait += Date().timeIntervalSince(a1)
    if !adaptor.append(f.out, withPresentationTime: f.pts) { die("append: \(String(describing: writer.error))") }
}
func dumpRaw(_ pb: CVPixelBuffer, _ name: String) {
    CVPixelBufferLockBaseAddress(pb, .readOnly)
    var d = Data()
    for pl in 0..<CVPixelBufferGetPlaneCount(pb) {
        let base = CVPixelBufferGetBaseAddressOfPlane(pb, pl)!, bpr = CVPixelBufferGetBytesPerRowOfPlane(pb, pl)
        let w = CVPixelBufferGetWidthOfPlane(pb, pl) * (pl == 0 ? 2 : 4)
        for y in 0..<CVPixelBufferGetHeightOfPlane(pb, pl) { d.append(Data(bytes: base + y * bpr, count: w)) }
    }
    CVPixelBufferUnlockBaseAddress(pb, .readOnly)
    try! d.write(to: URL(fileURLWithPath: dumpDir! + "/" + name))
}

if (cfg["decode_only"] as? Bool) == true {   // benchmark: VideoToolbox decode into the Metal-ready format, nothing else
    let d0 = Date(); var n = 0
    while let sb = rout.copyNextSampleBuffer() { if CMSampleBufferGetImageBuffer(sb) != nil { n += 1 }; if dur > 0 && CMSampleBufferGetPresentationTimeStamp(sb).seconds >= ss + dur { break } }
    let e = Date().timeIntervalSince(d0)
    print("{\"decoded\": \(n), \"seconds\": \(String(format: "%.2f", e)), \"fps\": \(String(format: "%.1f", Double(n) / e))}")
    exit(0)
}
let tSetup = Date().timeIntervalSince(tStart)
var nOut = 0, firstPts: CMTime? = nil
let t0 = Date()
let endT = min(dur > 0 ? ss + dur : Double.infinity, seg?[1] ?? Double.infinity)
let startT = max(ss, seg?[0] ?? ss)
var r0 = Date()
while let sb = rout.copyNextSampleBuffer() {
    tRead += Date().timeIntervalSince(r0)
    defer { r0 = Date() }
    guard let ib = CMSampleBufferGetImageBuffer(sb) else { continue }
    let pts = CMSampleBufferGetPresentationTimeStamp(sb)
    let tsec = pts.seconds
    if tsec < startT - 1e-6 { continue }
    if tsec >= endT - 1e-6 { break }
    if firstPts == nil { firstPts = pts }
    if let ws = weights {   // sendcmd: the last command whose time (n/FPS - 0.004) is <= the frame's time after -ss
        let rel = tsec - ss
        let n = min(max(Int(floor((rel + 0.004) * fps + 1e-9)), 0), ws.count - 1)
        setW(&P, ws[n])
    }
    P.frame = UInt32(max(Int((tsec - ss) * fps + 0.5), 0))
    var outPB: CVPixelBuffer?
    CVPixelBufferPoolCreatePixelBuffer(nil, adaptor.pixelBufferPool!, &outPB)
    guard let opb = outPB else { die("pool") }
    let (yT, y1) = tex(ib, 0, .r16Uint), (cT, c1) = tex(ib, 1, .rg16Uint)
    let (yo, y2) = tex(opb, 0, .r16Uint), (co, c2) = tex(opb, 1, .rg16Uint)
    let cb = queue.makeCommandBuffer()!
    let enc = cb.makeComputeCommandEncoder()!
    var p = P
    p.dbg = (nOut == dumpFrame) ? 1 : 0
    if P.kOn == 1 {
        let kg = MTLSize(width: Int(P.kW), height: Int(P.kH), depth: 1), tg = MTLSize(width: 16, height: 16, depth: 1)
        var m0: UInt32 = 0, m1: UInt32 = 1
        enc.setComputePipelineState(pKlum); enc.setTexture(yT, index: 0); enc.setTexture(cT, index: 1)
        enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 0); enc.setBuffer(kI, offset: 0, index: 1)
        enc.dispatchThreads(kg, threadsPerThreadgroup: tg)
        enc.setComputePipelineState(pKbH); enc.setBuffer(kI, offset: 0, index: 0); enc.setBuffer(kI, offset: 0, index: 1); enc.setBuffer(kT, offset: 0, index: 2)
        enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 3); enc.setBytes(&m0, length: 4, index: 4)
        enc.dispatchThreads(kg, threadsPerThreadgroup: tg)
        enc.setComputePipelineState(pKbV); enc.setBuffer(kT, offset: 0, index: 0); enc.setBuffer(kI, offset: 0, index: 1); enc.setBuffer(kA, offset: 0, index: 2)
        enc.setBuffer(kB, offset: 0, index: 3); enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 4); enc.setBytes(&m0, length: 4, index: 5)
        enc.dispatchThreads(kg, threadsPerThreadgroup: tg)
        enc.setComputePipelineState(pKbH); enc.setBuffer(kA, offset: 0, index: 0); enc.setBuffer(kB, offset: 0, index: 1); enc.setBuffer(kT, offset: 0, index: 2)
        enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 3); enc.setBytes(&m1, length: 4, index: 4)
        enc.dispatchThreads(kg, threadsPerThreadgroup: tg)
        enc.setComputePipelineState(pKbV); enc.setBuffer(kT, offset: 0, index: 0); enc.setBuffer(kI, offset: 0, index: 1); enc.setBuffer(kG, offset: 0, index: 2)
        enc.setBuffer(kB, offset: 0, index: 3); enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 4); enc.setBytes(&m1, length: 4, index: 5)
        enc.dispatchThreads(kg, threadsPerThreadgroup: tg)
    }
    enc.setComputePipelineState(pMain)
    enc.setTexture(yT, index: 0); enc.setTexture(cT, index: 1)
    enc.setBuffer(kG, offset: 0, index: 4); enc.setBuffer(kTab, offset: 0, index: 5)
    enc.setBuffer(lutBuf, offset: 0, index: 0); enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 1)
    enc.setBuffer(bufA, offset: 0, index: 2); enc.setBuffer(bufGlow, offset: 0, index: 3)
    enc.dispatchThreads(MTLSize(width: W, height: H, depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
    func blur(_ buf: MTLBuffer, _ bp: BlurP, _ planes: Int) {
        var b = bp
        enc.setComputePipelineState(pBH); enc.setBuffer(buf, offset: 0, index: 0); enc.setBytes(&b, length: MemoryLayout<BlurP>.stride, index: 1)
        enc.dispatchThreads(MTLSize(width: Int(bp.H) * planes, height: 1, depth: 1), threadsPerThreadgroup: MTLSize(width: 64, height: 1, depth: 1))
        enc.setComputePipelineState(pBV)
        enc.dispatchThreads(MTLSize(width: Int(bp.W) * planes, height: 1, depth: 1), threadsPerThreadgroup: MTLSize(width: 64, height: 1, depth: 1))
    }
    if let gb = glowBlur {
        if P.gscale > 1 {
            enc.setComputePipelineState(pDown); enc.setBuffer(bufA, offset: 0, index: 0); enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 1)
            enc.setBuffer(bufGlow, offset: 0, index: 2)
            enc.dispatchThreads(MTLSize(width: Int(gb.W), height: Int(gb.H), depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
        }
        blur(bufGlow, gb, 3)
    }
    if P.grainOn > 0 {
        enc.setComputePipelineState(pGrain); enc.setBuffer(bufGrain, offset: 0, index: 0); enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 1)
        enc.dispatchThreads(MTLSize(width: W, height: H, depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
        if let gb = grainBlur { blur(bufGrain, gb, 1) }
    }
    enc.setComputePipelineState(pFinal)
    enc.setBuffer(bufA, offset: 0, index: 0); enc.setBuffer(bufGlow, offset: 0, index: 1); enc.setBuffer(bufGrain, offset: 0, index: 2)
    enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 3); enc.setBuffer(bufC, offset: 0, index: 4); enc.setTexture(yo, index: 0); enc.setBuffer(bufX, offset: 0, index: 5)
    enc.dispatchThreads(MTLSize(width: W, height: H, depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
    enc.setComputePipelineState(pChroma)
    enc.setBuffer(bufC, offset: 0, index: 0); enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 1); enc.setTexture(co, index: 0)
    enc.dispatchThreads(MTLSize(width: W / 2, height: H / 2, depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
    enc.endEncoding()
    cb.commit()
    let f = Flight(cb: cb, out: opb, pts: CMTimeSubtract(pts, firstPts!), keep: [sb, y1, c1, y2, c2])
    if nOut == dumpFrame, let _ = dumpDir {
        cb.waitUntilCompleted(); dumpRaw(ib, "in_\(nOut).raw"); dumpRaw(opb, "out_\(nOut).raw")
        try! Data(bytes: bufA.contents(), count: N * 8).write(to: URL(fileURLWithPath: dumpDir! + "/A_\(nOut).raw"))
        if kelC != nil { try! Data(bytes: kG.contents(), count: kN * 4).write(to: URL(fileURLWithPath: dumpDir! + "/K_\(nOut).raw")) }
        if glowBlur != nil { try! Data(bytes: bufGlow.contents(), count: N * 12).write(to: URL(fileURLWithPath: dumpDir! + "/G_\(nOut).raw")) }
        try! Data(bytes: bufX.contents(), count: N * 8).write(to: URL(fileURLWithPath: dumpDir! + "/X_\(nOut).raw"))
    }
    inflight.append(f)
    if inflight.count >= inflightMax { appendDone(inflight.removeFirst()) }
    nOut += 1
    if nOut % 12 == 0 { progress(nOut) }
}
for f in inflight { appendDone(f) }
inflight.removeAll()
progress(nOut)
if reader.status == .failed { die("read: \(String(describing: reader.error))") }
vin.markAsFinished()
let sem = DispatchSemaphore(value: 0)
writer.finishWriting { sem.signal() }
sem.wait()
if writer.status != .completed { die("finish: \(String(describing: writer.error))") }
let el = Date().timeIntervalSince(t0)
print("{\"frames\": \(nOut), \"seconds\": \(String(format: "%.2f", el)), \"fps\": \(String(format: "%.2f", Double(nOut) / el)), \"read_wait\": \(String(format: "%.2f", tRead)), \"gpu_wait\": \(String(format: "%.2f", tGpuWait)), \"enc_wait\": \(String(format: "%.2f", tEncWait)), \"setup_s\": \(String(format: "%.2f", tSetup)), \"compile_and_lut_s\": \(String(format: "%.2f", tCompiled)), \"gpu_ms_per_frame\": \(String(format: "%.2f", tGpu * 1000 / Double(max(nOut, 1))))}")
