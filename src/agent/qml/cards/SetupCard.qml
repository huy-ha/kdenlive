/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "../controls/Tools.js" as Tools

// The set-up card: ONE sentence ("Ready to cut. I set the frame for your widescreen lens, brought the log footage to a
// natural look and evened the levels.") and the list of what was taken care of (controls/TookCareOf.qml: one folded
// line, one sentence per item, its own Undo by a compensating operation, rule 3). "Adjust set-up" opens the override
// rows in film words (frame shape, speed of motion, the natural base look, levels); Details holds pixels, rates, the
// colour pipeline and counts. Every line follows the film itself (setup.state, re-read after every change, undo and
// redo included: IL-7), so what the card claims stays true.
// Payload (reference builder: src/agent/qml/dev/fixtures/ingest-setup/make_fixtures.py:setup_payload()):
//   title, sentence, items[TookCareOf item + {kind: lens|look|levels|steady|hold, document, bins?}], groups[...], detailsText, documents[]
//   groups[{id, title, rows[row]}], row {id, label, value, why?, document?, by, control}
//   control (one of)
//     {type: "menu",     tool, arg, args, current, options[{text, value}]}        -> tool(args + {arg: value})
//     {type: "check",    on{tool, args}, off{tool, args}, checked}                 -> on.tool(on.args) / off.tool(off.args)
//     {type: "loudness", tool, args, target, presets[{text, value}]}               -> tool(args + {target_lufs})
// ui.rows[rowId] = {state: "applying"|"applied"|"failed", by, value, text, checked, error}; ui.careOpen, ui.adjustOpen
CardFrame {
    id: card
    title: payload.title || "Ready to cut"
    agentBusy: typeof chat !== "undefined" && chat ? chat.busy : false
    readonly property var groups: payload.groups || []
    // overlay of row states: the persisted ui.rows plus changes made since this delegate was created
    property var local: ({})
    readonly property var rowsUi: { var r = {}, a = (card.ui && card.ui.rows) || {}, k
                                    for (k in a) r[k] = a[k]
                                    for (k in local) r[k] = local[k]
                                    return r }
    property var openLocal: ({})
    function isOpen(gid) { return openLocal[gid] !== undefined ? openLocal[gid] : !!(card.ui.open && card.ui.open[gid]) }
    function setOpen(gid, o) { var m = Object.assign({}, openLocal); m[gid] = o; openLocal = m
                               var u = Object.assign({}, card.ui.open || {}); u[gid] = o; card.saveUi({ open: u }) }
    readonly property int overridden: { var n = 0; for (var k in rowsUi) if (rowsUi[k].by === "user" && rowsUi[k].state === "applied") n++; return n }
    readonly property int applying: { var n = 0; for (var k in rowsUi) if (rowsUi[k].state === "applying") n++; return n }
    subtitle: overridden ? overridden + " changed by you" : ""
    summary: payload.sentence || payload.summary || ""

    // ------------------------------------------------------------------ what the film really is now (IL-7)
    property var liveState: null
    property int liveSerial: 0
    function refreshLive() {
        if (!toolOk("setup.state")) return
        var n = ++liveSerial
        Tools.call(chat, "setup.state", {}, { taskId: card.taskId, origin: "qml:setup:state" }).then(function (r) {
            if (n === card.liveSerial) card.liveState = r || {}
        }, function () {})
    }
    Timer { id: liveTimer; interval: 400; onTriggered: card.refreshLive() }
    Component.onCompleted: liveTimer.restart()
    Connections {
        target: typeof chat !== "undefined" ? chat : null
        ignoreUnknownSignals: true
        function onProjectChanged(change) {
            // an undo or redo makes the card's own memory of overrides stale: the film is read again instead
            if (change && (change.cause === "undo" || change.cause === "redo" || change.cause === "document")) {
                card.local = ({}); card.saveUi({ rows: {} })
            }
            liveTimer.restart()
        }
        function onLibraryChanged() { liveTimer.restart() }
    }
    readonly property string currentDocument: {
        var lib = typeof chat !== "undefined" && chat ? chat.library || {} : {}
        if (lib.currentDocument) return lib.currentDocument
        var d = payload.documents || []
        return d.length === 1 ? d[0] : ""
    }
    function itemState(it) {
        if (busyItems[it.id]) return "working"
        if (it.document && currentDocument.length && it.document !== currentDocument) return "elsewhere"
        var s = liveState
        if (!s) return "done"
        if (it.kind === "lens") {
            var have = {}, l = s.lens || []
            for (var i = 0; i < l.length; ++i) have[String(l[i].bin)] = true
            for (var j = 0; j < (it.bins || []).length; ++j) if (have[String(it.bins[j])]) return "done"
            return (it.bins || []).length ? "undone" : "done"
        }
        if (it.kind === "look") return s.look && s.look.on > 0 ? "done" : (s.look && s.look.off > 0 ? "undone" : "done")
        if (it.kind === "levels") return s.levels && s.levels.evened > 0 ? "done" : "undone"
        if (it.kind === "steady") return s.steady && s.steady.on > 0 ? "done" : (s.steady && s.steady.off > 0 ? "undone" : "done")
        if (it.kind === "hold") return s.hold && s.hold.on > 0 ? "done" : (s.hold && s.hold.off > 0 ? "undone" : "done")
        return "done"
    }
    property var busyItems: ({})
    property var itemErrors: ({})
    readonly property var itemStates: { var o = {}, it = payload.items || []; for (var i = 0; i < it.length; ++i) o[it[i].id] = itemState(it[i]); return o }
    function runItem(it, call, what) {
        var b = Object.assign({}, busyItems); b[it.id] = true; busyItems = b
        var e0 = Object.assign({}, itemErrors); delete e0[it.id]; itemErrors = e0
        card.call(call.tool, call.args || {}).then(function () {
            var b2 = Object.assign({}, card.busyItems); delete b2[it.id]; card.busyItems = b2
            card.emitEvent(what, { item: it.id })
            card.refreshLive()
        }, function (e) {
            var b2 = Object.assign({}, card.busyItems); delete b2[it.id]; card.busyItems = b2
            var m = Object.assign({}, card.itemErrors); m[it.id] = card.artistError(e, "That didn't change") ; card.itemErrors = m
            card.refreshLive()
        })
    }

    // ------------------------------------------------------------------ which tools exist
    property var missingLocal: ({})
    function toolOk(name) {
        if (!name) return false
        if (missingLocal[name] || (card.ui.missingTools && card.ui.missingTools[name])) return false
        if (Array.isArray(payload.tools)) return payload.tools.indexOf(name) >= 0
        // chat.tools is a QStringList: a sequence wrapper that is not always a JS Array, so index it generically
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
    // the explicit on / off calls of a check control (older payloads: tool / offTool / args)
    function checkCall(c, on) {
        if (on) return c.on || { tool: c.tool, args: c.args || {} }
        return c.off || (c.offTool ? { tool: c.offTool, args: c.args || {} } : null)
    }
    // the tools a row's control needs; a row is overridable here only when all of them exist
    function controlTools(c) {
        if (!c) return []
        if (c.type === "check") { var a = checkCall(c, true), b = checkCall(c, false); return [a && a.tool, b && b.tool] }
        return [c.tool]
    }
    function canOverride(c) { var t = controlTools(c); if (!t.length) return false
                              for (var i = 0; i < t.length; ++i) if (!toolOk(t[i])) return false; return true }
    readonly property int lockedRows: { var n = 0
        for (var i = 0; i < groups.length; ++i) { var rs = groups[i].rows || []
            for (var j = 0; j < rs.length; ++j) if (rs[j].control && !canOverride(rs[j].control)) n++ }
        return n }
    function openClip(row) {
        var squeeze = (rowsUi[row.id] || {}).enabled === false ? 1 : ((rowsUi[row.id] || {}).factor || (row.control && row.control.factor) || 1)
        var viaMonitor = toolOk("monitor.open")
        var p = viaMonitor ? card.call("monitor.open", { clip: row.clip, squeeze: squeeze })
                           : card.call("ui.card", { op: "post", card: "library", payload: { title: row.label || row.clip, clips: [row.clip] } })
        p.then(function () { card.emitEvent("open_clip", { clip: row.clip }) },
               function (e) { if (viaMonitor && noteMissing("monitor.open", e)) openClip(row)
                              else setRow(row.id, Object.assign({}, rowsUi[row.id] || {}, { state: "failed", error: "That didn't open; nothing changed. Try again" })) })
    }

    function url(p) {
        if (!p || !p.length) return ""
        if (/^[a-z]+:/.test(p)) return p
        var b = payload.base || ""
        if (!/^[a-z]+:/.test(b)) b = Qt.resolvedUrl(b)
        return b + p
    }
    function setRow(id, st) {
        var m = Object.assign({}, local); m[id] = st; local = m
        var all = Object.assign({}, (card.ui && card.ui.rows) || {}); all[id] = st
        card.saveUi({ rows: all })
    }
    // Override a row: show it re-applying, call its tool, keep the new value or say what failed and what was kept.
    function apply(row, tool, extraArgs, patch, eventData) {
        var prev = rowsUi[row.id] || {}
        var st = Object.assign({}, prev, patch, { state: "applying", error: "" })
        setRow(row.id, st)
        var args = Object.assign({}, row.control.args || {}, extraArgs)
        card.call(tool, args).then(function (r) {
            setRow(row.id, Object.assign({}, st, { state: "applied", by: "user" }))
            card.refreshLive()
            card.emitEvent("override", Object.assign({ row: row.id, tool: tool }, eventData || extraArgs))
        }, function (e) {
            if (noteMissing(tool, e)) {   // not a failure of the override: this build cannot do it yet
                setRow(row.id, Object.assign({}, prev, { state: "failed", error: "This can't be changed here yet; it stays "
                                                         + row.value + ". Ask in the chat." }))
                return
            }
            var kept = prev.state === "applied" ? (prev.text || row.value) : row.value
            setRow(row.id, Object.assign({}, prev, { state: "failed",
                                                      error: card.artistError(e, "That didn't change") + " It stays " + kept + "." }))
            card.refreshLive()
        })
    }
    function fmtLufs(v) { return (v < 0 ? "−" + Math.abs(v) : String(v)) + " LUFS" }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space4

        UiText {
            objectName: "setupSentence"
            Layout.fillWidth: true
            role: "agent"
            wrapMode: Text.Wrap
            visible: text.length > 0
            text: card.payload.sentence || card.payload.intro || ""
        }

        TookCareOf {
            Layout.fillWidth: true
            items: card.payload.items || []
            states: card.itemStates
            errors: card.itemErrors
            enabled: card.interactive || card.cardState === "done"
            expanded: card.ui && card.ui.careOpen === true
            onToggled: function (e) { card.saveUi({ careOpen: e }) }
            onUndoRequested: function (it) { card.runItem(it, it.undo, "undo_item") }
            onRedoRequested: function (it) { card.runItem(it, it.redo, "redo_item") }
        }

        Disclosure {
            id: adjust
            objectName: "adjustSetup"
            visible: card.groups.length > 0
            text: "Adjust set-up"
            expanded: card.ui && card.ui.adjustOpen === true
            onToggled: function (e) { card.saveUi({ adjustOpen: e }) }
        }

        UiText {   // honest about rows that cannot be changed here
            Layout.fillWidth: true
            visible: adjust.expanded && card.interactive && card.lockedRows > 0
            wrapMode: Text.Wrap
            color: Theme.text3
            text: card.lockedRows === 1 ? "One of these can't be changed here yet; ask in the chat." : card.lockedRows + " of these can't be changed here yet; ask in the chat."
        }

        Repeater {
            model: adjust.expanded ? card.groups : []
            ColumnLayout {
                id: grp
                Layout.fillWidth: true
                spacing: 0
                readonly property var g: modelData
                readonly property int limit: g.collapsedRows || 0
                readonly property bool open: limit === 0 || card.isOpen(g.id)
                readonly property var shown: open || !g.rows ? (g.rows || []) : g.rows.slice(0, limit)
                SectionHeader {
                    Layout.fillWidth: true
                    text: grp.g.title
                    detail: grp.g.detail || ""
                }
                UiText {
                    visible: (grp.g.rows || []).length === 0
                    text: grp.g.empty || "Nothing to do"
                    color: Theme.text3
                    Layout.preferredHeight: Theme.rowHeight
                }
                ListView {   // virtualised: a long group (de-squeeze per clip) scrolls inside a bounded height
                    id: rowsView
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.min(contentHeight, Theme.rowHeight * 2.4 * 10)
                    interactive: contentHeight > Theme.rowHeight * 2.4 * 10
                    boundsBehavior: Flickable.StopAtBounds
                    clip: true
                    model: grp.shown
                    spacing: 0
                    reuseItems: true
                    delegate: SetupRow { width: rowsView.width; row: modelData }
                }
                Disclosure {
                    visible: grp.limit > 0 && (grp.g.rows || []).length > grp.limit
                    text: grp.open ? "Show fewer" : "Show all " + (grp.g.rows || []).length
                    expanded: grp.open
                    onToggled: function (e) { card.setOpen(grp.g.id, e) }
                }
            }
        }

        // the technical truth of the set-up (frame size in pixels, frame rate, colour pipeline, the film's files): the
        // rows above say it in film words (VOCABULARY.md); payload.details is [{key, value}] from the set-up
        Details {
            Layout.fillWidth: true
            text: (card.payload.detailsText || "") + (card.errorDetails.length ? "\n" + card.errorDetails : "")
            rows: card.payload.details || []
            expanded: card.ui && card.ui.detailsExpanded === true
            onToggled: function (e) { card.saveUi({ detailsExpanded: e }) }
        }
    }

    // ------------------------------------------------------------------ one row
    // wide:   [dot] label | value · why ..................... [control]
    // narrow: [dot] label | value ........................... [control]
    //                     | why
    component SetupRow: Item {
        id: r
        property var row: ({})
        readonly property var c: row.control || null
        readonly property var st: card.rowsUi[row.id] || ({})
        readonly property bool busy: st.state === "applying"
        readonly property bool failed: st.state === "failed"
        readonly property string by: st.state === "applied" && st.by ? st.by : (row.by || "agent")
        // set-up stays overridable after it is done ("applied; override any row"); only superseded / failed cards are frozen
        readonly property bool editable: (card.interactive || card.cardState === "done") && !!c
        readonly property bool overridable: !!c && card.canOverride(c)
        readonly property real squeezeNow: !c || c.type !== "squeeze" ? 1 : st.enabled === false || (st.enabled === undefined && c.enabled === false) ? 1 : (st.factor || c.factor || 1)
        // what the film really is (setup.state) wins over the card's memory, so a row follows undo and outside changes
        readonly property string liveValue: {
            var s = card.liveState
            if (!s || !c || (row.document && card.currentDocument.length && row.document !== card.currentDocument)) return ""
            if (row.id.indexOf("format:") === 0 && s.frame) return s.frame.width / s.frame.height > 2 ? "widescreen 2.39" : "16:9"
            if (row.id.indexOf("grade:") === 0 && s.look) return s.look.on > 0 ? "on" : s.look.off > 0 ? "off" : ""
            // "Night scenes": the film's exposure of those shots (by bin, kept across reopening) says which way the row is
            if (row.id.indexOf("lift:") === 0 && s.exposure && c.shots && c.shots.length) {
                var up = 0, down = 0
                for (var i = 0; i < c.shots.length; ++i) {
                    var x = s.exposure[String(c.shots[i].bin)]
                    if (x === undefined) continue
                    if (Math.abs(x - c.shots[i].to) < 0.005) ++up
                    else if (Math.abs(x - c.shots[i].from) < 0.005) ++down
                }
                return up > 0 && down === 0 ? c.onValue : down > 0 && up === 0 ? c.offValue : ""
            }
            if (row.id === "loudness" && s.levels && st.state === undefined)
                return s.levels.evened > 0 ? "evened, " + s.levels.evened + " of " + s.levels.shots + " shots" : "as recorded"
            return ""
        }
        readonly property string valueText: {
            if (liveValue.length && st.state !== "applying") return liveValue
            if (!c || st.state === undefined || failed) return row.value || ""
            if (c.type === "menu") return st.text || row.value
            if (c.type === "squeeze") return (st.enabled === false ? "off: shown as recorded" : (st.factor || c.factor) + "×  " + (c.mode || ""))
            if (c.type === "check") return st.checked === false ? (c.offValue || "removed") : st.checked === true && c.onValue ? c.onValue : row.value
            if (c.type === "loudness") { var p = c.presets || [], v = st.value !== undefined ? st.value : c.target
                                         for (var i = 0; i < p.length; ++i) if (p[i].value === v) return p[i].text.toLowerCase()
                                         return "custom" }
            return row.value
        }
        // long reasons get their own (wrapping) line instead of being cut off
        readonly property bool twoLines: card.narrow || failed || !!row.thumb || (row.why || "").length > 44 || (!!c && c.type === "loudness")
        implicitHeight: lines.implicitHeight + Theme.space2
        height: implicitHeight
        opacity: c && c.type === "check" && st.checked === false && !busy ? Theme.dimmedOpacity + 0.2 : 1

        Rectangle {   // the row being re-applied: a quiet band so the eye finds it
            anchors.fill: parent
            color: Theme.panelAlt
            visible: r.busy
            radius: Theme.radiusSmall
        }
        RowLayout {
            id: lines
            anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter }
            spacing: Theme.space3
            Item {   // the picture at the de-squeezed width it will have in the sequence; click opens it in the viewer
                visible: !!r.row.thumb
                Layout.preferredWidth: Math.round(Theme.rowHeight * 1.6 * 16 / 9 * 1.6)
                Layout.preferredHeight: Theme.rowHeight * 1.6
                Layout.alignment: Qt.AlignVCenter
                FrameImage {
                    id: thumb
                    anchors.verticalCenter: parent.verticalCenter
                    height: parent.height
                    // the stored thumbnail is recorded-squeeze 16:9; stretch it by the factor, as the sequence will
                    width: Math.round(height * 16 / 9 * r.squeezeNow)
                    Behavior on width { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }
                    source: r.row.thumb ? card.url(r.row.thumb) : ""
                    fill: false
                    aspect: 16 / 9 * r.squeezeNow
                    hoverable: true
                    badge: r.squeezeNow !== 1 ? r.squeezeNow.toFixed(2).replace(/0$/, "") + "×" : "as recorded"
                    attention: r.row.confidence !== undefined && r.row.confidence < 0.6
                    onClicked: card.openClip(r.row)
                }
            }
            UiText {
                Layout.preferredWidth: r.row.thumb || card.narrow ? Theme.labelWidth * 0.6 : Theme.labelWidth
                elide: Text.ElideRight
                Layout.alignment: r.twoLines ? Qt.AlignTop : Qt.AlignVCenter
                Layout.topMargin: r.twoLines ? Theme.space1 : 0
                text: r.row.label || ""
                horizontalAlignment: r.row.thumb ? Text.AlignLeft : Text.AlignRight
                role: r.row.thumb ? "value" : "label"
            }
            Item {   // agent / you mark, or the spinner while re-applying
                Layout.preferredWidth: Theme.space3; Layout.preferredHeight: Theme.rowHeight
                Layout.alignment: r.twoLines ? Qt.AlignTop : Qt.AlignVCenter
                Rectangle { anchors.centerIn: parent; visible: !r.busy; width: Theme.space2; height: width; radius: width / 2
                            color: r.failed ? Theme.danger : r.by === "user" ? Theme.userMark : Theme.agentMark }
                Spinner { anchors.centerIn: parent; running: r.busy; visible: r.busy; color: Theme.agentMark; size: Theme.space4 }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                RowLayout {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Theme.rowHeight
                    spacing: Theme.space3
                    UiText {
                        role: "value"
                        text: r.valueText
                        color: r.busy ? Theme.text2 : Theme.textPrimary
                        Layout.maximumWidth: r.twoLines ? -1 : implicitWidth
                        Layout.fillWidth: r.twoLines
                    }
                    UiText {   // the why, on the same line when there is room
                        visible: !r.twoLines
                        Layout.fillWidth: true
                        text: r.busy ? "Changing…" : (r.row.why || "")
                        color: r.busy ? Theme.agentMark : Theme.text3
                        MouseArea {   // the full reason when it is cut off (extra information only)
                            id: whyHover
                            anchors.fill: parent
                            hoverEnabled: parent.truncated
                            acceptedButtons: Qt.NoButton
                        }
                        Tooltip { text: r.row.why || ""; shown: whyHover.containsMouse && parent.truncated }
                    }
                }
                UiText {
                    visible: r.twoLines
                    Layout.fillWidth: true
                    Layout.bottomMargin: Theme.space1
                    text: r.failed ? r.st.error : r.busy ? "Changing…"
                        : (r.row.why || "")
                    color: r.failed ? Theme.danger : r.busy ? Theme.agentMark
                         : r.row.confidence !== undefined && r.row.confidence < 0.6 ? Theme.warn : Theme.text3
                    wrapMode: Text.Wrap
                }
            }
            // ---------------------------------------------- the override control
            Loader {
                Layout.alignment: r.twoLines ? Qt.AlignTop : Qt.AlignVCenter
                active: r.overridable
                visible: active
                enabled: r.editable && !r.busy
                sourceComponent: !r.c ? null : r.c.type === "menu" ? menuControl : r.c.type === "squeeze" ? squeezeControl
                               : r.c.type === "check" ? checkControl : r.c.type === "loudness" ? loudnessControl : null
            }
        }

        Component {
            id: menuControl
            Item {
                implicitWidth: change.implicitWidth; implicitHeight: Theme.rowHeight
                Button {
                    id: change
                    anchors.verticalCenter: parent.verticalCenter
                    small: true; variant: "quiet"; text: "Change"; icon: "chevron-down"
                    tooltip: "Change " + (r.row.label || "").toLowerCase()
                    onClicked: menu.openAt(change)
                }
                Menu {
                    id: menu
                    readonly property string cur: r.st.state === "applied" && r.st.value !== undefined ? JSON.stringify(r.st.value)
                                                                                                       : JSON.stringify(r.c.current)
                    items: (r.c.options || []).map(function (o) {
                        var v = JSON.stringify(o.value)
                        return { text: o.text, value: o.value, checked: v === menu.cur || o.text === r.valueText || String(o.value) === r.c.current }
                    })
                    onTriggered: function (i, item) {
                        var a = {}; a[r.c.arg || "value"] = item.value
                        card.apply(r.row, r.c.tool, a, { value: item.value, text: item.text })
                    }
                }
            }
        }
        Component {
            id: squeezeControl
            Row {
                spacing: Theme.space3
                height: Theme.rowHeight
                readonly property bool on: r.st.enabled !== undefined ? r.st.enabled : r.c.enabled
                readonly property real factor: r.st.factor || r.c.factor || 1.6
                NumberField {
                    anchors.verticalCenter: parent.verticalCenter
                    width: Theme.fieldWidth
                    value: parent.factor; defaultValue: 1.6
                    from: 1; to: 2.5; step: 0.05; decimals: 2; unit: "×"
                    enabled: parent.on
                    onCommitted: function (v) { card.apply(r.row, r.c.tool, { squeeze: v, mode: r.c.mode }, { factor: v, enabled: true }) }
                }
                Toggle {
                    anchors.verticalCenter: parent.verticalCenter
                    checked: parent.on
                    onToggled: function (on) {
                        var f = parent.factor
                        card.apply(r.row, r.c.tool, { squeeze: on ? f : 1.0, mode: r.c.mode }, { enabled: on, factor: f })
                    }
                }
            }
        }
        Component {
            id: checkControl
            Row {
                spacing: Theme.space2
                height: Theme.rowHeight
                readonly property bool on: r.liveValue === "on" || (!!r.c.onValue && r.liveValue === r.c.onValue) ? true
                                         : r.liveValue === "off" || (!!r.c.offValue && r.liveValue === r.c.offValue) ? false
                                         : r.st.checked !== undefined ? r.st.checked : r.c.checked !== false
                IconButton {
                    visible: !!r.c.open && parent.on && card.toolOk(r.c.open.tool)
                    anchors.verticalCenter: parent.verticalCenter
                    small: true; icon: "sequence"; tooltip: "Open in the timeline"
                    onClicked: card.call(r.c.open.tool, r.c.open.args || {}).then(function () {}, function (e) {
                        card.setRow(r.row.id, Object.assign({}, r.st, { state: "failed", error: "That didn't open; nothing changed. Try again" })) })
                }
                Toggle {
                    anchors.verticalCenter: parent.verticalCenter
                    checked: parent.on
                    onToggled: function (on) {
                        var k = card.checkCall(r.c, on)
                        // apply() merges row.control.args first; the explicit on / off args replace them
                        card.apply(Object.assign({}, r.row, { control: Object.assign({}, r.c, { args: k.args || {} }) }), k.tool, {},
                                   { checked: on }, { checked: on })
                    }
                }
            }
        }
        Component {
            id: loudnessControl
            Row {
                spacing: Theme.space3
                height: Theme.rowHeight
                readonly property real target: r.st.value !== undefined ? r.st.value : r.c.target
                property bool customAsked: false
                readonly property bool custom: customAsked || indexOf(target) < 0
                function indexOf(v) { var p = r.c.presets || []; for (var i = 0; i < p.length; ++i) if (p[i].value === v) return i; return -1 }
                Segmented {
                    anchors.verticalCenter: parent.verticalCenter
                    model: (r.c.presets || []).map(function (p) { return p.text })
                    currentIndex: parent.custom ? (r.c.presets || []).length : parent.indexOf(parent.target)
                    onActivated: function (i) {
                        if (i >= (r.c.presets || []).length) { parent.customAsked = true; return }
                        parent.customAsked = false
                        var v = r.c.presets[i].value; card.apply(r.row, r.c.tool, { target_lufs: v }, { value: v }) }
                }
                NumberField {   // numbers live in the levels card and in Details, not in the set-up (VOCABULARY.md)
                    visible: false
                    anchors.verticalCenter: parent.verticalCenter
                    width: Theme.fieldWidth + Theme.space6
                    value: parent.target; defaultValue: r.c.target
                    from: -40; to: -6; step: 0.5; decimals: 1; unit: "LUFS"
                    format: function (v) { return (v < 0 ? "−" : "") + Math.abs(v).toFixed(1) + " LUFS" }
                    parse: function (t) { return parseFloat(String(t).replace(/\u2212/g, "-").replace(/[^0-9.+\-]/g, "")) }
                    onCommitted: function (v) { card.apply(r.row, r.c.tool, { target_lufs: v }, { value: v }) }
                }
            }
        }
    }
}
