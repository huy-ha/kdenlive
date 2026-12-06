/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."

// THE Details disclosure (DESIGN.md section 14.1, VOCABULARY.md section 2): one quiet "Details" link, opened from the
// line or card it concerns, holding the technical truth of that thing in a calm monospace block: pixels, frame rate,
// colour pipeline, camera file names, the steps the assistant took with their tools, cost, model, timings, raw error
// text. It is the only place where the computer words of VOCABULARY.md may appear (the words test skips its contents).
//   text:  the monospace block (lines separated by "\n"); rows: [{key, value}] shown as "key  value" lines
//   children: extra items under the block (for example ToolActivity lines)
// Folded by default; it never changes the height of anything while folded, so rows never move under the pointer.
ColumnLayout {
    id: dt
    property string text: ""
    property var rows: []
    property bool expanded: false
    property string label: "Details"
    default property alias content: extra.data
    signal toggled(bool expanded)
    spacing: Theme.space1
    readonly property string block: {
        var lines = []
        if (dt.text.length) lines.push(dt.text)
        var r = dt.rows || []
        var w = 0
        for (var i = 0; i < r.length; ++i) w = Math.max(w, String(r[i].key || "").length)
        for (var j = 0; j < r.length; ++j) {
            var k = String(r[j].key || "")
            lines.push(k + new Array(w - k.length + 3).join(" ") + String(r[j].value === undefined ? "" : r[j].value))
        }
        return lines.join("\n")
    }
    readonly property bool hasContent: block.length > 0 || extra.children.length > 0
    visible: hasContent

    Disclosure {
        objectName: "details"
        text: dt.label
        expanded: dt.expanded
        onToggled: function (e) { dt.expanded = e; dt.toggled(e) }
    }
    Rectangle {
        Layout.fillWidth: true
        visible: dt.expanded && dt.block.length > 0
        implicitHeight: mono.implicitHeight + 2 * Theme.space3
        radius: Theme.radius
        color: Theme.field
        TextEdit {
            id: mono
            objectName: "detailsText"
            x: Theme.space3; y: Theme.space3
            width: parent.width - 2 * Theme.space3
            readOnly: true
            selectByMouse: true
            wrapMode: TextEdit.WrapAnywhere
            text: dt.block
            font.family: Theme.monoFamily
            font.pixelSize: Theme.fontSizeMono
            color: Theme.text2
            selectionColor: Theme.accent
        }
    }
    ColumnLayout {
        id: extra
        Layout.fillWidth: true
        visible: dt.expanded && children.length > 0
        spacing: 0
    }
}
