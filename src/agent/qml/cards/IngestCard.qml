/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// The arrival of footage (lead's decision (b)): one line with progress in shots while pictures fill in, then one
// sentence and the shoots as pictures ("Your footage is in: 3 shoots: the boat, lunch at the harbour and the walk
// home. 48 shots, about 39 minutes."). No stages, no counts of pictures, no pipeline names, no file names, no paths.
// A shot that cannot be read was already retried once by itself; it is "a damaged shot", set aside in one line with
// Try again / Leave it out, its raw cause in Details; never a tile, never counted, never listed twice (IL-8, IL-10).
// Stop answers at once ("Stopping…") and the card then says honestly what is kept (IL-9).
// The payload is the fold of the arrival's events: make_fixtures.py:fold() is the reference.
//   phase     waiting | running | done | failed | cancelled;  stopping: Stop was pressed
//   base      URL prefix for the relative picture paths; t, seconds, files (shots, damaged ones excluded once done)
//   clips[{id, name, caption?, thumb, strip?, duration, flags[], shoot}]   shoots[{id, title, shots, thumb}]
//   attention[{clip, name, thumb, flags[]}], damaged[{clip, file, words, details}], errors[{clip, stage, details}],
//   warnings[{path, reason}], summary (the sentence), arrival {done, total}, message (failed)
// Tools: library.ingest_cancel (Stop), library.ingest {resume: true} (Resume / Try again), library.leave_out {clipIds},
//        monitor.open {clip} (a picture), ui.card (Show them: a footage card with the shots that need a look).
CardFrame {
    id: card
    title: payload.title || "Your footage"
    readonly property string phase: payload.phase || "waiting"
    readonly property bool running: phase === "running" || phase === "waiting"
    readonly property var facts: payload.facts || ({})
    readonly property var clips: payload.clips || []
    readonly property var stages: payload.stages || []
    readonly property var attention: payload.attention || []
    readonly property var shoots: payload.shoots || []
    readonly property string attentionWords: { var seen = {}, o = []
        for (var i = 0; i < attention.length; ++i) { var t = flagText(attention[i].flags); if (t.length && !seen[t]) { seen[t] = true; o.push(t) } }
        return o.slice(0, 3).join("; ") }
    readonly property var problems: (payload.errors || []).length + (payload.failed || []).length
    readonly property int files: Math.max(payload.files || 0, clips.length)
    readonly property int analysed: stageDone("probe")
    readonly property string libName: (payload.library && payload.library.name) || "footage"
    agentBusy: typeof chat !== "undefined" && chat ? chat.busy : false

    readonly property var damaged: (payload.damaged || []).filter(function (d) { return !(card.ui.leftOut && card.ui.leftOut[d.clip]) })
    readonly property bool stopping: !!payload.stopping && running
    // the sentence at the end names the shoots by their current titles (library.title_shoot patches payload.shoots)
    readonly property string arrivalSentence: {
        if (payload.summaryTail === undefined || !shoots.length) return payload.summary || "Your footage is in."
        var t = shoots.map(function (s) { return s.title })
        var names = t.length === 1 ? t[0] : t.slice(0, -1).join(", ") + " and " + t[t.length - 1]
        return "Your footage is in: " + t.length + (t.length === 1 ? " shoot: " : " shoots: ") + names + ". " + payload.summaryTail
    }
    subtitle: ""
    summary: phase === "done" ? arrivalSentence : (payload.summary || (phase === "failed" ? "Stopped before the end" : ""))

    // ------------------------------------------------------------------ helpers (bindings only, no per-frame work)
    function url(p) {
        if (!p || !p.length) return ""
        if (/^[a-z]+:/.test(p)) return p
        var b = payload.base || ""
        if (!/^[a-z]+:/.test(b)) b = Qt.resolvedUrl(b)
        return b + p
    }
    function stage(id) { for (var i = 0; i < stages.length; ++i) if (stages[i].id === id) return stages[i]; return null }
    function stageDone(id) { var s = stage(id); return s ? s.done : 0 }
    function secs(s) {
        if (s === undefined || s === null) return ""
        s = Math.max(0, s)
        if (s < 10) return s.toFixed(1) + " s"
        if (s < 60) return Math.round(s) + " s"
        var m = Math.floor(s / 60), r = Math.round(s % 60)
        return m + ":" + (r < 10 ? "0" : "") + r
    }
    function duration(s) {
        s = Math.round(s || 0)
        var h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, r = s % 60
        return h ? h + " h " + m + " min" : m ? m + " min" + (m < 10 && r ? " " + r + " s" : "") : r + " s"
    }
    readonly property var flagWords: ({ "very-short": "very short", "shaky": "shaky throughout", "shaky-start": "shaky start",
                                        "shaky-end": "shaky end", "silent-audio": "no sound", "audio-clipping": "sound distorts",
                                        "overexposed": "overexposed", "underexposed": "underexposed", "possibly-soft": "maybe soft",
                                        "unknown-log-format": "log format unknown", "lens-unknown": "lens unknown" })
    // a shot's label on this card: its caption; a camera file name never (VOCABULARY.md; the file is in Details)
    function shotLabel(c) {
        if (!c) return ""
        if (c.caption) return c.caption
        var n = String(c.name || c.clip || c.id || "")
        return /\.(mp4|mov|mxf|mts|avi|mkv)$/i.test(n) || /^[A-Z]\d{4}/.test(n) || /^A\d{3}_/.test(n) ? "A shot" : n
    }
    function flagText(fl) { var o = []; for (var i = 0; i < (fl || []).length; ++i) o.push(flagWords[fl[i]] || fl[i]); return o.join(", ") }
    // overall progress: weighted by the measured cost of each stage
    readonly property var weights: ({ probe: 0.08, thumbnail: 0.1, groups: 0.02, decode: 0.45, audio: 0.08, quality: 0.04,
                                      vision: 0.05, grade: 0.16, plan: 0.02 })
    readonly property real progress: {
        if (phase === "done") return 1
        var p = 0
        for (var i = 0; i < stages.length; ++i) { var s = stages[i]; if (s.total > 0) p += (weights[s.id] || 0) * Math.min(1, s.done / s.total) }
        return p
    }
    // elapsed: the last event's time plus a 1 Hz local tick while running
    property real _stamp: Date.now()
    property real _now: Date.now()
    onPayloadChanged: { _stamp = Date.now(); _now = _stamp }
    Timer { interval: 1000; repeat: true; running: card.phase === "running" && card.expanded && card.visible; onTriggered: card._now = Date.now() }
    readonly property real elapsed: phase === "running" ? (payload.t || 0) + (_now - _stamp) / 1000 : (payload.seconds || payload.t || 0)

    // ------------------------------------------------------------------ which tools exist
    property var missingLocal: ({})
    function toolOk(name) {
        if (!name) return false
        if (missingLocal[name] || (card.ui.missingTools && card.ui.missingTools[name])) return false
        if (Array.isArray(payload.tools)) return payload.tools.indexOf(name) >= 0
        if (typeof chat !== "undefined" && chat && chat.tools) { var t = chat.tools
            for (var i = 0; i < t.length; ++i) if (t[i] === name) return true
            return false }
        return true
    }
    function noteMissing(name, e) {
        if (!/unknown tool|not available|no such tool/i.test(String(e))) return false
        var m = Object.assign({}, missingLocal); m[name] = true; missingLocal = m
        var u = Object.assign({}, card.ui.missingTools || {}); u[name] = true; card.saveUi({ missingTools: u })
        return true
    }
    // open a clip in the viewer; without monitor.open, show it in a library card (which can open it)
    function openClip(id, name) {
        if (!id) return
        // [shot] the chat window: the shot opens in the conversation, in the scrub player (README 27)
        if (toolOk("shot.show")) {
            card.call("shot.show", { shot: id }).then(function () { card.emitEvent("open_clip", { clip: id }) },
                                                      function (e) { if (noteMissing("shot.show", e)) openClip(id, name)
                                                                     else actionError.text = "That shot didn't open; nothing changed. Try again" })
            return
        }
        var viaMonitor = toolOk("monitor.open")
        var p = viaMonitor ? card.call("monitor.open", { clip: id })
                           : card.call("ui.card", { op: "post", card: "library", payload: { title: name || id, clips: [id] } })
        p.then(function () { card.emitEvent("open_clip", { clip: id }) },
               function (e) { if (viaMonitor && noteMissing("monitor.open", e)) openClip(id, name)
                              else actionError.text = "That shot didn't open; nothing changed. Try again" })
    }

    property bool stopAsked: false
    function cancel() { stopAsked = true
                        card.call("library.ingest_cancel", { library: libName }).then(function () { card.emitEvent("cancel", {}) },
                                                                                        function (e) { card.stopAsked = false; noteMissing("library.ingest_cancel", e); actionError.text = "Couldn't stop; it carries on. Try again" }) }
    function leaveOut(ids) {
        card.call("library.leave_out", { clipIds: ids }).then(function () {
            var m = Object.assign({}, card.ui.leftOut || {}); for (var i = 0; i < ids.length; ++i) m[ids[i]] = true
            card.saveUi({ leftOut: m }); card.emitEvent("leave_out", { clips: ids.length })
        }, function (e) { actionError.text = card.artistError(e, "That didn't change") })
    }
    function resume() {
        card.call("library.ingest", { resume: true, library: libName }).then(function () { card.emitEvent("resume", {}) },
                                                                            function (e) { noteMissing("library.ingest", e); actionError.text = card.artistError(e, "That didn't start") })
    }
    function review() {
        var ids = []
        for (var i = 0; i < attention.length; ++i) ids.push(attention[i].clip)
        card.call("ui.card", { op: "post", card: "library",
                               payload: { title: "Needs a look", collection: "tag:needs-attention", clips: ids } }).then(
            function () { card.emitEvent("review", { clips: ids.length }) },
            function (e) { actionError.text = "Couldn't show your footage; nothing changed. Try again" })
    }

    actions: [
        Button {
            visible: card.phase === "running" && card.interactive && card.toolOk("library.ingest_cancel") && !card.stopping && !card.stopAsked
            small: true; variant: "quiet"; text: "Stop"
            tooltip: "Stop; the shots already in stay"
            busy: card.pending
            onClicked: card.cancel()
        }
    ]

    ColumnLayout {
        width: parent.width
        spacing: Theme.space4

        // ---------------------------------------------------------------- waiting
        Row {
            visible: card.phase === "waiting"
            spacing: Theme.space2; height: Theme.chipHeight
            Spinner { anchors.verticalCenter: parent.verticalCenter; running: card.phase === "waiting"; color: Theme.agentMark }
            UiText { anchors.verticalCenter: parent.verticalCenter; text: "Getting ready to look at your footage" }
        }

        // ---------------------------------------------------------------- the one line (and the sentence at the end)
        ColumnLayout {
            visible: card.phase !== "waiting"
            Layout.fillWidth: true
            spacing: Theme.space2
            UiText {
                objectName: "arrivalLine"
                Layout.fillWidth: true
                role: card.phase === "done" ? "agent" : "body"
                wrapMode: Text.Wrap
                color: card.phase === "failed" ? Theme.danger : Theme.textPrimary
                text: card.stopping || (card.stopAsked && card.phase === "running") ? "Stopping. The shots already in stay."
                    : card.phase === "running" ? (card.files > 0 ? "Getting to know your footage · " + Math.min(card.analysed, card.files) + " of " + card.files + " shots"
                                                                 : "Getting to know your footage")
                    : card.phase === "done" ? card.arrivalSentence
                    : card.phase === "cancelled" ? "Stopped. " + (card.clips.length === 1 ? "One shot is" : card.clips.length + " shots are")
                                                   + " in; the rest wait until you resume."
                    : "Getting to know your footage stopped before the end. What was done is kept. Resume to pick up where it left off."
            }
            ProgressBar {
                Layout.fillWidth: true
                visible: card.phase === "running"
                implicitHeight: 2
                value: card.progress
                tone: "agent"
                Behavior on value { NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
            }
        }

        // ---------------------------------------------------------------- pictures filling in (while it arrives)
        GridView {
            id: mosaic
            visible: card.files > 0 && (card.phase === "running" || card.phase === "cancelled" || (card.phase === "done" && card.shoots.length === 0))
            Layout.fillWidth: true
            readonly property int cols: Math.max(4, Math.floor(width / (card.narrow ? Theme.thumbWidth * 0.3 : Theme.thumbWidth * 0.36)))
            readonly property int maxRows: 3
            cellWidth: Math.floor(width / cols)
            cellHeight: Math.round(cellWidth * 9 / 16)
            Layout.preferredHeight: Math.min(Math.ceil(count / cols), maxRows) * cellHeight
            model: card.files
            interactive: Math.ceil(count / cols) > maxRows
            boundsBehavior: Flickable.StopAtBounds
            clip: true
            cacheBuffer: cellHeight * 2
            reuseItems: true
            activeFocusOnTab: true
            keyNavigationEnabled: true
            currentIndex: -1
            onActiveFocusChanged: if (activeFocus && currentIndex < 0 && count > 0) currentIndex = 0
            Keys.onReturnPressed: open(currentIndex)
            Keys.onSpacePressed: open(currentIndex)
            function open(i) { if (i >= 0 && i < card.clips.length) card.openClip(card.clips[i].id, card.shotLabel(card.clips[i])) }
            delegate: Item {
                id: cell
                width: mosaic.cellWidth; height: mosaic.cellHeight
                readonly property var c: index < card.clips.length ? card.clips[index] : null
                readonly property bool skims: !!(c && c.strip && c.strip.path && (c.strip.rows || 1) === 1)
                FrameImage {
                    visible: !cell.skims || !skimArea.containsMouse
                    anchors.fill: parent
                    anchors.margins: Theme.borderWidth
                    source: cell.c ? card.url(cell.c.thumb) : ""
                    aspect: 16 / 9
                    fill: true
                    selected: mosaic.activeFocus && mosaic.currentIndex === index
                }
                FilmStrip {   // hover skimming on the pre-extracted strip (no decoding)
                    visible: cell.skims && skimArea.containsMouse
                    anchors.fill: parent
                    anchors.margins: Theme.borderWidth
                    mode: "skim"
                    source: cell.skims && skimArea.containsMouse ? card.url(cell.c.strip.path) : ""
                    frames: cell.skims ? cell.c.strip.count : 1
                    duration: cell.c ? cell.c.duration || 0 : 0
                    fps: 24000 / 1001
                    skimAt: skimArea.containsMouse ? Math.max(0, Math.min(0.999, skimArea.mouseX / width)) : -1
                }
                MouseArea {
                    id: skimArea
                    objectName: "arrivalShot"
                    anchors.fill: parent
                    enabled: !!cell.c
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: { mosaic.currentIndex = index; mosaic.open(index) }
                }
                Rectangle {   // not looked at yet: a dim well
                    anchors.fill: parent; anchors.margins: Theme.borderWidth
                    radius: Theme.radiusFrame; color: Theme.well; visible: !parent.c
                    opacity: 0.6
                }
            }
        }

        // ---------------------------------------------------------------- the shoots, as pictures (when it is in)
        GridView {
            id: shootGrid
            objectName: "arrivalShoots"
            visible: card.phase === "done" && card.shoots.length > 0
            Layout.fillWidth: true
            readonly property int cols: Math.max(2, Math.min(card.shoots.length, Math.floor(width / (Theme.thumbWidth * 0.9))))
            cellWidth: Math.floor(width / cols)
            cellHeight: Math.round(cellWidth * 9 / 16) + Theme.rowHeight * 2
            Layout.preferredHeight: Math.min(Math.ceil(card.shoots.length / cols), 2) * cellHeight
            interactive: Math.ceil(card.shoots.length / cols) > 2
            boundsBehavior: Flickable.StopAtBounds
            clip: true
            model: card.shoots
            delegate: Item {
                width: shootGrid.cellWidth; height: shootGrid.cellHeight
                Column {
                    anchors { fill: parent; margins: Theme.space2 }
                    spacing: Theme.space1
                    FrameImage {
                        width: parent.width; height: Math.round(width * 9 / 16)
                        source: card.url(modelData.thumb)
                        aspect: 16 / 9; fill: true
                    }
                    UiText { width: parent.width; text: modelData.title; color: Theme.textPrimary; elide: Text.ElideRight }
                    UiText { width: parent.width; role: "value"; color: Theme.text3
                             text: modelData.shots + (modelData.shots === 1 ? " shot" : " shots") }
                }
            }
        }

        // ---------------------------------------------------------------- damaged shots: one line each, two choices
        Repeater {
            model: card.phase === "done" || card.phase === "cancelled" ? card.damaged : []
            RowLayout {
                objectName: "damagedShot"
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.rowHeight
                spacing: Theme.space3
                Icon { name: "warning"; size: Theme.iconSize - 2; color: Theme.warn }
                UiText {
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                    text: "A damaged shot: " + (modelData.words || "it can't be played") + ". Everything else is in."
                }
                Button { small: true; variant: "quiet"; text: "Try again"; visible: card.toolOk("library.ingest"); onClicked: card.resume() }
                Button { small: true; variant: "quiet"; text: "Leave it out"; visible: card.toolOk("library.leave_out")
                         onClicked: card.leaveOut([modelData.clip]) }
            }
        }

        // ---------------------------------------------------------------- shots that need a look
        RowLayout {
            Layout.fillWidth: true
            visible: card.phase === "done" && card.attention.length > 0
            spacing: Theme.space3
            UiText {
                Layout.fillWidth: true
                color: Theme.text2
                wrapMode: Text.Wrap
                text: (card.attention.length === 1 ? "One shot needs" : card.attention.length + " shots need") + " a look: " + card.attentionWords
            }
            Button {
                small: true; variant: "quiet"
                text: "Show " + (card.attention.length === 1 ? "it" : "them")
                busy: card.pending
                onClicked: card.review()
            }
        }

        UiText { id: actionError; visible: text.length > 0; color: Theme.danger; Layout.fillWidth: true; wrapMode: Text.Wrap }

        // the technical truth of what could not be read or was left aside: camera files, raw causes (no paths)
        Details {
            Layout.fillWidth: true
            expanded: card.ui && card.ui.detailsExpanded === true
            onToggled: function (e) { card.saveUi({ detailsExpanded: e }) }
            text: {
                var l = [], d = card.damaged, e = card.payload.errors || [], w = card.payload.warnings || []
                for (var i = 0; i < d.length; ++i) l.push((d[i].file || d[i].clip || "") + "  damaged: " + (d[i].details || ""))
                for (var k = 0; k < e.length; ++k) l.push(String(e[k].clip || "") + "  " + (e[k].stage || "") + ": " + (e[k].details || e[k].message || ""))
                for (var j = 0; j < w.length; ++j) l.push(String(w[j].path || "") + "  not footage: " + String(w[j].reason || ""))
                if ((card.payload.message || "").length && card.phase === "failed") l.push(card.payload.message)
                if ((card.payload.details || "").length) l.push(card.payload.details)
                if (card.errorDetails.length) l.push(card.errorDetails)
                return l.join("\n")
            }
        }

        // ---------------------------------------------------------------- buttons
        RowLayout {
            visible: (card.phase === "cancelled" || card.phase === "failed") && card.toolOk("library.ingest")
            Layout.fillWidth: true
            spacing: Theme.space3
            Item { Layout.fillWidth: true }
            Button {
                text: card.phase === "failed" ? "Try again" : "Resume"
                icon: "reset"
                busy: card.pending
                onClicked: card.resume()
            }
        }
    }

    // a tooltip on text without making it interactive for clicks (Mac: no hover-only function; this is extra info)
    component ToolTipArea: MouseArea {
        property string text: ""
        anchors.fill: parent
        hoverEnabled: text.length > 0
        enabled: text.length > 0
        acceptedButtons: Qt.NoButton
        Tooltip { text: parent.text; shown: parent.containsMouse }
    }
}
