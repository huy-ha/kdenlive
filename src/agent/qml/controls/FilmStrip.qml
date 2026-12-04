/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// Pictures from a sprite: one image holding 'frames' equally sized frames side by side (pre-extracted at ingest,
// so nothing is decoded on hover). Two modes:
//   "skim"   one cell; the pointer x picks the frame instantly, a red-orange skim line and a timecode plate follow
//            the pointer (library thumbnails). skimmed(fraction) reports the position for the viewer.
//   "strip"  all frames in a row, the strip's width divided evenly (trim, proposal before / after).
//            marker (0..1, or -1) draws the skim line at a fixed position (an edit point, the playhead).
// duration (seconds) and fps turn the skim position into a timecode.
FocusScope {
    id: fs
    property url source
    property int frames: 12
    property string mode: "skim"
    property real aspect: 16 / 9
    property real skimAt: -1                  // force a skim position (screenshots, keyboard)
    property real marker: -1
    property color markerColor: Theme.skimmer
    property real duration: 0
    property real fps: 24
    property bool selected: false
    property string label: ""
    property string badge: ""
    property bool attention: false
    property real restAt: 0.33                // the frame shown when not skimming
    readonly property real position: skimAt >= 0 ? skimAt : (ma.containsMouse ? Math.max(0, Math.min(0.999, ma.mouseX / width)) : -1)
    signal skimmed(real fraction)
    signal clicked(real fraction)
    implicitWidth: Theme.thumbWidth
    implicitHeight: mode === "skim" ? Math.round(width / aspect) : Theme.filmFrameHeight

    function timecode(sec) {
        var f = Math.floor((sec - Math.floor(sec)) * fps), s = Math.floor(sec)
        function two(n) { return (n < 10 ? "0" : "") + n }
        return two(Math.floor(s / 3600)) + ":" + two(Math.floor(s / 60) % 60) + ":" + two(s % 60) + ":" + two(f)
    }
    onPositionChanged: if (position >= 0 && skimAt < 0) skimmed(position)

    Rectangle { anchors.fill: parent; radius: Theme.radiusFrame; color: Theme.well }
    Item {
        id: cell
        visible: fs.mode === "skim"
        anchors.fill: parent
        clip: true
        Image {
            source: fs.mode === "skim" ? fs.source : ""
            asynchronous: true
            cache: true
            height: cell.height
            width: cell.width * fs.frames
            sourceSize.height: Math.ceil(cell.height * Screen.devicePixelRatio)
            fillMode: Image.Stretch
            x: -Math.floor((fs.position < 0 ? fs.restAt : fs.position) * fs.frames) * cell.width
        }
    }
    Image {
        id: strip
        visible: fs.mode === "strip"
        anchors.fill: parent
        source: fs.mode === "strip" ? fs.source : ""
        asynchronous: true
        cache: true
        sourceSize.height: Math.ceil(height * Screen.devicePixelRatio)
        fillMode: Image.Stretch
    }
    Repeater {   // cell dividers in strip mode
        model: fs.mode === "strip" ? fs.frames - 1 : 0
        Rectangle { x: (index + 1) * fs.width / fs.frames; width: Theme.borderWidth; height: fs.height; color: Theme.pictureEdge }
    }
    Rectangle { anchors.fill: parent; radius: Theme.radiusFrame; color: "transparent"; border.width: Theme.borderWidth; border.color: Theme.pictureEdge }
    Rectangle {   // skim line / marker
        readonly property real at: fs.mode === "skim" ? fs.position : (fs.marker >= 0 ? fs.marker : fs.position)
        visible: at >= 0
        x: at * fs.width - width / 2
        width: fs.marker >= 0 && fs.mode === "strip" ? Theme.focusWidth : Theme.skimWidth
        height: fs.height
        color: fs.marker >= 0 && fs.mode === "strip" ? fs.markerColor : Theme.skimmer
    }
    Rectangle {
        visible: fs.mode === "skim" && fs.position >= 0 && fs.duration > 0
        anchors { right: parent.right; bottom: parent.bottom; margins: Theme.space1 }
        width: tc.implicitWidth + 2 * Theme.space2; height: tc.implicitHeight
        radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: tc; anchors.centerIn: parent; role: "meta"; color: Theme.textOnPicture; text: fs.timecode(fs.position * fs.duration) }
    }
    Rectangle {
        visible: fs.badge.length > 0
        x: Theme.space1; y: Theme.space1
        width: bt.implicitWidth + 2 * Theme.space2; height: bt.implicitHeight; radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: bt; anchors.centerIn: parent; role: "meta"; color: Theme.textOnPicture; text: fs.badge }
    }
    Rectangle {
        visible: fs.attention
        anchors { right: parent.right; top: parent.top; margins: Theme.space1 }
        width: Theme.iconSize; height: width; radius: Theme.radiusFrame; color: Theme.scrimLight
        Icon { anchors.centerIn: parent; name: "warning"; size: Theme.iconSize - 4; color: Theme.warn }
    }
    Rectangle {
        anchors.fill: parent; anchors.margins: -Theme.selectWidth
        radius: Theme.radiusFrame + Theme.selectWidth; color: "transparent"
        border.width: Theme.selectWidth; border.color: Theme.select
        opacity: fs.selected ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
    }
    MouseArea { id: ma; anchors.fill: parent; hoverEnabled: true; onClicked: (m) => fs.clicked(Math.max(0, Math.min(1, m.x / width))) }
}
