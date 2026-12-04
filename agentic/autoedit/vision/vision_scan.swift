// SPDX-FileCopyrightText: 2026 huy-ha
// SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
//
// vision_scan.swift - content understanding of sampled video frames with Apple Vision (on-device, no downloads)
//
// This is the Vision helper of the skin-tone instrument (../skin.py), which calls it with
//   --requests face,quality,lmpoints[,personseg]
// and builds its skin masks from the face landmarks. Nothing here identifies anybody: the tool reports where faces are
// and how they are oriented, never who they are, and it never talks to the network.
//
// BUILD (Xcode 26 toolchain / macOS 26 SDK is enough: the newest request revisions are picked at run time from the OS,
//        not from the SDK, so the binary uses the macOS 27 detectors when it runs on macOS 27):
//   swiftc -O -swift-version 5 -target arm64-apple-macos15.0 vision_scan.swift -o build/vision_scan
//   (skin.py does this by itself when the binary is missing or older than this file)
//
// USAGE
//   ./vision_scan --capabilities
//       print which Vision requests / revisions the running macOS offers, then exit
//   ./vision_scan --frames DIR --out raw.jsonl [options]
//       DIR holds one sub-folder per clip with JPEG/PNG frames named NNNNN.jpg; frame N is at t = (N-1)*--dt seconds.
//       One JSON line is written per frame (all boxes are [x, y, w, h], normalised 0..1, origin TOP-LEFT).
//   ./vision_scan --list FILE --out raw.jsonl [options]
//       FILE names one image per line (absolute paths; blank lines and lines starting with # are skipped). "clip" in the
//       output is the name of the folder that holds the image, "file" its file name.
//   options
//     --clips A,B,..        only these sub-folders
//     --requests LIST       comma list; default = core set
//                           core : face,landmarks,quality,human,humanfull,animals,salatt,salobj,classify,aesthetics,horizon,fprint
//                           extra: lmpoints (the face landmark constellation itself, per region: face contour, eyes,
//                                  eyebrows, nose, nose crest, median line, outer / inner lips, pupils; [x, y] normalised to
//                                  the frame, origin top-left; implies landmarks),
//                                  personseg (person segmentation matte of the frame, all people together, written as a
//                                  small 8-bit grey PNG below --mask-dir; 255 = person),
//                                  roiclass (scene classifier restricted to the head-and-shoulders region of every face and
//                                  to every full-body human box: generic adult / baby / child labels, no identification),
//                                  animalpose, smudge (macOS 26+), pose, personmask, fgmask
//     --mask-dir DIR        where personseg writes its mattes: DIR/<clip>/<frame name>.png (required for personseg)
//     --mask-width N        width of the stored matte in pixels (default 240; the height follows the frame's aspect)
//     --seg-quality Q       fast | balanced | accurate (default accurate)
//     --rev new|old         newest (default) or oldest revision of the face / human / animal detectors that this OS supports
//     --jobs N              frames analysed concurrently (default 4)
//     --dt S                seconds between consecutive frames in a clip folder (default 1.0)
//     --stretch-x F         stretch frames horizontally by F before analysis (anamorphic de-squeeze, e.g. 1.33)
//     --max-width N         downscale frames wider than N pixels before analysis
//     --tiles CxR           additionally run face / humanfull / animals on C x R overlapping crops of the frame (small
//                           subjects in wide shots; only useful on frames larger than the detectors' input, e.g. 4K);
//                           the extra boxes are written as tile_faces / tile_humans_full / tile_animals (frame coordinates)
//     --tile-overlap F      overlap between neighbouring tiles as a fraction of the tile (default 0.2)
//     --crop MODE           centerCrop | scaleToFit | scaleToFill : how classify / aesthetics / fprint fit a 16:9 frame into
//                           their square network input (default scaleToFill = whole frame, anisotropic)
//     --min-label C         keep classification labels with confidence >= C (default 0.10)
//     --fprint-out FILE     write feature prints as raw little-endian float32, frames x dim, in output order
//     --device default|cpu|gpu|ane   compute device for the main stage (default: let Vision choose)
//     --bench N             benchmark: run every selected request alone, sequentially, over the first N frames (after a
//                           3-frame warm-up) and print mean / median ms per frame; no --out needed
//
// Requires macOS 15+ (Swift Vision API). Minimum OS per request is printed by --capabilities.

import Foundation
import Vision
import CoreML
import CoreGraphics
import ImageIO
import CoreVideo

// ---------------------------------------------------------------- options
struct Options {
    var framesDir = ""
    var out = ""
    var clips: Set<String>? = nil
    var requests: [String] = ["face", "landmarks", "quality", "human", "humanfull", "animals", "salatt", "salobj",
                              "classify", "aesthetics", "horizon", "fprint"]
    var newRev = true
    var jobs = 4
    var dt = 1.0
    var stretchX = 1.0
    var maxWidth = 0
    var tilesX = 1
    var tilesY = 1
    var tileOverlap = 0.2
    var crop = "scaleToFill"
    var minLabel: Float = 0.10
    var fprintOut = ""
    var device = "default"
    var bench = 0
    var capabilities = false
    var list = ""
    var maskDir = ""
    var maskWidth = 240
    var segQuality = "accurate"
}

