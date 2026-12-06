/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// task: one running subagent (a requested change, or technical set-up). Posted and updated by the agent runtime.
// payload:
//   title       the request in a few words ("Tighten the beach")
//   request     the artist's full request (shown under the title, two lines at most)
//   subtitle    what it works in ("in 'Beach (proposal: tighten)'")
//   startedAt   epoch ms; finishedAt epoch ms once finished (elapsed time freezes)
//   status      the current activity in human words, streamed ("Looking at the frames around cut 7")
//   steps       [{text, tool, state: running|ok|error, ms}] one line per tool call, oldest first, human words in text
//   outcome     one line when done ("Made a proposal: beach 4:10 to 1:32"); becomes the collapsed summary
//   error       plain message when it failed
//   [two-tier, README 9.2] mode (edit | options | check | setup), queuedBehind (task id: "Queued behind ..." in status),
//   adjusting (the artist's last steer: "Adjusting: ..."), summary (the editor agent's own words, at most three
//   sentences), modelNote ("Answered by ... because ..."), stoppedProposal (a half-made version of a stopped or failed
//   task: Discard / Keep), keptProposal (the artist kept it)
// card state: pending (queued), running (Cancel shown), done (collapses to the outcome), error, cancelled, interrupted.
// Cancel calls chat.cancelTask(taskId); the runtime answers by setting the state. ui: {cancelling, showAll}.
CardFrame {
    id: card
    readonly property var p: payload || ({})
    readonly property var steps: p.steps || []
    readonly property bool running: cardState === "running" || cardState === "pending" || cardState === "live"
    readonly property bool cancelling: running && ui && ui.cancelling === true
    readonly property bool showAll: ui && ui.showAll === true
    // while running, the status line above the list stands for the step in progress: do not list it twice
    readonly property var listSteps: running && steps.length && steps[steps.length - 1].state === "running" ? steps.slice(0, -1) : steps
    readonly property int tailRows: 4
    readonly property int maxRows: 10
    property real now: Date.now()

    title: p.title || "Working on it"
    subtitle: p.subtitle || ""
    // usage: what the task cost (from the agent's own report), shown discreetly after the time
    readonly property string usageText: p.usage && p.usage.costUsd > 0 ? "$" + p.usage.costUsd.toFixed(p.usage.costUsd < 0.1 ? 3 : 2) : ""
    summary: cardState === "done" ? (p.outcome || "Finished")
           : cardState === "error" ? (p.error || "This stopped before it was finished; your cut is unchanged.")
           : cardState === "cancelled" ? (p.outcome || "Stopped") + (p.stoppedProposal && !p.keptProposal ? "  ·  a half-made version waits" : "")
           : cardState === "interrupted" ? "Stopped when the editor closed" : ""

    // one format throughout: m:ss, h:mm:ss past an hour
    // a task finishing, failing or stopping is said to VoiceOver (KA-8)
    onCardStateChanged: {
        var w = { done: "Task finished", error: "Task failed", cancelled: "Task stopped", interrupted: "Task interrupted" }[cardState]
        if (w) card.Accessible.announce(w + ": " + (p.title || ""))
    }
    function fmtElapsed(ms) {
        if (!(ms >= 0)) return ""
        function two(n) { return (n < 10 ? "0" : "") + n }
        var s = Math.floor(ms / 1000), m = Math.floor(s / 60), h = Math.floor(m / 60)
        s = s % 60
        if (h >= 100) return "over 99 h"        // a start time from another clock or a lost task: no '8727:05:16' (L16)
        return h > 0 ? h + ":" + two(m % 60) + ":" + two(s) : m + ":" + two(s)
    }
    // tasks that work in a proposal leave the original untouched; technical set-up applies directly
    readonly property bool inProposal: !!p.proposalId || /proposal/i.test(p.subtitle || "")
    readonly property bool retried: ui && ui.retried === true
    readonly property bool runningStep: running && steps.length > 0 && steps[steps.length - 1].state === "running"
    // an interrupted task has no finishedAt: its last step's time stands in (AC-10: it read 0:00)
    readonly property real lastStepAt: { var t = 0; for (var i = 0; i < steps.length; ++i) t = Math.max(t, (steps[i].t0 || 0) + (steps[i].ms || 0)); return t }
    readonly property string elapsedText: p.startedAt ? fmtElapsed((p.finishedAt || (running ? now : (lastStepAt > p.startedAt ? lastStepAt : p.startedAt))) - p.startedAt) : ""

    // one tick per second while running and on screen: the only periodic work of this card
    Timer { interval: 1000; repeat: true; running: card.running && card.visible && card.p.startedAt !== undefined
            onTriggered: card.now = Date.now() }

    function cancel() {
        if (!running || cancelling) return
        saveUi({ cancelling: true })
        cancelGuard.restart()
        if (typeof chat !== "undefined" && chat) {
            var r = chat.cancelTask(taskId || p.taskId || "")
            if (r === false) saveUi({ cancelling: false })
        }
    }
    // if the runtime never answers the cancel, give the button back after a while
    Timer { id: cancelGuard; interval: 10000; onTriggered: if (card.cancelling) card.saveUi({ cancelling: false }) }
    // one path only: chat.send (traced); no card event, so the request cannot go out twice
    function retry() {
        if (retried || typeof chat === "undefined" || !chat) return
        saveUi({ retried: true })
        chat.send(p.request || p.title || "", [])
    }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space3

        UiText {   // the request, in the artist's words
            Layout.fillWidth: true
            visible: (card.p.request || "").length > 0
            text: "“" + (card.p.request || "") + "”"
            role: "label"
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
        }

        // the live status line: what it is doing right now
        RowLayout {
            Layout.fillWidth: true
            visible: card.running || card.cancelling
            spacing: Theme.space3
            // animated only while the card is on screen in an active window: a dot pulse re-renders the whole chat
            // widget every frame (perf-3); a delegate in the list's cache buffer is "visible" but off screen
            BusyDots { Layout.alignment: Qt.AlignVCenter; running: card.running && card.inView && Qt.application.state === Qt.ApplicationActive }
            UiText {
                Layout.fillWidth: true
                role: "body"
                color: Theme.textAgent
                wrapMode: Text.NoWrap
                elide: Text.ElideRight
                text: card.cancelling ? "Cancelling…" : (card.p.status || (card.steps.length ? card.steps[card.steps.length - 1].text : "Starting"))
            }
        }

        // the steps: a virtualised list; the last few while it runs, all of them on request
        Item {
            Layout.fillWidth: true
            visible: card.listSteps.length > 0
            implicitHeight: stepList.height + (moreRow.visible ? moreRow.height : 0)
            Disclosure {
                id: moreRow
                visible: card.listSteps.length > card.tailRows
                height: visible ? Theme.rowHeight : 0
                expanded: card.showAll
                text: card.showAll ? "All " + card.listSteps.length + " steps" : (card.listSteps.length - card.tailRows) + " earlier steps"
                onToggled: (e) => card.saveUi({ showAll: e })
            }
            // A Flickable with a Repeater, not a ListView: task cards are created and destroyed in bulk (a restored
            // conversation, a library switch, a long scroll), and a ListView torn down in that cascade crashed in
            // ~QQuickItemView (SIGSEGV, 100 % with 48 task cards loaded at once). Steps are few and their rows are light.
            Flickable {
                id: stepList
                anchors.top: moreRow.visible ? moreRow.bottom : parent.top
                width: parent.width
                readonly property int rows: card.showAll ? Math.min(card.listSteps.length, card.maxRows) : Math.min(card.listSteps.length, card.tailRows)
                height: rows * Theme.rowHeight
                clip: true
                interactive: card.showAll && card.listSteps.length > card.maxRows
                boundsBehavior: Flickable.StopAtBounds
                contentWidth: width
                contentHeight: stepCol.height
                // without showAll the view shows the tail; with it, it starts at the end and scrolls back
                // follow new steps only when the view was already at the end (the artist may have scrolled back)
                property bool wasAtEnd: true
                function toEnd() { contentY = Math.max(0, contentHeight - height) }
                onContentYChanged: if (moving || dragging) wasAtEnd = atYEnd
                onContentHeightChanged: if (wasAtEnd || !card.showAll) toEnd()
                onHeightChanged: toEnd()
                Column {
                    id: stepCol
                    width: stepList.width
                    Repeater {
                        model: card.listSteps
                        delegate: Item {
                            id: stepRow
                            required property var modelData
                            readonly property string st: modelData.state || "ok"
                            width: stepCol.width
                            height: Theme.rowHeight
                            RowLayout {
                                anchors.fill: parent
                                spacing: Theme.space3
                                Item {
                                    Layout.preferredWidth: Theme.iconSize; Layout.preferredHeight: Theme.iconSize
                                    Spinner { anchors.centerIn: parent; running: visible && card.inView && Qt.application.state === Qt.ApplicationActive; visible: stepRow.st === "running" && card.running; color: Theme.agentMark }
                                    Icon { anchors.centerIn: parent; visible: stepRow.st !== "running" || !card.running
                                           name: stepRow.st === "error" ? "close" : "check"; size: Theme.iconSize - 2
                                           color: stepRow.st === "error" ? Theme.danger : Theme.agentMark }
                                }
                                UiText {
                                    Layout.fillWidth: true
                                    text: stepRow.modelData.text || stepRow.modelData.tool || ""
                                    color: stepRow.st === "running" ? Theme.textPrimary : Theme.text2
                                }
                                UiText {   // the tool and its time live in Details (DESIGN.md 14), never on the step row
                                    visible: false
                                    role: "mono"
                                    text: stepRow.modelData.tool || ""
                                    color: Theme.text3
                                }
                                UiText {
                                    visible: false
                                    Layout.preferredWidth: Theme.fieldWidth / 1.5
                                    horizontalAlignment: Text.AlignRight
                                    role: "meta"
                                    text: stepRow.modelData.ms !== undefined ? (stepRow.modelData.ms < 1000 ? stepRow.modelData.ms + " ms"
                                                                                                             : (stepRow.modelData.ms / 1000).toFixed(1) + " s") : ""
                                }
                            }
                        }
                    }
                }
            }
        }

        // the artist's change of mind, passed to the running task
        UiText {
            Layout.fillWidth: true
            visible: card.running && (card.p.adjusting || "").length > 0
            role: "label"
            color: Theme.textAgent
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
            text: "Adjusting: “" + (card.p.adjusting || "") + "”"
        }

        // a stopped or failed task's half-made version: never applied silently, never lost silently
        Rectangle {
            Layout.fillWidth: true
            visible: !card.running && (card.p.stoppedProposal || "").length > 0 && !card.p.keptProposal && !card.p.discardedProposal
            implicitHeight: stopCol.implicitHeight + 2 * Theme.space3
            radius: Theme.radiusSmall
            color: Theme.panelAlt
            Rectangle { width: Theme.stripeWidth; height: parent.height; color: Theme.warn }
            ColumnLayout {
                id: stopCol
                x: Theme.space4; y: Theme.space3
                width: parent.width - Theme.space4 - Theme.space3
                spacing: Theme.space3
                UiText {
                    Layout.fillWidth: true
                    role: "label"
                    wrapMode: Text.Wrap
                    text: "Stopped with a half-made version. Your cut is untouched."
                }
                RowLayout {
                    spacing: Theme.space3
                    Button {
                        objectName: "taskDiscardVersion"
                        text: "Let it go"
                        tooltip: "Let the half-made version go"
                        onClicked: card.call("proposal.discard", { id: card.p.stoppedProposal }).then(function () {
                            if (typeof chat !== "undefined" && chat) chat.updateCard(card.cardId, { discardedProposal: true })
                        }, function (e) {})
                    }
                    Button {
                        objectName: "taskKeepVersion"
                        text: "Keep it"
                        tooltip: "Keep it as a version to look at; keep it or let it go later"
                        onClicked: if (typeof chat !== "undefined" && chat) chat.updateCard(card.cardId, { keptProposal: true })
                    }
                }
            }
        }

        // failure: what failed, and what still works
        Rectangle {
            Layout.fillWidth: true
            visible: card.cardState === "error" || card.cardState === "interrupted"
            implicitHeight: errText.implicitHeight + 2 * Theme.space3
            radius: Theme.radiusSmall
            color: Theme.panelAlt
            Rectangle { width: Theme.stripeWidth; height: parent.height; color: card.cardState === "error" ? Theme.danger : Theme.warn }
            UiText {
                id: errText
                x: Theme.space4; y: Theme.space3
                width: parent.width - Theme.space4 - Theme.space3
                role: "label"
                color: Theme.textPrimary
                wrapMode: Text.Wrap
                text: card.cardState === "interrupted"
                      ? (card.inProposal ? "The editor closed while this was running. What was done is in the new version; your cut is unchanged."
                                         : "The editor closed while this was running. What was done stays; ⌘Z undoes it.")
                      : (card.p.error || "This stopped before it was finished; your cut is unchanged. Try again")
            }
        }

        UiText {   // the outcome, when done and expanded
            Layout.fillWidth: true
            visible: card.cardState === "done" && (card.p.outcome || "").length > 0 && card.p.outcome !== card.p.summary
            role: "body"
            wrapMode: Text.Wrap
            text: card.p.outcome || ""
        }
        RowLayout {   // a stopped task says so in its body too, not only in the folded summary (KA-7)
            objectName: "stoppedLine"
            Layout.fillWidth: true
            visible: card.cardState === "cancelled"
            spacing: Theme.space2
            Icon { name: "stop"; color: Theme.text2; Layout.alignment: Qt.AlignVCenter }
            UiText { Layout.fillWidth: true; role: "body"; wrapMode: Text.Wrap
                     text: (card.p.outcome && card.p.outcome !== "Cancelled" ? card.p.outcome : "Stopped") + (card.inProposal ? ". The version keeps what it did so far." : ".") }
        }
        UiText {   // the editor agent's own words (at most three sentences) and a model switch, said plainly
            Layout.fillWidth: true
            visible: !card.running && ((card.p.summary || "").length > 0 || (card.p.modelNote || "").length > 0) && card.cardState !== "error"
            role: "body"
            color: Theme.textAgent
            wrapMode: Text.Wrap
            text: card.p.summary || ""
        }

        // the technical truth of this work: tools, timings, cost, model, raw error (DESIGN.md 14.1)
        Details {
            Layout.fillWidth: true
            visible: !card.running && hasContent
            expanded: card.ui && card.ui.detailsExpanded === true
            onToggled: function (e) { card.saveUi({ detailsExpanded: e }) }
            text: {
                var l = []
                for (var i = 0; i < card.steps.length; ++i) {
                    var st = card.steps[i]
                    l.push((st.state === "error" ? "x " : "  ") + (st.tool || "") + (st.ms !== undefined ? "  " + (st.ms < 1000 ? st.ms + " ms" : (st.ms / 1000).toFixed(1) + " s") : ""))
                }
                if (card.elapsedText.length) l.push("time    " + card.elapsedText)
                if (card.usageText.length) l.push("cost    " + card.usageText)
                if ((card.p.modelChoice || "").length) l.push("chosen  " + card.p.modelChoice)
                if ((card.p.models || []).length) l.push("model   " + card.p.models.join(", "))
                if ((card.p.modelNote || "").length) l.push("note    " + card.p.modelNote)
                if ((card.p.proposalId || "").length) l.push("version " + card.p.proposalId)
                if ((card.p.errorDetails || "").length) l.push("cause   " + card.p.errorDetails)
                return l.join("\n")
            }
        }

        // footer: elapsed time, Cancel / Try again
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space3
            // the time it took is in Details (no timings in the artist's view)
            UiText { role: "meta"; visible: card.steps.length > 0
                     text: card.listSteps.length + (card.listSteps.length === 1 ? " step" : " steps") + (card.runningStep ? " + 1 running" : "") }
            Item { Layout.fillWidth: true }
            Button {
                visible: card.running
                text: card.cancelling ? "Cancelling…" : "Cancel"
                enabled: !card.cancelling
                tooltip: card.inProposal ? "Stop; the new version keeps what was done so far"
                                         : "Stop; what was done so far stays and can be undone"
                onClicked: card.cancel()
            }
            Button {
                visible: card.cardState === "error" || card.cardState === "interrupted" || card.cardState === "cancelled"
                text: "Try again"
                icon: "reset"
                enabled: !card.retried
                tooltip: card.retried ? "Asked again in the conversation" : "Ask again"
                onClicked: card.retry()
            }
        }
    }
}
