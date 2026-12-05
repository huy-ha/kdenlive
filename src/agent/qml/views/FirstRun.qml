/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import QtQuick.Dialogs
import QtCore
import ".."
import "../controls"

// The first-run empty state of the conversation: "Drop footage here to start", and what will happen, split into what
// the agent does on its own (technical) and what stays with the artist (creative). "Choose footage" opens a folder
// chooser and hands what was chosen to chat.drop, exactly like a drop. Asked once, here and in plain words: may the
// assistant look at the shots (pictures go to its online model). The answer can be changed later in Settings.
Item {
    id: fr
    objectName: "firstRun"
    property bool dropHover: false
    implicitHeight: col.implicitHeight + 2 * Theme.space7

    readonly property var steps: [
        { icon: "ingest", text: "Watches every shot: picture, lens and sound" },
        { icon: "tag", text: "Sorts them into shoots and scenes and names them by what they show" },
        { icon: "setup", text: "Gets the picture and sound right for your camera and lens" },
        { icon: "sequence", text: "Lays out everything from each shoot in order, with a natural look" }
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
            text: "Drop a card or your footage. While you describe what you want to make, the assistant:"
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
            text: "Which shots, their order, pacing and the look stay yours: the assistant offers options and makes changes only when you ask, as new versions you keep or let go."
        }
        Button {
            objectName: "addFootage"
            Layout.alignment: Qt.AlignHCenter
            Layout.topMargin: Theme.space2
            text: "Add footage…"
            icon: "film"
            onClicked: footageDialog.open()
        }
        // the one question of the first run (rule 9): asked once, then it lives in Settings
        ColumnLayout {
            objectName: "picturesQuestion"
            Layout.fillWidth: true
            Layout.topMargin: Theme.space5
            visible: typeof chat !== "undefined" && chat.picturesAllowed !== undefined && !asked.picturesAsked
            spacing: Theme.space3
            UiText {
                Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
                color: Theme.text2
                text: "May the assistant look at your shots? The pictures it looks at go to its online model; nothing else leaves this Mac. Without them it works from its own notes."
            }
            Row {
                Layout.alignment: Qt.AlignHCenter
                spacing: Theme.space3
                Button { small: true; text: "Yes, let it look"; onClicked: { chat.picturesAllowed = true; asked.picturesAsked = true } }
                Button { small: true; variant: "quiet"; text: "Not now"; onClicked: { chat.picturesAllowed = false; asked.picturesAsked = true } }
            }
        }
    }

    Settings { id: asked; category: "agentFirstRun"; property bool picturesAsked: false }

    FileDialog {
        id: footageDialog
        title: "Add footage"
        fileMode: FileDialog.OpenFiles
        onAccepted: if (typeof chat !== "undefined") chat.drop(selectedFiles)
    }
}
