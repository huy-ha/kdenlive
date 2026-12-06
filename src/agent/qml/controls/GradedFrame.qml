/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// A log frame shown through a live 3D LUT (see shaders/lut3d.frag and gradeservice.h).
//   source  URL of the log frame (a cached JPEG); decoded asynchronously at the size shown
//   lut     a GradeLut item (texture provider); many frames may share one
//   wipe    0..1 split position (graded left, original right); 1 = all graded
//   overlay 0 none, 1 clipping, 2 false colour
//   pixelAspect  display width / stored width of a pixel: 1.6 de-squeezes a 1.6x anamorphic frame (cached squeezed)
//   fillMode     Image.PreserveAspectFit (default, letterboxed on `matte`), Image.PreserveAspectCrop or Image.Stretch
// Cheap enough for 30 on screen: one texture per frame at display size, one shared LUT texture per grade.
import QtQuick

Item {
    id: root
    property url source
    property Item lut: null
    property real wipe: 1.0
    property int overlay: 0
    property bool tetrahedral: true
    property int readout: 0                   // test hook, see the shader
    property alias status: img.status
    property alias sourceSize: img.sourceSize
    readonly property bool graded: lut !== null && lut.size > 1
    readonly property bool ready: img.status === Image.Ready
    property real devicePixelRatio: Screen.devicePixelRatio
    property real pixelAspect: 1.0
    property int fillMode: Image.PreserveAspectFit
    property color matte: "black"
    // display aspect of the picture (after de-squeeze); 0 until the frame is decoded
    readonly property real frameAspect: img.implicitHeight > 0 ? img.implicitWidth * pixelAspect / img.implicitHeight : 0
    // the steady white balance of the grade (its wb_track, wbsteady.py) at this frame's source time (s); -1: none
    property var steadyTrack: null
    property real steadyTime: -1
    readonly property var steadyOffset: {
        var tr = steadyTrack, t = steadyTime
        if (!tr || tr.on === false || t < 0 || !tr.t || !tr.t.length) return [0, 0]
        function at(v) {
            if (t <= tr.t[0]) return v[0]
            for (var i = 1; i < tr.t.length; ++i)
                if (t <= tr.t[i]) { var f = (t - tr.t[i - 1]) / Math.max(1e-9, tr.t[i] - tr.t[i - 1]); return v[i - 1] + f * (v[i] - v[i - 1]) }
            return v[v.length - 1]
        }
        var k = 261.5 / 1023 * 0.30102999566398120   // S-Log3 code per stop
        return [k * at(tr.r), k * at(tr.b)]
    }
    property bool decodeAtShownSize: true
    // decode width: the shown width in pixels rounded up to a bucket and never shrinking, so that layout passes and
    // moving between displays do not trigger a stream of re-decodes
    property int decodeWidth: 0
    // decode at the stored width that fills the shown picture (a de-squeezed frame needs fewer stored pixels)
    readonly property int wantedWidth: Math.ceil(Math.max(fx.width, 1) / pixelAspect * devicePixelRatio / 160) * 160
    onWantedWidthChanged: if (wantedWidth > decodeWidth) decodeTimer.restart()
    Timer { id: decodeTimer; interval: 50; onTriggered: root.decodeWidth = Math.max(root.decodeWidth, root.wantedWidth) }
    property bool everReady: false

    implicitWidth: 320
    implicitHeight: 180

    Image {
        id: img
        source: root.decodeAtShownSize && root.decodeWidth === 0 ? "" : root.source
        asynchronous: true
        cache: true
        visible: false
        smooth: true
        onStatusChanged: if (status === Image.Ready) root.everReady = true
        sourceSize: root.decodeAtShownSize ? Qt.size(root.decodeWidth, 0) : undefined
    }

    clip: fillMode === Image.PreserveAspectCrop

    Rectangle {
        anchors.fill: parent
        visible: root.everReady && root.fillMode === Image.PreserveAspectFit
        color: root.matte
    }

    ShaderEffect {
        id: fx
        // the picture's rectangle inside the item (the hidden Image's fillMode does not affect the texture we sample)
        readonly property real itemAspect: root.height > 0 ? root.width / root.height : 1
        readonly property bool wider: root.frameAspect > itemAspect   // frame wider than the cell
        readonly property bool fitWidth: root.fillMode === Image.PreserveAspectFit ? wider : !wider
        width: root.fillMode === Image.Stretch || root.frameAspect <= 0 ? root.width
             : fitWidth ? root.width : root.height * root.frameAspect
        height: root.fillMode === Image.Stretch || root.frameAspect <= 0 ? root.height
              : fitWidth ? root.width / root.frameAspect : root.height
        x: (root.width - width) / 2
        y: (root.height - height) / 2
        visible: root.everReady
        property variant source: img
        property variant lut: root.lut !== null ? root.lut : img
        property real lutSize: root.graded ? root.lut.size : 0
        property real wipe: root.wipe
        property real overlay: root.overlay
        property real readout: root.readout
        property real tetra: root.tetrahedral ? 1 : 0
        property real lineWidth: 1.5 / Math.max(1, width)
        property real steadyR: root.steadyOffset[0]
        property real steadyB: root.steadyOffset[1]
        fragmentShader: "qrc:/agent/shaders/lut3d.frag.qsb"
    }

    Rectangle {
        anchors.fill: parent
        visible: !root.everReady
        color: "#1c1c1e"
    }
}
