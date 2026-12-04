/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// One line of the agent's tool activity: compact, monospaced, dim; a status mark, the tool name, a short argument
// summary, the duration, and a link to the card it produced (click -> linkActivated(cardId)).
//   ToolLine { tool: "grade.options"; args: "scene 3, 4 looks"; status: "ok"; ms: 840; cardId: "c12"; cardTitle: "Grade options" }
Item {
    id: tl
    property string tool: ""
    property string args: ""
    property string status: "running"        // running | ok | error
    property int ms: -1
    property string cardId: ""
    property string cardTitle: ""
    property string cardKind: ""
    signal linkActivated(string cardId)
    implicitHeight: Theme.rowHeight - Theme.space1
    implicitWidth: row.implicitWidth
    Row {
        id: row
        height: parent.height
        spacing: Theme.space3
        Item {
            width: Theme.iconSize; height: parent.height
            Spinner { anchors.centerIn: parent; running: tl.status === "running"; size: Theme.spinnerSize - 4; color: Theme.agentMark }
            Icon { anchors.centerIn: parent; visible: tl.status !== "running"; size: Theme.iconSize - 4
                   name: tl.status === "error" ? "close" : "check"; color: tl.status === "error" ? Theme.danger : Theme.agentMark }
        }
        UiText { role: "mono"; text: tl.tool; color: Theme.text2; anchors.verticalCenter: parent.verticalCenter }
        UiText { role: "mono"; text: tl.args; color: Theme.text3; visible: text.length > 0; anchors.verticalCenter: parent.verticalCenter
                 width: Math.min(implicitWidth, Math.max(0, tl.width - x - linkRow.implicitWidth - msText.implicitWidth - 3 * Theme.space3)) }
        UiText { id: msText; role: "mono"; color: Theme.text3; visible: tl.ms >= 0; anchors.verticalCenter: parent.verticalCenter
                 text: tl.ms < 1000 ? tl.ms + " ms" : (tl.ms / 1000).toFixed(1) + " s" }
        Row {
            id: linkRow
            visible: tl.cardId.length > 0
            spacing: Theme.space1
            anchors.verticalCenter: parent.verticalCenter
            Icon { name: tl.cardKind.length ? tl.cardKind : "chevron-right"; size: Theme.iconSize - 3; anchors.verticalCenter: parent.verticalCenter
                   color: lm.containsMouse ? Theme.textPrimary : Theme.text2 }
            UiText { role: "mono"; text: tl.cardTitle; font.underline: lm.containsMouse; anchors.verticalCenter: parent.verticalCenter
                     color: lm.containsMouse ? Theme.textPrimary : Theme.text2 }
        }
    }
    MouseArea { id: lm; x: linkRow.x; width: linkRow.width; height: tl.height; visible: linkRow.visible; hoverEnabled: true
                cursorShape: Qt.PointingHandCursor; onClicked: tl.linkActivated(tl.cardId) }
}
