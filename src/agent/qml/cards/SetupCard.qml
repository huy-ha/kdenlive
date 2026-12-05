/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// The set-up card: what the agent set up on its own for technical correctness, as a checklist grouped by kind; every
// row says what was decided and why, and can be overridden in place. Overriding calls the row's tool and shows the
// row re-applying; the outcome is kept in ui.rows (persisted) and reported to the agent (emitEvent "override").
// Payload (reference builder: src/agent/qml/dev/fixtures/ingest-setup/make_fixtures.py:setup_payload()):
//   title, subtitle, summary, base (URL prefix for thumbnails)
//   groups[{id, title, detail?, collapsedRows?, rows[row]}]
//   row {id, label, value, why, detail?, by: "agent"|"user", thumb?, confidence?, clip?, control}
//   control (one of)
//     {type: "menu",     tool, arg, args, current, options[{text, value}]}        -> tool(args + {arg: value})
//     {type: "squeeze",  tool, args, enabled, factor, mode}                         -> tool(args + {squeeze, mode})
//     {type: "check",    on{tool, args}, off{tool, args}, checked, open?{tool, args}} -> on.tool(on.args) / off.tool(off.args)
//                        (older shape tool / offTool / args is still read: on = {tool, args}, off = {offTool, args})
//     {type: "loudness", tool, args, target, presets[{text, value}]}               -> tool(args + {target_lufs})
//     absent: a fact, not overridable
// ui.rows[rowId] = {state: "applying"|"applied"|"failed", by, value, text, enabled, factor, checked, error}
// ui.open[groupId] = true when a long group is expanded.
//   tools[]  optional, on the payload: the tool names registered when the card was posted (the poster fills it from the
//            registry). A row whose tool is missing shows no control, and the card says how many rows cannot be
//            changed here yet. Without the list, a tool that answers "unknown tool" is remembered (ui.missingTools).
//   row.clip + thumb: the thumbnail is drawn at the de-squeezed width and opens the clip in the viewer
//            (monitor.open {clip, squeeze}; without that tool: a library card with the clip).
CardFrame {
    id: card
    title: payload.title || "Set-up"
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
    subtitle: (payload.subtitle || "applied; override any row") + (overridden ? " · " + overridden + " changed by you" : "")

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
            card.emitEvent("override", Object.assign({ row: row.id, tool: tool }, eventData || extraArgs))
        }, function (e) {
            if (noteMissing(tool, e)) {   // not a failure of the override: this build cannot do it yet
                setRow(row.id, Object.assign({}, prev, { state: "failed", error: "This cannot be changed here yet (" + tool
                                                         + " is not available). Kept " + row.value + "; ask in the chat." }))
                return
            }
            var kept = prev.state === "applied" ? (prev.text || row.value) : row.value
            setRow(row.id, Object.assign({}, prev, { state: "failed",
                                                      error: "Could not apply: " + e + ". Kept " + kept + "." }))
        })
    }
    function fmtLufs(v) { return (v < 0 ? "−" + Math.abs(v) : String(v)) + " LUFS" }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space4

        UiText {
            Layout.fillWidth: true
            role: "agent"
            visible: !!card.payload.intro
            text: card.payload.intro || ""
        }

        UiText {   // honest about rows that cannot be overridden in this build
            Layout.fillWidth: true
            visible: card.interactive && card.lockedRows > 0
            wrapMode: Text.Wrap
            color: Theme.text3
            text: card.lockedRows + (card.lockedRows === 1 ? " row has" : " rows have")
                  + " no control yet: this build cannot change them from the card. Ask in the chat to change them."
        }

        Repeater {
            model: card.groups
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
        readonly property string valueText: {
            if (!c || st.state === undefined || failed) return row.value || ""
            if (c.type === "menu") return st.text || row.value
            if (c.type === "squeeze") return (st.enabled === false ? "off: shown as recorded" : (st.factor || c.factor) + "×  " + (c.mode || ""))
            if (c.type === "check") return st.checked === false ? "removed" : row.value
            if (c.type === "loudness") return card.fmtLufs(st.value !== undefined ? st.value : c.target)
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
                        text: r.busy ? "Re-applying…" : (r.row.why || "")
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
                    text: r.failed ? r.st.error : r.busy ? "Re-applying…"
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
                readonly property bool on: r.st.checked !== undefined ? r.st.checked : r.c.checked !== false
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
                    visible: !card.narrow
                    anchors.verticalCenter: parent.verticalCenter
                    model: (r.c.presets || []).map(function (p) { return p.text }).concat(["Custom…"])
                    currentIndex: parent.custom ? (r.c.presets || []).length : parent.indexOf(parent.target)
                    onActivated: function (i) {
                        if (i >= (r.c.presets || []).length) { parent.customAsked = true; return }
                        parent.customAsked = false
                        var v = r.c.presets[i].value; card.apply(r.row, r.c.tool, { target_lufs: v }, { value: v }) }
                }
                NumberField {   // only for a target that is not a preset (or in the narrow column, where the presets do not fit)
                    visible: card.narrow || parent.custom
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
