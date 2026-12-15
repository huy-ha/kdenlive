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
    var gmul: Float = 1, gpin0: Float = 2, gpin1: Float = 3
    var gainOn: UInt32 = 0
    var gblack: (Float, Float, Float) = (0, 0, 0)
    var gu0: Float = 0, gu1: Float = 1, geps: Float = 0.001
    var gcc: Float = 2, gsoft: Float = 0.1, gdesat: Float = 0
}
struct DownP { var sw: UInt32, sh: UInt32, dw: UInt32, dh: UInt32, planes: UInt32; var rx: Float, ry: Float }
struct WarpP { var W: UInt32, H: UInt32; var cx: Float, cy: Float, ca: Float, sa: Float, k: Float, rs: Float; var plane: UInt32 }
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
    // [perf] a raw table (".f32": size^3 x 3 little-endian float32, red fastest, as the .cube rows): no text parsing
    if path.hasSuffix(".f32") {
        guard let d = FileManager.default.contents(atPath: path) else { die("cannot read \(path)") }
        let n = d.count / 12, s = Int(cbrt(Double(n)).rounded())
        if s * s * s != n { die("bad raw LUT \(path)") }
        var v = [SIMD4<Float>](repeating: .zero, count: n)
        d.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
            let f = raw.bindMemory(to: Float.self)
            for i in 0..<n { v[i] = SIMD4<Float>(f[3 * i], f[3 * i + 1], f[3 * i + 2], 0) }
        }
        return (s, v)
    }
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
// [slowmo] what this build can do, for fastexport.py (a config key the binary does not know would be ignored silently)
if args[1] == "--caps" { print("{\"caps\": [\"out_fps\"]}"); exit(0) }
guard let cdata = FileManager.default.contents(atPath: args[1]),
      let cfg = try? JSONSerialization.jsonObject(with: cdata) as? [String: Any] else { die("bad config") }
let src = cfg["src"] as! String, outPath = cfg["out"] as! String
let ss = (cfg["ss"] as? Double) ?? 0, dur = (cfg["t"] as? Double) ?? -1
let lutPaths = cfg["luts"] as! [String]
let weights = cfg["weights"] as? [[Double]]          // per output frame (sendcmd rule applied by the caller) or nil
let gains = cfg["gains"] as? [Double]                // [exactgain] stops per output frame (same indexing) or nil
let gainPin = cfg["gain_pin"] as? [Double]
let quality = (cfg["quality"] as? Double) ?? 0.82
let glowC = cfg["glow"] as? [String: Any], grainC = cfg["grain"] as? [String: Any]
let limC = cfg["lim"] as? [Double], kneeC = cfg["knee"] as? [Double]
let dumpFrame = (cfg["dump_frame"] as? Int) ?? -1, dumpDir = cfg["dump_dir"] as? String
// [perf] which dumps to write (default all): "in", "out", "A", "K", "G", "X"
let dumpOnly: Set<String>? = (cfg["dump_only"] as? [String]).map { Set($0) }
func wantDump(_ n: String) -> Bool { dumpOnly == nil || dumpOnly!.contains(n) }
// [perf] a still from an already decoded frame: "input_raw" = a file as written by dump "in" (the decoded 10-bit 4:2:2
// planes, Y W x H then CbCr W/2 x H, 16-bit); one frame at ss is rendered, nothing is read from the camera file
let inputRaw = cfg["input_raw"] as? String
let dumpXSize = cfg["dump_x_size"] as? [Int]      // [perf] write only the area-averaged picture (dumpSmallX)
let inflightMax = (cfg["inflight"] as? Int) ?? 3
// optional segment of the piece [seg0, seg1) in source seconds (for splitting one clip over several encoders); frame
// numbering (grain seed, white-balance weights) stays relative to ss
let seg = cfg["seg"] as? [Double]
let blurTN = Int(ProcessInfo.processInfo.environment["GE_BLUR_TN"] ?? (ProcessInfo.processInfo.environment["GE_BLUR_SCAN"] != "0" ? "128" : "64")) ?? 64
let blurScan = ProcessInfo.processInfo.environment["GE_BLUR_SCAN"] != "0"     // [perf] k_gblurTG2 (journal K9)
let blurTG = (cfg["blur_tg"] as? Bool) ?? (ProcessInfo.processInfo.environment["GE_BLUR_TG"] != "0")   // [perf] see k_gblurTG
let nullEncode = (cfg["null_encode"] as? Bool) == true     // benchmark: render every frame, never hand it to the encoder
// [exportspeed2] a second, smaller deliverable made in the same pass ("out2": {"path", "width", "height", "bitrate"
// (bits/s, else "quality")}); "primary": false skips the full-size file (direct 1080p export)
let out2C = cfg["out2"] as? [String: Any]
let primary = (cfg["primary"] as? Bool) ?? true
// [steadyrender] the steadying transform track: "stab": {"first": n0, "frames": [[cx, cy, angle, k, rs], ...]}: entry i is
// the source frame n0 + i (frame number = round(time x fps) in the camera file); applied to the decoded 10-bit source
// before the grade (k_warp in Kernels.metal). rs: rolling-shutter shear (x shift per frame height, part of the width).
// Absent: the picture is untouched.
let stabFrames: [[Double]]? = (cfg["stab"] as? [String: Any])?["frames"] as? [[Double]]
let stabFirst: Int = ((cfg["stab"] as? [String: Any])?["first"] as? Int) ?? 0

// ---------------------------------------------------------------- metal
guard let dev = MTLCreateSystemDefaultDevice(), let queue = dev.makeCommandQueue() else { die("no Metal") }
let kpath = (cfg["kernels"] as? String) ?? (URL(fileURLWithPath: args[0]).resolvingSymlinksInPath().deletingLastPathComponent().appendingPathComponent("Kernels.metal").path)
guard let ksrc = try? String(contentsOfFile: kpath, encoding: .utf8) else { die("cannot read \(kpath)") }
let tStart = Date()
let lib: MTLLibrary
do { lib = try dev.makeLibrary(source: ((cfg["kdefines"] as? String) ?? "") + ksrc, options: nil) }   // kdefines: research variants catch { die("metal compile: \(error)") }
func pso(_ n: String) -> MTLComputePipelineState { try! dev.makeComputePipelineState(function: lib.makeFunction(name: n)!) }
let pResizeH = pso("k_resizeH"), pResizeV = pso("k_resizeV")
let pWarp = pso("k_warp")
let pMain = pso("k_main"), pBH = pso("k_blurH"), pBV = pso("k_blurV"), pBTG = pso("k_gblurTG"), pBTG2 = pso("k_gblurTG2"), pGrain = pso("k_grain"), pFinal = pso("k_final"), pChroma = pso("k_chroma"), pDown = pso("k_down"), pKlum = pso("k_klum"), pKbH = pso("k_boxH"), pKbV = pso("k_boxV")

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
// [perf] read_lead: how far before the piece the reader starts (default 0.5 s); a still asks for 2 frames, so the decoder
// does not begin a GOP earlier than it must
let readLead = (cfg["read_lead"] as? Double) ?? 0.5
reader.timeRange = CMTimeRange(start: CMTime(seconds: max(rd0 - readLead, 0), preferredTimescale: ts),
                               duration: rd1 > 0 ? CMTime(seconds: rd1 - max(rd0 - readLead, 0) + 0.5, preferredTimescale: ts) : .positiveInfinity)
// [cutexport] "decode": "convert" takes a source that is not 10-bit 4:2:2 full range (an 8-bit 4:2:0 phone or camera
// file, video range): VideoToolbox converts it on decode to 10-bit 4:2:2 WITHOUT changing its code values' range (the
// video-range buffer keeps the codes as stored), which is what the ffmpeg chain does (scale in_range=pc: the stored codes
// are read as they are); 8-bit codes become 10-bit codes x 4, the chroma is upsampled by VideoToolbox.
let convertRange = (cfg["decode"] as? String) == "convert" && (cfg["range"] as? String) == "video"
let rout = AVAssetReaderTrackOutput(track: vtrack, outputSettings: [
    kCVPixelBufferPixelFormatTypeKey as String: convertRange ? kCVPixelFormatType_422YpCbCr10BiPlanarVideoRange : kCVPixelFormatType_422YpCbCr10BiPlanarFullRange,
    kCVPixelBufferMetalCompatibilityKey as String: true,
    kCVPixelBufferIOSurfacePropertiesKey as String: [:]])
