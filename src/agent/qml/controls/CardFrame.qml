/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "Tools.js" as Tools

// The root type of every card (cards/<Kind>Card.qml): a docked inspector section.
//   [stripe][>][icon] Title   meta / applies-to ............ [state] [actions] [pin]
//   body (the card's content, the default property)
// The chat sets the "set by the chat" properties; the card puts its content inside and reports its height through
// implicitHeight, which follows the content and animates on collapse / expand. See src/agent/DESIGN.md.
//   CardFrame { title: "Audio levels"; subtitle: "String-out shoot 2"; summary: "Normalised 14 clips to -23 LUFS"
//               ColumnLayout { width: parent.width; ... } }
Rectangle {
    id: frame
    // VoiceOver: each card is a group named by its title; its title bar is the button that folds it
    Accessible.role: Accessible.Grouping
    Accessible.name: frame.title + (frame.subtitle.length ? ", " + frame.subtitle : "")
    Accessible.description: frame.expanded ? "" : frame.summary
    // ---- set by the chat (read only for the card)
    property string cardId: ""
    property string kind: ""
    property var payload: ({})
    // the keys a focused control handles are not taken by the editor's shortcuts (ChatController::eventFilter, E)
    readonly property bool takesKeys: true
    property string cardState: "live"     // live | pending | running | done | superseded | error | interrupted
    property var ui: ({})                 // this card's persisted UI state (see saveUi)
    property string taskId: ""
    property bool agentBusy: false        // the agent is working (chat.busy)
    // ---- set by the card
    property string title: payload && payload.title ? payload.title : kind
    property string subtitle: payload && payload.subtitle ? payload.subtitle : ""   // the meta line: what it applies to
    property string summary: payload && payload.summary ? payload.summary : ""      // the one-line outcome when collapsed
    property string icon: payload && payload.icon ? payload.icon : (kind.length ? kind : "placeholder")
    property bool showHeader: true
    property bool collapsible: true
    property bool pinnable: true
    property bool standInCard: false      // CollapsedCard: a header-only stand-in for a folded card
    property bool busyOverlay: false      // the body is being recomputed: dims it under a spinner (input still passes)
    property string busyText: ""
    property bool animateAppear: true     // the chat sets false for delegates re-created by scrolling
    property int bodyPadding: Theme.margin
    // expanded: persisted in ui.expanded; by default finished cards (done, superseded) collapse to their outcome line
    property bool expanded: ui && ui.expanded !== undefined ? ui.expanded : !(cardState === "done" || cardState === "superseded")
    property bool pinned: ui && ui.pinned === true
    // true while one of this card's own tool calls is in flight (managed by call())
    readonly property bool pending: _cfInFlight > 0
    // cards must not offer edits when their state is final, when their target is gone or their payload is unusable
    readonly property bool interactive: (cardState === "live" || cardState === "pending" || cardState === "running")
                                        && !targetGone && payloadProblem.length === 0

    // ---- the truth (README 2.9): what the card shows follows its target, whoever changed it
    // the sequence (uuid) the card shows; payload.sequence as a string or {uuid}. A card may set it.
    property string targetSequence: {
        var s = payload ? payload.sequence : undefined
        return typeof s === "string" ? s : (s && s.uuid ? String(s.uuid) : "")
    }
    property var targetClipIds: []        // timeline clip ids the card shows (set by the card); [] = the whole sequence
    property bool restored: false         // set by the chat: the card was saved by an earlier session (C)
    property bool targetGone: false       // the target no longer exists here: the card is a read-only record (B)
    property string goneText: ""          // one plain sentence why
    property string goneActionText: ""    // an action that makes sense ("Show the current version"); "" = none
    signal goneAction()                   // the artist pressed goneActionText
    // the project changed in a way that may concern this card (debounced): re-read what you show, keep an edit of your
    // own that is in flight (change: the chat's projectChanged; change.cause undo | redo | edit | document | clear)
    signal targetUpdated(var change)
    // the payload check (D): the fields this kind needs, from Tools.requiredFields(kind) unless the card sets it
    property var requiredFields: Tools.requiredFields(kind)
    readonly property string payloadProblem: Tools.payloadProblem(kind, payload, requiredFields)
    // a tool error in words for the artist (agent-facing texts never reach the artist); marks the target gone when the
    // error says so. Use in rejections: function (e) { status = card.artistError(e, "Could not apply the gain") }
    function artistError(e, what) {
        var r = Tools.artistError(e)
        if (r.gone) markGone(r.text, "")
        // the raw cause is never in the sentence: it goes to this card's Details (title bar) and the trace
        errorDetails = r.details || ""
        return what && what.length ? what + ": " + r.text.charAt(0).toLowerCase() + r.text.slice(1) : r.text
    }
    // the technical truth of the last failure of this card (raw tool error), shown in its Details only
    property string errorDetails: ""
    function markGone(text, actionText) {
        goneText = text || "What this showed is no longer in the cut."
        goneActionText = actionText || ""
        targetGone = true
    }
    function clearGone() { targetGone = false; goneText = ""; goneActionText = "" }
    property var _cfChange: null
    function _cfMerge(c) {
        if (!_cfChange) { _cfChange = c; return }
        // keep the strongest cause: anything coarse (undo, document) wins over an edit list
        if (c.cause !== "edit" || _cfChange.cause !== "edit") _cfChange = c.cause !== "edit" ? c : _cfChange
        else {
            var m = { cause: "edit", sequences: {} }
            for (var k in _cfChange.sequences || {}) m.sequences[k] = _cfChange.sequences[k]
            for (var k2 in c.sequences || {}) m.sequences[k2] = (m.sequences[k2] || []).concat(c.sequences[k2])
            m.closed = (_cfChange.closed || []).concat(c.closed || [])
            m.binChanged = !!(_cfChange.binChanged || c.binChanged)
            _cfChange = m
        }
    }
    function _cfConcerns(c) {
        if (!c || c.cause !== "edit") return true           // undo / redo / document / sequences: anything may have changed
        if (targetGone) return true                          // a gone card looks again on every change (it may be back)
        var key = targetSequence.replace(/[{}]/g, "")          // the trace keys sequences without braces
        if ((c.closed || []).indexOf(key) >= 0) return true
        if (c.binChanged) return true
        if (!key.length) return true
        var ids = (c.sequences || {})[key]
        if (ids === undefined) return false
        if (!targetClipIds || !targetClipIds.length) return true
        for (var i = 0; i < ids.length; ++i)
            if (targetClipIds.indexOf(Number(ids[i])) >= 0 || targetClipIds.indexOf(String(ids[i])) >= 0) return true
        return false
    }
    property int projectChanges: 0        // how many project changes reached this card (tests)
    function _cfOnProjectChanged(c) {
        projectChanges++
        if (standInCard || !cardId.length) return
        if (!_cfConcerns(c)) return
        _cfMerge(c)
        changeTimer.restart()
    }
    Timer { id: changeTimer; interval: 150
            onTriggered: { var c = frame._cfChange; frame._cfChange = null; frame.verifyTarget(c)
                           // an undo / redo / document switch is announced at once, before every model has applied it (an
                           // effect's parameters follow a moment later): look once more when it has settled
                           if (c && c.cause !== "edit") { frame._cfSettleChange = c; settleTimer.restart() } } }
    property var _cfSettleChange: null
    Timer { id: settleTimer; interval: 700
            onTriggered: { var c = frame._cfSettleChange; frame._cfSettleChange = null; if (c) frame.verifyTarget(c) } }
    Connections {
        target: typeof chat !== "undefined" ? chat : null
        ignoreUnknownSignals: true
        function onProjectChanged(change) { frame._cfOnProjectChanged(change) }
    }
    // Does the target still exist? Read-only queries (they pass between chunks); then targetUpdated for the card.
    // A target that is not found is looked for again a few times (0.5 to 8 s): right after a start the document may
    // still be loading (C); every later change of the project looks again too (_cfConcerns).
    property int _cfRetries: 0
    Timer { id: retryTimer; repeat: false
            onTriggered: frame.verifyTarget(frame._cfRetryChange) }
    property var _cfRetryChange: null
    function _cfNotFound(text, change) {
        frame.markGone(text, "")
        if (frame._cfRetries < 5) {
            frame._cfRetryChange = change || ({ cause: "restored" })
            retryTimer.interval = 500 * Math.pow(2, frame._cfRetries)
            frame._cfRetries++
            retryTimer.restart()
        }
    }
    function _cfRetryLater(change) {
        if (_cfRetries >= 5) return
        _cfRetryChange = change || ({ cause: "restored" })
        retryTimer.interval = 500 * Math.pow(2, _cfRetries); _cfRetries++; retryTimer.restart()
    }
    // C: the stable identity of each target clip (bin clip, track, position, source in), kept in ui.targetKeys while
    // the card is live; after a restart (new ids) or when an id now names another clip, the clips are found again by it
    // and the payload's ids are rewritten (Tools.remapClipIds)
    // bin ids are per session too, so the key is the clip's name (its media), track, position and source in
    function _cfKeyOf(c) { return { name: String(c.name || ""), bin: String(c.bin), track: String(c.track || ""), position: Number(c.position), "in": Number(c["in"] || 0) } }
    function _cfCheckClips(clips, change) {
        var byId = {}
        for (var i = 0; i < clips.length; ++i) byId[String(clips[i].id)] = clips[i]
        var keys = (ui && ui.targetKeys) || {}
        var ids = targetClipIds.map(String)
        var missing = ids.filter(function (id) { return !byId[id] || (keys[id] && String(byId[id].name || "") !== keys[id].name) })
        // only when ids may have been reassigned (a restart, a document reopened); within a session a missing id is a
        // deleted clip, and another use of the same bin clip is not this card's target
        var reassigned = frame.restored || (change && (change.cause === "document" || change.cause === "restored"))
        if (missing.length && reassigned) {
            var map = {}, binMap = {}, used = {}, ok = true
            for (var m = 0; m < missing.length && ok; ++m) {
                var k = keys[missing[m]]
                if (!k) { ok = false; break }
                var best = null
                for (var j = 0; j < clips.length; ++j) {
                    var c = clips[j]
                    if (String(c.name || "") !== k.name || used[c.id] || (k.track.length && String(c.track) !== k.track)) continue
                    if (ids.indexOf(String(c.id)) >= 0 && missing.indexOf(String(c.id)) < 0) continue
                    if (Number(c.position) !== k.position || Number(c["in"] || 0) !== k["in"]) continue   // exactly where it was
                    best = { c: c }; break
                }
                if (!best) { ok = false; break }
                used[best.c.id] = true
                map[missing[m]] = best.c.id
                if (k.bin !== String(best.c.bin)) binMap[k.bin] = String(best.c.bin)
            }
            if (ok && Object.keys(map).length) {
                var r = Tools.remapClipIds(payload, map, binMap)
                var nk = {}
                for (var oid in keys) {
                    var kk = JSON.parse(JSON.stringify(keys[oid]))
                    if (binMap[kk.bin] !== undefined) kk.bin = binMap[kk.bin]
                    nk[map[oid] !== undefined ? String(map[oid]) : oid] = kk
                }
                saveUi({ targetKeys: nk })
                if (Object.keys(r.changed).length && typeof chat !== "undefined" && chat) chat.updateCard(cardId, r.changed, "")
                _cfFound()
                targetUpdated(change || ({ cause: "restored" }))
                return
            }
        }
        if (missing.length) {
            if (missing.length === ids.length && typeof frame.relocateTarget === "function") {
                frame.relocateTarget(function (found) {
                    if (found) { frame._cfFound(); frame.targetUpdated(change || ({ cause: "restored" })) }
                    else frame._cfNotFound(ids.length > 1 ? "These shots are no longer in the cut."
                                                        : "This shot is no longer in the cut.", change)
                })
                return
            }
            if (missing.length === ids.length) {
                _cfNotFound(ids.length > 1 ? "These shots are no longer in the cut." : "This shot is no longer in the cut.", change)
                return
            }
        }
        // remember where the target clips are (only when it changed: no ui churn)
        var nk2 = {}, same = true
        for (var q = 0; q < ids.length; ++q) if (byId[ids[q]]) {
            nk2[ids[q]] = _cfKeyOf(byId[ids[q]])
            if (JSON.stringify(keys[ids[q]]) !== JSON.stringify(nk2[ids[q]])) same = false
        }
        if (!same || Object.keys(keys).length !== Object.keys(nk2).length) saveUi({ targetKeys: nk2 })
        _cfFound()
        if (change) targetUpdated(change)
    }
    function _cfFound() { _cfRetries = 0; retryTimer.stop(); if (targetGone) clearGone() }
    function verifyTarget(change) {
        if (typeof chat === "undefined" || !chat) { if (change) targetUpdated(change); return }
        if (!targetSequence.length) {
            // no sequence named: the clips are looked for in the active sequence
            if (!targetClipIds || !targetClipIds.length) { if (change) targetUpdated(change); return }
            Tools.call(chat, "sequence.get", { effects: false }, { taskId: taskId, origin: "qml:" + kind + ":verify" }).then(function (g) {
                frame._cfCheckClips(g && g.clips || [], change)
            }, function () { frame._cfRetryLater(change) })
            return
        }
        Tools.call(chat, "sequence.list", {}, { taskId: taskId, origin: "qml:" + kind + ":verify" }).then(function (r) {
            var found = null
            var list = r && r.sequences || []
            for (var i = 0; i < list.length; ++i)
                if (String(list[i].uuid || "").replace(/[{}]/g, "") === frame.targetSequence.replace(/[{}]/g, "")) found = list[i]
            if (!found) { frame._cfNotFound("This cut isn't open right now.", change); return }
            if (found.proposalState === "discarded") { frame.markGone("This version was let go.", ""); return }
            if (found.proposalState === "merged" && frame.payload && frame.payload.proposalId) {
                frame.markGone("You kept this version: it is your cut now.", ""); return }
            if (!frame.targetClipIds || !frame.targetClipIds.length) {
                frame._cfFound(); if (change) frame.targetUpdated(change); return
            }
            Tools.call(chat, "sequence.get", { sequence: frame.targetSequence, effects: false },
                       { taskId: taskId, origin: "qml:" + kind + ":verify" }).then(function (g) {
                frame._cfCheckClips(g && g.clips || [], change)
            }, function () { frame._cfRetryLater(change) })
        }, function () { frame._cfRetryLater(change) })   // no document yet (loading): look again shortly
    }
    readonly property bool narrow: width < Theme.narrowWidth
    default property alias content: body.data
    property alias headerExtras: extras.data
    property alias actions: extras.data
    property int _cfInFlight: 0
    signal pinToggled(bool pinned)
    signal expandToggled(bool expanded)

    // Call a tool as the user, tagged with this card's task. Returns a promise.
    function call(tool, args) {
        _cfInFlight++
        var p = Tools.call(chat, tool, args, { taskId: taskId, origin: "qml:" + kind + " card:" + cardId })
        p.then(function () { frame._cfInFlight-- }, function () { frame._cfInFlight-- })
        return p
    }
    // The same, for a refinement the card does not wait for (an exact frame replacing a fast one already shown): it does
    // not count as pending, so the card reads as complete as soon as what it needs is on screen.
    function backgroundCall(tool, args) {
        return Tools.call(chat, tool, args, { taskId: taskId, origin: "qml:" + kind + " card:" + cardId })
    }
    // Persist UI state (shallow merge); it comes back as ui after a restart.
    function saveUi(patch) { if (typeof chat !== "undefined" && chat && cardId.length) chat.setCardUi(cardId, patch) }
    // Tell the agent what the artist did here (a choice, a selection); traced.
    function emitEvent(name, data) { if (typeof chat !== "undefined" && chat) chat.cardEvent(cardId, name, data || ({})) }
    function setExpanded(e) {
        if (!collapsible) return
        expanded = e
        // folding keeps the header as shown, so the chat can stand in a header-only card for it (CollapsedCard)
        saveUi(e ? { expanded: e } : { expanded: e, lastTitle: title, lastSubtitle: subtitle, lastSummary: summary })
        expandToggled(e)
    }
    // a card folded by default (finished) records its header once, for the same reason
    function _cfRecordHeader() {
        if (expanded || !cardId.length || standInCard) return
        if (ui && ui.lastTitle === title && ui.lastSubtitle === subtitle && ui.lastSummary === summary) return
        saveUi({ lastTitle: title, lastSubtitle: subtitle, lastSummary: summary })
    }
    // a Timer, not Qt.callLater: it dies with the card (a card destroyed in between must not be called)
    Timer { id: headerTimer; interval: 0; onTriggered: frame._cfRecordHeader() }
    onExpandedChanged: if (!expanded) headerTimer.restart()
    onSummaryChanged: if (!expanded) headerTimer.restart()
    // the chat must hear of the pin before the ui change replaces this delegate (loader-1)
    function setPinned(p) { pinned = p; pinToggled(p); saveUi({ pinned: p }) }

    readonly property string stateWord: ({ pending: "Waiting for you", running: "Working", done: "Done", error: "Failed",
                                           superseded: "Replaced", interrupted: "Interrupted",
                                           cancelled: "Cancelled" })[cardState] || (cardState === "live" ? "" : "Closed")

    implicitWidth: Theme.cardMaxWidth
    implicitHeight: (showHeader ? bar.height : 0) + clipper.height
    radius: Theme.radiusCard          // [duet] action card: large radius, hairline border
    color: Theme.cardSurface
    border.width: Theme.borderWidth
    border.color: Theme.cardBorder
    clip: true
    opacity: (cardState === "superseded" ? Theme.dimmedOpacity : 1) * appearOpacity
    property real appearOpacity: 1
    property real appearShift: 0
    transform: Translate { y: frame.appearShift }
    // inView: some of the card is inside the conversation's viewport (a delegate in the list's cache buffer is visible
    // but off screen). Cards gate their periodic animations on it (perf-3). Pinned cards and previews count as in view.
    property Item _cfView: null
    // the conversation's visible height and what the card's frame takes around its body: a card whose body must be seen
    // whole (a picture with its controls) sizes itself from these (0 = not in a conversation)
    // (the part clear of the "Latest" band: the list's bottomMargin is that band's height, kept whether it shows or not,
    // so a card never changes size when the band comes and goes)
    readonly property real viewHeight: _cfView ? _cfView.height - _cfView.bottomMargin : 0
    readonly property real frameChrome: (showHeader ? bar.height : 0) + 2 * bodyPadding
    readonly property bool inView: {
        if (!visible) return false
        var v = _cfView
        if (!v) return true
        var cy = v.contentY, vh = v.height              // dependencies: re-evaluated as the list scrolls or resizes
        var p = frame.mapToItem(v, 0, 0)
        return p.y + frame.height > 0 && p.y < vh
    }
    Component.onCompleted: {
        for (var it = frame.parent; it; it = it.parent) if (it.objectName === "messageList") { _cfView = it; break }
        if (animateAppear && Theme.motionScale > 0) appear.start()
        if (!expanded) headerTimer.restart()
        // a card restored from the saved conversation, or any card with a target: check it now (C)
        if (!standInCard && cardId.length && (targetSequence.length || targetClipIds.length) && interactiveState) verifyTimer.start()
    }
    readonly property bool interactiveState: cardState === "live" || cardState === "pending" || cardState === "running"
    // the target often arrives after creation (a card posted while loading, then updated): verify it when it is named
    onTargetSequenceChanged: if (!standInCard && cardId.length && interactiveState) verifyTimer.restart()
    property string _cfIdsSeen: ""
    onTargetClipIdsChanged: {
        var k = JSON.stringify(targetClipIds || [])
        if (k === _cfIdsSeen) return
        _cfIdsSeen = k
        if (!standInCard && cardId.length && interactiveState && targetClipIds.length) verifyTimer.restart()
    }
    Timer { id: verifyTimer; interval: 50; onTriggered: frame.verifyTarget(frame.restored ? ({ cause: "restored" }) : null) }
    ParallelAnimation {
        id: appear
        NumberAnimation { target: frame; property: "appearOpacity"; from: 0; to: 1; duration: Theme.duration; easing.type: Theme.easing }
        NumberAnimation { target: frame; property: "appearShift"; from: Theme.appearRise; to: 0; duration: Theme.duration; easing.type: Theme.easing }
    }

    // ---------------------------------------------------------------- title bar
    FocusScope {
        id: bar
        Accessible.role: Accessible.Button
        Accessible.name: frame.title + (frame.expanded ? ", expanded" : ", collapsed")
        Accessible.focusable: true
        Accessible.onPressAction: frame.setExpanded(!frame.expanded)
        visible: frame.showHeader
        width: parent.width
        height: frame.showHeader ? Theme.titleBarHeight : 0
        activeFocusOnTab: frame.collapsible
        Keys.onSpacePressed: frame.setExpanded(!frame.expanded)
        Keys.onRightPressed: if (!frame.expanded) frame.setExpanded(true)
        Keys.onLeftPressed: if (frame.expanded) frame.setExpanded(false)
        Rectangle { anchors.fill: parent; color: barMouse.containsMouse && frame.collapsible ? Theme.controlHover : Theme.cardSurface
                    Behavior on color { ColorAnimation { duration: Theme.durationFast } } }
        Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: Theme.borderWidth; color: Theme.hairline; visible: clipper.height > 0 }
        Rectangle {   // the state stripe
            width: Theme.stripeWidth; height: parent.height
            color: Theme.stateColor(frame.cardState)
            Behavior on color { ColorAnimation { duration: Theme.duration } }
        }
        MouseArea { id: barMouse; anchors.fill: parent; hoverEnabled: true; enabled: frame.collapsible
                    onClicked: { bar.forceActiveFocus(); frame.setExpanded(!frame.expanded) } }
        RowLayout {
            anchors { fill: parent; leftMargin: Theme.space3; rightMargin: Theme.space2 }
            spacing: Theme.space2
            Icon {
                visible: frame.collapsible
                name: "chevron-right"; size: Theme.iconSize - 4
                color: Theme.text2
                rotation: frame.expanded ? 90 : 0
                Behavior on rotation { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
            }
            Rectangle {   // [duet] the action card's icon on a small rounded square
                Layout.preferredWidth: Theme.iconSizeLarge; Layout.preferredHeight: Theme.iconSizeLarge
                radius: Theme.radiusLarge
                color: Theme.rowSelected
                Icon { anchors.centerIn: parent; name: frame.icon; visible: !kindSpinner.running
                       color: frame.cardState === "error" ? Theme.danger : Theme.text2 }
                Spinner { id: kindSpinner; anchors.centerIn: parent; running: (frame.pending || frame.cardState === "running") && frame.inView; color: Theme.agentMark }
            }
            UiText {
                id: titleText
                text: frame.title
                role: "title"
                Layout.maximumWidth: Math.max(Theme.thumbWidth / 2, bar.width * 0.55)
            }
            UiText {   // meta line when expanded, outcome when collapsed
                Layout.fillWidth: true
                text: !frame.expanded && frame.summary.length ? frame.summary : frame.subtitle
                color: !frame.expanded && frame.summary.length ? Theme.textPrimary : Theme.text3
                font.features: { "tnum": 1 }
            }
            UiText {
                visible: frame.stateWord.length > 0 && !(frame.cardState === "done" && !frame.expanded && frame.summary.length)
                text: frame.stateWord
                color: frame.cardState === "error" ? Theme.danger : frame.cardState === "interrupted" ? Theme.warn
                     : frame.cardState === "running" ? Theme.agentMark : Theme.text3
            }
            Row { id: extras; spacing: Theme.space1; Layout.alignment: Qt.AlignVCenter }
            // Details of the last failure (DESIGN.md 14.1): an overlay under the bar, so the card never changes height
            IconButton {
                objectName: "cardErrorDetails"
                visible: frame.errorDetails.length > 0
                icon: "info"
                small: true
                checked: errPlate.visible
                tooltip: "Details"
                onClicked: errPlate.visible = !errPlate.visible
            }
            IconButton {
                visible: frame.pinnable && (barMouse.containsMouse || frame.pinned || activeFocus || hovered)
                icon: frame.pinned ? "pinned" : "pin"
                small: true
                checked: frame.pinned
                tooltip: frame.pinned ? "Unpin" : "Pin above the conversation"
                onClicked: frame.setPinned(!frame.pinned)
            }
        }
        Rectangle { anchors.fill: parent; color: "transparent"; radius: Theme.radius; border.width: Theme.focusWidth
                    border.color: Theme.focusRing; visible: bar.activeFocus && Theme.keyboardFocus }
    }

    Rectangle {
        id: errPlate
        visible: false
        z: 20
        anchors.top: bar.bottom
        anchors.right: frame.right
        anchors.rightMargin: Theme.space3
        width: Math.min(frame.width - 2 * Theme.space3, errText.implicitWidth + 2 * Theme.space3)
        height: errText.implicitHeight + 2 * Theme.space3
        radius: Theme.radius
        color: Theme.field
        border.width: Theme.borderWidth
        border.color: Theme.hairline
        TextEdit {
            id: errText
            objectName: "cardErrorDetailsText"
            x: Theme.space3; y: Theme.space3
            width: Math.min(implicitWidth, frame.width - 4 * Theme.space3)
            readOnly: true
            selectByMouse: true
            wrapMode: TextEdit.WrapAnywhere
            text: frame.errorDetails
            font.family: Theme.monoFamily
            font.pixelSize: Theme.fontSizeMono
            color: Theme.text2
        }
        onVisibleChanged: if (!visible && frame.errorDetails.length === 0) visible = false
    }

    // ---------------------------------------------------------------- body
    Item {
        id: clipper
        anchors.top: frame.showHeader ? bar.bottom : frame.top
        width: parent.width
        clip: true
        height: frame.expanded || !frame.collapsible || !frame.showHeader
                ? notice.height + (frame.payloadProblem.length ? 0 : body.implicitHeight) + 2 * frame.bodyPadding : 0
        Behavior on height { NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
        // B / D: a card whose target is gone, or whose payload cannot work, says so in one sentence above its content
        Item {
            id: notice
            readonly property string text: frame.payloadProblem.length ? frame.payloadProblem : frame.targetGone ? frame.goneText : ""
            x: frame.bodyPadding
            y: frame.bodyPadding
            width: parent.width - 2 * frame.bodyPadding
            height: text.length ? noticeRow.implicitHeight + Theme.space3 : 0
            visible: text.length > 0
            objectName: "cardNotice"
            Rectangle {
                width: parent.width; height: noticeRow.implicitHeight
                radius: Theme.radius
                color: Theme.control
                Row {
                    id: noticeRow
                    x: Theme.space3
                    width: parent.width - 2 * Theme.space3
                    spacing: Theme.space3
                    topPadding: Theme.space2; bottomPadding: Theme.space2
                    Icon { name: "warning"; color: frame.payloadProblem.length ? Theme.danger : Theme.warn; anchors.verticalCenter: parent.verticalCenter }
                    UiText {
                        objectName: "cardNoticeText"
                        width: parent.width - Theme.iconSize - Theme.space3 - (goneBtn.visible ? goneBtn.width + Theme.space3 : 0)
                        wrapMode: Text.WordWrap
                        text: notice.text
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    ChatButton {
                        id: goneBtn
                        visible: frame.targetGone && !frame.payloadProblem.length && frame.goneActionText.length > 0
                        text: frame.goneActionText
                        anchors.verticalCenter: parent.verticalCenter
                        onClicked: frame.goneAction()
                    }
                }
            }
        }
        Item {
            id: body
            x: frame.bodyPadding
            y: frame.bodyPadding + notice.height
            width: parent.width - 2 * frame.bodyPadding
            implicitHeight: childrenRect.height
            height: implicitHeight
            opacity: frame.expanded || !frame.collapsible || !frame.showHeader ? (frame.busyOverlay ? Theme.dimmedOpacity : 1) : 0
            visible: clipper.height > 0 && frame.payloadProblem.length === 0   // folded / unusable: nothing of the body is drawn
            Behavior on opacity { NumberAnimation { duration: Theme.durationFast; easing.type: Theme.easing } }
        }
        Rectangle {   // busy plate: readable over pictures
            visible: frame.busyOverlay && clipper.height > 0
            anchors.centerIn: parent
            width: busyRow.implicitWidth + 2 * Theme.space5
            height: Theme.controlHeightLarge
            radius: Theme.radiusLarge
            color: Theme.scrim
            Row {
                id: busyRow
                anchors.centerIn: parent
                spacing: Theme.space3
                Spinner { running: parent.visible; anchors.verticalCenter: parent.verticalCenter; color: Theme.textPrimary }
                UiText { text: frame.busyText; color: Theme.textPrimary; visible: text.length > 0; anchors.verticalCenter: parent.verticalCenter }
            }
        }
    }
}
