/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// [duet] Tasks (DESIGN.md D4): everything the assistant is doing or needs from the artist, grouped by status with counts:
//   Needs you 2 · Ready for review 1 · Working 1 (with the time left when the task knows it) · Done (folded)
// Each row: a round-cornered check (marks it done), the title, and one line under it: the status word in its colour, a
// middle dot, a short detail. Child tasks are indented under their parent with their own status and progress.
// A row opens the task's thread (threadRequested); a right-click offers the same and "Mark done".
Rectangle {
    id: view
    objectName: "tasksView"
    color: Theme.page
    property var board: typeof chat !== "undefined" && chat && chat.board ? chat.board : null
    signal threadRequested(string id)
    property bool showTabs: false
    signal tabRequested(string name)
    signal filmsRequested()
    property bool doneOpen: false

    readonly property var tasks: board ? board.tasks : []
    readonly property var groups: [{ key: "needs-you", label: "Needs you" }, { key: "ready", label: "Ready for review" },
                                   { key: "working", label: "Working" }, { key: "done", label: "Done" }]
    function statusWord(s) { return s === "needs-you" ? "Needs you" : s === "ready" ? "Ready for review" : s === "working" ? "Working" : "Done" }
    function timeLeft(s) {
        if (!(s > 0)) return ""
        if (s < 60) return "under a minute left"
        var m = Math.round(s / 60)
        return m < 60 ? "about " + m + " min left" : "about " + Math.round(m / 6) / 10 + " h left"
    }
    // the rows of one group: its top-level tasks, each followed by its children
    function rowsOf(key) {
        var out = [], inGroup = false
        for (var i = 0; i < tasks.length; ++i) {
            var t = tasks[i]
            if (t.depth === 0) inGroup = t.status === key
            if (inGroup) out.push(t)
        }
        return out
    }
    function countOf(key) { var n = 0; for (var i = 0; i < tasks.length; ++i) if (tasks[i].depth === 0 && tasks[i].status === key) ++n; return n }

    Flickable {
        anchors.fill: parent
        contentHeight: col.implicitHeight + Theme.space8
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        ColumnLayout {
            id: col
            width: Math.min(parent.width - 2 * Theme.space6, Theme.readingColumn)
            x: (parent.width - width) / 2
            y: Theme.space6
            spacing: Theme.space3

            TabBar {
                compact: true
                visible: view.showTabs
                Layout.alignment: Qt.AlignRight
                Layout.preferredWidth: implicitWidth
                Layout.preferredHeight: implicitHeight
                tab: "tasks"
                onTabRequested: (name) => view.tabRequested(name)
                onFilmsRequested: view.filmsRequested()
            }
            Text {
                text: "Tasks"
                color: Theme.textPrimary
                font.pixelSize: Theme.fontSizeTitle
                font.weight: Theme.fontWeightBold
                Accessible.role: Accessible.Heading
                Accessible.name: text
            }
            UiText {
                Layout.fillWidth: true
                visible: view.tasks.length === 0
                role: "body"
                color: Theme.text2
                text: "Nothing under way. What you ask for that takes a while shows here, with its own conversation."
            }

            Repeater {
                model: view.groups
                ColumnLayout {
                    id: grp
                    Layout.fillWidth: true
                    spacing: Theme.space1
                    readonly property string key: modelData.key
                    readonly property int n: view.countOf(key)
                    readonly property bool folded: key === "done" && !view.doneOpen
                    visible: n > 0
                    Item {
                        Layout.fillWidth: true
                        Layout.topMargin: Theme.space5
                        implicitHeight: hdr.implicitHeight + Theme.space2
                        Row {
                            id: hdr
                            spacing: Theme.space3
                            UiText { text: modelData.label; color: Theme.text2; font.weight: Theme.fontWeightMedium; font.pixelSize: Theme.fontSizeBody }
                            UiText { text: String(grp.n); color: Theme.text3; font.pixelSize: Theme.fontSizeBody }
                            Icon { visible: grp.key === "done"; name: grp.folded ? "chevron-right" : "chevron-down"; color: Theme.text3; anchors.verticalCenter: parent.verticalCenter }
                        }
                        MouseArea { anchors.fill: parent; enabled: grp.key === "done"; cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                                    onClicked: view.doneOpen = !view.doneOpen }
                        Accessible.role: grp.key === "done" ? Accessible.Button : Accessible.Heading
                        Accessible.name: modelData.label + ", " + grp.n + (grp.key === "done" ? (grp.folded ? ", folded" : ", open") : "")
                        Accessible.onPressAction: if (grp.key === "done") view.doneOpen = !view.doneOpen
                    }
                    Repeater {
                        model: grp.folded ? [] : view.rowsOf(grp.key)
                        TaskRow {
                            Layout.fillWidth: true
                            task: modelData
                            statusText: view.statusWord(modelData.status)
                            timeText: modelData.status === "working" ? view.timeLeft(modelData.etaS) : ""
                            onOpenRequested: view.threadRequested(modelData.id)
                            onDoneRequested: if (view.board) view.board.markDone(modelData.id)
                        }
                    }
                }
            }
        }
    }
}
