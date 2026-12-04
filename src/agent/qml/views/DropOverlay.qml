/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// Files and folders from the Finder, anywhere on the chat column. Dropping starts ingest at once (chat.drop); dropped
// on the composer zone (the bottom band, from attachTop down) the items become attachments of the next message
// instead (attachRequested). A modifier key was not used for this: during a Finder drag Option already means
// "copy" and its state is not reliably reported to DragEvent.modifiers on macOS, while the pointer position is. While a drag hovers, the
// column dims and an inset target outline grows in, with the item count and what will happen.
// The composer stays usable: the overlay never takes the keyboard.
DropArea {
    id: drop
    objectName: "dropOverlay"
    keys: ["text/uri-list"]
    property int count: 0
    property bool folders: false
    property bool attachMode: false
    property Item attachZone: null               // the composer: dropping on it attaches instead of ingesting
    property bool demoAttach: false              // preview only
    function inAttachZone(y) {
        if (!attachZone) return false
        return y >= attachZone.mapToItem(drop, 0, 0).y
    }
    readonly property real attachTop: attachZone && shown ? attachZone.mapToItem(drop, 0, 0).y : height
    property bool demo: false                    // preview / gallery: show the hovering state without a drag
    readonly property bool shown: containsDrag || demo
    signal attachRequested(var item)

    function nameOf(u) {
        var s = String(u)
        if (s.endsWith("/")) s = s.substring(0, s.length - 1)
        return decodeURIComponent(s.substring(s.lastIndexOf("/") + 1))
    }
    function looksLikeFolder(u) {
        var n = nameOf(u)
        return String(u).endsWith("/") || n.indexOf(".") < 0
    }

    onEntered: function (d) {
        d.accepted = d.hasUrls
        count = d.urls ? d.urls.length : 0
        folders = false
        for (var i = 0; i < count; ++i) if (looksLikeFolder(d.urls[i])) folders = true
        attachMode = inAttachZone(d.y)
    }
    onPositionChanged: function (d) { attachMode = inAttachZone(d.y) }
    onExited: attachMode = false
    onDropped: function (d) {
        if (!d.hasUrls) return
        if (inAttachZone(d.y)) {
            for (var i = 0; i < d.urls.length; ++i)
                attachRequested({ name: nameOf(d.urls[i]), url: String(d.urls[i]), kind: looksLikeFolder(d.urls[i]) ? "folder" : "file" })
        } else if (typeof chat !== "undefined") {
            chat.drop(d.urls)
        }
        d.acceptProposedAction()
        attachMode = false
    }
    onDemoAttachChanged: attachMode = demoAttach

    // ---- the visual (does not take mouse or keyboard)
    Rectangle {
        id: scrim
        anchors.fill: parent
        // near-opaque canvas, so the conversation behind never competes with the target text (QA: Theme.scrim let it
        // show through); fully opaque; the plate and the lit band carry the message
        color: Qt.rgba(Theme.canvas.r, Theme.canvas.g, Theme.canvas.b, 1.0)
        opacity: drop.shown ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: Theme.durationFast; easing.type: Theme.easing } }

        Rectangle {
            id: target
            x: Theme.space5; y: Theme.space5
            width: parent.width - 2 * Theme.space5
            height: drop.attachTop - Theme.space5 - (drop.attachZone ? Theme.space2 : Theme.space5)
            radius: Theme.radiusLarge
            color: "transparent"
            border.width: Theme.focusWidth
            border.color: drop.attachMode ? Theme.hairlineStrong : Theme.focusRing
            scale: drop.shown ? 1 : 0.97
            Behavior on scale { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
            Behavior on border.color { ColorAnimation { duration: Theme.durationFast } }
            // while the composer band is lit, keep saying what the column does
            Row {
                anchors.centerIn: parent
                visible: drop.attachMode
                spacing: Theme.space3
                Icon { anchors.verticalCenter: parent.verticalCenter; name: "drop"; size: Theme.iconSize; color: Theme.text3 }
                UiText { anchors.verticalCenter: parent.verticalCenter; color: Theme.text3
                         text: "Drop above to add to the library" }
            }
        }
        // the composer zone: drop here to attach to the next message
        Rectangle {
            id: attachTarget
            visible: drop.attachZone !== null
            x: Theme.space5; y: drop.attachTop + Theme.space2
            width: parent.width - 2 * Theme.space5
            height: Math.max(0, parent.height - y - Theme.space5)
            radius: Theme.radiusLarge
            color: drop.attachMode ? Theme.panelAlt : Theme.bar
            border.width: Theme.focusWidth
            border.color: drop.attachMode ? Theme.focusRing : Theme.hairlineStrong
            scale: target.scale
            Behavior on border.color { ColorAnimation { duration: Theme.durationFast } }
            Row {
                anchors.centerIn: parent
                spacing: Theme.space3
                Icon { anchors.verticalCenter: parent.verticalCenter; name: "attach"; size: Theme.iconSize
                       color: drop.attachMode ? Theme.focusRing : Theme.text2 }
                UiText { anchors.verticalCenter: parent.verticalCenter
                         text: drop.attachMode ? "Release to attach to your message" : "Drop here to attach to your message"
                         color: drop.attachMode ? Theme.textPrimary : Theme.text2 }
            }
        }
        Rectangle {
            id: plate
            anchors.centerIn: msg
            visible: !drop.attachMode
            width: msg.width + 2 * Theme.space7
            height: msg.implicitHeight + 2 * Theme.space7
            radius: Theme.radiusLarge
            color: Theme.bar
            border.width: Theme.borderWidth
            border.color: Theme.hairlineStrong
            scale: target.scale
        }
        ColumnLayout {
            id: msg
            anchors.horizontalCenter: parent.horizontalCenter
            y: (drop.attachTop - implicitHeight) / 2
            visible: !drop.attachMode
            width: Math.min(parent.width - 2 * Theme.space8 - 2 * Theme.space7, Theme.bubbleMaxWidth / 1.4)
            spacing: Theme.space4
            transform: Translate { y: drop.shown ? 0 : Theme.appearRise * 2
                Behavior on y { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } } }
            Icon { Layout.alignment: Qt.AlignHCenter; name: drop.attachMode ? "attach" : "drop"; size: Theme.iconSizeHuge
                   color: drop.attachMode ? Theme.text2 : Theme.focusRing }
            UiText {
                Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter
                color: Theme.textPrimary; font.pixelSize: Theme.fontSizeLarge; font.weight: Theme.fontWeightBold
                text: drop.attachMode ? "Attach to your message" : "Drop to add to the library"
            }
            UiText {
                Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
                role: "agent"; color: Theme.text2
                text: drop.attachMode
                      ? "The items go with the next message you send."
                      : "The agent starts analysing at once: metadata, thumbnails, shoots, colour and audio. Keep typing while it works."
            }
            UiText {
                Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter
                role: "value"; color: Theme.text2; visible: drop.count > 0
                text: drop.count + (drop.folders ? (drop.count === 1 ? " item, folders included" : " items, folders included")
                                                 : (drop.count === 1 ? " item" : " items"))
            }
        }
    }
}
