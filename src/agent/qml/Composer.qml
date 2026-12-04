/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import QtQuick.Dialogs
import "."
import "controls"

// The composer (DESIGN.md section 6):
//   Applies to  [sequence: Shoot 2 string-out x] [3 clips x] [00:12-00:31 x]      <- chat.context, removable
//   [attachment chips x]
//   [ multi-line field ......................................... ] [stop] [send]
// Return sends, Shift+Return (or Option+Return) inserts a new line, Up in an empty field recalls the previous
// messages (Down goes forward again). Escape never stops anything (on the Mac it means dismiss): it clears the
// selection, then leaves the field. Only Cmd+. and the Stop button stop the running task. Cmd+K is handled by
// ChatView. Context chips that are left on are sent with the message as attachments {kind: "context", contextKind,
// label, id, ids, range} so the request says what it applies to; removing a chip leaves it out of the next request
// only (the next context refresh brings it back).
Rectangle {
    id: composer
    objectName: "composer"
    property var attachments: []
    property alias text: field.text
    property var context: (typeof chat !== "undefined" && chat.context) ? chat.context : []
    property var excluded: ({})              // context chip key -> true, for the next send only
    // nothing ingested and no conversation yet (ChatView sets it): the placeholder says what sending does here
    property bool empty: false
    property bool busy: typeof chat !== "undefined" && chat.busy
    property string runningTaskId: ""        // set by ChatView: the task the stop button cancels
    property var history: []                 // previous user texts, oldest first (ChatView fills it from the model)
    property int historyIndex: -1            // -1: editing a new message
    property string draft: ""
    readonly property alias fieldFocused: field.activeFocus
    signal sent(string id)
    signal cancelRequested()
    signal escaped()

    function contextKey(c) { return (c.kind || "") + ":" + (c.id || c.label || "") }
    readonly property var activeContext: context.filter(function (c) { return !excluded[contextKey(c)] })

    function attach(item) {
        var list = attachments.slice()
        list.push(item)
        attachments = list
    }
    function focusField() { field.forceActiveFocus(); field.cursorPosition = field.length }
    function send() {
        var t = field.text.trim()
        if (t.length === 0 && attachments.length === 0)
            return
        var all = attachments.slice()
        for (var i = 0; i < activeContext.length; ++i) {
            var c = activeContext[i]
            all.push({ kind: "context", contextKind: c.kind, label: c.label, id: c.id, ids: c.ids, range: c.range })
        }
        var id = typeof chat !== "undefined" ? chat.send(t, all) : ""
        field.text = ""
        attachments = []
        excluded = ({})
        historyIndex = -1
        draft = ""
        sent(id)
    }
    function recall(step) {
        if (history.length === 0) return false
        if (historyIndex === -1) {
            if (step > 0) return false
            draft = field.text
            historyIndex = history.length - 1
        } else {
            historyIndex += step
            if (historyIndex < 0) { historyIndex = 0; return true }
            if (historyIndex >= history.length) { historyIndex = -1; field.text = draft; field.cursorPosition = field.length; return true }
        }
        field.text = history[historyIndex]
        field.cursorPosition = field.length
        return true
    }

    color: Theme.bar
    implicitHeight: col.implicitHeight + 2 * Theme.space4

    Rectangle { anchors.top: parent.top; width: parent.width; height: Theme.borderWidth; color: Theme.edge }

    ColumnLayout {
        id: col
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.topMargin: Theme.space4
        anchors.leftMargin: Theme.margin
        anchors.rightMargin: Theme.margin
        spacing: Theme.space3

        // ---- Applies to
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space3
            visible: composer.context.length > 0
            UiText { text: "Applies to"; Layout.alignment: Qt.AlignTop; Layout.topMargin: (Theme.chipHeight - implicitHeight) / 2 }
            // one row that scrolls sideways (trackpad or wheel), so the band never grows by a line at 420 px
            Flickable {
                Layout.fillWidth: true
                Layout.preferredHeight: Theme.chipHeight
                contentWidth: ctxRow.implicitWidth
                flickableDirection: Flickable.HorizontalFlick
                boundsBehavior: Flickable.StopAtBounds
                interactive: contentWidth > width
                clip: true
                Row {
                id: ctxRow
                spacing: Theme.space2
                Repeater {
                    model: composer.context
                    Chip {
                        readonly property bool off: !!composer.excluded[composer.contextKey(modelData)]
                        kind: "context"
                        text: modelData.label || modelData.kind
                        icon: modelData.kind === "sequence" ? "sequence" : modelData.kind === "range" ? "range"
                            : modelData.kind === "selection" ? "film" : "tag"
                        removable: !off
                        opacity: off ? Theme.disabledOpacity : 1
                        tooltip: off ? "Left out of the next request: click to include" : "Remove from the next request"
                        onRemoveClicked: {
                            var e = Object.assign({}, composer.excluded)
                            e[composer.contextKey(modelData)] = true
                            composer.excluded = e
                        }
                        onClicked: if (off) {
                            var e = Object.assign({}, composer.excluded)
                            delete e[composer.contextKey(modelData)]
                            composer.excluded = e
                        }
                    }
                }
            }
            }
        }

        // ---- attachments
        Flow {
            Layout.fillWidth: true
            spacing: Theme.space2
            visible: composer.attachments.length > 0
            Repeater {
                model: composer.attachments
                Chip {
                    kind: "attach"
                    text: modelData.name || modelData.label || modelData.path || String(modelData)
                    icon: modelData.kind === "folder" ? "folder" : modelData.kind === "frame" ? "film" : "attach"
                    removable: true
                    tooltip: "Remove attachment"
                    onRemoveClicked: {
                        var list = composer.attachments.slice()
                        list.splice(index, 1)
                        composer.attachments = list
                    }
                }
            }
        }

        // ---- the field and its buttons
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space3
            Rectangle {
                id: box
                Layout.fillWidth: true
                Layout.preferredHeight: Math.max(Theme.composerMinHeight, Math.min(Theme.composerMaxHeight, field.contentHeight + 2 * Theme.space4))
                Behavior on Layout.preferredHeight { enabled: Theme.motionScale > 0; NumberAnimation { duration: Theme.durationFast; easing.type: Theme.easing } }
                radius: Theme.radiusLarge
                color: Theme.well
                border.width: Theme.borderWidth
                border.color: field.activeFocus ? Theme.accent : Theme.hairlineStrong
                Behavior on border.color { ColorAnimation { duration: Theme.durationFast } }
                Flickable {
                    id: flick
                    anchors.fill: parent
                    anchors.leftMargin: Theme.space4
                    anchors.rightMargin: Theme.space4
                    anchors.topMargin: Theme.space4
                    anchors.bottomMargin: Theme.space4
                    contentHeight: field.contentHeight
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds
                    interactive: contentHeight > height
                    function ensureVisible(r) {
                        if (contentY >= r.y) contentY = r.y
                        else if (contentY + height <= r.y + r.height) contentY = r.y + r.height - height
                    }
                    TextEdit {
                        id: field
                        Accessible.role: Accessible.EditableText
                        Accessible.name: "Message to the assistant"
                        Accessible.description: "Return sends, Shift-Return starts a new line"
                        objectName: "composerField"
                        width: flick.width
                        wrapMode: TextEdit.Wrap
                        textFormat: TextEdit.PlainText
                        color: Theme.textPrimary
                        selectionColor: Theme.accent
                        selectedTextColor: Theme.textOnAccent
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontSizeBody
                        selectByMouse: true
                        persistentSelection: true
                        activeFocusOnTab: true
                        onCursorRectangleChanged: flick.ensureVisible(cursorRectangle)
                        onTextChanged: if (composer.historyIndex >= 0 && text !== composer.history[composer.historyIndex]) composer.historyIndex = -1
                        Keys.onPressed: function (event) {
                            var enter = event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                            if (enter && !(event.modifiers & (Qt.ShiftModifier | Qt.AltModifier))) {
                                if (field.preeditText.length) return        // input method composing: let it finish
                                composer.send()
                                event.accepted = true
                            } else if (enter) {
                                field.insert(field.cursorPosition, "\n")
                                event.accepted = true
                            } else if (event.key === Qt.Key_Up && (field.length === 0 || composer.historyIndex >= 0)
                                       && field.cursorRectangle.y < Theme.fontSizeBody) {
                                event.accepted = composer.recall(-1)
                            } else if (event.key === Qt.Key_Down && composer.historyIndex >= 0
                                       && field.cursorRectangle.y + field.cursorRectangle.height > field.contentHeight - Theme.fontSizeBody) {
                                event.accepted = composer.recall(+1)
                            } else if (event.key === Qt.Key_Period && (event.modifiers & Qt.ControlModifier)) {
                                composer.cancelRequested()                  // Cmd+. (the field would swallow the shortcut)
                                event.accepted = true
                            } else if (event.key === Qt.Key_Escape) {
                                if (field.preeditText.length) return        // let the input method close its candidates
                                if (field.selectedText.length) field.deselect()
                                else composer.escaped()
                                event.accepted = true
                            }
                        }
                        UiText {
                            visible: field.length === 0 && !field.preeditText
                            role: "body"
                            color: Theme.text3
                            width: field.width
                            elide: Text.ElideRight
                            text: composer.busy ? "Ask for something else  (Cmd+. stops the task)"
                                                : composer.empty ? "Drop footage, or describe the film you want"
                                                : "Describe what you want, or drop footage"
                        }
                    }
                }
                MouseArea { anchors.fill: parent; z: -1; cursorShape: Qt.IBeamCursor; onClicked: composer.focusField() }
            }
            ColumnLayout {
                Layout.alignment: Qt.AlignBottom
                Layout.bottomMargin: (Theme.composerMinHeight - Theme.controlHeightLarge) / 2
                spacing: 0
                RowLayout {
                    spacing: Theme.space2
                    IconButton {
                        implicitHeight: Theme.controlHeightLarge
                        icon: "attach"
                        tooltip: "Attach files"
                        onClicked: fileDialog.open()
                    }
                    Button {
                        id: stopButton
                        objectName: "composerStop"
                        visible: composer.busy
                        implicitHeight: Theme.controlHeightLarge
                        text: "Stop"
                        tooltip: "Stop the running task (Cmd+.)"
                        onClicked: composer.cancelRequested()
                    }
                    IconButton {
                        objectName: "composerSend"
                        readonly property bool canSend: field.text.trim().length > 0 || composer.attachments.length > 0
                        implicitHeight: Theme.controlHeightLarge
                        icon: "send"
                        variant: canSend ? "primary" : "default"
                        enabled: canSend
                        iconColor: canSend ? Theme.textOnAccent : Theme.text3
                        tooltip: "Send (Return)"
                        onClicked: composer.send()
                    }
                }
            }
        }
        UiText {
            Layout.fillWidth: true
            role: "meta"
            visible: field.activeFocus && field.length > 0
            text: "Return to send  ·  Shift+Return for a new line" + (composer.busy ? "  ·  Cmd+. to stop" : "")
            elide: Text.ElideRight
        }
    }

    FileDialog {
        id: fileDialog
        title: "Attach files"
        fileMode: FileDialog.OpenFiles
        onAccepted: {
            for (var i = 0; i < selectedFiles.length; ++i) {
                var u = String(selectedFiles[i])
                composer.attach({ name: decodeURIComponent(u.substring(u.lastIndexOf("/") + 1)), url: u, kind: "file" })
            }
        }
    }
}
