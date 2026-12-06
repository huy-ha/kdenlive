/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import "../.."

// Inline rename of a clip (Return commits through the browser's tool call, Esc cancels, losing focus commits).
Rectangle {
    id: rf
    property var browser
    property var clipData: ({})
    property bool _done: false
    radius: Theme.radiusSmall
    color: Theme.field
    border.width: Theme.borderWidth
    border.color: Theme.accent
    implicitHeight: Theme.rowHeight - Theme.space2
    function finish(commit) {
        if (_done) return
        _done = true
        browser.finishRename(clipData, commit ? input.text : null)
    }
    TextInput {
        id: input
        anchors { fill: parent; leftMargin: Theme.space2; rightMargin: Theme.space2 }
        verticalAlignment: TextInput.AlignVCenter
        color: Theme.textPrimary
        selectionColor: Theme.accent
        selectedTextColor: Theme.textOnAccent
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fontSizeLabel
        clip: true
        text: rf.clipData.name || ""
        Component.onCompleted: {
            forceActiveFocus()
            var dot = text.lastIndexOf(".")
            select(0, dot > 0 ? dot : text.length)     // like Finder: the name without the extension
        }
        Keys.onReturnPressed: rf.finish(true)
        Keys.onEnterPressed: rf.finish(true)
        Keys.onEscapePressed: rf.finish(false)
        onActiveFocusChanged: if (!activeFocus) rf.finish(true)
    }
}
