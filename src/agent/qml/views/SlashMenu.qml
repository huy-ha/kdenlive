/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// [instant] The slash menu (README 10.2): typing "/" at the start of the composer lists the commands, filtered as the
// artist types ("/tr" -> Trim); Up / Down move, Return runs the highlighted one locally (no model), Right (at the end
// of the text) completes it,
// Escape closes the menu. Arguments where they are obvious: "/trim 3" = the cut after clip 3, "/colour last".
// The keyboard stays in the composer's field: the composer forwards the keys (move, accept, complete).
Rectangle {
    id: menu
    objectName: "slashMenu"
    property var commands: []
    property string query: ""          // the command word typed so far (without "/")
    property string arg: ""            // what follows it
    property int currentIndex: 0
    signal chosen(var command)
    signal pointerChosen(var command)

    readonly property var aliases: ({ color: "colour", wb: "colour", grade: "colour", audio: "levels", level: "levels", options: "looks", cancel: "stop" })
    readonly property var matches: {
        var q = query.toLowerCase()
        var target = aliases[q] || ""
        return commands.filter(function (c) {
            return q.length === 0 || c.name.indexOf(q) === 0 || c.name === target || c.label.toLowerCase().indexOf(q) === 0
        })
    }
    readonly property var current: matches.length ? matches[Math.min(currentIndex, matches.length - 1)] : null
    function move(step) { if (matches.length) currentIndex = (Math.min(currentIndex, matches.length - 1) + step + matches.length) % matches.length }
    onQueryChanged: currentIndex = 0

    color: Theme.bar
    radius: Theme.radiusLarge
    border.width: Theme.borderWidth
    border.color: Theme.hairlineStrong
    implicitHeight: col.implicitHeight + 2 * Theme.space2
    Accessible.role: Accessible.PopupMenu
    Accessible.name: "Commands"

    ColumnLayout {
        id: col
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: Theme.space2
        spacing: 0
        Repeater {
            model: menu.matches
            Rectangle {
                id: item
                readonly property bool highlighted: index === Math.min(menu.currentIndex, menu.matches.length - 1)
                objectName: "slash_" + modelData.name
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.rowHeight + Theme.space2
                radius: Theme.radiusSmall
                color: highlighted ? Theme.accentSoft : ma.containsMouse ? Theme.controlHover : "transparent"
                Accessible.role: Accessible.MenuItem
                Accessible.name: modelData.label
                Accessible.description: modelData.enabled ? modelData.description : modelData.why
                Accessible.selected: highlighted
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: Theme.space4
                    anchors.rightMargin: Theme.space4
                    spacing: Theme.space4
                    UiText {
                        text: modelData.hint
                        role: "mono"
                        color: modelData.enabled ? Theme.textPrimary : Theme.textDisabled
                        Layout.preferredWidth: Math.max(implicitWidth, 150)
                    }
                    UiText {
                        Layout.fillWidth: true
                        role: "meta"
                        elide: Text.ElideRight
                        color: modelData.enabled ? Theme.text2 : Theme.text3
                        text: modelData.enabled ? (modelData.what ? modelData.what : modelData.description) : modelData.why
                    }
                    UiText { text: modelData.shortcut || ""; role: "meta"; color: Theme.text3; visible: text.length > 0 }
                }
                MouseArea {
                    id: ma
                    anchors.fill: parent
                    hoverEnabled: true
                    onEntered: menu.currentIndex = index
                    onClicked: menu.pointerChosen(modelData)
                }
            }
        }
        UiText {
            visible: menu.matches.length === 0
            Layout.fillWidth: true
            Layout.margins: Theme.space4
            role: "meta"
            color: Theme.text3
            text: "No command \"/" + menu.query + "\": Return sends it as a message"
        }
        UiText {
            visible: menu.matches.length > 0
            Layout.fillWidth: true
            Layout.leftMargin: Theme.space4
            Layout.topMargin: Theme.space2
            Layout.bottomMargin: Theme.space1
            role: "meta"
            color: Theme.text3
            text: "↩ run  ·  → complete  ·  esc close"
        }
    }
}
