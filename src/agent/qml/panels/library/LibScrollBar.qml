/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Controls.Basic as B
import "../.."

// A thin overlay scroll bar in the manner of macOS: hidden at rest, shown while scrolling or hovered, never takes space.
B.ScrollBar {
    id: sb
    policy: B.ScrollBar.AsNeeded
    implicitWidth: Theme.space3 + Theme.space1
    padding: Theme.space1
    minimumSize: 0.08
    contentItem: Rectangle {
        implicitWidth: Theme.space2
        radius: width / 2
        color: sb.pressed ? Theme.knob : Theme.knobOff
        opacity: sb.active || sb.hovered ? 0.9 : 0
        Behavior on opacity { NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
    }
    background: Item {}
}