func parseArgs() -> Options {
    var o = Options()
    var a = Array(CommandLine.arguments.dropFirst())
    func next(_ flag: String) -> String {
        guard !a.isEmpty else { fputs("missing value for \(flag)\n", stderr); exit(2) }
        return a.removeFirst()
    }
    while !a.isEmpty {
        let f = a.removeFirst()
        switch f {
        case "--frames": o.framesDir = next(f)
        case "--out": o.out = next(f)
        case "--clips": o.clips = Set(next(f).split(separator: ",").map(String.init))
        case "--requests": o.requests = next(f).split(separator: ",").map(String.init)
        case "--rev": o.newRev = next(f) != "old"
        case "--jobs": o.jobs = max(1, Int(next(f)) ?? 4)
        case "--dt": o.dt = Double(next(f)) ?? 1.0
        case "--stretch-x": o.stretchX = Double(next(f)) ?? 1.0
        case "--max-width": o.maxWidth = Int(next(f)) ?? 0
        case "--tiles":
            let p = next(f).lowercased().split(separator: "x").compactMap { Int($0) }
            if p.count == 2 { o.tilesX = max(1, p[0]); o.tilesY = max(1, p[1]) } else { fputs("--tiles wants CxR, e.g. 2x2\n", stderr); exit(2) }
        case "--tile-overlap": o.tileOverlap = min(0.5, max(0, Double(next(f)) ?? 0.2))
        case "--crop": o.crop = next(f)
        case "--min-label": o.minLabel = Float(next(f)) ?? 0.10
        case "--fprint-out": o.fprintOut = next(f)
        case "--device": o.device = next(f)
        case "--bench": o.bench = Int(next(f)) ?? 0
        case "--list": o.list = next(f)
        case "--mask-dir": o.maskDir = next(f)
        case "--mask-width": o.maskWidth = max(16, Int(next(f)) ?? 240)
        case "--seg-quality": o.segQuality = next(f)
        case "--capabilities": o.capabilities = true
        default: fputs("unknown option \(f)\n", stderr); exit(2)
        }
    }
    return o
}

// ---------------------------------------------------------------- helpers
func nowMs() -> Double { Double(DispatchTime.now().uptimeNanoseconds) / 1e6 }
/// 4-decimal number that JSONSerialization prints exactly ("0.6963", not "0.69630000000000003")
func r4(_ v: Double) -> NSNumber { v.isFinite ? NSDecimalNumber(string: String(format: "%.4f", v)) : NSNumber(value: 0) }
func r4(_ v: CGFloat) -> NSNumber { r4(Double(v)) }
func r4(_ v: Float) -> NSNumber { r4(Double(v)) }

/// Vision rect (origin lower-left) -> [x, y, w, h] with origin top-left
func box(_ r: NormalizedRect) -> [NSNumber] {
    let c = r.cgRect
    return [r4(c.minX), r4(1 - c.maxY), r4(c.width), r4(c.height)]
}

func loadImage(_ path: String, stretchX: Double, maxWidth: Int) -> CGImage? {
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else { return nil }
    var w = Double(img.width) * stretchX, h = Double(img.height)
    if maxWidth > 0 && w > Double(maxWidth) { let s = Double(maxWidth) / w; w *= s; h *= s }
    // always redraw into a bitmap: forces the JPEG decode here, so that request timings do not include it
    let cs = CGColorSpace(name: CGColorSpace.sRGB)!
    guard let ctx = CGContext(data: nil, width: Int(w.rounded()), height: Int(h.rounded()), bitsPerComponent: 8, bytesPerRow: 0,
                              space: cs, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
    ctx.interpolationQuality = .high
    ctx.draw(img, in: CGRect(x: 0, y: 0, width: w.rounded(), height: h.rounded()))
    return ctx.makeImage()
}

func polygonArea(_ p: [CGPoint]) -> Double {
    guard p.count >= 3 else { return 0 }
    var s = 0.0
    for i in 0..<p.count { let a = p[i], b = p[(i + 1) % p.count]; s += Double(a.x * b.y - b.x * a.y) }
    return abs(s) / 2
}
func maxSpan(_ p: [CGPoint]) -> Double {
    var m = 0.0
    for i in 0..<p.count { for j in (i + 1)..<max(i + 1, p.count) { m = max(m, Double(hypot(p[i].x - p[j].x, p[i].y - p[j].y))) } }
    return m
}
func centroid(_ p: [CGPoint]) -> CGPoint {
    guard !p.isEmpty else { return .zero }
    var x: CGFloat = 0, y: CGFloat = 0
    for q in p { x += q.x; y += q.y }
    return CGPoint(x: x / CGFloat(p.count), y: y / CGFloat(p.count))
}

/// summary of a saliency heat map: centre of mass, peak, mean, spread (all normalised, origin top-left)
func heatStats(_ obs: PixelBufferObservation) -> [String: Any]? {
    guard let cg = try? obs.cgImage else { return nil }
    let w = cg.width, h = cg.height
    guard w > 0, h > 0 else { return nil }
    var buf = [UInt8](repeating: 0, count: w * h)
    let ok: Bool = buf.withUnsafeMutableBytes { raw in
        guard let ctx = CGContext(data: raw.baseAddress, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w,
                                  space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return false }
        ctx.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))
        return true
    }
    if !ok { return nil }
    var sum = 0.0, sx = 0.0, sy = 0.0, peak = 0.0, px = 0, py = 0
    for y in 0..<h { for x in 0..<w {
        let v = Double(buf[y * w + x]) / 255.0          // CGContext memory: row 0 is the TOP row
        sum += v; sx += v * (Double(x) + 0.5); sy += v * (Double(y) + 0.5)
        if v > peak { peak = v; px = x; py = y }
    } }
    guard sum > 0 else { return ["mean": 0] }
    let cx = sx / sum / Double(w), cy = sy / sum / Double(h)
    var vx = 0.0, vy = 0.0
    for y in 0..<h { for x in 0..<w {
        let v = Double(buf[y * w + x]) / 255.0
        vx += v * pow((Double(x) + 0.5) / Double(w) - cx, 2); vy += v * pow((Double(y) + 0.5) / Double(h) - cy, 2)
    } }
    return ["center": [r4(cx), r4(cy)], "peak": [r4((Double(px) + 0.5) / Double(w)), r4((Double(py) + 0.5) / Double(h))],
            "peak_value": r4(peak), "mean": r4(sum / Double(w * h)), "spread": [r4(sqrt(vx / sum)), r4(sqrt(vy / sum))]]
}

func computeDevice(_ name: String) -> MLComputeDevice? {
    for d in MLComputeDevice.allComputeDevices {
        switch (name, d) {
        case ("cpu", .cpu), ("gpu", .gpu), ("ane", .neuralEngine): return d
        default: continue
        }
    }
    return nil
}

func cropAction(_ s: String) -> ImageCropAndScaleAction {
    switch s { case "centerCrop": return .centerCrop; case "scaleToFit": return .scaleToFit; default: return .scaleToFill }
}

