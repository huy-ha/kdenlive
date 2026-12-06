/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"

// [filmmemory] "What I remember about this film" (README 14.5): shoots and looks, what was made, what is still open,
// decisions, and the artist's preferences; each line with Change (edit the line in place, Return keeps it, Escape
// leaves it) and Forget. Opens at its final height: the lines travel in payload.data, the body is a fixed-height
// scrolling list, a forgotten line stays in place, faded, until the card is shown again.
// payload: {title, film, data: memory.read result, rev (bumped by the editor when something new is remembered)}
// ui (persisted): {expanded, pinned}
CardFrame {
    id: card
    title: payload.title || "What I remember about this film"
    subtitle: memCount === 0 ? "Nothing remembered yet" : memCount + (memCount === 1 ? " thing remembered" : " things remembered")
    icon: "library"

    property var mem: payload.data || ({})
    property var gone: ({})                 // ids forgotten from this card (shown faded)
    property string editing: ""             // the id whose line is being changed
    property string note: ""                // one line after an action
    readonly property var sections: [
        { key: "preference", head: "Your preferences" },
        { key: "shoot", head: "Shoots" },
        { key: "look", head: "Looks" },
        { key: "open", head: "Still open" },
        { key: "decision", head: "Decided" },
        { key: "made", head: "What I made" },
        { key: "base", head: "Technical base" },
        { key: "fact", head: "Measured" }
    ]
    readonly property var rows: {
        var out = []
        for (var i = 0; i < sections.length; ++i) {
            var list = (mem && mem[sections[i].key]) || []
            if (!list.length)
                continue
            out.push({ head: sections[i].head, id: "", line: "" })
            for (var j = list.length - 1; j >= 0; --j)
                out.push({ head: "", id: String(list[j].id), line: String(list[j].line || list[j].text || "") })
        }
        return out
    }
    readonly property int memCount: rows.filter(function (r) { return r.id !== "" }).length
    // fixed at creation: the body never changes height afterwards
    readonly property int bodyHeight: Math.min(Math.max(rows.length, 2), 12) * Theme.rowHeight

    function reload() {
        card.call("memory.read", { film: payload.film || "" }).then(function (r) { card.mem = r },
                                                                    function (e) { card.note = card.artistError(e, "Couldn't read what I remember") })
    }
    property int _rev: payload.rev || 0
    on_RevChanged: reload()

    function forgetLine(id) {
        card.call("memory.forget", { id: id, film: payload.film || "" }).then(function () {
            var g = Object.assign({}, card.gone); g[id] = true; card.gone = g
            card.note = "Forgotten."
        }, function (e) { card.note = card.artistError(e, "Couldn't forget that") })
    }
    function changeLine(id, text) {
        card.editing = ""
        if (!text.trim().length)
            return
        card.call("memory.correct", { id: id, text: text, film: payload.film || "" }).then(function () { card.note = "Changed." },
                                                                                          function (e) { card.note = card.artistError(e, "Couldn't change that") })
    }

    ColumnLayout {
        width: parent.width
        spacing: Theme.space2

        ListView {
            id: list
            Layout.fillWidth: true
            Layout.preferredHeight: card.bodyHeight
            clip: true
            interactive: contentHeight > height
            model: card.rows
            boundsBehavior: Flickable.StopAtBounds
            delegate: Item {
                id: row
                required property var modelData
                readonly property bool isHead: modelData.id === ""
                readonly property bool forgotten: !isHead && card.gone[modelData.id] === true
                width: ListView.view.width
                height: Theme.rowHeight
                UiText {
                    visible: row.isHead
                    anchors.verticalCenter: parent.verticalCenter
                    text: row.modelData.head
                    color: Theme.text2
                    font.weight: Theme.fontWeightBold
                }
                RowLayout {
                    visible: !row.isHead
                    anchors.fill: parent
                    spacing: Theme.space3
                    UiText {
                        visible: card.editing !== row.modelData.id
                        Layout.fillWidth: true
                        text: row.modelData.line
                        color: row.forgotten ? Theme.text3 : Theme.textPrimary
                        font.strikeout: row.forgotten
                    }
                    Rectangle {
                        visible: card.editing === row.modelData.id
                        Layout.fillWidth: true
                        Layout.preferredHeight: Theme.rowHeight - Theme.space1
                        radius: Theme.radiusSmall
                        color: Theme.field
                        border.width: Theme.borderWidth
                        border.color: Theme.accent
                        TextInput {
                            id: input
                            anchors { fill: parent; leftMargin: Theme.space2; rightMargin: Theme.space2 }
                            verticalAlignment: TextInput.AlignVCenter
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fontSizeLabel
                            clip: true
                            text: row.modelData.line
                            onVisibleChanged: if (visible) { text = row.modelData.line; forceActiveFocus(); selectAll() }
                            Keys.onReturnPressed: card.changeLine(row.modelData.id, text)
                            Keys.onEnterPressed: card.changeLine(row.modelData.id, text)
                            Keys.onEscapePressed: card.editing = ""
                        }
                    }
                    Button {
                        small: true
                        variant: "quiet"
                        text: "Change"
                        enabled: card.interactive && !row.forgotten
                        opacity: row.forgotten ? 0 : 1
                        tooltip: "Change what I remember here"
                        onClicked: card.editing = card.editing === row.modelData.id ? "" : row.modelData.id
                    }
                    Button {
                        small: true
                        variant: "quiet"
                        text: "Forget"
                        enabled: card.interactive && !row.forgotten
                        opacity: row.forgotten ? 0 : 1
                        tooltip: "Forget this"
                        onClicked: card.forgetLine(row.modelData.id)
                    }
                }
            }
        }
        UiText {
            Layout.fillWidth: true
            Layout.preferredHeight: Theme.rowHeight
            verticalAlignment: Text.AlignVCenter
            role: "meta"
            text: card.note.length ? card.note : (card.memCount === 0 ? "Tell me what you like and I'll keep it in mind for every film." : "Names only as you typed them; nothing leaves this Mac.")
        }
    }
}
