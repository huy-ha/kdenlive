/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"

// The colour card's viewer: the live graded frame, the before / after wipe and the pick-a-neutral eyedropper.
//   compare   "graded" | "split" | "original"
//   picking   eyedropper mode: click (a small square) or drag a rectangle; picked(rect) gives [x, y, w, h] in 0..1 of
//             the stored (log) frame. Esc leaves the mode.
// The wipe line is dragged directly (or with Left / Right when the viewer has focus in split mode).
FocusScope {
    id: v
    property url source
    property var grade: ({})
    property string gradeId: "color"
    property real pixelAspect: 1.0
    property string compare: "graded"
    property real split: 0.5
    property bool picking: false
    property var pickedRect: null           // shown after a pick, in frame coordinates
    property string badge: ""
    property string label: ""
    property string placeholder: ""
    property bool loading: false
    readonly property bool live: preview.live
    readonly property Item lut: preview.lut
    readonly property real frameAspect: preview.frameAspect > 0 ? preview.frameAspect : 16 / 9 * pixelAspect
    signal picked(var rect)
    signal pickCancelled()
    signal splitMoved(real split)

    activeFocusOnTab: true
    implicitHeight: Math.round(width / Math.max(16 / 9, Math.min(frameAspect, 2.4)))

    function push(g) { preview.push(g) }

    Rectangle { anchors.fill: parent; color: Theme.well; radius: Theme.radiusFrame }
    GradePreview {
        id: preview
        anchors.fill: parent
        source: v.source
        grade: v.grade
        gradeId: v.gradeId
        pixelAspect: v.pixelAspect
        wipe: v.compare === "graded" ? 1 : v.compare === "original" ? 0 : v.split
    }
    // the picture's rectangle inside the viewer (fit), for the wipe line and the eyedropper
    Item {
        id: pic
        readonly property bool wider: v.frameAspect > v.width / Math.max(1, v.height)
        width: wider ? v.width : v.height * v.frameAspect
        height: wider ? v.width / v.frameAspect : v.height
        anchors.centerIn: parent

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
            property var r: drag.active ? drag.rect() : v.pickedRect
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
                v.pickedRect = r
                v.picked(r)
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
