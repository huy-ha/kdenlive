/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// A disclosure triangle with a label: hides secondary controls (three-way wheels, curves, details).
// The triangle rotates in Theme.duration; the caller animates the content height (see DESIGN.md, motion).
FocusScope {
    id: d
    Accessible.role: Accessible.Button
    Accessible.name: d.text + (d.detail.length ? ", " + d.detail : "")
    Accessible.description: d.expanded ? "expanded" : "collapsed"
    Accessible.focusable: true
    Accessible.onPressAction: d.flip()
    property bool expanded: false
    property string text: ""
    property string detail: ""          // tertiary text after the label, for example "neutral" or "3 changed"
    signal toggled(bool expanded)
    activeFocusOnTab: true
    implicitHeight: Theme.rowHeight
    implicitWidth: row.implicitWidth
    opacity: enabled ? 1 : Theme.disabledOpacity
    function flip() { if (!enabled) return; expanded = !expanded; toggled(expanded) }
    Row {
        id: row
        height: parent.height
        spacing: Theme.space2
        Icon {
            name: "chevron-right"
            size: Theme.iconSize - 2
            anchors.verticalCenter: parent.verticalCenter
            color: mouse.containsMouse ? Theme.textPrimary : Theme.text2
            rotation: d.expanded ? 90 : 0
            Behavior on rotation { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
        }
        UiText { text: d.text; anchors.verticalCenter: parent.verticalCenter; enabled: true
                 color: mouse.containsMouse ? Theme.textPrimary : Theme.text2 }
        UiText { text: d.detail; role: "meta"; visible: text.length > 0; anchors.verticalCenter: parent.verticalCenter }
    }
    FocusRing { target: row; shown: d.activeFocus }
    MouseArea { id: mouse; anchors.fill: parent; hoverEnabled: true; onClicked: { d.forceActiveFocus(); d.flip() } }
    Keys.onSpacePressed: flip()
    Keys.onRightPressed: if (!expanded) flip()
    Keys.onLeftPressed: if (expanded) flip()
}
