/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "agentcards"
import "../views/Labels.js" as Labels

// proposal: the result of a requested change, made on a duplicate of the sequence ("<name> (proposal: <request>)").
// payload:
//   title, request        the request in a few words, and in full
//   proposalId            the proposal's id (every call below takes it)
//   sequence, original    the proposal sequence's name and the original's
//   summary               plain words: what the agent did and why
//   status                open | merged | discarded           (default open)
//   previewing            true while the timeline shows the proposal
//   mergedAt, archivedAs  epoch ms and the name of the archived previous version (after Merge)
//   discardedAt           epoch ms
//   diff                  as proposal.diff returns it (fetched by the card when missing):
//     {duration: {before, after}, strips: {before: {source, frames}, after: {source, frames}},
//      clips: [{op: trimmed|moved|added|removed|split|replaced, name, detail, before, after}],   thumbnails optional
//      grades: [{name, detail, before, after}], audio: [{name, detail, before, after}]}       before/after: URL or text
//   error                 when the agent could not finish the proposal
// ui: {expanded, confirmDiscard, revision (the last revision asked)}
CardFrame {
    id: card
    readonly property var p: payload || ({})
    readonly property string status: p.status || "open"
    // F: the card state is honoured: done, interrupted, cancelled, superseded (and a gone target or an unusable payload)
    // leave no live edit button; error keeps Preview / Try again / Discard (the unfinished version can be looked at)
    readonly property bool open: status === "open" && interactive
    // Preview and Discard stay reachable on a failed proposal, so its partial sequence can be inspected and removed
    readonly property bool actionable: status === "open" && (interactive || (cardState === "error" && !targetGone && payloadProblem.length === 0))
    // the agent is revising THIS proposal (set by the runtime from the revise task, or our own call in flight):
    // merging or deleting it now would take a half-made sequence. The global chat.busy is deliberately not used.
    readonly property bool revising: busyAction === "revise" || p.revising === true
    readonly property string waitTip: "Wait for the revision to finish"
    readonly property bool retried: ui && ui.retried === true
    // header state for an open proposal, at every width (CardFrame has no word for "live"; done/error keep its own)
    readonly property string openWord: !open ? "" : revising ? "Revising" : previewing ? "Previewing" : "Ready to review"
    headerExtras: UiText {
        visible: card.openWord.length > 0
        anchors.verticalCenter: parent ? parent.verticalCenter : undefined
        text: card.openWord
        color: card.previewing || card.revising ? Theme.agentMark : Theme.text3
    }
    readonly property var diff: p.diff || fetchedDiff
    readonly property var clips: diff && diff.clips ? diff.clips : []
    readonly property var grades: diff && diff.grades ? diff.grades : []
    readonly property var audio: diff && diff.audio ? diff.audio : []
    readonly property bool previewing: localPreview !== undefined ? localPreview : p.previewing === true
    property var localPreview: undefined     // optimistic Preview state until the payload confirms it
    property var fetchedDiff: null
    property string diffError: ""
    property string actionError: ""
    property string busyAction: ""           // preview | merge | discard | undo | revise
    readonly property int clipRows: 6

    title: "New version · " + (p.title || "change")
    subtitle: p.original ? "from ‘" + Labels.cutName(p.original) + "’" : ""
    summary: status === "merged" ? "Kept" + (durationText ? ": " + durationText : "") + (p.archivedAs ? "; you can go back to the one before" : "")
           : status === "discarded" ? "Let go; " + Labels.cutName(p.original || "your cut") + " is unchanged"
           : cardState === "error" ? (p.error || "This version isn't finished; your cut is unchanged.") : (p.summary || "")

    readonly property string durationText: diff && diff.duration && diff.duration.before
                                           ? Labels.cutName(p.original || "the cut") + " " + diff.duration.before + " → " + diff.duration.after : ""
    function clock(ms) { return ms ? Qt.formatTime(new Date(ms), "hh:mm") : "" }
    function opMark(op) { return ({ trimmed: "↔", moved: "⇄", added: "+", removed: "−", split: "│", replaced: "↻" })[op] || "•" }
    function opWord(op) { return ({ trimmed: "Trimmed", moved: "Moved", added: "Added", removed: "Removed", split: "Split", replaced: "Replaced" })[op] || op }
    function isPicture(v) { return typeof v === "string" && /^(file:|qrc:|image:|https?:|\.|\/)|\.(jpg|jpeg|png)$/i.test(v) }
    function countsText() {
        var parts = []
        if (clips.length) parts.push(clips.length + (clips.length === 1 ? " shot" : " shots"))
        if (grades.length) parts.push(grades.length + (grades.length === 1 ? " grade" : " grades"))
        if (audio.length) parts.push(audio.length + (audio.length === 1 ? " level" : " levels"))
        return parts.join(" · ")
    }
    // one path only: the request goes back to the agent through chat.send (itself traced); no card event, so the
    // runtime can never act on it twice. The failed proposal stays until the artist discards it.
    function retry() {
        if (retried || typeof chat === "undefined" || !chat) return
        saveUi({ retried: true })
        chat.send(p.request || p.title || "", [])
    }
    // plain words for the artist; the raw error goes to the tooltip (and the trace, through the tool call)
    property string actionErrorRaw: ""
    function fail(what, e) { actionError = card.artistError(e, what); actionErrorRaw = String(e); busyAction = "" }

    // ------------------------------------------------------------------ actions (all tool calls)
    function fetchDiff() {
        if (!p.proposalId || p.diff) return
        diffError = ""
        call("proposal.diff", { proposalId: p.proposalId }).then(function (r) {
            fetchedDiff = r
            if (typeof chat !== "undefined" && chat && cardId.length) chat.updateCard(cardId, { diff: r }, "")
        }, function (e) { diffError = String(e) || "error" })
    }
    function togglePreview() {
        if (!actionable || busyAction.length) return
        var show = !previewing
        actionError = ""; busyAction = "preview"; localPreview = show
        call("proposal.preview", { proposalId: p.proposalId, show: show }).then(function (r) {
            busyAction = ""
            if (typeof chat !== "undefined" && chat && cardId.length) chat.updateCard(cardId, { previewing: show }, "")
            localPreview = undefined
            emitEvent(show ? "preview" : "preview_off", { proposalId: p.proposalId })
        }, function (e) { localPreview = undefined; fail(show ? "Couldn't show the new version" : "Couldn't switch back", e) })
    }
    // set when a merge stopped because the original changed since this version was made: the next click merges anyway
    property bool mergeNeedsForce: false
    function merge() {
        if (!open || revising || busyAction.length) return
        var force = mergeNeedsForce
        actionError = ""; busyAction = "merge"; mergeNeedsForce = false
        call("proposal.merge", { proposalId: p.proposalId, force: force }).then(function (r) {
            busyAction = ""
            saveUi({ expanded: true, confirmDiscard: false })   // stay open so "Undo merge" is in reach
            if (typeof chat !== "undefined" && chat && cardId.length)
                chat.updateCard(cardId, { status: "merged", previewing: false, mergedAt: (r && r.mergedAt) || Date.now(),
                                          archivedAs: (r && r.archivedAs) || p.archivedAs || "" }, "done")
            emitEvent("merged", { proposalId: p.proposalId })
        }, function (e) {
            var msg = String(e)
            if (msg.indexOf("The original changed") === 0) {
                // a plain question, not a failure: say what would be lost; Merge becomes "Merge anyway"
                busyAction = ""; actionErrorRaw = msg; mergeNeedsForce = true
                actionError = msg.replace(/ Merge anyway \(force: true\), or discard this version and ask again\.$/, " Keep it anyway, or let it go and ask again.")
                return
            }
            fail("Couldn't keep it", e)
        })
    }
    function undoMerge() {
        if (status !== "merged" || busyAction.length) return
        actionError = ""; busyAction = "undo"
        call("proposal.undo_merge", { proposalId: p.proposalId }).then(function (r) {
            busyAction = ""
            if (typeof chat !== "undefined" && chat && cardId.length)
                chat.updateCard(cardId, { status: "open", mergedAt: null, archivedAs: null, mergeNote: null }, "live")
            emitEvent("merge_undone", { proposalId: p.proposalId })
        }, function (e) { fail("Couldn't go back; ⌘Z still works", e) })
    }
    function discard() {
        if (!actionable || (open && revising) || busyAction.length) return
        if (!(ui && ui.confirmDiscard)) { saveUi({ confirmDiscard: true }); return }
        actionError = ""; busyAction = "discard"
        call("proposal.discard", { proposalId: p.proposalId }).then(function (r) {
            busyAction = ""
            saveUi({ confirmDiscard: false, expanded: false })
            if (typeof chat !== "undefined" && chat && cardId.length)
                chat.updateCard(cardId, { status: "discarded", previewing: false, discardedAt: Date.now() }, "done")
            emitEvent("discarded", { proposalId: p.proposalId })
        }, function (e) { fail("Couldn't let it go", e) })
    }
    function revise(text) {
        if (busyAction.length) return
        actionError = ""; busyAction = "revise"
        saveUi({ revision: text })
        emitEvent("revise", { proposalId: p.proposalId, request: text })
        call("proposal.revise", { proposalId: p.proposalId, request: text }).then(function () {
            busyAction = ""; reviseField.clear()
            saveUi({ revision: text, revisionVia: "tool" })
        }, function (e) {
            busyAction = ""
            if (/unknown tool/i.test(String(e)) && typeof chat !== "undefined" && chat) {
                // no revise tool in this build: ask in the conversation instead, so the request is never lost
                reviseField.clear()
                saveUi({ revision: text, revisionVia: "chat" })
                chat.send("Change the new version ‘" + (p.title || Labels.cutName(p.sequence || "")) + "’: " + text, [])
            } else {
                saveUi({ revision: "" })   // keep the text in the field so it can be sent again
                fail("Could not ask for a revision", e)
            }
        })
    }
    Component.onCompleted: fetchDiff()
    onPayloadChanged: if (p && !p.diff && !fetchedDiff && !diffError.length) fetchDiff()

    // ------------------------------------------------------------------ body
    ColumnLayout {
        width: parent.width
        spacing: Theme.space4

        UiText {   // the plain summary, in the agent's voice
            Layout.fillWidth: true
            Layout.maximumWidth: Theme.bubbleMaxWidth
            visible: (card.p.summary || "").length > 0
            role: "agent"
            text: card.p.summary || ""
        }

        // before / after strips of the whole sequence
        GridLayout {
            Layout.fillWidth: true
            visible: !!(card.diff && card.diff.strips && card.diff.strips.after)
            columns: 2
            columnSpacing: Theme.space4
            rowSpacing: Theme.space2
            UiText { text: "Before"; role: "label"; Layout.preferredWidth: Theme.labelWidth / 1.5 }
            RowLayout {
                Layout.fillWidth: true
                FilmStrip {
                    Layout.fillWidth: true
                    mode: "strip"
                    source: card.diff && card.diff.strips && card.diff.strips.before ? card.diff.strips.before.source : ""
                    frames: card.diff && card.diff.strips && card.diff.strips.before ? (card.diff.strips.before.frames || 12) : 12
                }
                UiText { role: "value"; color: Theme.text2; text: card.diff && card.diff.duration ? card.diff.duration.before || "" : ""
                         Layout.preferredWidth: Theme.fieldWidth * 0.6; horizontalAlignment: Text.AlignRight }
            }
            UiText { text: "After"; role: "label"; color: Theme.textPrimary; Layout.preferredWidth: Theme.labelWidth / 1.5 }
            RowLayout {
                Layout.fillWidth: true
                FilmStrip {
                    Layout.fillWidth: true
                    mode: "strip"
                    source: card.diff && card.diff.strips && card.diff.strips.after ? card.diff.strips.after.source : ""
                    frames: card.diff && card.diff.strips && card.diff.strips.after ? (card.diff.strips.after.frames || 12) : 12
                }
                UiText { role: "value"; text: card.diff && card.diff.duration ? card.diff.duration.after || "" : ""
                         Layout.preferredWidth: Theme.fieldWidth * 0.6; horizontalAlignment: Text.AlignRight }
            }
        }

        // loading / failed diff
        RowLayout {
            Layout.fillWidth: true
            visible: !card.diff && card.open
            spacing: Theme.space3
            Spinner { running: parent.visible && !card.diffError.length; visible: running }
            Icon { name: "warning"; color: Theme.warn; visible: card.diffError.length > 0 }
            UiText {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: card.diffError.length ? "Could not list the changes. Preview still shows them on the timeline."
                                            : "Reading the changes…"
            }
            Button { visible: card.diffError.length > 0; small: true; variant: "quiet"; text: "Retry"
                     onClicked: { card.diffError = ""; card.fetchDiff() } }
        }

        // ---- clip changes: a virtualised list, six rows tall at most
        SectionHeader {
            Layout.fillWidth: true
            visible: card.clips.length + card.grades.length + card.audio.length > 0
            text: "Changes"
            detail: card.countsText()
        }
        ListView {
            id: clipList
            Layout.fillWidth: true
            visible: card.clips.length > 0
            readonly property int rowH: card.clips.some(function (c) { return card.isPicture(c.before) || card.isPicture(c.after) })
                                        ? Math.round(Theme.thumbHeight / 2.5) + Theme.space2 : Theme.rowHeight
            Layout.preferredHeight: Math.min(card.clips.length, card.clipRows) * rowH
            clip: true
            interactive: card.clips.length > card.clipRows
            boundsBehavior: Flickable.StopAtBounds
            model: card.clips
            delegate: Item {
                id: cr
                required property var modelData
                required property int index
                width: ListView.view.width
                height: clipList.rowH
                Rectangle { anchors.fill: parent; color: cr.index % 2 ? Theme.panelAlt : "transparent" }
                RowLayout {
                    anchors { fill: parent; leftMargin: Theme.space2; rightMargin: Theme.space2 }
                    spacing: Theme.space3
                    UiText {   // the operation as a mark, coloured only by meaning
                        Layout.preferredWidth: Theme.iconSize
                        horizontalAlignment: Text.AlignHCenter
                        role: "value"
                        text: card.opMark(cr.modelData.op)
                        color: cr.modelData.op === "removed" ? Theme.danger : cr.modelData.op === "added" ? Theme.ok : Theme.text2
                    }
                    UiText { text: card.opWord(cr.modelData.op); role: "label"; Layout.preferredWidth: Theme.labelWidth * 0.75; visible: !card.narrow }
                    UiText { text: cr.modelData.name || ""; role: "value"; Layout.preferredWidth: card.narrow ? Theme.labelWidth * 0.6 : Theme.labelWidth * 0.8; elide: Text.ElideRight }
                    UiText { text: (card.narrow ? card.opWord(cr.modelData.op) + (cr.modelData.detail ? " · " : "") : "") + (cr.modelData.detail || "")
                             role: "label"; color: Theme.text3; Layout.fillWidth: true; elide: Text.ElideRight }
                    FrameImage {
                        visible: clipList.rowH > Theme.rowHeight
                        readonly property bool has: card.isPicture(cr.modelData.before)
                        source: has ? cr.modelData.before : ""
                        Layout.preferredWidth: (clipList.rowH - Theme.space2) * 16 / 9
                        Layout.preferredHeight: clipList.rowH - Theme.space2
                        opacity: has ? (cr.modelData.op === "removed" ? Theme.dimmedOpacity : 1) : 0
                    }
                    Icon { visible: clipList.rowH > Theme.rowHeight; opacity: card.isPicture(cr.modelData.after) && card.isPicture(cr.modelData.before) ? 1 : 0; name: "chevron-right"; size: Theme.iconSize - 4; color: Theme.text3 }
                    FrameImage {
                        visible: clipList.rowH > Theme.rowHeight
                        readonly property bool has: card.isPicture(cr.modelData.after)
                        opacity: has ? 1 : 0
                        source: has ? cr.modelData.after : ""
                        Layout.preferredWidth: (clipList.rowH - Theme.space2) * 16 / 9
                        Layout.preferredHeight: clipList.rowH - Theme.space2
                    }
                }
            }
        }
        UiText {
            visible: card.clips.length > card.clipRows
            role: "meta"
            text: "Scroll for " + (card.clips.length - card.clipRows) + " more"
        }

        // ---- grade changes: small before / after pairs
        Flow {
            Layout.fillWidth: true
            visible: card.grades.length > 0
            spacing: Theme.space5
            Repeater {
                model: card.grades.slice(0, 6)      // a handful at most; the full list is on the timeline
                delegate: Column {
                    id: gp
                    required property var modelData
                    readonly property real fw: Math.max(Theme.gradeFrameMinWidth * 0.75, Math.min(Theme.thumbWidth * 0.75, (card.width - 2 * Theme.margin) / 2 / 2 - Theme.space4))
                    spacing: Theme.space1
                    Row {
                        spacing: Theme.space1
                        FrameImage { width: gp.fw; source: gp.modelData.before || ""; badge: "Before" }
                        FrameImage { width: gp.fw; source: gp.modelData.after || ""; badge: "After" }
                    }
                    UiText { width: 2 * gp.fw; role: "label"; color: Theme.textPrimary
                             text: (gp.modelData.name || "") + (gp.modelData.detail ? "  ·  " + gp.modelData.detail : "") }
                }
            }
        }

        // ---- audio changes: before -> after levels
        Column {
            Layout.fillWidth: true
            visible: card.audio.length > 0
            Repeater {
                model: card.audio.slice(0, 8)
                delegate: KeyValueRow {
                    required property var modelData
                    width: parent.width
                    key: modelData.name || ""
                    value: (modelData.before || "") + "  →  " + (modelData.after || "") + (modelData.detail ? "   " + modelData.detail : "")
                    by: ""
                }
            }
        }

        // ---- the state afterwards
        Rectangle {
            Layout.fillWidth: true
            visible: card.status !== "open" || card.cardState === "error"
            implicitHeight: stateRow.implicitHeight + 2 * Theme.space3
            radius: Theme.radiusSmall
            color: Theme.panelAlt
            Rectangle { width: Theme.stripeWidth; height: parent.height
                        color: card.cardState === "error" ? Theme.danger : card.status === "merged" ? Theme.ok : Theme.text3 }
            RowLayout {
                id: stateRow
                x: Theme.space4; y: Theme.space3
                width: parent.width - Theme.space4 - Theme.space3
                spacing: Theme.space3
                Icon { name: card.cardState === "error" ? "warning" : card.status === "merged" ? "merge" : "discard"
                       color: card.cardState === "error" ? Theme.danger : card.status === "merged" ? Theme.ok : Theme.text2 }
                UiText {
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    color: Theme.textPrimary
                    text: card.cardState === "error" ? (card.p.error || "I couldn't finish this version; your cut is unchanged. Try again")
                        : card.status === "merged" ? "Kept at " + card.clock(card.p.mergedAt) + ". "
                                                     + (card.p.archivedAs ? "The one before is put aside as ‘" + card.p.archivedAs + "’." : "")
                                                     + (card.p.mergeNote ? " " + card.p.mergeNote : "")
                        : "Let go at " + card.clock(card.p.discardedAt) + ". ‘" + (card.p.original || "The original") + "’ is unchanged."
                }
                Button {
                    visible: card.status === "merged"
                    text: "Go back to before"
                    icon: "undo"
                    busy: card.busyAction === "undo"
                    tooltip: "Bring back the previous version"
                    onClicked: card.undoMerge()
                }
            }
        }

        UiText {   // what went wrong with the last action, and what still works
            Layout.fillWidth: true
            visible: card.actionError.length > 0
            wrapMode: Text.Wrap
            color: Theme.danger
            text: card.actionError
        }
        Details {   // the raw cause of that failure: only here, never in a tooltip (VOCABULARY.md, item f)
            Layout.fillWidth: true
            visible: card.actionErrorRaw.length > 0 && card.actionError.length > 0
            text: card.actionErrorRaw
        }

        // ---- ask for a revision of this proposal
        PromptField {
            id: reviseField
            Layout.fillWidth: true
            visible: card.open
            placeholder: "Ask for a change to this version"
            sendTooltip: "Ask for a revision"
            busy: card.busyAction === "revise"
            onSubmitted: (t) => card.revise(t)
        }
        UiText {
            Layout.fillWidth: true
            visible: card.open && card.ui && (card.ui.revision || "").length > 0
            role: "label"
            color: Theme.text3
            elide: Text.ElideRight
            text: (card.ui && card.ui.revisionVia === "chat" ? "Asked in the conversation: “" : "Asked: “") + (card.ui ? card.ui.revision || "" : "") + "”"
        }

        // ---- Preview / Discard / Merge
        RowLayout {
            Layout.fillWidth: true
            visible: card.actionable
            spacing: Theme.space3
            Button {
                text: card.previewing ? "Show your cut" : "Play it"
                icon: "preview"
                checkable: false
                checked: card.previewing
                busy: card.busyAction === "preview"
                tooltip: card.previewing ? "Back to ‘" + Labels.cutName(card.p.original || "your cut") + "’"
                                         : "Play the new version in the viewer"
                onClicked: card.togglePreview()
            }
            UiText {
                visible: card.previewing && !card.narrow && card.open
                text: "Showing the new version"
                color: Theme.agentMark
            }
            Item { Layout.fillWidth: true }
            Button {   // a failed proposal: let the agent start over from the original
                visible: card.cardState === "error" && !(card.ui && card.ui.confirmDiscard)
                text: "Try again"
                icon: card.narrow ? "" : "reset"
                primary: true
                enabled: !card.retried
                tooltip: card.retried ? "Asked again in the conversation" : "Ask for this version again"
                onClicked: card.retry()
            }
            UiText {
                visible: card.ui && card.ui.confirmDiscard === true
                text: card.narrow ? "Let it go?" : "Let this version go?"
                color: Theme.text2
            }
            Button {
                visible: card.ui && card.ui.confirmDiscard === true
                text: "Not now"
                variant: "quiet"
                onClicked: card.saveUi({ confirmDiscard: false })
            }
            Button {
                text: "Let it go"
                icon: card.ui && card.ui.confirmDiscard ? "" : "discard"
                destructive: true
                busy: card.busyAction === "discard"
                enabled: (card.busyAction === "" || card.busyAction === "discard") && !(card.open && card.revising)
                tooltip: card.open && card.revising ? card.waitTip
                       : card.cardState === "error" ? "Let the unfinished version go; your cut stays as it is"
                       : "Let this version go; your cut stays as it is"
                onClicked: card.discard()
            }
            Button {
                visible: card.open && !(card.ui && card.ui.confirmDiscard)
                text: card.mergeNeedsForce ? "Keep it anyway" : "Keep this version"
                icon: "merge"
                primary: true
                busy: card.busyAction === "merge"
                enabled: (card.busyAction === "" || card.busyAction === "merge") && !card.revising
                tooltip: card.revising ? card.waitTip : "Make this your cut; you can go back to the one before"
                onClicked: card.merge()
            }
        }
    }
}