rout.alwaysCopiesSampleData = false
reader.add(rout)
let sz = vtrack.naturalSize
let W = Int(sz.width), H = Int(sz.height)
// frame rate: from the config (fastexport.py passes the stream's exact rate), else the track's nominal rate. Frame
// numbers (grain seed, white-balance weights) are counted at this rate from ss.
let fps: Double = (cfg["fps"] as? Double) ?? Double(vtrack.nominalFrameRate > 0 ? vtrack.nominalFrameRate : 24000.0 / 1001.0)
// [slowmo] "out_fps": [num, den] plays the frames at another rate (slow motion: every source frame kept, none blended or
// dropped; frame n of the output is shown at n x den / num s). The encoder is told the rate it really plays at (its
// rate control and expected frame rate), the files get that timescale. Without it the output keeps the source's times.
let outRate: [Int]? = (cfg["out_fps"] as? [Int]).flatMap { $0.count == 2 && $0[0] > 0 && $0[1] > 0 ? $0 : nil }
let retime = outRate != nil
let outFps: Double = retime ? Double(outRate![0]) / Double(outRate![1]) : fps
let tsOut: CMTimeScale = retime ? CMTimeScale(outRate![0]) : ts
var nRetimed: Int64 = 0
func outPts(_ srcPts: CMTime) -> CMTime {
    if !retime { return srcPts }
    defer { nRetimed += 1 }
    return CMTime(value: CMTimeValue(nRetimed) * CMTimeValue(outRate![1]), timescale: tsOut)
}
func progress(_ n: Int) { FileHandle.standardOutput.write("{\"progress\": \(n)}\n".data(using: .utf8)!) }

// ---------------------------------------------------------------- writer(s)
// The picture can be cut into consecutive parts, each its own file starting with a keyframe at time 0 ("parts":
// [{"frames": n, "out": path, "out2": path2}, ...]; the last part takes the rest): one decode / Metal / encoder
// pipeline, the files are switched between frames (the previous file finishes in the background). Used by the
// pre-render cache (fastexport.py): a cut is exact on any frame, whatever keyframes the encoder chose itself.
let colour709: [String: Any] = [AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2,
                                AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_709_2, AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2]
var compProps: [String: Any] = [AVVideoQualityKey: quality,
    AVVideoProfileLevelKey: kVTProfileLevel_HEVC_Main10_AutoLevel as String,
    AVVideoAllowFrameReorderingKey: false,
    AVVideoMaxKeyFrameIntervalKey: (cfg["gop"] as? Int) ?? 12,   // ffmpeg's default gop_size
    AVVideoExpectedSourceFrameRateKey: Int(outFps.rounded())]
