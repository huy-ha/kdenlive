/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// [duet] The films sidebar (DESIGN.md D3), the desktop form of the phone's drawer:
//   [toggle]  Dailies (serif)  [search]
//   Chat · Tasks · Cut            the three rooms, with the count of what waits under Tasks
//   Everything                    every film: what needs you anywhere, what finished anywhere
//    └ Film A          •          a film, its one-line state, a dot when something new happened there
//       └ Shoot 1                 its shoots, indented
//   + New film
// Choosing a film shows its tasks (chat.board.selectFilm); a film that is not the one in the cut room OFFERS to open
// it there (openRequested): the film in the room only switches by the artist's own act.
Rectangle {
    id: bar
    objectName: "filmsSidebar"
    color: Theme.sidebar
    property var board: typeof chat !== "undefined" && chat && chat.board ? chat.board : null
    property string tab: "chat"
    signal tabRequested(string name)
    signal collapseRequested()
    signal openRequested(string film, string title)
    signal newFilmRequested()
    signal searchRequested()

    readonly property var films: board ? board.films : []
    readonly property var counts: board ? board.counts : ({})
    readonly property int waiting: (counts.needsYou || 0) + (counts.ready || 0)

    component Row_: Rectangle {
        id: r
        property string icon: ""
        property string title: ""
        property string line: ""
        property int depth: 0
        property bool selected: false
        property bool dot: false
        property int count: 0
        property bool open: false
        property bool elbow: depth > 0
        signal activated()
        signal menu(real x, real y)
        Layout.fillWidth: true
        implicitHeight: Math.max(Theme.sidebarRowHeight, col.implicitHeight + 2 * Theme.space2)
        radius: Theme.radiusLarge
        color: selected ? Theme.rowSelected : ma.containsMouse ? Theme.rowHover : "transparent"
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: title + (line.length ? ", " + line : "") + (dot ? ", something new" : "") + (open ? ", open in the cut room" : "")
        Accessible.onPressAction: activated()
        Keys.onReturnPressed: activated()
        Keys.onSpacePressed: activated()
        Rectangle {   // the thin elbow line of a child row
            visible: r.elbow
            x: Theme.space5 + (r.depth - 1) * Theme.space6 + Theme.iconSize / 2
            y: -Theme.space2; width: Theme.borderWidth; height: r.height / 2 + Theme.space2
            color: Theme.hairlineStrong
        }
        Rectangle {
            visible: r.elbow
            x: Theme.space5 + (r.depth - 1) * Theme.space6 + Theme.iconSize / 2
            y: r.height / 2; height: Theme.borderWidth; width: Theme.space4
            color: Theme.hairlineStrong
        }
        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: Theme.space4 + r.depth * Theme.space6
            anchors.rightMargin: Theme.space4
            spacing: Theme.space4
            Icon { name: r.icon; visible: r.icon.length > 0; color: r.selected ? Theme.textPrimary : Theme.text2; Layout.alignment: Qt.AlignVCenter }
            ColumnLayout {
                id: col
                Layout.fillWidth: true
                spacing: 0
                UiText { Layout.fillWidth: true; role: "body"; wrapMode: Text.NoWrap; elide: Text.ElideRight; text: r.title
                         font.weight: r.selected || r.open ? Theme.fontWeightMedium : Theme.fontWeightNormal }
                UiText { Layout.fillWidth: true; visible: r.line.length > 0; text: r.line; color: Theme.text3; elide: Text.ElideRight }
            }
            UiText { visible: r.count > 0; text: String(r.count); color: Theme.text2; Layout.alignment: Qt.AlignVCenter }
            Rectangle { visible: r.dot; width: Theme.space4; height: width; radius: width / 2; color: Theme.newDot; Layout.alignment: Qt.AlignVCenter }
        }
        MouseArea {
            id: ma
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            cursorShape: Qt.PointingHandCursor
            onClicked: (m) => { if (m.button === Qt.RightButton) r.menu(m.x, m.y); else r.activated() }
        }
        FocusRing { anchors.fill: parent; target: r; shown: r.activeFocus && Theme.keyboardFocus; targetRadius: Theme.radiusLarge }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: Theme.space4
        spacing: Theme.space2

        RowLayout {
            Layout.fillWidth: true
            Layout.bottomMargin: Theme.space4
            spacing: Theme.space2
            IconButton { objectName: "sidebarToggle"; icon: "list"; tooltip: "Hide the sidebar"; shortcut: "Cmd+Option+B"; onClicked: bar.collapseRequested() }
            Text {
                Layout.fillWidth: true
                text: Theme.productName
                color: Theme.textPrimary
                font.family: Theme.displayFamily
                font.pixelSize: Theme.fontSizeDisplay
                elide: Text.ElideRight
                Accessible.role: Accessible.Heading
                Accessible.name: text
            }
            IconButton { icon: "search"; tooltip: "Find in the conversation"; onClicked: bar.searchRequested() }
        }

        // ---- the three rooms
        Row_ { objectName: "navChat"; icon: "sparkle"; title: "Chat"; selected: bar.tab === "chat"; onActivated: bar.tabRequested("chat") }
        Row_ { objectName: "navTasks"; icon: "list"; title: "Tasks"; selected: bar.tab === "tasks"; count: bar.waiting
               dot: (bar.counts.unread || 0) > 0; onActivated: bar.tabRequested("tasks") }
        Row_ { objectName: "navCut"; icon: "sequence"; title: "Cut"; selected: bar.tab === "cut"; onActivated: bar.tabRequested("cut") }

        Separator { Layout.fillWidth: true; Layout.topMargin: Theme.space4; Layout.bottomMargin: Theme.space4 }

        // ---- Everything and the films
        Flickable {
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentHeight: filmCol.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            ColumnLayout {
                id: filmCol
                width: parent.width
                spacing: Theme.space1
                Repeater {
                    model: bar.films
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: Theme.space1
                        readonly property var f: modelData
                        Row_ {
                            objectName: f.everything ? "filmEverything" : "film_" + f.id
                            icon: f.everything ? "grid" : "film"
                            title: f.title || "Untitled film"
                            line: (f.open ? "In the cut room · " : "") + (f.state || "")
                            depth: f.everything ? 0 : 1
                            elbow: !f.everything
                            open: !!f.open
                            dot: (f.unread || 0) > 0
                            selected: bar.board && bar.board.film === (f.id || "")
                            onActivated: {
                                if (bar.board) bar.board.selectFilm(f.id || "")
                                if (!f.everything && !f.open) bar.openRequested(f.id, f.title)
                            }
                        }
                        Repeater {
                            model: f.shoots || []
                            Row_ { depth: 2; title: modelData.title; line: modelData.shots ? modelData.shots + " shots" : ""
                                   Accessible.name: "Shoot " + modelData.title }
                        }
                    }
                }
                Row_ { objectName: "newFilm"; icon: "plus"; title: "New film"; line: "Drop its footage on the conversation"
                       onActivated: bar.newFilmRequested() }
            }
        }
    }
}
