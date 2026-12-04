/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import ".."

// A compact inspector row: [key] [value] [trailing controls]. by: "agent" marks a value the agent set (small teal dot),
// "user" one you overrode (accent dot); tone "warn" / "danger" colours the value for QC problems.
Item {
    id: kv
    property string key: ""
    property string value: ""
    property string by: ""
    property string tone: ""
    property int keyWidth: Theme.labelWidth
    default property alias trailing: tail.data
    implicitHeight: Theme.rowHeight
    implicitWidth: keyWidth + valueText.implicitWidth + tail.implicitWidth + 2 * Theme.space4
    UiText { id: k; width: kv.keyWidth; height: parent.height; text: kv.key; horizontalAlignment: Text.AlignRight; rightPadding: Theme.space4 }
    Rectangle {
        visible: kv.by.length > 0
        x: kv.keyWidth; anchors.verticalCenter: parent.verticalCenter
        width: Theme.space2; height: width; radius: width / 2
        color: kv.by === "user" ? Theme.userMark : Theme.agentMark
    }
    UiText {
        id: valueText
        anchors { left: k.right; leftMargin: Theme.space4; right: tail.left; rightMargin: Theme.space2 }
        height: parent.height
        role: "value"
        text: kv.value
        color: kv.tone === "warn" ? Theme.warn : kv.tone === "danger" ? Theme.danger : Theme.textPrimary
    }
    Row { id: tail; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; spacing: Theme.space2 }
}