// ---------------------------------------------------------------- per-frame analysis
struct FrameJob { let clip: String; let index: Int; let t: Double; let path: String }
struct FrameResult { var json: [String: Any]; var fprint: Data? }

func analyze(_ job: FrameJob, _ o: Options, only: String? = nil) async -> FrameResult {
    var rec: [String: Any] = ["clip": job.clip, "t": job.t, "file": (job.path as NSString).lastPathComponent]
    var ms: [String: Double] = [:]
    var fp: Data? = nil
    let t0 = nowMs()
    guard let cg = loadImage(job.path, stretchX: o.stretchX, maxWidth: o.maxWidth) else {
        rec["error"] = "cannot load image"; return FrameResult(json: rec, fprint: nil)
    }
    ms["load"] = nowMs() - t0
    rec["w"] = cg.width; rec["h"] = cg.height
    let size = CGSize(width: cg.width, height: cg.height)
    let handler = ImageRequestHandler(cg)
    let dev = o.device == "default" ? nil : computeDevice(o.device)
    func want(_ k: String) -> Bool { only == nil ? o.requests.contains(k) : only == k }
    var errors: [String] = []

    // ---- faces
    var faces: [FaceObservation] = []
    var faceDicts: [[String: Any]] = []
    let needFaces = want("face") || want("landmarks") || want("lmpoints") || want("quality")
    if needFaces {
        let revs = DetectFaceRectanglesRequest.supportedRevisions
        var rq = DetectFaceRectanglesRequest(o.newRev ? revs.max() : revs.min())
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do { faces = try await handler.perform(rq) } catch { errors.append("face: \(error)") }
        ms["face"] = nowMs() - t
        rec["face_rev"] = String(describing: rq.revision)
        for f in faces {
            faceDicts.append(["box": box(f.boundingBox), "conf": r4(f.confidence),
                              "roll": r4(f.roll.converted(to: .degrees).value), "yaw": r4(f.yaw.converted(to: .degrees).value),
                              "pitch": r4(f.pitch.converted(to: .degrees).value)])
        }
    }
    func matchFace(_ b: NormalizedRect) -> Int? {
        var best: Int? = nil, bestD = 1e9
        for (i, f) in faces.enumerated() {
            let d = Double(hypot(f.boundingBox.cgRect.midX - b.cgRect.midX, f.boundingBox.cgRect.midY - b.cgRect.midY))
            if d < bestD { bestD = d; best = i }
        }
        return bestD < 0.05 ? best : nil
    }
    if want("quality") && !faces.isEmpty {
        var rq = DetectFaceCaptureQualityRequest()
        rq.inputFaceObservations = faces
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do {
            let res = try await handler.perform(rq)
            for f in res { if let i = matchFace(f.boundingBox), let q = f.captureQuality { faceDicts[i]["quality"] = r4(q.score) } }
        } catch { errors.append("quality: \(error)") }
        ms["quality"] = nowMs() - t
    }
    if (want("landmarks") || want("lmpoints")) && !faces.isEmpty {
        let revs = DetectFaceLandmarksRequest.supportedRevisions
        var rq = DetectFaceLandmarksRequest(o.newRev ? revs.max() : revs.min())
        rq.inputFaceObservations = faces
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        rec["landmarks_rev"] = String(describing: rq.revision)
        let t = nowMs()
        // The newest landmark revision (revision4 on macOS 27) sometimes returns a collapsed constellation (every point
        // at the same place outside the face) for small or turned faces. Such faces are run again with the previous
        // revision; "lm_rev" in the face record says which revision produced the points.
        func degenerate(_ f: FaceObservation) -> Bool {
            guard let lm = f.landmarks else { return true }
            let p = lm.faceContour.pointsInImageCoordinates(size, origin: .upperLeft)
            guard p.count >= 3 else { return true }
            let r = f.boundingBox.cgRect
            let bx = r.minX * size.width, bw = r.width * size.width
            let by = (1 - r.maxY) * size.height, bh = r.height * size.height
            let inside = p.filter { $0.x >= bx - 0.5 * bw && $0.x <= bx + 1.5 * bw && $0.y >= by - 0.5 * bh && $0.y <= by + 1.5 * bh }
            return Double(inside.count) < 0.9 * Double(p.count) || maxSpan(p) < 0.2 * Double(bw)
        }
        do {
            var res = try await handler.perform(rq).map { ($0, String(describing: rq.revision)) }
            let bad = res.enumerated().filter { degenerate($0.element.0) }.map { $0.offset }
            let older = revs.filter { $0 != rq.revision }.max()
            if !bad.isEmpty, let rev = older {
                var rq2 = DetectFaceLandmarksRequest(rev)
                rq2.inputFaceObservations = bad.map { res[$0].0 }
                if let d = dev { rq2.setComputeDevice(d, for: .main) }
                let res2 = try await handler.perform(rq2)
                for (k, f2) in res2.enumerated() where k < bad.count && !degenerate(f2) { res[bad[k]] = (f2, String(describing: rq2.revision)) }
            }
            for (f, lmRev) in res {
                guard let i = matchFace(f.boundingBox), let lm = f.landmarks else { continue }
                if degenerate(f) { faceDicts[i]["landmarks_degenerate"] = true; continue }
                func pts(_ r: FaceObservation.Landmarks2D.Region) -> [CGPoint] { r.pointsInImageCoordinates(size, origin: .upperLeft) }
                let le = pts(lm.leftEye), re = pts(lm.rightEye), il = pts(lm.innerLips), ol = pts(lm.outerLips)
                let lp = pts(lm.leftPupil), rp = pts(lm.rightPupil)
                var d: [String: Any] = [:]
                let lw = maxSpan(le), rw = maxSpan(re), mw = maxSpan(ol)
                // openness = polygon area / span^2 : ~0.25-0.4 for an open eye, < 0.1 closed
                if lw > 0 && rw > 0 { d["eye_open"] = [r4(polygonArea(le) / (lw * lw)), r4(polygonArea(re) / (rw * rw))] }
                if mw > 0 { d["mouth_open"] = r4(polygonArea(il) / (mw * mw)) }
                let lc = lp.isEmpty ? centroid(le) : lp[0], rc = rp.isEmpty ? centroid(re) : rp[0]
                d["eyes"] = [[r4(lc.x / size.width), r4(lc.y / size.height)], [r4(rc.x / size.width), r4(rc.y / size.height)]]
                d["interocular"] = r4(Double(hypot(lc.x - rc.x, lc.y - rc.y)) / Double(size.height))
                if let pe = lm.allPoints.precisionEstimatesPerPoint, !pe.isEmpty {
                    d["precision"] = r4(pe.reduce(0, +) / Float(pe.count))
                }
                d["n_points"] = lm.allPoints.points.count
                if want("lmpoints") {
                    // the constellation itself, per region, normalised to the frame (origin top-left). "left" and "right"
                    // are Vision's names; skin.py treats the two sides alike.
                    func norm(_ r: FaceObservation.Landmarks2D.Region) -> [[NSNumber]] {
                        pts(r).map { [r4($0.x / size.width), r4($0.y / size.height)] }
                    }
                    var p: [String: Any] = [:]
                    p["contour"] = norm(lm.faceContour)
                    p["left_eye"] = norm(lm.leftEye); p["right_eye"] = norm(lm.rightEye)
                    p["left_eyebrow"] = norm(lm.leftEyebrow); p["right_eyebrow"] = norm(lm.rightEyebrow)
                    p["nose"] = norm(lm.nose); p["nose_crest"] = norm(lm.noseCrest); p["median_line"] = norm(lm.medianLine)
                    p["outer_lips"] = norm(lm.outerLips); p["inner_lips"] = norm(lm.innerLips)
                    p["left_pupil"] = norm(lm.leftPupil); p["right_pupil"] = norm(lm.rightPupil)
                    d["points"] = p
                }
                d["lm_rev"] = lmRev
                faceDicts[i]["landmarks"] = d
            }
        } catch { errors.append("landmarks: \(error)") }
        ms["landmarks"] = nowMs() - t
    }
    if needFaces { rec["faces"] = faceDicts }

    // ---- human rectangles: upper body (default) and full body
    for (key, upper) in [("human", true), ("humanfull", false)] where want(key) {
        let revs = DetectHumanRectanglesRequest.supportedRevisions
        var rq = DetectHumanRectanglesRequest(o.newRev ? revs.max() : revs.min())
        rq.upperBodyOnly = upper
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do {
            let res = try await handler.perform(rq)
            rec[key == "human" ? "humans_upper" : "humans_full"] = res.map { ["box": box($0.boundingBox), "conf": r4($0.confidence)] as [String: Any] }
        } catch { errors.append("\(key): \(error)") }
        ms[key] = nowMs() - t
    }

    // ---- animals (dog / cat; newest revision also returns dog-head / cat-head boxes)
    if want("animals") {
        let revs = RecognizeAnimalsRequest.supportedRevisions
        var rq = RecognizeAnimalsRequest(o.newRev ? revs.max() : revs.min())
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do {
            let res = try await handler.perform(rq)
            rec["animals"] = res.map { ob -> [String: Any] in
                let l = ob.labels.first
                return ["label": l?.identifier.lowercased() ?? "?", "conf": r4(l?.confidence ?? ob.confidence), "box": box(ob.boundingBox)]
            }
        } catch { errors.append("animals: \(error)") }
        ms["animals"] = nowMs() - t
    }

    // ---- optional tile pass: the same detectors on overlapping crops (small subjects in large frames)
    if o.tilesX * o.tilesY > 1 && (want("face") || want("humanfull") || want("animals")) {
        let t = nowMs()
        var tf: [[String: Any]] = [], th: [[String: Any]] = [], ta: [[String: Any]] = []
        let W = Double(cg.width), H = Double(cg.height)
        let tw = W / (Double(o.tilesX) - Double(o.tilesX - 1) * o.tileOverlap)
        let tht = H / (Double(o.tilesY) - Double(o.tilesY - 1) * o.tileOverlap)
        for ty in 0..<o.tilesY { for tx in 0..<o.tilesX {
            let x0 = (Double(tx) * tw * (1 - o.tileOverlap)).rounded(), y0 = (Double(ty) * tht * (1 - o.tileOverlap)).rounded()
            let rect = CGRect(x: x0, y: y0, width: min(tw.rounded(), W - x0), height: min(tht.rounded(), H - y0))   // CGImage: origin top-left
            guard let sub = cg.cropping(to: rect) else { continue }
            let hd = ImageRequestHandler(sub)
            func map(_ r: NormalizedRect) -> [NSNumber] {
                let c = r.cgRect                                   // lower-left origin, relative to the tile
                return [r4((Double(rect.minX) + Double(c.minX) * Double(rect.width)) / W),
                        r4((Double(rect.minY) + (1 - Double(c.maxY)) * Double(rect.height)) / H),
                        r4(Double(c.width) * Double(rect.width) / W), r4(Double(c.height) * Double(rect.height) / H)]
            }
            let tile = [tx, ty]
            if want("face") {
                let revs = DetectFaceRectanglesRequest.supportedRevisions
                var rq = DetectFaceRectanglesRequest(o.newRev ? revs.max() : revs.min())
                if let d = dev { rq.setComputeDevice(d, for: .main) }
                if let fs = try? await hd.perform(rq), !fs.isEmpty {
                    var q: [Float?] = Array(repeating: nil, count: fs.count)
                    if want("quality") {
                        var qr = DetectFaceCaptureQualityRequest()
                        qr.inputFaceObservations = fs
                        if let res = try? await hd.perform(qr) {
                            for f in res {
                                var best = -1, bestD = 1e9
                                for (i, g) in fs.enumerated() {
                                    let d = Double(hypot(g.boundingBox.cgRect.midX - f.boundingBox.cgRect.midX, g.boundingBox.cgRect.midY - f.boundingBox.cgRect.midY))
                                    if d < bestD { bestD = d; best = i }
                                }
                                if best >= 0, bestD < 0.05, let s = f.captureQuality?.score { q[best] = s }
                            }
                        }
                    }
                    for (i, f) in fs.enumerated() {
                        var d: [String: Any] = ["box": map(f.boundingBox), "conf": r4(f.confidence), "tile": tile]
                        if let s = q[i] { d["quality"] = r4(s) }
                        tf.append(d)
                    }
                }
            }
            if want("humanfull") {
                let revs = DetectHumanRectanglesRequest.supportedRevisions
                var rq = DetectHumanRectanglesRequest(o.newRev ? revs.max() : revs.min())
                rq.upperBodyOnly = false
                if let d = dev { rq.setComputeDevice(d, for: .main) }
                if let res = try? await hd.perform(rq) {
                    for h in res { th.append(["box": map(h.boundingBox), "conf": r4(h.confidence), "tile": tile]) }
                }
            }
            if want("animals") {
                let revs = RecognizeAnimalsRequest.supportedRevisions
                var rq = RecognizeAnimalsRequest(o.newRev ? revs.max() : revs.min())
                if let d = dev { rq.setComputeDevice(d, for: .main) }
                if let res = try? await hd.perform(rq) {
                    for ob in res {
                        let l = ob.labels.first
                        ta.append(["label": l?.identifier.lowercased() ?? "?", "conf": r4(l?.confidence ?? ob.confidence), "box": map(ob.boundingBox), "tile": tile])
                    }
                }
            }
        } }
        if want("face") { rec["tile_faces"] = tf }
        if want("humanfull") { rec["tile_humans_full"] = th }
        if want("animals") { rec["tile_animals"] = ta }
        ms["tiles"] = nowMs() - t
    }

    // ---- saliency
    if want("salatt") {
        var rq = GenerateAttentionBasedSaliencyImageRequest()
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do {
            let res = try await handler.perform(rq)
            var d: [String: Any] = ["boxes": res.salientObjects.map { ["box": box($0.boundingBox), "conf": r4($0.confidence)] as [String: Any] }]
            if let hs = heatStats(res.heatMap) { d["heat"] = hs }
            rec["sal_att"] = d
        } catch { errors.append("salatt: \(error)") }
        ms["salatt"] = nowMs() - t
    }
    if want("salobj") {
        var rq = GenerateObjectnessBasedSaliencyImageRequest()
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do {
            let res = try await handler.perform(rq)
            var d: [String: Any] = ["boxes": res.salientObjects.map { ["box": box($0.boundingBox), "conf": r4($0.confidence)] as [String: Any] }]
            if let hs = heatStats(res.heatMap) { d["heat"] = hs }
            rec["sal_obj"] = d
        } catch { errors.append("salobj: \(error)") }
        ms["salobj"] = nowMs() - t
    }

    // ---- scene classification (1303-label taxonomy)
    if want("classify") {
        var rq = ClassifyImageRequest()
        rq.cropAndScaleAction = cropAction(o.crop)
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do {
            let res = try await handler.perform(rq)
            rec["labels"] = res.filter { $0.confidence >= o.minLabel }.sorted { $0.confidence > $1.confidence }
                .map { [$0.identifier, r4($0.confidence)] as [Any] }
        } catch { errors.append("classify: \(error)") }
        ms["classify"] = nowMs() - t
    }

    // ---- aesthetics
    if want("aesthetics") {
        var rq = CalculateImageAestheticsScoresRequest()
        rq.cropAndScaleAction = cropAction(o.crop)
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do {
            let res = try await handler.perform(rq)
            rec["aesthetics"] = r4(res.overallScore); rec["utility"] = res.isUtility
        } catch { errors.append("aesthetics: \(error)") }
        ms["aesthetics"] = nowMs() - t
    }

    // ---- horizon
    if want("horizon") {
        var rq = DetectHorizonRequest()
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do {
            if let res = try await handler.perform(rq) {
                rec["horizon"] = ["deg": r4(res.angle.converted(to: .degrees).value), "conf": r4(res.confidence)]
            } else { rec["horizon"] = NSNull() }
        } catch { errors.append("horizon: \(error)") }
        ms["horizon"] = nowMs() - t
    }

    // ---- image feature print (embedding for similarity / grouping)
    if want("fprint") {
        var rq = GenerateImageFeaturePrintRequest()
        rq.cropAndScaleAction = cropAction(o.crop)
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do {
            let res = try await handler.perform(rq)
            fp = res.data; rec["fprint_dim"] = res.elementCount
        } catch { errors.append("fprint: \(error)") }
        ms["fprint"] = nowMs() - t
    }

    // ---- extras
    if want("smudge") {
        if #available(macOS 26.0, *) {
            var rq = DetectLensSmudgeRequest()
            if let d = dev { rq.setComputeDevice(d, for: .main) }
            let t = nowMs()
            do { let res = try await handler.perform(rq); rec["smudge"] = r4(res.confidence) } catch { errors.append("smudge: \(error)") }
            ms["smudge"] = nowMs() - t
        } else { errors.append("smudge: needs macOS 26") }
    }
    // ---- scene classifier inside a region of interest: generic person-category labels per face / per human box
    if want("roiclass") {
        let t = nowMs()
        let keep: Set<String> = ["adult", "baby", "child", "teen", "people", "crowd"]
        func classify(_ roi: CGRect) async -> [String: Any]? {
            // roi in Vision coordinates (origin lower-left), clipped to the image
            let r = roi.intersection(CGRect(x: 0, y: 0, width: 1, height: 1))
            guard r.width > 0.02, r.height > 0.02 else { return nil }
            var rq = ClassifyImageRequest()
            rq.cropAndScaleAction = .scaleToFill
            rq.regionOfInterest = NormalizedRect(x: r.minX, y: r.minY, width: r.width, height: r.height)
            if let d = dev { rq.setComputeDevice(d, for: .main) }
            guard let res = try? await handler.perform(rq) else { return nil }
            var d: [String: Any] = [:]
            for o in res where keep.contains(o.identifier) && o.confidence >= 0.02 { d[o.identifier] = r4(o.confidence) }
            if let top = res.max(by: { $0.confidence < $1.confidence }) { d["top"] = [top.identifier, r4(top.confidence)] as [Any] }
            d["roi"] = [r4(r.minX), r4(1 - r.maxY), r4(r.width), r4(r.height)]
            return d
        }
        for (i, f) in faces.enumerated() {
            // head and shoulders: 2.4 x the face width, 3 x the face height, shifted down by half a face
            let b = f.boundingBox.cgRect
            let roi = CGRect(x: b.midX - 1.2 * b.width, y: b.midY - 2.0 * b.height, width: 2.4 * b.width, height: 3.0 * b.height)
            if let d = await classify(roi) { faceDicts[i]["cls"] = d }
        }
        if needFaces { rec["faces"] = faceDicts }
        if var hf = rec["humans_full"] as? [[String: Any]] {
            for i in hf.indices {
                guard let bx = hf[i]["box"] as? [NSNumber], let c = hf[i]["conf"] as? NSNumber, c.doubleValue >= 0.2 else { continue }
                let roi = CGRect(x: bx[0].doubleValue, y: 1 - bx[1].doubleValue - bx[3].doubleValue, width: bx[2].doubleValue, height: bx[3].doubleValue)
                if let d = await classify(roi) { hf[i]["cls"] = d }
            }
            rec["humans_full"] = hf
        }
        ms["roiclass"] = nowMs() - t
    }
    if want("animalpose") {
        var rq = DetectAnimalBodyPoseRequest()
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do {
            let res = try await handler.perform(rq)
            rec["animal_poses"] = res.map { ob -> [String: Any] in
                var x0 = 1.0, x1 = 0.0, y0 = 1.0, y1 = 0.0, n = 0
                var names: [String] = []
                for (name, joint) in ob.allJoints() where joint.confidence > 0.3 {
                    let x = Double(joint.location.x), y = 1 - Double(joint.location.y)
                    x0 = min(x0, x); x1 = max(x1, x); y0 = min(y0, y); y1 = max(y1, y); n += 1; names.append(name.rawValue)
                }
                var d: [String: Any] = ["conf": r4(ob.confidence), "joints": n]
                if n > 0 { d["box"] = [r4(x0), r4(y0), r4(x1 - x0), r4(y1 - y0)] }
                d["head_joints"] = names.filter { $0.lowercased().contains("eye") || $0.lowercased().contains("nose") || $0.lowercased().contains("ear") }.count
                return d
            }
        } catch { errors.append("animalpose: \(error)") }
        ms["animalpose"] = nowMs() - t
    }
    if want("pose") {
        var rq = DetectHumanBodyPoseRequest()
        if let d = dev { rq.setComputeDevice(d, for: .main) }
        let t = nowMs()
        do {
            let res = try await handler.perform(rq)
            rec["poses"] = res.map { ob -> [String: Any] in
                var j: [String: Any] = [:]
                for (name, joint) in ob.allJoints() where joint.confidence > 0.1 {
                    j[name.rawValue] = [r4(joint.location.x), r4(1 - joint.location.y), r4(joint.confidence)]
                }
                return ["conf": r4(ob.confidence), "joints": j]
            }
        } catch { errors.append("pose: \(error)") }
        ms["pose"] = nowMs() - t
    }
    // ---- person segmentation matte (all people together), stored small: skin.py looks for exposed skin inside it
    if want("personseg") {
        let t = nowMs()
        if o.maskDir.isEmpty { errors.append("personseg: needs --mask-dir") } else {
            let rq = GeneratePersonSegmentationRequest()      // a class in the Swift API (stateful), unlike the other requests
            switch o.segQuality { case "fast": rq.qualityLevel = .fast; case "balanced": rq.qualityLevel = .balanced; default: rq.qualityLevel = .accurate }
            if let d = dev { rq.setComputeDevice(d, for: .main) }
            do {
                let res = try await handler.perform(rq)
                let mw = min(o.maskWidth, cg.width)
                let mh = max(1, Int((Double(mw) * Double(cg.height) / Double(cg.width)).rounded()))
                if let (buf, area) = greyMatte(res, width: mw, height: mh) {
                    let rel = job.clip + "/" + ((job.path as NSString).lastPathComponent as NSString).deletingPathExtension + ".png"
                    let url = URL(fileURLWithPath: o.maskDir + "/" + rel)
                    try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
                    if writeGreyPNG(buf, width: mw, height: mh, to: url) {
                        rec["person_mask"] = ["file": rel, "w": mw, "h": mh, "area": r4(area)] as [String: Any]
                    } else { errors.append("personseg: cannot write \(url.path)") }
                } else { errors.append("personseg: no matte") }
            } catch { errors.append("personseg: \(error)") }
        }
        ms["personseg"] = nowMs() - t
    }
    for (key, person) in [("personmask", true), ("fgmask", false)] where want(key) {
        let t = nowMs()
        do {
            var ob: InstanceMaskObservation? = nil
            if person {
                var rq = GeneratePersonInstanceMaskRequest(); if let d = dev { rq.setComputeDevice(d, for: .main) }
                ob = try await handler.perform(rq)
            } else {
                var rq = GenerateForegroundInstanceMaskRequest(); if let d = dev { rq.setComputeDevice(d, for: .main) }
                ob = try await handler.perform(rq)
            }
            var inst: [[String: Any]] = []
            if let ob = ob {
                for i in ob.allInstances {
                    let pb = try ob.generateMask(for: IndexSet(integer: i))
                    if let st = maskStats(pb) { inst.append(st) }
                }
            }
            rec[key] = inst
        } catch { errors.append("\(key): \(error)") }
        ms[key] = nowMs() - t
    }

    ms["total"] = nowMs() - t0
    rec["ms"] = ms.mapValues { NSDecimalNumber(string: String(format: "%.2f", $0)) as NSNumber }
    if !errors.isEmpty { rec["errors"] = errors }
    return FrameResult(json: rec, fprint: fp)
}

