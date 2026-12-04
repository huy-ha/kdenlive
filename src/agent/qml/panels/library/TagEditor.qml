/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as B
import "../.."
import "../../controls"

// Pop-over to tag the selected clips: the library's tags as toggles (on when every selected clip has it; a dash when
// some have it), and a field for a new tag. Changes are applied at once, one tool call per toggle (one undo step each).
B.Popup {
    id: pop
    property var browser
    property var clips: []                   // the clips being tagged
    property var tags: []                    // [{tag, title}]
    property int rev: 0
    signal apply(var add, var remove)
    padding: Theme.space4
    width: Theme.menuWidth + Theme.space7 * 2
    modal: false
    focus: true
    closePolicy: B.Popup.CloseOnEscape | B.Popup.CloseOnPressOutside
    background: Rectangle { color: Theme.bar; radius: Theme.radiusLarge; border.color: Theme.hairlineStrong; border.width: Theme.borderWidth }
    enter: Transition { NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Theme.durationFast; easing.type: Theme.easing } }
    function has(tag) {
        var n = 0
        for (var i = 0; i < clips.length; ++i) if (clips[i].tags.indexOf(tag) >= 0) n++
        return n === 0 ? 0 : n === clips.length ? 2 : 1
    }
    onOpened: field.forceActiveFocus()

    contentItem: ColumnLayout {
        spacing: Theme.space3
        UiText { role: "title"; text: pop.clips.length === 1 ? "Tag " + pop.clips[0].name : "Tag " + pop.clips.length + " clips"; Layout.fillWidth: true }
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: Theme.controlHeight
            radius: Theme.radiusSmall; color: Theme.well
            border.width: Theme.borderWidth; border.color: field.activeFocus ? Theme.accent : Theme.hairline
            TextInput {
                id: field
                anchors { fill: parent; leftMargin: Theme.space3; rightMargin: Theme.space3 }
                verticalAlignment: TextInput.AlignVCenter
                color: Theme.textPrimary
                font.family: Theme.fontFamily; font.pixelSize: Theme.fontSizeLabel
                clip: true
                Keys.onReturnPressed: {
                    var t = text.trim().toLowerCase().replace(/\s+/g, "-")
                    if (t.length) { pop.apply([t], []); text = "" }
                }
                UiText { visible: !parent.text.length; role: "label"; color: Theme.text3; text: "New tag, Return adds"; anchors.verticalCenter: parent.verticalCenter }
            }
        }
        Flow {
            Layout.fillWidth: true
            spacing: Theme.space2
            Repeater {
                model: pop.tags
                FilterChip {
                    required property var modelData
                    readonly property int state3: pop.rev >= 0 ? pop.has(modelData.tag) : 0
                    text: modelData.title + (state3 === 1 ? " –" : "")
                    icon: "tag"
                    checked: state3 === 2
                    onToggled: state3 === 2 ? pop.apply([], [modelData.tag]) : pop.apply([modelData.tag], [])
                }
            }
        }
        UiText { role: "meta"; text: "Tags you add are yours; the agent's tags stay as they are."; Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone }
    }
}
