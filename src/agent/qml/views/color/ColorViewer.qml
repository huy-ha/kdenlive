/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import org.kde.kdenlive.scrub 1.0
import "../.."
import "../../controls"

// The colour card's viewer: the live graded frame, the before / after wipe and the pick-a-neutral eyedropper.
//   compare   "graded" | "split" (after left of the line, before right) | "before" | "log"
//             before = beforeGrade (the grade as it was when the card opened), log = the recorded log frame (no grade)
//   boxAspect the sequence's display aspect: the picture is framed as the viewer frames it (color-9); 0 = the frame's own
//   fill      true: the de-squeezed picture fills the box, the overflow cropped (transform.fill); false: fit with bars
//   picking   eyedropper mode: click (a small square) or drag a rectangle; picked(rect) gives [x, y, w, h] in 0..1 of
//             the stored (log) frame (the part shown, whatever the framing). Esc leaves the mode.
// The wipe line is dragged directly (or with Left / Right when the viewer has focus in split mode).
FocusScope {
    id: v
    property url source
    property var grade: ({})
    property var beforeGrade: ({})
    property string gradeId: "color"
    property real pixelAspect: 1.0
    property real time: -1                  // the frame's source time (s), for the grade's steady white balance
    // [scrub] the camera file of the frame: ONE ScrubSource feeds Before and Graded (the same decoded frame under two
    // LUTs). It lives here, outside the pictures: a texture provider inside a hidden picture (the graded one while
    // "Before" shows) is never drawn, so it never makes its texture and the other picture sampled nothing (black).
    // Until it has a frame, and without a take, the still is shown.
    property string take: ""
    readonly property alias scrub: scrubSrc
    readonly property bool scrubbing: take.length > 0 && scrubSrc.ready
    property real boxAspect: 0
    property bool fill: true
    property string compare: "graded"
    property real split: 0.5
    property bool picking: false
    property var pickedRect: null           // shown after a pick, in stored-frame coordinates
    property string badge: ""
    property string label: ""
    property string placeholder: ""
    property bool loading: false
    readonly property bool live: preview.live
    readonly property Item lut: preview.lut
    readonly property real srcAspect: preview.frameAspect > 0 ? preview.frameAspect : 16 / 9 * pixelAspect
    readonly property real frameAspect: boxAspect > 0 ? boxAspect : srcAspect
    // where the stored picture lies in the box, as fractions of the box (beyond 0..1 where it is cropped)
    readonly property var picRect: {
        var s = srcAspect, d = frameAspect, pw = 1, ph = 1
        if (boxAspect > 0 && Math.abs(s - d) > 1e-3) {
            if (fill === (s > d)) { pw = s / d } else { ph = d / s }
        }
        return [(1 - pw) / 2, (1 - ph) / 2, pw, ph]
    }
    function toStored(r) {   // box fractions -> stored frame fractions, clamped to the picture
        var p = picRect, x0 = (r[0] - p[0]) / p[2], y0 = (r[1] - p[1]) / p[3]
        var x1 = (r[0] + r[2] - p[0]) / p[2], y1 = (r[1] + r[3] - p[1]) / p[3]
        x0 = Math.max(0, Math.min(1, x0)); x1 = Math.max(0, Math.min(1, x1)); y0 = Math.max(0, Math.min(1, y0)); y1 = Math.max(0, Math.min(1, y1))
        return [x0, y0, Math.max(0, x1 - x0), Math.max(0, y1 - y0)]
    }
    function toBox(r) {
        var p = picRect
        return [p[0] + r[0] * p[2], p[1] + r[1] * p[3], r[2] * p[2], r[3] * p[3]]
    }
    signal picked(var rect)
    signal pickCancelled()
    signal splitMoved(real split)

    activeFocusOnTab: true
    implicitHeight: Math.round(width / Math.max(16 / 9, Math.min(frameAspect, 2.4)))
    readonly property int fillMode: boxAspect > 0 ? (fill ? Image.PreserveAspectCrop : Image.PreserveAspectFit) : Image.PreserveAspectFit

    function push(g) { preview.push(g) }

    Rectangle { anchors.fill: parent; color: Theme.well; radius: Theme.radiusFrame }
    ScrubSource {
        id: scrubSrc
        objectName: "colorScrub"
        source: v.take
        width: 1; height: 1             // drawn (so its texture is made) whatever picture is showing
        exactWidth: Math.max(640, Math.ceil(pic.width * (Screen.devicePixelRatio || 1) / v.pixelAspect))
        Component.onCompleted: if (v.time >= 0) seconds = v.time
    }
    onTimeChanged: if (time >= 0) scrubSrc.seconds = time
    // the picture's rectangle inside the viewer (fit at the box aspect), for the pictures, the wipe and the eyedropper
    Item {
        id: pic
        readonly property bool wider: v.frameAspect > v.width / Math.max(1, v.height)
        width: wider ? v.width : v.height * v.frameAspect
        height: wider ? v.width / v.frameAspect : v.height
        anchors.centerIn: parent

        // before (the grade at opening): under the graded picture, seen right of the wipe or alone
        Loader {
            anchors.fill: parent
            active: v.compare === "split" || v.compare === "before"
            sourceComponent: GradePreview {
                source: v.source
                frameSource: v.take.length ? scrubSrc : null
                grade: v.beforeGrade
                gradeId: v.gradeId + ":before"
                pixelAspect: v.pixelAspect
                fillMode: v.fillMode
                time: v.time
            }
        }
        Item {   // the graded picture, cut at the wipe line
            id: afterClip
            width: v.compare === "split" ? Math.round(v.split * pic.width) : pic.width
            height: pic.height
            clip: v.compare === "split"
            visible: v.compare !== "before"
            GradePreview {
                id: preview
                width: pic.width; height: pic.height
                source: v.source
                frameSource: v.take.length ? scrubSrc : null
                grade: v.grade
                gradeId: v.gradeId
                pixelAspect: v.pixelAspect
                fillMode: v.fillMode
                time: v.time
                wipe: v.compare === "log" ? 0 : 1
            }
        }
        Rectangle {   // the wipe line
            visible: v.compare === "split" && preview.ready
            x: Math.round(v.split * parent.width) - width / 2
            width: Theme.borderWidth * 2; height: parent.height
            color: Theme.textOnPicture
            opacity: wipeMouse.containsMouse || wipeMouse.pressed ? 1 : 0.8
            Rectangle {   // grip
                anchors.centerIn: parent
                width: Theme.space4; height: Theme.space7; radius: Theme.radiusSmall
                color: Theme.knob; border.width: Theme.borderWidth; border.color: Theme.edge
            }
            MouseArea {
                id: wipeMouse
                anchors.fill: parent; anchors.margins: -Theme.space3
                hoverEnabled: true; preventStealing: true
                cursorShape: Qt.SplitHCursor
                enabled: !v.picking
                onPositionChanged: (m) => {
                    if (!pressed) return
                    var p = mapToItem(pic, m.x, m.y)
                    v.split = Math.max(0, Math.min(1, p.x / pic.width)); v.splitMoved(v.split)
                }
            }
        }
        UiText {   // which side is which
            visible: v.compare === "split" && preview.ready
            role: "meta"; color: Theme.textOnPicture
            x: Theme.space3; anchors.bottom: parent.bottom; anchors.bottomMargin: Theme.space3
            text: "After"
            Rectangle { z: -1; anchors.fill: parent; anchors.margins: -Theme.space1; color: Theme.scrimLight; radius: Theme.radiusSmall }
        }
        UiText {
            visible: v.compare === "split" && preview.ready
            role: "meta"; color: Theme.textOnPicture
            anchors.right: parent.right; anchors.rightMargin: Theme.space3; anchors.bottom: parent.bottom; anchors.bottomMargin: Theme.space3
            text: "Before"
            Rectangle { z: -1; anchors.fill: parent; anchors.margins: -Theme.space1; color: Theme.scrimLight; radius: Theme.radiusSmall }
        }

        // ------------------------------------------------------------- eyedropper
        Rectangle {   // the rectangle being dragged, or the one just picked
            id: marquee
            property var r: drag.active ? drag.rect() : (v.pickedRect ? v.toBox(v.pickedRect) : null)
            visible: r !== null && r !== undefined
            x: visible ? r[0] * pic.width : 0
            y: visible ? r[1] * pic.height : 0
            width: visible ? Math.max(Theme.space2, r[2] * pic.width) : 0
            height: visible ? Math.max(Theme.space2, r[3] * pic.height) : 0
            color: "transparent"
            border.width: Theme.borderWidth; border.color: Theme.select
            Rectangle { anchors.fill: parent; anchors.margins: -Theme.borderWidth; color: "transparent"
                        border.width: Theme.borderWidth; border.color: Theme.edge; z: -1 }
        }
        MouseArea {
            id: drag
            anchors.fill: parent
            enabled: v.picking
            visible: enabled
            cursorShape: Qt.CrossCursor
            preventStealing: true
            property real x0; property real y0; property real x1; property real y1
            property bool active: false
            function rect() {
                var a = Math.max(0, Math.min(x0, x1)), b = Math.max(0, Math.min(y0, y1))
                var c = Math.min(pic.width, Math.max(x0, x1)), d = Math.min(pic.height, Math.max(y0, y1))
                return [a / pic.width, b / pic.height, (c - a) / pic.width, (d - b) / pic.height]
            }
            onPressed: (m) => { v.forceActiveFocus(); x0 = x1 = m.x; y0 = y1 = m.y; active = true }
            onPositionChanged: (m) => { if (pressed) { x1 = m.x; y1 = m.y } }
            onReleased: (m) => {
                active = false
                var r = rect()
                if (r[2] * pic.width < Theme.space2 && r[3] * pic.height < Theme.space2) {   // a click: a small square
                    var s = Theme.space5 / 2
                    r = [Math.max(0, (m.x - s) / pic.width), Math.max(0, (m.y - s) / pic.height), 2 * s / pic.width, 2 * s / pic.height]
                }
                // never assign pickedRect here: it is bound to the card's (which clears it on undo)
                v.picked(v.toStored(r))
            }
        }
    }
    Rectangle {   // eyedropper hint plate
        visible: v.picking
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top; anchors.topMargin: Theme.space4
        width: hint.implicitWidth + 2 * Theme.space4; height: Theme.controlHeight
        radius: Theme.radiusSmall; color: Theme.scrim
        UiText { id: hint; anchors.centerIn: parent; color: Theme.textOnPicture
                 text: "Click or drag over something that should be neutral · Esc cancels" }
    }
    // badges and plates, as on FrameImage
    UiText {
        visible: v.badge.length > 0 && preview.ready
        role: "meta"; color: Theme.textOnPicture
        x: pic.x + Theme.space3; y: pic.y + Theme.space3
        text: v.badge
        Rectangle { z: -1; anchors.fill: parent; anchors.margins: -Theme.space1; color: Theme.scrimLight; radius: Theme.radiusSmall }
    }
    UiText {
        visible: v.label.length > 0 && preview.ready && v.compare !== "split"
        role: "meta"; color: Theme.textOnPicture
        x: pic.x + Theme.space3; y: pic.y + pic.height - height - Theme.space3
        text: v.label
        Rectangle { z: -1; anchors.fill: parent; anchors.margins: -Theme.space1; color: Theme.scrimLight; radius: Theme.radiusSmall }
    }
    Column {   // nothing to show yet
        anchors.centerIn: parent
        spacing: Theme.space3
        visible: !preview.ready
        Spinner { anchors.horizontalCenter: parent.horizontalCenter; running: v.loading || (v.source.toString().length > 0 && !preview.ready) }
        UiText { anchors.horizontalCenter: parent.horizontalCenter; text: v.placeholder; visible: text.length > 0 }
    }
    UiText {   // which renderer: the real LUT, or the preview stand-in
        visible: !preview.live && preview.ready
        role: "meta"; color: Theme.textOnPicture
        anchors.right: parent.right; anchors.top: parent.top; anchors.margins: Theme.space3
        text: "approximate preview"
        Rectangle { z: -1; anchors.fill: parent; anchors.margins: -Theme.space1; color: Theme.scrimLight; radius: Theme.radiusSmall }
    }
    Rectangle { anchors.fill: parent; color: "transparent"; radius: Theme.radiusFrame; border.width: Theme.borderWidth; border.color: Theme.pictureEdge }
    FocusRing { target: v; shown: v.activeFocus && !v.picking }

    // never assign picking here: it is bound to the card's state (color-6); the card turns it off
    Keys.onEscapePressed: (e) => { if (v.picking) { v.pickCancelled(); e.accepted = true } else e.accepted = false }
    Keys.onLeftPressed: (e) => { if (v.compare === "split") { v.split = Math.max(0, v.split - ((e.modifiers & Qt.AltModifier) ? 0.005 : 0.05)); v.splitMoved(v.split) } else e.accepted = false }
    Keys.onRightPressed: (e) => { if (v.compare === "split") { v.split = Math.min(1, v.split + ((e.modifiers & Qt.AltModifier) ? 0.005 : 0.05)); v.splitMoved(v.split) } else e.accepted = false }
}
