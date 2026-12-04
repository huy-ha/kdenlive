/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."
import "../../controls"

// A toggleable tag filter chip: [icon] Title count. On = selected grey fill, primary text and a check, like a selected
// segment (a state, not an action, so no accent). controls/Chip's "selected" only lightens the fill, which is too weak
// to read as "this filter is on"; this is the library's own variant. Space / Return toggle; focus ring.
Item {
    id: fc
    property string text: ""
    property string icon: "tag"
    property int count: 0
    property bool checked: false
    property bool warn: false
    signal toggled()
    activeFocusOnTab: true
    implicitHeight: Theme.chipHeight
    implicitWidth: row.implicitWidth + 2 * Theme.space3
    Rectangle {
        anchors.fill: parent
        radius: height / 2
        color: ma.pressed ? Theme.controlPressed : fc.checked ? Theme.controlSelected : ma.containsMouse ? Theme.controlHover : Theme.control
        border.width: fc.checked ? Theme.borderWidth : 0
        border.color: Theme.knobOff
        Behavior on color { ColorAnimation { duration: Theme.durationFast; easing.type: Theme.easing } }
    }
    Row {
        id: row
        x: Theme.space3
        anchors.verticalCenter: parent.verticalCenter
        spacing: Theme.space2
        Icon { name: fc.checked ? "check" : fc.icon; size: Theme.iconSize - 2; anchors.verticalCenter: parent.verticalCenter
               color: fc.warn ? Theme.warn : fc.checked ? Theme.textPrimary : Theme.text2 }
        UiText { text: fc.text; anchors.verticalCenter: parent.verticalCenter; color: fc.checked ? Theme.textPrimary : Theme.text2 }
        UiText { text: fc.count; role: "meta"; anchors.verticalCenter: parent.verticalCenter; visible: fc.count > 0 }
    }
    FocusRing { target: fc; shown: fc.activeFocus; targetRadius: fc.height / 2 }
    MouseArea { id: ma; anchors.fill: parent; hoverEnabled: true; onClicked: fc.toggled() }
    Keys.onSpacePressed: fc.toggled()
    Keys.onReturnPressed: fc.toggled()
}
