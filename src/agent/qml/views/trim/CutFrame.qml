/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"

// One side of a cut in the trim card: the outgoing shot's last frame or the incoming shot's first frame.
// Double-buffered: the new frame decodes asynchronously in the back image while the last good frame stays on screen;
// the two swap when the new one is ready (latest wins: a newer request replaces one still decoding). A failed load keeps
// the last good frame and shows the amber mark. Pictures follow FrameImage's rules (well, black edge, plates); an accent
// outline marks the side the current mode changes), see DESIGN.md section 8.
Item {
    id: cf
    Accessible.role: Accessible.Graphic
    Accessible.name: cf.badge + ": " + cf.label + " " + cf.timecode
    property string source: ""           // the frame wanted now (file:// URL); "" = none yet
    property real aspect: 16 / 9
    property string badge: ""            // top left: "Out" / "In"
    property string label: ""            // bottom left: clip name (elides first)
    property string timecode: ""         // after the name: source timecode (never elided)
    property bool selected: false        // this side moves in the current mode
    property bool plates: true           // hide the name / timecode plate (e.g. under a busy plate)
    property bool requesting: false      // the card is waiting for a tool to render the frame
    property string placeholder: "No frame yet"
    readonly property bool waiting: requesting || (source.length > 0 && source !== shown)
    readonly property bool failed: _failed === source && source.length > 0
    property string shown: ""            // the frame on screen (last good)
    property string _failed: ""
    property int front: 0
    implicitWidth: Theme.thumbWidth
    implicitHeight: Math.round(width / aspect)

    onSourceChanged: load()
    Component.onCompleted: load()
    function load() {
        if (!source.length || source === shown) return
        var back = front === 0 ? imgB : imgA
        back.source = source
        if (back.status === Image.Ready) swap(back)
    }
    function swap(img) {
        if (String(img.source) !== String(source)) return      // stale: a newer frame was asked for
        front = img === imgA ? 0 : 1
        shown = source
    }

    Rectangle { id: well; anchors.fill: parent; radius: Theme.radiusFrame; color: Theme.well }
    Image {
        id: imgA
        anchors.fill: parent
        asynchronous: true; cache: true; smooth: true
        fillMode: Image.PreserveAspectFit
        sourceSize.width: Math.ceil(cf.width * Screen.devicePixelRatio)
        sourceSize.height: Math.ceil(cf.height * Screen.devicePixelRatio)
        visible: cf.front === 0 && status === Image.Ready
        onStatusChanged: if (status === Image.Ready) cf.swap(imgA); else if (status === Image.Error) cf._failed = String(source)
    }
    Image {
        id: imgB
        anchors.fill: parent
        asynchronous: true; cache: true; smooth: true
        fillMode: Image.PreserveAspectFit
        sourceSize.width: Math.ceil(cf.width * Screen.devicePixelRatio)
        sourceSize.height: Math.ceil(cf.height * Screen.devicePixelRatio)
        visible: cf.front === 1 && status === Image.Ready
        onStatusChanged: if (status === Image.Ready) cf.swap(imgB); else if (status === Image.Error) cf._failed = String(source)
    }
    Column {   // nothing to show yet
        anchors.centerIn: parent
        spacing: Theme.space2
        visible: !cf.shown.length
        Icon { anchors.horizontalCenter: parent.horizontalCenter; name: cf.failed ? "warning" : "film"; size: Theme.iconSizeLarge
               color: cf.failed ? Theme.warn : Theme.text3; visible: !(cf.waiting && !cf.failed) }
        Spinner { anchors.horizontalCenter: parent.horizontalCenter; running: cf.waiting && !cf.failed && !cf.shown.length; color: Theme.text2 }
        UiText { anchors.horizontalCenter: parent.horizontalCenter; role: "meta"
                 text: cf.failed ? "Could not render this frame" : cf.waiting ? "Rendering frame" : cf.placeholder }
    }
    Rectangle { anchors.fill: parent; radius: Theme.radiusFrame; color: "transparent"; border.width: Theme.borderWidth; border.color: Theme.pictureEdge }
    Rectangle {
        visible: cf.badge.length > 0
        x: Theme.space1; y: Theme.space1
        width: badgeText.implicitWidth + 2 * Theme.space2; height: badgeText.implicitHeight
        radius: Theme.radiusFrame; color: Theme.scrimLight
        UiText { id: badgeText; anchors.centerIn: parent; role: "meta"; color: Theme.textOnPicture; text: cf.badge }
    }
    Rectangle {
        visible: cf.plates && (cf.label.length > 0 || cf.timecode.length > 0)
        x: Theme.space1; anchors.bottom: parent.bottom; anchors.bottomMargin: Theme.space1
        readonly property real room: cf.width - 2 * Theme.space1 - Theme.iconSize
        width: Math.min(labelRow.implicitWidth + 2 * Theme.space2, room); height: tcText.implicitHeight
        radius: Theme.radiusFrame; color: Theme.scrimLight
        Row {
            id: labelRow
            x: Theme.space2; spacing: Theme.space2
            UiText { id: labelText; role: "meta"; color: Theme.textOnPicture; text: cf.label; elide: Text.ElideRight
                     visible: text.length > 0
                     width: Math.max(0, Math.min(implicitWidth, parent.parent.room - 2 * Theme.space2 - tcText.implicitWidth - Theme.space2)) }
            UiText { id: tcText; role: "meta"; color: Theme.textOnPicture; text: cf.timecode; font.features: { "tnum": 1 } }
        }
    }
    Rectangle {   // the next frame is on its way (shown only if it takes a moment), or it failed
        visible: cf.shown.length > 0 && ((cf.waiting && slow.ready) || cf.failed)
        anchors { right: parent.right; top: parent.top; margins: Theme.space1 }
        width: Theme.iconSize + Theme.space2; height: width; radius: Theme.radiusFrame; color: Theme.scrimLight
        Spinner { anchors.centerIn: parent; running: parent.visible && !cf.failed; visible: !cf.failed; color: Theme.textOnPicture }
        Icon { anchors.centerIn: parent; visible: cf.failed; name: "warning"; size: Theme.iconSize - 4; color: Theme.warn }
    }
    Timer { id: slow; property bool ready: false; interval: Theme.durationSlow; running: cf.waiting
            onRunningChanged: if (!running) ready = false
            onTriggered: ready = true }
    Rectangle {   // this side moves in the current mode
        anchors.fill: parent; anchors.margins: -Theme.selectWidth
        radius: Theme.radiusFrame + Theme.selectWidth; color: "transparent"
        border.width: Theme.selectWidth; border.color: Theme.accent   // "this side changes", not picture selection (yellow)
        opacity: cf.selected ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
    }
}