for (k, v) in (cfg["vt_props"] as? [String: Any]) ?? [:] { compProps[k] = v }   // experiments
var W2 = 0, H2 = 0
var comp2: [String: Any] = [:]
if let o = out2C {
    W2 = o["width"] as! Int; H2 = o["height"] as! Int
    if W2 % 2 != 0 || H2 % 2 != 0 { die("out2 size must be even") }
    comp2 = [AVVideoProfileLevelKey: kVTProfileLevel_HEVC_Main10_AutoLevel as String,
        AVVideoAllowFrameReorderingKey: false, AVVideoMaxKeyFrameIntervalKey: (cfg["gop"] as? Int) ?? 12,
        AVVideoExpectedSourceFrameRateKey: Int(outFps.rounded())]
    if let br = o["bitrate"] as? Int { comp2[AVVideoAverageBitRateKey] = br } else { comp2[AVVideoQualityKey] = (o["quality"] as? Double) ?? quality }
    for (k, v) in (o["vt_props"] as? [String: Any]) ?? ((cfg["vt_props"] as? [String: Any]) ?? [:]) { comp2[k] = v }
} else if !primary && (cfg["ladder"] as? [[String: Any]]) == nil { die("primary false needs out2 or a ladder") }
// [sizecard] the size ladder in one pass: "ladder": [{"path", "width", "height", "quality"}, ...] - the same decoded and
// graded frames, scaled once per distinct size (as out2 is), each handed to its own encoder at its own quality. The
// size card measures every picture step of every frame size from one decode and one grade of each piece.
struct LOut { let path: String; let w: Int; let h: Int; let q: Double; let size: Int }
var ladder: [LOut] = []
var lsizes: [(w: Int, h: Int)] = []
for o in (cfg["ladder"] as? [[String: Any]]) ?? [] {
    let w = o["width"] as! Int, h = o["height"] as! Int
    if w % 2 != 0 || h % 2 != 0 { die("ladder size must be even") }
    var k = lsizes.firstIndex(where: { $0.w == w && $0.h == h })
    if k == nil { lsizes.append((w, h)); k = lsizes.count - 1 }
    ladder.append(LOut(path: o["path"] as! String, w: w, h: h, q: (o["quality"] as? Double) ?? quality, size: k!))
}
final class Sink {
    let w: AVAssetWriter, i: AVAssetWriterInput, a: AVAssetWriterInputPixelBufferAdaptor
    init(_ path: String, _ ww: Int, _ hh: Int, _ props: [String: Any], hardware: Bool = false) {
        let u = URL(fileURLWithPath: path); try? FileManager.default.removeItem(at: u)
        w = try! AVAssetWriter(outputURL: u, fileType: .mov)
        w.movieTimeScale = tsOut
        var os: [String: Any] = [AVVideoCodecKey: AVVideoCodecType.hevc, AVVideoWidthKey: ww,
            AVVideoHeightKey: hh, AVVideoColorPropertiesKey: colour709, AVVideoCompressionPropertiesKey: props]
        // [sizecard] a ladder's encoders must be the hardware one: a software fallback measures another encoder (and is
        // many times slower); when the hardware has no session left the writer fails and the caller measures fewer at once
        if hardware { os[AVVideoEncoderSpecificationKey] = [kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder as String: true] }
        i = AVAssetWriterInput(mediaType: .video, outputSettings: os)
        i.expectsMediaDataInRealTime = false; i.mediaTimeScale = tsOut
        a = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: i, sourcePixelBufferAttributes: nil)
        w.add(i)
        if !w.startWriting() { die("writer: \(String(describing: w.error))") }
        w.startSession(atSourceTime: .zero)
    }
}
struct Part { let frames: Int; let out: String?; let out2: String? }
var parts: [Part] = []
if let ps = cfg["parts"] as? [[String: Any]] {
    for q in ps { parts.append(Part(frames: (q["frames"] as? Int) ?? Int.max, out: q["out"] as? String, out2: (q["out2"] as? String))) }
} else {
    parts = [Part(frames: Int.max, out: outPath, out2: out2C?["path"] as? String)]
}
var partIdx = 0, partLeft = parts[0].frames, partStart: CMTime? = nil
var sink1: Sink? = nil, sink2: Sink? = nil
var lsinks: [Sink] = []
let finishing = DispatchGroup()
var finishErrors: [String] = []
let finishLock = NSLock()
func openPart(_ k: Int) {
    let q = parts[k]
    sink1 = (primary && !nullEncode) ? Sink(q.out ?? outPath, W, H, compProps) : nil
    sink2 = (out2C != nil && !nullEncode) ? Sink(q.out2 ?? (out2C!["path"] as! String), W2, H2, comp2) : nil
}
func closePart() {
    for s in [sink1, sink2].compactMap({ $0 }) + lsinks {
        finishing.enter()
        s.i.markAsFinished()
        s.w.finishWriting {
            if s.w.status != .completed { finishLock.lock(); finishErrors.append("finish: \(String(describing: s.w.error))"); finishLock.unlock() }
            finishing.leave()
        }
    }
    sink1 = nil; sink2 = nil; lsinks = []
}
// Several parts: our own VideoToolbox session (one for the whole run, never restarted: a new AVAssetWriter per file
// restarted the encoder and cost ~1 s per file, notebook X5) with a forced keyframe at the first frame of each part;
// its compressed frames are passed through (no re-encode) to one AVAssetWriter per part. The session gets exactly the
// compression properties the AVAssetWriter path gives VideoToolbox (the AV keys are VT property names).
let frameDur = retime ? CMTime(value: CMTimeValue(outRate![1]), timescale: tsOut) : CMTime(value: CMTimeValue((Double(ts) / fps).rounded()), timescale: ts)
final class PartEncoder {
    var session: VTCompressionSession!
    let paths: [String]
    var writer: AVAssetWriter? = nil, input: AVAssetWriterInput? = nil
    var cur = -1, start = CMTime.zero
    let sem = DispatchSemaphore(value: 16)         // frames inside the encoder at once
    let group = DispatchGroup()
    var errors: [String] = []
    let lock = NSLock()
    init(_ w: Int, _ h: Int, _ props: [String: Any], _ paths: [String]) {
        self.paths = paths
        var s: VTCompressionSession?
        let spec = [kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder as String: true] as CFDictionary
        let st = VTCompressionSessionCreate(allocator: nil, width: Int32(w), height: Int32(h), codecType: kCMVideoCodecType_HEVC,
            encoderSpecification: spec, imageBufferAttributes: nil, compressedDataAllocator: nil, outputCallback: nil, refcon: nil,
            compressionSessionOut: &s)
        if st != noErr || s == nil { die("VTCompressionSessionCreate \(st)") }
        session = s!
        var p = props
        p[kVTCompressionPropertyKey_ColorPrimaries as String] = kCVImageBufferColorPrimaries_ITU_R_709_2
        p[kVTCompressionPropertyKey_TransferFunction as String] = kCVImageBufferTransferFunction_ITU_R_709_2
        p[kVTCompressionPropertyKey_YCbCrMatrix as String] = kCVImageBufferYCbCrMatrix_ITU_R_709_2
        for (k, v) in p {
            let r = VTSessionSetProperty(session, key: k as CFString, value: v as CFTypeRef)
            if r != noErr { die("VT property \(k): \(r)") }
        }
        VTCompressionSessionPrepareToEncodeFrames(session)
    }
    func fail(_ m: String) { lock.lock(); errors.append(m); lock.unlock() }
    func encode(_ pb: CVPixelBuffer, _ pts: CMTime, _ part: Int, _ first: Bool) {
        sem.wait()
        let fp: CFDictionary? = first ? [kVTEncodeFrameOptionKey_ForceKeyFrame as String: true] as CFDictionary : nil
        let st = VTCompressionSessionEncodeFrame(session, imageBuffer: pb, presentationTimeStamp: pts, duration: frameDur,
                                                 frameProperties: fp, infoFlagsOut: nil) { status, _, sb in
            defer { self.sem.signal() }
            guard status == noErr, let sb = sb else { self.fail("encode \(status)"); return }
            self.write(sb, part)
        }
        if st != noErr { die("encode frame \(st)") }
    }
    func write(_ sb: CMSampleBuffer, _ part: Int) {           // VideoToolbox's output thread, in frame order
        if part != cur {
            close()
            let u = URL(fileURLWithPath: paths[part]); try? FileManager.default.removeItem(at: u)
            let w = try! AVAssetWriter(outputURL: u, fileType: .mov)
            w.movieTimeScale = tsOut   // exact file durations: the concat demuxer offsets each file by its duration
            let i = AVAssetWriterInput(mediaType: .video, outputSettings: nil, sourceFormatHint: CMSampleBufferGetFormatDescription(sb))
            i.expectsMediaDataInRealTime = false; i.mediaTimeScale = tsOut
            w.add(i)
            if !w.startWriting() { fail("writer: \(String(describing: w.error))"); return }
            w.startSession(atSourceTime: .zero)
            writer = w; input = i; cur = part; start = CMSampleBufferGetPresentationTimeStamp(sb)
        }
        var timing = CMSampleTimingInfo(duration: CMSampleBufferGetDuration(sb),
                                        presentationTimeStamp: CMTimeSubtract(CMSampleBufferGetPresentationTimeStamp(sb), start), decodeTimeStamp: .invalid)
        var out: CMSampleBuffer?
        CMSampleBufferCreateCopyWithNewTiming(allocator: nil, sampleBuffer: sb, sampleTimingEntryCount: 1, sampleTimingArray: &timing, sampleBufferOut: &out)
        guard let o = out, let i = input else { fail("retime"); return }
        while !i.isReadyForMoreMediaData { usleep(200) }
        if !i.append(o) { fail("append: \(String(describing: writer?.error))") }
    }
    func close() {
        guard let w = writer, let i = input else { return }
        i.markAsFinished()
        group.enter()
        w.finishWriting { if w.status != .completed { self.fail("finish: \(String(describing: w.error))") }; self.group.leave() }
        writer = nil; input = nil
    }
    func finish() {
        VTCompressionSessionCompleteFrames(session, untilPresentationTimeStamp: .invalid)
        close()
        group.wait()
        VTCompressionSessionInvalidate(session)
    }
}
let useParts = parts.count > 1
if !ladder.isEmpty && (useParts || nullEncode) { die("a ladder is made in one part") }
var enc1: PartEncoder? = nil, enc2: PartEncoder? = nil
if useParts && !nullEncode {
    if primary { enc1 = PartEncoder(W, H, compProps, parts.map { $0.out ?? outPath }) }
    if out2C != nil { enc2 = PartEncoder(W2, H2, comp2, parts.map { $0.out2 ?? "" }) }
} else {
    openPart(0)
    for o in ladder {
        var props = compProps
        props[AVVideoQualityKey] = o.q
        lsinks.append(Sink(o.path, o.w, o.h, props, hardware: true))
    }
}
func makePool(_ ww: Int, _ hh: Int) -> CVPixelBufferPool {
    var pool: CVPixelBufferPool? = nil
    CVPixelBufferPoolCreate(nil, [kCVPixelBufferPoolMinimumBufferCountKey as String: 8] as CFDictionary,
        [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange,
        kCVPixelBufferWidthKey as String: ww, kCVPixelBufferHeightKey as String: hh, kCVPixelBufferMetalCompatibilityKey as String: true,
        kCVPixelBufferIOSurfacePropertiesKey as String: [:]] as CFDictionary, &pool)
    return pool!
}
// our own IOSurface pools (zero copy into the encoder; independent of which file is being written)
let pool1 = makePool(W, H)
let pool2: CVPixelBufferPool? = out2C != nil ? makePool(W2, H2) : nil
let lpools: [CVPixelBufferPool?] = lsizes.map { ($0.w == W && $0.h == H) ? nil : makePool($0.w, $0.h) }
if inputRaw == nil, !reader.startReading() { die("reader: \(String(describing: reader.error))") }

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
if gains != nil {
    // [exactgain] luts[0] / luts[1]: tables over the shaper u (clip desaturation 0 / full), mixed per pixel
    guard let sh = cfg["gain_shaper"] as? [String: Any], lutPaths.count == 2 else { die("gains need gain_shaper and two tables") }
    P.gainOn = 1
    if let gp = gainPin, gp.count == 2 { P.gpin0 = Float(gp[0]); P.gpin1 = Float(gp[1]) }
    if let gb = sh["black"] as? [Double], gb.count == 3 { P.gblack = (Float(gb[0]), Float(gb[1]), Float(gb[2])) }
    P.gu0 = Float(sh["u0"] as! Double); P.gu1 = Float(sh["u1"] as! Double); P.geps = Float(sh["eps"] as! Double)
    P.gcc = Float(sh["clip_code"] as! Double); P.gsoft = Float(sh["clip_soft"] as! Double); P.gdesat = Float(sh["clip_desat"] as! Double)
}
do {   // chroma taps
    let de: [Double] = [2.75, 1.75, 0.75, 0.25, 1.25, 2.25].map { lanczos3($0) }; let se = de.reduce(0, +)
    let e = de.map { Float($0 / se) }; P.ec = (e[0], e[1], e[2], e[3], e[4], e[5])
    let dd: [Double] = [3.5, 2.5, 1.5, 0.5, 0.5, 1.5, 2.5, 3.5].map { cubic($0 / 2) }; let sd = dd.reduce(0, +)
    let d = dd.map { Float($0 / sd) }; P.dc = (d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7])
}
var glowBlur: BlurP? = nil, glowBlurV: BlurP? = nil
// [nightpipe] a blur may be anisotropic ("sigmaV", ffmpeg gblur's vertical sigma): a squeezed canvas shown de-squeezed
// gets sigma / squeeze across and sigma down, so a halo is round on the screen. Post-scale = product of both passes'.
if let g = glowC {
    P.thr = Float(g["threshold"] as! Double)
    let t = g["tint"] as! [Double]; P.tint = (Float(t[0]), Float(t[1]), Float(t[2]))
    P.amount = Float(g["amount"] as! Double)
    let f = (cfg["glow_scale"] as? Int) ?? 1
    P.gscale = UInt32(f)
    let st = (g["steps"] as? Int) ?? 3
    let gp = gblurParams((g["sigma"] as! Double) / Double(f), st)
    let gv = gblurParams(((g["sigmaV"] as? Double) ?? (g["sigma"] as! Double)) / Double(f), st)
    P.gpost = Float(gp.post * gv.post)
    glowBlur = BlurP(W: UInt32(W / f), H: UInt32(H / f), steps: UInt32(st), nu: gp.nu, bscale: gp.bscale)
    glowBlurV = BlurP(W: UInt32(W / f), H: UInt32(H / f), steps: UInt32(st), nu: gv.nu, bscale: gv.bscale)
}
var grainBlur: BlurP? = nil, grainBlurV: BlurP? = nil
if let g = grainC {
    P.grainOn = 1; P.grainStrength = Float(g["strength"] as! Double)
    let sg = (g["sigma"] as? Double) ?? 0
    if sg > 0 {
        let gp = gblurParams(sg, 1), gv = gblurParams((g["sigmaV"] as? Double) ?? sg, 1); P.gpostGrain = Float(gp.post * gv.post)
        grainBlur = BlurP(W: UInt32(W), H: UInt32(H), steps: 1, nu: gp.nu, bscale: gp.bscale)
        grainBlurV = BlurP(W: UInt32(W), H: UInt32(H), steps: 1, nu: gv.nu, bscale: gv.bscale)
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
let rsTmp = dev.makeBuffer(length: max(max(W2, lsizes.map { $0.w }.max() ?? 0) * H * 8, 16), options: .storageModePrivate)!
let bufC = dev.makeBuffer(length: N * 8, options: .storageModePrivate)!
func privTex(_ fmt: MTLPixelFormat, _ w: Int, _ h: Int) -> MTLTexture {
    let d = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: fmt, width: w, height: h, mipmapped: false)
    d.usage = [.shaderRead, .shaderWrite]; d.storageMode = .private
    return dev.makeTexture(descriptor: d)!
}
let warpY: MTLTexture? = stabFrames != nil ? privTex(.r16Uint, W, H) : nil
let warpC: MTLTexture? = stabFrames != nil ? privTex(.rg16Uint, W / 2, H) : nil
if let sf = stabFrames, sf.isEmpty || sf.contains(where: { $0.count < 4 }) { die("stab: frames must be [cx, cy, angle, k]") }

func setW(_ p: inout Params, _ ws: [Double]) {
    var a = [Float](repeating: 0, count: 8)
    let s = ws.reduce(0, +)
    for (i, x) in ws.enumerated() where i < 8 { a[i] = Float(s > 0 ? x / s : x) }
    p.w = (a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7])
}
setW(&P, [1] + [Double](repeating: 0, count: max(lutPaths.count - 1, 0)))

