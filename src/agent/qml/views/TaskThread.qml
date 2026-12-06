/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "../controls/Tools.js" as Tools

// [duet] A task's own thread (DESIGN.md D5), opened beside the conversation (or over it in the folded column):
//   [<]  Export the picnic  >                         ( ... | ✓ )  [x]
//        Needs you
//   ── child tasks (indented, each with its status and progress) ──
//   the task's messages: the artist's words right, the assistant's left, quiet activity rows, its hands-on card
//   [ Add a reply                                              ⏎ ]   (steers this task only)
Rectangle {
    id: th
    objectName: "taskThread"
    color: Theme.page
    property var board: typeof chat !== "undefined" && chat && chat.board ? chat.board : null
    property string taskId: board ? board.openId : ""
    property bool showBack: false
    signal closeRequested()
    signal backRequested()
    signal revealCard(string id)

    // the thread is read again whenever the board changes (a step, a reply, a child finishing)
    property var task: ({})
    function refresh() { task = board && taskId.length ? board.task(taskId) : ({}) }
    onTaskIdChanged: refresh()
    Connections { target: th.board; ignoreUnknownSignals: true; function onChanged() { th.refresh() } }
    Component.onCompleted: refresh()

    function statusWord(s) { return s === "needs-you" ? "Needs you" : s === "ready" ? "Ready for review" : s === "working" ? "Working" : "Done" }
    function send() {
        var t = reply.text.trim()
        if (!t.length || !board) return
        board.reply(taskId, t)
        reply.text = ""
    }
    Accessible.role: Accessible.Pane
    Accessible.name: "Task: " + (task.title || "")

    Rectangle { anchors.left: parent.left; width: Theme.borderWidth; height: parent.height; color: Theme.divider }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // ---- header
        Item {
            Layout.fillWidth: true
            implicitHeight: hdr.implicitHeight + 2 * Theme.space5
            RowLayout {
                id: hdr
                anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: Theme.space4; anchors.rightMargin: Theme.space4
                spacing: Theme.space3
                IconButton { objectName: "threadBack"; visible: th.showBack; icon: "chevron-left"; tooltip: "Back to the conversation"; onClicked: th.backRequested() }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    UiText { objectName: "threadTitle"; Layout.fillWidth: true; role: "body"; wrapMode: Text.NoWrap; elide: Text.ElideRight
                             text: th.task.title || ""; font.weight: Theme.fontWeightBold }
                    UiText { objectName: "threadStatus"; text: th.statusWord(th.task.status) + (th.task.detail ? " · " + th.task.detail : "")
                             color: Theme.statusColor(th.task.status); Layout.fillWidth: true; elide: Text.ElideRight }
                }
                Rectangle {   // the grouped pill: more, mark done
                    implicitWidth: pill.implicitWidth + 2 * Theme.space2
                    implicitHeight: Theme.pillHeight
                    radius: height / 2
                    color: Theme.cardSurface
                    border.width: Theme.borderWidth
                    border.color: Theme.cardBorder
                    Row {
                        id: pill
                        anchors.centerIn: parent
                        IconButton { icon: "more"; tooltip: "More"; onClicked: more.popup(0, Theme.pillHeight) }
                        IconButton { objectName: "threadDone"; icon: "check"; tooltip: "Mark done"; enabled: th.task.status !== "done"
                                     onClicked: if (th.board) th.board.markDone(th.taskId) }
                    }
                    Menu {
                        id: more
                        // [longtasks] a long task (export, looks, arrival) is paused, carried on or stopped after its part in work here
                        readonly property bool longTask: String(th.taskId || "").indexOf("lt") === 0 && th.task.status === "working" && !th.task.parent
                        items: [{ text: "Show its card in the conversation", act: "reveal", enabled: !!th.task.cardId }].concat(longTask
                               ? [{ separator: true }, { text: "Pause", act: "pause" }, { text: "Continue", act: "resume" },
                                  { text: "Stop after this one", act: "stopafter" }] : [])
                        onTriggered: (i, it) => {
                            if (it.act === "reveal") th.revealCard(th.task.cardId)
                            else if (typeof chat !== "undefined" && chat) chat.call("longtask.control", { id: th.taskId, action: it.act })
                        }
                    }
                }
                IconButton { objectName: "threadClose"; icon: "close"; tooltip: "Close"; shortcut: "Esc"; onClicked: th.closeRequested() }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: Theme.borderWidth; color: Theme.hairline }
        }

        // ---- children and messages
        Flickable {
            id: flick
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentHeight: body.implicitHeight + Theme.space7
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            onContentHeightChanged: contentY = Math.max(0, contentHeight - height)
            ColumnLayout {
                id: body
                x: Theme.space5
                y: Theme.space5
                width: flick.width - 2 * Theme.space5
                spacing: Theme.space4

                ColumnLayout {
                    Layout.fillWidth: true
                    visible: (th.task.childTasks || []).length > 0
                    spacing: 0
                    UiText { text: "Parts · " + (th.task.childrenDone || 0) + " of " + (th.task.childTasks || []).length + " done"; color: Theme.text2 }
                    Repeater {
                        model: th.task.childTasks || []
                        TaskRow {
                            Layout.fillWidth: true
                            task: Object.assign({}, modelData, { depth: 0 })
                            statusText: th.statusWord(modelData.status)
                            onOpenRequested: if (th.board) th.board.open(modelData.id)
                            onDoneRequested: if (th.board) th.board.markDone(modelData.id)
                        }
                    }
                    Separator { Layout.fillWidth: true; Layout.topMargin: Theme.space4 }
                }

                Repeater {
                    model: th.task.thread || []
                    Loader {
                        Layout.fillWidth: true
                        readonly property var m: modelData
                        sourceComponent: m.kind === "activity" ? activityRow : m.kind === "card" ? cardRow : bubble
                    }
                }
            }
        }

        // ---- reply: steers this task only
        Item {
            Layout.fillWidth: true
            implicitHeight: box.height + 2 * Theme.space4
            Rectangle {
                id: box
                anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: Theme.space5; anchors.rightMargin: Theme.space5
                height: Math.max(Theme.composerMinHeight, reply.contentHeight + 2 * Theme.space4)
                radius: Theme.radiusBubble
                color: Theme.field
                border.width: Theme.borderWidth
                border.color: reply.activeFocus ? Theme.focusRing : Theme.cardBorder
                TextEdit {
                    id: reply
                    objectName: "threadReply"
                    readonly property bool takesKeys: true
                    anchors.left: parent.left; anchors.right: send.left; anchors.verticalCenter: parent.verticalCenter
                    anchors.leftMargin: Theme.space5; anchors.rightMargin: Theme.space3
                    wrapMode: TextEdit.Wrap
                    color: Theme.textPrimary
                    selectionColor: Theme.accent
                    font.pixelSize: Theme.fontSizeBody
                    activeFocusOnTab: true
                    Accessible.role: Accessible.EditableText
                    Accessible.name: "Reply to this task"
                    Keys.onPressed: function (e) {
                        if ((e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && !(e.modifiers & Qt.ShiftModifier)) { th.send(); e.accepted = true }
                        else if (e.key === Qt.Key_Escape) { th.closeRequested(); e.accepted = true }
                    }
                    UiText { visible: reply.length === 0; role: "body"; color: Theme.text3; text: "Add a reply" }
                }
                IconButton {
                    id: send
                    anchors.right: parent.right; anchors.rightMargin: Theme.space2; anchors.verticalCenter: parent.verticalCenter
                    icon: "send"; tooltip: "Send (Return)"; enabled: reply.text.trim().length > 0
                    onClicked: th.send()
                }
            }
        }
    }

    Component {
        id: bubble
        Item {
            readonly property var m: parent && parent.m ? parent.m : ({})
            readonly property bool mine: m.kind === "user"
            implicitHeight: b.height
            Rectangle {
                id: b
                anchors.right: mine ? parent.right : undefined
                width: Math.min(parent.width * 0.86, t.implicitWidth + 2 * Theme.space5)
                height: t.implicitHeight + 2 * Theme.space4
                radius: Theme.radiusBubble
                color: mine ? Theme.bubbleMine : Theme.bubbleTheirs
                TextEdit {
                    id: t
                    x: Theme.space5; y: Theme.space4
                    width: Math.min(implicitWidth, b.parent.width * 0.86 - 2 * Theme.space5)
                    readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap
                    text: m.text || ""
                    color: mine ? Theme.bubbleMineText : Theme.textAgent
                    font.pixelSize: Theme.fontSizeBody
                    Accessible.role: Accessible.StaticText
                    Accessible.name: (mine ? "You: " : "") + text
                }
            }
        }
    }
    Component {
        id: activityRow
        RowLayout {
            readonly property var m: parent && parent.m ? parent.m : ({})
            spacing: Theme.space3
            Icon { name: "clock"; color: Theme.text3 }
            UiText { Layout.fillWidth: true; text: m.text || ""; color: Theme.text3; elide: Text.ElideRight }
        }
    }
    Component {
        id: cardRow
        CardHost {
            readonly property var m: parent && parent.m ? parent.m : ({})
            readonly property var msg: typeof chat !== "undefined" && chat && m.cardId ? chat.message(m.cardId) : ({})
            visible: !!msg.id
            standIn: false
            animateAppear: false
            cardId: msg.id || ""
            cardKind: msg.card || ""
            payload: Tools.obj(msg.payload)
            cardState: msg.state || "live"
            ui: Tools.obj(msg.ui)
            taskId: msg.taskId || ""
            time: msg.time
        }
    }
}
