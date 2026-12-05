/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// The ingest card: live progress of the analysis of dropped footage, then its summary.
// The payload is the fold of the ingest pipeline's JSON events (agentic/autoedit/INGEST.md); the reference fold is
// src/agent/qml/dev/fixtures/ingest-setup/make_fixtures.py:fold(). The application re-posts it with chat.updateCard
// on every event (at most ~10 per second is plenty).
//   phase     waiting | running | done | failed | cancelled
//   base      URL prefix for the relative picture paths (the library folder, "file:///.../"); relative to cards/
//   t, seconds, files, library{name}, items[{name, kind}] (waiting)
//   stages[{id, label, done, total, first_t, last_t}]
//   clips[{id, name, thumb, aspect, anamorphic, confidence, flags[], shoot}]
//   facts{cameras[], format, log_formats{name: n}, duration_s, shoots[{id, title, clips, scenes, was?}],
//         anamorphic{clips, confidence, squeeze}, faces, animals}
//   attention[{clip, name, thumb, flags[]}], errors[{clip, stage, message, details}], warnings[{path, reason}],
//   failed[{clip, name, file, reason, details}], missing[], documents[{id, file, profile, sequences}], message, reason
//   tools[]   optional: the tool names registered when the card was posted (the poster fills it from the registry);
//             a button whose tool is not there is not shown. Without it, a tool that answers "unknown tool" once is
//             remembered as missing (ui.missingTools) and its button is hidden from then on.
// Tools: library.ingest_cancel {library} (Stop), library.ingest {resume: true, library} (Resume / Try again),
//        monitor.open {clip} (click a picture or an attention row; falls back to a library card showing that clip),
//        ui.card {op: "post", card: "library", payload: {collection: "tag:needs-attention", clips}} (Review).
//   clips[].strip {path, count} (one-row skim sprite from the "strip" event): hover skims the clip in place.
CardFrame {
    id: card
    title: payload.title || "Your footage"
    readonly property string phase: payload.phase || "waiting"
    readonly property bool running: phase === "running" || phase === "waiting"
    readonly property var facts: payload.facts || ({})
    readonly property var clips: payload.clips || []
    readonly property var stages: payload.stages || []
    readonly property var attention: payload.attention || []
    readonly property var problems: (payload.errors || []).length + (payload.failed || []).length
    readonly property int files: Math.max(payload.files || 0, clips.length)
    readonly property int analysed: stageDone("probe")
    readonly property string libName: (payload.library && payload.library.name) || "footage"
    agentBusy: typeof chat !== "undefined" && chat ? chat.busy : false

    subtitle: phase === "waiting" ? "waiting to start"
            : (files ? files + " shots" : "")
    summary: payload.summary || (phase === "done" ? "Got to know " + analysed + " shots" : phase === "failed" ? "Stopped before the end" : "")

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
        var viaMonitor = toolOk("monitor.open")
        var p = viaMonitor ? card.call("monitor.open", { clip: id })
                           : card.call("ui.card", { op: "post", card: "library", payload: { title: name || id, clips: [id] } })
        p.then(function () { card.emitEvent("open_clip", { clip: id }) },
               function (e) { if (viaMonitor && noteMissing("monitor.open", e)) openClip(id, name)
                              else actionError.text = "Could not open " + (name || id) + ": " + e })
    }

    function cancel() { card.call("library.ingest_cancel", { library: libName }).then(function () { card.emitEvent("cancel", {}) },
                                                                                        function (e) { noteMissing("library.ingest_cancel", e); actionError.text = "Couldn't stop; it carries on. Try again" }) }
    function resume() {
        card.call("library.ingest", { resume: true, library: libName }).then(function () { card.emitEvent("resume", {}) },
                                                                            function (e) { noteMissing("library.ingest", e); actionError.text = "Could not restart: " + e })
    }
    function review() {
        var ids = []
        for (var i = 0; i < attention.length; ++i) ids.push(attention[i].clip)
        card.call("ui.card", { op: "post", card: "library",
                               payload: { title: "Needs attention", collection: "tag:needs-attention", clips: ids } }).then(
            function () { card.emitEvent("review", { clips: ids.length }) },
            function (e) { actionError.text = "Couldn't show your footage; nothing changed. Try again" })
    }

    actions: [
        Button {
            visible: card.phase === "running" && card.interactive && card.toolOk("library.ingest_cancel")
            small: true; variant: "quiet"; text: "Stop"
            tooltip: "Stop the analysis; finished work is kept"
            busy: card.pending
            onClicked: card.cancel()
        }
    ]

    ColumnLayout {
        width: parent.width
        spacing: Theme.space4

        // ---------------------------------------------------------------- waiting: what was dropped
        Flow {
            visible: card.phase === "waiting"
            Layout.fillWidth: true
            spacing: Theme.space2
            Repeater { model: card.payload.items || []
                       Chip { kind: "attach"; icon: modelData.kind === "folder" ? "folder" : "film"; text: modelData.name || "" } }
            Row { spacing: Theme.space2; height: Theme.chipHeight
                  Spinner { anchors.verticalCenter: parent.verticalCenter; running: card.phase === "waiting"; color: Theme.agentMark }
                  UiText { anchors.verticalCenter: parent.verticalCenter; text: "Waiting to start" } }
            UiText { width: parent.width; visible: !!card.payload.note; text: card.payload.note || ""; color: Theme.text3; wrapMode: Text.Wrap }
        }

        // ---------------------------------------------------------------- headline + overall progress
        ColumnLayout {
            visible: card.phase !== "waiting"
            Layout.fillWidth: true
            spacing: Theme.space2
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.space3
                UiText {
                    Layout.fillWidth: true
                    role: "body"
                    wrapMode: Text.Wrap
                    color: card.phase === "failed" ? Theme.danger : Theme.textPrimary
                    text: card.phase === "running" ? (card.analysed < card.files ? "Getting to know your footage · " + card.analysed + " of " + card.files + " shots"
                                                      : "Getting to know your footage · " + card.files + " shots")
                        : card.phase === "done" ? "Looked through " + card.analysed + " shots: " + ((card.facts.shoots || []).length) + " shoots, "
                                                   + card.duration(card.facts.duration_s) + " of footage"
                        : card.phase === "cancelled" ? "Stopped after " + card.secs(card.elapsed) + ": " + card.stageDone("decode")
                                                        + " of " + card.files + " shots looked at. What was done is kept."
                        : (card.payload.message || "Getting to know your footage stopped before the end. What was done is kept. Resume to pick up where it left off.")
                }
                UiText { role: "value"; color: Theme.text3; text: card.secs(card.elapsed); visible: card.phase !== "failed" }
            }
            ProgressBar {
                Layout.fillWidth: true
                visible: card.phase === "running" || card.phase === "cancelled"
                value: card.progress
                tone: card.phase === "cancelled" ? "warn" : "agent"
                Behavior on value { NumberAnimation { duration: Theme.durationSlow; easing.type: Theme.easing } }
            }
        }

        // ---------------------------------------------------------------- the mosaic: one cell per file, fills in
        GridView {
            id: mosaic
            visible: card.files > 0 && !(card.phase === "failed" && card.clips.length === 0)
            Layout.fillWidth: true
            readonly property int cols: Math.max(4, Math.floor(width / (card.narrow ? Theme.thumbWidth * 0.3 : Theme.thumbWidth * 0.36)))
            property bool showAll: false
            readonly property int rowsTotal: Math.ceil(count / cols)
            readonly property int maxRows: showAll ? 8 : card.phase === "done" ? 3 : 4
            readonly property int hidden: Math.max(0, count - maxRows * cols)
            cellWidth: Math.floor(width / cols)
            cellHeight: Math.round(cellWidth * 9 / 16)
            Layout.preferredHeight: Math.min(Math.ceil(count / cols), maxRows) * cellHeight
            model: card.files
            interactive: Math.ceil(count / cols) > maxRows
            boundsBehavior: Flickable.StopAtBounds
            clip: true
            cacheBuffer: cellHeight * 2
            reuseItems: true
            // keyboard: Tab focuses the mosaic, arrows move, Return or Space opens the clip in the viewer
            activeFocusOnTab: true
            keyNavigationEnabled: true
            currentIndex: -1
            onActiveFocusChanged: if (activeFocus && currentIndex < 0 && count > 0) currentIndex = 0
            Keys.onReturnPressed: open(currentIndex)
            Keys.onSpacePressed: open(currentIndex)
            function open(i) { if (i >= 0 && i < card.clips.length) card.openClip(card.clips[i].id, card.clips[i].name) }
            delegate: Item {
                id: cell
                width: mosaic.cellWidth; height: mosaic.cellHeight
                readonly property var c: index < card.clips.length ? card.clips[index] : null
                readonly property bool current: mosaic.activeFocus && mosaic.currentIndex === index
                readonly property bool skims: !!(c && c.strip && c.strip.path && (c.strip.rows || 1) === 1)
                readonly property string tip: c ? card.shotLabel(c) + (c.flags && c.flags.length && card.phase === "done" ? ": " + card.flagText(c.flags) : "") : ""
                FrameImage {
                    visible: !cell.skims || !skim.hovered
                    anchors.fill: parent
                    anchors.margins: Theme.borderWidth
                    source: cell.c ? card.url(cell.c.thumb) : ""
                    aspect: 16 / 9
                    fill: true
                    selected: cell.current
                    attention: !!(cell.c && cell.c.flags && cell.c.flags.length && card.phase === "done")
                    badge: cell.c && cell.c.anamorphic && width >= Theme.thumbWidth * 0.4 ? "1.6×" : ""
                }
                FilmStrip {   // hover skimming on the pre-extracted strip (no decoding); hidden until hovered
                    id: skim
                    readonly property bool hovered: skimArea.containsMouse
                    visible: cell.skims && hovered
                    anchors.fill: parent
                    anchors.margins: Theme.borderWidth
                    mode: "skim"
                    source: cell.skims && hovered ? card.url(cell.c.strip.path) : ""
                    frames: cell.skims ? cell.c.strip.count : 1
                    duration: cell.c ? cell.c.duration || 0 : 0
                    fps: 24000 / 1001
                    skimAt: hovered ? Math.max(0, Math.min(0.999, skimArea.mouseX / width)) : -1
                }
                MouseArea {   // click opens the clip in the viewer; hover skims (extra, never the only way)
                    id: skimArea
                    anchors.fill: parent
                    enabled: !!cell.c
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: { mosaic.currentIndex = index; mosaic.open(index) }
                    Tooltip { text: cell.tip; shown: skimArea.containsMouse && !cell.skims && cell.tip.length > 0 }
                }
                Rectangle {   // not probed yet: a dimmer well
                    anchors.fill: parent; anchors.margins: Theme.borderWidth
                    radius: Theme.radiusFrame; color: Theme.well; visible: !parent.c
                    opacity: 0.6
                }
            }
            Rectangle {   // scroll position hint when the mosaic scrolls
                visible: mosaic.interactive
                anchors.right: parent.right
                y: mosaic.visibleArea.yPosition * mosaic.height
                width: Theme.space1; height: Math.max(Theme.space4, mosaic.visibleArea.heightRatio * mosaic.height)
                radius: width / 2; color: Theme.knobOff
            }
        }

        RowLayout {   // says how much of the mosaic is below the fold, and lets the user see it all
            Layout.fillWidth: true
            visible: mosaic.visible && (mosaic.hidden > 0 || mosaic.showAll) && mosaic.rowsTotal > 3
            UiText { role: "meta"; color: Theme.text3; Layout.fillWidth: true
                     text: mosaic.showAll ? card.files + " shots" + (mosaic.hidden > 0 ? ", scroll for " + mosaic.hidden + " more" : "")
                                          : "+" + mosaic.hidden + " more below" }
            Button { small: true; variant: "quiet"; text: mosaic.showAll ? "Show less" : "Show all " + card.files
                     onClicked: mosaic.showAll = !mosaic.showAll }
        }

        // ---------------------------------------------------------------- facts as they become known
        GridLayout {
            Layout.fillWidth: true
            visible: card.phase !== "waiting" && card.analysed > 0
            columns: card.narrow ? 1 : 2
            columnSpacing: Theme.space4
            rowSpacing: 0
            KeyValueRow { Layout.fillWidth: true; key: "Camera"
                          value: (card.facts.cameras || []).join(", ") || "unknown"; visible: !!card.facts.cameras }
            KeyValueRow { Layout.fillWidth: true; key: "Recorded"; value: card.facts.format || ""; visible: !!card.facts.format }
            KeyValueRow {
                Layout.fillWidth: true; key: "Log"; visible: !!card.facts.log_formats
                value: { var lf = card.facts.log_formats || {}, o = []; for (var k in lf) o.push(k + (Object.keys(lf).length > 1 ? " (" + lf[k] + ")" : ""))
                         return o.join(", ") + (Object.keys(lf).length === 1 ? ", all " + card.analysed : "") }
                tone: card.facts.log_formats && card.facts.log_formats.unknown ? "warn" : ""
            }
            KeyValueRow {
                Layout.fillWidth: true; key: "Anamorphic"; visible: card.analysed > 0
                readonly property var a: card.facts.anamorphic
                value: !a ? "none found" : a.clips + " shots at " + (a.squeeze || 1.6) + "×, confidence " + Math.round((a.confidence || 0) * 100) + " %"
                tone: a && a.confidence < 0.6 ? "warn" : ""
            }
            KeyValueRow { Layout.fillWidth: true; key: "Length"; visible: !!card.facts.duration_s
                          // the sum of the probed clips' durations; "so far" until every file has been probed
                          value: card.duration(card.facts.duration_s) + (card.analysed < card.files ? " so far, " + card.analysed + " of " + card.files + " shots"
                                                                                                     : " in " + card.analysed + " shots") }
            // (faces / animals counts are not shown: they become library tag collections, not technical facts)
        }

        // shoots, as soon as the grouping is known
        ColumnLayout {
            visible: (card.facts.shoots || []).length > 0
            Layout.fillWidth: true
            spacing: 0
            SectionHeader { Layout.fillWidth: true; text: "Shoots"; detail: (card.facts.shoots || []).length + " found from capture times" }
            Repeater {
                model: card.facts.shoots || []
                RowLayout {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Theme.rowHeight
                    spacing: Theme.space3
                    UiText { role: "value"; color: Theme.text3; text: (index + 1); Layout.preferredWidth: Theme.space5; horizontalAlignment: Text.AlignRight }
                    UiText { Layout.fillWidth: true; color: Theme.textPrimary; text: modelData.title
                             ToolTipArea { text: modelData.was ? "Was: " + modelData.was : "" } }
                    UiText { role: "value"; color: Theme.text2
                             text: modelData.clips + " shots" + (modelData.scenes > 1 ? " · " + modelData.scenes + " scenes" : "") }
                }
            }
        }

        // ---------------------------------------------------------------- stages: counts and time
        Disclosure {
            id: stagesToggle
            visible: card.phase !== "waiting"
            text: "Stages"
            detail: card.phase === "done" ? "took " + card.secs(card.payload.seconds) : card.phase === "running" ? "" : ""
            expanded: card.ui.stagesOpen !== undefined ? card.ui.stagesOpen : card.phase === "running"
            onToggled: function (e) { card.saveUi({ stagesOpen: e }) }
        }
        ColumnLayout {
            visible: stagesToggle.visible && stagesToggle.expanded
            Layout.fillWidth: true
            spacing: 0
            Repeater {
                model: card.stages
                RowLayout {
                    id: srow
                    Layout.fillWidth: true
                    Layout.preferredHeight: Theme.rowHeight
                    spacing: Theme.space3
                    readonly property bool finished: modelData.total > 0 && modelData.done >= modelData.total
                    readonly property bool started: modelData.done > 0 || (modelData.first_t !== null && modelData.first_t !== undefined)
                    readonly property bool active: card.phase === "running" && !finished && (started || index === 0)
                    Item {
                        Layout.preferredWidth: Theme.iconSize; Layout.preferredHeight: Theme.iconSize
                        Spinner { anchors.centerIn: parent; running: srow.active; visible: srow.active; color: Theme.agentMark }
                        Icon { anchors.centerIn: parent; visible: srow.finished; name: "check"; size: Theme.iconSize - 4; color: Theme.ok }
                        Rectangle { anchors.centerIn: parent; visible: !srow.finished && !srow.active
                                    width: Theme.space2; height: width; radius: width / 2; color: Theme.knobOff }
                    }
                    UiText { text: modelData.label; Layout.preferredWidth: Theme.labelWidth * 1.6
                             color: srow.finished || srow.active ? Theme.textPrimary : Theme.text3 }
                    ProgressBar { Layout.fillWidth: true; visible: modelData.total > 1 && !card.narrow
                                  value: modelData.total ? modelData.done / modelData.total : 0
                                  tone: srow.finished ? "neutral" : "agent" }
                    Item { Layout.fillWidth: true; visible: modelData.total <= 1 || card.narrow }
                    UiText { role: "value"; horizontalAlignment: Text.AlignRight; Layout.preferredWidth: Theme.fieldWidth
                             color: srow.finished ? Theme.text2 : Theme.textPrimary
                             text: !srow.started && !srow.finished ? "" : modelData.total > 1 ? modelData.done + "/" + modelData.total : srow.finished ? "done" : "" }
                    UiText { role: "value"; color: Theme.text3; horizontalAlignment: Text.AlignRight; Layout.preferredWidth: Theme.fieldWidth * 0.8
                             text: modelData.first_t !== null && modelData.first_t !== undefined
                                   ? card.secs((srow.finished ? modelData.last_t : card.elapsed) - (modelData.total > 1 ? modelData.first_t : 0)) : "" }
                }
            }
        }

        // ---------------------------------------------------------------- the end: what needs the artist's attention
        ColumnLayout {
            visible: card.phase === "done" || card.phase === "cancelled" || card.phase === "failed"
            Layout.fillWidth: true
            spacing: 0
            SectionHeader {
                Layout.fillWidth: true
                visible: card.attention.length > 0
                text: "Needs attention"
                detail: card.attention.length + (card.attention.length === 1 ? " shot" : " shots")
            }
            ListView {   // virtualised; at most 6 rows high, scrolls beyond
                id: attnList
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(count, 6) * (Theme.rowHeight + Theme.space3)
                visible: count > 0
                model: card.attention
                interactive: count > 6
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                activeFocusOnTab: true
                keyNavigationEnabled: true
                currentIndex: -1
                onActiveFocusChanged: if (activeFocus && currentIndex < 0 && count > 0) currentIndex = 0
                Keys.onReturnPressed: { var a = card.attention[currentIndex]; if (a) card.openClip(a.clip, a.name) }
                Keys.onSpacePressed: { var a = card.attention[currentIndex]; if (a) card.openClip(a.clip, a.name) }
                delegate: Item {
                  width: attnList.width
                  height: Theme.rowHeight + Theme.space3
                  Rectangle {   // hover / keyboard highlight; click anywhere on the row opens the clip
                      anchors.fill: parent; radius: Theme.radiusSmall
                      color: Theme.panelAlt
                      visible: arowArea.containsMouse || (attnList.activeFocus && attnList.currentIndex === index)
                  }
                  MouseArea { id: arowArea; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                              onClicked: { attnList.currentIndex = index; card.openClip(modelData.clip, modelData.name) } }
                  RowLayout {
                    anchors.fill: parent
                    anchors.rightMargin: Theme.space2
                    spacing: Theme.space3
                    FrameImage { Layout.preferredWidth: Math.round(Theme.rowHeight * 16 / 9); Layout.preferredHeight: Theme.rowHeight
                                 source: card.url(modelData.thumb); fill: true }
                    UiText { role: "value"; text: card.shotLabel(modelData); Layout.preferredWidth: Theme.labelWidth }
                    UiText { Layout.fillWidth: true; color: Theme.warn; text: card.flagText(modelData.flags) }
                    Icon { name: "chevron-right"; size: Theme.iconSize - 4; color: Theme.text3; visible: arowArea.containsMouse }
                }
                }
            }
            Repeater {   // clips that could not be read at all, and per-clip errors
                model: (card.payload.failed || []).concat(card.payload.errors || [])
                RowLayout {
                    Layout.fillWidth: true; Layout.preferredHeight: Theme.rowHeight; spacing: Theme.space3
                    Icon { name: "warning"; size: Theme.iconSize - 2; color: Theme.danger }
                    UiText { role: "value"; text: modelData.caption || "A shot"; Layout.preferredWidth: Theme.labelWidth }
                    UiText { Layout.fillWidth: true; color: Theme.danger
                             text: modelData.reason ? "can't be played (damaged?); everything else is fine" : "couldn't be looked at fully; it is still usable" }
                }
            }
            Repeater {
                model: card.payload.warnings || []
                RowLayout {
                    Layout.fillWidth: true; Layout.preferredHeight: Theme.rowHeight; spacing: Theme.space3
                    Icon { name: "info"; size: Theme.iconSize - 2; color: Theme.text3 }
                    UiText { Layout.fillWidth: true; text: "Something that isn't footage was left out" }
                }
            }
            // the technical truth of what could not be read or was left out: camera files, paths, raw causes
            Details {
                Layout.fillWidth: true
                expanded: card.ui && card.ui.detailsExpanded === true
                onToggled: function (e) { card.saveUi({ detailsExpanded: e }) }
                text: {
                    var l = [], f = (card.payload.failed || []).concat(card.payload.errors || []), w = card.payload.warnings || []
                    for (var i = 0; i < f.length; ++i)
                        l.push((f[i].file || f[i].name || f[i].clip || "") + "  " + (f[i].reason ? "could not be read: " + f[i].reason : (f[i].stage || "") + ": " + (f[i].details || f[i].message || "")))
                    for (var j = 0; j < w.length; ++j) l.push(String(w[j].path || "") + "  skipped: " + String(w[j].reason || ""))
                    if ((card.payload.details || "").length) l.push(card.payload.details)
                    return l.join("\n")
                }
            }
            UiText {
                visible: card.phase === "done" && card.attention.length === 0 && card.problems === 0
                text: "Nothing needs your attention."
                color: Theme.text2
                Layout.preferredHeight: Theme.rowHeight
            }
            UiText {
                visible: card.phase === "done" && (card.payload.documents || []).length > 0
                Layout.fillWidth: true
                Layout.topMargin: Theme.space3
                wrapMode: Text.Wrap
                color: Theme.text2
                text: { var d = card.payload.documents || [], o = []
                        for (var i = 0; i < d.length; ++i) o.push(d[i].profile.split(" ")[1] + " (" + d[i].sequences + (d[i].sequences === 1 ? " shoot" : " shoots") + ")")
                        return "Getting the picture right for " + o.join(" and ") + "." }
            }
        }

        UiText { id: actionError; visible: text.length > 0; color: Theme.danger; Layout.fillWidth: true; wrapMode: Text.Wrap }

        // ---------------------------------------------------------------- buttons
        RowLayout {
            visible: card.interactive || card.phase === "done" || card.phase === "cancelled" || card.phase === "failed"
            Layout.fillWidth: true
            spacing: Theme.space3
            Item { Layout.fillWidth: true }
            Button {
                visible: (card.phase === "cancelled" || card.phase === "failed") && card.toolOk("library.ingest")
                text: card.phase === "failed" ? "Try again" : "Resume"
                icon: "reset"
                busy: card.pending
                onClicked: card.resume()
            }
            Button {
                visible: card.phase === "done" && card.attention.length > 0
                primary: true
                text: "Review " + card.attention.length + (card.attention.length === 1 ? " shot" : " shots")
                icon: "library"
                busy: card.pending
                onClicked: card.review()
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
