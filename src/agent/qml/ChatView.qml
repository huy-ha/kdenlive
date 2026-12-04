/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "."
import "controls"

// The chat column: header (library, status chips, agent activity), library browser, conversation, composer.
// Talks to the application only through the context object "chat" (src/agent/README.md).
Rectangle {
    id: root
    objectName: "chatRoot"
    color: Theme.bg
    implicitWidth: 520
    implicitHeight: 900

    function focusComposer() { composer.focusField() }
    function attach(item) { composer.attach(item) }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // ---- header
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: headerCol.implicitHeight + 2 * Theme.spacing
            color: Theme.surface
            ColumnLayout {
                id: headerCol
                anchors.fill: parent
                anchors.margins: Theme.spacing
                anchors.leftMargin: Theme.margin
                anchors.rightMargin: Theme.margin
                spacing: Theme.spacingSmall
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.spacing
                    Text {
                        Layout.fillWidth: true
                        text: (chat.library && chat.library.name) ? chat.library.name : "New library"
                        color: Theme.text
                        elide: Text.ElideRight
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSizeTitle
                        font.weight: Theme.fontWeightBold
                    }
                    BusyDots { running: chat.busy; visible: chat.busy }
                    Text {
                        visible: chat.busy
                        text: chat.busyText || "Working"
                        color: Theme.agent
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSizeSmall
                    }
                }
                Flow {
                    Layout.fillWidth: true
                    spacing: Theme.spacingSmall
                    visible: chips.count > 0
                    Repeater {
                        id: chips
                        model: Object.keys(chat.status || {}).filter(function (k) { return k !== "activity" && chat.status[k] !== "" })
                        Chip { text: String(chat.status[modelData]) }
                    }
                }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: Theme.borderWidth; color: Theme.separator }
        }

        // ---- library (the browser itself is panels/LibraryPanel.qml when installed)
        Rectangle {
            id: library
            property bool expanded: false
            Layout.fillWidth: true
            Layout.preferredHeight: libraryHead.height + (expanded ? panel.height : 0)
            Behavior on Layout.preferredHeight { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
            clip: true
            color: Theme.bg
            Item {
                id: libraryHead
                width: parent.width
                height: Theme.controlHeightLarge
                Row {
                    anchors.verticalCenter: parent.verticalCenter
                    x: Theme.margin
                    spacing: Theme.spacing
                    Text {
                        text: library.expanded ? "▾" : "▸"
                        color: Theme.textSecondary
                        font.pixelSize: Theme.fontSize
                    }
                    Text {
                        text: "Library"
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSizeSmall
                        font.weight: Theme.fontWeightBold
                        font.capitalization: Font.AllUppercase
                    }
                    Text {
                        text: root.librarySummary()
                        color: Theme.textTertiary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSizeSmall
                    }
                }
                MouseArea { anchors.fill: parent; onClicked: library.expanded = !library.expanded }
            }
            Loader {
                id: panel
                y: libraryHead.height
                width: parent.width
                height: item ? Math.min(item.implicitHeight, root.height * 0.45) : 60
                active: library.expanded
                source: Qt.resolvedUrl("panels/LibraryPanel.qml")
                onStatusChanged: if (status === Loader.Error) sourceComponent = noLibrary
            }
            Component {
                id: noLibrary
                Text {
                    text: "The library browser is not installed in this build."
                    leftPadding: Theme.margin
                    color: Theme.textTertiary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: Theme.borderWidth; color: Theme.separator }
        }

        // ---- conversation
        ListView {
            id: list
            objectName: "messageList"
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            model: chat.messages
            spacing: Theme.spacing
            cacheBuffer: 1200
            boundsBehavior: Flickable.StopAtBounds
            header: Item { height: Theme.spacingLarge; width: 1 }
            footer: Item { height: Theme.spacingLarge; width: 1 }
            delegate: MessageDelegate {}
            // stick to the newest message unless the artist scrolled up
            property bool stick: true
            onMovementEnded: stick = atYEnd
            onContentHeightChanged: if (stick) Qt.callLater(positionViewAtEnd)
            onCountChanged: if (stick) Qt.callLater(positionViewAtEnd)
            Component.onCompleted: positionViewAtEnd()

            Column {
                anchors.centerIn: parent
                width: parent.width - 4 * Theme.margin
                visible: list.count === 0
                spacing: Theme.spacing
                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    text: "Drop footage here"
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeTitle
                }
                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    text: "The agent analyses and organises it and sets up the project while you describe what you want to make."
                    color: Theme.textTertiary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSize
                }
            }
        }

        Composer {
            id: composer
            Layout.fillWidth: true
            onSent: list.stick = true
        }
    }

    // ---- files and folders from the Finder, anywhere on the column: ingest starts at once (Option: attach instead)
    DropArea {
        id: drop
        anchors.fill: parent
        keys: ["text/uri-list"]
        onEntered: function (d) { d.accepted = d.hasUrls }
        onDropped: function (d) {
            if (!d.hasUrls)
                return
            if (d.modifiers & Qt.AltModifier) {
                for (var i = 0; i < d.urls.length; ++i) {
                    var u = String(d.urls[i])
                    composer.attach({ name: decodeURIComponent(u.substring(u.lastIndexOf("/") + 1)), url: u, kind: "file" })
                }
            } else {
                chat.drop(d.urls)
            }
            d.acceptProposedAction()
        }
    }
    Rectangle {
        anchors.fill: parent
        visible: drop.containsDrag
        color: Theme.scrim
        border.width: 2
        border.color: Theme.accent
        radius: Theme.radius
        Text {
            anchors.centerIn: parent
            text: "Drop to add to the library"
            color: Theme.text
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fontSizeTitle
        }
    }

    function librarySummary() {
        var s = chat.library ? chat.library.summary : null
        if (!s) return ""
        var parts = []
        if (s.clips !== undefined) parts.push(s.clips + " clips")
        if (s.shoots !== undefined) parts.push(s.shoots + " shoots")
        if (s.duration) parts.push(s.duration)
        return parts.join(" · ")
    }
}
