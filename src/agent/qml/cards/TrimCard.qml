/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "../views/trim"
import "../controls/Tools.js" as Tools

// The trim card: adjust exactly where one cut happens (the precision editor).
//   [Out: last frame of the outgoing shot] [In: first frame of the incoming shot]     (update as the cut moves)
//   outgoing filmstrip + waveform, its handle dimmed            } on one time axis; the cut lines up;
//   incoming filmstrip + waveform, its handle dimmed            } drag anywhere on them to move the edit
//   [Roll | Ripple out | Ripple in]  [-5][-1][+1][+5]  ........  [Play around] [Reset]
//   Cut 3 frames earlier · 00:03:00:01            Sequence gets 3 frames shorter
// Keys (when the card has focus): , and . one frame; Shift (< and >) five frames; Space plays around the cut;
// Up / Down previous / next cut; Return applies a pending nudge now; Esc cancels a drag.
// Every committed drag, and every burst of nudges, is ONE undoable call of sequence.trim_cut. Payload: see
// src/agent/qml/dev/fixtures/trim-typical.json and the notes at the end of this file.
CardFrame {
    id: card

    // ------------------------------------------------------------------ data
    property var navPayload: null                        // a cut reached with previous / next, until the payload follows
    readonly property var p: navPayload || payload || ({})
    readonly property var cut: p.cut || ({})
    readonly property var outS: cut.out || ({})
    readonly property var inS: cut["in"] || ({})
    readonly property var seq: p.sequence || ({})
    readonly property real fps: p.fps || 24
    readonly property int nominalFps: Math.max(1, Math.round(fps))
    readonly property real aspect: p.aspect || 16 / 9
    readonly property string outName: outS.name || "Outgoing"
    readonly property string inName: inS.name || "Incoming"
    readonly property int outEnd0: outS.end || 0                     // exclusive end of the outgoing shot in its source
    readonly property int outIn: outS["in"] || 0
    readonly property int outMediaEnd: outS.mediaEnd !== undefined ? outS.mediaEnd : outEnd0
    readonly property int inStart0: inS.start || 0                    // first source frame of the incoming shot
    readonly property int inEnd: inS.end !== undefined ? inS.end : inStart0 + 1
    readonly property int inMediaStart: inS.mediaStart !== undefined ? inS.mediaStart : inStart0
    readonly property int position0: cut.position || 0                // sequence frame of the cut as opened
    readonly property int windowFrames: p.window || nominalFps * 2    // frames shown each side of the cut
    readonly property int preroll: p.preroll || nominalFps * 2
    readonly property bool loading: p.loading === true

    // ------------------------------------------------------------------ state
    readonly property var modes: ["roll", "ripple_out", "ripple_in"]
    property int modeIndex: Math.max(0, modes.indexOf(ui && ui.mode ? ui.mode : (p.mode || "roll")))
    readonly property string mode: modes[modeIndex]
    // what has been applied since the card opened (source frames): the outgoing end and the incoming start moved by
    property int dOut: ui && ui.cutId === cut.id && ui.dOut !== undefined ? ui.dOut : 0
    property int dIn: ui && ui.cutId === cut.id && ui.dIn !== undefined ? ui.dIn : 0
    property int live: p.demo && p.demo.live !== undefined ? p.demo.live : 0   // the gesture not yet applied
    property bool dragging: !!(p.demo && p.demo.dragging === true)
    readonly property int liveOut: mode === "ripple_in" ? 0 : live
    readonly property int liveIn: mode === "ripple_out" ? 0 : live
    readonly property int outEdge: dOut + liveOut                     // rel frame where the outgoing shot ends
    readonly property int inEdge: dOut + live                         // rel frame where the incoming shot starts
    readonly property int cutShift: dOut + liveOut                    // how far the cut moved in the sequence
    readonly property int seqDelta: (dOut + liveOut) - (dIn + liveIn) // change of the sequence length
    readonly property bool changed: dOut !== 0 || dIn !== 0
    property string notice: p.notice || ""                            // last outcome, in plain words
    property string errorText: p.error || ""
    property string limitText: ""
    property bool navigating: false
    // the trim tools are probed when the card opens; without them the card is read-only and says so
    property bool toolsMissing: false
    readonly property bool canTrim: interactive && !toolsMissing
    function isMissingTool(e) { return /unknown tool|no such tool|not registered/i.test(String(e)) }
    function markMissing() {
        toolsMissing = true; live = 0; dragging = false; dOut = confOut; dIn = confIn
        errorText = ""; limitText = ""
        notice = "Trimming from the chat is not available in this build yet; use the timeline for now."
    }
    readonly property bool agentWorking: agentBusy || (typeof chat !== "undefined" && chat !== null && chat.busy === true)

    // range of the live delta in the current mode, from the media and the shots' lengths
    readonly property int outLo: outIn + 1 - (outEnd0 + dOut)          // outgoing keeps at least one frame
    readonly property int outHi: outMediaEnd - (outEnd0 + dOut)        // up to the end of its media
    readonly property int inLo: inMediaStart - (inStart0 + dIn)
    readonly property int inHi: inEnd - 1 - (inStart0 + dIn)
    readonly property int lo: mode === "roll" ? Math.max(outLo, inLo) : mode === "ripple_out" ? outLo : inLo
    readonly property int hi: mode === "roll" ? Math.min(outHi, inHi) : mode === "ripple_out" ? outHi : inHi

    // ------------------------------------------------------------------ CardFrame
    title: "Trim" + (cut.index ? " · cut " + cut.index : "")
    subtitle: (seq.name ? "in " + seq.name + " · " : "") + outName + " → " + inName
    summary: summaryText()
    busyOverlay: loading || navigating
    busyText: navigating ? "Loading the cut" : "Reading the cut"
    actions: [
        IconButton { icon: "chevron-left"; small: true; tooltip: "Previous cut (Up)"; visible: card.canTrim
                     enabled: card.canTrim && (cut.index || 0) > 1 && !card.navigating; onClicked: card.navigate(-1) },
        UiText { role: "value"; visible: card.canTrim && (cut.count || 0) > 0; text: (cut.index || 0) + " of " + (cut.count || 0)   // 1-based (sequence.cut_info)
                 color: Theme.text2; anchors.verticalCenter: parent ? parent.verticalCenter : undefined },
        IconButton { icon: "chevron-right"; small: true; tooltip: "Next cut (Down)"; visible: card.canTrim
                     enabled: card.canTrim && (cut.index || 0) < (cut.count || 0) && !card.navigating; onClicked: card.navigate(1) }
    ]

    // ------------------------------------------------------------------ helpers
    function plural(n, word) { n = Math.abs(n); return n + " " + word + (n === 1 ? "" : "s") }
    function two(n) { return (n < 10 ? "0" : "") + n }
    function tc(f) {                                // sequence or source frames -> HH:MM:SS:FF (nominal rate)
        var neg = f < 0; f = Math.abs(Math.round(f))
        var fr = f % nominalFps, s = Math.floor(f / nominalFps)
        return (neg ? "−" : "") + two(Math.floor(s / 3600)) + ":" + two(Math.floor(s / 60) % 60) + ":" + two(s % 60) + ":" + two(fr)
    }
    function dur(f) {                               // short duration: "12f", "1s 04f"
        f = Math.abs(f)
        var s = Math.floor(f / nominalFps), fr = f % nominalFps
        return s > 0 ? s + "s " + two(fr) + "f" : fr + "f"
    }
    function moved(n, later, earlier) { return n === 0 ? "" : plural(n, "frame") + " " + (n > 0 ? later : earlier) }
    function seqText(d) {
        return d === 0 ? "Sequence length unchanged" : "Sequence gets " + plural(d, "frame") + (d > 0 ? " longer" : " shorter")
    }
    function summaryText() {
        var n = cutsTrimmed()
        if (n > 1) {
            var names = []
            for (var k in edits) if (k !== String(cut.id || "") && (edits[k].dOut !== 0 || edits[k].dIn !== 0)) names.push(edits[k].out + " → " + edits[k]["in"])
            if (changed) names.push(outName + " → " + inName)
            return "Trimmed " + n + " cuts (" + names.join(", ") + ")"
        }
        if (!changed && n === 1) for (var k3 in edits) if (edits[k3].dOut !== 0 || edits[k3].dIn !== 0)
            return "Trimmed the cut " + edits[k3].out + " → " + edits[k3]["in"]
        if (!changed) return "Cut unchanged (" + outName + " → " + inName + ")"
        if (dOut === dIn) return "Moved the cut " + moved(dOut, "later", "earlier") + " (" + outName + " → " + inName + ")"
        var parts = []
        if (dOut !== 0) parts.push(outName + " ends " + moved(dOut, "later", "earlier"))
        if (dIn !== 0) parts.push(inName + " starts " + moved(dIn, "later", "earlier"))
        return parts.join(", ") + "; " + seqText(dOut - dIn).toLowerCase()
    }
    function modeSentence() {
        if (mode === "roll") return "Roll moves the cut; the sequence keeps its length."
        if (mode === "ripple_out") return "Ripple changes where the outgoing shot ends; everything after the cut moves."
        return "Ripple changes where the incoming shot starts; everything after the cut moves."
    }
    function cutLine() {                            // what moved: the cut, or each side when they differ
        var o = dOut + liveOut, i = dIn + liveIn
        if (o === i) return o === 0 ? "Cut where it was" : "Cut " + moved(o, "later", "earlier")
        var parts = []
        if (o !== 0) parts.push(outName + " ends " + moved(o, "later", "earlier"))
        if (i !== 0) parts.push(inName + " starts " + moved(i, "later", "earlier"))
        return parts.join(", ")
    }
    function res(u) {                               // payload URLs: absolute, file://, or relative to this file
        if (!u) return ""
        u = String(u)
        if (u.charAt(0) === "/") return "file://" + u
        if (/^[a-z]+:/.test(u)) return u
        return String(Qt.resolvedUrl(u))
    }
    function fromTemplate(s, f) {                   // "frames/out_{n}.jpg", n = (f - frameBase) / frameStep, padded
        var n = Math.floor((f - (s.frameBase || 0)) / (s.frameStep || 1))
        if (s.frameMin !== undefined) n = Math.max(s.frameMin, n)
        if (s.frameMax !== undefined) n = Math.min(s.frameMax, n)
        var t = String(n)
        while (t.length < (s.pad || 0)) t = "0" + t
        return res(String(s.frameTemplate).replace("{n}", t))
    }

    // ------------------------------------------------------------------ frames (latest wins, one request per side)
    readonly property int outFrame: outEnd0 + outEdge - 1                // last frame of the outgoing shot (source)
    readonly property int inFrame: inStart0 + dIn + liveIn               // first frame of the incoming shot (source)
    property var frameCache: ({})
    property var frameFailed: ({})
    property var inflight: ({ out: false, "in": false })
    property var queued: ({ out: -1, "in": -1 })
    property string outToolUrl: ""
    property string inToolUrl: ""
    readonly property string outUrl: outS && outS.frameTemplate ? fromTemplate(outS, outFrame) : outToolUrl
    readonly property string inUrl: inS && inS.frameTemplate ? fromTemplate(inS, inFrame) : inToolUrl
    property bool outRequesting: false
    property bool inRequesting: false
    onOutFrameChanged: if (outS && !outS.frameTemplate) want("out", outFrame)
    onInFrameChanged: if (inS && !inS.frameTemplate) want("in", inFrame)
    // the side's facts arriving (a frame number that happens not to change, e.g. an incoming shot starting at 0) also asks
    onOutSChanged: if (outS && !outS.frameTemplate && !outToolUrl.length) Qt.callLater(want, "out", outFrame)
    onInSChanged: if (inS && !inS.frameTemplate && !inToolUrl.length) Qt.callLater(want, "in", inFrame)
    property int cutGen: 0                       // bumps when the cut changes: results of older requests are dropped
    onCutChanged: {
        cutGen++
        frameCache = ({}); frameFailed = ({}); exactCache = ({}); exactBusy = ({ out: false, "in": false }); outToolUrl = ""; inToolUrl = ""
        laneMedia = ({})
        requestLaneMedia()
        inflight = ({ out: false, "in": false }); queued = ({ out: -1, "in": -1 }); outRequesting = false; inRequesting = false
        if (outS && !outS.frameTemplate) want("out", outFrame)
        if (inS && !inS.frameTemplate) want("in", inFrame)
    }
    // ---- lane media (filmstrip and waveform of each side), unless the payload brings its own: monitor.trim_media
    // builds them for the media around the cut (3 windows each way), once per cut; nudges only move them.
    property var laneMedia: ({})
    function laneRange(side) {
        var s = side === "out" ? outS : inS
        var at = side === "out" ? outEnd0 : inStart0
        var lo = s.mediaStart !== undefined ? s.mediaStart : 0
        var hi = s.mediaEnd !== undefined ? s.mediaEnd : at + 3 * windowFrames
        return { from: Math.max(lo, at - 3 * windowFrames), to: Math.min(hi, at + 3 * windowFrames) }
    }
    function requestLaneMedia() {
        if (loading || !lanes || lanes.width <= 0 || typeof chat === "undefined" || !chat || chat.tools.indexOf("monitor.trim_media") < 0) return
        var gen = cutGen
        var dpr = Screen.devicePixelRatio
        ;["out", "in"].forEach(function (side) {
            var s = side === "out" ? outS : inS
            if (!s || s.clipId === undefined || s.clipId === null) return
            var r = laneRange(side)
            if (r.to <= r.from) return
            var w = Math.max(16, Math.round((r.to - r.from) * lanes.ppf * dpr))
            ;[["strip", Theme.filmFrameHeight], ["wave", Theme.rowHeight]].forEach(function (k) {
                if ((k[0] === "strip" && s.strip) || (k[0] === "wave" && s.audio)) return
                var args = { clipId: s.clipId, kind: k[0], from: r.from, to: r.to, width: w, height: Math.round(k[1] * dpr) }
                if (k[0] === "wave") args.color = String(Theme.scopeTrace)
                if (seq && seq.id) args.sequence = String(seq.id)
                call("monitor.trim_media", args).then(function (res) {
                    if (gen !== cutGen) return
                    var m = {}
                    for (var key in laneMedia) m[key] = laneMedia[key]
                    m[side + ":" + k[0]] = { source: card.res(res.url || res.path), from: res.from, to: res.to }
                    laneMedia = m
                }, function (e) { if (gen === cutGen) card.mediaFailed(String(e)) })
            })
        })
    }
    // ---- where the cut lives. A restored conversation can hold cuts of another document of the library: the tools
    // fail there. The card then says which document holds the sequence and offers to open it, and every failure is
    // forgotten (and the frames asked again) whenever the open document changes.
    property string mediaError: ""                    // the last failure, in the tool's words (tooltip)
    property var elsewhere: null                      // {id, label}: the document that holds this cut's sequence
    property bool opening: false
    function mediaFailed(e) {
        mediaError = e
        locateTimer.restart()
    }
    Timer { id: locateTimer; interval: 400; onTriggered: card.locate() }
    function locate() {
        if (!seq || !seq.id || typeof chat === "undefined" || !chat || chat.tools.indexOf("library.documents") < 0) return
        var want = String(seq.id)
        Tools.call(chat, "library.documents", {}, { taskId: taskId, origin: "qml:" + kind }).then(function (r) {
            var docs = (r && r.documents) || [], hit = null
            for (var i = 0; i < docs.length && !hit; ++i) {
                var sq = docs[i].sequences || []
                for (var j = 0; j < sq.length; ++j) if (String(sq[j].uuid) === want) { hit = docs[i]; break }
            }
            card.elsewhere = hit && !hit.current
                ? { id: String(hit.id), label: hit.profile && hit.profile.display_aspect ? hit.profile.display_aspect + " document"
                                                 : String(hit.file || "the other document").replace(/\.kdenlive$/, "") }
                : null
        }, function () {})
    }
    function openElsewhere() {
        if (!elsewhere) return
        opening = true
        call("library.open_document", { document: elsewhere.id }).then(function () { card.opening = false; card.retryAll() },
                                                                      function (e) { card.opening = false; card.mediaError = String(e) })
    }
    function retryAll() {
        elsewhere = null; mediaError = ""
        cutGen++
        frameFailed = ({}); frameCache = ({}); exactCache = ({}); exactBusy = ({ out: false, "in": false }); outToolUrl = ""; inToolUrl = ""
        laneMedia = ({})
        inflight = ({ out: false, "in": false }); queued = ({ out: -1, "in": -1 }); outRequesting = false; inRequesting = false
        if (outS && !outS.frameTemplate) want("out", outFrame)
        if (inS && !inS.frameTemplate) want("in", inFrame)
        requestLaneMedia()
        if (interactive) refresh()
    }
    readonly property bool hasFailure: mediaError.length > 0 || Object.keys(frameFailed).length > 0
    Timer { id: docRetry; interval: 300; onTriggered: if (card.hasFailure || card.elsewhere) card.retryAll() }
    Connections {
        target: typeof chat !== "undefined" ? chat : null
        function onLibraryChanged() { docRetry.restart(); locateTimer.restart() }   // also: say so when its document was closed
        function onStatusChanged() { if (card.hasFailure || card.elsewhere) docRetry.restart() }
    }
    function laneOf(side, kind) {
        var s = side === "out" ? outS : inS
        var own = kind === "strip" ? s.strip : s.audio
        return own || laneMedia[side + ":" + kind] || null
    }

    // the payload often arrives in two steps (the cut with loading: true, then loading: false): ask again once it is ready
    onLoadingChanged: if (!loading) {
        if (outS && !outS.frameTemplate && !outToolUrl.length) want("out", outFrame)
        if (inS && !inS.frameTemplate && !inToolUrl.length) want("in", inFrame)
        requestLaneMedia()
    }
    function setUrl(side, url) { if (side === "out") outToolUrl = url; else inToolUrl = url }
    function setRequesting(side, b) { if (side === "out") outRequesting = b; else inRequesting = b }
    function want(side, f) {
        var s = side === "out" ? outS : inS
        if (!s || !framesRow) return
        if (loading || (!s.binId && s.clipId === undefined)) return
        if (side === "out" && outS.lastFrame && f === outEnd0 - 1) { setUrl(side, res(outS.lastFrame)); return }
        if (side === "in" && inS.firstFrame && f === inStart0) { setUrl(side, res(inS.firstFrame)); return }
        var key = side + ":" + (s.binId || s.clipId) + ":" + f
        if (exactCache[key]) { setUrl(side, exactCache[key]); return }
        if (frameCache[key]) { setUrl(side, frameCache[key]); exactLater(side); return }
        if (frameFailed[key]) return
        var px = Math.ceil(framesRow.frameWidth * Screen.devicePixelRatio)
        if (px <= 0) return                          // not laid out yet: onFrameWidthChanged asks again
        if (inflight[side]) { queued[side] = f; return }
        inflight[side] = true; setRequesting(side, true)
        var gen = cutGen
        var args = { frame: f, width: px }
        // both: the tool renders through the sequence (graded, framed) when the frame is inside the timeline clip
        if (s.binId) args.binId = String(s.binId)
        if (s.clipId !== undefined && s.clipId !== null) args.clipId = s.clipId
        if (seq && seq.id) args.sequence = String(seq.id)
        call("monitor.render_frame", args).then(function (r) {
            if (gen !== cutGen) return               // the cut changed meanwhile: inflight was reset
            var url = res(r.url || r.path)
            if (url.length) {
                frameCache[key] = url
                if ((side === "out" ? outFrame : inFrame) === f && !exactCache[key]) setUrl(side, url)
            }
            settle(side)
            exactLater(side)
        }, function (e) {
            if (gen !== cutGen) return
            var ff = {}; for (var k0 in frameFailed) ff[k0] = frameFailed[k0]; ff[key] = true; frameFailed = ff
            card.mediaFailed(String(e))
            settle(side)
        })
    }
    function settle(side) {                         // a request finished: show the frame wanted now, or ask for it
        inflight[side] = false; queued[side] = -1
        var cur = side === "out" ? outFrame : inFrame
        var s = side === "out" ? outS : inS
        var key = side + ":" + (s.binId || s.clipId) + ":" + cur
        if (exactCache[key]) setUrl(side, exactCache[key])
        else if (frameCache[key]) setUrl(side, frameCache[key]); else if (!frameFailed[key]) want(side, cur)
        setRequesting(side, inflight[side])
    }
    // Two steps per frame: the fast picture (the ingest's cached frame of that second through the clip's grade, tens of
    // ms) shows at once; once the frame has been still for a moment the exact frame (a real render through the
    // sequence) replaces it in place. Both are the same size, so nothing moves.
    property var exactCache: ({})
    property var exactBusy: ({ out: false, "in": false })
    function exactLater(side) { if (side === "out") exactOutTimer.restart(); else exactInTimer.restart() }
    Timer { id: exactOutTimer; interval: 250; onTriggered: card.exact("out") }
    Timer { id: exactInTimer; interval: 250; onTriggered: card.exact("in") }
    function exact(side) {
        var s = side === "out" ? outS : inS
        var f = side === "out" ? outFrame : inFrame
        if (!s || s.frameTemplate || loading || s.clipId === undefined || s.clipId === null || !framesRow) return
        var key = side + ":" + (s.binId || s.clipId) + ":" + f
        if (exactCache[key] || exactBusy[side]) return
        // still moving, or the trim not yet applied: wait (an exact render is graded only inside the timeline clip)
        if (live !== 0 || dragging || trimInFlight || trimQueue.length) { exactLater(side); return }
        var px = Math.ceil(framesRow.frameWidth * Screen.devicePixelRatio)
        if (px <= 0) return
        exactBusy[side] = true
        var gen = cutGen
        var args = { frame: f, width: px, quality: "full", clipId: s.clipId }
        if (s.binId) args.binId = String(s.binId)
        if (seq && seq.id) args.sequence = String(seq.id)
        call("monitor.render_frame", args).then(function (r) {
            exactBusy[side] = false
            if (gen !== cutGen) return
            var url = res(r.url || r.path)
            if (url.length) { exactCache[key] = url; if ((side === "out" ? outFrame : inFrame) === f) setUrl(side, url) }
            if ((side === "out" ? outFrame : inFrame) !== f) exactLater(side)
        }, function () { exactBusy[side] = false })
    }
    // [two-tier, README 9.6] a change PENDING when the card opens (payload.preset {by | to, edge}): shown as the live,
    // unapplied gesture; Apply (Return) commits it as one undo step, Drop (Escape) forgets it. Nothing is applied before.
    readonly property var preset: p.preset || null
    property bool pending: false
    property bool presetStarted: false
    onCanTrimChanged: startPreset()
    function startPreset() {
        if (presetStarted || !preset || (ui && ui.presetDone) || !canTrim) return
        presetStarted = true
        var d = preset.by !== undefined ? preset.by : (preset.to !== undefined ? preset.to - position0 : 0)
        if (!d) return
        modeIndex = preset.edge === "in" ? 2 : 1          // the clip's own edge moves; later clips follow (ripple)
        live = clampLive(d)
        pending = true
        Qt.callLater(function () { pad.forceActiveFocus() })
    }
    function applyPending() { if (!pending) return; pending = false; saveUi({ presetDone: true }); commit() }
    function dropPending() { if (!pending) return; pending = false; saveUi({ presetDone: true }); cancelGesture() }
    Component.onCompleted: {
        Qt.callLater(startPreset)       // the card's state arrives after creation
        confOut = dOut; confIn = dIn
        if (!outS.frameTemplate) want("out", outFrame)
        if (!inS.frameTemplate) want("in", inFrame)
        if (interactive) refresh()                  // also probes that sequence.cut_info exists
        requestLaneMedia()
    }

    // ------------------------------------------------------------------ editing
    function clampLive(d) {
        var c = Math.max(lo, Math.min(hi, d))
        if (c !== d) {
            limitText = c === hi && d > hi
                ? (mode !== "ripple_in" && hi === outHi ? "No more media after " + outName : inEnd - 1 - (inStart0 + dIn) === hi ? inName + " cannot get shorter" : "Limit reached")
                : (mode !== "ripple_out" && lo === inLo ? "No more media before " + inName : outName + " cannot get shorter")
        } else if (limitText.length) {
            limitText = ""
        }
        return c
    }
    function nudge(n) {
        if (!canTrim || loading) return
        errorText = ""
        live = clampLive(live + n)
        if (!pending) nudgeCommit.restart()   // a pending change waits for Apply, nudged or not
    }
    // A burst of nudges = one call. The idle before committing is long enough for deliberate key presses
    // (three Slow durations, about 0.66 s); focus loss, Return, a mode change, play and navigation commit at once.
    Timer { id: nudgeCommit; interval: Math.max(1, Theme.durationSlow * 3); onTriggered: card.commit() }

    // Commits are queued: one sequence.trim_cut in flight at a time, so results arrive in order and a result never
    // wipes out a newer optimistic change. confOut / confIn are what the tool has confirmed.
    property int confOut: 0                       // set from dOut / dIn once, in Component.onCompleted
    property int confIn: 0
    property var trimQueue: []
    property bool trimInFlight: false
    property var edits: ui && ui.edits ? ui.edits : ({})        // per-cut log: {cutId: {out, in, dOut, dIn}}
    function trimArgs(extra) {
        var a = { sequence: String(seq.id || ""), cut: String(cut.id || ""), outClipId: outS.clipId, inClipId: inS.clipId }
        for (var k in extra) a[k] = extra[k]
        return a
    }
    function commit() {
        nudgeCommit.stop()
        var d = live, m = mode
        dragging = false
        if (d === 0) return
        var o = m === "ripple_in" ? 0 : d, i = m === "ripple_out" ? 0 : d
        dOut += o; dIn += i; live = 0                   // optimistic: the picture stays where the artist left it
        var outcome = m === "roll" ? "Rolled the cut " + moved(d, "later", "earlier")
                    : m === "ripple_out" ? outName + " " + (d > 0 ? "extended" : "shortened") + " by " + plural(d, "frame") + "; " + seqText(d).toLowerCase()
                    : inName + " " + (d > 0 ? "shortened at the head" : "extended at the head") + " by " + plural(d, "frame") + "; " + seqText(-d).toLowerCase()
        notice = ""
        enqueue({ args: trimArgs({ mode: m, delta: d }), o: o, i: i, outcome: outcome, verb: "trim" })
    }
    function enqueue(op) {
        op.gen = cutGen; op.cutId = String(cut.id || ""); op.outName = outName; op.inName = inName
        trimQueue.push(op)
        pump()
    }
    function pump() {
        if (trimInFlight || !trimQueue.length) return
        var op = trimQueue[0]
        if (op.gen !== cutGen) { trimQueue.shift(); pump(); return }
        trimInFlight = true
        // the values the card believes are current: the tool refuses or reports when the cut was changed elsewhere
        op.args.expectOutEnd = outEnd0 + confOut; op.args.expectInStart = inStart0 + confIn
        op.args.session = String(cardId) + ":" + op.cutId          // lets the tool merge consecutive calls into one undo entry
        call("sequence.trim_cut", op.args).then(function (r) {
            trimInFlight = false
            trimQueue.shift()
            if (op.gen === cutGen) {
                confOut += op.o; confIn += op.i
                if (r && r.outEnd !== undefined && r.inStart !== undefined) { confOut = r.outEnd - outEnd0; confIn = r.inStart - inStart0 }
                var po = 0, pi = 0
                for (var k = 0; k < trimQueue.length; ++k) { po += trimQueue[k].o; pi += trimQueue[k].i }
                dOut = confOut + po; dIn = confIn + pi           // only pending (newer) changes stay optimistic
                notice = op.outcome
                logEdit(op.cutId, op.outName, op.inName, confOut, confIn)
            } else {
                var e0 = edits[op.cutId] || { dOut: 0, dIn: 0 }
                logEdit(op.cutId, op.outName, op.inName, e0.dOut + op.o, e0.dIn + op.i)
            }
            emitEvent(op.verb === "reset" ? "trim_reset" : "trim", { cut: op.cutId, mode: op.args.mode, delta: op.args.delta || 0,
                                                                    dOut: op.o, dIn: op.i })
            pump()
        }, function (e) {
            trimInFlight = false
            if (isMissingTool(e)) { trimQueue = []; markMissing(); return }
            var dropped = trimQueue.length
            trimQueue = []                               // later changes were built on this one: drop them too
            if (op.gen === cutGen) { dOut = confOut; dIn = confIn }
            errorText = (op.verb === "reset" ? "Could not reset: " : "Could not trim: ") + e + ". The cut is as it was before "
                      + (dropped > 1 ? "these changes." : "this change.")
            refresh()
        })
    }
    function logEdit(id, on, inn, o, i) {
        var e = {}
        for (var k in edits) e[k] = edits[k]
        e[id] = { out: on, "in": inn, dOut: o, dIn: i }
        edits = e
        saveUi({ cutId: cut.id, dOut: confOut, dIn: confIn, edits: e })
    }
    function cutsTrimmed() {
        var n = 0
        for (var k in edits) if (k !== String(cut.id || "") && (edits[k].dOut !== 0 || edits[k].dIn !== 0)) n++
        return n + (changed ? 1 : 0)
    }

    // Resync with the timeline: an undo, an agent edit or a merge may have changed the cut since the card last looked.
    property bool refreshing: false
    function refresh() {
        if (refreshing || !canTrim || loading || navigating || !seq.id || !cut.id) return
        refreshing = true
        var gen = cutGen
        call("sequence.cut_info", { sequence: String(seq.id), cut: String(cut.id) }).then(function (r) {
            refreshing = false
            if (gen !== cutGen || trimInFlight || trimQueue.length || live !== 0 || dragging) return
            if (!r || !r.cut || String(r.cut.id) !== String(cut.id) || !r.cut.out || !r.cut["in"]) return
            if (r.cut.out.end === undefined || r.cut["in"].start === undefined) return
            var o = r.cut.out.end - outEnd0, i = r.cut["in"].start - inStart0
            if (o === confOut && i === confIn) return
            confOut = o; confIn = i; dOut = o; dIn = i
            notice = "The cut was changed elsewhere (an undo or another edit); the card now shows it as it is."
            logEdit(String(cut.id), outName, inName, o, i)
        }, function (e) { refreshing = false; if (isMissingTool(e)) markMissing() })
    }
    Connections {
        target: typeof chat !== "undefined" ? chat : null
        ignoreUnknownSignals: true
        function onContextChanged() { refreshTimer.restart() }
    }
    Timer { id: refreshTimer; interval: Theme.durationSlow; onTriggered: card.refresh() }

    function cancelGesture() { nudgeCommit.stop(); live = 0; dragging = false; limitText = "" }
    function setMode(i) { if (live !== 0) commit(); modeIndex = i; limitText = ""; saveUi({ mode: modes[i] }) }
    function resetCut() {
        cancelGesture()
        if (!changed) return
        var o = -dOut, i = -dIn
        dOut = 0; dIn = 0
        notice = ""
        enqueue({ args: trimArgs({ mode: "set", outEnd: outEnd0, inStart: inStart0 }), o: o, i: i, verb: "reset",
                  outcome: "Back to the cut as it was: " + outName + " → " + inName + " at " + tc(position0) })
    }
    readonly property int seqDuration: seq.duration !== undefined ? seq.duration + seqDelta : -1
    function playAround() {
        if (live !== 0) commit()
        var at = position0 + cutShift
        var to = at + preroll
        if (seqDuration > 0) to = Math.min(to, seqDuration)
        var args = { sequence: String(seq.id || ""), from: Math.max(0, at - preroll), to: to }
        call("monitor.play_range", args).then(function () {
            notice = "Playing " + tc(args.from) + " to " + tc(args.to)
        }, function () {
            call("monitor.seek", { position: args.from }).then(function () {
                notice = "Viewer at " + tc(args.from) + ", " + dur(at - args.from) + " before the cut"
            }, function (e) { errorText = "Could not play around the cut: " + e + "." })
        })
    }
    function navigate(step) {
        if (!canTrim || navigating) return
        if (live !== 0) commit()
        navigating = true; errorText = ""
        call("sequence.cut_info", { sequence: String(seq.id || ""), cut: String(cut.id || ""), step: step }).then(function (r) {
            navigating = false
            if (!r || !r.cut) { errorText = "There is no " + (step > 0 ? "next" : "previous") + " cut."; return }
            var np = {}
            for (var k in p) np[k] = p[k]
            for (var k2 in r) np[k2] = r[k2]
            delete np.demo; delete np.notice; delete np.error
            navPayload = np
            dOut = 0; dIn = 0; confOut = 0; confIn = 0; live = 0; notice = ""; limitText = ""
            saveUi({ cutId: r.cut.id, dOut: 0, dIn: 0 })
            if (typeof chat !== "undefined" && chat && cardId.length) chat.updateCard(cardId, r, "")
        }, function (e) { navigating = false; errorText = "Could not open the " + (step > 0 ? "next" : "previous") + " cut: " + e + "." })
    }
    onPayloadChanged: if (navPayload && payload && payload.cut && navPayload.cut && payload.cut.id === navPayload.cut.id) navPayload = null

    // ------------------------------------------------------------------ body
    FocusScope {
        id: pad
        objectName: "trimPad"
        width: parent.width
        implicitHeight: col.implicitHeight
        activeFocusOnTab: true
        onActiveFocusChanged: if (activeFocus) card.refresh(); else if (card.live !== 0 && !card.dragging && !card.pending) card.commit()
        Keys.onPressed: (e) => {
            var big = (e.modifiers & Qt.ShiftModifier) !== 0
            if (e.key === Qt.Key_Comma || e.key === Qt.Key_Less) { card.nudge(big || e.key === Qt.Key_Less ? -5 : -1); e.accepted = true }
            else if (e.key === Qt.Key_Period || e.key === Qt.Key_Greater) { card.nudge(big || e.key === Qt.Key_Greater ? 5 : 1); e.accepted = true }
            else if (e.key === Qt.Key_Space) { card.playAround(); e.accepted = true }
            else if (e.key === Qt.Key_Up) { card.navigate(-1); e.accepted = true }
            else if (e.key === Qt.Key_Down) { card.navigate(1); e.accepted = true }
            else if ((e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && card.pending) { card.applyPending(); e.accepted = true }
            else if (e.key === Qt.Key_Escape && card.pending) { card.dropPending(); e.accepted = true }
            else if ((e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && card.live !== 0) { card.commit(); e.accepted = true }
            else if (e.key === Qt.Key_Escape && (card.dragging || card.live !== 0)) { scrubArea.cancelled = true; card.cancelGesture(); e.accepted = true }
        }

        ColumnLayout {
            id: col
            width: parent.width
            spacing: Theme.space4

            // ---- a pending change (asked for in the chat): the preview is on screen; nothing is applied yet
            Rectangle {
                objectName: "trimPending"
                Layout.fillWidth: true
                visible: card.pending
                implicitHeight: pendRow.implicitHeight + 2 * Theme.space3
                radius: Theme.radiusSmall
                color: Theme.accentSoft
                RowLayout {
                    id: pendRow
                    x: Theme.space4; y: Theme.space3
                    width: parent.width - 2 * Theme.space4
                    spacing: Theme.space3
                    UiText {
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        text: "Ready to apply: " + (card.modeIndex === 2 ? card.inName + " starts " : card.outName + " ends ")
                              + card.plural(card.live, "frame") + (card.live < 0 ? " earlier" : " later") + ".  Return applies, Esc drops it."
                    }
                    Button { small: true; text: "Drop"; tooltip: "Forget this change (Esc)"; onClicked: card.dropPending() }
                    Button { small: true; primary: true; text: "Apply"; tooltip: "Make this change, one undo step (Return)"; onClicked: card.applyPending() }
                }
            }

            // ---- the cut lives in another document of the library: say where, offer to open it
            RowLayout {
                Layout.fillWidth: true
                visible: card.elsewhere !== null
                spacing: Theme.space3
                Icon { name: "info"; color: Theme.text2 }
                UiText { Layout.fillWidth: true; wrapMode: Text.WordWrap; color: Theme.text2
                         text: card.elsewhere ? "This cut is in the " + card.elsewhere.label + " of the library, which is not open." : "" }
                Button { small: true; text: "Open"; busy: card.opening; enabled: !card.opening
                         tooltip: card.elsewhere ? "Open the " + card.elsewhere.label + " (the current one is saved first)" : ""
                         onClicked: card.openElsewhere() }
            }
            // ---- the two frames
            Row {
                id: framesRow
                Layout.fillWidth: true
                spacing: Theme.space2
                readonly property real frameWidth: Math.floor((width - spacing) / 2)
                onFrameWidthChanged: if (frameWidth > 0) {          // first layout: ask for frames skipped at width 0
                    if (!card.outS.frameTemplate && !card.outToolUrl.length) card.want("out", card.outFrame)
                    if (!card.inS.frameTemplate && !card.inToolUrl.length) card.want("in", card.inFrame)
                }
                CutFrame {
                    width: framesRow.frameWidth
                    aspect: card.aspect
                    source: card.outUrl
                    requesting: card.outRequesting || card.loading
                    placeholder: card.elsewhere ? "In the " + card.elsewhere.label
                                 : card.mediaError.length && !card.outUrl.length ? "No frame: " + card.mediaError : "No frame yet"
                    plates: !card.loading
                    badge: "Out · last frame"
                    label: card.outName; timecode: card.tc(card.outFrame)
                    selected: card.canTrim && card.mode !== "ripple_in" && (card.dragging || card.live !== 0 || pad.activeFocus)
                }
                CutFrame {
                    width: framesRow.frameWidth
                    aspect: card.aspect
                    source: card.inUrl
                    requesting: card.inRequesting || card.loading
                    placeholder: card.elsewhere ? "In the " + card.elsewhere.label
                                 : card.mediaError.length && !card.inUrl.length ? "No frame: " + card.mediaError : "No frame yet"
                    plates: !card.loading
                    badge: "In · first frame"
                    label: card.inName; timecode: card.tc(card.inFrame)
                    selected: card.canTrim && card.mode !== "ripple_out" && (card.dragging || card.live !== 0 || pad.activeFocus)
                }
            }

            // ---- the two shots on one time axis
            Item {
                id: lanes
                objectName: "trimLanes"
                Layout.fillWidth: true
                implicitHeight: laneOut.implicitHeight + laneIn.implicitHeight + Theme.space1
                readonly property real ppf: width / (2 * card.windowFrames)
                readonly property real center: card.dOut          // the applied cut stays in the middle
                onWidthChanged: laneTimer.restart()
                Timer { id: laneTimer; interval: 120; onTriggered: if (!Object.keys(card.laneMedia).length) card.requestLaneMedia() }
                TrimLane {
                    id: laneOut
                    width: parent.width; height: implicitHeight
                    side: "out"; name: card.outName
                    center: lanes.center; ppf: lanes.ppf; animate: !card.dragging
                    offset: -card.outEnd0
                    edge: card.outEdge
                    edgeActive: card.canTrim && card.mode !== "ripple_in"
                    mediaFrom: (card.outS.mediaStart || 0) - card.outEnd0; mediaTo: card.outMediaEnd - card.outEnd0
                    readonly property var stripM: card.laneOf("out", "strip")
                    readonly property var waveM: card.laneOf("out", "wave")
                    strip: stripM ? card.res(stripM.source) : ""
                    stripFrom: stripM ? stripM.from : 0; stripTo: stripM ? stripM.to : 0
                    wave: waveM ? card.res(waveM.source) : ""
                    waveFrom: waveM ? waveM.from : 0; waveTo: waveM ? waveM.to : 0
                    reserveWave: true
                    readonly property int handleLeft: card.outMediaEnd - (card.outEnd0 + card.outEdge)
                    handleText: handleLeft > 0 ? card.dur(handleLeft) + " more media" : "End of media"
                    handleWarn: handleLeft <= 0
                }
                TrimLane {
                    id: laneIn
                    y: laneOut.height + Theme.space1
                    width: parent.width; height: implicitHeight
                    side: "in"; name: card.inName
                    center: lanes.center; ppf: lanes.ppf; animate: !card.dragging
                    offset: -(card.inStart0 + card.dIn + card.liveIn) + card.inEdge
                    edge: card.inEdge
                    edgeActive: card.canTrim && card.mode !== "ripple_out"
                    mediaFrom: card.inMediaStart + offset
                    mediaTo: (card.inS.mediaEnd !== undefined ? card.inS.mediaEnd : card.inEnd + card.windowFrames * 4) + offset
                    readonly property var stripM: card.laneOf("in", "strip")
                    readonly property var waveM: card.laneOf("in", "wave")
                    strip: stripM ? card.res(stripM.source) : ""
                    stripFrom: stripM ? stripM.from : 0; stripTo: stripM ? stripM.to : 0
                    wave: waveM ? card.res(waveM.source) : ""
                    waveFrom: waveM ? waveM.from : 0; waveTo: waveM ? waveM.to : 0
                    reserveWave: true
                    readonly property int handleLeft: (card.inStart0 + card.dIn + card.liveIn) - card.inMediaStart
                    handleText: handleLeft > 0 ? card.dur(handleLeft) + " more media" : "Start of media"
                    handleWarn: handleLeft <= 0
                }
                Rectangle {   // the grip on the edit point
                    visible: card.canTrim
                    x: laneIn.xOf(card.inEdge) - width / 2
                    y: laneOut.height - height / 2 + Theme.space1 / 2
                    width: Theme.knobWidth; height: Theme.knobHeight; radius: Theme.radiusSmall
                    color: scrubArea.pressed ? Theme.knobActive : Theme.knob
                    border.width: Theme.borderWidth; border.color: Theme.pictureEdge
                    Behavior on x { enabled: !card.dragging; NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
                }
                MouseArea {
                    id: scrubArea
                    anchors.fill: parent
                    enabled: card.canTrim && !card.loading
                    cursorShape: Qt.SizeHorCursor
                    preventStealing: true
                    property real x0: 0
                    property int live0: 0
                    property bool cancelled: false
                    onPressed: (m) => {
                        pad.forceActiveFocus()
                        nudgeCommit.stop()
                        card.errorText = ""
                        x0 = m.x; live0 = card.live; cancelled = false
                        card.dragging = true
                    }
                    onPositionChanged: (m) => {
                        if (!cancelled) card.live = card.clampLive(live0 + Math.round((m.x - x0) / lanes.ppf))
                    }
                    onReleased: if (!cancelled) card.commit(); else card.dragging = false
                    onCanceled: card.cancelGesture()
                    property real swipe: 0                     // horizontal trackpad swipe -> frame nudges; vertical passes on
                    onWheel: (w) => {
                        var dx = w.pixelDelta.x !== 0 ? w.pixelDelta.x : w.angleDelta.x / 8
                        var dy = w.pixelDelta.y !== 0 ? w.pixelDelta.y : w.angleDelta.y / 8
                        if (Math.abs(dx) <= Math.abs(dy) || card.dragging) { w.accepted = false; return }
                        w.accepted = true
                        swipe += dx
                        var n = Math.trunc(swipe / lanes.ppf)
                        if (n !== 0) { swipe -= n * lanes.ppf; card.nudge(n) }
                    }
                }
                FocusRing { target: lanes; shown: pad.activeFocus; targetRadius: Theme.radiusFrame }
            }

            // ---- controls
            Flow {
                Layout.fillWidth: true
                visible: card.canTrim
                spacing: Theme.space4
                Segmented {
                    model: card.narrow ? [{ text: "Roll", tooltip: "Move the cut; the sequence keeps its length" },
                                          { text: "Rip. out", tooltip: "Ripple the outgoing shot's end" },
                                          { text: "Rip. in", tooltip: "Ripple the incoming shot's start" }]
                                       : [{ text: "Roll", tooltip: "Move the cut; the sequence keeps its length" },
                                          { text: "Ripple out", tooltip: "Change where the outgoing shot ends; everything after moves" },
                                          { text: "Ripple in", tooltip: "Change where the incoming shot starts; everything after moves" }]
                    currentIndex: card.modeIndex
                    onActivated: (i) => card.setMode(i)
                }
                Row {
                    spacing: Theme.space1
                    Button { small: true; text: "−5"; tooltip: "5 frames earlier (Shift+,)"; enabled: !card.loading; onClicked: card.nudge(-5) }
                    Button { small: true; text: "−1"; tooltip: "1 frame earlier (,)"; enabled: !card.loading; onClicked: card.nudge(-1) }
                    Button { small: true; text: "+1"; tooltip: "1 frame later (.)"; enabled: !card.loading; onClicked: card.nudge(1) }
                    Button { small: true; text: "+5"; tooltip: "5 frames later (Shift+.)"; enabled: !card.loading; onClicked: card.nudge(5) }
                }
                Row {
                    spacing: Theme.space1
                    Button { small: true; variant: "quiet"; icon: "play"; text: "Play around"
                             tooltip: "Play " + card.dur(card.preroll) + " either side of the cut (Space)"; enabled: !card.loading; onClicked: card.playAround() }
                    Button { small: true; variant: "quiet"; icon: "reset"; text: "Reset"
                             tooltip: "Back to the cut as it was when this card opened"; enabled: card.changed || card.live !== 0; onClicked: card.resetCut() }
                }
            }

            UiText {   // the pad takes keys: say so while it has focus
                Layout.fillWidth: true
                visible: card.canTrim
                role: "meta"; color: Theme.text3; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
                text: (pad.activeFocus ? "" : "Click the strips for keys:  ") + ", .  nudge 1 frame  ·  Shift ×5  ·  ↑ ↓  cut  ·  Space  play  ·  Return  apply  ·  Esc  cancel"
            }

            // ---- readout and consequence
            GridLayout {
                Layout.fillWidth: true
                columns: card.narrow ? 1 : 2
                columnSpacing: Theme.space5
                rowSpacing: Theme.space1
                UiText {
                    role: "value"
                    Layout.fillWidth: true
                    wrapMode: Text.Wrap
                    text: card.cutLine() + "  ·  " + card.tc(card.position0 + card.cutShift)
                }
                UiText {
                    role: "value"
                    visible: !(card.mode === "roll" && card.seqDelta === 0 && card.canTrim)
                    Layout.alignment: card.narrow ? Qt.AlignLeft : Qt.AlignRight
                    text: card.seqText(card.seqDelta) + (card.seqDelta !== 0 ? "  (" + (card.seqDelta > 0 ? "+" : "−") + card.dur(card.seqDelta) + ")" : "")
                    color: card.seqDelta !== 0 ? Theme.textPrimary : Theme.text2
                }
                UiText {
                    Layout.fillWidth: true; Layout.columnSpan: card.narrow ? 1 : 2
                    visible: card.canTrim
                    text: card.modeSentence()
                    color: Theme.text3
                    wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
                }
                UiText {   // always holds its line, so an outcome appearing after a nudge does not move the card
                    Layout.fillWidth: true; Layout.columnSpan: card.narrow ? 1 : 2
                    wrapMode: Text.Wrap
                    text: (card.errorText.length ? card.errorText : card.limitText.length ? card.limitText
                        : card.notice) || " "
                    color: card.errorText.length ? Theme.danger : card.limitText.length ? Theme.warn : Theme.text2
                }
                Row {
                    Layout.columnSpan: card.narrow ? 1 : 2
                    visible: card.agentWorking && card.canTrim
                    spacing: Theme.space2
                    BusyDots { anchors.verticalCenter: parent.verticalCenter }
                    UiText { text: "The agent is working; your trims are applied in order with its edits."; color: Theme.agentMark }
                }
            }
        }
    }
}

// Payload (from sequence.cut_info, the agent, or a fixture):
// { sequence: {id, name}, fps, aspect (display), window (frames each side, default 2 s), preroll (frames),
//   mode: "roll" | "ripple_out" | "ripple_in", loading, error, notice,
//   cut: { id, index, count, track, position (sequence frame of the cut),
//          out:  { clipId, binId, name, in, end (exclusive), mediaStart, mediaEnd (exclusive): source frames,
//                  lastFrame (URL of frame end-1, optional), frameTemplate / frameStep / frameBase / pad / frameMin / frameMax,
//                  strip: {source, from, to}, audio: {source, from, to} },
//          in:   { clipId, binId, name, start, end (exclusive), mediaStart, mediaEnd, firstFrame, ...same } } }