/// a matte observation resampled to width x height, 8-bit grey, row 0 = top row; also the fraction of the frame above 50 %
func greyMatte(_ obs: PixelBufferObservation, width: Int, height: Int) -> ([UInt8], Double)? {
    guard let cg = try? obs.cgImage, width > 0, height > 0 else { return nil }
    var buf = [UInt8](repeating: 0, count: width * height)
    let ok: Bool = buf.withUnsafeMutableBytes { raw in
        guard let ctx = CGContext(data: raw.baseAddress, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width,
                                  space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return false }
        ctx.interpolationQuality = .high
        ctx.draw(cg, in: CGRect(x: 0, y: 0, width: width, height: height))
        return true
    }
    if !ok { return nil }
    var n = 0
    for v in buf where v > 127 { n += 1 }
    return (buf, Double(n) / Double(width * height))
}

func writeGreyPNG(_ buf: [UInt8], width: Int, height: Int, to url: URL) -> Bool {
    guard let provider = CGDataProvider(data: Data(buf) as CFData),
          let img = CGImage(width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 8, bytesPerRow: width,
                            space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
                            provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent),
          let dst = CGImageDestinationCreateWithURL(url as CFURL, "public.png" as CFString, 1, nil) else { return false }
    CGImageDestinationAddImage(dst, img, nil)
    return CGImageDestinationFinalize(dst)
}

