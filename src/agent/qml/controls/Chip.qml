/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// A small rounded label: status chips in the header, context and attachment chips in the composer.
Rectangle {
    id: chip
    property alias text: label.text
    property color tint: Theme.chip
    property color textColor: Theme.chipText
    property bool removable: false
    property string icon: ""        // a short glyph, for example "◆" (no icon fonts are bundled)
    signal clicked()
    signal removeClicked()

    implicitHeight: Theme.chipHeight
    implicitWidth: row.implicitWidth + 2 * Theme.spacing
    radius: height / 2
    color: mouse.containsMouse ? Qt.lighter(tint, 1.15) : tint
    Behavior on color { ColorAnimation { duration: Theme.durationFast } }

    Row {
        id: row
        anchors.centerIn: parent
        spacing: Theme.spacingSmall
        Text {
            visible: chip.icon.length > 0
            text: chip.icon
            color: chip.textColor
            font.pixelSize: Theme.fontSizeSmall
            anchors.verticalCenter: parent.verticalCenter
        }
        Text {
            id: label
            color: chip.textColor
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fontSizeSmall
            elide: Text.ElideMiddle
            anchors.verticalCenter: parent.verticalCenter
        }
        Text {
            visible: chip.removable
            text: "×"
            color: chip.textColor
            font.pixelSize: Theme.fontSize
            anchors.verticalCenter: parent.verticalCenter
            MouseArea { anchors.fill: parent; anchors.margins: -4; onClicked: chip.removeClicked() }
        }
    }
    MouseArea {
        id: mouse
        anchors.fill: parent
        hoverEnabled: true
        z: -1
        onClicked: chip.clicked()
    }
}
