/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// Push button in the house style. primary: filled accent; otherwise a quiet outlined button.
Rectangle {
    id: button
    property alias text: label.text
    property bool primary: false
    property bool destructive: false
    property bool busy: false
    signal clicked()

    implicitHeight: Theme.controlHeight
    implicitWidth: Math.max(Theme.controlHeight * 2, label.implicitWidth + 2 * Theme.spacingLarge)
    radius: Theme.radiusSmall
    opacity: enabled ? 1 : 0.4
    color: primary ? (mouse.pressed ? Qt.darker(Theme.accent, 1.2) : Theme.accent)
                   : (mouse.pressed ? Theme.separator : (mouse.containsMouse ? Theme.cardRaised : "transparent"))
    border.width: primary ? 0 : Theme.borderWidth
    border.color: Theme.border
    Behavior on color { ColorAnimation { duration: Theme.durationFast } }

    Text {
        id: label
        anchors.centerIn: parent
        color: button.primary ? Theme.textOnAccent : (button.destructive ? Theme.danger : Theme.text)
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSize
        font.weight: Theme.fontWeightMedium
        opacity: button.busy ? 0.3 : 1
    }
    BusyDots { anchors.centerIn: parent; running: button.busy; visible: button.busy; color: label.color }
    MouseArea {
        id: mouse
        anchors.fill: parent
        hoverEnabled: true
        enabled: button.enabled && !button.busy
        cursorShape: Qt.PointingHandCursor
        onClicked: button.clicked()
    }
}
