/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../../controls"

// One look on one frame, for the look-compare card (README 16):
//   the small cached frame through the look's LUT at once; the full-quality frame (16-bit, decoded once from the camera
//   original) over it as soon as it is decoded, in the same rectangle (nothing moves); the look's glow and grain
//   (option.spatial, shaders/lookfx.frag) over both. zoom = 100 %: one pixel of the full frame per device pixel, panned
//   by panX / panY (0..1, shared by every look of the card so they pan together).
Item {
    id: pic
    property var frame: ({})
    property var option: ({})
    property Item lut: null
    property bool zoom: false
    property real panX: 0.5
    property real panY: 0.5
    property bool active: true
    // [scrub] the take through the scrub engine (README "Scrubbing"): a ScrubSource shared by the card's pictures, shown
    // instead of the cached / full frames while scrubSeconds >= 0 (the same LUT: scrubbing shows the look)
    property Item scrubEngine: null
    property bool scrubbing: false
    // [recipe] the clip's exposure (its grade) for the photo recipe's local Highlights; NaN: from option.grades
    property real exposure: NaN
    readonly property var highlights: {
        var lh = spatial.local_highlights
        if (!lh || !lh.amount || lh.ev_offset === undefined) return null
        var g = option && option.grades && frame && option.grades[frame.clip] ? option.grades[frame.clip] : null
        var e = !isNaN(exposure) ? exposure : (g && g.exposure ? g.exposure : 0)
        var s = option && option.look && option.look.strength !== undefined ? option.look.strength : 1
        return { k: 2 * lh.amount * s * 0.0769493, "const": lh.ev_offset + e, radius: lh.radius || 0.0208333, eps: lh.eps || 0.003 }
    }
    readonly property bool ready: small.ready && lut !== null && lut.size > 1
    readonly property bool fullReady: full.ready && lut !== null && lut.size > 1
    readonly property real pixelAspect: frame && frame.pixelAspect ? frame.pixelAspect : 1
    readonly property real fullW: frame && frame.fullWidth ? frame.fullWidth : 3840
    readonly property real fullH: frame && frame.fullHeight ? frame.fullHeight : 2160
    readonly property real aspect: fullW * pixelAspect / Math.max(1, fullH)
    readonly property real dpr: Screen.devicePixelRatio || 1
    // the picture's rectangle: fitted, or at 100 %
    readonly property real picW: zoom ? fullW * pixelAspect / dpr : (width / height > aspect ? height * aspect : width)
    readonly property real picH: zoom ? fullH / dpr : picW / aspect
    readonly property real overflowX: Math.max(0, picW - width)
    readonly property real overflowY: Math.max(0, picH - height)
    readonly property var spatial: option && option.spatial ? option.spatial : ({})
    readonly property bool hasSpatial: !!((spatial.glow && spatial.glow.amount > 0) || (spatial.grain && spatial.grain.amount > 0))
    clip: true

    function _url(u) { if (!u) return ""; u = String(u); return u.indexOf("://") > 0 ? u : "file://" + u }

    Item {
        id: graded
        width: pic.picW
        height: pic.picH
        x: pic.overflowX > 0 ? -pic.overflowX * pic.panX : (pic.width - width) / 2
        y: pic.overflowY > 0 ? -pic.overflowY * pic.panY : (pic.height - height) / 2
        GradedFrame {
            id: small
            anchors.fill: parent
            source: pic._url(pic.frame ? pic.frame.small : "")
            lut: pic.lut
            pixelAspect: pic.pixelAspect
            highlights: pic.highlights
            fillMode: Image.Stretch
            visible: !full.ready && !pic.scrubbing
        }
        GradedFrame {
            id: full
            objectName: "lookFullFrame"
            anchors.fill: parent
            source: pic._url(pic.frame ? pic.frame.full : "")
            lut: pic.lut
            pixelAspect: pic.pixelAspect
            highlights: pic.highlights
            fillMode: Image.Stretch
            // decoded (off the interface's thread) at the size shown, shared by every look through the image cache; at
            // 100 % the whole frame (the small one covers the moment until it is there)
            decodeAtShownSize: !pic.zoom
            opacity: ready && !pic.scrubbing ? 1 : 0
        }
        GradedFrame {
            id: scrubbed
            objectName: "lookScrubFrame"
            anchors.fill: parent
            visible: pic.scrubbing && pic.scrubEngine !== null
            frameSource: visible ? pic.scrubEngine : null
            frameSize: pic.scrubEngine ? Qt.size(pic.scrubEngine.frameWidth, pic.scrubEngine.frameHeight) : Qt.size(0, 0)
            lut: pic.lut
            pixelAspect: pic.pixelAspect
            highlights: pic.highlights
            fillMode: Image.Stretch
        }
    }

    // glow and grain: the graded picture with mipmaps, through the look's spatial pass
    ShaderEffectSource {
        id: gradedTex
        sourceItem: graded
        hideSource: pic.hasSpatial
        live: true
        mipmap: true
        smooth: true
        visible: false
        width: graded.width
        height: graded.height
    }
    ShaderEffect {
        id: fx
        objectName: "lookSpatial"
        visible: pic.hasSpatial
        x: graded.x
        y: graded.y
        width: graded.width
        height: graded.height
        property variant source: gradedTex
        readonly property var glow: pic.spatial.glow || ({})
        readonly property var grain: pic.spatial.grain || ({})
        property real glowAmount: glow.amount || 0
        property real glowThreshold: glow.threshold !== undefined ? glow.threshold : 0.8
        // radius is given at 1080 lines: as a part of the picture's height it is the same at every size
        property real glowSigma: (glow.radius || 10) / 1080
        property real aspect: width / Math.max(1, height)
        property real lod: Math.max(0, Math.log((glow.radius || 10) / 1080 * height * pic.dpr) / Math.LN2)
        property real grainAmount: grain.amount || 0
        property real grainCell: Math.max(1, (grain.size || 1) * height * pic.dpr / 1080)
        property real ceiling: pic.spatial.ceiling || 1.0
        property vector4d tint: glow.tint ? Qt.vector4d(glow.tint[0], glow.tint[1], glow.tint[2], 1) : Qt.vector4d(1, 1, 1, 1)
        fragmentShader: "qrc:/agent/shaders/lookfx.frag.qsb"
    }
}
