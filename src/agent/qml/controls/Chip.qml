/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// A small rounded label. kind:
//   "status"  header chips (frame format, rate, colour pipeline); neutral
//   "tag"     agent tags on clips; a small dot in dotColor (warn for "needs attention")
//   "context" what a request applies to (composer "Applies to" row); icon + removable
//   "attach"  an attachment in the composer; icon + removable
// Foundation contract: text, icon, tint, textColor, removable, clicked(), removeClicked().
// icon is an Icons.js name; a one-character string is drawn as text for old callers.
FocusScope {
    id: chip
    Accessible.role: Accessible.Button
    Accessible.name: chip.text.length ? chip.text : chip.tooltip
    Accessible.description: chip.tooltip
    Accessible.focusable: true
    Accessible.onPressAction: chip.clicked()
    property string text: ""
    property string kind: "status"
    property string icon: ""
    property color tint: Theme.control
    property color textColor: Theme.textPrimary
    property color dotColor: "transparent"
    property bool removable: false
    property bool selected: false
    property string tooltip: ""
    property string demoState: ""
    signal clicked()
    signal removeClicked()
    activeFocusOnTab: kind === "context" || kind === "attach"
    implicitHeight: Theme.chipHeight
    implicitWidth: Math.min(row.implicitWidth + 2 * Theme.space3, Theme.menuWidth)
    opacity: enabled ? 1 : Theme.disabledOpacity

    Rectangle {
        id: bg
        anchors.fill: parent
        radius: height / 2
        color: mouse.pressed ? Theme.controlPressed : (mouse.containsMouse || chip.selected || chip.demoState === "hover") ? Theme.controlHover : chip.tint
        border.width: chip.kind === "status" ? Theme.borderWidth : 0
        border.color: Theme.hairlineStrong
        Behavior on color { ColorAnimation { duration: Theme.durationFast; easing.type: Theme.easing } }
    }
    Row {
        id: row
        anchors.verticalCenter: parent.verticalCenter
        x: Theme.space3
        spacing: Theme.space2
        Rectangle { visible: chip.dotColor.a > 0; width: Theme.space3; height: width; radius: width / 2; color: chip.dotColor
                    anchors.verticalCenter: parent.verticalCenter }
        Icon { visible: chip.icon.length > 1; name: chip.icon; size: Theme.iconSize - 2; color: chip.textColor; anchors.verticalCenter: parent.verticalCenter }
        UiText { visible: chip.icon.length === 1; text: chip.icon; color: chip.textColor; anchors.verticalCenter: parent.verticalCenter }
        UiText {
            text: chip.text; color: chip.textColor; enabled: true
            elide: Text.ElideMiddle
            width: Math.min(implicitWidth, Theme.menuWidth - 2 * Theme.space6)
            font.features: { "tnum": 1 }
            anchors.verticalCenter: parent.verticalCenter
        }
        Item {
            visible: chip.removable
            width: Theme.iconSize; height: Theme.iconSize
            anchors.verticalCenter: parent.verticalCenter
            Icon { anchors.centerIn: parent; name: "close"; size: Theme.iconSize - 4; color: xm.containsMouse ? Theme.textPrimary : Theme.text3 }
            MouseArea { id: xm; anchors.fill: parent; anchors.margins: -Theme.space1; hoverEnabled: true; onClicked: chip.removeClicked() }
        }
    }
    MouseArea { id: mouse; anchors.fill: parent; hoverEnabled: true; z: -1; onClicked: chip.clicked() }
    FocusRing { target: bg; shown: chip.activeFocus || chip.demoState === "focus"; targetRadius: bg.radius }
    Tooltip { text: chip.tooltip; shown: mouse.containsMouse }
    Keys.onSpacePressed: clicked()
    Keys.onDeletePressed: if (removable) removeClicked()
    Keys.onBackPressed: if (removable) removeClicked()
}