/// area fraction and bounding box of a soft mask (float32 one-component pixel buffer)
func maskStats(_ pb: CVPixelBuffer) -> [String: Any]? {
    CVPixelBufferLockBaseAddress(pb, .readOnly); defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
    let w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb), bpr = CVPixelBufferGetBytesPerRow(pb)
    guard let base = CVPixelBufferGetBaseAddress(pb) else { return nil }
    let fmt = CVPixelBufferGetPixelFormatType(pb)
    var n = 0, x0 = w, x1 = -1, y0 = h, y1 = -1
    for y in 0..<h {
        let row = base + y * bpr
        for x in 0..<w {
            let v: Float
            if fmt == kCVPixelFormatType_OneComponent32Float { v = row.load(fromByteOffset: x * 4, as: Float.self) }
            else if fmt == kCVPixelFormatType_OneComponent8 { v = Float(row.load(fromByteOffset: x, as: UInt8.self)) / 255 }
            else { return ["error": "pixel format \(fmt)"] }
            if v > 0.5 { n += 1; x0 = min(x0, x); x1 = max(x1, x); y0 = min(y0, y); y1 = max(y1, y) }
        }
    }
    guard n > 0 else { return nil }
    return ["area": r4(Double(n) / Double(w * h)),
            "box": [r4(Double(x0) / Double(w)), r4(Double(y0) / Double(h)), r4(Double(x1 - x0 + 1) / Double(w)), r4(Double(y1 - y0 + 1) / Double(h))]]
}

