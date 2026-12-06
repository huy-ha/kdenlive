/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/
import QtQuick
import QtQuick.Layouts
import ".."
import "../controls"
import "../controls/Tools.js" as Tools

// The top of the chat: the film and nothing else (design-wall "Header", the lead's decision (a)).
//   line 1  the film's title (click to rename it) ............................ the assistant at work / resting
//   line 2  Version 3 · 4 min 12 s · 5 shoots ............................ All taken care of | 1 thing needs you
//   line 3  one readiness line: "Ready to cut. Picture and sound are set up for your camera and lens."  Details
//           while footage arrives: "Getting to know your footage · 31 of 48 shots · you can start cutting" + thin bar
// No frame format, rate or colour words here, no document switcher, no privacy toggle (Settings, and asked once at the
// first run): pixels, rates and the colour pipeline live in the Details of the readiness line.
// Sources: chat.library {title, summary {shoots, attention, damaged}, ready {line, details}};
//          chat.status {arrival {done, total, running}, needs {count, card}}; the active cut from sequence.list.
Rectangle {
    id: header
    objectName: "chatHeader"
    property var library: (typeof chat !== "undefined" && chat.library) ? chat.library : ({})
    property var status: (typeof chat !== "undefined" && chat.status) ? chat.status : ({})
    property bool busy: typeof chat !== "undefined" && chat.busy
    property string busyText: typeof chat !== "undefined" ? (chat.busyText || "") : ""
    property bool agentConnected: typeof chat === "undefined" || chat.agentConnected
    signal revealRequested(string cardId)
    // [duet] the folded column's tabs in the title row (ChatView sets showTabs and listens to the signals)
    property bool showTabs: false
    property string tab: "chat"
    signal tabRequested(string name)
    signal filmsRequested()
    property var board: typeof chat !== "undefined" && chat && chat.board ? chat.board : null

    readonly property var summary: library.summary || null
    readonly property var arrival: status.arrival || null
    readonly property bool arriving: !!(arrival && arrival.running && arrival.total > 0)
    readonly property var needs: status.needs || null
    readonly property int needsCount: needs && needs.count ? needs.count : 0
    readonly property var ready: library.ready || null

    // ---- the cut that is open: its version and its length (a read after changes settle; never on scroll or hover)
    property var cut: null
    function refreshCut() {
        if (typeof chat === "undefined" || !chat) return
        Tools.call(chat, "sequence.list", {}, { origin: "qml:header" }).then(function (r) {
            var list = (r && r.sequences) || [], c = null
            for (var i = 0; i < list.length; ++i) if (list[i].active) c = list[i]
            header.cut = c
        }, function () {})
    }
    property real fps: 24000 / 1001
    Timer { id: cutTimer; interval: 600; onTriggered: header.refreshCut() }
    Connections {
        target: typeof chat !== "undefined" ? chat : null
        ignoreUnknownSignals: true
        function onProjectChanged(change) { cutTimer.restart() }
        function onLibraryChanged() { cutTimer.restart() }
    }
    Component.onCompleted: cutTimer.restart()

    function lengthWords(frames) {
        var s = Math.round((frames || 0) / fps)
        if (s <= 0) return ""
        var m = Math.floor(s / 60), r = s % 60
        return m ? m + " min" + (r ? " " + r + " s" : "") : r + " s"
    }
    readonly property string versionWord: {
        if (!cut || !cut.name) return ""
        var m = /version\s+(\d+)\s*$/i.exec(String(cut.name))
        return m ? "Version " + m[1] : ""
    }
    readonly property string filmLine: {
        var p = []
        if (versionWord.length) p.push(versionWord)
        var len = cut ? lengthWords(cut.duration) : ""
        if (len.length) p.push(len)
        if (summary && summary.shoots) p.push(summary.shoots + (summary.shoots === 1 ? " shoot" : " shoots"))
        return p.join(" · ")
    }
    readonly property string readyLine: {
        if (arriving) return "Getting to know your footage · " + arrival.done + " of " + arrival.total + " shots"
                             + (arrival.done > 0 ? " · you can start cutting" : "")
        if (ready && ready.line) return ready.line
        return ""
    }

    color: Theme.page
    implicitHeight: Math.max(Theme.headerHeight, col.implicitHeight + 2 * Theme.space4)

    ColumnLayout {
        id: col
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.leftMargin: Theme.margin
        anchors.rightMargin: Theme.margin
        spacing: Theme.space2

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space4
            // [duet] our presence mark: resting, thinking (a reply is coming), working (a task is under way)
            PresenceMark {
                objectName: "presenceMark"
                Layout.alignment: Qt.AlignVCenter
                size: Theme.controlHeight
                mode: !header.busy ? "resting" : (header.board && (header.board.counts.working || 0) > 0 ? "working" : "thinking")
            }
            Item {   // the title; a click renames the film (its working title: library.title_film, actor user)
                Layout.fillWidth: true
                implicitHeight: titleText.implicitHeight
                UiText {
                    id: titleText
                    objectName: "filmTitle"
                    anchors.left: parent.left
                    width: Math.min(implicitWidth, parent.width)
                    visible: !titleEdit.visible
                    role: "title"
                    font.pixelSize: Theme.fontSizeHeader
                    text: header.library.title ? header.library.title : "Untitled film"
                    color: header.library.title ? Theme.textPrimary : Theme.text2
                    elide: Text.ElideRight
                    MouseArea {
                        id: titleArea
                        anchors.fill: parent
                        hoverEnabled: true
                        enabled: typeof chat !== "undefined" && !!header.library.root
                        cursorShape: enabled ? Qt.IBeamCursor : Qt.ArrowCursor
                        onClicked: { titleEdit.text = titleText.text; titleEdit.visible = true; titleEdit.forceActiveFocus(); titleEdit.selectAll() }
                        Tooltip { text: "Rename the film"; shown: titleArea.containsMouse && titleArea.enabled }
                    }
                    Accessible.role: Accessible.Button
                    Accessible.name: "Film title: " + text + ". Rename"
                }
                TextInput {
                    id: titleEdit
                    objectName: "filmTitleEdit"
                    readonly property bool takesKeys: true
                    anchors.left: parent.left
                    anchors.right: parent.right
                    visible: false
                    color: Theme.textPrimary
                    selectionColor: Theme.accent
                    font.pixelSize: Theme.fontSizeHeader
                    font.weight: Font.DemiBold
                    maximumLength: 80
                    clip: true
                    function commit() {
                        var t = text.trim()
                        visible = false
                        if (!t.length || t === titleText.text) return
                        Tools.call(chat, "library.title_film", { title: t }, { origin: "qml:header" }).then(function () {}, function () {})
                    }
                    Keys.onReturnPressed: commit()
                    Keys.onEnterPressed: commit()
                    Keys.onEscapePressed: visible = false
                    onActiveFocusChanged: if (!activeFocus && visible) commit()
                }
            }
            TabBar {
                compact: true
                visible: header.showTabs
                Layout.alignment: Qt.AlignVCenter
                Layout.preferredWidth: implicitWidth
                Layout.preferredHeight: implicitHeight
                tab: header.tab
                waiting: header.board ? (header.board.counts.needsYou || 0) + (header.board.counts.ready || 0) : 0
                news: header.board ? (header.board.counts.unread || 0) > 0 : false
                onTabRequested: (name) => header.tabRequested(name)
                onFilmsRequested: header.filmsRequested()
            }
            // the assistant at work, or resting (editing works either way)
            Row {
                spacing: Theme.space3
                Layout.alignment: Qt.AlignVCenter
                visible: header.busy || !header.agentConnected
                BusyDots { running: header.busy; visible: header.busy; anchors.verticalCenter: parent.verticalCenter }
                UiText {
                    anchors.verticalCenter: parent.verticalCenter
                    text: header.busy ? (header.busyText || "Working") : "The assistant is resting"
                    color: header.busy ? Theme.agentMark : Theme.text3
                    elide: Text.ElideRight
                    width: Math.min(implicitWidth, header.width * 0.4)
                }
                Button {
                    objectName: "headerReconnect"
                    visible: !header.busy && !header.agentConnected && can
                    anchors.verticalCenter: parent.verticalCenter
                    small: true
                    variant: "quiet"
                    text: "Wake it"
                    readonly property bool can: typeof chat !== "undefined" && typeof chat.reconnect === "function"
                    tooltip: "Try the assistant again; editing works as usual meanwhile"
                    onClicked: chat.reconnect()
                }
            }
        }

        // Version 3 · 4 min 12 s · 5 shoots ...................... All taken care of / 1 thing needs you
        RowLayout {
            Layout.fillWidth: true
            visible: header.filmLine.length > 0 || header.needsCount > 0 || !!header.summary
            spacing: Theme.space4
            UiText {
                objectName: "filmLine"
                Layout.fillWidth: true
                role: "value"
                color: Theme.text2
                text: header.filmLine
                elide: Text.ElideRight
            }
            Item {
                objectName: "careState"
                implicitWidth: careRow.implicitWidth
                implicitHeight: careRow.implicitHeight
                visible: header.needsCount > 0 || (!!header.summary && !header.arriving)
                Row {
                    id: careRow
                    spacing: Theme.space2
                    Rectangle { width: Theme.space3; height: width; radius: width / 2; anchors.verticalCenter: parent.verticalCenter
                                color: header.needsCount > 0 ? Theme.warn : Theme.ok }
                    UiText {
                        id: careText
                        anchors.verticalCenter: parent.verticalCenter
                        color: header.needsCount > 0 ? Theme.warn : Theme.text2
                        font.underline: header.needsCount > 0 && careArea.containsMouse
                        text: header.needsCount > 0 ? (header.needsCount === 1 ? "1 thing needs you" : header.needsCount + " things need you")
                                                    : "All taken care of"
                    }
                }
                MouseArea {
                    id: careArea
                    anchors.fill: parent
                    hoverEnabled: true
                    enabled: header.needsCount > 0 && !!(header.needs && header.needs.card)
                    cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onClicked: header.revealRequested(header.needs.card)
                }
                Accessible.role: header.needsCount > 0 ? Accessible.Button : Accessible.StaticText
                Accessible.name: careText.text
            }
        }

        // one readiness line, with its Details (the only place for pixels, rates and colour words)
        UiText {
            objectName: "readyLine"
            Layout.fillWidth: true
            visible: header.readyLine.length > 0
            color: Theme.text2
            text: header.readyLine
            wrapMode: Text.Wrap
            maximumLineCount: 2
            elide: Text.ElideRight
        }
        ProgressBar {
            Layout.fillWidth: true
            visible: header.arriving
            implicitHeight: 2
            tone: "agent"
            value: header.arriving ? header.arrival.done / Math.max(1, header.arrival.total) : 0
        }
        Details {
            Layout.fillWidth: true
            visible: !header.arriving && !!(header.ready && header.ready.details)
            text: header.ready && header.ready.details ? header.ready.details : ""
        }
    }
    Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: Theme.borderWidth; color: Theme.hairline }
}
