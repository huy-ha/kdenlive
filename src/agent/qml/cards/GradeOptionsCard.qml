/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "../views/grade"
import "../controls/Tools.js" as Tools

// Grade options: rows are options (A = the neutral technical grade, then looks), columns are frames from several shots
// of the scene; every cell is a live GradedFrame (a log frame through the option's LUT for that clip).
//
// payload {
//   title, subtitle, scene,
//   target:  {kind: "sequence" | "proposal", id, label}          what choosing a row applies to
//   clips:   [{id, name, frame: URL of a log frame, pixelAspect (1.6 = anamorphic, cached squeezed), tc}]
//   options: [{id, letter, name, description, kind: "technical" | "look",
//              grades: {clipId: grade dict}  or  grade: grade dict   (live LUTs through the GradeService when present)
//              luts:   {clipId: {image, size}} or lut: {image, size} (LUT images: the fallback, and the preview's path)
//              state: "" | "baking" | "pending" | "error", error, refinedFrom: "B", prompt, requestId}]
//   selected: option id the agent SUGGESTS (shown as a "Suggested" tag, never as the yellow outline)
//   applied: {option, target, clips} | null   the option applied to the target (the source of truth; the apply handler
//            updates it, also after undo / merge, with a new value such as {option: "", undone: true})
// }
// clips[i].clipIds (timeline clip ids of that shot in the target sequence) let the card apply through grade.set when
// grade.apply_option is not registered.
// Relative URLs are resolved against this file (fixtures); the application passes file:// URLs.
//
// Tools: grade.apply_option (fallback grade.set per shot), grade.refine, grade.more_options (fallback: a chat message to
// the agent), ui.card (post a colour card). A failed apply changes nothing and says so in one short line.
//
// Keys (grid focused): arrows move, 1-9 jump to an option, Return chooses the row, Space compares, R refine, E adjust,
// L row large (then Left/Right page), Option+Left/Right moves the wipe, Escape closes the prompt / large row / compare.
CardFrame {
    id: card
    title: payload.title || "Grade options"
    subtitle: payload.subtitle || (target.label ? "for " + target.label : "")
    summary: appliedOption ? "Chose " + appliedOption.letter + ", " + appliedOption.name
                             + (target.label ? " for " + target.label : "")
                           : (payload.summary || "")
    actions: [
        Button {
            visible: card.interactive
            small: true; variant: "quiet"; icon: "range"; text: card.narrow ? "" : "Compare"
            checkable: true; checked: card.comparing; enabled: card.opts.length > 1 && card.clips.length > 0
            tooltip: "Compare two options with a wipe"; shortcut: "Space"
            onClicked: card.toggleCompare()
        }
    ]

    // ---------------------------------------------------------------- data
    readonly property var target: payload.target || ({})
    readonly property var clips: payload.clips || []
    property var localRows: []                 // pending rows this card asked for (refine, more options)
    readonly property var opts: _merge((payload.options || []).filter(function (o) { return hiddenIds.indexOf(String(o.id)) < 0 }), localRows)
    readonly property int nRows: opts.length
    readonly property int nCols: clips.length

    // applied: payload.applied is the truth. A local apply is remembered with the payload value it was made against
    // (_mine.base); as soon as the payload's applied changes (agent update, undo, merge), the payload wins again.
    readonly property string _payloadApplied: payload.applied && payload.applied.option ? String(payload.applied.option) : ""
    readonly property string _appliedKey: JSON.stringify(payload.applied || null)
    property var _mine: ui.applied !== undefined ? { id: ui.applied, base: ui.appliedBase || "null" } : null
    // a card whose sequence is gone (a read-only record) claims nothing is applied there (GO-14)
    readonly property string appliedId: appliedStale || targetGone ? "" : _mine && _mine.base === _appliedKey ? _mine.id : _payloadApplied
    // A: the 'Applied' mark follows the project: after an undo (or any change) the shown shots are read back and the
    // mark is dropped when they no longer carry the option's look (GO-2)
    property bool appliedStale: false
    targetSequence: target.kind === "proposal" ? String(payload.sequence || "") : String(target.id || payload.sequence || "")
    onTargetUpdated: function (change) { checkApplied() }
    // a restored card checks its mark against the project (an undo or a deleted sequence while it was closed, GO-2/14)
    Timer { id: appliedCheck; interval: 400; running: card.interactive && card._payloadApplied.length > 0; onTriggered: card.checkApplied() }
    function _lookOf(g) { return g && g.look && Object.keys(g.look).length ? (g.look.name || JSON.stringify(g.look)) : "" }
    // does the clip's grade still carry what the option applied? The shown shots got the option's exact grade, so every
    // key of it must match (numbers within 0.002); the look must match both ways (an undo removes it)
    function _same(a, b) {
        if (typeof a === "number" || typeof b === "number") return typeof a === "number" && typeof b === "number" && Math.abs(a - b) < 0.002
        if (Array.isArray(a) || Array.isArray(b)) {
            if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false
            for (var i = 0; i < a.length; ++i) if (!_same(a[i], b[i])) return false
            return true
        }
        if (a && b && typeof a === "object" && typeof b === "object") {
            for (var k in a) if (!_same(a[k], b[k])) return false
            return true
        }
        return a === b
    }
    function _carries(have, o, clipKey) {
        var want = (o.grades && o.grades[clipKey]) || o.grade || null
        var wantLook = _lookOf(want && want.look ? want : o)
        if (_lookOf(have) !== wantLook) return false
        if (!want) return true
        for (var k in want) {
            if (k === "look" || k === "notes" || k === "session" || k === "version" || k === "own_exposure") continue
            if (!_same(want[k], have[k])) return false
        }
        return true
    }
    // Every shown shot is read back. The mark stays while they carry the option's look; it goes when an undo (or any
    // change) took the look away (GO-2), or when the target cannot be read any more (its sequence is gone, GO-14).
    // Values that differ under the same look are an adjustment of the applied option (its colour card, GO-3): the row
    // then shows what the project holds, so the card never shows a picture the sequence does not have.
    function checkApplied() {
        var id = appliedStale ? (_mine ? _mine.id : _payloadApplied) : appliedId
        var o = _byId(id)
        if (!o || String(o.id).indexOf("local-") === 0) return
        var ids = [], keyOf = {}
        for (var i = 0; i < clips.length; ++i) if (clips[i].clipIds && clips[i].clipIds.length) {
            var n = Number(clips[i].clipIds[0]); ids.push(n); keyOf[n] = String(clips[i].id) }
        if (!ids.length) return
        var a = { clipIds: ids }
        if (targetSequence.length) a.sequence = targetSequence
        Tools.call(chat, "grade.get", a, { taskId: taskId, origin: "qml:" + kind + ":verify" }).then(function (r) {
            var gs = r && r.grades ? r.grades : [], stale = gs.length === 0, differs = false, now = {}
            for (var j = 0; j < gs.length; ++j) {
                var key = keyOf[Number(gs[j].clipId)]
                if (key === undefined) continue
                var have = gs[j].grade || {}, want = (o.grades && o.grades[key]) || o.grade || null
                if (card._lookOf(have) !== card._lookOf(want && want.look ? want : o)) { stale = true; break }
                now[key] = have
                if (card._differs(have, want || {})) differs = true
            }
            if (stale !== card.appliedStale) {
                card.appliedStale = stale
                if (stale && card.messageTone === "ok") { card.message = ""; card.messageTone = "" }
            }
            if (!stale && differs && card.interactive) card._followProject(o, now)
        }, function () { if (!card.appliedStale) card.appliedStale = true })
    }
    // any grade value that differs, both ways (a key the row lacks counts as its default)
    readonly property var _gradeDefaults: ({ exposure: 0, temp: 0, tint: 0, contrast: 1, pivot: 0.18, shadows: 0, highlights: 0, saturation: 1 })
    function _differs(have, want) {
        var keys = {}, k
        for (k in have) keys[k] = true
        for (k in want) keys[k] = true
        for (k in keys) {
            if (k === "look" || k === "notes" || k === "session" || k === "version" || k === "own_exposure") continue
            var a = have[k] !== undefined ? have[k] : _gradeDefaults[k], b = want[k] !== undefined ? want[k] : _gradeDefaults[k]
            if (a === undefined && b === undefined) continue
            if (!_same(a, b) || !_same(b, a)) return true
        }
        return false
    }
    function _followProject(o, now) {
        var list = (payload.options || []).map(function (x) {
            if (x.id !== o.id) return x
            var g = Object.assign({}, x.grades || {})
            for (var k in now) g[k] = now[k]
            return Object.assign({}, x, { grades: g, adjusted: true, rev: (x.rev || 0) + 1 })
        })
        if (typeof chat !== "undefined" && chat && chat.updateCard) chat.updateCard(cardId, { options: list }, "")
        emitEvent("adjusted", { option: o.id, letter: o.letter })
    }
    property string applyingId: ""
    readonly property string selectedId: applyingId.length ? applyingId : appliedId     // the yellow outline
    readonly property string suggestedId: payload.selected && payload.selected !== appliedId ? String(payload.selected) : ""
    property bool applyUnavailable: false      // no apply tool and no way to apply through grade.set
    property string messageDetail: ""          // the full error behind a short footer line (tooltip)
    property string message: ""                // footer: the outcome of the last action
    property string messageTone: ""            // "", "ok", "error"
    readonly property var appliedOption: _byId(appliedId)
    readonly property int selectedRow: _rowOf(selectedId)

    property int curRow: Math.max(0, Math.min(nRows - 1, ui.focusRow !== undefined ? ui.focusRow
                                              : Math.max(0, selectedRow >= 0 ? selectedRow : _rowOf(suggestedId))))
    property int curCol: Math.max(0, Math.min(nCols - 1, ui.focusCol !== undefined ? ui.focusCol : 0))
    // view state; persisted in ui so a recycled delegate comes back as it was
    property bool comparing: ui.comparing === true
    property int compareRow: ui.compareRow !== undefined ? ui.compareRow : 0   // A of the wipe; B is curRow
    property real wipe: ui.wipe !== undefined ? ui.wipe : 0.5
    property int largeRow: ui.largeRow !== undefined ? ui.largeRow : -1
    property bool largeByHover: false
    property int refineRow: ui.refineRow !== undefined ? ui.refineRow : -1
    property bool loupeEnabled: ui.loupe !== false       // the artist can turn the hover loupe off
    property int hoverRow: ui.demoHover ? ui.demoHover[0] : -1
    property int hoverCol: ui.demoHover ? ui.demoHover[1] : -1
    property bool loupeOn: !!ui.demoHover
    onComparingChanged: saveUi({ comparing: comparing, compareRow: compareRow })
    onLargeRowChanged: if (!largeByHover) saveUi({ largeRow: largeRow })
    onRefineRowChanged: saveUi({ refineRow: refineRow })
    property var lutMap: ({})                  // "optionId|clipId" -> LUT item
    property int _localN: 0

    function _merge(remote, local) {
        var out = remote.slice()
        for (var i = 0; i < local.length; ++i) {
            var l = local[i], arrived = false
            for (var j = 0; j < remote.length && !arrived; ++j) {
                var r = remote[j]
                arrived = (l.requestId && r.requestId === l.requestId)
                       || (l.prompt && r.prompt === l.prompt && r.refinedFrom === l.refinedFrom)
                       || (l.kind === "more" && remote.length > l.baseCount)
            }
            if (!arrived) out.push(Object.assign({}, l, { letter: l.letter || String.fromCharCode(65 + out.length) }))
        }
        return out
    }
    function _byId(id) { for (var i = 0; i < opts.length; ++i) if (opts[i].id === id) return opts[i]; return null }
    function _rowOf(id) { for (var i = 0; i < opts.length; ++i) if (opts[i].id === id) return i; return -1 }
    function _byLetter(l) { for (var i = 0; i < opts.length; ++i) if (opts[i].letter === l) return opts[i]; return null }
    function url(p) {
        if (!p) return ""
        p = String(p)
        if (/^[a-z][a-z0-9+.-]*:/i.test(p)) return p
        if (p.charAt(0) === "/") return "file://" + p
        return Qt.resolvedUrl(p)
    }
    function rowStatus(o) {
        if (!o) return ""
        if (o.state === "pending") return "pending"
        if (o.state === "error") return "error"
        if (o.id === applyingId) return "applying"
        if (o.state === "baking") return "baking"
        if (o.id === appliedId) return "applied"
        if (o.id === suggestedId) return "suggested"
        return ""
    }
    function rowStatusText(o) {
        var s = rowStatus(o)
        if (s === "pending") return o.kind === "more" ? "Making " + (o.count || 2) + " more looks" : "Refining"
        if (s === "error") return o.error || "Not available"
        if (s === "applying") return "Applying"
        if (s === "baking") return "Baking"
        if (s === "applied") return o.adjusted ? "Applied, adjusted" : "Applied"
        if (s === "suggested") return "Suggested"
        return ""
    }

    // one LUT item per (option, clip), created once and kept while the key exists; pending rows show their parent's
    Component { id: lutComp; LutSource { } }
    function syncLuts() {
        var m = {}, old = _sources, used = {}
        for (var r = 0; r < opts.length; ++r) {
            var o = opts[r]
            if (o.state === "pending") continue
            for (var c = 0; c < clips.length; ++c) {
                var cid = clips[c].id, key = o.id + "|" + cid
                var li = (o.luts && o.luts[cid]) || o.lut || null
                var gr = (o.grades && o.grades[cid]) || o.grade || null
                if (!li && !gr) continue
                var s = old[key]
                if (!s) s = lutComp.createObject(lutHolder, { gradeId: card.cardId + ":" + key, grade: gr,
                                                             image: li ? url(li.image) : "", size: li && li.size ? li.size : 33 })
                else { // options may carry a revision (rev) so live updates skip the deep compare
                       if (gr && (o.rev !== undefined ? s.rev !== o.rev : JSON.stringify(gr) !== JSON.stringify(s.grade))) s.grade = gr
                       if (o.rev !== undefined) s.rev = o.rev
                       if (li && url(li.image) !== String(s.image)) s.image = url(li.image) }
                if (!s) continue                      // the card is being torn down (createObject found no parent)
                m[key] = s.lutItem
                used[key] = s
            }
        }
        for (var r2 = 0; r2 < opts.length; ++r2) {         // pending refine rows: the parent's LUT, dimmed
            var p = opts[r2]
            if (p.state !== "pending" || !p.refinedFrom) continue
            var par = _byLetter(p.refinedFrom)
            for (var c2 = 0; par && c2 < clips.length; ++c2) m[p.id + "|" + clips[c2].id] = m[par.id + "|" + clips[c2].id]
        }
        for (var k in _sources) if (!used[k]) _sources[k].destroy()
        _sources = used
        lutMap = m
    }
    property var _sources: ({})
    // previews that do not come: the colour service failed to start, or a table is late (a stalled service). The cells
    // say so instead of spinning, the footer says why and offers Try again (restarts the service, asks again)
    property string previewTrouble: ""          // "", "late", "failed"
    property var lateKeys: ({})
    readonly property int previewLateMs: 8000
    Timer { id: previewWatch; interval: 1000; repeat: true; running: card.nRows > 0; onTriggered: card.checkPreviews() }
    function checkPreviews() {
        var failed = false, late = {}, now = Date.now(), n = 0
        for (var k in _sources) {
            var s = _sources[k]
            if (!s || s.ready || !s.live) continue
            if (s.serviceFailed) { failed = true; late[k] = true; ++n }
            else if (s.waitingSince > 0 && now - s.waitingSince > previewLateMs) { late[k] = true; ++n }
        }
        var t = failed ? "failed" : n ? "late" : ""
        if (t !== previewTrouble) previewTrouble = t
        if (JSON.stringify(late) !== JSON.stringify(lateKeys)) lateKeys = late
    }
    function retryPreviews() {
        var restarted = false
        for (var k in _sources) {
            var s = _sources[k]
            if (!restarted && s && s.lutItem && s.lutItem.restartService) { s.lutItem.restartService(); restarted = true }
        }
        for (var k2 in _sources) if (_sources[k2] && !_sources[k2].ready) _sources[k2].retry()
        previewTrouble = ""; lateKeys = ({})
        emitEvent("previews_retry", {})
    }
    function noteOf(key) { return lateKeys[key] ? (previewTrouble === "failed" ? "No preview" : "Preview late") : "" }
    onOptsChanged: Qt.callLater(syncLuts)
    onClipsChanged: Qt.callLater(syncLuts)
    Component.onCompleted: { syncLuts(); if (ui.demoHover) Qt.callLater(function () { loupeTimer.triggered() })
                             if (refineRow >= 0) Qt.callLater(function () { refineField.open() }) }
    function lutOf(r, c) { var o = opts[r]; return o && c >= 0 && c < clips.length ? (lutMap[o.id + "|" + clips[c].id] || null) : null }

    // ---------------------------------------------------------------- actions
    function setCursor(r, c) {
        curRow = Math.max(0, Math.min(nRows - 1, r)); curCol = Math.max(0, Math.min(nCols - 1, c))
        strip.positionViewAtIndex(curCol, ListView.Contain)
        saveUi({ focusRow: curRow, focusCol: curCol })
    }
    function _short(err) { return String(err && err.message !== undefined ? err.message : err) }
    function _isUnknownTool(err) {   // a structured code when the registry gives one, else its message
        if (err && err.code !== undefined) return err.code === "unknown_tool"
        return /^unknown tool\b|no such tool|not registered/i.test(_short(err))
    }
    property string messageRow: ""             // the row a footer error belongs to (it goes with the row)
    readonly property string refineHelp: "Refine understands words such as warmer, cooler, brighter, darker, softer highlights, "
                                         + "lifted or deeper shadows, more or less contrast or saturation. For anything else, ask in the chat."
    function _fail(text, err, row) { message = text; messageDetail = err !== undefined ? _short(err) : ""; messageTone = "error"; messageRow = row || "" }
    function selectRow(r) {
        var o = opts[r]
        if (!o || !interactive || o.state === "pending" || o.state === "error" || applyingId.length) return
        if (o.id === appliedId) return
        if (applyUnavailable) {
            _fail("Choosing a row is not available yet. Ask the assistant for " + o.letter + " instead.")
            return
        }
        applyingId = o.id
        message = ""; messageDetail = ""; messageTone = ""
        var args = { option: o.id, card: cardId }
        if (target.kind === "proposal" && target.id) args.proposalId = String(target.id)
        else if (target.id) args.sequence = String(target.id)
        var done = function (res) {
            appliedStale = false
            _mine = { id: o.id, base: _appliedKey }
            applyingId = ""
            saveUi({ applied: o.id, appliedBase: _mine.base })
            message = "Applied " + o.letter + ", " + o.name + (target.label ? " to " + target.label : "")
                    + (res && res.clips ? " (" + res.clips + " shots)" : "") + "."
            messageTone = "ok"
            emitEvent("selected", { option: o.id, letter: o.letter, name: o.name })
        }
        var failed = function (err) {
            applyingId = ""
            if (err && err.partial && err.done > 0) {
                // some shots already carry the new grade: say so plainly (each is its own undo entry)
                _fail("Applied " + o.letter + " to " + err.done + " of " + err.total + " shots; " + (err.total - err.done)
                      + " failed. Undo reverts them one shot at a time.", err.error)
                emitEvent("apply_partial", { option: o.id, done: err.done, total: err.total })
                return
            }
            _fail("Could not apply " + o.letter + ". Nothing was changed.", err && err.partial ? err.error : err)
        }
        call("grade.apply_option", args).then(done, function (err) {
            if (!_isUnknownTool(err)) { failed(err); return }
            var jobs = _gradeSetJobs(o)
            if (!jobs.length) {
                applyingId = ""; applyUnavailable = true
                _fail("Choosing a row is not available yet. Ask the assistant for " + o.letter + " instead.", err)
                return
            }
            _runJobs(jobs, 0, 0).then(done, failed)
        })
    }
    // fallback: one grade.set per shot (its timeline clips in the target sequence and that option's grade for it)
    function _gradeSetJobs(o) {
        // a proposal must never be applied to the original: without the proposal's own sequence there is no fallback
        var seq = target.sequence || (target.kind !== "proposal" ? target.id : undefined), out = []
        if (seq === undefined || seq === null || seq === "") return out
        for (var i = 0; i < clips.length; ++i) {
            var c = clips[i], g = (o.grades && o.grades[c.id]) || o.grade
            if (!g || !c.clipIds || !c.clipIds.length) continue
            var a = { clipIds: c.clipIds, grade: g }
            a.sequence = String(seq)
            out.push(a)
        }
        return out
    }
    // runs the shots one after another; a failure rejects with {error, done, total} so the card can say what changed
    function _runJobs(jobs, i, n) {
        if (i >= jobs.length) return Promise.resolve({ clips: n })
        return call("grade.set", jobs[i]).then(function () { return _runJobs(jobs, i + 1, n + jobs[i].clipIds.length) },
                                               function (err) { return Promise.reject({ partial: true, error: err, done: i, total: jobs.length }) })
    }
    function _askAgent(tool, args, fallbackText, row) {
        _patchLocal(row.id, { ask: { tool: tool, args: args, text: fallbackText } })
        // the agent's tool if it exists, else a plain chat message to the agent. The pending row then waits for the
        // agent's turn: when it ends without an update to this card, or after pendingTimeout, the row says so.
        return call(tool, args).then(function (res) {
            // the tool made the rows itself (grade.refine, grade.more_options): they are in the payload now, and the
            // local placeholder goes, so the button and the row never keep spinning (GO-6)
            if (res && (res.option !== undefined || res.added !== undefined)) {
                localRows = localRows.filter(function (l) { return l.id !== row.id })
                if (res.added === 0) { message = "There are no more looks to offer for this scene."; messageDetail = ""; messageTone = ""; messageRow = "" }
                return
            }
            if (res && res.requestId) _patchLocal(row.id, { requestId: res.requestId })
        }, function (err) {
            if (_isUnknownTool(err) && typeof chat !== "undefined" && chat.send) {
                _patchLocal(row.id, { viaChat: true })
                chat.send(fallbackText, [])
            } else if (/names no change/i.test(_short(err))) {
                // words the refine tool does not know: the same words fail the same way, so no "Ask again"; the card
                // says which words it understands (GO-7, G6-14). No agent was involved.
                _patchLocal(row.id, { state: "error", error: "Words not understood", ask: null })
                _fail(refineHelp, err, row.id)
            } else {
                _patchLocal(row.id, { state: "error", error: "That didn't go through; nothing changed. Try again" })
                _fail("That didn't go through; nothing changed. Try again", err, row.id)
            }
        })
    }
    function _patchLocal(id, patch) {
        var a = localRows.slice()
        for (var i = 0; i < a.length; ++i) if (a[i].id === id) a[i] = Object.assign({}, a[i], patch)
        localRows = a
    }
    property var hiddenIds: ui.hiddenRows || []     // agent rows the artist dismissed (pending or failed)
    function dismissRow(id) {
        if (messageRow.length && messageRow === String(id)) { message = ""; messageDetail = ""; messageTone = ""; messageRow = "" }
        if (String(id).indexOf("local-") === 0) { localRows = localRows.filter(function (l) { return l.id !== id }); return }
        hiddenIds = hiddenIds.concat([String(id)])
        saveUi({ hiddenRows: hiddenIds })
        emitEvent("dismissed", { option: id })
    }
    function askAgain(id) {
        var l = null
        for (var i = 0; i < localRows.length; ++i) if (localRows[i].id === id) l = localRows[i]
        if (!l || !l.ask || !interactive) return
        _patchLocal(id, { state: "pending", error: "", viaChat: false, sawBusy: false, t0: Date.now() })
        _askAgent(l.ask.tool, l.ask.args, l.ask.text, l)
    }
    function _expirePending(why) {
        var a = localRows.slice(), changed = false
        for (var i = 0; i < a.length; ++i) if (a[i].state === "pending" && (why === "timeout" ? Date.now() - a[i].t0 > pendingTimeout : a[i].viaChat && a[i].sawBusy)) {
            a[i] = Object.assign({}, a[i], { state: "error", error: "No answer from the assistant yet." }); changed = true
        }
        if (changed) localRows = a
    }
    // the grid's keyboard cursor shows only while the grid itself (not the refine prompt inside it) has focus
    readonly property bool gridCursor: grid.activeFocus && !refineField.activeFocus
    readonly property int pendingTimeout: 120000      // ms before a pending row stops spinning
    readonly property real _nextDeadline: { var t = 0
        for (var i = 0; i < localRows.length; ++i) if (localRows[i].state === "pending") { var d = localRows[i].t0 + pendingTimeout; if (!t || d < t) t = d }
        return t }
    on_NextDeadlineChanged: { expiry.stop(); if (_nextDeadline > 0) { expiry.interval = Math.max(1, _nextDeadline - Date.now() + 50); expiry.start() } }
    Timer { id: expiry; onTriggered: card._expirePending("timeout") }
    onAgentBusyChanged: {
        if (agentBusy) { var a = localRows.map(function (l) { return l.state === "pending" && l.viaChat ? Object.assign({}, l, { sawBusy: true }) : l })
                         localRows = a }
        else Qt.callLater(function () { card._expirePending("turn") })   // after the turn's last card update
    }
    function openRefine(r) {
        var o = opts[r]
        if (!o || !interactive || o.state === "pending" || o.state === "error") return
        largeRow = -1
        refineRow = r
        Qt.callLater(function () { refineField.open() })
    }
    function submitRefine(text) {
        var o = opts[refineRow]
        refineRow = -1
        grid.forceActiveFocus()
        if (!o) return
        var row = { id: "local-" + (++_localN), name: o.letter + " refined", description: text, refinedFrom: o.letter,
                    prompt: text, state: "pending", kind: "look", t0: Date.now() }
        localRows = localRows.concat([row])
        emitEvent("refine", { option: o.id, letter: o.letter, prompt: text })
        _askAgent("grade.refine", { option: o.id, prompt: text, card: cardId },
                  "Refine grade option " + o.letter + " (" + o.name + "): " + text, row)
    }
    function moreOptions() {
        if (!interactive) return
        for (var i = 0; i < localRows.length; ++i) if (localRows[i].kind === "more" && localRows[i].state === "pending") return
        var row = { id: "local-" + (++_localN), name: "More options", description: "Making 2 more looks for this scene",
                    state: "pending", kind: "more", count: 2, baseCount: (payload.options || []).length, t0: Date.now() }
        localRows = localRows.concat([row])
        var ex = []
        for (var j = 0; j < opts.length; ++j) if (opts[j].id) ex.push(String(opts[j].id))
        emitEvent("more_options", { count: 2 })
        _askAgent("grade.more_options", { card: cardId, count: 2, exclude: ex },
                  "Show me two more grade options for " + (payload.scene || "this scene") + ".", row)
    }
    function adjust(r) {
        var o = opts[r]
        if (!o || !interactive || o.state === "pending" || o.state === "error") return
        var cl = []
        for (var i = 0; i < clips.length; ++i) cl.push(clips[i])
        // the colour card's own payload: frames of the shots, one target (every shot of the option in the sequence)
        var frames = [], ids = []
        for (var j = 0; j < cl.length; ++j) {
            frames.push({ src: cl[j].frame, key: cl[j].id, clipId: cl[j].clipIds && cl[j].clipIds.length ? cl[j].clipIds[0] : undefined,
                          label: cl[j].name, pixelAspect: cl[j].pixelAspect || 1 })
            if (cl[j].clipIds) ids = ids.concat(cl[j].clipIds)
        }
        // the option applies to every clip of the target (grade.apply_option), so its adjustment does too (GO-3)
        var all = (target.clipIds && target.clipIds.length ? target.clipIds : target.allClipIds && target.allClipIds.length ? target.allClipIds : ids)
                  .map(function (x) { return Number(x) })
        var first = cl.length ? cl[0].id : ""
        var g0 = (o.grades && o.grades[first]) || o.grade || {}
        var b0 = (opts.length && opts[0].grades && opts[0].grades[first]) || opts.length && opts[0].grade || {}
        call("ui.card", { op: "post", card: "color", payload: {
                 title: "Colour · option " + o.letter, subtitle: "on: option " + o.letter + ", " + o.name,
                 scope: "option", option: o.id, letter: o.letter, optionApplied: appliedId === o.id, sourceCard: cardId, clips: cl, frames: frames,
                 targets: [{ id: "option", label: "Option " + o.letter + " · " + (all.length === 1 ? "1 shot" : "all " + all.length + " shots"), clipIds: all,
                             sequence: target.sequence || (target.kind !== "proposal" ? target.id : undefined) }],
                 target: "option", grade: g0, base: b0, sequence: target.sequence,
                 grades: o.grades || null, luts: o.luts || null, lut: o.lut || null } }).then(function () {
            emitEvent("adjust", { option: o.id, letter: o.letter })
        }, function (err) {
            _fail("Couldn't open the colour controls; nothing changed.", err)
        })
    }
    function toggleCompare() {
        if (comparing) { comparing = false; return }
        if (nRows < 2 || nCols < 1) return
        largeRow = -1
        compareRow = selectedRow >= 0 && selectedRow !== curRow ? selectedRow : (curRow !== 0 ? 0 : 1)
        wipe = 0.5
        comparing = true
        grid.forceActiveFocus()
    }
    // the eye button or L: the grid takes the keyboard, so Escape (shown on the X), the arrows and L work at once (G6-12)
    function toggleLarge(r) { largeByHover = false; largeRow = largeRow === r ? -1 : r; setCursor(r, curCol); grid.forceActiveFocus() }

    // ---------------------------------------------------------------- geometry
    readonly property int gap: Theme.space3
    readonly property int labelW: narrow ? 0 : Theme.labelWidth + Theme.space8 + Theme.space6
    readonly property int bodyW: Math.max(0, width - 2 * bodyPadding)
    readonly property int gridX: narrow ? 0 : labelW + Theme.space4
    readonly property int gridW: Math.max(Theme.gradeFrameMinWidth, bodyW - gridX)
    // the document's frame (2.39:1 cells in a 2.39:1 document, GO-9); one or two shots are drawn larger
    readonly property real frameAspect: payload.frameAspect > 0 ? payload.frameAspect : 16 / 9
    readonly property int cellMax: nCols === 1 ? Theme.gradeFrameMaxWidth * 2 : nCols === 2 ? Math.round(Theme.gradeFrameMaxWidth * 1.5) : Theme.gradeFrameMaxWidth
    readonly property int cellW: Math.max(Theme.gradeFrameMinWidth, Math.min(cellMax,
                                 Math.floor((gridW - gap * Math.max(0, nCols - 1)) / Math.max(1, nCols))))
    readonly property int cellH: Math.round(cellW / frameAspect)
    // framed as the sequence shows the shot: a shot that fills the frame (transform.fill) is cropped, never letterboxed (GO-4)
    function fillOf(c) { return c && c.fill ? Image.PreserveAspectCrop : Image.PreserveAspectFit }
    readonly property int lineH: narrow ? Theme.rowHeight + Theme.space2 : 0
    readonly property int rowH: lineH + Math.max(cellH, narrow ? 0 : Theme.rowHeight * 3)
    readonly property int headH: Theme.rowHeight
    readonly property int promptH: Theme.controlHeight + Theme.space5
    function rowTop(r) { return headH + r * (rowH + gap) + (refineRow >= 0 && r > refineRow ? promptH : 0) }
    readonly property int gridH: rowTop(nRows) + (refineRow === nRows - 1 && nRows > 0 ? promptH : 0)

    // ---------------------------------------------------------------- body
    Item { id: lutHolder; width: 0; height: 0 }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space4

        UiText {   // the whole card is still being made
            visible: card.nRows === 0
            Layout.fillWidth: true
            role: "label"; color: payload.error ? Theme.danger : Theme.text2
            text: payload.error ? payload.error : "Making options for " + (payload.scene || "this scene") + "…"
        }

        WipeCompare {
            id: compare
            objectName: "gradeCompare"
            visible: card.comparing
            Layout.fillWidth: true
            Layout.preferredHeight: visible ? implicitHeight : 0
            aspect: card.frameAspect
            readonly property var clip: card.clips[card.curCol] || ({})
            readonly property var oa: card.opts[card.compareRow] || ({})
            readonly property var ob: card.opts[card.curRow] || ({})
            source: card.url(clip.frame)
            steadyTrack: clip.steady || null
            holdTrack: clip.hold || null
            steadyTime: clip.steadyTime === undefined ? -1 : clip.steadyTime
            pixelAspect: clip.pixelAspect || 1
            lutA: card.comparing ? card.lutOf(card.compareRow, card.curCol) : null
            lutB: card.comparing ? card.lutOf(card.curRow, card.curCol) : null
            letterA: oa.letter || ""; nameA: oa.name || ""
            letterB: ob.letter || ""; nameB: ob.name || ""
            clipName: clip.name || ""
            clipIndex: card.curCol; clipCount: card.nCols
            wipe: card.wipe
            onWipeMoved: (v) => { card.wipe = v; wipeSave.restart() }
            Timer { id: wipeSave; interval: 500; onTriggered: card.saveUi({ wipe: Math.round(card.wipe * 100) / 100 }) }
            onStepClip: (d) => card.setCursor(card.curRow, card.curCol + d)
            onClosed: card.comparing = false
        }

        FocusScope {
            id: grid
            objectName: "gradeGrid"
            Accessible.role: Accessible.Table
            Accessible.name: "Grade options: rows are options, columns are shots. Arrow keys move, Return applies"
            visible: card.nRows > 0
            Layout.fillWidth: true
            Layout.preferredHeight: card.gridH
            activeFocusOnTab: true
            // its keys are the card's, not the editor's shortcuts (arrows, Return, Escape, and R / E / L / 1-9, G6-12)
            readonly property bool takesKeys: true
            readonly property bool takesLetters: true
            Behavior on Layout.preferredHeight { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }

            Keys.onPressed: (e) => {
                var alt = e.modifiers & Qt.AltModifier
                if (e.key === Qt.Key_Left || e.key === Qt.Key_Right) {
                    var d = e.key === Qt.Key_Left ? -1 : 1
                    if (card.largeRow >= 0) largeView.page(d)
                    else if (alt && card.comparing) { card.wipe = Math.max(0, Math.min(1, card.wipe + d * 0.05)); wipeSave.restart() }
                    else card.setCursor(card.curRow, card.curCol + d)
                } else if (e.key === Qt.Key_Up || e.key === Qt.Key_Down) {
                    var dr = e.key === Qt.Key_Up ? -1 : 1, nr = card.curRow + dr
                    if (card.comparing && nr === card.compareRow) nr += dr          // never compare a row with itself
                    if (nr < 0 || nr >= card.nRows) { e.accepted = true; return }
                    card.setCursor(nr, card.curCol)
                    if (card.largeRow >= 0) card.largeRow = card.curRow
                } else if (e.key >= Qt.Key_1 && e.key <= Qt.Key_9 && !(e.modifiers & ~Qt.KeypadModifier)) {
                    var jr = e.key - Qt.Key_1
                    if (jr >= card.nRows) { e.accepted = true; return }
                    card.setCursor(jr, card.curCol)
                    if (card.largeRow >= 0) card.largeRow = jr
                } else if (e.key === Qt.Key_Return || e.key === Qt.Key_Enter) {
                    card.selectRow(card.curRow)
                } else if (e.key === Qt.Key_Space) {
                    card.toggleCompare()
                } else if (e.key === Qt.Key_R && !e.modifiers) {
                    card.openRefine(card.curRow)
                } else if (e.key === Qt.Key_E && !e.modifiers) {
                    card.adjust(card.curRow)
                } else if (e.key === Qt.Key_L && !e.modifiers) {
                    card.toggleLarge(card.curRow)
                } else if (e.key === Qt.Key_Escape) {
                    if (card.largeRow >= 0) card.largeRow = -1
                    else if (card.comparing) card.comparing = false
                    else { e.accepted = false; return }
                } else {
                    e.accepted = false; return
                }
                e.accepted = true
            }

            // column headers + cells: virtualised horizontally, momentum scrolling from the trackpad
            ListView {
                id: strip
                objectName: "gradeStrip"
                x: card.gridX
                width: card.narrow ? card.bodyW : card.gridW
                height: card.gridH
                orientation: ListView.Horizontal
                spacing: card.gap
                clip: true
                model: card.nCols
                boundsBehavior: Flickable.DragAndOvershootBounds
                flickableDirection: Flickable.HorizontalFlick
                cacheBuffer: card.cellW * 2
                reuseItems: true
                onMovementEnded: card.saveUi({ scrollX: Math.round(contentX) })
                Component.onCompleted: if (card.ui.scrollX !== undefined) contentX = card.ui.scrollX
                delegate: Item {
                    id: col
                    required property int index
                    readonly property var clip: card.clips[index] || ({})
                    width: card.cellW
                    height: card.gridH
                    RowLayout {
                        width: parent.width
                        height: card.headH
                        spacing: Theme.space2
                        UiText { role: "label"; color: col.index === card.curCol && card.gridCursor ? Theme.textPrimary : Theme.text2
                                 text: col.clip.name || col.clip.id || ""; elide: Text.ElideRight; Layout.fillWidth: true }
                        UiText { role: "meta"; color: Theme.text3; visible: (col.clip.pixelAspect || 1) !== 1
                                 text: (col.clip.pixelAspect || 1).toFixed(1) + "×" }
                    }
                    Repeater {
                        model: card.nRows
                        delegate: GradeCell {
                            id: cellItem
                            required property int index
                            readonly property var opt: card.opts[index] || ({})
                            x: 0
                            y: card.rowTop(index) + card.lineH
                            Behavior on y { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
                            width: card.cellW
                            height: card.cellH
                            source: card.url(col.clip.frame)
                            steadyTrack: col.clip.steady || null
                            holdTrack: col.clip.hold || null
                            steadyTime: col.clip.steadyTime === undefined ? -1 : col.clip.steadyTime
                            pixelAspect: col.clip.pixelAspect || 1
                            fillMode: card.fillOf(col.clip)
                            note: opt.state === "pending" ? "" : card.noteOf(opt.id + "|" + col.clip.id)
                            lut: card.lutMap[opt.id + "|" + col.clip.id] || null
                            selected: opt.id !== undefined && opt.id === card.selectedId
                            // what VoiceOver reads for the cell (KA-11): the option and the shot
                            spoken: (opt.letter ? "Option " + opt.letter : "Option") + (opt.name ? " · " + opt.name : "") + ", " + (col.clip.name || "shot " + (col.index + 1))
                            cursor: card.gridCursor && card.curRow === index && card.curCol === col.index
                            busy: opt.state === "pending" || opt.state === "baking" || opt.id === card.applyingId
                            failed: opt.state === "error"
                            failText: opt.kind === "more" ? "" : "Not available"
                            dimmed: opt.state === "pending"
                            onHoveredChanged: {
                                if (hovered) { card.hoverRow = index; card.hoverCol = col.index; loupeTimer.restart() }
                                else if (card.hoverRow === index && card.hoverCol === col.index) { card.hoverRow = -1; loupeTimer.stop(); card.loupeOn = false }
                            }
                            onClicked: { grid.forceActiveFocus(); card.setCursor(index, col.index); card.selectRow(index) }
                            onDoubleClicked: card.adjust(index)
                        }
                    }
                }
            }

            // more shots than fit: edge fades with page buttons, a "1–5 / 8" count and a thin position bar
            Item {
                id: overflow
                readonly property bool on: strip.contentWidth > strip.width + 1 && card.largeRow < 0
                // whole columns only: a column cut off at an edge is not "shown", so a page never skips it (G6-13)
                readonly property int firstVis: Math.max(0, Math.ceil((strip.contentX - strip.originX) / (card.cellW + card.gap) - 0.02))
                readonly property int lastVis: Math.max(firstVis + 1, Math.min(card.nCols, Math.floor((strip.contentX - strip.originX + strip.width + card.gap) / (card.cellW + card.gap) + 0.02)))
                readonly property bool atStart: strip.atXBeginning
                readonly property bool atEnd: strip.atXEnd
                x: strip.x; y: 0; width: strip.width; height: card.gridH
                visible: on

                // the target is computed BEFORE anything scrolls: moving the cursor scrolls the strip, and firstVis /
                // lastVis follow it at once (that made "More shots" skip the column that was cut off, G6-13)
                function page(d) {
                    var n = Math.max(1, lastVis - firstVis)
                    var to = d > 0 ? Math.min(card.nCols - 1, lastVis) : Math.max(0, firstVis - n)
                    strip.positionViewAtIndex(to, ListView.Beginning)
                    card.curCol = to
                    card.saveUi({ focusRow: card.curRow, focusCol: to })
                }
                Rectangle {   // header plate with the count, over the last column's title
                    anchors.right: parent.right; y: 0; height: card.headH
                    width: countRow.implicitWidth + Theme.space4; color: Theme.panel
                    Row { id: countRow; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; spacing: 0
                        IconButton { small: true; icon: "chevron-left"; tooltip: "Previous shots"; enabled: !overflow.atStart; onClicked: overflow.page(-1) }
                        UiText { role: "value"; color: Theme.text2; anchors.verticalCenter: parent.verticalCenter
                                 text: (overflow.firstVis + 1) + "–" + overflow.lastVis + " / " + card.nCols }
                        IconButton { small: true; icon: "chevron-right"; tooltip: "More shots"; enabled: !overflow.atEnd; onClicked: overflow.page(1) } }
                }
                Rectangle {   // right fade: the next column continues under it
                    visible: !overflow.atEnd
                    anchors.right: parent.right; y: card.headH; width: Theme.space8 * 2; height: parent.height - card.headH
                    gradient: Gradient { orientation: Gradient.Horizontal
                        GradientStop { position: 0; color: "transparent" } GradientStop { position: 1; color: Theme.panel } }
                }
                Rectangle {
                    visible: !overflow.atStart
                    anchors.left: parent.left; y: card.headH; width: Theme.space8 * 2; height: parent.height - card.headH
                    gradient: Gradient { orientation: Gradient.Horizontal
                        GradientStop { position: 0; color: Theme.panel } GradientStop { position: 1; color: "transparent" } }
                }
                Rectangle {   // position bar along the bottom edge
                    y: parent.height - Theme.space1; width: parent.width; height: Theme.space1; radius: height / 2; color: Theme.hairline
                    Rectangle { height: parent.height; radius: parent.radius; color: Theme.text3
                                width: Math.max(Theme.space6, parent.width * strip.visibleArea.widthRatio)
                                x: (parent.width - width) * Math.max(0, Math.min(1, strip.visibleArea.xPosition / Math.max(0.0001, 1 - strip.visibleArea.widthRatio))) }
                }
            }

            // pinned row labels (a block on the left, or one line above the frames when narrow)
            Repeater {
                model: card.nRows
                delegate: OptionLabel {
                    required property int index
                    option: card.opts[index] || ({})
                    inline: card.narrow
                    x: 0
                    y: card.rowTop(index)
                    Behavior on y { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
                    width: card.narrow ? card.bodyW : card.labelW
                    height: card.narrow ? Theme.rowHeight : card.rowH
                    chosen: option.id !== undefined && option.id === card.selectedId
                    canDismiss: true
                    canRetry: !!option.ask && option.state === "error"
                    onDismiss: card.dismissRow(option.id)
                    onRetry: card.askAgain(option.id)
                    cursorRow: card.gridCursor && card.curRow === index
                    interactive: card.interactive
                    status: card.rowStatus(option)
                    statusText: card.rowStatusText(option)
                    large: card.largeRow === index
                    onClicked: { grid.forceActiveFocus(); card.setCursor(index, card.curCol); card.selectRow(index) }
                    onRefine: card.openRefine(index)
                    onAdjust: card.adjust(index)
                    onToggleLarge: card.toggleLarge(index)
                    // the comparison matrix stays stable: hovering or clicking a row never switches to the single-row view;
                    // only the row's eye button or L does (an explicit toggle)
                }
            }

            // the refine prompt, under its row
            RefineField {
                id: refineField
                visible: card.refineRow >= 0
                x: 0
                y: card.refineRow >= 0 ? card.rowTop(card.refineRow) + card.rowH + Theme.space2 : 0
                width: card.bodyW
                height: Theme.controlHeight
                letter: card.refineRow >= 0 && card.opts[card.refineRow] ? card.opts[card.refineRow].letter : ""
                onSubmitted: (t) => card.submitRefine(t)
                onCancelled: { card.refineRow = -1; grid.forceActiveFocus() }
            }

            // one row large (hover the row label, the eye button, or L)
            Rectangle {
                id: largeView
                objectName: "largeView"
                visible: card.largeRow >= 0
                x: card.gridX
                y: 0
                width: card.narrow ? card.bodyW : card.gridW
                height: card.gridH
                color: Theme.panel
                readonly property var opt: card.opts[card.largeRow] || ({})
                readonly property int perPage: Math.max(1, Math.floor((largeList.width + largeList.spacing) / (Math.round(largeList.fh * card.frameAspect) + largeList.spacing)))
                property int first: 0
                onVisibleChanged: first = 0
                function page(d) { first = Math.max(0, Math.min(Math.max(0, card.nCols - perPage), first + d * perPage))
                                   largeList.positionViewAtIndex(first, ListView.Beginning) }
                HoverHandler { onHoveredChanged: if (!hovered && card.largeByHover) card.largeRow = -1 }
                RowLayout {
                    id: largeBar
                    width: parent.width
                    height: card.headH
                    spacing: Theme.space3
                    UiText { role: "label"; color: Theme.textPrimary; font.weight: Theme.fontWeightMedium
                             text: (largeView.opt.letter || "") + "  " + (largeView.opt.name || "") }
                    UiText { role: "label"; color: Theme.text2; text: largeView.opt.description || ""; elide: Text.ElideRight; Layout.fillWidth: true }
                    IconButton { small: true; icon: "chevron-left"; tooltip: "Previous shots"; shortcut: "←"; visible: card.nCols > largeView.perPage
                                 enabled: largeView.first > 0; onClicked: largeView.page(-1) }
                    UiText { role: "value"; color: Theme.text2; visible: card.nCols > largeView.perPage
                             text: (largeView.first + 1) + "–" + Math.min(card.nCols, largeView.first + largeView.perPage) + " / " + card.nCols }
                    IconButton { small: true; icon: "chevron-right"; tooltip: "Next shots"; shortcut: "→"; visible: card.nCols > largeView.perPage
                                 enabled: largeView.first + largeView.perPage < card.nCols; onClicked: largeView.page(1) }
                    IconButton { small: true; icon: "close"; tooltip: "Back to the grid"; shortcut: "Esc"; onClicked: card.largeRow = -1 }
                }
                ListView {
                    id: largeList
                    anchors.fill: parent
                    anchors.topMargin: card.headH
                    orientation: ListView.Horizontal
                    spacing: card.gap
                    clip: true
                    boundsBehavior: Flickable.DragAndOvershootBounds
                    onMovementEnded: largeView.first = Math.max(0, indexAt(contentX + 1, 1))
                    model: largeView.visible ? card.nCols : 0
                    // one frame as large as the area allows (its full height, or its full width for a wide frame)
                    readonly property int fh: Math.max(Theme.thumbHeight, Math.min(height - Theme.rowHeight - Theme.space2, Math.floor(width / card.frameAspect)))
                    delegate: Column {
                        required property int index
                        readonly property var clip: card.clips[index] || ({})
                        spacing: Theme.space2
                        GradeCell {
                            width: Math.round(largeList.fh * card.frameAspect); height: largeList.fh
                            source: card.url(parent.clip.frame); pixelAspect: parent.clip.pixelAspect || 1
                            steadyTrack: parent.clip.steady || null
                            holdTrack: parent.clip.hold || null
                            steadyTime: parent.clip.steadyTime === undefined ? -1 : parent.clip.steadyTime
                            fillMode: card.fillOf(parent.clip)
                            note: card.noteOf(largeView.opt.id + "|" + parent.clip.id)
                            lut: card.lutOf(card.largeRow, index)
                            selected: largeView.opt.id === card.selectedId
                            spoken: (largeView.opt.letter ? "Option " + largeView.opt.letter : "Option") + (largeView.opt.name ? " · " + largeView.opt.name : "") + ", " + (parent.clip.name || "")
                            busy: largeView.opt.state === "pending" || largeView.opt.state === "baking" || largeView.opt.id === card.applyingId
                            onClicked: card.selectRow(card.largeRow)
                        }
                        UiText { role: "label"; color: Theme.text2; text: parent.clip.name || ""; width: Math.round(largeList.fh * card.frameAspect); elide: Text.ElideRight }
                    }
                }
            }

            // hover loupe: the hovered cell large, never taking the pointer
            Item {
                id: loupe
                readonly property bool on: card.loupeEnabled && card.loupeOn && card.hoverRow >= 0 && card.largeRow < 0 && !strip.moving
                visible: opacity > 0
                opacity: on ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: Theme.durationFast * Theme.motionScale; easing.type: Theme.easing } }
                readonly property var clip: card.clips[card.hoverCol] || ({})
                readonly property var opt: card.opts[card.hoverRow] || ({})
                readonly property real maxW: Math.min(card.bodyW * 0.62, Theme.gradeFrameMaxWidth * 2, (card.gridH - card.headH) * card.frameAspect)
                property real lw: maxW
                width: lw
                height: Math.round(width / card.frameAspect) + Theme.rowHeight
                property real cx: 0
                property real cy: 0
                x: cx
                y: cy
                z: 20
                Rectangle { anchors.fill: parent; anchors.margins: -Theme.space2; radius: Theme.radiusLarge; color: Theme.bar
                            border.width: Theme.borderWidth; border.color: Theme.hairlineStrong }
                GradeCell {
                    width: parent.width; height: Math.round(parent.width / card.frameAspect)
                    source: card.url(loupe.clip.frame)
                    steadyTrack: loupe.clip.steady || null
                    holdTrack: loupe.clip.hold || null
                    steadyTime: loupe.clip.steadyTime === undefined ? -1 : loupe.clip.steadyTime
                    pixelAspect: loupe.clip.pixelAspect || 1
                    fillMode: card.fillOf(loupe.clip)
                    lut: card.lutOf(card.hoverRow, card.hoverCol)
                    busy: loupe.opt.state === "pending" || loupe.opt.state === "baking"
                    selected: loupe.opt.id !== undefined && loupe.opt.id === card.selectedId
                    // KA-11: the loupe's cell is a cell too: it says which option and shot it enlarges
                    spoken: (loupe.opt.letter ? "Option " + loupe.opt.letter : "Option") + (loupe.opt.name ? " · " + loupe.opt.name : "") + ", " + (loupe.clip.name || "")
                    enabled: false
                }
                UiText { y: parent.height - Theme.rowHeight; height: Theme.rowHeight; width: parent.width; verticalAlignment: Text.AlignVCenter
                         role: "label"; color: Theme.text2; elide: Text.ElideRight
                         text: (loupe.opt.letter || "") + "  " + (loupe.opt.name || "") + "  ·  " + (loupe.clip.name || "") }
            }

            Timer {
                id: loupeTimer
                interval: Theme.durationTooltip
                onTriggered: {
                    // place the loupe beside the hovered cell, inside the grid
                    var cellX = card.gridX + card.hoverCol * (card.cellW + card.gap) - strip.contentX + strip.originX
                    var cellY = card.rowTop(card.hoverRow) + card.lineH
                    // beside the cell, on the side with more room, never over the hovered cell; below / above when
                    // neither side has room for a useful size (narrow column)
                    var right = card.bodyW - (cellX + card.cellW) - 2 * Theme.space4, left = cellX - 2 * Theme.space4
                    var room = Math.max(left, right), lx, ly = cellY
                    if (room >= card.cellW * 1.4) {
                        loupe.lw = Math.min(room, loupe.maxW)
                        lx = right >= left ? cellX + card.cellW + Theme.space4 : cellX - loupe.lw - Theme.space4
                    } else {
                        loupe.lw = loupe.maxW
                        lx = Math.max(0, Math.min(card.bodyW - loupe.lw, cellX + card.cellW / 2 - loupe.lw / 2))
                        ly = cellY + card.cellH + Theme.space4
                        if (ly + loupe.lw / card.frameAspect + Theme.rowHeight > grid.height) ly = cellY - loupe.lw / card.frameAspect - Theme.rowHeight - Theme.space4
                    }
                    loupe.cx = lx
                    loupe.cy = Math.max(0, Math.min(ly, grid.height - (Math.round(loupe.lw / card.frameAspect) + Theme.rowHeight)))
                    card.loupeOn = true
                }
            }
            Timer {
                id: largeTimer
                property int row: -1
                interval: Theme.durationTooltip * 2
                onTriggered: { card.largeByHover = true; card.largeRow = row }
            }
        }

        // footer: outcome of the last action, keys, more options
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space4
            visible: card.nRows > 0
            Icon { readonly property bool trouble: card.messageTone === "error" || (!card.message.length && card.previewTrouble.length > 0)
                   visible: card.messageTone !== "" || footerText.showApplied || trouble; name: trouble ? "warning" : "check"
                   color: trouble ? Theme.danger : Theme.ok; size: Theme.iconSize - 2 }
            UiText {
                id: footerText
                Layout.fillWidth: true
                role: "label"
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
                readonly property bool showApplied: !card.message.length && !card.previewTrouble.length && card.appliedOption !== null && !card.applyingId.length
                color: card.messageTone === "error" || (!card.message.length && card.previewTrouble.length) ? Theme.danger
                     : (card.messageTone === "ok" || showApplied) ? Theme.textPrimary : Theme.text3
                text: card.message.length ? card.message
                    : card.previewTrouble === "failed" ? "Previews are not available: the colour engine did not start. Choosing a row still applies it."
                    : card.previewTrouble === "late" ? "Previews are late: the colour engine is not answering."
                    : showApplied ? "Applied " + card.appliedOption.letter + ", " + card.appliedOption.name
                                    + (card.target.label ? " to " + card.target.label : "") + "."
                    : !card.interactive ? ""
                    : (card.suggestedId.length && card._byId(card.suggestedId) ? card._byId(card.suggestedId).letter + " is suggested. " : "")
                      + (card.narrow ? "Click to apply · Space compares"
                         : "Click a row to apply it" + (card.target.kind === "proposal" ? " to the new version" : "")
                           + ". Space compares, arrows move.")
                HoverHandler { id: footHover }
                Tooltip { text: card.messageDetail; shown: footHover.hovered && card.messageDetail.length > 0 }
            }
            Button {
                objectName: "previewRetry"
                visible: card.interactive && card.previewTrouble.length > 0
                variant: "quiet"; text: "Try again"
                tooltip: "Start the colour engine again and ask for the previews"
                onClicked: card.retryPreviews()
            }
            Button {
                visible: card.interactive
                variant: "quiet"; icon: "sparkle"; text: "More options"
                tooltip: "Ask for two more looks"
                busy: { for (var i = 0; i < card.localRows.length; ++i) if (card.localRows[i].kind === "more" && card.localRows[i].state === "pending") return true; return false }
                onClicked: card.moreOptions()
            }
        }
    }
}