// ---------------------------------------------------------------- capabilities
func printCapabilities() {
    let v = ProcessInfo.processInfo.operatingSystemVersion
    print("running macOS \(v.majorVersion).\(v.minorVersion).\(v.patchVersion)")
    print("request (Swift API, macOS 15+ unless noted) | revisions offered by this OS | first OS with the ObjC VN* request")
    print("DetectFaceRectanglesRequest        \(DetectFaceRectanglesRequest.supportedRevisions) | macOS 10.13 (rev3: 12.0, rev4: 27.0 Swift-only)")
    print("DetectFaceLandmarksRequest         \(DetectFaceLandmarksRequest.supportedRevisions) | macOS 10.13 (rev3: 10.15, rev4: 27.0 Swift-only)")
    print("DetectFaceCaptureQualityRequest    \(DetectFaceCaptureQualityRequest.supportedRevisions) | macOS 10.15 (rev3: 14.0)")
    print("DetectHumanRectanglesRequest       \(DetectHumanRectanglesRequest.supportedRevisions) | macOS 10.15 (rev2 + upperBodyOnly: 12.0, rev3: 27.0 Swift-only)")
    print("RecognizeAnimalsRequest            \(RecognizeAnimalsRequest.supportedRevisions) | macOS 10.15 (rev2: 12.0, rev3 with dog/cat heads: 27.0 Swift-only)")
    print("GenerateAttentionBasedSaliency..   \(GenerateAttentionBasedSaliencyImageRequest.supportedRevisions) | macOS 10.15 (rev2: 14.0)")
    print("GenerateObjectnessBasedSaliency..  \(GenerateObjectnessBasedSaliencyImageRequest.supportedRevisions) | macOS 10.15 (rev2: 14.0)")
    print("ClassifyImageRequest               \(ClassifyImageRequest.supportedRevisions) | macOS 10.15 (rev2: 14.0), labels: \(ClassifyImageRequest().supportedIdentifiers.count)")
    print("CalculateImageAestheticsScores..   \(CalculateImageAestheticsScoresRequest.supportedRevisions) | macOS 15.0")
    print("DetectHorizonRequest               \(DetectHorizonRequest.supportedRevisions) | macOS 10.13")
    print("GenerateImageFeaturePrintRequest   \(GenerateImageFeaturePrintRequest.supportedRevisions) | macOS 10.15 (rev2: 14.0)")
    if #available(macOS 26.0, *) {
        print("DetectLensSmudgeRequest            \(DetectLensSmudgeRequest.supportedRevisions) | macOS 26.0 (Swift-only)")
    } else { print("DetectLensSmudgeRequest            not offered by this OS | macOS 26.0 (Swift-only)") }
    print("DetectAnimalBodyPoseRequest        \(DetectAnimalBodyPoseRequest.supportedRevisions) | macOS 14.0")
    print("DetectHumanBodyPoseRequest         \(DetectHumanBodyPoseRequest.supportedRevisions) | macOS 11.0")
    print("GeneratePersonInstanceMaskRequest  \(GeneratePersonInstanceMaskRequest.supportedRevisions) | macOS 14.0")
    print("GeneratePersonSegmentationRequest  \(GeneratePersonSegmentationRequest.supportedRevisions) | macOS 12.0")
    print("GenerateForegroundInstanceMask..   \(GenerateForegroundInstanceMaskRequest.supportedRevisions) | macOS 14.0")
    print("animals: \(RecognizeAnimalsRequest().supportedAnimals.map { $0.rawValue })")
    print("default cropAndScaleAction: classify=\(ClassifyImageRequest().cropAndScaleAction) aesthetics=\(CalculateImageAestheticsScoresRequest().cropAndScaleAction) fprint=\(GenerateImageFeaturePrintRequest().cropAndScaleAction)")
    print("compute devices: \(MLComputeDevice.allComputeDevices)")
}

