/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "Tools.js" as Tools

// The root type of every card (cards/<Kind>Card.qml). The chat sets the properties below; the card puts its content
// inside (default property) and reports its height through implicitHeight, which follows the content.
//   CardFrame { title: "Setup"; ColumnLayout { ... } }
Rectangle {
    id: frame
    // ---- set by the chat (read only for the card)
    property string cardId: ""
    property string kind: ""
    property var payload: ({})
    property string cardState: "live"     // live | pending | running | done | superseded | error | interrupted
    property var ui: ({})                 // this card's persisted UI state (see saveUi)
    property string taskId: ""
    property bool agentBusy: false        // the agent is working (chat.busy)
    // ---- set by the card
    property string title: payload && payload.title ? payload.title : kind
    property string subtitle: payload && payload.subtitle ? payload.subtitle : ""
    property bool showHeader: true
    // true while one of this card's own tool calls is in flight (managed by call())
    readonly property bool pending: _inFlight > 0
    // cards must not offer edits when their state is final
    readonly property bool interactive: cardState === "live" || cardState === "pending" || cardState === "running"
    default property alias content: body.data
    property alias headerExtras: extras.data
    property int _inFlight: 0

    // Call a tool as the user, tagged with this card's task. Returns a promise.
    function call(tool, args) {
        _inFlight++
        var p = Tools.call(chat, tool, args, { taskId: taskId, origin: "qml:" + kind })
        p.then(function () { frame._inFlight-- }, function () { frame._inFlight-- })
        return p
    }
    // Persist UI state (shallow merge); it comes back as `ui` after a restart.
    function saveUi(patch) { chat.setCardUi(cardId, patch) }
    // Tell the agent what the artist did here (a choice, a selection); traced.
    function emitEvent(name, data) { chat.cardEvent(cardId, name, data || ({})) }

    implicitWidth: Theme.cardMaxWidth
    implicitHeight: column.implicitHeight + 2 * Theme.spacingLarge
    radius: Theme.radius
    color: Theme.card
    border.width: Theme.borderWidth
    border.color: Theme.border
    opacity: cardState === "superseded" ? 0.55 : 1
    Behavior on opacity { NumberAnimation { duration: Theme.duration } }

    ColumnLayout {
        id: column
        anchors.fill: parent
        anchors.margins: Theme.spacingLarge
        spacing: Theme.spacing

        RowLayout {
            visible: frame.showHeader
            Layout.fillWidth: true
            spacing: Theme.spacing
            Column {
                Layout.fillWidth: true
                spacing: Theme.spacingTiny
                Text {
                    width: parent.width
                    text: frame.title
                    color: Theme.text
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeLarge
                    font.weight: Theme.fontWeightBold
                    elide: Text.ElideRight
                }
                Text {
                    width: parent.width
                    visible: text.length > 0
                    text: frame.subtitle
                    color: Theme.textSecondary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeSmall
                    wrapMode: Text.Wrap
                }
            }
            Row { id: extras; spacing: Theme.spacingSmall }
            BusyDots { running: frame.pending || frame.cardState === "running"; visible: running }
            Chip {
                visible: frame.cardState !== "live" && frame.cardState !== ""
                text: frame.cardState
                tint: frame.cardState === "error" ? Qt.darker(Theme.danger, 2.2)
                    : frame.cardState === "done" ? Qt.darker(Theme.success, 2.6) : Theme.chip
            }
        }
        Item {
            id: body
            Layout.fillWidth: true
            implicitHeight: childrenRect.height
        }
    }
}
