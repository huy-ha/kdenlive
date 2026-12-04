/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// The agent's tool activity under its message: one monospaced ToolLine per call, each linking to the card it
// produced. While the turn runs every line shows (the newest last); when the turn has ended a group of more than
// foldAbove lines folds to "5 tool calls · 2.4 s" behind a disclosure, so a finished session reads as a log.
// tools: [{id, tool, args, status: running|ok|error, ms, cardId, cardTitle, cardKind}]
ColumnLayout {
    id: ta
    property var tools: []
    property bool turnRunning: false
    property bool expanded: false          // persisted by the delegate in the message's ui.toolsExpanded
    property int foldAbove: 2
    signal linkActivated(string cardId)
    signal toggled(bool expanded)
    spacing: 0
    visible: tools.length > 0

    readonly property bool folded: !turnRunning && tools.length > foldAbove && !expanded
    readonly property int errors: tools.filter(function (t) { return t.status === "error" }).length
    readonly property real totalMs: tools.reduce(function (a, t) { return a + (t.ms > 0 ? t.ms : 0) }, 0)

    Disclosure {
        visible: !ta.turnRunning && ta.tools.length > ta.foldAbove
        expanded: ta.expanded
        text: ta.tools.length + " tool calls"
        detail: (ta.totalMs >= 1000 ? (ta.totalMs / 1000).toFixed(1) + " s" : Math.round(ta.totalMs) + " ms")
                + (ta.errors ? "  ·  " + ta.errors + " failed" : "")
        onToggled: function (e) { ta.toggled(e) }
    }
    Repeater {
        model: ta.folded ? [] : ta.tools
        ToolLine {
            Layout.fillWidth: true
            Layout.leftMargin: (!ta.turnRunning && ta.tools.length > ta.foldAbove) ? Theme.space4 : 0
            tool: modelData.tool || ""
            args: modelData.args || ""
            status: modelData.status || "running"
            ms: modelData.ms !== undefined ? modelData.ms : -1
            cardId: modelData.cardId || ""
            cardTitle: modelData.cardTitle || ""
            cardKind: modelData.cardKind || ""
            onLinkActivated: function (id) { ta.linkActivated(id) }
        }
    }
}