// ---------------------------------------------------------------- main
let opts = parseArgs()
if opts.capabilities { printCapabilities(); exit(0) }
guard !opts.framesDir.isEmpty || !opts.list.isEmpty else { fputs("need --frames DIR or --list FILE (see the header of vision_scan.swift)\n", stderr); exit(2) }

let fm = FileManager.default
var jobs: [FrameJob] = []
if !opts.list.isEmpty {
    guard let text = try? String(contentsOfFile: opts.list, encoding: .utf8) else { fputs("cannot read \(opts.list)\n", stderr); exit(1) }
    for line in text.split(separator: "\n") {
        let path = line.trimmingCharacters(in: .whitespaces)
        if path.isEmpty || path.hasPrefix("#") { continue }
        let name = (path as NSString).lastPathComponent
        let clip = ((path as NSString).deletingLastPathComponent as NSString).lastPathComponent
        if let want = opts.clips, !want.contains(clip) { continue }
        let n = Int((name as NSString).deletingPathExtension) ?? (jobs.count + 1)
        jobs.append(FrameJob(clip: clip, index: jobs.count, t: Double(n - 1) * opts.dt, path: path))
    }
}
let clipDirs = opts.framesDir.isEmpty ? [] : ((try? fm.contentsOfDirectory(atPath: opts.framesDir)) ?? []).sorted().filter {
    var isDir: ObjCBool = false
    return fm.fileExists(atPath: opts.framesDir + "/" + $0, isDirectory: &isDir) && isDir.boolValue && !$0.hasPrefix(".") && !$0.hasPrefix("_")
        && (opts.clips == nil || opts.clips!.contains($0))
}
for c in clipDirs {
    let files = ((try? fm.contentsOfDirectory(atPath: opts.framesDir + "/" + c)) ?? []).sorted().filter {
        let l = $0.lowercased(); return l.hasSuffix(".jpg") || l.hasSuffix(".jpeg") || l.hasSuffix(".png")
    }
    for (i, f) in files.enumerated() {
        let n = Int((f as NSString).deletingPathExtension) ?? (i + 1)
        jobs.append(FrameJob(clip: c, index: jobs.count, t: Double(n - 1) * opts.dt, path: opts.framesDir + "/" + c + "/" + f))
    }
}
guard !jobs.isEmpty else { fputs("no frames found under \(opts.framesDir.isEmpty ? opts.list : opts.framesDir)\n", stderr); exit(1) }

