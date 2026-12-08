// SPDX-FileCopyrightText: 2026 huy-ha
// SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
//
// voiceisolate IN OUT.wav [amount 0..100]: Apple's on-device voice isolation (AUSoundIsolation), offline, faster than
// realtime, nothing leaves the Mac. The unit's reported latency is rendered and dropped from the start; soundclean.py
// measures the result against the input anyway and corrects any delay that remains (it was 76 ms in one macOS build
// and 0 ms in the next), so sync after cleaning is a checked property, not a trusted one.
import AVFoundation
import AudioToolbox
let a = CommandLine.arguments
guard a.count >= 3 else { print("usage: voiceisolate IN OUT.wav [mix]"); exit(2) }
let mix = a.count > 3 ? Float(a[3])! : 100
let inFile = try AVAudioFile(forReading: URL(fileURLWithPath: a[1]))
let fmt = inFile.processingFormat
let engine = AVAudioEngine()
let player = AVAudioPlayerNode()
let desc = AudioComponentDescription(componentType: kAudioUnitType_Effect, componentSubType: 0x766f6973 /* 'vois' */,
                                     componentManufacturer: kAudioUnitManufacturer_Apple, componentFlags: 0, componentFlagsMask: 0)
let fx = AVAudioUnitEffect(audioComponentDescription: desc)
engine.attach(player); engine.attach(fx)
engine.connect(player, to: fx, format: fmt)
engine.connect(fx, to: engine.mainMixerNode, format: fmt)
// parameter 0 = wet/dry mix (0..100) on AUSoundIsolation
AudioUnitSetParameter(fx.audioUnit, 0, kAudioUnitScope_Global, 0, mix, 0)
try engine.enableManualRenderingMode(.offline, format: fmt, maximumFrameCount: 4096)
try engine.start()
player.scheduleFile(inFile, at: nil)
player.play()
var settings = fmt.settings
settings[AVFormatIDKey] = kAudioFormatLinearPCM
settings[AVLinearPCMBitDepthKey] = 24
settings[AVLinearPCMIsFloatKey] = false
settings[AVLinearPCMIsNonInterleaved] = false
let out = try AVAudioFile(forWriting: URL(fileURLWithPath: a[2]), settings: settings)
let buf = AVAudioPCMBuffer(pcmFormat: engine.manualRenderingFormat, frameCapacity: 4096)!
// the unit delays the sound (about 76 ms): render that much more and drop it from the start, so sync is kept
var skip = Int64((fx.auAudioUnit.latency * fmt.sampleRate).rounded())
if let e = ProcessInfo.processInfo.environment["VOICE_LATENCY_FRAMES"], let v = Int64(e) { skip = v }
let total = inFile.length + skip
while engine.manualRenderingSampleTime < total {
    let n = min(4096, AVAudioFrameCount(total - engine.manualRenderingSampleTime))
    let st = try engine.renderOffline(n, to: buf)
    if st == .success {
        if skip >= Int64(buf.frameLength) { skip -= Int64(buf.frameLength); continue }
        if skip > 0 {
            let keep = buf.frameLength - AVAudioFrameCount(skip)
            let part = AVAudioPCMBuffer(pcmFormat: buf.format, frameCapacity: keep)!
            for c in 0..<Int(buf.format.channelCount) { memcpy(part.floatChannelData![c], buf.floatChannelData![c] + Int(skip), Int(keep) * 4) }
            part.frameLength = keep; skip = 0
            try out.write(from: part); continue
        }
        try out.write(from: buf)
    } else if st == .error { print("render error"); exit(1) }
}
player.stop(); engine.stop()
print("ok, latency reported \(fx.auAudioUnit.latency) s")
