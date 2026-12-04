/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// The focus ring: a 2 px accent outline 2 px outside its target. FocusRing { target: someItem; shown: x.activeFocus }
Rectangle {
    property Item target: parent
    property bool shown: false
    property real targetRadius: Theme.radiusSmall
    x: target ? target.x - Theme.focusGap - Theme.focusWidth : 0
    y: target ? target.y - Theme.focusGap - Theme.focusWidth : 0
    width: target ? target.width + 2 * (Theme.focusGap + Theme.focusWidth) : 0
    height: target ? target.height + 2 * (Theme.focusGap + Theme.focusWidth) : 0
    radius: targetRadius + Theme.focusGap + Theme.focusWidth
    color: "transparent"
    border.width: Theme.focusWidth
    border.color: Theme.focusRing
    visible: shown && Theme.keyboardFocus
    z: 10
}