let sem = DispatchSemaphore(value: 0)
Task {
    if opts.bench > 0 {
        // every request alone, sequential, after warm-up; evenly spread sample of frames
        let n = min(opts.bench, jobs.count)
        let sample = (0..<n).map { jobs[$0 * jobs.count / n] }
        print("request      mean_ms  median_ms  p90_ms  fps(1 thread)   [\(n) frames, \(opts.newRev ? "newest" : "oldest") revisions, device \(opts.device)]")
        for rq in opts.requests {
            var o = opts
            // dependent requests need the face boxes: time them together with 'face' and subtract
            let dep = (rq == "quality" || rq == "landmarks")
            o.requests = rq == "roiclass" ? ["face", "humanfull", rq] : dep ? ["face", rq] : [rq]
            for j in sample.prefix(3) { _ = await analyze(j, o) }
            var v: [Double] = []
            var withFaces = 0
            for j in sample {
                let r = await analyze(j, o)
                if let m = r.json["ms"] as? [String: Double], let x = m[rq] { v.append(x); withFaces += 1 }
            }
            if rq == "roiclass" { v = v.filter { $0 > 0.05 } }      // frames without a face or a human box cost nothing
            guard !v.isEmpty else { print(String(format: "%-12@ (no samples: request did not run, e.g. no faces)", rq as NSString)); continue }
            v.sort()
            let mean = v.reduce(0, +) / Double(v.count)
            print(String(format: "%-12@ %7.2f  %9.2f  %6.2f  %8.1f   n=%d", rq as NSString, mean, v[v.count / 2], v[min(v.count - 1, v.count * 9 / 10)], 1000 / mean, v.count))
        }
        sem.signal(); return
    }
    let tStart = nowMs()
    var results = [FrameResult?](repeating: nil, count: jobs.count)
    await withTaskGroup(of: (Int, FrameResult).self) { group in
        var next = 0
        func add() { if next < jobs.count { let j = jobs[next]; next += 1; group.addTask { (j.index, await analyze(j, opts)) } } }
        for _ in 0..<opts.jobs { add() }
        while let (i, r) = await group.next() { results[i] = r; add() }
    }
    let wall = nowMs() - tStart
    var out = Data()
    var fpData = Data()
    var fpIndex = 0
    var sums: [String: (Double, Int)] = [:]
    for r in results {
        guard var rec = r?.json else { continue }
        if let fp = r?.fprint { rec["fprint_index"] = fpIndex; fpIndex += 1; fpData.append(fp) }
        if let m = rec["ms"] as? [String: Double] { for (k, v) in m { let s = sums[k] ?? (0, 0); sums[k] = (s.0 + v, s.1 + 1) } }
        if let d = try? JSONSerialization.data(withJSONObject: rec, options: [.sortedKeys]) { out.append(d); out.append(0x0A) }
    }
    if !opts.out.isEmpty { try? out.write(to: URL(fileURLWithPath: opts.out)) } else { FileHandle.standardOutput.write(out) }
    if !opts.fprintOut.isEmpty { try? fpData.write(to: URL(fileURLWithPath: opts.fprintOut)) }
    var summary = String(format: "frames=%d wall=%.2fs  %.1f frames/s (jobs=%d)\n", jobs.count, wall / 1000, Double(jobs.count) / (wall / 1000), opts.jobs)
    summary += "mean ms per frame inside the concurrent run (inflated by contention; use --bench for clean numbers):\n"
    for (k, v) in sums.sorted(by: { $0.value.0 > $1.value.0 }) { summary += String(format: "  %-11@ %8.2f ms  (n=%d)\n", k as NSString, v.0 / Double(v.1), v.1) }
    fputs(summary, stderr)
    sem.signal()
}
sem.wait()
