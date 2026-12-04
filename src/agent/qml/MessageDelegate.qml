/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "."
import "controls"
import "controls/Tools.js" as Tools

// One row of the conversation (a delegate of the chat's message model).
Item {
    id: row
    // model roles (see README: id, kind, text, card, payload, state, ui, time, taskId, attachments)
    readonly property string mid: model.id
    readonly property string kind: model.kind
    readonly property string text: model.text || ""
    readonly property string card: model.card || ""
    readonly property var payload: model.payload
    readonly property string mstate: model.state || ""
    readonly property var ui: model.ui
    readonly property string taskId: model.taskId || ""
    readonly property var attachments: model.attachments
    property real contentWidth: ListView.view ? ListView.view.width : 400

    width: contentWidth
    height: loader.item ? loader.item.implicitHeight + Theme.spacing : 0

    Loader {
        id: loader
        x: Theme.margin
        width: row.width - 2 * Theme.margin
        sourceComponent: row.kind === "user" ? userBubble
                       : row.kind === "card" ? cardHost
                       : row.kind === "status" ? statusLine : agentText
    }

    Component {
        id: userBubble
        Item {
            implicitHeight: bubble.height
            Rectangle {
                id: bubble
                anchors.right: parent.right
                width: Math.min(parent.width * 0.85, Theme.bubbleMaxWidth, Math.max(msg.implicitWidth, files.implicitWidth) + 2 * Theme.spacingLarge)
                height: col.implicitHeight + 2 * Theme.spacing
                radius: Theme.radiusLarge
                color: Theme.userBubble
                Column {
                    id: col
                    anchors.fill: parent
                    anchors.margins: Theme.spacing
                    anchors.leftMargin: Theme.spacingLarge
                    anchors.rightMargin: Theme.spacingLarge
                    spacing: Theme.spacingSmall
                    Text {
                        id: msg
                        width: Math.min(implicitWidth, parent.width)
                        visible: row.text.length > 0
                        text: row.text
                        wrapMode: Text.Wrap
                        color: Theme.text
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSize
                        lineHeight: Theme.lineHeight
                    }
                    Flow {
                        id: files
                        width: parent.width
                        spacing: Theme.spacingSmall
                        visible: atts.length > 0
                        property var atts: Tools.obj(row.attachments, [])
                        Repeater {
                            model: files.atts
                            Chip {
                                text: modelData.name || modelData.path || String(modelData)
                                icon: modelData.kind === "folder" ? "▤" : "▣"
                                tint: Qt.darker(Theme.userBubble, 1.3)
                            }
                        }
                    }
                }
            }
        }
    }

    Component {
        id: agentText
        Text {
            // a caret while the text is still streaming in
            text: row.text + (row.mstate === "streaming" ? " ▍" : "")
            textFormat: Text.MarkdownText
            wrapMode: Text.Wrap
            color: Theme.text
            linkColor: Theme.accent
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fontSize
            lineHeight: Theme.lineHeight
            onLinkActivated: function (link) { Qt.openUrlExternally(link) }
        }
    }

    Component {
        id: statusLine
        Row {
            spacing: Theme.spacing
            Rectangle { width: 6; height: 6; radius: 3; color: Theme.textTertiary; anchors.verticalCenter: parent.verticalCenter }
            Text {
                width: row.width - 4 * Theme.margin
                text: row.text
                wrapMode: Text.Wrap
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fontSizeSmall
            }
        }
    }

    Component {
        id: cardHost
        Item {
            id: host
            implicitHeight: (caption.visible ? caption.implicitHeight + Theme.spacingSmall : 0) + (cardLoader.item ? cardLoader.item.implicitHeight : 0)
            Text {
                id: caption
                visible: row.text.length > 0
                width: parent.width
                text: row.text
                wrapMode: Text.Wrap
                color: Theme.text
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fontSize
            }
            Loader {
                id: cardLoader
                y: caption.visible ? caption.implicitHeight + Theme.spacingSmall : 0
                width: Math.min(parent.width, Theme.cardMaxWidth)
                asynchronous: false
                property bool fellBack: false
                source: Qt.resolvedUrl("cards/" + Tools.cardFile(row.card))
                onStatusChanged: {
                    if (status === Loader.Error && !fellBack) {
                        fellBack = true
                        source = Qt.resolvedUrl("cards/PlaceholderCard.qml")
                    }
                }
                onLoaded: {
                    item.width = Qt.binding(function () { return cardLoader.width })
                    item.cardId = row.mid
                    item.kind = row.card
                    item.taskId = Qt.binding(function () { return row.taskId })
                    item.payload = Qt.binding(function () { return Tools.obj(row.payload) })
                    item.cardState = Qt.binding(function () { return row.mstate || "live" })
                    item.ui = Qt.binding(function () { return Tools.obj(row.ui) })
                    item.agentBusy = Qt.binding(function () { return chat.busy })
                }
            }
        }
    }
}
