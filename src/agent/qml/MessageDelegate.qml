/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import "."
import "controls"
import "views"
import "controls/Tools.js" as Tools
import "views/Labels.js" as Labels

// One row of the conversation (a delegate of chat.messages; DESIGN.md section 6):
//   user   a panelAlt block with a userMark rule, "You  10:11", the text, attachment and context chips
//   agent  plain prose in textAgent (Markdown, selectable), a caret while streaming; its steps (payload.tools,
//          views/ToolActivity.qml) only inside a folded Details
//   status a dim one-line note (a spinner while state is running, red when error); payload.details: its raw cause
//   card   optional caption, then the card (views/CardHost.qml); a pinned card leaves a slim "pinned above" line here
//   tool   (fallback) a single ToolLine inside Details, from payload {tool, args, status, ms, cardId, cardTitle, cardKind}
// The list is virtualised: rows are destroyed when scrolled away; nothing here keeps state that is not in the model.
Item {
    id: row
    // model roles (README: id, kind, text, card, payload, state, ui, time, taskId, attachments)
    readonly property string mid: model.id
    readonly property string kind: model.kind
    readonly property string text: model.text || ""
    readonly property string card: model.card || ""
    readonly property var payload: Tools.obj(model.payload)
    readonly property string mstate: model.state || ""
    readonly property var ui: Tools.obj(model.ui)
    readonly property string taskId: model.taskId || ""
    readonly property var attachments: Tools.obj(model.attachments, [])
    readonly property var time: model.time
    readonly property bool pinned: kind === "card" && ui.pinned === true

    // set by ChatView
    property Item chatView: null
    readonly property bool highlighted: chatView !== null && chatView.highlightId === mid && mid.length > 0
    // appear animation only for rows that are new since the view was shown (not for rows re-created by scrolling)
    property bool fresh: false
    Component.onCompleted: fresh = chatView ? chatView.claimFresh(mid) : false

    width: ListView.view ? ListView.view.width : 400
    height: loader.item ? loader.item.implicitHeight + topGap : 0
    readonly property int topGap: kind === "user" ? Theme.turnGap : (kind === "card" ? Theme.space5 : Theme.space3)
    readonly property real innerWidth: width - 2 * Theme.margin

    // [duet] the conversation is a centred reading column (Theme.readingColumn); cards of pictures keep the pane's width
    readonly property real columnWidth: kind === "card" && Theme.pictureCards.indexOf(card) >= 0 ? innerWidth : Math.min(innerWidth, Theme.readingColumn)
    Loader {
        id: loader
        x: Theme.margin + (row.innerWidth - row.columnWidth) / 2
        y: row.topGap
        width: row.columnWidth
        sourceComponent: row.kind === "user" ? userBlock
                       : row.kind === "card" ? (row.pinned ? pinnedLine : cardBlock)
                       : row.kind === "status" ? statusLine
                       : row.kind === "tool" ? toolLine : agentBlock
        // a short fade for new text rows (cards do their own rise + fade in CardFrame)
        NumberAnimation on opacity { id: fadeIn; running: false; from: 0; to: 1; duration: Theme.durationFast; easing.type: Theme.easing }
        Component.onCompleted: if (row.fresh && row.kind !== "card" && Theme.motionScale > 0) fadeIn.start()
    }

    // the brief outline when a tool line or the stack scrolled here
    Rectangle {
        x: loader.x - Theme.space2; y: loader.y - Theme.space2
        width: loader.width + 2 * Theme.space2; height: (loader.item ? loader.item.implicitHeight : 0) + 2 * Theme.space2
        radius: Theme.radiusLarge
        color: "transparent"
        border.width: Theme.focusWidth
        border.color: Theme.focusRing
        opacity: row.highlighted ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
    }

    function timeText() {
        if (time === undefined || time === null || time === "") return ""
        var d = (time instanceof Date) ? time : new Date(Number(time))
        return isNaN(d.getTime()) ? "" : Qt.formatTime(d, "hh:mm")
    }

    // ---------------------------------------------------------------- user
    Component {
        id: userBlock
        // [duet] the artist's words: a right-aligned bubble ("mine"), no name label, no timestamp in view
        Item {
            implicitHeight: bubble.height
            Rectangle {
                id: bubble
                anchors.right: parent.right
                width: Math.min(parent.width * 0.8, Math.max(ucol.implicitWidth, Theme.space8) + 2 * Theme.margin)
                height: ucol.implicitHeight + 2 * Theme.space4
                color: Theme.bubbleMine
                radius: Theme.radiusBubble
            ColumnLayout {
                id: ucol
                x: Theme.margin
                y: Theme.space4
                width: parent.width - 2 * Theme.margin
                spacing: Theme.space2
                TextEdit {
                    Layout.fillWidth: true
                    visible: row.text.length > 0
                    text: row.text
                    readOnly: true
                    selectByMouse: true
                    wrapMode: TextEdit.Wrap
                    textFormat: TextEdit.PlainText
                    // read-only text, named after its author (KA-2): not an edit field to VoiceOver
                    Accessible.role: Accessible.StaticText
                    Accessible.name: "You: " + row.text
                    Accessible.readOnly: true
                    color: Theme.bubbleMineText
                    selectionColor: Theme.accentSoft
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontSizeBody
                }
                Flow {
                    Layout.fillWidth: true
                    Layout.topMargin: row.text.length > 0 ? Theme.space2 : 0
                    spacing: Theme.space2
                    visible: row.attachments.length > 0
                    Repeater {
                        model: row.attachments
                        Chip {
                            kind: modelData.kind === "context" ? "context" : "attach"
                            text: modelData.label || modelData.name || modelData.path || String(modelData)
                            icon: modelData.kind === "folder" ? "folder"
                                : modelData.kind === "context" ? (modelData.contextKind === "sequence" ? "sequence"
                                                                 : modelData.contextKind === "range" ? "range" : "film")
                                : "film"
                            activeFocusOnTab: false
                        }
                    }
                }
            }
        }
        }
    }

    // ---------------------------------------------------------------- agent
    Component {
        id: agentBlock
        ColumnLayout {
            id: ab
            spacing: Theme.space3
            readonly property bool streaming: row.mstate === "streaming"
            function md2html(src) {
                function esc(t) { return t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;") }
                function inline(t) {
                    t = esc(t)
                    t = t.replace(/`([^`]+)`/g, "<code>$1</code>")
                    t = t.replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
                    t = t.replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<i>$2</i>")
                    t = t.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, "<a href=\"$2\">$1</a>")
                    return t
                }
                // paragraphs 10 px apart (about 0.75 em at 13 px, as in Mail and Notes); a list item is a two-cell row: the
                // marker in a 20 px column inside the text column, wrapped lines aligned with the text (Qt's <ul> either
                // outdents the marker or indents by 40 px)
                var gap = Theme.space4 + Theme.space1
                var para = "margin-top:0px; margin-bottom:" + gap + "px;"
                var out = [], list = "", lines = String(src || "").split("\n"), buf = [], n = 0
                function flush() { if (buf.length) { out.push("<p style='" + para + "'>" + buf.join("<br/>") + "</p>"); buf = [] } }
                function closeList() {
                    if (list && out.length) out[out.length - 1] = out[out.length - 1].replace("margin-bottom:" + Theme.space2 + "px;", "margin-bottom:" + gap + "px;")
                    list = ""; n = 0
                }
                var indent = Theme.space6 + Theme.space2       // 20 px: the marker's column
                for (var i = 0; i < lines.length; ++i) {
                    var l = lines[i], m
                    if (/^\s*$/.test(l)) { flush(); closeList(); continue }
                    if ((m = /^\s*[-*\u2022]\s+(.*)$/.exec(l)) || (m = /^\s*\d+[.)]\s+(.*)$/.exec(l))) {
                        flush()
                        var kind = /^\s*\d/.test(l) ? "ol" : "ul"
                        if (list !== kind) { closeList(); list = kind }
                        n++
                        var mark = kind === "ol" ? n + "." : "\u2022"
                        out.push("<table cellspacing='0' cellpadding='0' style='margin-top:0px; margin-bottom:" + Theme.space2 + "px;'><tr>"
                                 + "<td width='" + indent + "' valign='top'>" + mark + "</td><td valign='top'>" + inline(m[1]) + "</td></tr></table>")
                        continue
                    }
                    if ((m = /^#{1,4}\s+(.*)$/.exec(l))) { flush(); closeList(); out.push("<p style='" + para + "'><b>" + inline(m[1]) + "</b></p>"); continue }
                    closeList()
                    buf.push(inline(l))
                }
                flush(); closeList()
                return out.join("")
            }
            // [duet] the assistant's words: a left-aligned bubble in a warm grey
            Rectangle {
                id: agentBubble
                visible: row.text.length > 0 || ab.streaming
                Layout.preferredWidth: Math.min(ab.width, Theme.bubbleMaxWidth, Math.max(Theme.space8, prose.implicitWidth) + 2 * Theme.margin)
                implicitHeight: prose.implicitHeight + 2 * Theme.space4
                radius: Theme.radiusBubble
                color: Theme.bubbleTheirs
            TextEdit {
                id: prose
                x: Theme.margin
                y: Theme.space4
                width: agentBubble.width - 2 * Theme.margin
                // the agent writes a little Markdown; rendered here as rich text so paragraphs get real spacing and
                // lists a proper indent (Qt's Markdown import sets neither)
                text: ab.md2html(row.text)
                textFormat: TextEdit.RichText
                readOnly: true
                selectByMouse: true
                wrapMode: TextEdit.Wrap
                Accessible.role: Accessible.StaticText
                Accessible.name: "Assistant: " + row.text
                Accessible.readOnly: true
                color: Theme.textAgent
                selectionColor: Theme.accentSoft
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fontSizeBody
                onLinkActivated: function (link) {
                    if (link.indexOf("card:") === 0 && row.chatView) row.chatView.revealCard(link.substring(5))
                    else Qt.openUrlExternally(link)
                }
                HoverHandler { cursorShape: prose.hoveredLink.length ? Qt.PointingHandCursor : Qt.IBeamCursor }
                // the caret at the end of the streamed text: a thin agentMark bar that breathes, nothing more
                Rectangle {
                    id: caret
                    visible: ab.streaming
                    readonly property rect r: (prose.contentHeight + prose.contentWidth + prose.length) >= 0 ? prose.positionToRectangle(prose.length) : Qt.rect(0, 0, 0, 0)
                    x: row.text.length ? r.x + Theme.space1 : 0
                    y: r.y + Theme.space1
                    width: Theme.space1
                    height: Math.max(Theme.fontSizeBody, r.height - Theme.space2)
                    radius: Theme.space1 / 2
                    color: Theme.agentMark
                    SequentialAnimation on opacity {
                        running: caret.visible && Theme.motionScale > 0
                        loops: Animation.Infinite
                        NumberAnimation { to: 0.4; duration: Theme.durationPulse; easing.type: Theme.easingAmbient }
                        NumberAnimation { to: 1; duration: Theme.durationPulse; easing.type: Theme.easingAmbient }
                    }
                }
            }
            }
            // the steps behind this reply (tools, timings) are technical: they live in its Details (DESIGN.md 14)
            Details {
                Layout.fillWidth: true
                visible: (row.payload.tools || []).length > 0 && !ab.streaming && row.mstate !== "running"
                expanded: row.ui.detailsExpanded === true
                onToggled: function (e) { if (typeof chat !== "undefined") chat.setCardUi(row.mid, { detailsExpanded: e }) }
                ToolActivity {
                    Layout.fillWidth: true
                    tools: row.payload.tools || []
                    turnRunning: false
                    expanded: true
                    foldAbove: 1000
                    onLinkActivated: function (id) { if (row.chatView) row.chatView.revealCard(id) }
                }
            }
        }
    }

    // ---------------------------------------------------------------- status
    Component {
        id: statusLine
        RowLayout {
            spacing: Theme.space3
            Item {
                Layout.preferredWidth: Theme.iconSize; Layout.preferredHeight: Theme.iconSize
                Layout.alignment: Qt.AlignTop
                Spinner { anchors.centerIn: parent; running: row.mstate === "running"; size: Theme.spinnerSize - 4; color: Theme.agentMark }
                Icon {
                    anchors.centerIn: parent; visible: row.mstate !== "running"; size: Theme.iconSize - 4
                    name: row.mstate === "error" ? "warning" : row.mstate === "done" ? "check" : "info"
                    color: row.mstate === "error" ? Theme.danger : Theme.text3
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: Theme.space1
                UiText {
                    Layout.fillWidth: true
                    text: row.text
                    wrapMode: Text.Wrap
                    color: row.mstate === "error" ? Theme.danger : Theme.text2
                }
                // the raw cause of a failure, never in the sentence itself (VOCABULARY.md section 3)
                Details {
                    Layout.fillWidth: true
                    text: row.payload.details || ""
                    expanded: row.ui.detailsExpanded === true
                    onToggled: function (e) { if (typeof chat !== "undefined") chat.setCardUi(row.mid, { detailsExpanded: e }) }
                }
            }
            // an error is never a dead end: re-send the request (ChatView.retryLast)
            Button {
                objectName: "statusRetry"
                visible: row.mstate === "error" && row.chatView !== null
                Layout.alignment: Qt.AlignTop
                small: true
                icon: "reset"
                text: "Try again"
                tooltip: "Send your last request again"
                onClicked: row.chatView.retryLast(row.taskId)
            }
        }
    }

    // ---------------------------------------------------------------- card
    Component {
        id: cardBlock
        ColumnLayout {
            spacing: Theme.space3
            UiText {
                Layout.fillWidth: true
                Layout.maximumWidth: Theme.bubbleMaxWidth
                visible: row.text.length > 0
                role: "agent"
                text: row.text
                wrapMode: Text.Wrap
                lineHeight: Theme.lineHeight
            }
            CardHost {
                Layout.fillWidth: true
                Layout.preferredHeight: implicitHeight
                cardId: row.mid
                cardKind: row.card
                payload: row.payload
                cardState: row.mstate || "live"
                ui: row.ui
                taskId: row.taskId
                time: model.time
                animateAppear: row.fresh
                asynchronous: !row.fresh && row.chatView !== null && row.chatView.ready
                onPinToggled: function (id, p) { if (row.chatView) row.chatView.setPinned(id, p) }
            }
        }
    }

    // a pinned card keeps its place in the stream as one line
    Component {
        id: pinnedLine
        Rectangle {
            implicitHeight: Theme.titleBarHeight
            radius: Theme.radius
            color: "transparent"
            border.width: Theme.borderWidth
            border.color: Theme.hairline
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: Theme.space4
                anchors.rightMargin: Theme.space2
                spacing: Theme.space3
                Icon { name: row.card.length ? row.card : "placeholder"; size: Theme.iconSize - 2; color: Theme.text3 }
                UiText {
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                    color: Theme.text3
                    text: Labels.cardTitle(row.card, row.payload) + "  ·  pinned above"
                }
                Button { text: "Show"; variant: "quiet"; small: true; tooltip: "Show it above"
                         onClicked: if (row.chatView) row.chatView.revealCard(row.mid) }
                Button { text: "Unpin"; variant: "quiet"; small: true; tooltip: "Put it back in the conversation"
                         onClicked: if (row.chatView) row.chatView.setPinned(row.mid, false) }
            }
        }
    }

    // ---------------------------------------------------------------- tool (fallback: one line per message)
    Component {
        id: toolLine
        Details {
          ToolLine {
            Layout.fillWidth: true
            tool: row.payload.tool || row.text
            args: row.payload.args || ""
            status: row.payload.status || (row.mstate === "error" ? "error" : row.mstate === "done" ? "ok" : "running")
            ms: row.payload.ms !== undefined ? row.payload.ms : -1
            cardId: row.payload.cardId || ""
            cardTitle: row.payload.cardTitle || ""
            cardKind: row.payload.cardKind || ""
            onLinkActivated: function (id) { if (row.chatView) row.chatView.revealCard(id) }
          }
        }
    }
}
