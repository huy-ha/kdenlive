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
//   highlights   [recipe] null, or the photo recipe's local Highlights before the LUT: {k, const, radius (part of the
//                long edge), eps} (recipe.hl_params; LookPicture builds it from the look's spatial.local_highlights)
//   frameSource  [scrub] instead of `source`: a texture provider item (ScrubSource) whose frame is graded the same way;
//                frameSize is its frame's size in pixels (ScrubSource.frameWidth / frameHeight)
// Cheap enough for 30 on screen: one texture per frame at display size, one shared LUT texture per grade.
import QtQuick
import ".."

Item {
    id: root
    property url source
    property Item frameSource: null
    property size frameSize: Qt.size(0, 0)
    readonly property real _fw: frameSource ? frameSize.width : img.implicitWidth
    readonly property real _fh: frameSource ? frameSize.height : img.implicitHeight
    property Item lut: null
    property real wipe: 1.0
    property int overlay: 0
    property bool tetrahedral: true
    property int readout: 0                   // test hook, see the shader
    property alias status: img.status
    property alias sourceSize: img.sourceSize
    readonly property bool graded: lut !== null && lut.size > 1
    readonly property bool ready: frameSource ? frameSource.ready === true : img.status === Image.Ready
    property real devicePixelRatio: Screen.devicePixelRatio
    property real pixelAspect: 1.0
    property int fillMode: Image.PreserveAspectFit
    property color matte: "black"
    // display aspect of the picture (after de-squeeze); 0 until the frame is decoded
    readonly property real frameAspect: _fh > 0 ? _fw * pixelAspect / _fh : 0
    // the steady white balance of the grade (its wb_track, wbsteady.py) at this frame's source time (s); -1: none
    property var steadyTrack: null
    property real steadyTime: -1
    // the exposure hold of the grade (its exposure_hold, exposurehold.py) at the same source time: {t, e} in stops
    property var holdTrack: null
    readonly property real holdOffset: {
        var tr = holdTrack, t = steadyTime
        if (!tr || tr.on === false || t < 0 || !tr.t || !tr.t.length || !tr.e) return 0
        var v = tr.e[tr.e.length - 1]
        if (t <= tr.t[0]) v = tr.e[0]
        else for (var i = 1; i < tr.t.length; ++i)
            if (t <= tr.t[i]) { var f = (t - tr.t[i - 1]) / Math.max(1e-9, tr.t[i] - tr.t[i - 1]); v = tr.e[i - 1] + f * (tr.e[i] - tr.e[i - 1]); break }
        return 261.5 / 1023 * 0.30102999566398120 * v
    }
    // [steadyrender] the steadied picture: {cx, cy, angle, k, rs} of this frame (SteadyTrack.at), null: as shot
    property var stab: null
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
    property var highlights: null
    readonly property bool hasHighlights: !!(highlights && highlights.k)
    // decode width: the shown width in pixels rounded up to a bucket and never shrinking, so that layout passes and
    // moving between displays do not trigger a stream of re-decodes
    property int decodeWidth: 0
    // decode at the stored width that fills the shown picture (a de-squeezed frame needs fewer stored pixels)
    readonly property int wantedWidth: Math.ceil(Math.max(fx.width, 1) / pixelAspect * devicePixelRatio / 160) * 160
    onWantedWidthChanged: if (wantedWidth > decodeWidth) decodeTimer.restart()
    Timer { id: decodeTimer; interval: 50; onTriggered: root.decodeWidth = Math.max(root.decodeWidth, root.wantedWidth) }
    property bool everReady: false
    // [latency] tell the chat when a graded picture is really on screen (tests time it; nothing else listens)
    property bool _reported: false
    readonly property bool _drawn: ready && graded && visible && width > 0
    on_DrawnChanged: if (_drawn && !_reported) { _reported = true; if (typeof chat !== "undefined" && chat && chat.pictureShown) chat.pictureShown() }
    // [scrub] a picture made after its (shared) ScrubSource already shows a frame gets no shownChanged until the next
    // frame: it must count as ready now, or it stays hidden (the colour card's Before, opened on a source the graded
    // picture had already filled, showed nothing)
    onFrameSourceChanged: if (frameSource && frameSource.ready) everReady = true
    Component.onCompleted: if (frameSource && frameSource.ready) everReady = true
    Connections {
        target: root.frameSource
        ignoreUnknownSignals: true
        function onShownChanged() { if (root.frameSource.ready) root.everReady = true }
    }

    implicitWidth: 320
    implicitHeight: 180

    Image {
        id: img
        source: root.frameSource || (root.decodeAtShownSize && root.decodeWidth === 0) ? "" : root.source
        asynchronous: true
        cache: true
        visible: false
        smooth: true
        mipmap: root.hasHighlights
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
        property variant source: root.frameSource ? root.frameSource : img
        property variant lut: root.lut !== null ? root.lut : (root.frameSource ? root.frameSource : img)
        property real lutSize: root.graded ? root.lut.size : 0
        property real wipe: root.wipe
        property real overlay: root.overlay
        property real readout: root.readout
        property real tetra: root.tetrahedral ? 1 : 0
        property real lineWidth: 1.5 / Math.max(1, width)
        property real steadyR: root.steadyOffset[0]
        property real steadyB: root.steadyOffset[1]
        property real holdG: root.holdOffset
        property real stabOn: root.stab && root.stab.k !== undefined ? 1 : 0
        property real stabCx: stabOn ? root.stab.cx : 0.5
        property real stabCy: stabOn ? root.stab.cy : 0.5
        property real stabAngle: stabOn ? root.stab.angle : 0
        property real stabK: stabOn ? root.stab.k : 1
        property real stabRs: stabOn ? (root.stab.rs || 0) : 0
        property real stabAspect: root._fh > 0 ? root._fw / root._fh : 1.7778
        // [recipe] local Highlights: the radius is a part of the picture's long edge, in texture coordinates per axis
        readonly property real khLong: Math.max(root._fw * root.pixelAspect, root._fh, 1)
        property real khK: root.hasHighlights ? root.highlights.k : 0
        property real khConst: root.hasHighlights ? root.highlights["const"] : 0
        property real khRadiusX: root.hasHighlights ? root.highlights.radius * khLong / Math.max(1, root._fw * root.pixelAspect) : 0
        property real khRadiusY: root.hasHighlights ? root.highlights.radius * khLong / Math.max(1, root._fh) : 0
        property real khEps: root.hasHighlights ? (root.highlights.eps || 0.003) : 0.003
        property real khLod: root.hasHighlights ? Math.max(0, Math.log(Math.max(1, root.highlights.radius * Math.max(root._fw, root._fh) / 2)) / Math.LN2) : 0
        fragmentShader: "qrc:/agent/shaders/lut3d.frag.qsb"
    }

    Rectangle {
        anchors.fill: parent
        visible: !root.everReady
        color: Theme.well
    }
}
