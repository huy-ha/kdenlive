/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// The column header: library name, the agent's activity on the right, and status chips (frame format, frame rate,
// colour pipeline ...: every key of chat.status except "activity"). Wraps chips to a second line when narrow.
Rectangle {
    id: header
    objectName: "chatHeader"
    property var library: (typeof chat !== "undefined" && chat.library) ? chat.library : ({})
    property var status: (typeof chat !== "undefined" && chat.status) ? chat.status : ({})
    property bool busy: typeof chat !== "undefined" && chat.busy
    property string busyText: typeof chat !== "undefined" ? (chat.busyText || "") : ""
    property bool agentConnected: typeof chat === "undefined" || chat.agentConnected
    // chips in a stable order: known keys first, then the rest as they come
    readonly property var chipKeys: {
        var order = ["format", "fps", "pipeline", "aspect", "audio"]
        var keys = Object.keys(status).filter(function (k) { return k !== "activity" && status[k] !== "" && status[k] !== null })
        keys.sort(function (a, b) {
            var ia = order.indexOf(a), ib = order.indexOf(b)
            return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib)
        })
        return keys
    }

    color: Theme.bar
    implicitHeight: Math.max(Theme.headerHeight, col.implicitHeight + 2 * Theme.space4)

    ColumnLayout {
        id: col
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.leftMargin: Theme.margin
        anchors.rightMargin: Theme.margin
        spacing: Theme.space3

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space4
            Icon { name: "film"; color: Theme.text2; Layout.alignment: Qt.AlignVCenter }
            UiText {
                Layout.fillWidth: true
                role: "title"
                font.pixelSize: Theme.fontSizeHeader
                text: header.library.title ? header.library.title : "Untitled film"
                color: header.library.name ? Theme.textPrimary : Theme.text2
                elide: Text.ElideRight
            }
            // agent activity: dots + what it does; "Agent offline" when no runtime is attached
            Row {
                spacing: Theme.space3
                Layout.alignment: Qt.AlignVCenter
                visible: header.busy || !header.agentConnected
                BusyDots { running: header.busy; visible: header.busy; anchors.verticalCenter: parent.verticalCenter }
                UiText {
                    anchors.verticalCenter: parent.verticalCenter
                    text: header.busy ? (header.busyText || "Working") : "The assistant is resting"
                    color: header.busy ? Theme.agentMark : Theme.text3
                    elide: Text.ElideRight
                    width: Math.min(implicitWidth, header.width * 0.4)
                }
                // offline is actionable: reconnect when the runtime offers it (chat.reconnect), otherwise say what to do
                Button {
                    objectName: "headerReconnect"
                    visible: !header.busy && !header.agentConnected && can
                    anchors.verticalCenter: parent.verticalCenter
                    small: true
                    variant: "quiet"
                    text: "Wake it"
                    readonly property bool can: typeof chat !== "undefined" && typeof chat.reconnect === "function"
                    tooltip: "Try the assistant again; editing works as usual meanwhile"
                    onClicked: chat.reconnect()
                }
            }
        }
        // "Let the assistant see pictures": the built-in agent runs through the artist's Claude Code login, so frames it
        // is shown leave this machine under that account's terms; off = it gets captions and numbers only
        RowLayout {
            Layout.fillWidth: true
            visible: typeof chat !== "undefined" && chat.picturesAllowed !== undefined
            spacing: Theme.space3
            UiText {
                Layout.fillWidth: true
                role: "meta"
                color: Theme.text3
                elide: Text.ElideRight
                text: typeof chat !== "undefined" && !chat.agentConnected && chat.agentProblem ? "The assistant is not available right now; editing works as usual." : ""
            }
            Button {
                objectName: "picturesToggle"
                small: true
                variant: "quiet"
                checkable: true
                checked: typeof chat !== "undefined" && chat.picturesAllowed === true
                text: checked ? "Assistant sees shots" : "Assistant: no pictures"
                tooltip: "Let the assistant look at your shots. Pictures it looks at go to the assistant's online model; "
                         + "nothing else leaves this Mac. Off: it works from captions and numbers only."
                onClicked: chat.picturesAllowed = checked
            }
        }
        Flow {
            Layout.fillWidth: true
            spacing: Theme.space2
            visible: header.chipKeys.length > 0
            Repeater {
                model: header.chipKeys
                Chip {
                    kind: "status"
                    text: String(header.status[modelData])
                    tooltip: ({ format: "Frame shape", fps: "Frame rate", pipeline: "The natural look", aspect: "Frame shape" })[modelData] || modelData
                }
            }
        }
    }
    Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: Theme.borderWidth; color: Theme.edge }
}
