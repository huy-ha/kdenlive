/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import QtQuick.Dialogs
import ".."
import "../controls"

// The first-run empty state of the conversation: "Drop footage here to start", and what will happen, split into what
// the agent does on its own (technical) and what stays with the artist (creative). "Choose footage" opens a folder
// dialog and hands the folder to chat.drop, exactly like a drop.
Item {
    id: fr
    objectName: "firstRun"
    property bool dropHover: false
    implicitHeight: col.implicitHeight + 2 * Theme.space7

    readonly property var steps: [
        { icon: "ingest", text: "Reads every clip: camera, log format, lens, audio" },
        { icon: "tag", text: "Groups shoots and scenes and tags them (faces, night, anamorphic)" },
        { icon: "setup", text: "Sets up the projects: frame format, colour pipeline, de-squeeze" },
        { icon: "sequence", text: "Builds a string-out per shoot and a neutral base grade" }
    ]

    Rectangle {
        anchors.fill: col
        anchors.margins: -Theme.space6
        radius: Theme.radiusLarge
        color: fr.dropHover ? Theme.panelAlt : "transparent"
        border.width: Theme.borderWidth
        border.color: fr.dropHover ? Theme.focusRing : Theme.hairline
        Behavior on color { ColorAnimation { duration: Theme.durationFast } }
    }

    ColumnLayout {
        id: col
        anchors.centerIn: parent
        width: Math.min(fr.width - 2 * Theme.space7, Theme.bubbleMaxWidth / 1.3)
        spacing: Theme.space4

        Icon { Layout.alignment: Qt.AlignHCenter; name: "drop"; size: Theme.iconSizeHuge; color: Theme.text3 }
        UiText {
            Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter
            color: Theme.textPrimary; font.pixelSize: Theme.fontSizeTitle; font.weight: Theme.fontWeightBold
            text: "Drop footage here to start"
        }
        UiText {
            Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
            role: "agent"; color: Theme.text2
            text: "A folder or a card dump is fine. While you describe what you want to make, the agent:"
        }
        Column {
            Layout.alignment: Qt.AlignHCenter
            Layout.maximumWidth: col.width
            spacing: Theme.space3
            Repeater {
                model: fr.steps
                Row {
                    spacing: Theme.space4
                    Icon { name: modelData.icon; color: Theme.agentMark; anchors.verticalCenter: parent.verticalCenter }
                    UiText { text: modelData.text; color: Theme.textPrimary; wrapMode: Text.Wrap
                             width: Math.min(implicitWidth, col.width - Theme.iconSize - Theme.space4) }
                }
            }
        }
        UiText {
            Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
            color: Theme.text3
            text: "Which shots, their order, pacing and the look stay yours: the agent offers options and makes changes only when you ask, as proposals you can merge or discard."
        }
        Button {
            Layout.alignment: Qt.AlignHCenter
            Layout.topMargin: Theme.space2
            text: "Choose footage…"
            icon: "folder"
            tooltip: "Choose a folder to add to the library"
            onClicked: folderDialog.open()
        }
    }

    FolderDialog {
        id: folderDialog
        title: "Choose footage"
        onAccepted: if (typeof chat !== "undefined") chat.drop([selectedFolder])
    }
}
