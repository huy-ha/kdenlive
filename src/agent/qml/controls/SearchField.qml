/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// Search field: magnifier, placeholder, clear button, an optional result count on the right ("3 clips").
// Esc clears, then gives focus back. Emits textEdited on every keystroke (filter live; the list is virtualised).
FocusScope {
    id: sf
    Accessible.role: Accessible.EditableText
    Accessible.name: sf.placeholder
    Accessible.description: sf.resultText
    Accessible.focusable: true
    property alias text: input.text
    property string placeholder: "Search"
    property string resultText: ""
    property string demoState: ""
    signal accepted()
    implicitHeight: Theme.controlHeight
    implicitWidth: Theme.menuWidth
    opacity: enabled ? 1 : Theme.disabledOpacity
    Rectangle {
        id: box
        anchors.fill: parent
        radius: Theme.radiusSmall
        color: Theme.field
        border.width: Theme.borderWidth
        border.color: input.activeFocus || sf.demoState === "focus" ? Theme.accent : mouse.containsMouse ? Theme.hairlineStrong : Theme.hairline
        Behavior on border.color { ColorAnimation { duration: Theme.durationFast } }
    }
    Icon { id: mag; name: "search"; x: Theme.space3; anchors.verticalCenter: parent.verticalCenter; color: Theme.text3 }
    TextInput {
        id: input
        anchors { left: mag.right; leftMargin: Theme.space2; right: tail.left; rightMargin: Theme.space2; verticalCenter: parent.verticalCenter }
        color: Theme.textPrimary
        selectionColor: Theme.accent
        selectedTextColor: Theme.textOnAccent
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeLabel
        clip: true
        focus: true
        activeFocusOnTab: true
        onAccepted: sf.accepted()
        Keys.onEscapePressed: { if (text.length) text = ""; else focus = false }
        UiText { visible: !input.text.length; text: sf.placeholder; color: Theme.text3; anchors.verticalCenter: parent.verticalCenter }
    }
    Row {
        id: tail
        anchors { right: parent.right; rightMargin: Theme.space2; verticalCenter: parent.verticalCenter }
        spacing: Theme.space2
        UiText { visible: sf.resultText.length > 0 && input.text.length > 0; text: sf.resultText; color: Theme.text3; anchors.verticalCenter: parent.verticalCenter }
        Item {
            visible: input.text.length > 0
            width: Theme.iconSize; height: Theme.iconSize
            anchors.verticalCenter: parent.verticalCenter
            Icon { anchors.centerIn: parent; name: "close"; size: Theme.iconSize - 4; color: cm.containsMouse ? Theme.textPrimary : Theme.text3 }
            MouseArea { id: cm; anchors.fill: parent; hoverEnabled: true; onClicked: { input.text = ""; input.forceActiveFocus() } }
        }
    }
    MouseArea { id: mouse; anchors.fill: parent; hoverEnabled: true; z: -1; onClicked: input.forceActiveFocus() }
}
