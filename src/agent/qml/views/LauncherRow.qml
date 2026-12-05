/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// [instant] The composer's launchers (README 10.1): a quiet row of buttons that open a hands-on card at once, with no
// model call, on the target the editor resolves (Trim: the cut nearest the playhead or the selected clip's nearest
// edge; Colour: the selected clip, else the clip under the playhead; Levels: the selected clips, else the sequence;
// Looks: grade options for the sequence; Library). A launcher that cannot act is dimmed and its tooltip says why.
// The same commands are in the Chat menu (⌥⌘1..5) and in the slash menu ("/trim 3").
// commands: the instant.commands list (the composer fetches it and shares it with the slash menu).
Item {
    id: row
    objectName: "launcherRow"
    property var commands: []
    signal run(string name)
    signal hovered()
    readonly property var launchers: commands.filter(function (c) { return c.launcher })
    implicitHeight: Theme.controlHeightSmall + Theme.space1
    implicitWidth: flow.implicitWidth

    Accessible.role: Accessible.ToolBar
    Accessible.name: "Hands-on controls"

    HoverHandler { onHoveredChanged: if (hovered) row.hovered() }

    Row {
        id: flow
        spacing: Theme.space1
        Repeater {
            model: row.launchers
            Item {
                id: slot
                readonly property bool can: modelData.enabled === true
                implicitWidth: btn.implicitWidth
                implicitHeight: btn.implicitHeight
                width: implicitWidth
                height: implicitHeight
                Button {
                    id: btn
                    objectName: "launcher_" + modelData.name
                    small: true
                    variant: "quiet"
                    icon: modelData.name === "trim" ? "trim" : modelData.name === "colour" ? "color" : modelData.name === "levels" ? "audio"
                        : modelData.name === "looks" ? "grade-options" : modelData.name === "library" ? "library" : "sparkle"
                    iconColor: hovered || pressed ? Theme.textPrimary : Theme.text2
                    text: modelData.label
                    enabled: slot.can
                    tooltip: modelData.description + (modelData.what ? ": " + modelData.what : "")
                    shortcut: modelData.shortcut || ""
                    Accessible.name: "Open " + modelData.label
                    Accessible.description: slot.can ? (modelData.what || modelData.description) : modelData.why
                    onClicked: row.run(modelData.name)
                }
                // a disabled button receives no pointer: the slot shows why it cannot act
                HoverHandler { id: off; enabled: !slot.can }
                Tooltip { text: modelData.why || ""; shown: off.hovered && !slot.can }
            }
        }
    }
}
