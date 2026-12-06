/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import QtQuick.Dialogs
import "."
import "controls"
import "views"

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

    // ---- [instant] launchers and slash commands (README 10): no model call, the editor resolves the target
    property var commands: []                // instant.commands: name, label, hint, enabled, why, what, shortcut, launcher
    property string commandsRequest: ""
    property bool slashDismissed: false       // Escape closed the menu: it stays closed until the "/" is typed again
    readonly property var slashParts: { var m = /^\/(\S*)\s*(.*)$/.exec(field.text); return m ? { query: m[1], arg: m[2] } : null }
    readonly property bool slashActive: slashParts !== null && field.text.indexOf("\n") < 0 && !slashDismissed && field.activeFocus
    function refreshCommands() {
        if (typeof chat === "undefined" || typeof chat.call !== "function") return
        commandsRequest = chat.call("instant.commands", {})
    }
    function runCommand(name, origin) {
        if (typeof chat === "undefined" || typeof chat.call !== "function") return
        chat.call("instant.run", { command: name, origin: origin || "launcher" })
        refreshSoon.restart()
    }
    function runSlash(cmd) {
        var a = slashParts ? slashParts.arg.trim() : ""
        if (typeof chat !== "undefined" && typeof chat.call === "function")
            chat.call("instant.run", { text: "/" + cmd.name + (a.length ? " " + a : ""), origin: "slash" })
        field.text = ""
        historyIndex = -1
        draft = ""
        refreshSoon.restart()
    }
    onSlashActiveChanged: if (slashActive) refreshCommands()
    Timer { id: refreshSoon; interval: 150; onTriggered: composer.refreshCommands() }
    Component.onCompleted: refreshCommands()
    Connections {
        target: typeof chat !== "undefined" ? chat : null
        ignoreUnknownSignals: true
        function onToolResult(requestId, ok, result, error) {
            if (requestId === composer.commandsRequest && ok && result && result.commands) composer.commands = result.commands
        }
        function onContextChanged() { refreshSoon.restart() }
        function onBusyChanged() { refreshSoon.restart() }
        function onLibraryChanged() { refreshSoon.restart() }
    }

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

    color: Theme.page
    implicitHeight: col.implicitHeight + 2 * Theme.space4

    ColumnLayout {
        id: col
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.topMargin: Theme.space4
        anchors.leftMargin: Theme.margin
        anchors.rightMargin: Theme.margin
        spacing: Theme.space3

        // ---- [instant] launchers: Trim, Colour, Levels, Looks, Library
        LauncherRow {
            id: launchers
            Layout.fillWidth: true
            Layout.leftMargin: -Theme.space2
            commands: composer.commands
            visible: launchers.launchers.length > 0
            onRun: (name) => composer.runCommand(name, "launcher")
            onHovered: composer.refreshCommands()
        }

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
                    tooltip: "Not about this"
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
                radius: Theme.radiusBubble
                color: Theme.field
                border.width: Theme.borderWidth
                border.color: field.activeFocus ? Theme.focusRing : Theme.cardBorder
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
                        onTextChanged: {
                            if (composer.historyIndex >= 0 && text !== composer.history[composer.historyIndex]) composer.historyIndex = -1
                            if (composer.slashDismissed && text.indexOf("/") !== 0) composer.slashDismissed = false
                        }
                        Keys.onPressed: function (event) {
                            var enter = event.key === Qt.Key_Return || event.key === Qt.Key_Enter
                            if (composer.slashActive && !field.preeditText.length) {
                                // [instant] the slash menu has the arrows, Return, Tab and Escape while it is open
                                if (event.key === Qt.Key_Up || event.key === Qt.Key_Down) {
                                    slashMenu.move(event.key === Qt.Key_Up ? -1 : 1); event.accepted = true; return
                                }
                                if (enter && !(event.modifiers & (Qt.ShiftModifier | Qt.AltModifier)) && slashMenu.current) {
                                    composer.runSlash(slashMenu.current); event.accepted = true; return
                                }
                                // Right at the end of the text completes the highlighted command (Tab moves the focus: the
                                // window takes it before the field sees it)
                                if ((event.key === Qt.Key_Tab || (event.key === Qt.Key_Right && field.cursorPosition === field.length))
                                        && slashMenu.current && field.text.indexOf(" ") < 0) {
                                    field.text = "/" + slashMenu.current.name + " " + (composer.slashParts ? composer.slashParts.arg : "")
                                    field.cursorPosition = field.length; event.accepted = true; return
                                }
                                if (event.key === Qt.Key_Escape) { composer.slashDismissed = true; event.accepted = true; return }
                            }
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
                            text: composer.busy ? "Ask for something else  (Cmd+. stops)"
                                                : composer.empty ? "Drop footage, or describe the film you want"
                                                : "Message " + Theme.productName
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
                        objectName: "composerAddFootage"
                        icon: "attach"
                        tooltip: "Add footage"
                        onClicked: fileDialog.open()
                    }
                    Button {
                        id: stopButton
                        objectName: "composerStop"
                        visible: composer.busy
                        implicitHeight: Theme.controlHeightLarge
                        text: "Stop"
                        tooltip: "Stop what the assistant is doing (Cmd+.)"
                        onClicked: composer.cancelRequested()
                    }
                    IconButton {
                        objectName: "composerSend"
                        readonly property bool canSend: field.text.trim().length > 0 || composer.attachments.length > 0
                        implicitHeight: Theme.controlHeightLarge
                        icon: "send"
                        variant: canSend ? "primary" : "default"
                        enabled: canSend
                        iconColor: canSend ? Theme.primaryText : Theme.text3
                        tooltip: "Send (Return)"
                        onClicked: composer.send()
                    }
                }
            }
        }
        // [duet] the quiet line under the composer (its place is kept, so nothing moves when the hint below shows)
        UiText {
            objectName: "composerFootnote"
            role: "meta"
            Layout.fillWidth: true
            // only on an empty conversation: the column's height belongs to the cards once work starts (fixlayout)
            visible: composer.empty && !(field.activeFocus && field.length > 0)
            horizontalAlignment: Text.AlignHCenter
            color: Theme.text3
            text: Theme.productName + " is AI and can make mistakes."
            elide: Text.ElideRight
        }
        UiText {
            Layout.fillWidth: true
            role: "meta"
            visible: field.activeFocus && field.length > 0
            text: composer.slashActive ? (slashMenu.current ? "Return runs /" + slashMenu.current.name + " here, without the assistant" : "Return sends this as a message")
                  : "Return to send  ·  Shift+Return for a new line  ·  / for commands" + (composer.busy ? "  ·  Cmd+. to stop" : "")
            elide: Text.ElideRight
        }
    }

    // [instant] the slash menu, above the field (it never takes the keyboard from it)
    SlashMenu {
        id: slashMenu
        visible: composer.slashActive
        commands: composer.commands
        query: composer.slashParts ? composer.slashParts.query : ""
        arg: composer.slashParts ? composer.slashParts.arg : ""
        x: Theme.margin
        width: composer.width - 2 * Theme.margin
        y: -height - Theme.space2
        z: 10
        onPointerChosen: (cmd) => { composer.runSlash(cmd); field.forceActiveFocus() }
    }

    FileDialog {
        id: fileDialog
        // the way in for footage, exactly like a drop on the column (one chooser; nothing about folders or files)
        title: "Add footage"
        fileMode: FileDialog.OpenFiles
        onAccepted: if (typeof chat !== "undefined" && selectedFiles.length) chat.drop(selectedFiles)
    }
}
