/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Effects
import "../.."
import "../../controls"

// One log frame shown through the card's working grade, with a before / after wipe.
//
// In the application the grade service is registered (module org.kde.kdenlive.grade): the frame is a GradedFrame
// sampling a GradeLut texture, and push(grade) hands the grade to GradeService.setGrade, which coalesces bakes per id
// (17-point drafts while a control is dragged, 33 points when it stops). Nothing but a property update happens here per
// pointer move; the bake runs in the service's child process.
//
// Without the service (the standalone preview) the module cannot be imported, so the frame is drawn through a GPU
// MultiEffect approximation of the same parameters (exposure, contrast, saturation, temperature / tint). It is a
// stand-in for layout and interaction, not a colour-accurate render: `live` says which one is showing.
Item {
    id: gp
    property url source
    property var grade: ({})
    property string gradeId: "color"
    property real wipe: 1.0                  // 0..1: graded left of the line, original right; 1 = all graded
    property real pixelAspect: 1.0
    property int fillMode: Image.PreserveAspectFit
    property real time: -1                   // the frame's source time (s): the grade's steady white balance there
    // [scrub] a ScrubSource (shared by every picture of one viewer) whose frame replaces the still while it has one
    property Item frameSource: null
    readonly property bool _scrubbing: frameSource !== null && frameSource.ready === true && frameSource.frameWidth > 0
    readonly property bool live: _lut !== null      // the real LUT preview is running
    readonly property bool ready: live ? frameLoader.item && frameLoader.item.ready : approxImg.status === Image.Ready
    readonly property real frameAspect: live ? (frameLoader.item ? frameLoader.item.frameAspect : 0)
                                             : (approxImg.implicitHeight > 0 ? approxImg.implicitWidth * pixelAspect / approxImg.implicitHeight : 0)
    property Item _lut: null
    readonly property Item lut: _lut          // shared with the card's small frames, so they follow every change
    property QtObject _svc: null
    property int revision: 0                 // the last revision returned by setGrade (live only)

    function push(g) {
        if (_svc) revision = _svc.set(gradeId, g)
    }

    Component.onCompleted: {
        try {
            _svc = Qt.createQmlObject('import QtQuick\nimport org.kde.kdenlive.grade 1.0\nQtObject {\n'
                + ' function set(id, g) { return GradeService.setGrade(id, g) }\n'
                + ' function focus(id) { GradeService.focusGrade = id }\n}', gp, "GradeServiceBridge")
            _lut = Qt.createQmlObject('import org.kde.kdenlive.grade 1.0\nGradeLut {}', gp, "GradeLut")
            _lut.gradeId = Qt.binding(function () { return gp.gradeId })
            frameLoader.sourceComponent = gradedComponent
            push(grade)
        } catch (e) {
            _svc = null; _lut = null     // preview: no grade service
        }
    }
    onGradeChanged: push(grade)

    // ------------------------------------------------------------------ the real thing
    Loader { id: frameLoader; anchors.fill: parent }
    Component {
        id: gradedComponent
        GradedFrame {
            source: gp.source
            frameSource: gp._scrubbing ? gp.frameSource : null
            frameSize: gp._scrubbing ? Qt.size(gp.frameSource.frameWidth, gp.frameSource.frameHeight) : Qt.size(0, 0)
            lut: gp._lut
            wipe: gp.wipe
            pixelAspect: gp.pixelAspect
            fillMode: gp.fillMode
            matte: Theme.well
            steadyTrack: gp.grade ? gp.grade.wb_track || null : null
            holdTrack: gp.grade ? gp.grade.exposure_hold || null : null
            steadyTime: gp._scrubbing ? gp.frameSource.seconds : gp.time
        }
    }

    // ------------------------------------------------------------------ preview approximation
    Item {
        id: approx
        anchors.fill: parent
        visible: !gp.live
        readonly property real itemAspect: height > 0 ? width / height : 1
        readonly property bool wider: gp.frameAspect > itemAspect
        Image {
            id: approxImg
            visible: false
            source: gp.live ? "" : gp.source
            asynchronous: true
            cache: true
            retainWhileLoading: true
            sourceSize.width: Math.ceil(approx.width / gp.pixelAspect * Screen.devicePixelRatio / 160) * 160
        }
        Item {   // the picture's rectangle (fit)
            id: pic
            width: gp.frameAspect <= 0 ? approx.width : approx.wider ? approx.width : approx.height * gp.frameAspect
            height: gp.frameAspect <= 0 ? approx.height : approx.wider ? approx.width / gp.frameAspect : approx.height
            anchors.centerIn: parent
            visible: approxImg.status === Image.Ready
            Image {   // the original (right of the wipe); same URL and size, so it comes from the pixmap cache
                anchors.fill: parent
                source: approxImg.source
                sourceSize: approxImg.sourceSize
                asynchronous: true
                cache: true
                visible: gp.wipe < 1
            }
            Item {
                id: gradedClip
                width: parent.width * Math.max(0, Math.min(1, gp.wipe)); height: parent.height
                clip: true
                MultiEffect {
                    width: pic.width; height: pic.height
                    source: approxImg
                    readonly property var g: gp.grade || ({})
                    readonly property real ex: g.exposure || 0
                    readonly property real tmp: g.temp || 0
                    readonly property real tnt: g.tint || 0
                    // a log frame needs a contrast lift to look like the technical grade; then the artist's trims
                    brightness: Math.max(-1, Math.min(1, 0.06 + ex * 0.16 + (g.shadows || 0) * 0.04 + (g.highlights || 0) * 0.04))
                    contrast: Math.max(-1, Math.min(1, 0.32 + ((g.contrast === undefined ? 1 : g.contrast) - 1) * 0.9))
                    saturation: Math.max(-1, Math.min(1, ((g.saturation === undefined ? 1 : g.saturation) * 1.35 - 1)))
                    colorization: Math.min(0.35, (Math.abs(tmp) + Math.abs(tnt)) / 80)
                    colorizationColor: Qt.rgba(0.5 + tmp / 60 + tnt / 120, 0.5 - tnt / 60, 0.5 - tmp / 60 + tnt / 120, 1)
                }
            }
        }
    }

    Rectangle {   // placeholder until the first frame is decoded
        anchors.fill: parent
        color: Theme.well
        visible: !gp.ready
    }
}
