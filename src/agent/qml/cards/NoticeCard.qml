/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// notice: something the agent did on its own for technical correctness ("De-squeezed 13 anamorphic clips"), applied
// directly and announced here, with Undo and Details. Small: one line of why, two buttons.
// payload:
//   title     the outcome ("De-squeezed 13 anamorphic clips")
//   text      one line: why, or how it was decided ("Sony 1.6x anamorphic, detected from the lens metadata")
//   icon      an Icons.js name (default "sparkle"); subtitle: what it applies to ("library: Weekend")
//   undo      {tool, args, label}: the call that reverts it (label default "Undo"); without it there is no Undo
//   redo      {tool, args}: the call that applies it again after Undo (optional)
//   details   [{key, value, tone}] rows, or items: [{name, detail, image, attention}] clips it touched
//   show      {tool, args, label}: optional "Show in library"-style action
//   undone    true after Undo (set by the card)
// Events: undo, redo. ui: {details}
CardFrame {
    id: card
    readonly property var p: payload || ({})
    readonly property bool undone: p.undone === true
    readonly property var rows: p.details || []
    readonly property var items: p.items || []
    readonly property bool hasDetails: rows.length + items.length > 0
    readonly property bool detailsOpen: ui && ui.details === true
    property string errorText: ""
    property bool showing: false
    readonly property int maxRows: 8

    title: p.title || "Done"
    icon: p.icon || "sparkle"
    subtitle: p.subtitle || ""
    pinnable: false
    summary: undone ? "Undone: " + (p.title || "") : (p.text || "")

    function run(spec, ev, patch, state, what) {
        if (!spec || !spec.tool || pending) return
        errorText = ""
        call(spec.tool, spec.args || {}).then(function () {
            emitEvent(ev, {})
            if (typeof chat !== "undefined" && chat && cardId.length) chat.updateCard(cardId, patch, state)
        }, function (e) { errorText = "Could not " + what + ": " + e + "." + (ev === "undo" ? " Edit ▸ Undo still works." : "") })
    }
    function undo() { run(p.undo, "undo", { undone: true }, "", "undo") }
    function redo() { run(p.redo, "redo", { undone: false }, "", "apply it again") }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space3

        GridLayout {   // one row when wide; the buttons drop under the text in a narrow column
            Layout.fillWidth: true
            columns: card.narrow ? 2 : 7
            columnSpacing: Theme.space3
            rowSpacing: Theme.space2
            Rectangle {   // "the agent did this"
                Layout.preferredWidth: Theme.space2; Layout.preferredHeight: Theme.space2
                // sits on the first line of the text, not between two lines
                Layout.alignment: Qt.AlignTop
                Layout.topMargin: Math.round((noticeText.lineHeightPx - Theme.space2) / 2)
                radius: width / 2
                color: card.undone ? Theme.text3 : Theme.agentMark
            }
            UiText {
                id: noticeText
                readonly property real lineHeightPx: fontMetrics.height
                FontMetrics { id: fontMetrics; font: noticeText.font }
                Layout.fillWidth: true
                role: "label"
                color: card.undone ? Theme.text3 : Theme.text2
                wrapMode: Text.Wrap   // AC-13: a long notice wraps (it was cut to one line on a wide card)
                text: card.undone ? (card.p.redo ? "Undone. Apply it again if you change your mind." : "Undone.")
                                  : (card.p.text || "")
            }
            Item { visible: card.narrow; Layout.preferredWidth: Theme.space2 }
            RowLayout {
            Layout.fillWidth: card.narrow
            spacing: Theme.space3
            Item { visible: card.narrow; Layout.fillWidth: true }
            Button {
                visible: card.hasDetails
                variant: "quiet"
                small: true
                text: card.detailsOpen ? "Hide details" : "Details"
                icon: card.detailsOpen ? "chevron-down" : "chevron-right"
                onClicked: card.saveUi({ details: !card.detailsOpen })
            }
            Button {
                visible: !!(card.p.show && card.p.show.tool)
                variant: "quiet"
                small: true
                text: card.p.show ? card.p.show.label || "Show" : ""
                busy: card.showing
                enabled: !card.pending && !card.showing
                onClicked: {
                    card.showing = true; card.errorText = ""
                    card.call(card.p.show.tool, card.p.show.args || {}).then(function () { card.showing = false },
                        function (e) { card.showing = false; card.errorText = "Could not show it: " + e })
                }
            }
            Button {
                visible: !card.undone && !!(card.p.undo && card.p.undo.tool)
                small: true
                text: card.p.undo ? card.p.undo.label || "Undo" : "Undo"
                icon: "undo"
                busy: card.pending
                tooltip: "Undo what the assistant did here"
                onClicked: card.undo()
            }
            Button {
                visible: card.undone && !!(card.p.redo && card.p.redo.tool)
                small: true
                text: "Apply again"
                busy: card.pending
                onClicked: card.redo()
            }
            }
        }

        UiText { Layout.fillWidth: true; visible: card.errorText.length > 0; color: Theme.danger; wrapMode: Text.Wrap; text: card.errorText }

        // details: key / value rows and the clips it touched (virtualised when long)
        Column {
            Layout.fillWidth: true
            visible: card.detailsOpen && card.rows.length > 0
            Repeater {
                model: card.detailsOpen ? card.rows.slice(0, 12) : []
                delegate: KeyValueRow {
                    required property var modelData
                    width: parent.width
                    key: modelData.key || ""
                    value: String(modelData.value !== undefined ? modelData.value : "")
                    tone: modelData.tone || ""
                    by: ""   // the whole card is the agent's: no per-row mark
                }
            }
            UiText {   // AC-13: never drop rows without a word
                visible: card.rows.length > 12
                role: "meta"
                text: (card.rows.length - 12) + " more not shown"
            }
        }
        ListView {
            id: itemList
            Layout.fillWidth: true
            visible: card.detailsOpen && card.items.length > 0
            readonly property int rowH: Theme.rowHeight + Theme.space2
            Layout.preferredHeight: Math.min(card.items.length, card.maxRows) * rowH
            clip: true
            interactive: card.items.length > card.maxRows
            boundsBehavior: Flickable.StopAtBounds
            model: card.detailsOpen ? card.items : []
            delegate: Item {
                id: it
                required property var modelData
                required property int index
                width: ListView.view.width
                height: itemList.rowH
                Rectangle { anchors.fill: parent; color: it.index % 2 ? Theme.panelAlt : "transparent" }
                RowLayout {
                    anchors { fill: parent; leftMargin: Theme.space2; rightMargin: Theme.space2 }
                    spacing: Theme.space4
                    FrameImage {
                        visible: !!it.modelData.image
                        source: it.modelData.image || ""
                        Layout.preferredHeight: itemList.rowH - Theme.space2
                        Layout.preferredWidth: (itemList.rowH - Theme.space2) * (it.modelData.aspect || 16 / 9)
                    }
                    UiText { text: it.modelData.name || ""; role: "value"; Layout.preferredWidth: Theme.labelWidth }
                    UiText { text: it.modelData.detail || ""; Layout.fillWidth: true; color: it.modelData.attention ? Theme.warn : Theme.text2 }
                }
            }
        }
        UiText {
            visible: card.detailsOpen && card.items.length > card.maxRows
            role: "meta"
            text: card.items.length + " shots; scroll for more"
        }
    }
}
