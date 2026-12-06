/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// [duet] The pill tab bar of the folded (one-column) chat: Chat, Tasks, Cut, icon above label; the selected tab sits on
// a lighter pill. Tasks carries a dot and the count of what waits for the artist. Cmd+Option+1 / 2 / 3 (Chat menu) choose them.
Item {
    id: tb
    objectName: "tabBar"
    property string tab: "chat"
    property int waiting: 0
    property bool news: false
    signal tabRequested(string name)
    signal filmsRequested()
    // compact: the folded column's tabs sit in the header row (labels only), so the conversation keeps its height
    property bool compact: false
    readonly property int pillH: compact ? Theme.controlHeight : Theme.tabBarHeight
    implicitHeight: pillH + (compact ? 0 : 2 * Theme.space2)
    implicitWidth: compact ? Theme.controlHeight + Theme.space4 + 3 * 64 + 2 * Theme.space2 : 360

    readonly property var tabs: [{ name: "chat", label: "Chat", icon: "sparkle" },
                                 { name: "tasks", label: "Tasks", icon: "list" },
                                 { name: "cut", label: "Cut", icon: "sequence" }]
    IconButton {   // the films (the phone's drawer; on a wide pane it brings the sidebar back)
        objectName: "filmsButton"
        anchors.left: parent.left; anchors.leftMargin: tb.compact ? 0 : Theme.space4
        anchors.verticalCenter: parent.verticalCenter
        icon: "film"; tooltip: "Films"; shortcut: "Cmd+Option+B"
        onClicked: tb.filmsRequested()
    }
    Rectangle {
        anchors.verticalCenter: parent.verticalCenter
        anchors.horizontalCenter: tb.compact ? undefined : parent.horizontalCenter
        anchors.right: tb.compact ? parent.right : undefined
        width: tb.compact ? 3 * 64 + 2 * Theme.space2 : Math.min(parent.width - 2 * (Theme.margin + Theme.controlHeight + Theme.space4), 360)
        height: tb.pillH
        radius: height / 2
        color: Theme.cardSurface
        border.width: Theme.borderWidth
        border.color: Theme.cardBorder
        RowLayout {
            anchors.fill: parent
            anchors.margins: Theme.space2
            spacing: Theme.space2
            Repeater {
                model: tb.tabs
                Rectangle {
                    id: t
                    objectName: "tab_" + modelData.name
                    readonly property bool sel: tb.tab === modelData.name
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    radius: height / 2
                    color: sel ? Theme.rowSelected : ma.pressed ? Theme.controlPressed : ma.containsMouse ? Theme.rowHover : "transparent"
                    activeFocusOnTab: true
                    Accessible.role: Accessible.PageTab
                    Accessible.name: modelData.label + (modelData.name === "tasks" && tb.waiting ? ", " + tb.waiting + " waiting" : "")
                    Accessible.selected: sel
                    Accessible.onPressAction: tb.tabRequested(modelData.name)
                    Keys.onReturnPressed: tb.tabRequested(modelData.name)
                    Keys.onSpacePressed: tb.tabRequested(modelData.name)
                    Column {
                        anchors.centerIn: parent
                        spacing: 0
                        Icon { visible: !tb.compact; name: modelData.icon; anchors.horizontalCenter: parent.horizontalCenter; color: t.sel ? Theme.textPrimary : Theme.text2 }
                        UiText { text: modelData.label; anchors.horizontalCenter: parent.horizontalCenter; color: t.sel ? Theme.textPrimary : Theme.text2
                                 font.weight: t.sel ? Theme.fontWeightMedium : Theme.fontWeightNormal }
                    }
                    Rectangle {
                        visible: modelData.name === "tasks" && (tb.news || tb.waiting > 0)
                        anchors.right: parent.right; anchors.top: parent.top
                        anchors.rightMargin: tb.compact ? Theme.space2 : parent.width * 0.28
                        anchors.topMargin: tb.compact ? (parent.height - height) / 2 : Theme.space2
                        width: Theme.space4; height: width; radius: width / 2
                        color: Theme.newDot
                    }
                    MouseArea { id: ma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: tb.tabRequested(modelData.name) }
                    FocusRing { anchors.fill: parent; target: t; shown: t.activeFocus && Theme.keyboardFocus; targetRadius: height / 2 }
                }
            }
        }
    }
}
