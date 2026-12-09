/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"

// One cell of the grade-options grid: a log frame through a live LUT (GradedFrame), framed like FrameImage
// (well, 1 px edge, 2 px corners, yellow outline when its row is chosen, focus ring for the keyboard cursor).
//   busy    the LUT is being made (or the option is pending): the log frame is dimmed under a spinner
//   failed  the option could not be made: amber mark, no picture
// Hovering reports `hovered`; the card decides about the loupe. Clicks are reported, never handled here.
Item {
    id: cell
    Accessible.role: Accessible.Cell
    Accessible.name: (cell.badge.length ? cell.badge + ", " : "") + (cell.spoken.length ? cell.spoken : cell.label) + (cell.selected ? ", selected" : "")
    Accessible.selectable: true
    Accessible.selected: cell.selected   // KA-11: VoiceOver says which option is the chosen one
    property url source
    property Item lut: null
    property var holdTrack: null         // the shot's exposure hold (GradedFrame)
    property var steadyTrack: null       // the shot's steady white balance and the frame's source time (GradedFrame)
    property real steadyTime: -1
    property real pixelAspect: 1.0
    property bool selected: false
    property bool cursor: false          // keyboard cursor (drawn as the focus ring)
    property bool busy: false
    property bool failed: false
    property bool dimmed: false
    property string badge: ""
    property string label: ""
    property string spoken: ""           // VoiceOver's name for the cell when it shows no label (the option and the shot)
    property string failText: "Not available"   // what a failed cell says ("" for a neutral placeholder)
    property string note: ""             // previews are not coming (service stalled or failed): said instead of a spinner
    property int fillMode: Image.PreserveAspectFit   // Crop: framed as the sequence shows a shot that fills the frame
    readonly property bool noPreview: (lut === null && !busy || note.length > 0) && !failed && String(source).length > 0
    readonly property bool hovered: hover.hovered
    readonly property bool lutReady: lut !== null && lut.size > 1
    signal clicked()
    signal doubleClicked()

    Rectangle { id: well; anchors.fill: parent; radius: Theme.radiusFrame; color: Theme.well }

    GradedFrame {
        id: frame
        anchors.fill: parent
        anchors.margins: Theme.borderWidth
        visible: !cell.failed && String(cell.source).length > 0
        source: cell.source
        lut: cell.lutReady ? cell.lut : null
        steadyTrack: cell.steadyTrack
        holdTrack: cell.holdTrack
        steadyTime: cell.steadyTime
        pixelAspect: cell.pixelAspect
        fillMode: cell.fillMode
        matte: Theme.well
        opacity: (cell.busy || !cell.lutReady || cell.dimmed) ? Theme.dimmedOpacity : 1
        Behavior on opacity { NumberAnimation { duration: Theme.durationFast * Theme.motionScale; easing.type: Theme.easing } }
    }

    Spinner {
        anchors.centerIn: parent
        visible: !cell.failed && !cell.note.length && String(cell.source).length > 0 && (cell.busy || (cell.lut !== null && !cell.lutReady))
        running: visible
        color: Theme.textOnPicture
    }
    Column {
        anchors.centerIn: parent
        spacing: Theme.space1
        visible: cell.failed || String(cell.source).length === 0
        Icon { anchors.horizontalCenter: parent.horizontalCenter; name: cell.failed && cell.failText.length ? "warning" : "film"
               color: cell.failed && cell.failText.length ? Theme.warn : Theme.text3; size: Theme.iconSize }
        UiText { anchors.horizontalCenter: parent.horizontalCenter; role: "meta"
                 visible: text.length > 0 && cell.height > Theme.iconSizeLarge * 3
                 text: cell.failed ? cell.failText : "No frame yet" }
    }

    Rectangle {
        visible: cell.badge.length > 0
        x: Theme.space1; y: Theme.space1
        width: badgeText.implicitWidth + 2 * Theme.space2; height: badgeText.implicitHeight
        radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: badgeText; anchors.centerIn: parent; role: "meta"; color: Theme.textOnPicture; text: cell.badge }
    }
    Rectangle {
        visible: cell.label.length > 0
        x: Theme.space1; anchors.bottom: parent.bottom; anchors.bottomMargin: Theme.space1
        width: Math.min(labelText.implicitWidth + 2 * Theme.space2, cell.width - 2 * Theme.space1); height: labelText.implicitHeight
        radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: labelText; anchors.fill: parent; anchors.leftMargin: Theme.space2; anchors.rightMargin: Theme.space2
                 role: "meta"; color: Theme.textOnPicture; text: cell.label; elide: Text.ElideRight }
    }
    Rectangle {   // no LUT for this cell (and none coming): say so instead of passing the log picture off as the look
        visible: cell.noPreview
        anchors.centerIn: parent
        width: npText.implicitWidth + 2 * Theme.space3; height: npText.implicitHeight + Theme.space1
        radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: npText; anchors.centerIn: parent; role: "meta"; color: Theme.textOnPicture; text: cell.note.length ? cell.note : "No preview" }
    }

    Rectangle { anchors.fill: parent; radius: Theme.radiusFrame; color: "transparent"
                border.width: Theme.borderWidth; border.color: Theme.pictureEdge }
    Rectangle {   // chosen row: yellow outline outside the edge
        anchors.fill: parent
        anchors.margins: -Theme.selectWidth
        radius: Theme.radiusFrame + Theme.selectWidth
        color: "transparent"
        border.width: Theme.selectWidth
        border.color: Theme.select
        opacity: cell.selected ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.duration * Theme.motionScale; easing.type: Theme.easing } }
    }
    FocusRing { target: well; shown: cell.cursor; targetRadius: Theme.radiusFrame }

    HoverHandler { id: hover }
    TapHandler {
        onTapped: (ev, button) => cell.clicked()
        onDoubleTapped: cell.doubleClicked()
    }
}
