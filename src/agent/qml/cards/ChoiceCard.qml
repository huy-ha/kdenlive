/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "agentcards"

// choice: the agent asks the artist to choose among 2-5 options, with pictures and one line each. The artist picks one
// (click, arrows, 1-9; Return or "Use B" confirms; double-click confirms at once) or says "none of these, because ...".
// payload:
//   title       short ("Opening shot")
//   question    the question in plain words
//   options     [{id, label, description, image, aspect, badge, action: {tool, args}}]   action is optional: a tool
//               the card calls when this option is confirmed (otherwise the agent acts on the card event)
//   allowOther  default true: shows the "None of these, because ..." field
//   chosen      id of the confirmed option (set by the card); reason: the "none of these" text
// Events for the agent: chosen {id, index, label}, none {reason}. ui: {highlight}
CardFrame {
    id: card
    readonly property var p: payload || ({})
    // AC-12: every option is shown (nine at most have a number key); nothing is dropped without a word
    readonly property var options: p.options || []
    readonly property bool decided: p.chosen !== undefined && p.chosen !== null || (p.reason || "").length > 0
    readonly property bool open: interactive && !decided
    property int highlight: ui && ui.highlight !== undefined ? ui.highlight : -1
    readonly property int chosenIndex: { for (var i = 0; i < options.length; ++i) if (optId(options[i], i) === p.chosen) return i; return -1 }
    readonly property int shown: decided ? chosenIndex : highlight
    property string errorText: ""
    readonly property bool hasImages: options.some(function (o) { return !!o.image })
    readonly property int columns: narrow ? 1 : Math.max(1, Math.min(options.length, Math.floor((width - 2 * Theme.margin + Theme.space4) / (Theme.gradeFrameMinWidth + Theme.space4))))
    readonly property real tileWidth: (width - 2 * Theme.margin - (columns - 1) * Theme.space4) / columns

    function letter(i) { return String.fromCharCode(65 + i) }
    function optId(o, i) { return o && o.id !== undefined ? o.id : String(i) }

    title: "Choice · " + (p.title || "choose one")
    subtitle: p.subtitle || (open && options.length > 1 ? options.length + " options" : "")
    summary: chosenIndex >= 0 ? "Chose " + letter(chosenIndex) + " · " + (options[chosenIndex].label || "")
           : (p.reason || "").length ? "None of these: " + p.reason : ""

    function setHighlight(i) {
        if (!open || i < 0 || i >= options.length) return
        highlight = i
        saveUi({ highlight: i })
    }
    function confirm(i) {
        if (!open || i < 0 || i >= options.length || pending) return
        errorText = ""
        var o = options[i]
        function done() {
            emitEvent("chosen", { id: optId(o, i), index: i, label: o.label || "" })
            if (typeof chat !== "undefined" && chat && cardId.length) chat.updateCard(cardId, { chosen: optId(o, i) }, "done")
            answer(letter(i) + ": " + (o.label || ""))
        }
        if (o.action && o.action.tool)
            call(o.action.tool, o.action.args || {}).then(done, function (e) { errorText = "Could not use " + letter(i) + ": " + e })
        else done()
    }
    // J-2: the answer reaches the agent as the artist's own message (it starts or steers a task like anything typed);
    // a card event alone went nowhere. noReply: true in the payload keeps it local (tests, cards that act by themselves)
    function answer(text) {
        if (p.noReply === true || typeof chat === "undefined" || !chat) return
        chat.send((p.title ? p.title + ": " : "") + text, [])
    }
    function none(reason) {
        if (!open) return
        emitEvent("none", { reason: reason })
        if (typeof chat !== "undefined" && chat && cardId.length) chat.updateCard(cardId, { chosen: null, reason: reason }, "done")
        answer("None of these: " + reason)
    }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space4

        UiText {
            Layout.fillWidth: true
            Layout.maximumWidth: Theme.bubbleMaxWidth
            visible: (card.p.question || "").length > 0
            role: "agent"
            text: card.p.question || ""
        }

        // the options: a keyboard-navigable grid of tiles (2-5, so a Repeater is right here)
        FocusScope {
            id: grid
            Layout.fillWidth: true
            implicitHeight: flow.implicitHeight
            activeFocusOnTab: card.open
            Keys.onPressed: (e) => {
                var n = card.options.length, i = card.highlight < 0 ? 0 : card.highlight
                if (e.key === Qt.Key_Right || (e.key === Qt.Key_Down && card.columns === 1)) { card.setHighlight(Math.min(n - 1, card.highlight < 0 ? 0 : i + 1)); e.accepted = true }
                else if (e.key === Qt.Key_Left || (e.key === Qt.Key_Up && card.columns === 1)) { card.setHighlight(Math.max(0, i - 1)); e.accepted = true }
                else if (e.key === Qt.Key_Down) { card.setHighlight(Math.min(n - 1, i + card.columns)); e.accepted = true }
                else if (e.key === Qt.Key_Up) { card.setHighlight(Math.max(0, i - card.columns)); e.accepted = true }
                else if (e.key >= Qt.Key_1 && e.key <= Qt.Key_9 && e.key - Qt.Key_1 < card.options.length) { card.setHighlight(e.key - Qt.Key_1); e.accepted = true }
                else if ((e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && card.highlight >= 0) { card.confirm(card.highlight); e.accepted = true }
            }
            Flow {
                id: flow
                width: parent.width
                spacing: Theme.space4
                Repeater {
                    model: card.options
                    delegate: Item {
                        id: tile
                        required property var modelData
                        required property int index
                        readonly property bool isShown: card.shown === index
                        readonly property bool dim: card.decided && !isShown
                        width: card.tileWidth
                        height: card.narrow ? Math.max(rowImg.height, rowText.implicitHeight) : (card.hasImages ? img.height + Theme.space2 : 0) + caption.implicitHeight
                        opacity: dim ? Theme.dimmedOpacity : 1
                        Behavior on opacity { NumberAnimation { duration: Theme.duration; easing.type: Theme.easing } }

                        Rectangle {   // text-only options: a quiet tile, outlined in yellow when selected
                            visible: !card.hasImages
                            anchors { fill: parent; margins: -Theme.space2 }
                            radius: Theme.radiusSmall
                            color: Theme.panelAlt
                            border.width: tile.isShown ? Theme.selectWidth : Theme.borderWidth
                            border.color: tile.isShown ? Theme.select : Theme.hairline
                        }
                        // wide: picture above, text below
                        FrameImage {
                            id: img
                            visible: !card.narrow && card.hasImages
                            height: visible ? implicitHeight : 0
                            width: parent.width
                            aspect: tile.modelData.aspect || 16 / 9
                            source: tile.modelData.image || ""
                            placeholder: tile.modelData.image ? "" : (tile.modelData.label || "")
                            badge: tile.modelData.badge || card.letter(tile.index)
                            selected: tile.isShown
                        }
                        Column {
                            id: caption
                            visible: !card.narrow
                            anchors.top: img.bottom; anchors.topMargin: card.hasImages ? Theme.space2 : 0
                            width: parent.width
                            UiText { width: parent.width; role: "value"; text: tile.modelData.label || "" }
                            UiText { width: parent.width; role: "label"; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
                                     text: tile.modelData.description || ""; visible: text.length > 0 }
                        }
                        // narrow: picture left, text right
                        FrameImage {
                            id: rowImg
                            visible: card.narrow && card.hasImages
                            width: card.hasImages ? Theme.thumbWidth * 0.75 : 0
                            aspect: tile.modelData.aspect || 16 / 9
                            source: card.narrow ? tile.modelData.image || "" : ""
                            badge: tile.modelData.badge || card.letter(tile.index)
                            selected: tile.isShown
                        }
                        Column {
                            id: rowText
                            visible: card.narrow
                            anchors { left: rowImg.right; leftMargin: card.hasImages ? Theme.space4 : 0; right: parent.right; verticalCenter: parent.verticalCenter }
                            UiText { width: parent.width; role: "value"; text: tile.modelData.label || "" }
                            UiText { width: parent.width; role: "label"; wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight
                                     text: tile.modelData.description || ""; visible: text.length > 0 }
                        }
                        MouseArea {
                            anchors.fill: parent
                            enabled: card.open
                            cursorShape: card.open ? Qt.PointingHandCursor : Qt.ArrowCursor
                            onClicked: { grid.forceActiveFocus(); card.setHighlight(tile.index) }
                            onDoubleClicked: card.confirm(tile.index)
                        }
                        Rectangle {   // keyboard focus on the highlighted tile
                            anchors { fill: parent; margins: -Theme.focusGap - Theme.selectWidth }
                            color: "transparent"; radius: Theme.radius
                            border.width: Theme.focusWidth; border.color: Theme.focusRing
                            visible: grid.activeFocus && Theme.keyboardFocus && card.highlight === tile.index
                        }
                    }
                }
            }
        }

        UiText { Layout.fillWidth: true; visible: card.errorText.length > 0; color: Theme.danger; wrapMode: Text.Wrap; text: card.errorText }

        // confirm
        RowLayout {
            Layout.fillWidth: true
            visible: card.open
            spacing: Theme.space3
            UiText {
                Layout.fillWidth: true
                role: "meta"
                text: card.highlight < 0 ? (card.hasImages ? "Click a picture" : "Click an option") + (card.options.length > 1 ? ", or press 1–" + Math.min(9, card.options.length) : ", or press 1") : "Return or double-click to use it"
            }
            Button {
                primary: true
                text: card.highlight < 0 ? "Use this" : "Use " + card.letter(card.highlight)
                enabled: card.highlight >= 0
                busy: card.pending
                tooltip: "Use the selected option  (Return)"
                onClicked: card.confirm(card.highlight)
            }
        }

        PromptField {
            Layout.fillWidth: true
            visible: card.open && card.p.allowOther !== false
            placeholder: "None of these, because…"
            sendTooltip: "Tell the assistant"
            onSubmitted: (t) => card.none(t)
        }

        UiText {   // the answer, read only
            Layout.fillWidth: true
            visible: !card.open && (card.p.reason || "").length > 0
            role: "body"
            wrapMode: Text.Wrap
            text: "None of these: “" + (card.p.reason || "") + "”"
        }
    }
}
