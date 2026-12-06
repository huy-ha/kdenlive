/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// feature-request: the assistant's draft of a wish for the editor itself ("we should support XYZ"), posted by
// app.request_feature. The artist edits the name and the words and presses Send (app.send_feature_request, their own
// click only) or Not now. Nothing is sent before Send.
// payload:
//   request   the wish's short name (editable)
//   text      what they want and why (editable)
//   sent      true once sent (set by the card); dismissed: true after Not now
// ui: {draftTitle, draftText} while editing
CardFrame {
    id: card
    readonly property var p: payload || ({})
    readonly property bool sent: p.sent === true
    readonly property bool dismissed: p.dismissed === true
    readonly property bool editable: interactive && !sent && !dismissed
    property string statusText: ""

    title: "Feature request"
    icon: "sparkle"
    subtitle: sent ? "Sent" : dismissed ? "Not sent" : "Not sent yet"
    pinnable: false
    summary: sent ? "Sent: " + (p.request || "") : dismissed ? "Not sent: " + (p.request || "") : (p.request || "")

    function draftTitle() { return titleInput.text.trim() }
    function draftText() { return textInput.text.trim() }
    function sendIt() {
        if (!editable || pending) return
        if (!draftTitle().length) { statusText = "Give the request a name first."; titleInput.forceActiveFocus(); return }
        statusText = ""
        var t = draftTitle(), x = draftText()
        call("app.send_feature_request", { title: t, text: x, cardId: cardId }).then(function () {
            emitEvent("sent", { title: t })
            if (typeof chat !== "undefined" && chat && cardId.length) chat.updateCard(cardId, { sent: true, request: t, text: x }, "done")
        }, function (e) { card.statusText = card.artistError(e, "It was not sent") })
    }
    function notNow() {
        if (!editable || pending) return
        emitEvent("not-now", {})
        if (typeof chat !== "undefined" && chat && cardId.length)
            chat.updateCard(cardId, { dismissed: true, request: draftTitle(), text: draftText() }, "done")
    }

    Timer { id: keepDraft; interval: 600; onTriggered: card.saveUi({ draftTitle: titleInput.text, draftText: textInput.text }) }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space3

        UiText {
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: card.sent ? "Sent to the people who make your editor. Thank you."
                : card.dismissed ? "Not sent. Ask again any time."
                : "Your wish for the editor itself. Change anything, then send it."
        }

        UiText { text: "What you'd like"; role: "meta" }
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: Theme.controlHeight
            radius: Theme.radiusSmall
            color: card.editable ? Theme.field : "transparent"
            border.width: card.editable ? Theme.borderWidth : 0
            border.color: titleInput.activeFocus ? Theme.accent : Theme.hairline
            TextInput {
                id: titleInput
                objectName: "requestTitle"
                Accessible.role: Accessible.EditableText
                Accessible.name: "What you'd like"
                anchors { fill: parent; leftMargin: Theme.space3; rightMargin: Theme.space3 }
                verticalAlignment: TextInput.AlignVCenter
                clip: true
                readOnly: !card.editable
                activeFocusOnTab: true
                color: Theme.textPrimary
                selectionColor: Theme.accent
                selectedTextColor: Theme.textOnAccent
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fontSizeLabel
                text: card.ui && card.ui.draftTitle !== undefined && card.editable ? card.ui.draftTitle : (card.p.request || "")
                onTextEdited: keepDraft.restart()
                Keys.onReturnPressed: textInput.forceActiveFocus()
            }
        }

        UiText { text: "Why"; role: "meta" }
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: Math.max(Theme.controlHeight * 3, textInput.contentHeight + Theme.space3 * 2)
            radius: Theme.radiusSmall
            color: card.editable ? Theme.field : "transparent"
            border.width: card.editable ? Theme.borderWidth : 0
            border.color: textInput.activeFocus ? Theme.accent : Theme.hairline
            TextEdit {
                id: textInput
                objectName: "requestText"
                Accessible.role: Accessible.EditableText
                Accessible.name: "Why"
                anchors { fill: parent; margins: Theme.space3 }
                wrapMode: TextEdit.Wrap
                readOnly: !card.editable
                activeFocusOnTab: true
                color: Theme.textPrimary
                selectionColor: Theme.accent
                selectedTextColor: Theme.textOnAccent
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fontSizeLabel
                text: card.ui && card.ui.draftText !== undefined && card.editable ? card.ui.draftText : (card.p.text || "")
                onTextChanged: if (activeFocus) keepDraft.restart()
                Keys.onPressed: function (ev) {
                    if ((ev.key === Qt.Key_Return || ev.key === Qt.Key_Enter) && (ev.modifiers & Qt.ControlModifier)) { card.sendIt(); ev.accepted = true }
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space3
            visible: card.editable
            UiText {   // one reserved line: a problem never moves the buttons
                Layout.fillWidth: true
                elide: Text.ElideRight
                color: Theme.danger
                text: card.statusText
            }
            Button {
                objectName: "requestNotNow"
                small: true
                text: "Not now"
                enabled: !card.pending
                onClicked: card.notNow()
            }
            Button {
                objectName: "requestSend"
                small: true
                primary: true
                text: "Send"
                busy: card.pending
                enabled: !card.pending
                tooltip: "Send this request (⌘Return)"
                onClicked: card.sendIt()
            }
        }
    }
}
