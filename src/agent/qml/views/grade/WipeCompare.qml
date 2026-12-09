/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "../.."
import "../../controls"

// A wipe between two options on the same frame: option A left of the line, option B right of it.
// Drag anywhere on the picture (or Option+Left/Right in the card) to move the line; a drag only reports wipeMoved.
// Both sides are live GradedFrames sharing the grid's LUT items, so a re-bake shows here at once.
Item {
    id: wc
    property url source
    property real pixelAspect: 1.0
    property var holdTrack: null         // the shot's exposure hold (GradedFrame)
    property var steadyTrack: null       // the shot's steady white balance and the frame's source time (GradedFrame)
    property real steadyTime: -1
    property Item lutA: null
    property Item lutB: null
    property string letterA: ""
    property string letterB: ""
    property string nameA: ""
    property string nameB: ""
    property string clipName: ""
    property int clipIndex: 0
    property int clipCount: 1
    property real wipe: 0.5
    property real aspect: 16 / 9
    signal stepClip(int delta)
    signal wipeMoved(real value)    // the card owns `wipe`; this only reports the drag
    signal closed()
    implicitHeight: bar.height + Theme.space3 + pic.height

    RowLayout {
        id: bar
        width: parent.width
        height: Theme.controlHeight
        spacing: Theme.space3
        Icon { name: "range"; color: Theme.text2; size: Theme.iconSize }
        UiText { role: "label"; color: Theme.textPrimary; text: "Compare " + wc.letterA + " and " + wc.letterB
                 font.weight: Theme.fontWeightMedium }
        UiText { role: "label"; color: Theme.text2; text: wc.clipName; elide: Text.ElideRight; Layout.fillWidth: true }
        IconButton { icon: "chevron-left"; tooltip: "Previous shot"; shortcut: "←"; enabled: wc.clipIndex > 0; onClicked: wc.stepClip(-1) }
        UiText { role: "value"; color: Theme.text2; text: (wc.clipIndex + 1) + " / " + wc.clipCount }
        IconButton { icon: "chevron-right"; tooltip: "Next shot"; shortcut: "→"; enabled: wc.clipIndex < wc.clipCount - 1; onClicked: wc.stepClip(1) }
        IconButton { icon: "close"; tooltip: "Close compare"; shortcut: "Space"; onClicked: wc.closed() }
    }

    Item {
        id: pic
        y: bar.height + Theme.space3
        x: Math.round((parent.width - width) / 2)
        width: Math.min(parent.width, Theme.gradeFrameMaxWidth * 2)
        height: Math.round(width / wc.aspect)
        Rectangle { anchors.fill: parent; radius: Theme.radiusFrame; color: Theme.well }
        GradedFrame {   // B, the whole picture
            anchors.fill: parent
            source: wc.source; lut: wc.lutB && wc.lutB.size > 1 ? wc.lutB : null
            pixelAspect: wc.pixelAspect; matte: Theme.well
            steadyTrack: wc.steadyTrack; holdTrack: wc.holdTrack; steadyTime: wc.steadyTime
        }
        Item {          // A, clipped to the left of the line
            width: Math.round(parent.width * wc.wipe)
            height: parent.height
            clip: true
            GradedFrame {
                width: pic.width; height: pic.height
                source: wc.source; lut: wc.lutA && wc.lutA.size > 1 ? wc.lutA : null
                pixelAspect: wc.pixelAspect; matte: Theme.well
                steadyTrack: wc.steadyTrack; holdTrack: wc.holdTrack; steadyTime: wc.steadyTime
            }
        }
        Rectangle {     // the line and its grip
            x: Math.round(parent.width * wc.wipe) - width / 2
            width: Theme.borderWidth; height: parent.height
            color: Theme.textOnPicture
            Rectangle {
                anchors.centerIn: parent
                width: Theme.knobWidth; height: Theme.knobHeight * 2; radius: Theme.radiusSmall
                color: Theme.knob; border.width: Theme.borderWidth; border.color: Theme.pictureEdge
            }
        }
        Plate { x: Theme.space2; y: Theme.space2; text: wc.letterA + "  " + wc.nameA }
        Plate { anchors.right: parent.right; anchors.rightMargin: Theme.space2; y: Theme.space2; text: wc.letterB + "  " + wc.nameB }
        Rectangle { anchors.fill: parent; radius: Theme.radiusFrame; color: "transparent"
                    border.width: Theme.borderWidth; border.color: Theme.pictureEdge }
        MouseArea {
            anchors.fill: parent
            cursorShape: Qt.SplitHCursor
            preventStealing: true
            onPressed: (m) => wc.wipeMoved(Math.max(0, Math.min(1, m.x / width)))
            onPositionChanged: (m) => wc.wipeMoved(Math.max(0, Math.min(1, m.x / width)))
            onDoubleClicked: wc.wipeMoved(0.5)
        }
    }

    component Plate: Rectangle {
        property alias text: t.text
        width: Math.min(t.implicitWidth + 2 * Theme.space3, pic.width / 2 - Theme.space4); height: t.implicitHeight + Theme.space1
        radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: t; anchors.centerIn: parent; width: parent.width - 2 * Theme.space3; role: "label"
                 color: Theme.textOnPicture; elide: Text.ElideRight; horizontalAlignment: Text.AlignHCenter }
    }
}