struct Flight { let cb: MTLCommandBuffer; let out: CVPixelBuffer; let out2: CVPixelBuffer?; let pts: CMTime; let keep: [Any]; var louts: [CVPixelBuffer] = [] }
var inflight: [Flight] = []
var tClose = 0.0, tOpen = 0.0, nOutAppended = 0
let profOn = ProcessInfo.processInfo.environment["GE_PROF"] != nil
var profT: [String: Double] = [:]
var tGpu = 0.0, tGpuWait = 0.0, tEncWait = 0.0, tRead = 0.0
func appendDone(_ f: Flight) {
    let a0 = Date()
    f.cb.waitUntilCompleted()
    let a1 = Date(); tGpuWait += a1.timeIntervalSince(a0); tGpu += f.cb.gpuEndTime - f.cb.gpuStartTime
    if let e = f.cb.error { die("gpu: \(e)") }
    if nullEncode { return }
    let fpts = outPts(f.pts)                                   // [slowmo] the time it is shown at
    if useParts {
        var first = nOutAppended == 0
        if partLeft == 0 && partIdx + 1 < parts.count { partIdx += 1; partLeft = parts[partIdx].frames; first = true }
        enc1?.encode(f.out, fpts, partIdx, first)
        if let o2 = f.out2 { enc2?.encode(o2, fpts, partIdx, first) }
        partLeft -= 1; nOutAppended += 1
        tEncWait += Date().timeIntervalSince(a1)
        return
    }
    if partLeft == 0 && partIdx + 1 < parts.count {               // next file: the finished one completes in the background
        let s0 = Date()
        closePart(); let s1 = Date(); partIdx += 1; partLeft = parts[partIdx].frames; partStart = nil; openPart(partIdx)
        tClose += s1.timeIntervalSince(s0); tOpen += Date().timeIntervalSince(s1)
    }
    if partStart == nil { partStart = fpts }
    let t = CMTimeSubtract(fpts, partStart!)
    if let s1 = sink1 {
        while !s1.i.isReadyForMoreMediaData { usleep(300) }
        if !s1.a.append(f.out, withPresentationTime: t) { die("append: \(String(describing: s1.w.error))") }
    }
    if let o2 = f.out2, let s2 = sink2 {
        while !s2.i.isReadyForMoreMediaData { usleep(300) }
        if !s2.a.append(o2, withPresentationTime: t) { die("append2: \(String(describing: s2.w.error))") }
    }
    for (k, s) in lsinks.enumerated() {
        while !s.i.isReadyForMoreMediaData { usleep(300) }
        if !s.a.append(f.louts[ladder[k].size], withPresentationTime: t) { die("ladder append: \(String(describing: s.w.error))") }
    }
    partLeft -= 1
    tEncWait += Date().timeIntervalSince(a1)
}
// [perf] the pre-YUV picture (debug buffer X) area-averaged to w x h, RGB 16-bit packed, rounded: a sheet cell without
// writing the 66 MB full-size buffer (integer block factors W / w, H / h; the remainder rows / columns are left out, as
// gradepreview.area does)
func dumpSmallX(_ w: Int, _ h: Int, _ name: String) {
    let fx = max(1, W / w), fy = max(1, H / h)
    let src = bufX.contents().bindMemory(to: UInt16.self, capacity: N * 4)
    let out = UnsafeMutablePointer<UInt16>.allocate(capacity: w * h * 3)
    defer { out.deallocate() }
    DispatchQueue.concurrentPerform(iterations: h) { y in
        var acc = [Double](repeating: 0, count: w * 3)
        for j in 0..<fy {
            let row = (y * fy + j) * W
            for x in 0..<w {
                var r = 0.0, g = 0.0, b = 0.0
                for i in 0..<fx { let o = (row + x * fx + i) * 4; r += Double(src[o]); g += Double(src[o + 1]); b += Double(src[o + 2]) }
                acc[3 * x] += r; acc[3 * x + 1] += g; acc[3 * x + 2] += b
            }
        }
        let k = 1.0 / Double(fx * fy)
        for i in 0..<(w * 3) { out[y * w * 3 + i] = UInt16((acc[i] * k).rounded(.toNearestOrEven)) }
    }
    try! Data(bytes: out, count: w * h * 6).write(to: URL(fileURLWithPath: dumpDir! + "/" + name))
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
// ---------------------------------------------------------------- [denoise] (Kernels.metal k_dn_*)
// "denoise": {"sigma": [16 luma noise sigmas, 10-bit codes, at levels 32 + 64 i], "csigma": [16 chroma], "temporal": ts,
// "spatial": ss, "chroma": cs, "radius": 2 (0: spatial only, 1: 3 frames), optional "hcorr", "lambda", "wk"; research:
// "skip": [stage names] and the config key "kdefines" (lines prepended to Kernels.metal)}. Absent: untouched.
// The output of frame n depends only on the decoded frames n-2..n+2 (no recursion): segment borders change nothing
// (the reader already starts 0.5 s early; two frames past the end are read when the file has them).
let dnC = cfg["denoise"] as? [String: Any]
struct DnP {
    var W: UInt32 = 0, H: UInt32 = 0, hW: UInt32 = 0, hH: UInt32 = 0, qW: UInt32 = 0, qH: UInt32 = 0
    var bqW: UInt32 = 0, bqH: UInt32 = 0, bhW: UInt32 = 0, bhH: UInt32 = 0
    var nmask: UInt32 = 0
    var sig: (Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float) = (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    var csig: (Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float) = (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    var ts: Float = 1, ss: Float = 1, cs: Float = 1
    var hcorr: Float = 0.8, lambda: Float = 0.02, wk: Float = 3
    var spatial: UInt32 = 1
}
func tup16(_ a: [Double]) -> (Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float, Float) {
    var f: [Float] = a.map { Float($0) }
    while f.count < 16 { f.append(f.last ?? 0) }
    return (f[0], f[1], f[2], f[3], f[4], f[5], f[6], f[7], f[8], f[9], f[10], f[11], f[12], f[13], f[14], f[15])
}
let dnSkip = Set((dnC?["skip"] as? [String]) ?? [])     // research: leave stages out (profiling)
let dnR: Int = dnC != nil ? ((dnC!["radius"] as? Int) ?? 2) : 0
var DP = DnP()
var dnRingY: [MTLTexture] = [], dnRingC: [MTLTexture] = [], dnRingH: [MTLTexture] = [], dnRingQ: [MTLTexture] = []
var dnYd: MTLTexture? = nil, dnCd: MTLTexture? = nil
var dnMvq: [MTLBuffer] = []
var dnMvf: MTLBuffer? = nil, dnT: MTLBuffer? = nil, dnTc: MTLBuffer? = nil, dnRb: MTLBuffer? = nil
var pDnPyr: MTLComputePipelineState? = nil, pDnMeq: MTLComputePipelineState? = nil, pDnMeh: MTLComputePipelineState? = nil
var pDnFuse: MTLComputePipelineState? = nil, pDnSpl: MTLComputePipelineState? = nil, pDnSpc: MTLComputePipelineState? = nil
if let d = dnC {
    DP.W = UInt32(W); DP.H = UInt32(H); DP.hW = UInt32(W / 2); DP.hH = UInt32(H / 2); DP.qW = UInt32(W / 4); DP.qH = UInt32(H / 4)
    DP.bqW = (DP.qW + 7) / 8; DP.bqH = (DP.qH + 7) / 8; DP.bhW = (DP.hW + 7) / 8; DP.bhH = (DP.hH + 7) / 8
    let sg: [Double] = d["sigma"] as! [Double]
    DP.sig = tup16(sg)
    let csg: [Double] = (d["csigma"] as? [Double]) ?? sg.map { $0 * 0.25 }
    DP.csig = tup16(csg)
    DP.ts = Float((d["temporal"] as? Double) ?? 1); DP.ss = Float((d["spatial"] as? Double) ?? 1); DP.cs = Float((d["chroma"] as? Double) ?? 1)
    DP.hcorr = Float((d["hcorr"] as? Double) ?? 0.8); DP.lambda = Float((d["lambda"] as? Double) ?? 0.02); DP.wk = Float((d["wk"] as? Double) ?? 3)
    DP.spatial = DP.ss > 0 ? 1 : 0
    if W % 32 != 0 || H % 8 != 0 { die("denoise: the picture size must be a multiple of 32 x 8") }
    pDnPyr = pso("k_dn_pyr"); pDnMeq = pso("k_dn_meq"); pDnMeh = pso("k_dn_meh2"); pDnFuse = pso("k_dn_fuse"); pDnSpl = pso("k_dn_spl"); pDnSpc = pso("k_dn_spc")
    let nr = 2 * dnR + 1
    for _ in 0..<nr {
        dnRingY.append(privTex(.r16Uint, W, H)); dnRingC.append(privTex(.rg16Uint, W / 2, H))
        dnRingH.append(privTex(.r16Float, W / 2, H / 2)); dnRingQ.append(privTex(.r16Float, W / 4, H / 4))
    }
    dnYd = privTex(.r16Uint, W, H); dnCd = privTex(.rg16Uint, W / 2, H)
    for _ in 0..<4 { dnMvq.append(dev.makeBuffer(length: Int(DP.bqW * DP.bqH) * 4, options: .storageModePrivate)!) }
    dnMvf = dev.makeBuffer(length: 4 * Int(DP.bhW * DP.bhH) * 4, options: .storageModePrivate)!
    dnT = dev.makeBuffer(length: N * 4, options: .storageModePrivate)!
    dnTc = dev.makeBuffer(length: N * 4, options: .storageModePrivate)!
    dnRb = dev.makeBuffer(length: N, options: .storageModePrivate)!
}
// dump the picture that enters the grade (denoised or not) for chosen output frames: "dump_in": {"dir", "frames": [n]}
let dumpInC = cfg["dump_in"] as? [String: Any]
let dumpInFrames = Set((dumpInC?["frames"] as? [Int]) ?? [])
let dumpBuf: MTLBuffer? = dumpInC != nil ? dev.makeBuffer(length: N * 4, options: .storageModeShared) : nil

// a decoded frame into the ring: copy (the decoder's buffer goes back at once) + its half / quarter luma
func dnPush(_ ib: CVPixelBuffer, _ sb: CMSampleBuffer, _ slot: Int) {
    let (yT, y1) = tex(ib, 0, .r16Uint)
    let (cT, c1) = tex(ib, 1, .rg16Uint)
    let cb = queue.makeCommandBuffer()!
    let bl = cb.makeBlitCommandEncoder()!
    bl.copy(from: yT, to: dnRingY[slot]); bl.copy(from: cT, to: dnRingC[slot])
    bl.endEncoding()
    let enc = cb.makeComputeCommandEncoder()!
    enc.setComputePipelineState(pDnPyr!); enc.setTexture(dnRingY[slot], index: 0); enc.setTexture(dnRingH[slot], index: 1); enc.setTexture(dnRingQ[slot], index: 2)
    enc.setBytes(&DP, length: MemoryLayout<DnP>.stride, index: 0)
    enc.dispatchThreads(MTLSize(width: W / 4, height: H / 4, depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
    enc.endEncoding()
    let keep: [Any] = [sb, y1, c1]
    cb.addCompletedHandler { _ in _ = keep }
    cb.commit()
}
// the centre frame's denoise, encoded into the frame's own command buffer; nb[k]: ring slot of neighbour -2, -1, +1, +2 (nil: none)
func dnEncode(_ enc: MTLComputeCommandEncoder, _ centre: Int, _ nb: [Int?]) {
    var dp = DP
    dp.nmask = 0
    for k in 0..<4 where nb[k] != nil { dp.nmask |= UInt32(1) << UInt32(k) }
    let tg = MTLSize(width: 16, height: 16, depth: 1)
    // motion: near neighbours first (searched around 0), far ones around twice the near one's vector
    for k in [1, 2, 0, 3] where !dnSkip.contains("meq") {
        guard let s = nb[k] else { continue }
        let near: Int = k == 0 ? 1 : (k == 3 ? 2 : -1)
        var use: UInt32 = (near >= 0 && nb[near] != nil) ? 1 : 0
        enc.setComputePipelineState(pDnMeq!)
        enc.setTexture(dnRingQ[centre], index: 0); enc.setTexture(dnRingQ[s], index: 1)
        enc.setBytes(&dp, length: MemoryLayout<DnP>.stride, index: 0); enc.setBuffer(dnMvq[k], offset: 0, index: 1)
        enc.setBuffer(dnMvq[near >= 0 ? near : k], offset: 0, index: 2); enc.setBytes(&use, length: 4, index: 3)
        enc.dispatchThreadgroups(MTLSize(width: Int(dp.bqW), height: Int(dp.bqH), depth: 1), threadsPerThreadgroup: MTLSize(width: 17, height: 17, depth: 1))
    }
    for k in 0..<4 where !dnSkip.contains("meh") {
        guard let s = nb[k] else { continue }
        enc.setComputePipelineState(pDnMeh!)
        enc.setTexture(dnRingH[centre], index: 0); enc.setTexture(dnRingH[s], index: 1); enc.setTexture(dnRingY[centre], index: 2); enc.setTexture(dnRingY[s], index: 3)
        enc.setBytes(&dp, length: MemoryLayout<DnP>.stride, index: 0); enc.setBuffer(dnMvq[k], offset: 0, index: 1)
        enc.setBuffer(dnMvf!, offset: k * Int(dp.bhW * dp.bhH) * 4, index: 2)
        enc.dispatchThreadgroups(MTLSize(width: Int(dp.bhW), height: Int(dp.bhH), depth: 1), threadsPerThreadgroup: MTLSize(width: 80, height: 1, depth: 1))
    }
    // fusion: textures in window order -2, -1, 0, +1, +2 (a missing neighbour: the centre, masked off)
    let order: [Int] = [nb[0] ?? centre, nb[1] ?? centre, centre, nb[2] ?? centre, nb[3] ?? centre]
    enc.setComputePipelineState(pDnFuse!)
    for i in 0..<5 {
        let s = order[i]
        enc.setTexture(dnRingY[s], index: i); enc.setTexture(dnRingC[s], index: 5 + i); enc.setTexture(dnRingH[s], index: 10 + i)
    }
    enc.setBytes(&dp, length: MemoryLayout<DnP>.stride, index: 0); enc.setBuffer(dnMvf!, offset: 0, index: 1)
    enc.setBuffer(dnT!, offset: 0, index: 2); enc.setBuffer(dnTc!, offset: 0, index: 3); enc.setBuffer(dnRb!, offset: 0, index: 4)
    if !dnSkip.contains("fuse") { enc.dispatchThreads(MTLSize(width: W / 2, height: H, depth: 1), threadsPerThreadgroup: tg) }
    enc.setComputePipelineState(pDnSpl!)
    enc.setTexture(dnYd!, index: 0)
    if !dnSkip.contains("spl") { enc.dispatchThreads(MTLSize(width: W, height: H, depth: 1), threadsPerThreadgroup: tg) }
    enc.setComputePipelineState(pDnSpc!)
    enc.setTexture(dnCd!, index: 0)
    if !dnSkip.contains("spc") { enc.dispatchThreads(MTLSize(width: W / 2, height: H, depth: 1), threadsPerThreadgroup: tg) }
}

let tSetup = Date().timeIntervalSince(tStart)
var nOut = 0, firstPts: CMTime? = nil
let t0 = Date()
let endT = min(dur > 0 ? ss + dur : Double.infinity, seg?[1] ?? Double.infinity)
let startT = max(ss, seg?[0] ?? ss)
var r0 = Date()

// one output frame: (optional denoise) -> (optional steadying) -> grade -> encoder
func render(_ yIn: MTLTexture, _ cIn: MTLTexture, _ pts: CMTime, _ tsec: Double, _ keepIn: [Any], _ ib: CVPixelBuffer?, _ dn: ((MTLComputeCommandEncoder) -> Void)?) {
    if firstPts == nil { firstPts = pts }
    if let ws = weights {   // sendcmd: the last command whose time (n/FPS - 0.004) is <= the frame's time after -ss
        let rel = tsec - ss
        let n = min(max(Int(floor((rel + 0.004) * fps + 1e-9)), 0), ws.count - 1)
        setW(&P, ws[n])
    }
    if let gs = gains {     // [exactgain] the same frame index as the weights
        let n = min(max(Int(floor((tsec - ss + 0.004) * fps + 1e-9)), 0), gs.count - 1)
        P.gmul = Float(pow(2.0, gs[n]))
    }
    P.frame = UInt32(max(Int((tsec - ss) * fps + 0.5), 0))
    var outPB: CVPixelBuffer?
    CVPixelBufferPoolCreatePixelBuffer(nil, pool1, &outPB)
    guard let opb = outPB else { die("pool") }
    var yT: MTLTexture = yIn, cT: MTLTexture = cIn
    let (yo, y2) = tex(opb, 0, .r16Uint)
    let (co, c2) = tex(opb, 1, .rg16Uint)
    var cb = queue.makeCommandBuffer()!
    var enc = cb.makeComputeCommandEncoder()!
    // [perf] GE_PROF=1: every stage in its own command buffer, waited for, its GPU time summed per stage (slow; measuring only)
    func cut(_ name: String) {
        if !profOn { return }
        enc.endEncoding(); cb.commit(); cb.waitUntilCompleted()
        profT[name, default: 0] += cb.gpuEndTime - cb.gpuStartTime
        cb = queue.makeCommandBuffer()!; enc = cb.makeComputeCommandEncoder()!
    }
    var p = P
    if let d = dn { d(enc); yT = dnYd!; cT = dnCd! }
    cut("denoise")
    let yG: MTLTexture = yT, cG: MTLTexture = cT          // what enters the steadying / grade (dumped on request)
    if let sf = stabFrames, let wy = warpY, let wc = warpC {
        let t = sf[min(max(Int((tsec * fps).rounded()) - stabFirst, 0), sf.count - 1)]
        let planes: [(MTLTexture, MTLTexture, Int)] = [(yT, wy, W), (cT, wc, W / 2)]
        for pl in 0..<2 {
            let (si, di, pw) = planes[pl]
            var q = WarpP(W: UInt32(W), H: UInt32(H), cx: Float(t[0]), cy: Float(t[1]), ca: Float(cos(t[2])), sa: Float(sin(t[2])), k: Float(t[3]),
                          rs: Float(t.count > 4 ? t[4] : 0), plane: UInt32(pl))
            enc.setComputePipelineState(pWarp); enc.setTexture(si, index: 0); enc.setTexture(di, index: 1)
            enc.setBytes(&q, length: MemoryLayout<WarpP>.stride, index: 0)
            enc.dispatchThreads(MTLSize(width: pw, height: H, depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
        }
        yT = wy; cT = wc
    }
    cut("warp")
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
    cut("highlights")
    enc.setComputePipelineState(pMain)
    enc.setTexture(yT, index: 0); enc.setTexture(cT, index: 1)
    enc.setBuffer(kG, offset: 0, index: 4); enc.setBuffer(kTab, offset: 0, index: 5)
    enc.setBuffer(lutBuf, offset: 0, index: 0); enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 1)
    enc.setBuffer(bufA, offset: 0, index: 2); enc.setBuffer(bufGlow, offset: 0, index: 3)
    enc.dispatchThreads(MTLSize(width: W, height: H, depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
    cut("main")
    // [perf] tg: the threadgroup form (k_gblurTG) is used for the glow only: the grain is rounded to 8 bit after its blur,
    // so a last-bit float difference can move a grain value by one 8-bit step = 4 ten-bit codes (journal K1b)
    func blur(_ buf: MTLBuffer, _ bp: BlurP, _ bpv: BlurP?, _ planes: Int, tg: Bool = false) {
        var b = bp
        if tg && blurTG && bp.W <= 8000 && bp.H <= 8000 {     // [perf] one threadgroup per line (k_gblurTG)
            var ax: UInt32 = 0
            enc.setComputePipelineState(blurScan ? pBTG2 : pBTG); enc.setBuffer(buf, offset: 0, index: 0); enc.setBytes(&b, length: MemoryLayout<BlurP>.stride, index: 1)
            enc.setBytes(&ax, length: 4, index: 2); enc.setThreadgroupMemoryLength((Int(bp.W) * 4 + 15) / 16 * 16, index: 0)
            enc.dispatchThreadgroups(MTLSize(width: Int(bp.H) * planes, height: 1, depth: 1), threadsPerThreadgroup: MTLSize(width: blurTN, height: 1, depth: 1))
            cut("glowH")
            enc.setComputePipelineState(blurScan ? pBTG2 : pBTG); enc.setBuffer(buf, offset: 0, index: 0)
            var bv = bpv ?? bp; ax = 1
            enc.setBytes(&bv, length: MemoryLayout<BlurP>.stride, index: 1); enc.setBytes(&ax, length: 4, index: 2); enc.setThreadgroupMemoryLength((Int(bp.H) * 4 + 15) / 16 * 16, index: 0)
            enc.dispatchThreadgroups(MTLSize(width: Int(bp.W) * planes, height: 1, depth: 1), threadsPerThreadgroup: MTLSize(width: blurTN, height: 1, depth: 1))
            return
        }
        enc.setComputePipelineState(pBH); enc.setBuffer(buf, offset: 0, index: 0); enc.setBytes(&b, length: MemoryLayout<BlurP>.stride, index: 1)
        enc.dispatchThreads(MTLSize(width: Int(bp.H) * planes, height: 1, depth: 1), threadsPerThreadgroup: MTLSize(width: 64, height: 1, depth: 1))
        var bv = bpv ?? bp
        enc.setBytes(&bv, length: MemoryLayout<BlurP>.stride, index: 1)
        enc.setComputePipelineState(pBV)
        enc.dispatchThreads(MTLSize(width: Int(bp.W) * planes, height: 1, depth: 1), threadsPerThreadgroup: MTLSize(width: 64, height: 1, depth: 1))
    }
    if let gb = glowBlur {
        if P.gscale > 1 {
            enc.setComputePipelineState(pDown); enc.setBuffer(bufA, offset: 0, index: 0); enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 1)
            enc.setBuffer(bufGlow, offset: 0, index: 2)
            enc.dispatchThreads(MTLSize(width: Int(gb.W), height: Int(gb.H), depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
        }
        cut("glowdown")
        blur(bufGlow, gb, glowBlurV, 3, tg: true)
    }
    cut("glow")
    if P.grainOn > 0 {
        enc.setComputePipelineState(pGrain); enc.setBuffer(bufGrain, offset: 0, index: 0); enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 1)
        enc.dispatchThreads(MTLSize(width: W, height: H, depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
        if let gb = grainBlur { blur(bufGrain, gb, grainBlurV, 1) }
    }
    enc.setComputePipelineState(pFinal)
    enc.setBuffer(bufA, offset: 0, index: 0); enc.setBuffer(bufGlow, offset: 0, index: 1); enc.setBuffer(bufGrain, offset: 0, index: 2)
    enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 3); enc.setBuffer(bufC, offset: 0, index: 4); enc.setTexture(yo, index: 0); enc.setBuffer(bufX, offset: 0, index: 5)
    enc.dispatchThreads(MTLSize(width: W, height: H, depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
    cut("grain+final")
    enc.setComputePipelineState(pChroma)
    enc.setBuffer(bufC, offset: 0, index: 0); enc.setBytes(&p, length: MemoryLayout<Params>.stride, index: 1); enc.setTexture(co, index: 0)
    enc.dispatchThreads(MTLSize(width: W / 2, height: H / 2, depth: 1), threadsPerThreadgroup: MTLSize(width: 16, height: 16, depth: 1))
    cut("chroma")
    var opb2: CVPixelBuffer? = nil
    var keep: [Any] = keepIn
    keep.append(y2); keep.append(c2)
    if let p2 = pool2 {
        CVPixelBufferPoolCreatePixelBuffer(nil, p2, &opb2)
        guard let o2 = opb2 else { die("pool2") }
        let (y2o, y3) = tex(o2, 0, .r16Uint)
        let (c2o, c3) = tex(o2, 1, .rg16Uint)
        keep.append(y3); keep.append(c3)
        let tg = MTLSize(width: 16, height: 16, depth: 1)
        let planes: [(MTLTexture, MTLTexture, Int, Int, Int, Int)] = [(yo, y2o, W, H, W2, H2), (co, c2o, W / 2, H / 2, W2 / 2, H2 / 2)]
        for pl in 0..<2 {
            let (si, di, sw, sh, dw, dh) = planes[pl]
            var q = DownP(sw: UInt32(sw), sh: UInt32(sh), dw: UInt32(dw), dh: UInt32(dh), planes: UInt32(pl + 1), rx: Float(W) / Float(W2), ry: Float(H) / Float(H2))
            enc.setComputePipelineState(pResizeH); enc.setTexture(si, index: 0); enc.setBuffer(rsTmp, offset: 0, index: 1)
            enc.setBytes(&q, length: MemoryLayout<DownP>.stride, index: 0)
            enc.dispatchThreads(MTLSize(width: dw, height: sh, depth: 1), threadsPerThreadgroup: tg)
            enc.setComputePipelineState(pResizeV); enc.setTexture(di, index: 1)
            enc.dispatchThreads(MTLSize(width: dw, height: dh, depth: 1), threadsPerThreadgroup: tg)
        }
    }
    var louts: [CVPixelBuffer] = []
    for (k, sz) in lsizes.enumerated() {
        guard let lp = lpools[k] else { louts.append(opb); continue }
        var ob: CVPixelBuffer? = nil
        CVPixelBufferPoolCreatePixelBuffer(nil, lp, &ob)
        guard let o3 = ob else { die("ladder pool") }
        let (yl, yl1) = tex(o3, 0, .r16Uint)
        let (cl, cl1) = tex(o3, 1, .rg16Uint)
        keep.append(yl1); keep.append(cl1)
        let tg = MTLSize(width: 16, height: 16, depth: 1)
        let planes: [(MTLTexture, MTLTexture, Int, Int, Int, Int)] = [(yo, yl, W, H, sz.w, sz.h), (co, cl, W / 2, H / 2, sz.w / 2, sz.h / 2)]
        for pl in 0..<2 {
            let (si, di, sw, sh, dw, dh) = planes[pl]
            var q = DownP(sw: UInt32(sw), sh: UInt32(sh), dw: UInt32(dw), dh: UInt32(dh), planes: UInt32(pl + 1), rx: Float(W) / Float(sz.w), ry: Float(H) / Float(sz.h))
            enc.setComputePipelineState(pResizeH); enc.setTexture(si, index: 0); enc.setBuffer(rsTmp, offset: 0, index: 1)
            enc.setBytes(&q, length: MemoryLayout<DownP>.stride, index: 0)
            enc.dispatchThreads(MTLSize(width: dw, height: sh, depth: 1), threadsPerThreadgroup: tg)
            enc.setComputePipelineState(pResizeV); enc.setTexture(di, index: 1)
            enc.dispatchThreads(MTLSize(width: dw, height: dh, depth: 1), threadsPerThreadgroup: tg)
        }
        louts.append(o3)
    }
    cut("resize")
    enc.endEncoding()
    let dumpThis = dumpInFrames.contains(nOut)
    if dumpThis, let db = dumpBuf {
        let bl = cb.makeBlitCommandEncoder()!
        bl.copy(from: yG, sourceSlice: 0, sourceLevel: 0, sourceOrigin: MTLOrigin(x: 0, y: 0, z: 0), sourceSize: MTLSize(width: W, height: H, depth: 1),
                to: db, destinationOffset: 0, destinationBytesPerRow: W * 2, destinationBytesPerImage: W * H * 2)
        bl.copy(from: cG, sourceSlice: 0, sourceLevel: 0, sourceOrigin: MTLOrigin(x: 0, y: 0, z: 0), sourceSize: MTLSize(width: W / 2, height: H, depth: 1),
                to: db, destinationOffset: W * H * 2, destinationBytesPerRow: W * 2, destinationBytesPerImage: W * H * 2)
        bl.endEncoding()
    }
    cb.commit()
    let f = Flight(cb: cb, out: opb, out2: opb2, pts: pts, keep: keep, louts: louts)
    if dumpThis, let db = dumpBuf {
        cb.waitUntilCompleted()
        let dir = dumpInC!["dir"] as! String
        try! Data(bytes: db.contents(), count: N * 4).write(to: URL(fileURLWithPath: dir + "/in_\(nOut).raw"))
    }
    if nOut == dumpFrame, inputRaw != nil, let _ = dumpDir {
        cb.waitUntilCompleted()
        if wantDump("out") { dumpRaw(opb, "out_\(nOut).raw") }
        if wantDump("X") { try! Data(bytes: bufX.contents(), count: N * 8).write(to: URL(fileURLWithPath: dumpDir! + "/X_\(nOut).raw")) }
    }
    if nOut == dumpFrame, let ds = dumpXSize, let _ = dumpDir {
        cb.waitUntilCompleted()
        dumpSmallX(ds[0], ds[1], "Xs_\(nOut).raw")
    }
    if nOut == dumpFrame, let _ = dumpDir, let ibb = ib {
        cb.waitUntilCompleted()
        if wantDump("in") { dumpRaw(ibb, "in_\(nOut).raw") }
        if wantDump("out") { dumpRaw(opb, "out_\(nOut).raw") }
        if wantDump("A") { try! Data(bytes: bufA.contents(), count: N * 8).write(to: URL(fileURLWithPath: dumpDir! + "/A_\(nOut).raw")) }
        if kelC != nil && wantDump("K") { try! Data(bytes: kG.contents(), count: kN * 4).write(to: URL(fileURLWithPath: dumpDir! + "/K_\(nOut).raw")) }
        if glowBlur != nil && wantDump("G") { try! Data(bytes: bufGlow.contents(), count: N * 12).write(to: URL(fileURLWithPath: dumpDir! + "/G_\(nOut).raw")) }
        if wantDump("X") { try! Data(bytes: bufX.contents(), count: N * 8).write(to: URL(fileURLWithPath: dumpDir! + "/X_\(nOut).raw")) }
    }
    inflight.append(f)
    if inflight.count >= inflightMax { appendDone(inflight.removeFirst()) }
    nOut += 1
    if nOut % 12 == 0 { progress(nOut) }
}

if let rawPath = inputRaw {
    guard let d = FileManager.default.contents(atPath: rawPath), d.count == W * H * 4 else { die("input_raw: expected \(W * H * 4) bytes") }
    let yd = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .r16Uint, width: W, height: H, mipmapped: false)
    let cd = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .rg16Uint, width: W / 2, height: H, mipmapped: false)
    yd.usage = [.shaderRead]; cd.usage = [.shaderRead]
    let yT = dev.makeTexture(descriptor: yd)!, cT = dev.makeTexture(descriptor: cd)!
    d.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
        yT.replace(region: MTLRegionMake2D(0, 0, W, H), mipmapLevel: 0, withBytes: raw.baseAddress!, bytesPerRow: W * 2)
        cT.replace(region: MTLRegionMake2D(0, 0, W / 2, H), mipmapLevel: 0, withBytes: raw.baseAddress! + W * H * 2, bytesPerRow: W * 2)
    }
    render(yT, cT, CMTime(seconds: ss, preferredTimescale: ts), ss, [], nil, nil)
} else if dnC == nil {
    while let sb = rout.copyNextSampleBuffer() {
        tRead += Date().timeIntervalSince(r0)
        defer { r0 = Date() }
        guard let ib = CMSampleBufferGetImageBuffer(sb) else { continue }
        let pts = CMSampleBufferGetPresentationTimeStamp(sb)
        let tsec = pts.seconds
        if tsec < startT - 1e-6 { continue }
        if tsec >= endT - 1e-6 { break }
        let (yT, y1) = tex(ib, 0, .r16Uint)
        let (cT, c1) = tex(ib, 1, .rg16Uint)
        render(yT, cT, pts, tsec, [sb, y1, c1], ib, nil)
    }
} else {
    // the window: frames go into the ring as they are decoded; frame c is rendered once c + R is in (or the file ended).
    // Lead-in: the R frames before the piece; lead-out: R frames after it.
    struct DF { let seq: Int; let pts: CMTime; let tsec: Double }
    let NR = 2 * dnR + 1
    var pending: [DF] = []
    var seqN = -1, after = 0
    func emit(_ c: DF) {
        let centre = c.seq % NR
        var nb: [Int?] = [nil, nil, nil, nil]
        let offs = [-2, -1, 1, 2]
        for k in 0..<4 where abs(offs[k]) <= dnR {
            let s = c.seq + offs[k]
            if s >= 0 && s <= seqN { nb[k] = s % NR }
        }
        render(dnRingY[centre], dnRingC[centre], c.pts, c.tsec, [], nil) { enc in dnEncode(enc, centre, nb) }
    }
    while let sb = rout.copyNextSampleBuffer() {
        tRead += Date().timeIntervalSince(r0)
        defer { r0 = Date() }
        guard let ib = CMSampleBufferGetImageBuffer(sb) else { continue }
        let pts = CMSampleBufferGetPresentationTimeStamp(sb)
        let tsec = pts.seconds
        if tsec < startT - (Double(dnR) + 0.5) / fps { continue }
        if tsec >= endT - 1e-6 { if after >= dnR { break }; after += 1 }
        seqN += 1
        dnPush(ib, sb, seqN % NR)
        if tsec >= startT - 1e-6 && tsec < endT - 1e-6 { pending.append(DF(seq: seqN, pts: pts, tsec: tsec)) }
        while let c = pending.first, seqN - c.seq >= dnR { emit(c); pending.removeFirst() }
    }
    for c in pending { emit(c) }
}
for f in inflight { appendDone(f) }
inflight.removeAll()
progress(nOut)
if reader.status == .failed { die("read: \(String(describing: reader.error))") }
if useParts {
    enc1?.finish(); enc2?.finish()
    if let e = (enc1?.errors ?? []).first ?? (enc2?.errors ?? []).first { die(e) }
} else {
    closePart()
    finishing.wait()
    if let e = finishErrors.first { die(e) }
}
let el = Date().timeIntervalSince(t0)
print("{\"frames\": \(nOut), \"seconds\": \(String(format: "%.2f", el)), \"fps\": \(String(format: "%.2f", Double(nOut) / el)), \"read_wait\": \(String(format: "%.2f", tRead)), \"gpu_wait\": \(String(format: "%.2f", tGpuWait)), \"enc_wait\": \(String(format: "%.2f", tEncWait)), \"setup_s\": \(String(format: "%.2f", tSetup)), \"compile_and_lut_s\": \(String(format: "%.2f", tCompiled)), \"switch_close_s\": \(String(format: "%.2f", tClose)), \"switch_open_s\": \(String(format: "%.2f", tOpen)), \"gpu_ms_per_frame\": \(String(format: "%.2f", tGpu * 1000 / Double(max(nOut, 1))))}")
if profOn { FileHandle.standardError.write(("{\"prof_ms_per_frame\": {" + profT.sorted { $0.key < $1.key }.map { "\"\($0.key)\": \(String(format: "%.3f", $0.value * 1000 / Double(max(nOut, 1))))" }.joined(separator: ", ") + "}}\n").data(using: .utf8)!) }
