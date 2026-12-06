/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// [duet] One task in a list: [check]  Title                                   •
//                                     Working · 3 of 8 done · about 4 min left
//                                     ━━━━━━━━━━━━━━━━━━━━━ (while working, when the progress is known)
// Children are indented by depth. Shared by the Tasks view and the child list of a task thread.
Rectangle {
    id: row
    property var task: ({})
    property string statusText: ""
    property string timeText: ""
    signal openRequested()
    signal doneRequested()
    readonly property int depth: task.depth || 0
    readonly property bool isDone: task.status === "done"
    objectName: "taskRow_" + (task.id || "")
    implicitHeight: content.implicitHeight + 2 * Theme.space4
    radius: Theme.radiusLarge
    color: ma.containsMouse ? Theme.rowHover : "transparent"
    activeFocusOnTab: true
    Accessible.role: Accessible.Button
    Accessible.name: (task.title || "") + ", " + statusText + (task.detail ? ", " + task.detail : "") + (task.unread ? ", new" : "")
    Accessible.onPressAction: openRequested()
    Keys.onReturnPressed: openRequested()
    Keys.onSpacePressed: openRequested()

    RowLayout {
        id: content
        anchors.left: parent.left; anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.leftMargin: Theme.space4 + row.depth * Theme.space7
        anchors.rightMargin: Theme.space4
        spacing: Theme.space5
        Rectangle {   // the round-cornered check: marks the task done
            id: check
            Layout.alignment: Qt.AlignTop
            Layout.topMargin: Theme.space1
            width: Theme.iconSizeLarge; height: width
            radius: Theme.radiusLarge
            color: row.isDone ? Theme.statusDone : cm.containsMouse ? Theme.rowSelected : "transparent"
            border.width: Theme.borderWidth + 0.5
            border.color: row.isDone ? Theme.statusDone : Theme.text3
            Icon { anchors.centerIn: parent; name: "check"; visible: row.isDone || cm.containsMouse; color: row.isDone ? Theme.page : Theme.text2 }
            MouseArea { id: cm; anchors.fill: parent; anchors.margins: -Theme.space2; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                        enabled: !row.isDone; onClicked: row.doneRequested() }
            Accessible.role: Accessible.CheckBox
            Accessible.name: "Mark " + (row.task.title || "") + " done"
            Accessible.checked: row.isDone
            Accessible.onPressAction: if (!row.isDone) row.doneRequested()
        }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: Theme.space1
            UiText {
                Layout.fillWidth: true
                role: "body"
                wrapMode: Text.NoWrap
                elide: Text.ElideRight
                text: row.task.title || ""
                color: row.isDone ? Theme.text2 : Theme.textPrimary
                font.weight: Theme.fontWeightMedium
            }
            Row {
                Layout.fillWidth: true
                spacing: Theme.space2
                clip: true
                UiText { text: row.statusText; color: Theme.statusColor(row.task.status) }
                UiText { visible: !!row.task.detail; text: "·"; color: Theme.text3 }
                UiText { visible: !!row.task.detail; text: row.task.detail || ""; color: Theme.text3 }
                UiText { visible: row.timeText.length > 0; text: "· " + row.timeText; color: Theme.text3 }
            }
            ProgressBar {
                Layout.fillWidth: true
                visible: row.task.status === "working" && row.task.progress >= 0
                value: Math.max(0, row.task.progress || 0)
                tone: "agent"
            }
        }
        Rectangle { visible: !!row.task.unread; width: Theme.space4; height: width; radius: width / 2; color: Theme.newDot; Layout.alignment: Qt.AlignVCenter }
        Icon { name: "chevron-right"; color: Theme.text3; Layout.alignment: Qt.AlignVCenter }
    }
    MouseArea {
        id: ma
        anchors.fill: parent
        z: -1
        hoverEnabled: true
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        cursorShape: Qt.PointingHandCursor
        onClicked: (m) => { if (m.button === Qt.RightButton) menu.popup(m.x, m.y); else row.openRequested() }
    }
    Menu {
        id: menu
        items: [{ text: "Open its conversation", act: "open" }, { text: "Mark done", act: "done", enabled: !row.isDone }]
        onTriggered: (i, it) => { if (it.act === "open") row.openRequested(); else row.doneRequested() }
    }
    FocusRing { anchors.fill: parent; target: row; shown: row.activeFocus && Theme.keyboardFocus; targetRadius: Theme.radiusLarge }
}
