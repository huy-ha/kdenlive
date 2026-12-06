/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "../.."
import "../../controls"

// The one-line refine prompt that opens under an option row ("warmer, softer blacks").
// Return sends, Escape closes. The design system has no plain text field yet: this one follows SearchField's look
// (well fill, hairline edge, accent focus ring) and is kept here until a shared TextField exists.
FocusScope {
    id: rf
    property string letter: ""
    property string placeholder: "Describe the change, e.g. warmer, softer blacks"
    property alias text: input.text
    property bool busy: false
    signal submitted(string text)
    signal cancelled()
    implicitHeight: Theme.controlHeight
    function open() { input.text = ""; input.forceActiveFocus() }

    RowLayout {
        anchors.fill: parent
        spacing: Theme.space3
        Icon { name: "refine"; color: Theme.text2; size: Theme.iconSize; Layout.alignment: Qt.AlignVCenter }
        UiText { role: "label"; color: Theme.text2; text: "Refine " + rf.letter; Layout.alignment: Qt.AlignVCenter }
        Rectangle {
            id: field
            Layout.fillWidth: true
            Layout.preferredHeight: Theme.controlHeight
            radius: Theme.radiusSmall
            color: Theme.field
            border.width: Theme.borderWidth
            border.color: input.activeFocus ? Theme.accent : Theme.hairlineStrong
            TextInput {
                id: input
                anchors.fill: parent
                anchors.leftMargin: Theme.space4
                anchors.rightMargin: Theme.space4
                verticalAlignment: TextInput.AlignVCenter
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fontSizeLabel
                color: Theme.textPrimary
                selectionColor: Theme.accentSoft
                selectedTextColor: Theme.textPrimary
                clip: true
                focus: true
                Keys.onReturnPressed: if (text.trim().length) rf.submitted(text.trim())
                Keys.onEnterPressed: if (text.trim().length) rf.submitted(text.trim())
                Keys.onEscapePressed: rf.cancelled()
            }
            UiText {
                anchors.fill: input
                verticalAlignment: Text.AlignVCenter
                role: "label"; color: Theme.text3
                text: rf.placeholder
                elide: Text.ElideRight
                visible: input.text.length === 0
            }
        }
        Button { text: "Refine"; small: false; primary: true; busy: rf.busy; enabled: input.text.trim().length > 0 && !rf.busy
                 tooltip: "Ask for a new option from " + rf.letter; shortcut: "↩"
                 onClicked: rf.submitted(input.text.trim()) }
        IconButton { icon: "close"; tooltip: "Close"; shortcut: "Esc"; onClicked: rf.cancelled() }
    }
    // a sibling of the layout, so field.x / field.y are in this item's coordinates (the layout fills it)
    FocusRing { target: field; shown: input.activeFocus }
}
